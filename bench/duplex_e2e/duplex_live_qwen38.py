# -*- coding: utf-8 -*-
"""实机实测（qwen3.8-flash）：长回答切段 + 中途插话（走独立代理端口 + PROXY_MODEL_CATALOG）。

8082 当前直发 model=qwen3.8-flash 会被上游 403（默认 key 无权），这里照云端 E2E 的老办法：
用 profiles.json 的「百炼 token-plan」qwen3.8-flash 条目做 PROXY_MODEL_CATALOG 路由。
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import http.client

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
APP = os.path.join(ROOT, "app")
PROXY_PORT = 18198
CHUNK = 320
SYS = "你是长文测试助手（duplex-live-test-qwen38-20261221）。"
USERQ = "请用大约 1000 字详细介绍长江的地理、历史、文化和生态，分四段写，每段约 250 字。"
INJECT = "请顺带对比一下黄河"


def wait_port(port, timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def parse(buf):
    txt = []
    for ln in buf.split(b"\n"):
        ln = ln.strip()
        if not ln.startswith(b"data:"):
            continue
        p = ln[5:].strip()
        if not p or p == b"[DONE]":
            continue
        try:
            o = json.loads(p.decode("utf-8"))
            for c in o.get("choices") or []:
                d = (c.get("delta") or {}).get("content")
                if d:
                    txt.append(d)
        except Exception:
            pass
    return "".join(txt)


def main():
    with open(os.path.join(APP, "profiles.json"), encoding="utf-8") as f:
        profiles = json.load(f)
    t = None
    for x in profiles:
        if x.get("model") == "qwen3.8-flash" and "token-plan" in (x.get("name") or ""):
            t = x
            break
    if not t:
        print("no qwen3.8-flash token-plan profile"); return 2
    catalog = [{"id": t["model"], "base_url": t["base_url"],
                "api_key": t.get("api_key") or "",
                "extra_json": json.dumps({"enable_thinking": True}),
                "max_think": 0}]

    routing = os.path.join(HERE, "routing_live_qwen38.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "interrupt", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 40}}, f)
    logp = os.path.join(HERE, "live-qwen38-proxy.log")
    try:
        os.remove(logp)
    except FileNotFoundError:
        pass
    statsp = os.path.join(HERE, "live-qwen38-stats.json")
    try:
        os.remove(statsp)
    except FileNotFoundError:
        pass
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:8080",
        "PROXY_MODEL_CATALOG": json.dumps(catalog, ensure_ascii=False),
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "live_qwen38_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "live_qwen38_sessions"),
        "PROXY_STATS": statsp,
        "PROXY_KPI": os.path.join(HERE, "live-qwen38-kpi.jsonl"),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "live_qwen38_dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "live_qwen38_thinking.json"),
        "PROXY_TASK_MODE": "record",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "live-qwen38-stdout.log"), "w",
                encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return 2
        time.sleep(0.3)
        msgs = [{"role": "system", "content": SYS},
                {"role": "user", "content": USERQ}]
        body = json.dumps({"model": "qwen3.8-flash", "stream": True,
                           "messages": msgs}, ensure_ascii=False).encode()
        conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=300)
        t0 = time.time()
        conn.request("POST", "/v1/chat/completions", body,
                     {"Content-Type": "application/json"})
        r = conn.getresponse()
        print("status", r.status, "t=%.2f" % (time.time() - t0))
        raw = b""
        injected = False
        t_inject = None
        t_first = None
        while True:
            ch = r.read1(4096) if hasattr(r, "read1") else r.read(4096)
            if not ch:
                break
            raw += ch
            txt = parse(raw)
            if txt and t_first is None:
                t_first = time.time() - t0
            if not injected and len(txt) >= 60:
                c2 = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=10)
                ib = json.dumps({"conv": msgs[:2], "text": INJECT}).encode()
                c2.request("POST", "/proxy/duplex/inject", ib,
                           {"Content-Type": "application/json"})
                rr = c2.getresponse()
                print("inject:", rr.status, rr.read().decode("utf-8", "replace"))
                c2.close()
                t_inject = time.time() - t0
                injected = True
        conn.close()
        txt = parse(raw)
        print("elapsed=%.2f first_content=%.2f inject_at=%s chars=%d" % (
            time.time() - t0, t_first or -1,
            ("%.2f" % t_inject) if t_inject else None, len(txt)))
        print("has 黄河:", "黄河" in txt, "| has 长江:", "长江" in txt)
        print("head:", txt[:150].replace("\n", " "))
        print("tail:", txt[-120:].replace("\n", " "))
        time.sleep(0.5)
        print("--- log duplex lines:")
        try:
            with open(logp, encoding="utf-8", errors="ignore") as f:
                for ln in f:
                    if "duplex 段" in ln or "插话" in ln:
                        print("  ", ln.strip()[-160:])
        except FileNotFoundError:
            pass
        try:
            st = json.load(open(statsp, encoding="utf-8"))
            for c in (st.get("conversations") or []):
                if isinstance(c.get("duplex"), dict):
                    print("stats duplex:", json.dumps(c["duplex"],
                                                       ensure_ascii=False))
        except Exception as exc:
            print("stats read fail:", exc)
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        logf.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
