# -*- coding: utf-8 -*-
"""云端端到端验证 3.53：走 route_for 的云端模型（qwen3.8-flash @ 百炼 token-plan）。

场景 = 生产同款：全局 UPSTREAM 仍是本机 127.0.0.1:8080（判定闸门看它），
但本次请求 model=qwen3.8-flash 命中 PROXY_MODEL_CATALOG → route 到云端。
验证：interrupt + 合并（旧问 + 已说片段）在云端路由上同样生效。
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
PROXY_PORT = 18192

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


def stream_request(messages, bag, notify=None):
    """notify：收到 >=40 字正文时 set()，让主线程发第二条打断请求。"""
    conn = http.client.HTTPConnection("127.0.0.1", PROXY_PORT, timeout=120)
    body = json.dumps({"model": "qwen3.8-flash", "stream": True,
                       "messages": messages}, ensure_ascii=False).encode("utf-8")
    t0 = time.time()
    conn.request("POST", "/v1/chat/completions", body,
                 {"Content-Type": "application/json"})
    r = conn.getresponse()
    bag["status"] = r.status
    raw = b""
    try:
        while True:
            ch = r.read1(4096) if hasattr(r, "read1") else r.read(4096)
            if not ch:
                break
            raw += ch
            txt = sse_text(raw)
            bag["text"] = txt
            if notify is not None and len(txt) >= 40 and not notify.is_set():
                notify.set()
    except Exception as exc:
        bag["exc"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        conn.close()
    bag["text"] = sse_text(raw)
    bag["elapsed"] = time.time() - t0


def main():
    with open(os.path.join(APP, "profiles.json"), encoding="utf-8") as f:
        profiles = json.load(f)
    t = None
    for x in profiles:
        if x.get("model") == "qwen3.8-flash" and "token-plan" in (x.get("name") or ""):
            t = x
            break
    if not t:
        print("no qwen3.8-flash profile found"); return 2
    catalog = [{"id": t["model"], "base_url": t["base_url"],
                "api_key": t.get("api_key") or "",
                "extra_json": json.dumps({"enable_thinking": False}),
                "max_think": 0}]

    routing = os.path.join(HERE, "routing_cloud.json")
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "interrupt", "takeover": False,
                   "chat_archive": False, "hide_thinking": False}, f)

    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:8080",   # 生产同款：全局 UPSTREAM=本机
        "PROXY_MODEL_CATALOG": json.dumps(catalog, ensure_ascii=False),
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "cloud_cache"),
        "PROXY_SESS_DIR": os.path.join(HERE, "cloud_sessions"),
        "PROXY_STATS": os.path.join(HERE, "cloud-stats.json"),
        "PROXY_KPI": os.path.join(HERE, "cloud-kpi.jsonl"),
        "PROXY_LOG": os.path.join(HERE, "cloud-proxy.log"),
        "PROXY_DUMP_DIR": os.path.join(HERE, "cloud_dumps"),
        "PROXY_THINKING_FILE": os.path.join(HERE, "cloud_no_thinking.json"),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
    })
    logf = open(os.path.join(HERE, "cloud-proxy-stdout.log"), "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return 2
        time.sleep(0.3)

        sysm = "你是测试助手，回答简洁。"
        oldq = "请用大约 300 字介绍一下长江的地理、历史和生态。"
        req1 = [{"role": "system", "content": sysm},
                {"role": "user", "content": oldq}]
        bag1 = {}
        ev = threading.Event()
        th = threading.Thread(target=stream_request, args=(req1, bag1, ev))
        th.start()
        got = ev.wait(20)
        partial = (bag1.get("text") or "")[:200]
        print("req1 first-40-chars got=%s partial_len=%d %r" % (
            got, len(bag1.get("text") or ""), partial[:120]))
        if not got:
            print("req1 never reached 40 chars — abort"); return 2

        newq = "改一下：请用一句话总结，重点说黄河。"
        req2 = [{"role": "system", "content": sysm},
                {"role": "user", "content": oldq},
                {"role": "assistant", "content": bag1.get("text") or ""},
                {"role": "user", "content": newq}]
        bag2 = {}
        stream_request(req2, bag2, None)
        th.join(30)
        print("req1 status=%s exc=%s elapsed=%.2f text_len=%d" % (
            bag1.get("status"), bag1.get("exc"), bag1.get("elapsed", -1),
            len(bag1.get("text") or "")))
        print("req2 status=%s exc=%s elapsed=%.2f text=%r" % (
            bag2.get("status"), bag2.get("exc"), bag2.get("elapsed", -1),
            (bag2.get("text") or "")[:200]))

        check("req2 返回 200", bag2.get("status") == 200, bag2.get("status"))
        check("req2 有正文回答", len((bag2.get("text") or "").strip()) > 0,
              (bag2.get("text") or "")[:100])

        # dump 的 outbound body：找 [longctx:interrupt] + 已说片段 + 旧问
        dumps = []
        dd = os.path.join(HERE, "cloud_dumps")
        for root, _dirs, files in os.walk(dd):
            for fn in files:
                if fn.endswith(".bin"):
                    with open(os.path.join(root, fn), encoding="utf-8",
                              errors="ignore") as f:
                        dumps.append(f.read())
        merged = [d for d in dumps if "[longctx:interrupt]" in d]
        check("dump 出站 body 带 [longctx:interrupt]", len(merged) >= 1,
              "dumps=%d" % len(dumps))
        if merged:
            b = merged[0]
            check("合并 body 带旧问原文", oldq in b)
            check("合并 body 带已说片段（partial）",
                  (bag1.get("text") or "")[:20] in b
                  or "已经看到的内容" in b, b[-300:])
            check("合并 body 带 3.53 已说片段说明",
                  "你在被中断前已经输出" in b)
            check("合并 body 的 model=qwen3.8-flash",
                  '"model": "qwen3.8-flash"' in b or '"model":"qwen3.8-flash"' in b)
        with open(os.path.join(HERE, "cloud-proxy.log"), encoding="utf-8",
                  errors="ignore") as f:
            plog = f.read()
        check("proxy 日志有 inturrupt 合并 + 已说片段 N 字",
              "旧问并入新消息尾部" in plog and "已说片段" in plog,
              plog[-500:])
        check("req1 被掐断（未拿完整回答）",
              len(bag1.get("text") or "") < 400,
              len(bag1.get("text") or ""))
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        logf.close()

    npass = sum(1 for _, ok, _ in results if ok)
    print("\nCLOUD E2E: %d passed, %d failed" % (npass, len(results) - npass))
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
