# -*- coding: utf-8 -*-
"""开思考对比：duplex 段token = 80 / 160 / 320（同一 prompt、同一模型 qwen3.8-flash）。

条件：thinking.json level=high（3.56 起云端路由也管 → 出站 enable_thinking=true +
reasoning_effort=high）；routing.json duplex.enabled=true；send_policy=passthrough。
量：总耗时、段数、正文字数、总 token（stream_options include_usage 的 usage 累加）。
"""
import json
import os
import socket
import subprocess
import sys
import time
import http.client

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
APP = os.path.join(ROOT, "app")
PROXY_PORT = 18198
CHUNKS = [80, 160, 320]
PROMPT = "请用大约 500 字介绍一下长江的地理、历史与生态。"

results = []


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
    txt = ""
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    done = False
    for ln in raw.split(b"\n"):
        ln = ln.strip()
        if not ln.startswith(b"data:"):
            continue
        p = ln[5:].strip()
        if p == b"[DONE]":
            done = True
            continue
        try:
            o = json.loads(p.decode("utf-8"))
        except Exception:
            continue
        for c in o.get("choices") or []:
            d = c.get("delta") or {}
            if isinstance(d.get("content"), str):
                txt += d["content"]
        u = o.get("usage")
        if isinstance(u, dict):
            usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
            usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
    return txt, usage, done


def main():
    with open(os.path.join(APP, "profiles.json"), encoding="utf-8") as f:
        profiles = json.load(f)
    t = None
    for x in profiles:
        if x.get("model") == "qwen3.8-flash" and "token-plan" in (x.get("name") or ""):
            t = x
            break
    if not t:
        print("no profile"); return 2
    catalog = [{"id": t["model"], "base_url": t["base_url"],
                "api_key": t.get("api_key") or "", "extra_json": "",
                "max_think": 0}]

    routing = os.path.join(HERE, "scan357_routing.json")
    think = os.path.join(HERE, "scan357_thinking.json")
    with open(think, "w", encoding="utf-8") as f:
        json.dump({"level": "high"}, f)

    def write_routing(chunk):
        with open(routing, "w", encoding="utf-8") as f:
            json.dump({"send_policy": "passthrough", "takeover": False,
                       "chat_archive": False, "hide_thinking": False,
                       "duplex": {"enabled": True, "chunk_tokens": chunk,
                                  "max_chunks": 40}}, f)

    write_routing(CHUNKS[0])
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:8080",
        "PROXY_MODEL_CATALOG": json.dumps(catalog, ensure_ascii=False),
        "PROXY_ROUTING_FILE": routing,
        "PROXY_THINKING_FILE": think,
        "PROXY_CACHE_DIR": os.path.join(HERE, "scan357_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "scan357_sessions"),
        "PROXY_STATS": os.path.join(HERE, "scan357-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "scan357-kpi.jsonl"),
        "PROXY_LOG": os.path.join(HERE, "scan357-proxy.log"),
        "PROXY_DUMP_DIR": os.path.join(HERE, "scan357_dumps"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "scan357-stdout.log"), "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return 2
        time.sleep(0.3)

        prev_rounds = 0
        for ci, chunk in enumerate(CHUNKS):
            write_routing(chunk)
            time.sleep(0.05)
            sysm = "你是测试助手，这是第%d组。" % ci   # 每组独立会话（ckey 不同）
            body = {"model": "qwen3.8-flash", "stream": True,
                    "stream_options": {"include_usage": True},
                    "messages": [{"role": "system", "content": sysm},
                                 {"role": "user", "content": PROMPT}]}
            conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=1800)
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            t0 = time.time()
            conn.request("POST", "/v1/chat/completions", data,
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            raw = r.read()
            dt = time.time() - t0
            conn.close()
            txt, usage, done = parse_sse(raw)
            try:
                with open(os.path.join(HERE, "scan357-proxy.log"), encoding="utf-8",
                          errors="ignore") as _lf:
                    _lc = _lf.read().count("duplex 段")
            except OSError:
                _lc = 0
            rounds = _lc - prev_rounds
            prev_rounds = _lc
            results.append({"chunk": chunk, "sec": round(dt, 1),
                            "chars": len(txt), "rounds": rounds, "done": done,
                            "pt": usage["prompt_tokens"],
                            "ct": usage["completion_tokens"],
                            "status": r.status})
            print("== chunk=%d  sec=%.1f  chars=%d  rounds=%d  done=%s  prompt_tok=%d completion_tok=%d" % (
                chunk, dt, len(txt), rounds, done,
                usage["prompt_tokens"], usage["completion_tokens"]))
            if r.status != 200:
                print("  status", r.status, raw[:300])
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        logf.close()

    with open(os.path.join(HERE, "scan357_result.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    print("\nSAMMARY")
    for r in results:
        print(r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
