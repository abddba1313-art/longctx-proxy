# -*- coding: utf-8 -*-
"""端到端验证 3.53 改动①：interrupt 合并带上「已说片段」。

结构：
  客户端(两个并发请求) -> 代理 18182 -> mock 上游 18180（慢速 SSE）
  请求1 流到一半时发请求2（同会话：messages[:2] 相同）→ 代理掐断1 → 合并
  请求2 的请求体应含 [longctx:interrupt] + 旧问 + 请求1 已输出的部分片段。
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
MOCK_PORT = 18180
PROXY_PORT = 18182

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
        text_all = json.dumps(body.get("messages", []), ensure_ascii=False)
        with lock:
            records.append(body)
        slow = "[longctx:interrupt]" not in text_all  # 第一次请求=慢；被合并后的=快
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            nch = 12 if slow else 3
            for i in range(nch):
                delta = ("片段%d。" % (i + 1)) if slow else ("回答%d。" % (i + 1))
                obj = {"id": "x", "object": "chat.completion.chunk",
                       "choices": [{"index": 0, "delta": {"content": delta}}]}
                data = ("data: " + json.dumps(obj, ensure_ascii=False)
                        + "\n\n").encode("utf-8")
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                self.wfile.flush()
                if slow:
                    time.sleep(0.35)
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


def sse_text(raw: bytes) -> str:
    out = []
    for ln in raw.split(b"\n"):
        ln = ln.strip()
        if not ln.startswith(b"data:"):
            continue
        p = ln[5:].strip()
        if not p or p == b"[DONE]":
            continue
        try:
            o = json.loads(p.decode("utf-8"))
            for ch in o.get("choices") or []:
                d = (ch.get("delta") or {}).get("content")
                if d:
                    out.append(d)
        except Exception:
            pass
    return "".join(out)


def stream_request(messages, bag):
    conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=60)
    body = json.dumps({"model": "mock-model", "stream": True,
                       "messages": messages}, ensure_ascii=False).encode("utf-8")
    t0 = time.time()
    conn.request("POST", "/v1/chat/completions", body,
                 {"Content-Type": "application/json"})
    r = conn.getresponse()
    raw = b""
    while True:
        ch = r.read1(4096) if hasattr(r, "read1") else r.read(4096)
        if not ch:
            break
        raw += ch
    conn.close()
    bag["text"] = sse_text(raw)
    bag["elapsed"] = time.time() - t0
    bag["status"] = r.status


def main():
    results = []

    def check(name, cond, detail=""):
        results.append((name, bool(cond), detail))
        print(("PASS " if cond else "FAIL ") + name + (" | " + str(detail)[:200] if not cond else ""))

    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    routing = os.path.join(HERE, "routing.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "interrupt", "takeover": False,
                   "chat_archive": False, "hide_thinking": False}, f)

    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "sessions"),
        "PROXY_STATS": os.path.join(HERE, "proxy-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "kpi.jsonl"),
        "PROXY_LOG": os.path.join(HERE, "proxy.log"),
        "PROXY_DUMP_DIR": os.path.join(HERE, "dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "proxy-stdout.log"), "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return 2
        if not wait_port(MOCK_PORT):
            print("mock did not start"); return 2
        time.sleep(0.3)

        sysm = "你是测试助手。"
        oldq = "旧问：请解释一下 alpha 和 beta 的区别。"
        req1 = [{"role": "system", "content": sysm},
                {"role": "user", "content": oldq}]
        newq = "新问：更正，我要问 gamma 的用法。"
        req2 = [{"role": "system", "content": sysm},
                {"role": "user", "content": oldq},
                {"role": "assistant", "content": "片段1。片段2。"},
                {"role": "user", "content": newq}]

        bag1 = {}
        t1 = threading.Thread(target=stream_request, args=(req1, bag1))
        t1.start()
        time.sleep(1.3)                      # 让请求1流出几段
        bag2 = {}
        stream_request(req2, bag2)
        t1.join(20)

        print("req1 status=%s elapsed=%.2f text=%r" % (
            bag1.get("status"), bag1.get("elapsed", -1), bag1.get("text", "")[:200]))
        print("req2 status=%s elapsed=%.2f text=%r" % (
            bag2.get("status"), bag2.get("elapsed", -1), bag2.get("text", "")[:200]))
        print("mock saw %d requests" % len(records))

        with lock:
            recs = list(records)
        try:
            with open(os.path.join(HERE, "records.json"), "w", encoding="utf-8") as _f:
                json.dump(recs, _f, ensure_ascii=False, indent=1)
            for _i, _r in enumerate(recs):
                _m = _r.get("messages") or []
                print("rec%d: n=%d last=%r" % (
                    _i, len(_m),
                    (str(_m[-1].get("content")) if _m else "")[:300]))
        except Exception as _e:
            print("dump records failed:", _e)
        check("mock 收到 2 个请求", len(recs) == 2, len(recs))
        if len(recs) == 2:
            b2 = json.dumps(recs[1].get("messages", []), ensure_ascii=False)
            check("请求2 带 [longctx:interrupt] 标记", "[longctx:interrupt]" in b2)
            check("请求2 带旧问原文", oldq in b2)
            check("请求2 带已说片段（片段1/2/3 至少一个）",
                  any(("片段%d" % i) in b2 for i in (1, 2, 3)), b2[-300:])
            check("请求2 带 3.53 已说片段说明", "已经输出、用户已经看到" in b2)
        check("请求1 被掐断（没拿到完整 12 段）",
              bag1.get("text", "").count("片段") < 12,
              bag1.get("text", "")[:200])
        check("请求2 正常拿到回答", "回答1" in bag2.get("text", ""))
        with open(os.path.join(HERE, "proxy.log"), encoding="utf-8",
                  errors="ignore") as f:
            plog = f.read()
        check("proxy 日志有「旧问并入新消息尾部 … 已说片段 N 字」",
              "旧问并入新消息尾部" in plog and "已说片段" in plog)
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        srv.shutdown()
        logf.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nE2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
