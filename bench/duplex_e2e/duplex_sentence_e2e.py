# -*- coding: utf-8 -*-
"""3.59 端到端：duplex 句边界切段（sentence_boundary + chunk_slack）。

场景（chunk_tokens=30, chunk_slack=24）：
  A 带标点 + sentence_boundary on：mock 段1 循环吐 "字字字字字字。"（句号在第 7/14/21/28 字符），
    到 chunk_tokens 时不在句末 → 等到下一个「。」才切。
  B 无标点 + sentence_boundary on：mock 只吐 "字" → 到 chunk_tokens+chunk_slack 强制切。
  C 带标点 + sentence_boundary off：到 chunk_tokens 立刻切（3.58 行为）。

验收：A 段1 以「。」结尾且字数 > C；B 段1 字数 > A 且受 slack 上限约束；C 段1 字数 < A。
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
MOCK_PORT = 18310
PROXY_PORT = 18312
CHUNK = 30
SLACK = 24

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
                seq = "字字字字字字。" if MOCK_PUNCT else "字"
                for i in range(2000):
                    wline({"id": "c0", "object": "chat.completion.chunk",
                           "model": "mock-model",
                           "choices": [{"index": 0,
                                        "delta": {"content": seq[i % len(seq)]},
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


MOCK_PUNCT = True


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


def run_case(punctuated, sentence_boundary):
    global MOCK_PUNCT
    MOCK_PUNCT = punctuated
    with lock:
        records.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tag = ("p" if punctuated else "n") + ("1" if sentence_boundary else "0")
    routing = os.path.join(HERE, "routing_sentence_%s.json" % tag)
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 10,
                              "sentence_boundary": sentence_boundary,
                              "chunk_slack": SLACK}}, f)
    logp = os.path.join(HERE, "sentence-%s-proxy.log" % tag)
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "sentence_%s_cache" % tag),
        "PROXY_SESS_DIR": os.path.join(HERE, "sentence_%s_sessions" % tag),
        "PROXY_STATS": os.path.join(HERE, "sentence-%s-stats.json" % tag),
        "PROXY_KPI": os.path.join(HERE, "sentence-%s-kpi.jsonl" % tag),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "sentence_%s_dumps" % tag),
        "PROXY_THINKING_FILE": os.path.join(HERE, "sentence_%s_thinking.json" % tag),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "sentence-%s-stdout.log" % tag), "w",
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
        seg1_text = ""
        if len(recs) >= 2:
            for m in (recs[1]["body"].get("messages") or []):
                if m.get("role") == "assistant":
                    seg1_text = m.get("content") or ""
        out = {"recs": recs, "txt": txt, "fins": fins, "done": done,
               "plog": plog, "seg1_chars": seg1_chars, "seg1_text": seg1_text}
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

    A = run_case(True, True)
    B = run_case(False, True)
    C = run_case(True, False)
    if not A or not B or not C:
        return 2

    for tag, r in (("A 带标点+句边界", A), ("B 无标点+句边界", B),
                   ("C 带标点+关句边界", C)):
        print("--- %s: seg1_chars=%s recs=%d fins=%s done=%s" % (
            tag, r["seg1_chars"], len(r["recs"]), r["fins"], r["done"]))

    check("A 段数=2", len(A["recs"]) == 2, len(A["recs"]))
    check("A 段1 以「。」结尾（等句末再切）",
          (A["seg1_text"] or "").endswith("。"), (A["seg1_text"] or "")[-10:])
    check("A 段1 字数 > C（句边界比阈值晚切）",
          A["seg1_chars"] is not None and C["seg1_chars"] is not None
          and A["seg1_chars"] > C["seg1_chars"],
          (A["seg1_chars"], C["seg1_chars"]))
    check("A 客户端完整收尾", A["fins"] == ["stop"] and A["done"],
          (A["fins"], A["done"]))

    check("B 段数=2", len(B["recs"]) == 2, len(B["recs"]))
    check("B 无标点 → 到 slack 上限强制切（字数 > A）",
          B["seg1_chars"] is not None and A["seg1_chars"] is not None
          and B["seg1_chars"] > A["seg1_chars"],
          (B["seg1_chars"], A["seg1_chars"]))
    check("B 段1 全是「字」（无句末标点可等）",
          (B["seg1_text"] or "").strip("字") == "",
          (B["seg1_text"] or "")[-10:])
    check("B 客户端完整收尾", B["fins"] == ["stop"] and B["done"],
          (B["fins"], B["done"]))

    check("C 段数=2", len(C["recs"]) == 2, len(C["recs"]))
    check("C 关句边界 → 阈值即切（字数 < A）",
          C["seg1_chars"] is not None and A["seg1_chars"] is not None
          and C["seg1_chars"] < A["seg1_chars"],
          (C["seg1_chars"], A["seg1_chars"]))
    check("C 客户端完整收尾", C["fins"] == ["stop"] and C["done"],
          (C["fins"], C["done"]))

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nSENTENCE E2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
