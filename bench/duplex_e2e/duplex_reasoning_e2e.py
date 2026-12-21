# -*- coding: utf-8 -*-
"""3.62 端到端：duplex 思考跨段复用（keep_reasoning，云端有效的文本方式）。

场景（chunk_tokens=30）：
  mock 段1 先吐 reasoning_content「先想一下长江的要点。」，再每 10ms 吐 1 字正文到切段；段2 短答 stop。
  - keep_reasoning=true：段2 请求的续写 note 含「你上一段已经思考过」+ 上段思考文本。
  - keep_reasoning=false（默认）：note 不含该段。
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
MOCK_PORT = 18340
PROXY_PORT = 18342
CHUNK = 30
REASON = "先想一下长江的要点。"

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
                wline({"id": "c0", "object": "chat.completion.chunk",
                       "model": "mock-model",
                       "choices": [{"index": 0,
                                    "delta": {"reasoning_content": REASON},
                                    "finish_reason": None}]})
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


def run_case(keep_reasoning):
    with lock:
        records.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tag = "on" if keep_reasoning else "off"
    routing = os.path.join(HERE, "routing_reasoning_%s.json" % tag)
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 10,
                              "keep_reasoning": keep_reasoning}}, f)
    logp = os.path.join(HERE, "reasoning-%s-proxy.log" % tag)
    try:
        os.remove(logp)
    except FileNotFoundError:
        pass
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "reasoning_%s_cache" % tag),
        "PROXY_SESS_DIR": os.path.join(HERE, "reasoning_%s_sessions" % tag),
        "PROXY_STATS": os.path.join(HERE, "reasoning-%s-stats.json" % tag),
        "PROXY_KPI": os.path.join(HERE, "reasoning-%s-kpi.jsonl" % tag),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "reasoning_%s_dumps" % tag),
        "PROXY_THINKING_FILE": os.path.join(HERE, "reasoning_%s_thinking.json" % tag),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "reasoning-%s-stdout.log" % tag), "w",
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
        note = ""
        if len(recs) >= 2:
            ms = recs[1]["body"].get("messages") or []
            if ms:
                note = ms[-1].get("content") or ""
        out = {"recs": recs, "txt": txt, "fins": fins, "done": done,
               "note": note}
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
    for tag, r in (("reasoning on", on), ("reasoning off", off)):
        print("--- %s: recs=%d fins=%s done=%s note_has_reason=%s" % (
            tag, len(r["recs"]), r["fins"], r["done"],
            "你上一段已经思考过" in r["note"]))

    check("on 段数=2", len(on["recs"]) == 2, len(on["recs"]))
    check("on 段2 note 带上一段思考（节选）",
          "你上一段已经思考过" in on["note"] and REASON in on["note"],
          on["note"][-160:])
    check("on 客户端完整收尾", on["fins"] == ["stop"] and on["done"],
          (on["fins"], on["done"]))
    check("off 段数=2", len(off["recs"]) == 2, len(off["recs"]))
    check("off 段2 note 不带上一段思考",
          "你上一段已经思考过" not in off["note"], off["note"][-120:])
    check("off 客户端完整收尾", off["fins"] == ["stop"] and off["done"],
          (off["fins"], off["done"]))

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nREASONING E2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
