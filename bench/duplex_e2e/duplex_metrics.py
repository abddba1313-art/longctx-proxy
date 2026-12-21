# -*- coding: utf-8 -*-
"""步骤 0 基线测量：duplex 段数 / 段耗时 / 插话→下一段延迟 / 重复率 / 总时长。

用法：
  python -X utf8 duplex_metrics.py          # mock 上游
  python -X utf8 duplex_metrics.py --cloud  # 云端 qwen3.8-flash（token-plan）

口径：
  - 段数 = mock/上游收到的 duplex 段请求数（mock 模式）或日志里 duplex 段N 完 的行数
  - 段耗时 = 该段完成时刻（proxy 日志行首时间） - 该段请求到达时刻
  - 插话→下一段延迟 = 下一段请求到达时刻 - inject 返回时刻（含当前段剩余生成时间）
  - 重复率 = 1 - unique_4gram / total_4gram（按字符）
  - cache 命中 token = mock 无（记 null）；云端从 dump/usage 取
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
APP = os.path.join(ROOT, "app")
MOCK_PORT = 18290
PROXY_PORT = 18292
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
        t_arr = time.time()
        with lock:
            records.append({"t": t_arr, "body": body})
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
                for i in range(3):
                    wline({"id": "c0", "object": "chat.completion.chunk",
                           "model": "mock-model",
                           "choices": [{"index": 0,
                                        "delta": {"reasoning_content": "想一想%d。" % i},
                                        "finish_reason": None}]})
                    time.sleep(0.05)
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


def repeat_rate(txt: str, n: int = 4) -> float:
    if len(txt) < n + 1:
        return 0.0
    grams = [txt[i:i + n] for i in range(len(txt) - n + 1)]
    return round(1.0 - len(set(grams)) / len(grams), 4)


def log_times(path: str):
    """解析 proxy 日志：每行行首时间戳 + duplex 段N 完 的行。"""
    out = []
    pat = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}).*duplex 段(\d+) 完")
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for ln in f:
                m = pat.match(ln)
                if m:
                    t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
                    out.append((int(m.group(2)), t, ln.strip()))
    except FileNotFoundError:
        pass
    return out


def run_mock():
    srv = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    routing = os.path.join(HERE, "routing_metrics_mock.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 10}}, f)

    logp = os.path.join(HERE, "metrics-mock-proxy.log")
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:%d" % MOCK_PORT,
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "metrics_mock_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "metrics_mock_sessions"),
        "PROXY_STATS": os.path.join(HERE, "metrics-mock-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "metrics-mock-kpi.jsonl"),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "metrics_mock_dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "metrics_mock_thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    try:
        os.remove(logp)
    except FileNotFoundError:
        pass
    logf = open(os.path.join(HERE, "metrics-mock-stdout.log"), "w",
                encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    res = {}
    try:
        if not wait_port(PROXY_PORT) or not wait_port(MOCK_PORT):
            print("proxy/mock did not start"); return None
        time.sleep(0.3)
        req_msgs = [{"role": "system", "content": "你是测试助手。"},
                    {"role": "user", "content": "请介绍一下长江。"}]
        t_start = time.time()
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
            if not injected and raw.count("字".encode("utf-8")) >= 8:
                c2 = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=10)
                ib = json.dumps({"conv": req_msgs[:2],
                                 "text": "请改讲黄河"}).encode()
                c2.request("POST", "/proxy/duplex/inject", ib,
                           {"Content-Type": "application/json"})
                r2 = c2.getresponse()
                r2.read()
                c2.close()
                t_inject = time.time()
                injected = True
        conn.close()
        t_end = time.time()

        objs, done = parse_sse(raw)
        txt = "".join((c.get("delta") or {}).get("content") or ""
                      for o in objs for c in (o.get("choices") or []))
        with lock:
            recs = list(records)
        segs = log_times(logp)
        seg_dur = []
        for i, r in enumerate(recs):
            done_t = next((t for (n, t, _l) in segs if n == i + 1), None)
            if done_t:
                seg_dur.append(round(done_t - r["t"], 3))
        inject_lat = None
        if t_inject is not None and len(recs) >= 2:
            inject_lat = round(recs[1]["t"] - t_inject, 3)
        res = {
            "mode": "mock", "chunk_tokens": CHUNK,
            "n_segments": len(recs),
            "total_s": round(t_end - t_start, 3),
            "seg_durations_s": seg_dur,
            "inject_to_next_segment_s": inject_lat,
            "repeat_rate_4gram": repeat_rate(txt),
            "cache_hit_tokens": None,
            "output_chars": len(txt),
            "done": done,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        srv.shutdown()
        logf.close()
    return res


def run_cloud():
    with open(os.path.join(APP, "profiles.json"), encoding="utf-8") as f:
        profiles = json.load(f)
    t = None
    for x in profiles:
        if x.get("model") == "qwen3.8-flash" and "token-plan" in (x.get("name") or ""):
            t = x
            break
    if not t:
        print("no qwen3.8-flash profile"); return None
    catalog = [{"id": t["model"], "base_url": t["base_url"],
                "api_key": t.get("api_key") or "",
                "extra_json": json.dumps({"enable_thinking": True}),
                "max_think": 0}]
    chunk = 80
    routing = os.path.join(HERE, "routing_metrics_cloud.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": chunk,
                              "max_chunks": 40}}, f)
    logp = os.path.join(HERE, "metrics-cloud-proxy.log")
    dumpd = os.path.join(HERE, "metrics_cloud_dumps")
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:8080",
        "PROXY_MODEL_CATALOG": json.dumps(catalog, ensure_ascii=False),
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "metrics_cloud_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "metrics_cloud_sessions"),
        "PROXY_STATS": os.path.join(HERE, "metrics-cloud-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "metrics-cloud-kpi.jsonl"),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": dumpd,
        "PROXY_THINKING_FILE": os.path.join(HERE, "metrics_cloud_thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    try:
        os.remove(logp)
    except FileNotFoundError:
        pass
    shutil.rmtree(dumpd, ignore_errors=True)
    logf = open(os.path.join(HERE, "metrics-cloud-stdout.log"), "w",
                encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    res = {}
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return None
        time.sleep(0.3)
        req_msgs = [{"role": "system", "content": "你是测试助手，回答简洁。"},
                    {"role": "user",
                     "content": "请用大约 300 字介绍一下长江的地理、历史和生态。"}]
        t_start = time.time()
        conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=300)
        body = json.dumps({"model": "qwen3.8-flash", "stream": True,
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
            if not injected:
                objs, _ = parse_sse(raw)
                txt0 = "".join((c.get("delta") or {}).get("content") or ""
                               for o in objs for c in (o.get("choices") or []))
                if len(txt0) >= 30:
                    c2 = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=10)
                    ib = json.dumps({"conv": req_msgs[:2], "text": "请改讲黄河"}).encode()
                    c2.request("POST", "/proxy/duplex/inject", ib,
                               {"Content-Type": "application/json"})
                    r2 = c2.getresponse(); r2.read(); c2.close()
                    t_inject = time.time()
                    injected = True
        conn.close()
        t_end = time.time()
        objs, done = parse_sse(raw)
        txt = "".join((c.get("delta") or {}).get("content") or ""
                      for o in objs for c in (o.get("choices") or []))
        segs = log_times(logp)
        dump_times = sorted(os.path.getmtime(os.path.join(dp, fn))
                            for dp, _d, fs in os.walk(dumpd) for fn in fs)
        inject_lat = None
        if t_inject is not None:
            later = [x for x in dump_times if x >= t_inject - 0.05]
            if later:
                inject_lat = round(later[0] - t_inject, 3)
        seg_dur = []
        for (n, t, _l) in segs:
            prev = t_start if n == 1 else next(
                (t2 for (n2, t2, _l2) in segs if n2 == n - 1), t_start)
            seg_dur.append(round(t - prev, 3))
        res = {
            "mode": "cloud(qwen3.8-flash)", "chunk_tokens": chunk,
            "n_segments": len(segs),
            "total_s": round(t_end - t_start, 3),
            "seg_durations_s": seg_dur,
            "inject_to_next_segment_s": inject_lat,
            "repeat_rate_4gram": repeat_rate(txt),
            "cache_hit_tokens": None,
            "output_chars": len(txt),
            "done": done,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        logf.close()
    return res


def main():
    mode = "cloud" if "--cloud" in sys.argv else "mock"
    r = run_cloud() if mode == "cloud" else run_mock()
    if not r:
        return 2
    out = os.path.join(HERE, "duplex_metrics_result.json")
    prev = {}
    if os.path.exists(out):
        try:
            prev = json.load(open(out, encoding="utf-8"))
        except Exception:
            prev = {}
    prev[r["mode"]] = r
    json.dump(prev, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
