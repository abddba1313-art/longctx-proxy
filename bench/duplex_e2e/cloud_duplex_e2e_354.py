# -*- coding: utf-8 -*-
"""云端实测 3.54 改动②：duplex 切片时钟 + 插话（百炼 token-plan qwen3.8-flash）。

一次 stream 请求（model=qwen3.8-flash 走 PROXY_MODEL_CATALOG 路由到云端），
途中 POST /proxy/duplex/inject 插话「请改讲黄河」；看：
  - 客户端一条 SSE 从头到尾（结尾 finish_reason=stop + [DONE]）
  - proxy.log 出现 duplex 段N 完 与 插话
  - 出站 dump 的后续段带 [longctx:duplex] 插话注记 / 续写注记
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
PROXY_PORT = 18194
CHUNK = 60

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


def parse_sse(raw: bytes):
    out, done = [], False
    for ln in raw.split(b"\n"):
        ln = ln.strip()
        if not ln.startswith(b"data:"):
            continue
        p = ln[5:].strip()
        if p == b"[DONE]":
            done = True
            continue
        try:
            out.append(json.loads(p.decode("utf-8")))
        except Exception:
            pass
    return out, done


def main():
    with open(os.path.join(APP, "profiles.json"), encoding="utf-8") as f:
        profiles = json.load(f)
    t = None
    for x in profiles:
        if x.get("model") == "qwen3.8-flash" and "token-plan" in (x.get("name") or ""):
            t = x
            break
    if not t:
        print("no qwen3.8-flash profile"); return 2
    catalog = [{"id": t["model"], "base_url": t["base_url"],
                "api_key": t.get("api_key") or "",
                "extra_json": json.dumps({"enable_thinking": True}),
                "max_think": 0}]

    routing = os.path.join(HERE, "routing_cloud_duplex.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "passthrough", "takeover": False,
                   "chat_archive": False, "hide_thinking": False,
                   "duplex": {"enabled": True, "chunk_tokens": CHUNK,
                              "max_chunks": 15}}, f)

    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:8080",
        "PROXY_MODEL_CATALOG": json.dumps(catalog, ensure_ascii=False),
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "cduplex_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "cduplex_sessions"),
        "PROXY_STATS": os.path.join(HERE, "cduplex-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "cduplex-kpi.jsonl"),
        "PROXY_LOG": os.path.join(HERE, "cduplex-proxy.log"),
        "PROXY_DUMP_DIR": os.path.join(HERE, "cduplex_dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "cduplex_no_thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "cduplex-stdout.log"), "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return 2
        time.sleep(0.3)

        sysm = "你是测试助手，回答简洁。"
        oldq = "请用大约 300 字介绍一下长江的地理、历史和生态。"
        req_msgs = [{"role": "system", "content": sysm},
                    {"role": "user", "content": oldq}]
        conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=300)
        body = json.dumps({"model": "qwen3.8-flash", "stream": True,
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
            # 收到第一段正文后插话（先用 SSE 解析确认有 content 了）
            if not injected and len(raw) > 500:
                objs, _ = parse_sse(raw)
                txt0 = "".join((c.get("delta") or {}).get("content") or ""
                               for o in objs for c in (o.get("choices") or []))
                if len(txt0) >= 15:
                    c2 = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=10)
                    ib = json.dumps({"conv": req_msgs[:2], "text": "请改讲黄河"}).encode()
                    c2.request("POST", "/proxy/duplex/inject", ib,
                               {"Content-Type": "application/json"})
                    r2 = c2.getresponse()
                    print("inject:", r2.status, r2.read().decode("utf-8", "replace"))
                    c2.close()
                    injected = True
        conn.close()

        objs, done = parse_sse(raw)
        txt = "".join((c.get("delta") or {}).get("content") or ""
                      for o in objs for c in (o.get("choices") or []))
        fins = [c.get("finish_reason") for o in objs
                for c in (o.get("choices") or []) if c.get("finish_reason")]
        print("status=%s len(txt)=%d fins=%s done=%s" % (status, len(txt), fins, done))
        print("txt head:", txt[:200])

        check("http 200", status == 200, status)
        check("客户端有正文", len(txt) > 30, len(txt))
        check("结尾 finish_reason=stop 且 [DONE]", fins[-1:] == ["stop"] and done,
              (fins, done))
        with open(os.path.join(HERE, "cduplex-proxy.log"), encoding="utf-8",
                  errors="ignore") as f:
            plog = f.read()
        lines = [l for l in plog.splitlines() if "duplex 段" in l]
        for l in lines[:20]:
            print("  ", l[-160:])
        check("出现多段 duplex 循环（≥2 段）",
              any(("duplex 段2" in l) for l in lines), len(lines))
        check("出现插话段", any("插话" in l for l in lines), lines[:5])
        # dump：续写段带注记
        dd = os.path.join(HERE, "cduplex_dumps")
        dtxt = ""
        for root, _d, files in os.walk(dd):
            for fn in files:
                if fn.endswith(".bin"):
                    with open(os.path.join(root, fn), encoding="utf-8",
                              errors="ignore") as f:
                        dtxt += f.read()
        check("出站 body 带 [longctx:duplex] 注记", "[longctx:duplex]" in dtxt)
        check("出站 body 带插话原文", "请改讲黄河" in dtxt)
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        logf.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nCLOUD DUPLEX E2E: %d passed, %d failed" % (
        npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
