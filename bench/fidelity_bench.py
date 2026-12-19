#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fidelity_bench.py — measure how much a fact-preserving LLM digest actually keeps.

Why this exists
---------------
LLM-based context compression ("send each chunk to a cheap model and ask it to
extract what matters") looks great in demos and is easy to tune badly. The two
things that go wrong are not visible in a compression-ratio chart:

  * the digest silently drops facts, and nothing tells you which;
  * occasionally the model stops acting as an extractor and starts acting as an
    assistant -- it answers the question, or asks *you* a question, and emits
    a 9-token fragment where a 4,000-token digest should be.

This harness measures both, on your own documents, cheaply.

Metrics
-------
  ratio   digest tokens / source tokens.  0.33 means 3:1.
  recall  fraction of unique numeric facts (numbers with >= 2 digits) from the
          source that appear verbatim in the digest. Cheap, no labels, and
          sensitive enough to separate a 56% prompt from a 27% prompt.
  flags   压没了 (collapsed: ratio < 2%) / 偏短 (ratio < 15%) /
          像聊天回复 (the model replied conversationally) / 截断 (hit max_tokens)

Usage
-----
    export LONGCTX_BASE_URL=https://api.deepseek.com/v1
    export LONGCTX_API_KEY=sk-...
    export LONGCTX_MODEL=deepseek-flash

    python bench/fidelity_bench.py --corpus corpus/            # 6 docs, scoring
    python bench/fidelity_bench.py --corpus corpus/ --variant both   # A/B prompts
    python bench/fidelity_bench.py --corpus corpus/ --jobs 16 --save out.json

Exit code: 0 pass, 1 regression (recall below threshold / a collapse / ratio too high).

Read the noise warning at the bottom of the output before you trust a single run.
"""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import json
import os
import re
import sys
import time
from pathlib import Path

import httpx
import tiktoken

# ------------------------------------------------------------------ thresholds

MIN_RECALL = 0.45      # aggregate fact recall floor
MAX_RATIO = 0.45       # above this the "compressor" is not compressing
MIN_RATIO = 0.02       # below this it collapsed
SHORT_RATIO = 0.15     # markedly shorter than its peers: warn, do not fail

REPLY_MARKERS = re.compile(
    r"(你想让我|请说明你|我需要更多|是否需要我|请问你希望|希望我怎么做|"
    r"你想做什么|以下是提取结果吗|"
    r"would you like|do you want me|let me know|please provide)", re.I)

ENC = tiktoken.get_encoding("o200k_base")

# ------------------------------------------------------------------ prompts
#
# Both prompts are shipped verbatim in the language they were tested in.
# They are not interchangeable: the difference between them is one clause,
# and that clause is the subject of finding #1 in FINDINGS.md.

EXTRACT_PROMPT = (
    "你是资料提取器。下面是同一份长文档的第 {index}/{total} 段（来源：{source}）。\n"
    "用户的后续任务是：{task}\n\n"
    "提取规则：\n"
    "1. 与本任务相关的全部内容必须逐字保留（原文措辞、数值精度、上下文）。\n"
    "2. 所有标识符、代码、编号、版本号、日期、人名、地名、URL、单位数值，无论是否相关，一律逐字保留。\n"
    "3. 其余内容按其信息量压缩，重复模式合并成一条带示例的规则即可。\n"
    "4. 只做提取：不要回答问题，不要下结论，不要输出\"根据以上内容……\"。\n"
    "5. 不要写思考过程，不要写客套话，直接输出提取结果。"
)

# The variant that scored 1.7x better on a synthetic document and 27% on real
# ones. Shipped here only so you can reproduce that inversion on your own data.
DENSITY_PROMPT = (
    "你是资料压缩器。下面是同一份长文档的第 {index}/{total} 段（来源：{source}）。\n"
    "把这一段压到 {target} token 以内。这份结果以后会被反复使用，但不知道下一个问题具体问什么，"
    "所以要保留事实、丢掉表达。\n\n"
    "保留优先级：\n"
    "1. 全部数值、编号、标识符、日期、URL、路径、错误信息 —— 逐字保留，一个不省。\n"
    "2. 结构：标题、层级、列表项的前半句、代码里的函数/类名与签名、配置键名。\n"
    "3. 事实陈述：谁做了什么、结果是什么、条件是什么。\n"
    "4. 代码只保留签名、关键调用和失败行；函数体内部用一句话描述它做什么。\n\n"
    "删掉：修饰语、重复表述、客套话、能从上下文推出来的东西、代码注释和空行。\n"
    "合并：同一句式反复出现的可合并成一条规则加少量实例，但实例里的数字必须是原文数字。\n\n"
    "输出用紧凑要点列表，按原文顺序。不要成段复述原文，不要下「根据以上内容」之类的结论。"
)

GENERIC_TASK = "Understand the document as a whole."  # or any concrete task


# ------------------------------------------------------------------ io


def load_llm_env() -> tuple[str, str, str]:
    base = os.environ.get("LONGCTX_BASE_URL")
    key = os.environ.get("LONGCTX_API_KEY")
    model = os.environ.get("LONGCTX_MODEL")
    if not (base and key and model):
        sys.exit("[X] set LONGCTX_BASE_URL / LONGCTX_API_KEY / LONGCTX_MODEL")
    return base.rstrip("/"), key, model


def collect(corpus: Path, limit: int | None) -> list[Path]:
    files = [p for p in sorted(corpus.rglob("*"))
             if p.suffix.lower() in (".md", ".txt", ".log", ".rst")
             and p.is_file() and p.name.lower() != "readme.md"]
    return files[:limit] if limit else files


def window_of(path: Path, want: int) -> str:
    """Take a `want`-token window from 30% into the document.

    Starting at 30% skips the title and preamble, which are unrepresentative of
    a mid-document chunk and flatter every prompt.
    """
    full = ENC.encode(path.read_text(encoding="utf-8", errors="replace"))
    if len(full) <= want:
        return ENC.decode(full)
    off = int(len(full) * 0.30)
    return ENC.decode(full[off:off + want])


def facts_of(text: str) -> list[str]:
    return sorted({n for n in re.findall(r"\d+(?:\.\d+)?", text) if len(n) >= 2})


# ------------------------------------------------------------------ calls


def call(llm, template: str, chunk: str, cap: int, target: int) -> dict:
    base, key, model = llm
    prompt = (template
              .replace("{index}", "1").replace("{total}", "1")
              .replace("{source}", "<bench>").replace("{target}", str(target))
              .replace("{task}", GENERIC_TASK)
              + "\n\n" + chunk)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": cap,
        "reasoning_effort": "none",
    }
    t0 = time.time()
    try:
        r = httpx.post(f"{base}/chat/completions", json=payload,
                       headers={"Authorization": f"Bearer {key}"}, timeout=900)
    except Exception as e:                      # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"}
    if r.status_code >= 400:
        return {"error": f"HTTP {r.status_code}: {r.text[:200]}"}
    choice = r.json()["choices"][0]
    text = choice["message"].get("content") or ""
    return {"text": text, "out": len(ENC.encode(text)),
            "finish": choice.get("finish_reason"), "sec": round(time.time() - t0, 1)}


def judge(res: dict, src_tokens: int, facts: list[str]) -> dict:
    if "error" in res:
        return {**res, "ratio": 0.0, "recall": 0.0, "kept": 0, "facts": 0,
                "flags": ["ERROR"]}
    kept = sum(1 for f in facts if f in res["text"])
    ratio = res["out"] / src_tokens if src_tokens else 0.0
    flags = []
    if ratio < MIN_RATIO:
        flags.append("collapsed")
    elif ratio < SHORT_RATIO:
        flags.append("short")
    if REPLY_MARKERS.search(res["text"][:200]):
        flags.append("chatty")
    if res["finish"] == "length":
        flags.append("truncated")
    return {**res, "ratio": ratio, "kept": kept, "facts": len(facts),
            "recall": kept / len(facts) if facts else 0.0, "flags": flags}


# ------------------------------------------------------------------ main


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:                            # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", required=True, help="directory of .md/.txt/.log files")
    ap.add_argument("--variant", choices=["extract", "density", "both"],
                    default="extract", help="which prompt (default: extract)")
    ap.add_argument("--window", type=int, default=12000, help="window tokens")
    ap.add_argument("--ratio", type=float, default=0.34,
                    help="per-message output budget as a fraction of input")
    ap.add_argument("--cap", type=int, help="fixed output cap instead of the ratio")
    ap.add_argument("--limit", type=int, help="only the first N documents")
    ap.add_argument("--jobs", type=int, default=8, help="concurrent requests")
    ap.add_argument("--save", help="write full results to json")
    args = ap.parse_args(argv)

    llm = load_llm_env()
    files = collect(Path(args.corpus), args.limit)
    if not files:
        sys.exit(f"[X] no documents under {args.corpus}")

    jobs = []
    for path in files:
        win = window_of(path, args.window)
        src_t = len(ENC.encode(win))
        if src_t < 4000:
            continue
        # The cap is tied to the message length, not to the window size.
        # A fixed cap lets a 2,000-token message expand to 1.1x.
        cap = args.cap or min(4096, max(400, int(src_t * args.ratio)))
        jobs.append((path.name, win, src_t, facts_of(win), cap))
    if not jobs:
        sys.exit("[X] every document is under 4000 tokens")

    variants = ["extract"] if args.variant == "extract" else \
               ["density"] if args.variant == "density" else ["extract", "density"]
    templates = {"extract": EXTRACT_PROMPT, "density": DENSITY_PROMPT}

    print(f"backend {llm[2]} @ {llm[0]}")
    print(f"window {args.window} tok   budget "
          f"{'fixed ' + str(args.cap) if args.cap else f'{args.ratio:.2f} x message'}   "
          f"jobs {args.jobs}\n")

    results: dict[str, dict] = {}
    with futures.ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {}
        for name, win, src_t, facts, cap in jobs:
            for v in variants:
                target = int(cap * 0.9)
                futs[ex.submit(call, llm, templates[v], win, cap, target)] = (name, v)
        for f in futures.as_completed(futs):
            name, v = futs[f]
            src_t = next(j[2] for j in jobs if j[0] == name)
            facts = next(j[3] for j in jobs if j[0] == name)
            results.setdefault(name, {})[v] = judge(f.result(), src_t, facts)

    print(f"{'document':<34}{'variant':<9}{'out':>7}{'ratio':>7}{'facts':>11}  flags")
    print("-" * 78)
    agg: dict[str, dict] = {}
    for name, win, src_t, facts, cap in jobs:
        for v in variants:
            r = results[name][v]
            if "error" in r:
                print(f"{name[:30]:<34}{v:<9}{'ERR':>7}  {r['error'][:40]}")
                continue
            print(f"{name[:30]:<34}{v:<9}{r['out']:>7}{r['ratio']:>7.2f}"
                  f"{r['kept']:>6}/{r['facts']:<5} {','.join(r['flags'])}")
            a = agg.setdefault(v, {"kept": 0, "facts": 0, "out": 0, "src": 0,
                                   "bad": 0, "warn": 0})
            a["kept"] += r["kept"]; a["facts"] += r["facts"]
            a["out"] += r["out"];   a["src"] += src_t
            if r["flags"] and set(r["flags"]) & {"ERROR", "collapsed", "chatty"}:
                a["bad"] += 1
            if "short" in r["flags"]:
                a["warn"] += 1
        print()

    print("=" * 78)
    ok = True
    for v in variants:
        a = agg[v]
        recall = a["kept"] / a["facts"] if a["facts"] else 0.0
        ratio = a["out"] / a["src"] if a["src"] else 0.0
        passed = recall >= MIN_RECALL and ratio <= MAX_RATIO and a["bad"] == 0
        if v == "extract":
            ok = passed
        print(f"{v:<9} recall {a['kept']}/{a['facts']} = {recall * 100:5.1f}%   "
              f"ratio {ratio:4.2f}   broken {a['bad']}   short {a['warn']}   "
              f"{'PASS' if passed else 'FAIL'}")

    if args.save:
        json.dump(results, open(args.save, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print(f"\nfull results -> {args.save}")

    print("\nNoise: the same prompt can produce 3,988 tokens on one run and 9 on the "
          "next for the same document.\nRun each variant twice and compare the worst "
          "run. A single pass is not evidence.")

    if not ok:
        print(f"\nThresholds: recall >= {MIN_RECALL:.0%}, ratio <= {MAX_RATIO}, "
              f"zero broken outputs.")
        print("A 'collapsed' result here means production falls back to local "
              "truncation -- users see truncated source, not the 9-token fragment.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
