# -*- coding: utf-8 -*-
"""云端实测 3.56：思考档 + 采样接管对云端路由同样生效（qwen3.8-flash, 百炼 token-plan）。

场景：PROXY_MODEL_CATALOG 路由到云端；thinking.json=low；routing.json takeover=true
      （temperature/top_p/top_k=20）。客户端自带 enable_thinking=true / reasoning_effort=high。
期望：出站 dump 的请求体被改成 enable_thinking=true + reasoning_effort=low（客户端拼法被清），
      且 temperature=1.0 / top_p=0.95 / top_k=20 被植入；请求 200 有回复。
再测 level=none → enable_thinking=false。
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
PROXY_PORT = 18196

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name
          + ((" | " + str(detail)[:300]) if not cond else ""))


def wait_port(port, timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                return True
        except OSError:
            time.sleep(0.05)
    return False


def post_chat(body):
    conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=180)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    conn.request("POST", "/v1/chat/completions", data,
                 {"Content-Type": "application/json"})
    r = conn.getresponse()
    raw = r.read()
    conn.close()
    return r.status, raw.decode("utf-8", "replace")


def dump_text(d):
    out = []
    if os.path.isdir(d):
        for root, _dirs, files in os.walk(d):
            for fn in sorted(files):
                if fn.endswith(".bin"):
                    out.append(open(os.path.join(root, fn), encoding="utf-8",
                                    errors="ignore").read())
    return "\n".join(out)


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

    routing = os.path.join(HERE, "routing_think356.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"takeover": True, "temperature": 1.0, "top_p": 0.95,
                   "top_k": 20, "send_policy": "passthrough",
                   "chat_archive": False, "hide_thinking": False}, f)
    think = os.path.join(HERE, "thinking356.json")
    with open(think, "w", encoding="utf-8") as f:
        json.dump({"level": "low"}, f)

    dumpdir = os.path.join(HERE, "think356_dumps")
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:8080",
        "PROXY_MODEL_CATALOG": json.dumps(catalog, ensure_ascii=False),
        "PROXY_ROUTING_FILE": routing,
        "PROXY_THINKING_FILE": think,
        "PROXY_CACHE_DIR": os.path.join(HERE, "think356_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "think356_sessions"),
        "PROXY_STATS": os.path.join(HERE, "think356-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "think356-kpi.jsonl"),
        "PROXY_LOG": os.path.join(HERE, "think356-proxy.log"),
        "PROXY_DUMP_DIR": dumpdir,
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "think356-stdout.log"), "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return 2
        time.sleep(0.3)

        body = {"model": "qwen3.8-flash", "stream": False,
                "messages": [{"role": "user", "content": "1+1=?"}],
                "max_tokens": 16,
                "enable_thinking": True, "reasoning_effort": "high",
                "temperature": 0.3}
        st, raw = post_chat(body)
        print("status", st, raw[:200])
        check("level=low：请求 200", st == 200, st)
        dt = dump_text(dumpdir)
        print("dump snippet:", dt[:400])
        check("dump 有 reasoning_effort=low（客户端 high 被换）",
              '"reasoning_effort": "low"' in dt or '"reasoning_effort":"low"' in dt)
        check("dump 有 enable_thinking=true（或 true）",
              '"enable_thinking": true' in dt or '"enable_thinking":true' in dt)
        check("dump 采样接管植入了 temperature=1.0 / top_p 0.95 / top_k 20",
              ('"temperature": 1.0' in dt or '"temperature":1.0' in dt)
              and ('"top_p": 0.95' in dt or '"top_p":0.95' in dt)
              and ('"top_k": 20' in dt or '"top_k":20' in dt))
        check("客户端 temperature 0.3 被剥", '"temperature": 0.3' not in dt)

        # level=none → enable_thinking false + reasoning_effort none
        with open(think, "w", encoding="utf-8") as f:
            json.dump({"level": "none"}, f)
        os.utime(think, (time.time() + 3, time.time() + 3))
        # 清 dump 目录避免混到上一轮
        for root, _dirs, files in os.walk(dumpdir):
            for fn in files:
                os.remove(os.path.join(root, fn))
        body2 = {"model": "qwen3.8-flash", "stream": False,
                 "messages": [{"role": "user", "content": "1+1=?"}],
                 "max_tokens": 16}
        st2, raw2 = post_chat(body2)
        print("status2", st2, raw2[:200])
        dt2 = dump_text(dumpdir)
        check("level=none：请求 200", st2 == 200, st2)
        check("level=none：enable_thinking=false 且 reasoning_effort=none",
              ('"enable_thinking": false' in dt2 or '"enable_thinking":false' in dt2)
              and ('"reasoning_effort": "none"' in dt2
                   or '"reasoning_effort":"none"' in dt2), dt2[:400])
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        logf.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nCLOUD THINK 3.56 E2E: %d passed, %d failed" % (
        npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
