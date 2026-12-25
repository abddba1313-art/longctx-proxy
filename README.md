<p align="center"><sub><b>English</b> · <a href="docs/README.zh-CN.md">简体中文</a></sub></p>

# longctx-proxy

**Long-context task monitoring for OpenAI-compatible clients - measure what your model actually remembers. Cache-aware compression comes with it.**

> **Not another offline needle benchmark — a live proxy that plots what your model actually remembers.**

It sits between your chat client (Cherry Studio, or any OpenAI-compatible app) and any LLM API, **continuously monitoring what the model still remembers across long conversations** (echo/probe recall, baseline curves, snapshot rollback, recall audit) - and when you want it, compresses long conversations to fit the model's window **without breaking the prefix/KV cache**.

GUI 5.2.7 · proxy 3.72 · Python 3.10+ · Windows-first · MIT-NC (non-commercial)

---

## Why another compression proxy?

Most context-compression tools ignore two failure modes:

1. **Compression breaks the cache.** Rewriting history changes the request prefix, so the local engine's KV cache (or the cloud's implicit prefix cache) misses and you pay full prefill again. The token savings evaporate — sometimes you pay *more*.
2. **Compression eats memory.** Goals, constraints, numbers, paths and decisions get summarized away, and the model silently stops honoring them. You find out three turns later.

longctx-proxy is built around both:

- **Prefix-stable compression** — old messages are compressed once, summaries are content-hash cached, the outgoing prefix stays byte-stable, and a tool-definition fingerprint watchdog warns you when a single changed byte kills the cache.
- **A memory closed loop** — per-anchor echo measurement → silent-compliance judging → re-injection of ignored anchors on the next turn. In our survey, no other open project closes this full loop (see [docs/related-work.md](docs/related-work.md)).

### Why not LLM-summarize old turns?

