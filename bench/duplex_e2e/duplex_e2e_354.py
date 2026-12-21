# -*- coding: utf-8 -*-
"""端到端验证 3.55：duplex 切片时钟（按正文 token 切段，思考不关也能跑）。

场景：mock 上游先吐 reasoning_content（思考），再无限吐正文（每次 1 字），
     直到代理按「正文 token >= chunk_tokens」主动关连接切段；
     代理随后带 assistant(已说) + 插话 note 续写第 2 段；mock 第 2 段回短句停。
验收：
  - 出现思考 delta（reasoning_content）被转发给客户端，且不会因为没正文就断
  - 上游没被塞小 max_tokens（旧 3.54 的 max_tokens 切段已撤）
  - 第 2 段带 assistant(已说) + [longctx:duplex] 用户在你说话时插话：请改讲黄河
  - 客户端一条 SSE：中间 finish_reason 清掉，结尾 stop + [DONE]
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
MOCK_PORT = 18280
PROXY_PORT = 18282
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
            records.append(body)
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
                # 第一段：先思考（3 个 reasoning delta，无正文）
                for i in range(3):
                    wline({"id": "c0", "object": "chat.completion.chunk",
                           "model": "mock-model",
                           "choices": [{"index": 0,
                                        "delta": {"reasoning_content": "想一想%d。" % i},
                                        "finish_reason": None}]})
                    time.sleep(0.05)
                # 然后无限吐正文，等代理切段（关连接）
                for i in range(2000):
                    wline({"id": "c0", "object": "chat.completion.chunk",
                           "model": "mock-model",
                           "choices": [{"index": 0,
                                        "delta": {"content": "字"},
                                        "finish_reason": None}]})
                    time.sleep(0.01)
            else:
                # 第二段：短答 + stop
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

    routing = os.path.join(HERE, "routing_duplex.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 10}}, f)

    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "duplex_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "duplex_sessions"),
        "PROXY_STATS": os.path.join(HERE, "duplex-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "duplex-kpi.jsonl"),
        "PROXY_LOG": os.path.join(HERE, "duplex-proxy.log"),
        "PROXY_DUMP_DIR": os.path.join(HERE, "duplex_dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "duplex_no_thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "duplex-proxy-stdout.log"), "w",
                encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)

    try:
        if not wait_port(PROXY_PORT) or not wait_port(MOCK_PORT):
            print("proxy/mock did not start"); return 2
        time.sleep(0.3)

        sysm = "你是测试助手。"
        oldq = "请介绍一下长江。"
        req_msgs = [{"role": "system", "content": sysm},
                    {"role": "user", "content": oldq}]

        conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=120)
        body = json.dumps({"model": "mock-model", "stream": True,
                           "messages": req_msgs}, ensure_ascii=False).encode()
        conn.request("POST", "/v1/chat/completions", body,
                     {"Content-Type": "application/json"})
        resp = conn.getresponse()
        status = resp.status

        raw = b""
        injected = False
        while True:
            ch = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
            if not ch:
                break
            raw += ch
            if not injected and raw.count("字".encode("utf-8")) >= 8:
                c2 = http.client.HTTPConnection("127.0.0.1", PROXY_PORT,
                                                timeout=10)
                ib = json.dumps({"conv": req_msgs[:2],
                                 "text": "请改讲黄河"}).encode()
                c2.request("POST", "/proxy/duplex/inject", ib,
                           {"Content-Type": "application/json"})
                r2 = c2.getresponse()
                inj_body = r2.read()
                c2.close()
                injected = True
                print("inject resp:", r2.status, inj_body.decode("utf-8", "replace"))
        conn.close()

        objs, done = parse_sse(raw)
        txt = "".join((c.get("delta") or {}).get("content") or ""
                      for o in objs for c in (o.get("choices") or []))
        reas = "".join((c.get("delta") or {}).get("reasoning_content") or ""
                       for o in objs for c in (o.get("choices") or []))
        fins = [c.get("finish_reason") for o in objs
                for c in (o.get("choices") or []) if c.get("finish_reason")]

        with lock:
            recs = list(records)
        print("client status=%s len(txt)=%d len(rea)=%d fins=%s done=%s" % (
            status, len(txt), len(reas), fins, done))
        print("txt tail:", txt[-60:])
        for i, r in enumerate(recs):
            m = r.get("messages") or []
            print("  rec%d: max_tokens=%s n_msgs=%d last=%r" % (
                i, r.get("max_tokens"), len(m),
                str((m[-1] or {}).get("content"))[:120] if m else ""))

        check("上游收到 2 段请求", len(recs) == 2, len(recs))
        check("未向 max_tokens 注入小预算（旧切法已撤）",
              "max_tokens" not in recs[0] and "max_completion_tokens" not in recs[0],
              recs[0].get("max_tokens"))
        check("客户端收到 reasoning_content（思考被转发）",
              len(reas) > 0 and "想一想0" in reas, reas[:80])
        if len(recs) == 2:
            m2 = recs[1].get("messages") or []
            check("第2段带 assistant(已说) + 插话 note",
                  len(m2) == 4 and m2[2].get("role") == "assistant"
                  and "字" in (m2[2].get("content") or "")
                  and "[longctx:duplex]" in (m2[-1].get("content") or "")
                  and "请改讲黄河" in (m2[-1].get("content") or ""),
                  str(m2[-1].get("content"))[:200])
        check("client 正文含切段前片段与第2段尾巴",
              txt.count("字") >= 8 and "收尾。" in txt, txt[:80])
        check("finish_reason 只剩 stop", fins == ["stop"], fins)
        check("客户端有 [DONE]", done)
        with open(os.path.join(HERE, "duplex-proxy.log"), encoding="utf-8",
                  errors="ignore") as f:
            plog = f.read()
        check("日志有 duplex 段1 完（切段）+ 插话",
              "duplex 段1 完（切段）" in plog and "插话" in plog, plog[-400:])
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        srv.shutdown()
        logf.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nDUPLEX E2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
