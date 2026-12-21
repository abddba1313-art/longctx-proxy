# -*- coding: utf-8 -*-
"""5.2.1 端到端：双工切片档 = duplex 开 + send_policy=interrupt。
请求1（duplex 流式）中途，同会话发请求2 → 代理掐断在途 duplex 流、把旧问+已说片段
并入请求2 → 请求2 以 duplex 方式跑完（finish=stop）。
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
MOCK_PORT = 18290
PROXY_PORT = 18292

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
                for i in range(600):
                    wline({"id": "c0", "object": "chat.completion.chunk",
                           "model": "mock-model",
                           "choices": [{"index": 0, "delta": {"content": "字"},
                                        "finish_reason": None}]})
                    time.sleep(0.02)
            else:
                wline({"id": "c1", "object": "chat.completion.chunk",
                       "model": "mock-model",
                       "choices": [{"index": 0, "delta": {"content": "收到。"},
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
    res = []

    def check(name, cond, detail=""):
        res.append((name, bool(cond), detail))
        print(("PASS " if cond else "FAIL ") + name
              + ((" | " + str(detail)[:300]) if not cond else ""))

    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    routing = os.path.join(HERE, "routing_521.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "interrupt", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": 2000,
                              "max_chunks": 10}}, f)

    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "e521_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "e521_sessions"),
        "PROXY_STATS": os.path.join(HERE, "e521-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "e521-kpi.jsonl"),
        "PROXY_LOG": os.path.join(HERE, "e521-proxy.log"),
        "PROXY_DUMP_DIR": os.path.join(HERE, "e521_dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "e521_no_thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "e521-stdout.log"), "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT) or not wait_port(MOCK_PORT):
            print("not started"); return 2
        time.sleep(0.3)

        sysm = "你是测试助手。"
        oldq = "请介绍一下长江。"
        req1_msgs = [{"role": "system", "content": sysm},
                     {"role": "user", "content": oldq}]

        # 请求1：后台跑（duplex 流）
        bag1 = {}

        def run1():
            conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=120)
            body = json.dumps({"model": "mock-model", "stream": True,
                               "messages": req1_msgs}, ensure_ascii=False).encode()
            conn.request("POST", "/v1/chat/completions", body,
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            raw = r.read()
            bag1["raw"] = raw
            conn.close()

        t1 = threading.Thread(target=run1)
        t1.start()

        # 等请求1 收到一些正文（几条 data 行）
        time.sleep(1.2)

        # 请求2：同会话新消息 → 应触发 interrupt（掐断请求1 + 合并旧问/已说片段）
        req2_msgs = [{"role": "system", "content": sysm},
                     {"role": "user", "content": oldq},
                     {"role": "assistant", "content": "字字字"},
                     {"role": "user", "content": "改讲黄河。"}]
        conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=120)
        body2 = json.dumps({"model": "mock-model", "stream": True,
                            "messages": req2_msgs}, ensure_ascii=False).encode()
        conn.request("POST", "/v1/chat/completions", body2,
                     {"Content-Type": "application/json"})
        r2 = conn.getresponse()
        raw2 = r2.read()
        st2 = r2.status
        conn.close()
        t1.join(30)

        objs, done = parse_sse(raw2)
        txt2 = "".join((c.get("delta") or {}).get("content") or ""
                       for o in objs for c in (o.get("choices") or []))
        fins = [c.get("finish_reason") for o in objs
                for c in (o.get("choices") or []) if c.get("finish_reason")]
        with lock:
            recs = list(records)
        print("req2 status=%s text=%r fins=%s done=%s" % (st2, txt2, fins, done))
        print("mock calls:", len(recs))
        for i, r in enumerate(recs):
            m = r.get("messages") or []
            print("  rec%d n=%d last=%r" % (
                i, len(m), str((m[-1] or {}).get("content"))[:150] if m else ""))

        check("mock 收到 2 次上游请求", len(recs) == 2, len(recs))
        if len(recs) == 2:
            m2 = recs[1].get("messages") or []
            last = str((m2[-1] or {}).get("content") or "") if m2 else ""
            check("请求2 带 [longctx:interrupt] 标记", "[longctx:interrupt]" in last)
            check("请求2 带旧问原文", oldq in last)
            check("请求2 带已说片段（字字）", "字字" in last, last[-200:])
            check("请求2 带 3.53 已说片段说明", "你在被中断前已经输出" in last)
        check("请求2 正常收尾（stop + [DONE]）", fins == ["stop"] and done,
              (fins, done))
        check("请求2 有正文回答", "收到。" in txt2, txt2[:80])
        with open(os.path.join(HERE, "e521-proxy.log"), encoding="utf-8",
                  errors="ignore") as f:
            plog = f.read()
        check("日志有 掐断在途 + 旧问并入新消息尾部 + 已说片段",
              "发送策略 interrupt：掐断在途" in plog
              and "旧问并入新消息尾部" in plog and "已说片段" in plog,
              plog[-400:])
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        srv.shutdown()
        logf.close()

    npass = sum(1 for _, ok, _ in res if ok)
    print("\nE2E 5.2.1: %d passed, %d failed" % (npass, len(res) - npass))
    return 0 if npass == len(res) else 1


if __name__ == "__main__":
    sys.exit(main())