We measured it: **[llm-digest-fidelity](https://github.com/abddba1313-art/llm-digest-fidelity)** (4 findings in `FINDINGS.md`, one of them caused a production rollback).

- **Prompt choice dominates.** A "denser" rewrite prompt that won 1.7× on a synthetic A/B dropped fact recall from **56.0%** to **27.1%–39.5%** on six real documents. Deleting one clause ("extract only: do not answer the question") produced a 9-token fragment and a chat-style reply where a 4,000-token digest belonged.
- **At 3:1, 59% fact recall did not hurt accuracy** (87.5% raw vs 91.7% digest) — but the ~3% of documents where the digest collapses cost everything (0/8 vs 6/8 for the truncation fallback). Guard failure, not the ratio.
- **A digest is an amortisation decision**: ~14 s (~CNY 0.024) per 12k-token chunk, cached by content hash; end-to-end speedup 1.87×–2.55× at 14k–60k.
- **The local economics do not close**: digest + local is only 21% cheaper than a cache-enabled cheap cloud model.

The measurement harness now lives in [`bench/fidelity_bench.py`](bench/fidelity_bench.py) — run it on your own documents before trusting any compression prompt (exit 1 on low recall, a collapsed digest, or ratio too high).

## Built for weak local models that fall into loops

A 35B-class model running locally (we use **qwen4-35b-a3b on llama.cpp**) tends to repeat itself verbatim when thinking is off and temperature is low. In an agent loop it can fire the same command twenty times and still make no progress. Prompting does not fix a decoding loop; the proxy sits where it can see and cut it.

- **Inside one response** — the stream is held for a short warm-up window (600 chars or 2.5 s). A strict periodic repeat (16–160 chars, 3+ times, not a divider) is discarded and regenerated **once** with temperature ≥ 0.8 plus presence / frequency / repeat penalties and a one-line "don't repeat, give the conclusion" nudge. If the loop starts after text was already released, the stream is cut and logged instead of pretending nothing happened.
- **Across turns** — identical tool calls are signed per conversation. The **3rd** identical call appends a "try another approach, or say where you're stuck" note to the next request; the **5th** switches to "stop calling tools and explain the blocker to the user". Only the tail is touched, so the prefix cache stays intact.

Both layers are deterministic, add no model calls of their own, and are no-ops on normal traffic.

### Switches, and how to verify it actually fired

The GUI is bilingual (简体中文 / English — the toggle button shows the language you will switch to).

Both layers are on by default. In the GUI they are the **Loop guard (循环护栏)** row of the routing panel: two checkboxes, five number boxes, a **Self-test (自检)** button and a live intervention count. Saving writes `routing.json`, which the proxy re-reads on every request — **no restart, no environment variables**.

If you run the proxy by hand, the same seven knobs are environment variables (the GUI values win when both are present):

| Variable | Default | Meaning |
|---|---|---|
| `PROXY_LOOP_GUARD` | `1` | In-response guard master switch; `0` restores pass-through |
| `PROXY_LOOP_RETRIES` | `1` | How many times a looping response is dropped and regenerated |
| `PROXY_LOOP_WARMUP` | `600` | Warm-up window, in characters |
| `PROXY_LOOP_WARMUP_S` | `2.5` | Warm-up window, in seconds — whichever limit comes first releases the stream |
| `PROXY_LOOP_TOOL_GUARD` | `1` | Cross-turn tool-call guard master switch |
| `PROXY_LOOP_TOOL_NOTE_AT` | `3` | Identical call #N that appends the "try another approach" note |
| `PROXY_LOOP_TOOL_HARD_AT` | `5` | Identical call #N that switches to the hard stop |

Verification is a log line, not a claim. When the guard intervenes the proxy writes one of these (logs are in Chinese):

```
[/v1/chat/completions] 循环护栏：24 字重复 5 次，丢弃并重发（剩 0 次）
[/v1/chat/completions] 循环护栏：24 字重复 6 次，已放行内容无法回收，直接掐断
[8b417c46] 工具循环：Bash 已连续 4 次，下轮注入提醒
```

No such line on traffic you know loops? Either the guard is off, or the repetition was not strict. It only fires on exact periodic repetition — that is deliberate, a false positive would truncate a correct answer.

**Reading the counters** (自检 button → `retry / cut / tool_note / tool_hard`):

| What you see | What it means | What to do |
|---|---|---|
| All zeros but you have seen loops | The repeat was not strict — same dead end, different wording | Nothing; this layer only cuts verbatim cycles. Fix the task instead. |
| `retry` high, `cut` low | The nudge pulls the model back; the guard is doing its job | Leave it alone |
| `cut` high | The loop starts after 600 chars were already released | Raise warm-up to 1200–2000 chars, or lower temperature upstream |
| `tool_note` / `tool_hard` high | The agent is stuck on a problem, not decoding | Look at what the tool returns — empty results and errors, not a model bug |

## Features

**Compression**
- Checkpoint state engine: extracts goals / rules / facts / TODOs from history into a compact state block; filters harness & system-injected noise; detects user corrections ("not A, it's B") and goal drift.
- Dynamic compression ratio with density-adaptive band (clamped 0.50–0.75, honest UI when the band collapses to a fixed value).
- Hot-layer protection: recent messages and pinned facts are never compressed.
- Deterministic fidelity backfill: URLs, file paths, versions, IPs, emails, IDs and numbers are regex-extracted from the source and backfilled into summaries (inspired by [LLMLingua-2](https://arxiv.org/abs/2403.12968)'s force-reserve idea); token-boundary cut repair.
- Evidence folding: before a tool result is dropped, its evidence lines are folded into the checkpoint.
- Task modes (auto / table / legal-engineering / off): code blocks, tables and clauses kept verbatim when they matter.
- Parallel map-reduce digest with per-provider concurrency control; re-compaction of already-compressed history when it grows again.

**Cache awareness**
- Prefix-stable transforms + stored-prefix invalidation only when necessary.
- Live cache-hit telemetry: `reused` tokens from local engines, implicit/explicit hit tokens from cloud APIs, shown per turn.
- Tools fingerprint watch: alerts when tool definitions change (a one-byte change can zero out the hit rate).
- **Snapshot & rollback**: every turn takes a state snapshot; one click restores the conversation state to a chosen moment (one-shot, then normal operation resumes).

**Memory hygiene**
- Fact provenance: every fact carries `confirmed` / `unconfirmed`, volatility (numeric vs stable reference) and where it was written; the injected block marks facts that were not stated by the user.
- Injected-instruction defence: harness / MCP tool descriptions and hook output are filtered out of rules and decisions instead of becoming permanent "user constraints".
- Cross-session boilerplate detection: text that repeats verbatim across two separate conversations is treated as boilerplate and rejected — no word-list to maintain.

**Memory observability**
- Per-anchor echo tracking: which checkpoint anchors the model actually repeats back.
- Canary probes + cold deep-anchor questions: active recall checks, not just passive echo.
- Optional small-model "silent compliance" judge: not mentioned ≠ not followed.
- Dashboard chart: green = echo centroid (memory), purple = probe survival, gray = baseline; three consecutive turns under baseline → "lower the compression" advice. Low-confidence pools drawn as dots, pathological turns broken out — the chart tells you when not to trust it.
- Offline deterministic recall audit (`audit_recall.py`): identifier & constraint recall rates, loss lists, no model calls.

**Routing & control**
- Multi-upstream profiles: separate compression model and task model; local engine + cloud API mixing.
- Sampling takeover (temperature/top_p/top_k/seed), thinking-level override, max_tokens clamping — for cloud routes too since 3.56 (top-level `enable_thinking` + `reasoning_effort`).
- Duplex streaming: slice a streaming answer into segments, inject mid-answer messages, or interrupt with the already-shown partial answer.
- Time-window pricing per model, cost advisor, KPI history.
- i18n: Chinese / English UI.

**Engineering**
- 1138 offline, deterministic unit tests (`test_v2_units.py`); build gate refuses to package on red.
- Stress-tested at 320k / 600k token windows.
- Backoff & throttle handling for 429/5xx; per-request dump pairs for auditing.

## Duplex streaming: talk while the model is still answering

A normal streaming request is one long answer you can only interrupt by cancelling. With duplex mode on, the proxy slices the answer into segments and treats every segment boundary as a checkpoint where new user input can be injected - the client still receives one continuous SSE stream.

- **Segmented by visible text tokens, not by max_tokens.** The proxy counts `content` tokens (reasoning tokens are forwarded normally and not counted) and closes the upstream connection at the segment boundary once `chunk_tokens` is reached. Because `max_tokens` is not clamped, thinking models work too.
- **Injected messages between segments.** Each follow-up segment is sent as `base messages + assistant(all text so far) + user(note)`. If the queue holds a message, the note is `[longctx:duplex] 用户在你说话时插话：...`; otherwise it asks the model to continue and stop naturally once the original request is answered.
- **Interrupt with partial context (3.53).** When `send_policy=interrupt`, a new message cancels the in-flight stream and the new request carries the old question plus the part of the answer already shown to the user (up to 4000 chars, `PROXY_INTERRUPT_PARTIAL_CHARS`), so the model continues instead of starting over. `PROXY_INTERRUPT_PARTIAL=0` reverts to old-question-only.
- **Inject endpoint.** `POST /proxy/duplex/inject` with `{"key":"<conv key>"}` or `{"conv":[first two messages]}` plus `"text"` -> `{"ok":..., "queued": n}`; the text is picked up at the next segment boundary.
- **Barge-in (3.58).** With `duplex.barge_in` (default true) the proxy checks the inject queue on every SSE line and closes the upstream connection the moment a message arrives instead of waiting for the segment boundary; in the mock E2E the next segment starts 0.03 s after inject (0.20 s with `barge_in` off). `duplex.barge_in=false` reverts to boundary-only pickup.
- **Sentence-boundary cut (3.59).** Once `content` tokens reach `chunk_tokens`, the proxy waits for a sentence end (。！？；…!?; newline, or a non-numeric `.`) before closing the segment, up to `chunk_slack` extra tokens (default 24); `sentence_boundary=false` reverts to cutting at the token threshold.
- **Loop guard inside duplex (3.60).** Each segment is checked with the same periodic-repeat detector (`loop_signature`); on a repeat the segment is cut at once, the repeated tail is stripped from the text carried into the next segment, and the next note says the previous segment looped and not to repeat. `PROXY_LOOP_GUARD=0` (or `loop_guard.guard=false` in routing.json) reverts.
- **Connection prewarm (3.61).** While a segment is streaming, a background thread opens the next segment's TCP/TLS connection (`conn.connect()`) and the next segment reuses it; a stale prewarmed connection is retried once. `duplex.prewarm=false` reverts.
- **Reasoning carry-over (3.62).** With `duplex.keep_reasoning` (default false) the previous segment's reasoning excerpt (last 1200 chars) is appended to the next continuation note as plain text, so the model does not re-think from scratch — works with any provider (text, not a provider-specific field).
- **Duplex metrics (3.63).** Each duplex turn records `n_segments`, `total_s`, per-segment `seg_s`, `inject_to_next_s`, `repeat_rate_4gram`, `output_chars` and `cache_hit_tokens` into the conversation's live stats (`proxy-stats.json`).
- **Configuration** (`routing.json`, re-read per request; GUI: send policy -> Duplex slice):
  `{"duplex": {"enabled": true, "chunk_tokens": 320, "max_chunks": 40, "barge_in": true, "sentence_boundary": true, "chunk_slack": 24}}` - `chunk_tokens` 8..2000 (default 80), `max_chunks` 1..500 (default 40), invalid values fall back to defaults. GUI 5.2.1's "Duplex slice" send policy = duplex on + `send_policy=interrupt`.

Measured with qwen3.8-flash (thinking level=high, cap 40 segments): before the "stop when done" wording, chunk 80 grew to 3136 chars / 40 segments / 598 s; after: chunk 80 -> 851 chars / 10 segments / 149 s, chunk 160 -> 608 chars / 3 segments / 48 s, chunk 320 -> 553 chars / 1 segment / 22 s.

Live-proxy checks (2026-12-21, proxy 3.63-dev, `chunk_tokens=320`, barge-in on): `deepseek-v4.1-flash-1214` - 4 segments (segment 1 cut at 63 chars right after the injected message; inject to next segment 0.006 s), 956 chars in 24.7 s, 4-gram repeat 0.021. `qwen3.8-flash` (thinking) - 5 segments (segment 1 cut at 81 chars; inject to next segment 0.0 s), 1099 chars in 185.8 s, repeat 0.01. Recovery A/B (interrupt merge, cloud `qwen3.8-flash`, 2 prompts): continue with the shown partial vs restart old-question-only - keyword hit 2/2 both; 4-gram repeat 0.000 vs 0.056; new answer 92 vs 166 chars; 1.6 vs 2.1 s -> keep continue.

Boundaries: streaming only; each segment's prompt grows with the text already said; the inject endpoint is the only way to interject mid-answer; duplex is off by default. Since 3.56 thinking-level and sampling takeover also apply to cloud routes (top-level `enable_thinking` + `reasoning_effort`, not `chat_template_kwargs`).

## Architecture

```
Cherry Studio / any OpenAI-compatible client
        │   API base: http://127.0.0.1:8082/v1
        ▼
┌──────────────────────────────────────┐
│  proxy/proxy.py                      │  compress · checkpoint · route · measure
│    ├ checkpoint.py   state engine    │
│    ├ evidence.py     evidence fold   │
│    └ engine/src/longctx_mcp          │  map-reduce digest pipeline
└──────────────────────────────────────┘
        │                         │
        ▼                         ▼
  local engine               cloud task model
  127.0.0.1:8080             DeepSeek / Qwen / any OpenAI-compatible
        ▲
  GUI (app-src/main.py, tkinter): start/stop · profiles · KPI chart · rollback
```

The GUI is a launcher + dashboard: it runs `proxy/proxy.py` with a local Python interpreter and talks to it through files and a stats endpoint. The proxy itself is stdlib `http.server` + `httpx`.

## The memory closed loop

| Stage | Capability | Where |
|---|---|---|
| G1 | Compress once, keep the prefix stable | content-hash summary cache, `[longctx]` marks |
| G2 | Measure reality, not estimates | side-channel parse of upstream `usage` / cache fields |
| G3 | Per-anchor echo measurement | `parse_anchors` + `anchor_echo` |
| G4 | Silent-compliance judging (not mentioned ≠ not followed) | `judge_followed` (optional small model) |
| G5 | Re-inject what was ignored next turn | `remind_block`, capped |

Survey of related projects (context-canary, Letta/MemGPT, context-rot detectors, compression proxies such as tokenfold / copium / LLMLingua): each covers pieces; none closes G3→G4→G5. Details and sources: [docs/related-work.md](docs/related-work.md).

## Find your model's baseline - monitoring-only mode

You do not have to use compression at all. With echo/probe monitoring alone you can measure what your own model actually keeps:

1. Leave compression off, keep monitoring on.
2. Seed N key facts at growing context lengths (8K, then double: 16K, 32K, 64K, 128K).
3. After each step, ask back the earliest facts. The dashboard records the recall rate and the length where answers start to drift.
4. The curve you get - what this model still holds at what length - is your baseline.

What the measured limit is for:

- **Task splitting with evidence**: keep the instructions and facts that matter inside the limit; summarize and re-feed before crossing it instead of hoping the model remembers.
- **Compression timing stops being guesswork**: trigger it as you approach the limit, not after the context explodes.
- **Model choice gets data**: compare recall curves across models for your real workload (long-document translation vs multi-turn agents).
- **Regressions become visible**: re-run after a model or setting change; a curve shifted left is degradation you catch before your users do.

### Measured baselines from a real desktop (2026-12-03, GUI recall stats)

Same machine, same daily usage - three models, three very different baselines:

| Model | Baseline | Recall centroid | Sample |
|---|---|---|---|
| swift-1.5-iq3_xxs | **9%** | 24% | n=44 (manual) |
| qwen3.8-flash | **10%** | 45% | n=97 (manual) |
| qwen4-max-preview | **4%** | 11% | n=37 (auto) |

![baseline swift-1.5](docs/baseline-swift-15.png)

A 2.5x spread between models on identical usage is exactly why you measure first: task splitting, compression timing and model choice should follow your own curves, not a generic benchmark.

**Full-history echo rate (2026-12-06, every turn recorded in `kpi.jsonl`, anchor-weighted):**

| Model | Anchors | Echoed | Echo rate | Turns |
|---|---|---|---|---|
| qwen4-35b-a3b-q4km | 6,228 | 98 | **1.6%** | 269 |
| qwen4-max-preview | 4,934 | 330 | 6.7% | 264 |
| qwen3.8-flash | 2,577 | 183 | 7.1% | 218 |
| swift-1.5-iq3_xxs | 1,907 | 181 | 9.5% | 327 |

Different measure from the table above — that one is the 2026-12-03 GUI sample, this one is every recorded turn up to 2026-12-06 — so do not read the two side by side. The row that matters here is the first: qwen4-35b-a3b ran 269 turns of real agent traffic through the proxy, and what it produces when it fails is verbatim periodic repetition in the output stream. That is a decoding failure, caught at the stream, not something a better prompt fixes.

## Quick start (Windows)

1. Install **Python 3.10+** (tick "Add Python to PATH").
2. Install dependencies:
   ```cmd
   pip install -r requirements.txt
   ```
   (`httpx` is required; `tiktoken` is optional — without it token counts fall back to character estimates.)
3. Run the GUI from source:
   ```cmd
   python app-src\main.py
   ```
   Or build the exe first (below). First run creates `profiles.json` / `targets.json` / `pricing.json` next to the GUI with **empty API keys**.
4. Pick a compression profile, fill in the API key, save.
5. Two ways to run:
   - **Local engine**: a local OpenAI-compatible server listening on `127.0.0.1:8080`; choose the "local" profile, no key needed.
   - **Cloud-only**: add a cloud profile on the left (compression) **and** a task model on the right (answers), enable it. Both sides must be set — otherwise requests still go to `127.0.0.1:8080`.
6. Point your client's API base at:
   ```
   http://127.0.0.1:8082/v1
   ```
   The key you type in the client can be anything; the proxy uses the keys you configured. Start the proxy from the GUI before chatting.

### Build the GUI exe

```cmd
pip install pyinstaller
pyinstaller longctx-proxy-gui.spec
```

Put the produced exe in a folder **next to `proxy/` and `engine/`** (e.g. `app/`), and next to the exe create `python_path.txt` containing one line: the full path of a Python interpreter that has `httpx`/`tiktoken` installed. Alternatively set the `LONGCTX_PY` environment variable. Then double-click the exe.

`build.py` is the gated build: it runs the full test suite first and refuses to package on any failure.

> Unsigned executables trigger Windows SmartScreen — "More info → Run anyway" is the normal path.

## Reading the dashboard

- **Green line = echo centroid**: how much of the old checkpoint content the model still repeats back (20-turn rolling). It measures *memory*, **not cache**.
- **Purple line = probe survival**: active canary/cold-probe recall.
- **Gray line = baseline**; advice only compares like-for-like metrics.
- **Hit tok / hit rate column** = the engine's or cloud's own reported cache reuse. Hit rate → 0 means the prefix bytes changed or the session was evicted (expect a slow first token that turn). This is the *cache* signal — a different thing from the green line.
- **Rollback row**: pick a snapshot time, click once; the next turn restores state to that moment, then normal operation resumes.

## Offline recall audit

```cmd
set PROXY_DUMP=1            :: before starting the proxy
python audit_recall.py --latest
python audit_recall.py --json recall-report.json
```

Deterministic matching only (exact / normalized / char-bigram), no model calls: token retention, identifier recall (numbers, versions, paths, URLs, error codes, hashes), constraint recall, checkpoint coverage, and an explicit loss list.

## Optional: MCP long-document engine

`engine/src/longctx_mcp` also runs standalone as an MCP stdio server (32k precise splitting → per-chunk model calls → tree aggregation):

```cmd
pip install mcp
python -m longctx_mcp.server
```

The proxy imports the same package for its digest pipeline — keep `engine/src` next to `proxy/`.

## Tests

```cmd
python test_v2_units.py
```

1138 offline tests, no model calls, deterministic. The build gate (`build.py`) requires all green.

Fidelity harness (optional, needs an API endpoint and key): `python bench/fidelity_bench.py --corpus <dir>` — see [llm-digest-fidelity](https://github.com/abddba1313-art/llm-digest-fidelity) for corpus format and thresholds.

## Configuration knobs (excerpt)

| Variable | Meaning |
|---|---|
| `LONGCTX_BASE_URL` / `LONGCTX_API_KEY` / `LONGCTX_MODEL` | compression-model endpoint (env fallback) |
| `LONGCTX_PY` | interpreter used to run the proxy (frozen GUI) |
| `LONGCTX_PROXY_DIR` / `LONGCTX_PROXY_PATH` | override proxy location |
| `LONGCTX_MCP_JSON` | path to MCP-style config JSON for LLM settings |
| `PROXY_DUMP`, `PROXY_DUMP_DIR`, `PROXY_DUMP_KEEP`, `PROXY_DUMP_MAX_MB` | request dump pairs for auditing |
| `PROXY_HOT_TOKENS` | hot-layer size (recent messages never compressed) |
| `PROXY_ANCHOR_RATIO` / `PROXY_ANCHOR_MAX` / `PROXY_ANCHOR_JUDGE` / `PROXY_ANCHOR_REMIND_MAX` | anchor echo loop tuning |
| `PROXY_SNAP_KEEP` | snapshots kept for rollback (default 48) |

Most day-to-day settings live in the GUI (profiles, ratio, task mode, window, routing, pricing).

## References & what each feature is based on

| Basis | Used for |
|---|---|
| Anthropic, [*The components of agent memory*](https://www.anthropic.com/research/components-of-agent-memory) (2026) | fact provenance and volatility (3.47), keeping injected context small and index-like, and the injected-instruction / memory-poisoning defences (3.50 / 3.51) |
| LongMemEval, [arXiv 2410.10813](https://arxiv.org/abs/2410.10813) | abstention and knowledge-update probe types (3.43) |
| GAIR ContextRot, [arXiv 2606.29718](https://arxiv.org/abs/2606.29718) | terminal-state classification: give up / uncertain / confident / no answer (3.43) |
| [arXiv 2611.04169](https://arxiv.org/abs/2611.04169) | same-key conflicting facts as a primary long-context failure mode; conflict-source scan (3.42) |
| REMORY, [arXiv 2610.11287](https://arxiv.org/abs/2610.11287) | paired-judge protocol for the first action after re-injection (`first_action_eval.py`) |
| [LLMLingua-2](https://arxiv.org/abs/2403.12968) | force-reserve idea behind deterministic fidelity backfill |
| [longctx 对任务模型的帮助](docs/任务模型收益说明.md) | evidence tiers and prefix-stable replay write-up (moved in from longctx-suite v2.9) |

The loop breaker (3.48 / 3.49) is **not** paper-derived. It is an engineering response to decoding loops observed in local 35B-class models; we do not claim research novelty for it.

## Limitations (honest)

- **Echo ≠ recall.** A model can remember without repeating; the green line is a cheap passive proxy — probes and the offline audit exist to cover its blind spots.
- Compression is lossy by design. Fidelity backfill and evidence folding mitigate, not guarantee.
- Compressed history still grows turn over turn; enable re-compaction for very long sessions.
- Windows-first: the single-instance lock uses `msvcrt`; the GUI is tkinter. The proxy core is largely platform-neutral but not tested elsewhere.
- The GUI exe is unsigned (SmartScreen warning).
- The loop breaker only recognises *exact* repeats. The same intent expressed differently (a different command reaching the same dead end) is not caught; that layer is still on the model and the user.
- A loop that starts after the warm-up window has released text can only be cut, not retried — the already-sent tokens cannot be recalled.

## License

MIT-NC (MIT text + non-commercial clause). See [LICENSE](LICENSE).

---

## More from this account

- **[qwen4-7900xt-strata-tuning](https://github.com/abddba1313-art/qwen4-7900xt-strata-tuning)** — Strata tuning for Qwen4-35B-A3B on a single RX 7900 XT: **4,733 tok/s at 47K prefill**, 178.9 tok/s decode, per-kernel golden tests, 20 sections of wins and dead ends
- **[longctx-proxy](https://github.com/abddba1313-art/longctx-proxy)** — Long-context task monitoring: measure what the model actually remembers before compressing anything
- **[ImeBridge](https://github.com/abddba1313-art/ImeBridge)** — Offline type-to-translate bridge for Windows: single exe + GGUF, no Ollama
- **[Strata-1](https://github.com/abddba1313-art/Strata-1)** — Qwen3.8-Flash-Next on consumer hardware: one-click Windows / Linux install, local endpoints


---

## License & attribution (2026-12-22)

- License: **MIT-NC** (MIT text + non-commercial restriction). See `LICENSE`.
- The 5.2.3-5.2.7z9 changes and their end-to-end tests were developed with
  **DeepSeek V4.1 Flash (1214)** and **Qwen4 Max**; local-model control experiments used
  qwen4-35b-a3b-gsq-iq3s-uncensored-nocvec as the model under test.
- Desktop-control companion patches for Open Skydive 0.6.3 (UIA cards, read-back verification,
  risk guardrail, operating discipline, quota backoff, tool-retry) are shared separately;
  see `docs/CHANGELOG-5.2.7.md`.
