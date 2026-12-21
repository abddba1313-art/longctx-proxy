# -*- coding: utf-8 -*-
"""步骤 7：恢复策略 A/B（云端 qwen3.8-flash）——continue（带已说片段）vs restart（只带旧问）。

按 interrupt-recovery-policies 的口径：评的是「用户实际看到的文本」= 被打断前已流出的片段
+ 新请求的回答（只看模型最新一轮会掩盖差异）。

策略：
  continue = PROXY_INTERRUPT_PARTIAL=1（默认，3.53 行为：合并注记带旧问 + 已说片段）
  restart  = PROXY_INTERRUPT_PARTIAL=0（合并注记只带旧问）
指标（每题）：插话关键词命中（新回答含新话题词）、四字串重复率（用户实际看到文本）、
  新回答里旧话题词出现次数、新请求耗时。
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
PROXY_PORT = 18196

CASES = [
    ("请用大约 300 字介绍一下长江的地理、历史和生态。",
     "改一下：请用一句话总结，重点说黄河。", "黄河", "长江"),
    ("请用大约 300 字介绍一下北京的景点和历史。",
     "改一下：请用一句话总结，重点说西湖。", "西湖", "北京"),
]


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


def repeat_rate(txt: str, n: int = 4) -> float:
    s = txt or ""
    if len(s) < n + 1:
        return 0.0
    grams = [s[i:i + n] for i in range(len(s) - n + 1)]
    return round(1.0 - len(set(grams)) / len(grams), 4)


def run_strategy(tag: str, partial: int):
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
                "extra_json": json.dumps({"enable_thinking": False}),
                "max_think": 0}]
    routing = os.path.join(HERE, "routing_recovery_%s.json" % tag)
    with open(routing, "w", encoding="utf-8") as f:
        json.dump({"send_policy": "interrupt", "takeover": False,
                   "chat_archive": False, "hide_thinking": False}, f)
    logp = os.path.join(HERE, "recovery-%s-proxy.log" % tag)
    try:
        os.remove(logp)
    except FileNotFoundError:
        pass
    env = os.environ.copy()
    env.update({
        "PROXY_PORT": str(PROXY_PORT),
        "PROXY_UPSTREAM": "http://127.0.0.1:8080",
        "PROXY_MODEL_CATALOG": json.dumps(catalog, ensure_ascii=False),
        "PROXY_ROUTING_FILE": routing,
        "PROXY_CACHE_DIR": os.path.join(HERE, "recovery_%s_cache" % tag),
        "PROXY_SESS_DIR": os.path.join(HERE, "recovery_%s_sessions" % tag),
        "PROXY_STATS": os.path.join(HERE, "recovery-%s-stats.json" % tag),
        "PROXY_KPI": os.path.join(HERE, "recovery-%s-kpi.jsonl" % tag),
        "PROXY_LOG": logp,
        "PROXY_DUMP_DIR": os.path.join(HERE, "recovery_%s_dumps" % tag),
        "PROXY_THINKING_FILE": os.path.join(HERE, "recovery_%s_thinking.json" % tag),
        "PROXY_TASK_MODE": "auto",
        "PROXY_CHECKPOINT": "0",
        "PROXY_INTERRUPT_PARTIAL": str(partial),
    })
    logf = open(os.path.join(HERE, "recovery-%s-stdout.log" % tag), "w",
                encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", os.path.join(ROOT, "proxy", "proxy.py")],
        cwd=ROOT, env=env, stdout=logf, stderr=subprocess.STDOUT)
    out = []
    try:
        if not wait_port(PROXY_PORT):
            print("proxy did not start"); return None
        time.sleep(0.3)
        sysm = "你是测试助手，回答简洁。"
        for (oldq, newq, kw, oldkw) in CASES:
            req1 = [{"role": "system", "content": sysm},
                    {"role": "user", "content": oldq}]
            bag1 = {}
            ev = threading.Event()
            th = threading.Thread(target=stream_request, args=(req1, bag1, ev))
            th.start()
            got = ev.wait(30)
            partial_txt = bag1.get("text") or ""
            if not got:
                out.append({"kw": kw, "error": "req1 never reached 40 chars"})
                continue
            req2 = [{"role": "system", "content": sysm},
                    {"role": "user", "content": oldq},
                    {"role": "assistant", "content": partial_txt},
                    {"role": "user", "content": newq}]
            bag2 = {}
            stream_request(req2, bag2, None)
            th.join(30)
            ans2 = bag2.get("text") or ""
            combined = partial_txt + ans2
            out.append({
                "kw": kw,
                "kw_hit": kw in ans2,
                "oldkw_count_in_ans2": ans2.count(oldkw),
                "repeat_4gram": repeat_rate(combined),
                "partial_len": len(partial_txt),
                "ans2_len": len(ans2),
                "elapsed2": round(bag2.get("elapsed", 0), 2),
                "ans2_head": ans2[:120],
            })
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except Exception:
            proc.kill()
        logf.close()
    return out


def main():
    res = {}
    for tag, partial in (("continue", 1), ("restart", 0)):
        print("=== %s (PROXY_INTERRUPT_PARTIAL=%d)" % (tag, partial))
        r = run_strategy(tag, partial)
        res[tag] = r
        for row in r or []:
            print("  ", json.dumps(row, ensure_ascii=False))
    out = os.path.join(HERE, "duplex_recovery_ab_result.json")
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\nsummary:")
    for tag in ("continue", "restart"):
        rows = [x for x in (res.get(tag) or []) if "error" not in x]
        if not rows:
            print(tag, "no rows"); continue
        print("  %-9s kw_hit=%d/%d repeat=%.4f oldkw_mean=%.2f ans2_len_mean=%.0f elapsed=%.1fs" % (
            tag, sum(1 for x in rows if x["kw_hit"]), len(rows),
            sum(x["repeat_4gram"] for x in rows) / len(rows),
            sum(x["oldkw_count_in_ans2"] for x in rows) / len(rows),
            sum(x["ans2_len"] for x in rows) / len(rows),
            sum(x["elapsed2"] for x in rows) / len(rows)))
    print("saved", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
