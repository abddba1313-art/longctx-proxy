# -*- coding: utf-8 -*-
"""3.63 端到端：duplex 指标埋点——会话实况 proxy-stats.json 里出现 duplex 指标。

场景（chunk_tokens=30）：
  mock 段1 每 10ms 吐 1 字到切段；中途 inject「请改讲黄河」；段2 短答 stop。
验收：stats 的会话实况带 duplex 字段（n_segments=2、seg_s 2 个、inject_to_next_s 有值、
      repeat_rate_4gram / output_chars / cache_hit_tokens 在），客户端完整收尾。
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
MOCK_PORT = 18350
PROXY_PORT = 18352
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


def main():
    results = []

    def check(name, cond, detail=""):
        results.append((name, bool(cond), detail))
        print(("PASS " if cond else "FAIL ") + name
              + ((" | " + str(detail)[:300]) if not cond else ""))

    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    routing = os.path.join(HERE, "routing_metrics363.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 10}}, f)
    statsp = os.path.join(HERE, "metrics363-stats.json")
    try:
        os.remove(statsp)
    except FileNotFoundError:
        pass
    logp = os.path.join(HERE, "metrics363-proxy.log")
    try:
        os.remove(logp)
    except FileNotFoundError:
        pass
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "metrics363_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "metrics363_sessions"),
        "PROXY_STATS": statsp,
        "PROXY_KPI": os.path.join(HERE, "metrics363-kpi.jsonl"),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "metrics363_dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "metrics363_thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "metrics363-stdout.log"), "w",
                encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT) or not wait_port(MOCK_PORT):
            print("proxy/mock did not start"); return 2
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
                injected = True
        conn.close()
        objs, done = parse_sse(raw)
        txt = "".join((c.get("delta") or {}).get("content") or ""
                      for o in objs for c in (o.get("choices") or []))
        fins = [c.get("finish_reason") for o in objs
                for c in (o.get("choices") or []) if c.get("finish_reason")]
        time.sleep(0.5)
        stats = {}
        try:
            stats = json.load(open(statsp, encoding="utf-8"))
        except Exception as exc:
            print("stats read fail:", exc)
        convs = stats.get("conversations") or []
        dx = None
        for c in convs:
            if isinstance(c, dict) and isinstance(c.get("duplex"), dict):
                dx = c["duplex"]
                break
        print("stats duplex:", json.dumps(dx, ensure_ascii=False))
        check("stats 有 duplex 指标", dx is not None, str(list(stats))[:120])
        if dx:
            check("n_segments=2", dx.get("n_segments") == 2, dx.get("n_segments"))
            check("seg_s 有 2 个耗时", len(dx.get("seg_s") or []) == 2,
                  dx.get("seg_s"))
            check("total_s > 0", (dx.get("total_s") or 0) > 0, dx.get("total_s"))
            check("inject_to_next_s 有值",
                  dx.get("inject_to_next_s") is not None
                  and dx["inject_to_next_s"] >= 0, dx.get("inject_to_next_s"))
            check("repeat_rate_4gram 在", "repeat_rate_4gram" in dx,
                  dx.get("repeat_rate_4gram"))
            check("output_chars > 0", (dx.get("output_chars") or 0) > 0,
                  dx.get("output_chars"))
            check("cache_hit_tokens 键在", "cache_hit_tokens" in dx,
                  dx.get("cache_hit_tokens"))
        check("客户端完整收尾", fins == ["stop"] and done, (fins, done))
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        srv.shutdown()
        logf.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nMETRICS E2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
