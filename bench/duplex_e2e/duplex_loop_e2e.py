# -*- coding: utf-8 -*-
"""3.60 端到端：循环护栏接进 duplex（段内重复→切段、剔除重复尾、下一段带不要重复）。

场景（chunk_tokens=200, chunk_slack=24）：
  mock 段1 先吐 "开头正常内容。"（7 字），然后无限重复 16 字周期
  "一二三四五六七八九十甲乙丙丁戊己庚辛"（每 5ms 一字）。
  - loop guard 开（默认）：重复满 3 次（约 55 字）时切段，剔除重复尾（all_text 剩 7+16=23 字），
    下一段 note 带「上一段出现重复循环」；日志含「循环切断」。
  - loop guard 关（PROXY_LOOP_GUARD=0）：不提前切，跑到 chunk 阈值（~167 字）才切，
    日志无「循环切断」，all_text 保留多次重复。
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
MOCK_PORT = 18320
PROXY_PORT = 18322
CHUNK = 200
SLACK = 24
CYCLE = "一二三四五六七八九十甲乙丙丁戊己庚辛"  # 16 字
PREFIX = "开头正常内容。"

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
                text = PREFIX + CYCLE * 20
                for ch in text:
                    wline({"id": "c0", "object": "chat.completion.chunk",
                           "model": "mock-model",
                           "choices": [{"index": 0,
                                        "delta": {"content": ch},
                                        "finish_reason": None}]})
                    time.sleep(0.005)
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


def run_case(loop_guard):
    with lock:
        records.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tag = "on" if loop_guard else "off"
    routing = os.path.join(HERE, "routing_loop_%s.json" % tag)
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 5, "barge_in": True,
                              "sentence_boundary": True, "chunk_slack": SLACK}},
                  f)
    logp = os.path.join(HERE, "loop-%s-proxy.log" % tag)
    try:
        os.remove(logp)
    except FileNotFoundError:
        pass
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "loop_%s_cache" % tag),
        "PROXY_SESS_DIR": os.path.join(HERE, "loop_%s_sessions" % tag),
        "PROXY_STATS": os.path.join(HERE, "loop-%s-stats.json" % tag),
        "PROXY_KPI": os.path.join(HERE, "loop-%s-kpi.jsonl" % tag),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "loop_%s_dumps" % tag),
        "PROXY_THINKING_FILE": os.path.join(HERE, "loop_%s_thinking.json" % tag),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
        "PROXY_LOOP_GUARD": "1" if loop_guard else "0",
    })
    logf = open(os.path.join(HERE, "loop-%s-stdout.log" % tag), "w",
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
        while True:
            ch = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
            if not ch:
                break
            raw += ch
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
        seg1_chars = None
        for ln in plog.splitlines():
            if "duplex 段1 完" in ln and "已说" in ln:
                try:
                    seg1_chars = int(ln.split("已说 ")[1].split(" 字")[0])
                except Exception:
                    pass
        assistant = ""
        note = ""
        if len(recs) >= 2:
            ms = recs[1]["body"].get("messages") or []
            for m in ms:
                if m.get("role") == "assistant":
                    assistant = m.get("content") or ""
            if ms:
                note = ms[-1].get("content") or ""
        out = {"recs": recs, "txt": txt, "fins": fins, "done": done,
               "plog": plog, "seg1_chars": seg1_chars,
               "assistant": assistant, "note": note}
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
    for tag, r in (("loop on", on), ("loop off", off)):
        print("--- %s: seg1_chars=%s recs=%d fins=%s done=%s asst_len=%d" % (
            tag, r["seg1_chars"], len(r["recs"]), r["fins"], r["done"],
            len(r["assistant"])))

    check("on 段数=2", len(on["recs"]) == 2, len(on["recs"]))
    check("on 重复满 3 次提前切（段1 字数 < 阈值字数 167）",
          on["seg1_chars"] is not None and on["seg1_chars"] < 167,
          on["seg1_chars"])
    check("on 日志含「循环切断」", "循环切断" in on["plog"])
    check("on 下一段 assistant 已剔除重复尾（= 前缀 + 周期×1）",
          on["assistant"] == PREFIX + CYCLE, len(on["assistant"]))
    check("on 下一段 note 带「上一段出现重复循环」",
          "上一段出现重复循环" in on["note"], on["note"][-120:])
    check("on 客户端完整收尾", on["fins"] == ["stop"] and on["done"],
          (on["fins"], on["done"]))

    check("off 日志无「循环切断」", "循环切断" not in off["plog"])
    check("off 跑到 chunk 阈值才切（段1 字数 ≥ 160）",
          off["seg1_chars"] is not None and off["seg1_chars"] >= 160,
          off["seg1_chars"])
    check("off 下一段 assistant 保留多次重复（未剔除）",
          off["assistant"].count(CYCLE) >= 3,
          off["assistant"].count(CYCLE))
    check("off 客户端完整收尾", off["fins"] == ["stop"] and off["done"],
          (off["fins"], off["done"]))

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nLOOP E2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
