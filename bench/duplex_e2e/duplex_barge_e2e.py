# -*- coding: utf-8 -*-
"""3.58 端到端：duplex 段内插话即时切断（barge-in）。

场景：mock 上游每 10ms 吐 1 字（chunk_tokens=30 → 正常要 ~0.3s 才切段）。
客户端在第 5 字时 POST /proxy/duplex/inject 插话「请改讲黄河」。

验收：
  - barge_in=true（默认）：段1 提前切（已说 < 30 字），段2 在 inject 后 ≤0.15s 到达且带插话 note；
    日志含「插话切断」；客户端一条 SSE 完整（stop + [DONE]）。
  - barge_in=false（对照）：段1 跑满 30 字才切（已说 ≥30 字），日志无「插话切断」。
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MOCK_PORT = 18300
PROXY_PORT = 18302
CHUNK = 30

records = []
lock = threading.Lock()


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}
        with lock:
            records.append({"t": time.time(), "body": body})
            idx = len(records) - 1
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def wline(obj):
            data = ("data: " + json.dumps(obj, ensure_ascii=False)
                    + "\n\n").encode("utf-8")
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()

        try:
            if idx == 0:
                for i in range(2000):
                    wline({"id": "c0", "object": "chat.completion.chunk",
                           "model": "mock-model",
                           "choices": [{"index": 0,
                                        "delta": {"content": "字"},
                                        "finish_reason": None}]})
                    time.sleep(0.01)
            else:
                wline({"id": "c1", "object": "chat.completion.chunk",
                       "model": "mock-model",
                       "choices": [{"index": 0, "delta": {"content": "收尾。"},
                                    "finish_reason": None}]})
                wline({"id": "c1", "object": "chat.completion.chunk",
                       "model": "mock-model",
                       "choices": [{"index": 0, "delta": {},
                                    "finish_reason": "stop"}]})
                end = b"data: [DONE]\n\n"
                self.wfile.write(b"%x\r\n%s\r\n" % (len(end), end))
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
        except Exception:
            pass


def wait_port(port, timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def parse_sse(raw: bytes):
    objs, done = [], False
    for ln in raw.split(b"\n"):
        ln = ln.strip()
        if not ln.startswith(b"data:"):
            continue
        p = ln[5:].strip()
        if p == b"[DONE]":
            done = True
            continue
        try:
            objs.append(json.loads(p.decode("utf-8")))
        except Exception:
            pass
    return objs, done


def run_case(barge_in):
    with lock:
        records.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tag = "on" if barge_in else "off"
    routing = os.path.join(HERE, "routing_barge_%s.json" % tag)
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 10, "barge_in": barge_in}}, f)
    logp = os.path.join(HERE, "barge-%s-proxy.log" % tag)
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "barge_%s_cache" % tag),
        "PROXY_SESS_DIR": os.path.join(HERE, "barge_%s_sessions" % tag),
        "PROXY_STATS": os.path.join(HERE, "barge-%s-stats.json" % tag),
        "PROXY_KPI": os.path.join(HERE, "barge-%s-kpi.jsonl" % tag),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "barge_%s_dumps" % tag),
        "PROXY_THINKING_FILE": os.path.join(HERE, "barge_%s_thinking.json" % tag),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "barge-%s-stdout.log" % tag), "w",
                encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    out = {}
    try:
        if not wait_port(PROXY_PORT) or not wait_port(MOCK_PORT):
            print("proxy/mock did not start"); return None
        time.sleep(0.3)
        req_msgs = [{"role": "system", "content": "你是测试助手。"},
                    {"role": "user", "content": "请介绍一下长江。"}]
        conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=120)
        body = json.dumps({"model": "mock-model", "stream": True,
                           "messages": req_msgs}, ensure_ascii=False).encode()
        conn.request("POST", "/v1/chat/completions", body,
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = b""
        injected = False
        t_inject = None
        while True:
            ch = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
            if not ch:
                break
            raw += ch
            if not injected and raw.count("字".encode("utf-8")) >= 5:
                c2 = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=10)
                ib = json.dumps({"conv": req_msgs[:2],
                                 "text": "请改讲黄河"}).encode()
                c2.request("POST", "/proxy/duplex/inject", ib,
                           {"Content-Type": "application/json"})
                r2 = c2.getresponse(); r2.read(); c2.close()
                t_inject = time.time()
                injected = True
        conn.close()
        objs, done = parse_sse(raw)
        txt = "".join((c.get("delta") or {}).get("content") or ""
                      for o in objs for c in (o.get("choices") or []))
        fins = [c.get("finish_reason") for o in objs
                for c in (o.get("choices") or []) if c.get("finish_reason")]
        with lock:
            recs = [dict(r) for r in records]
        with open(logp, encoding="utf-8", errors="ignore") as f:
            plog = f.read()
        # 段1 已说字数：日志「已说 N 字」
        seg1_chars = None
        for ln in plog.splitlines():
            if "duplex 段1 完" in ln and "已说" in ln:
                try:
                    seg1_chars = int(ln.split("已说 ")[1].split(" 字")[0])
                except Exception:
                    pass
        inject_lat = None
        if t_inject is not None and len(recs) >= 2:
            inject_lat = round(recs[1]["t"] - t_inject, 3)
        out = {"recs": recs, "txt": txt, "fins": fins, "done": done,
               "plog": plog, "seg1_chars": seg1_chars,
               "inject_lat": inject_lat}
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        srv.shutdown()
        logf.close()
    return out


def main():
    results = []

    def check(name, cond, detail=""):
        results.append((name, bool(cond), detail))
        print(("PASS " if cond else "FAIL ") + name
              + ((" | " + str(detail)[:300]) if not cond else ""))

    on = run_case(True)
    off = run_case(False)
    if not on or not off:
        return 2

    print("--- barge_in=True")
    print("  seg1_chars=%s inject_lat=%s recs=%d" % (
        on["seg1_chars"], on["inject_lat"], len(on["recs"])))
    print("  fins=%s done=%s txt=%r" % (on["fins"], on["done"], on["txt"][:60]))
    check("on 段数=2", len(on["recs"]) == 2, len(on["recs"]))
    check("on 段1 提前切（已说 < 30 字）",
          on["seg1_chars"] is not None and on["seg1_chars"] < CHUNK,
          on["seg1_chars"])
    check("on 插话→段2 ≤0.15s",
          on["inject_lat"] is not None and on["inject_lat"] <= 0.15,
          on["inject_lat"])
    if len(on["recs"]) == 2:
        m2 = on["recs"][1]["body"].get("messages") or []
        check("on 段2 带插话 note",
              "[longctx:duplex]" in (m2[-1].get("content") or "")
              and "请改讲黄河" in (m2[-1].get("content") or ""),
              str(m2[-1].get("content"))[:120] if m2 else "")
    check("on 日志含「插话切断」", "插话切断" in on["plog"])
    check("on 客户端完整收尾（stop + [DONE]）",
          on["fins"] == ["stop"] and on["done"], (on["fins"], on["done"]))

    print("--- barge_in=False（对照）")
    print("  seg1_chars=%s inject_lat=%s recs=%d" % (
        off["seg1_chars"], off["inject_lat"], len(off["recs"])))
    check("off 段1 跑到 chunk 阈值才切（字数 > on 的段1 且 ≥20）",
          off["seg1_chars"] is not None and off["seg1_chars"] >= 20
          and off["seg1_chars"] > (on["seg1_chars"] or 0),
          off["seg1_chars"])
    check("off 插话延迟 > on 插话延迟",
          off["inject_lat"] is not None and on["inject_lat"] is not None
          and off["inject_lat"] > on["inject_lat"],
          (off["inject_lat"], on["inject_lat"]))
    check("off 日志无「插话切断」", "插话切断" not in off["plog"])
    check("off 段2 仍带插话（段间取）",
          len(off["recs"]) == 2
          and "请改讲黄河" in ((off["recs"][1]["body"].get("messages") or [{}])[-1]
                              .get("content") or ""),
          len(off["recs"]))
    check("off 客户端完整收尾（stop + [DONE]）",
          off["fins"] == ["stop"] and off["done"], (off["fins"], off["done"]))

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nBARGE E2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
