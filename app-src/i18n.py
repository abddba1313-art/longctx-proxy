# -*- coding: utf-8 -*-
"""界面语言：中文 ↔ English 切换。

设计要点
  * 中文是源语言，代码里写的都是中文串；t("中文") 在 zh 模式下原样返回。
    所以不切换时行为与之前完全一致，测试断言不受影响。
  * 切换靠遍历控件树登记「静态文本」，不逐个改构造点 —— 改动面小，
    不会漏掉后加的控件（下次加按钮自动被登记）。
  * 动态文本（状态栏、价目表标题、缓存模式下拉）由调用处过一遍 t()。
  * 计算结果报告与运行日志不在本表范围内：那是中文数字混排的 f-string，
    翻译要重构 pricing.py 的报告生成，风险远大于收益。
"""

from __future__ import annotations

ZH = "zh"
EN = "en"

# 中文原文 -> 英文。中文串是唯一 key，因此写错的 key 只会退化成中文，不会崩。
TR: dict[str, str] = {
    # ---- 四个区域 / 两张列表
    "压缩模型": "Compressor",
    "任务模型": "Task model",
    "成本建议": "Cost advice",
    "综合参数计算": "Parameter calculator",

    # ---- 任务模式（下拉框与说明）
    "任务模式": "Task mode",
    "自动": "Auto",
    "表格": "Table",
    "法律或工程规范": "Legal / standards",
    "关闭": "Off",
    "日常对话 / 编码 / 混合内容：按结构占比判断，代码块与表格占比高才整块保留":
        "Chat / coding / mixed: keep code and table blocks verbatim when they dominate.",
    "财报、对账、报表、数据分析：连续 3 行以上的表格整块原样保留":
        "Financial reports, reconciliation, data analysis: keep tables of 3+ rows verbatim.",
    "合同、条款、合规、制度文件，以及 GB/API/ASME 等工程规范："
    "4 条以上编号条款整块原样保留，不改措辞":
        "Contracts, clauses, compliance and engineering standards (GB/API/ASME): "
        "keep 4+ numbered clause lines verbatim, no rewording.",
    "短对话 / 纯聊天：不做结构直通，全部按普通文本压缩":
        "Short chats: no structure passthrough; compress everything as plain text.",
    "任务模式切换为「{name}」——已停止代理，请重新点击「启动代理」使新档生效。":
        "Task mode switched to \"{name}\" — proxy stopped. "
        "Click Start again to apply the new mode.",

    # ---- 老内容重压开关
    "更早的聊天记录太占地方时，再压一次":
        "Compact earlier chat history when it gets too large",
    "涨到": "at",
    "% 时": "%",
    ("勾上：更早的聊天记录涨到总长度的 {pct}% 时，把它们再压一遍，压到 {tgt}% 左右。\n"
     "压完会停顿几秒，之后又能接着聊很久。"):
        ("On: once earlier chat history reaches {pct}% of the total length, "
         "compact it again down to about {tgt}%.\n"
         "You'll wait a few seconds, then you can keep chatting for a long while."),
    ("不勾：聊天记录只增不减。超过模型能装下的长度后，请求会直接失败。\n"
     "除非你有别的办法控制长度，否则别关。"):
        ("Off: chat history only grows. Once it passes what the model can hold, "
         "requests fail outright.\n"
         "Unless you have another way to keep it short, leave this on."),

    # ---- 懒压缩开关
    "平时不压缩，攒够了再压":
        "Don't compress every turn — wait until it builds up",
    ("勾上：平时一个字都不改，聊天内容原样发给模型。\n"
     "等聊天记录涨到总长度的 {pct}% 时，才整体压一次，压到 {tgt}% 左右，然后继续原样发。\n"
     "好处是前面的细节不会被提前总结掉；代价是压缩那一下会停顿几秒。\n"
     "注意：上面那个开关也要勾上。只勾这个的话，到了 {pct}% 之后每轮都会重复压，"
     "钱花了体积也不降。"):
        ("On: nothing is rewritten — the conversation goes to the model as-is.\n"
         "Only when it reaches {pct}% of the total length is it compacted once, down to "
         "about {tgt}%, then it goes back to as-is.\n"
         "Upside: earlier detail isn't summarized away. Cost: that one turn "
         "pauses for a few seconds.\n"
         "Also turn on the switch above. With only this one on, every turn past "
         "{pct}% re-compacts again — you pay and the size never drops."),
    ("不勾（默认）：每轮都把老对话压到 1.4 万 token 左右。\n"
     "上下文小、出字快；但老内容很快被总结掉，细节会丢。"):
        ("Off (default): every turn compresses old chat down to about 14k tokens.\n"
         "Small context, fast first token; but old content gets summarized early "
         "and detail is lost."),
    "模型上下文": "Model context",
    "≈ {n:,} token（任务模型窗口 {ctx:,}）":
        "≈ {n:,} tokens (cloud task model window {ctx:,})",
    "≈ {n:,} token（窗口 {ctx:,}）": "≈ {n:,} tokens (window {ctx:,})",
    "≈ {n:,} token（本地引擎窗口 {ctx:,}）":
        "≈ {n:,} tokens (local engine window {ctx:,})",
    "≈ {n:,} token（按窗口 {ctx:,} 估）":
        "≈ {n:,} tokens (assuming a {ctx:,} window)",
    "上下文能力": "Context window",
    "token（按服务商填；填了才能换算压缩百分比）":
        "tokens (per provider; needed to convert the compression percentages)",
    "token（0 = 自动读本地引擎，读不到按 12.8 万算）":
        "tokens (0 = auto-read from the local engine; 128k if unavailable)",
    ("本地模型建议：上面填 50、下面填 70。\n"
     "本地窗口留给大文件的余量不多，压得太晚，一次大文件输入就可能直接失败。"):
        ("Local model recommendation: 50 above, 70 below.\n"
         "A local window leaves little headroom for a big file — compress too "
         "late and one large input can fail outright."),
    "压缩模型列表": "Compressor list",
    "任务模型列表": "Task model list",
    "运行日志": "Log",

    # ---- 列表表头
    "名称": "Name",
    "并发": "Lanes",
    "阈值": "Threshold",
    "API 链接": "API URL",
    "启用": "On",
    "模型": "Model",

    # ---- 通用按钮
    "新增": "Add",
    "复制": "Duplicate",
    "删除": "Delete",
    "添加": "Insert",
    "保存配置": "Save config",
    "保存列表": "Save list",
    "保存价目表": "Save prices",
    "设为默认": "Set default",
    "启动代理": "Start proxy",
    "停止": "Stop",
    # ---- 5.0.5 思考级别统一闸
    "思考级别": "Thinking level",
    "跟随客户端": "As client sends",
    "当前：跟随客户端（代理不改写思考档位）":
        "Now: as the client sends (the proxy leaves thinking levels alone)",
    "当前：{level}（代理删客户端档位、统一换成它；即时生效）":
        "Now: {level} (the proxy strips the client's level and forces this one; live immediately)",
    "获取价目": "Fetch prices",
    "测试连接 ▾": "Test ▾",
    "测试目标连接": "Test target",
    "Ping（1 token，几乎免费）": "Ping (1 token, nearly free)",
    "测预填充 / 生成速度（消耗额度）": "Benchmark prefill / decode (billable)",
    "计算建议": "Compute advice",
    "计算本地账": "Compute local time",
    "应用到启动参数": "Apply to launch args",
    "从代理读取": "Read from proxy",

    # ---- 压缩模型表单
    "API Key": "API Key",
    "显示": "Show",
    "价目链接": "Price page URL",
    "留空 = 按 API 链接自动识别（DeepSeek 官方 / 百炼）":
        "Empty = detect from API URL (DeepSeek / Bailian)",
    "并发路数": "Concurrency",
    "  1-64；百炼按量付费与 DeepSeek 实测 16 路为拐点":
        "  1-64; measured knee at 16 lanes (Bailian PAYG & DeepSeek)",
    "额外参数": "Extra params",
    "本地模型（127.0.0.1:8080，并发固定 1 路）":
        "Local model (127.0.0.1:8080, forced to 1 lane)",

    # ---- 任务模型表单
    "启用云端完成任务模型（压缩完转给它答题）":
        "Use a cloud model for the task (forward the digest to it)",
    "左侧「任务模型列表」独立选择/保存；启用后代理才把压缩结果转给它。":
        "Selected/saved independently in the list above; only when enabled "
        "does the proxy forward digests to it.",
    ("Key 留空 = 透传 Cherry Studio 里填的 Key。\n"
     "地址支持 https://host[:port][/path]，例如\n"
     "https://api.deepseek.com 或 .../compatible-mode/v1。\n"
     "模型留空 = 透传客户端请求里的 model。"):
        ("Empty key = pass through the key from Cherry Studio.\n"
         "Accepts https://host[:port][/path], e.g.\n"
         "https://api.deepseek.com or .../compatible-mode/v1.\n"
         "Empty model = pass through the client's requested model."),

    # ---- 价目表
    "完成任务模型价目（每百万 token）": "Task model prices (per 1M tokens)",
    "压缩模型价目（每百万 token）": "Compressor prices (per 1M tokens)",
    "时段": "Window",
    "输入": "Input",
    "输出": "Output",
    "缓存命中": "Cache hit",
    "缓存写入": "Cache write",
    "显式命中": "Explicit hit",
    "起": "From",
    "止": "To",
    "命中": "Hit",
    "写入": "Write",
    "显式": "Expl.",
    "缓存模式": "Cache mode",
    "自动缓存不计写入费；显式缓存另算一次创建费":
        "Auto cache: no write fee. Explicit cache: one build fee.",
    "无缓存": "No cache",
    "自动缓存": "Auto cache",
    "显式缓存": "Explicit cache",
    ("五个价格字段对着账单填：输入 / 输出 / 缓存命中 / 显式命中 / 缓存写入。\n"
     "「输入（缓存命中）」填命中列；「显式缓存命中」填显式列（不填沿用命中价）；\n"
     "「显式缓存创建」填写入列，只在选显式缓存时计费。\n"
     "时段支持跨零点（如 16:30-00:30），左闭右开。\n"
     "压缩比越小越省钱，下限由你的质量底线决定，价格算不出来。"):
        ("Fill the five fields from your bill: Input / Output / Cache hit /\n"
         "Explicit hit / Cache write.\n"
         "\"Input (cache hit)\" -> Hit column; \"Explicit cache hit\" -> Expl.\n"
         "column (falls back to Hit if blank); \"Explicit cache creation\" ->\n"
         "Write column, billed only in explicit mode.\n"
         "Windows may cross midnight (e.g. 16:30-00:30), half-open on the left.\n"
         "Lower ratio always costs less; the floor is your quality bar, not price."),

    # ---- 建议输入
    "每轮新增 token": "New tokens / turn",
    "压缩比": "Ratio",
    "  0.34 = 保留 34% 正文": "  0.34 = keep 34% of the body",
    "当前历史 token": "History tokens",
    "每轮输出 token": "Output tokens / turn",
    "  含思考；只影响整轮花销，不影响净收益":
        "  incl. reasoning; affects total cost only, not net saving",
    "最少每轮净省": "Min net saving / turn",
    "代理按实际请求统计": "measured by the proxy",
    "填好价目表后点「计算建议」。": "Fill the price tables, then click Compute advice.",

    # ---- 本地任务模型
    "本地预填充": "Local prefill",
    "本地生成": "Local decode",
    "压缩预填充": "Comp. prefill",
    "压缩生成": "Comp. decode",
    "压缩速度按单路实测填；测速自动填单路与合计。":
        "Fill compressor speed per single lane; benchmark fills both lanes & aggregate.",
    "并发实测合计": "Measured aggregate",
    "预填 /": "prefill /",
    "生成 tok/s": "decode tok/s",
    "路": "lanes",
    "0 = 未测；合计只用于首压 / 多段。":
        "0 = not measured; aggregate applies to first / multi-chunk only.",
    "压缩固定延迟": "Fixed latency",
    "秒": "s",
    "压缩并发": "Concurrency",
    "分段长度": "Chunk",
    "token": "token",
    "时间价值": "Time value",
    "元/时": "CNY/h",
    "每轮新增 / 压缩比 / 当前历史 / 每轮输出与「成本建议」页共用。":
        "New/turn, ratio, history and output/turn are shared with Cost advice.",
    "当前时段": "Current window",
    "计算口径": "Model",
    "建议压缩阈值": "Suggested threshold",
    "首压 / 多段": "First / multi-chunk",
    "当前配置阈值": "Current config",
    "时段切换时自动更新配置（代理需重启生效）":
        "Auto-update config on window change (restart proxy to apply)",
    ("本地模型不收 token 费，压缩在钱上是纯支出，买到的是时间。\n"
     "压缩模型的预填充/生成速度要按实际 API 填，它决定结论。"):
        ("A local model charges no tokens, so compression is pure cost that buys\n"
         "time. The compressor's prefill/decode speed must match your real API —\n"
         "it decides the verdict."),
    "填好速度后点「计算本地账」。": "Fill the speeds, then click Compute local time.",
    "还没有统计数据（代理没跑过长对话）":
        "No stats yet (the proxy hasn't served a long conversation)",

    # ---- 窗口标题
    "longctx-proxy 启动器": "longctx-proxy launcher",

    # ---- 状态栏 / 弹窗标题与提示
    "服务地址": "Service address",
    "空闲": "idle",
    "占用中": "in use",
    "运行中…": "running…",
    "已停止": "stopped",
    "地址格式不对": "bad address",
    "就绪": "Ready",
    "未选中配置": "no config selected",
    # 带占位符的实时状态（用 tf 翻译并填充）
    "运行中 · {host}:{port} → 8080 · PID {pid}":
        "running · {host}:{port} → 8080 · PID {pid}",
    "启动中… PID {pid}": "starting… PID {pid}",
    # 任务模型历史实况（状态条 + 会话表）
    "尚未观测到请求": "no requests observed yet",
    "任务模型实况 {total} tok · 正文 {body} + 工具 {tools} · 压缩前 {raw}":
        "task-model live {total} tok · body {body} + tools {tools} · was {raw}",
    "任务模型实况 {total} tok · 正文 {body} + 工具 {tools} · 压缩前 {raw} · 引擎实测 {usage}":
        "task-model live {total} tok · body {body} + tools {tools} "
        "· was {raw} · engine usage {usage}",
    "任务模型历史实况": "Task-model history",
    "每轮实际发给任务模型的历史大小（压缩后正文 + 工具定义）；「引擎实测」取响应 usage.prompt_tokens，未回传时显示 —；「命中」取响应 cached_tokens：本地是 conversation cache 复用的 reused，云端是隐式/显式缓存命中，0 是真 0（前缀断了或该模型不支持隐式缓存）、— 是上游没报；代理停止后显示最后记录。":
        "Real size actually sent to the task model each turn "
        "(compressed body + tool defs); 'engine usage' comes from the "
        "response's usage.prompt_tokens (— when absent); 'hit' comes "
        "from cached_tokens (local: conversation-cache reused; cloud: "
        "implicit/explicit cache hit) where 0 is a real 0 and — means the "
        "upstream did not report it; keeps the last record after the proxy "
        "stops.",
    "会话编号": "Session",
    "正文 tok": "Body tok",
    "工具 tok": "Tools tok",
    "合计 tok": "Total tok",
    "压缩前 tok": "Pre tok",
    "引擎实测 tok": "Engine usage tok",
    # 3.34 缓存命中读数（引擎/云端报的，不是代理测的）
    "命中 tok": "Cache-hit tok",
    "回滚会话：": "Rollback conv:",
    "恢复到：": "Restore to:",
    "恢复缓存到该时刻": "Restore cache to this time",
    "最近一次：{st} 恢复至 {t}": "last: {st} -> {t}",
    "时刻格式：HH:MM 或 HH:MM:SS": "time format: HH:MM or HH:MM:SS",
    "尚无快照：本版启动后每轮对话拍一张，也可手填时刻":
        "no snapshots yet: one is taken per turn since this build; "
        "you can also type a time",
    "写命令失败：{e}": "cmd write failed: {e}",
    "已下发，下一轮对话生效": "armed; takes effect on the next turn",
    "备注：选定时间后按按钮确定，只对下一次对话生效；"
    "后续对话的缓存不会回到选定的时间点。":
        "note: the restore applies to the NEXT turn only; later turns keep "
        "rolling forward and do not jump back to the picked time.",
    "命中率": "Hit rate",
    " · 缓存命中 {hit}（{rate}）": " · cache hit {hit} ({rate})",
    # 2.9.5 锚点回声
    " · 引擎实测 {usage}": " · engine usage {usage}",
    " · 锚点回声 {echoed}/{total}": " · anchor echo {echoed}/{total}",
    "（待提醒 {missed}）": " ({missed} pending remind)",
    "锚点回声": "Anchors",
    "更新时间": "Updated",
    # 弹窗标题
    "启动": "Start",
    "启动失败": "Start failed",
    "已在运行": "Already running",
    "端口被占用": "Port in use",
    "保存": "Save",
    "价目表": "Price table",
    "测速": "Benchmark",
    "测速并发": "Benchmark lanes",
    "测速会占用本机算力": "Benchmark will use local compute",
    "上一轮测速还没结束，请稍等。": "The previous benchmark is still running; please wait.",
    "本地引擎没开": "Local engine is not running",
    "127.0.0.1:8080 没有监听，测速请求会被拒绝。\n\n"
    "先把本地引擎启动（默认 127.0.0.1:8080）；如果要测云端压缩模型，"
    "先在左侧列表选中那条云端配置，再点「测试连接 → 测速」。":
        "Nothing is listening on 127.0.0.1:8080, so benchmark requests will be refused.\n\n"
        "Start the local engine first (default 127.0.0.1:8080). To benchmark a cloud "
        "compressor, select that config in the left list, then use "
        "\"Test connection -> Benchmark\".",
    "测速会消耗预充值额度": "Benchmark will spend prepaid credit",
    "并发路数（1-64）：\n每路都会发一条约 {n} token 的请求（取分段长度，最多 32,000）。":
        "Lanes (1-64):\nEach lane sends one request of about {n} tokens "
        "(chunk size, max 32,000).",
    "本地模型不计 token 费，但会占用本机算力。":
        "The local model has no token fee, but it uses local compute.",
    "按当前时段压缩价估算约 {yuan} 元（输入 {i} / 输出上限 {o} token）。":
        "Estimated at the current compressor price: about CNY {yuan} "
        "(input {i} / output up to {o} tokens).",
    "价目表当前时段的数字填得不对，金额未知。":
        "The price table has invalid numbers for this window; amount unknown.",
    "价目表当前时段没填压缩价，金额未知。":
        "No compressor price for this window; amount unknown.",
    "这会真实调用本地引擎，占用本机算力，不产生 token 费。":
        "This really calls the local engine, uses local compute, and incurs no token fee.",
    "这会真实调用 API，从预充值余额扣费；实际金额以服务商账单为准。":
        "This really calls the API and deducts from your prepaid balance; "
        "the provider's bill is authoritative.",
    "目标配置：{name}\n{url}\n\n将按 {lanes} 路并发，各发一条约 {n} token 的请求"
    "（取分段长度，最多 32,000），并要求生成最多 {maxout} token。\n\n"
    "{cost}\n\n{charge}\n结果受网络、排队、限流影响，只作初步参考。\n\n继续？":
        "Target config: {name}\n{url}\n\n"
        "Will run {lanes} lanes, each sending about {n} tokens "
        "(chunk size, max 32,000), and request up to {maxout} generated tokens.\n\n"
        "{cost}\n\n{charge}\n"
        "Results vary with network, queueing and rate limits; treat them as a rough guide.\n\n"
        "Continue?",
    "测试": "Test",
    "提示": "Notice",
    "错误": "Error",
    "这条配置缺少 API 链接或 API Key。":
        "This config is missing an API URL or API Key.",
    "启用了任务模型，但没填它的 API 链接。":
        "The cloud task model is enabled but has no API URL.",
    "代理已经在运行，先停止再启动。":
        "The proxy is already running. Stop it first.",
    "填写有误：": "Invalid input: ",
    "先在「压缩模型列表」里选一条。":
        "Select a row in the compressor list first.",
    "先在「任务模型列表」里选一条。":
        "Select a row in the task model list first.",
}

_lang = ZH


def get_lang() -> str:
    return _lang


def set_lang(lang: str) -> str:
    global _lang
    _lang = lang if lang in (ZH, EN) else ZH
    return _lang


def t(text: str) -> str:
    """按当前语言返回文本。zh 模式下恒等，因此默认行为与未做国际化时一致。"""
    if _lang == EN and isinstance(text, str):
        return TR.get(text, text)
    return text


def tf(template: str, **kw) -> str:
    """先按语言翻译模板，再填充占位符。"""
    return t(template).format(**kw)


def other(text: str) -> str | None:
    """反查：给英文找中文（用于把动态拼接串的当前值换回 key）。"""
    if _lang != EN:
        return None
    for zh, en in TR.items():
        if en == text:
            return zh
    return None


def collect(root) -> list[tuple]:
    """遍历控件树，登记所有静态文本，返回可重放的登记表。

    每项：(widget, kind, key, zh)
      kind="text"    -> widget.configure(text=...)
      kind="heading" -> widget.heading(key, text=...)   key 是列名
      kind="menu"    -> widget.entryconfigure(key, label=...)
    """
    reg: list[tuple] = []

    def note(widget, kind, key, value):
        if isinstance(value, str) and value.strip() and value in TR:
            reg.append((widget, kind, key, value))

    def walk(widget):
        cls = widget.winfo_class()
        if cls in ("TLabel", "TButton", "TCheckbutton", "TRadiobutton",
                   "TMenubutton", "TLabelframe", "Label", "Button",
                   "Checkbutton", "Radiobutton", "Menubutton", "LabelFrame"):
            # 动态文本（状态栏、带模型名的价目表标题）由各自的 setter 过 t()，
            # 登记了反而会在切换时把实时值冲掉，故跳过。
            if not getattr(widget, "_i18n_skip", False):
                try:
                    # 绑了 textvariable 的标签由变量自己维护，登记了反而会
                    # 把 text= 写死、断开绑定（值恰好等于某个 key 时才会踩到）。
                    # LabelFrame / Button 没有这个选项，取不到就当空。
                    try:
                        bound = str(widget.cget("textvariable") or "")
                    except Exception:
                        bound = ""
                    if not bound:
                        note(widget, "text", None, widget.cget("text"))
                except Exception:
                    pass
        cls_name = type(widget).__name__
        if cls_name == "Treeview":
            for col in (("#0",) + tuple(widget["columns"])):
                try:
                    note(widget, "heading", col, widget.heading(col).get("text"))
                except Exception:
                    pass
        if cls_name == "Menu" or cls == "Menu":
            try:
                # Tk 的 index("end") 返回的是**最后一项的下标**，不是项数，
                # 直接用 range() 会漏掉最后一条菜单项。
                last = widget.index("end")
                if isinstance(last, str):
                    last = -1
                for i in range(int(last) + 1):
                    note(widget, "menu", i, widget.entrycget(i, "label"))
            except Exception:
                pass
        for child in widget.winfo_children():
            walk(child)

    walk(root)
    return reg


def apply_lang(root, registry: list[tuple]) -> None:
    """按当前语言重放登记表。"""
    en = _lang == EN
    for widget, kind, key, zh in registry:
        value = TR[zh] if en else zh
        try:
            if kind == "text":
                widget.configure(text=value)
            elif kind == "heading":
                widget.heading(key, text=value)
            elif kind == "menu":
                widget.entryconfigure(key, label=value)
        except Exception:
            pass  # 控件已销毁：忽略，下次重建时会重新登记

# ---- 5.1.8: missing GUI strings + fixes (statics, dynamic status templates, dialogs)
TR.update({
    '路由监控': 'Route monitor',
    '只想观测不想动内容：请求逐字节原样转发，不压缩、不截断、不注入；实况与超阈计数照常': 'Observe only: requests are forwarded byte-for-byte — no compression, truncation or injection; live stats and over-threshold counts stay on.',
    '上下文调制监测': 'Context-modulation monitor',
    '调制等于生成式改写，本档不改写：原文逐字直通不压缩；台账/探针/提醒/回声率全速运行——想对照「压缩在不在场」的差别用这档': 'Modulation means generative rewriting; this mode rewrites nothing — raw text goes straight through (no compression), while the ledger, probes, reminders and echo rate run at full speed. Use it to compare with vs without compression.',
    '列表名称': 'List name',
    '模型官方名称': 'Official model name',
    '建议上下文': 'Suggested context',
    'token（查社区：记得最稳的区间；原生 1M 也常填 200000）': 'tokens (check the community: the range that remembers most reliably; even native 1M often uses 200000)',
    '思考上限 (0=不改)': 'Thinking cap (0 = leave as is)',
    '闭环 KPI：等代理出数据': 'Closed-loop KPI: waiting for proxy data',
    '调取线图': 'Chart source',
    '线图时间范围': 'Chart time range',
    '基线:': 'Baseline:',
    '更新基线': 'Update baseline',
    '冲突源': 'Conflicts',
    '更新失败': 'Update fails',
    '图怎么看（绿、紫、灰三条线共用一个百分比刻度）\n· 绿线＝回声重心：旧内容里还有多少被模型照着复述出来，取最近 20 轮的平均。线越高，说明旧记忆越还在。\n· 只丢不摘当轮（drp>0）绿线画断口、也不进基线：那轮旧内容被整条删除，测的是删除不是记忆。\n· 紫线＝换说法命中重心：换个问法去问旧内容，答对比例的平均。它测"真记得"，不是"照抄"。\n· 青线＝弃答率：问它没埋过的东西，多少轮老实说"没提过"。它高，"记得"里的编造水分少。\n· 红线＝更新失败率：同键改过口的值，回问还在吐旧值的占比。它高＝旧对手句在带偏模型。\n· 棕线＝放弃率：回答里 give-up/uncertain 的占比（GAIR 口径）。连升 3 轮＝窗口没满就先躺平，该压缩/重喂。\n· 灰虚线＝基线（参考水位），右端标数值。攒够 20 轮合格数据才画；不够就空着，也不给降档建议。合格＝池子里≥5 条、上下文≤10 万 token、没在退避。\n· 一段段小点＝数据还不够置信（绿线池子<5、紫线问得<3 次），只供看、不作判断依据。\n· 没有基线时绿线照常画，自己就是参照；若基线是用"探针存活率"算的（回声数据不够时的退路），灰线只当参照，不跟绿线比、不给建议。\n\n基线怎么来\n· 「基线」下拉选"自成一组"＝这个模型自己攒自己的线，没攒够就不在图上显示基线；选某个组＝共用那组的基线。\n· 本模型自己一条合格数据都没有时，共用线只作参照，不会拿别人的水位判你降档。\n· 「更新基线」＝用某模型全部合格数据重算一条线（同样要够 20 轮）。\n\n三个按钮各管一件事\n· 「线图时间范围」＝绿线看哪段时间（近 30 分钟~3 天／近 60 轮／全部）。\n· 「调取线图」＝绿线用哪款模型的历史数据。\n· 「基线」下拉＝只决定灰线，跟前两个互不影响。\n\n什么时候该调上下文\n· 绿／紫线末端连续 3 轮以上压在灰线下面 → 文字行提示"建议降一档"。\n· 线在灰线上面且探针全活 → 可以试升一档。\n· 单轮忽高忽低不算数，只看连续趋势。\n\n其它\n· 点历史实况表某一行＝图只看那条会话；想取消，在「线图时间范围」弹窗里清掉过滤。\n· 远期＝被丢掉的旧消息里的标识符，模型还能不能自发认出来；换说法＝代理换非字面问法搭车核实真召回。\n· 历史实况表的「命中 tok／命中率」是引擎或云端自己报的缓存数（本地＝conversation cache 复用的 reused，云端＝隐式/显式命中），跟绿线紫线不是一回事：命中率掉 0 是前缀字节被改了或会话被踢出缓存（那一轮首包会明显变慢，工具定义变一个字节就能造成，日志里的 tools fp 变了会喊一声）；绿线掉是内容没被复述出来。命中 0 是数据不是缺测，— 才是上游没报。\n· 探针只测"看没看见"，不测"懂没懂"。这条曲线只用来决定要不要降档，别拿它下"记忆力变好"的结论。': 'How to read the chart (green, purple and grey lines share one percentage scale)\n· Green line = echo centroid: how much old content the model still repeats back, averaged over the last 20 turns. Higher = old memory still present.\n· A turn that only dropped without extracting (drp>0) breaks the green line and is excluded from the baseline: that turn deleted old content outright, so it measures deletion, not memory.\n· Purple line = paraphrase-hit centroid: asking about old content in different words, averaged hit rate. It measures real recall, not copying.\n· Teal line = abstention rate: when asked about things never planted, how often it honestly says "not mentioned". Higher = less fabrication in what it "remembers".\n· Red line = update-failure rate: values that were changed under the same key but still come back as the old value. Higher = old rival sentences are steering the model.\n· Brown line = give-up rate: share of give-up/uncertain answers (GAIR definition). 3 consecutive rises = giving up before the window is full; compress / refeed now.\n· Grey dashed line = baseline (reference level), value printed at the right end. Drawn only after 20 valid turns; otherwise left blank and no downshift advice is given. Valid = pool >= 5, context <= 100k tokens, not in backoff.\n· Dotted segments = not enough confidence yet (green pool < 5, purple asked < 3 times); shown for reference only, not used for decisions.\n· Without a baseline the green line still draws and refers to itself; if the baseline was computed from "probe survival" (the fallback when echo data is short), the grey line is reference only — it is not compared with the green line and triggers no advice.\n\nWhere the baseline comes from\n· Baseline dropdown "own group" = this model builds its own line; until it has enough data no baseline is shown. Picking a group = share that group\'s baseline.\n· If this model has no valid data of its own, a shared line is reference only — it will not judge downshift by someone else\'s level.\n· "Update baseline" = recompute a line from all valid data of one model (also needs 20 turns).\n\nWhat the three buttons do\n· "Chart time range" = which time span the green line covers (30 min..3 days / last 60 turns / all).\n· "Chart source" = which model\'s history feeds the green line.\n· "Baseline" dropdown = decides the grey line only; independent of the other two.\n\nWhen to adjust context\n· Green / purple line ends below the grey line for 3+ consecutive turns → the text line suggests shifting down one step.\n· Line above the grey line with probes all alive → you can try one step up.\n· Single-turn spikes do not count; only sustained trends do.\n\nOther\n· Clicking a row in the live session table = chart shows that session only; clear the filter in the "Chart time range" dialog to undo.\n· Long-range = identifiers from dropped old messages — can the model still recall them unprompted; paraphrase = the proxy asks in non-literal wording to verify real recall.\n· The "cache-hit tok / hit rate" columns in the live table are the engine\'s or cloud\'s own cache counts (local = conversation-cache reused; cloud = implicit/explicit hits). They are not the green/purple lines: hit rate 0 means the prefix bytes changed or the session was evicted (that turn\'s first token is much slower; one changed byte in the tool definitions does it — the log warns when tools fp changes); the green line dropping means content was not repeated. Hit 0 is data, not a missing measurement; — means the upstream did not report it.\n· Probes only test "was it seen", not "was it understood". Use this curve only to decide whether to shift down — do not read it as "memory got better".',
    '路由接管（8080 面板 → 8082，保存即生效）': 'Routing takeover (8080 panel → 8082, saved = live)',
    '循环护栏': 'Loop guard',
    '单轮': 'In-response',
    '跨轮工具': 'Cross-turn tools',
    '重发': 'Retries',
    '预热字': 'Warm-up chars',
    '预热秒': 'Warm-up sec',
    '提醒第N次': 'Note at #N',
    '叫停第N次': 'Stop at #N',
    '自检': 'Self-test',
    '双工切片': 'Duplex slicing',
    '双工切片参数': 'Duplex slicing options',
    '段token': 'Chunk tokens',
    '最多段': 'Max chunks',
    '（流式回答按正文 token 切段续写；插话：POST /proxy/duplex/inject）':
        '(Streaming replies are cut by content tokens and continued; interject: POST /proxy/duplex/inject)',
    '防重复（空=不设，仅本地引擎）': 'Anti-repetition (empty = off, local engine only)',
    '存在惩罚': 'Presence penalty',
    '频率惩罚': 'Frequency penalty',
    '重复惩罚': 'Repeat penalty',
    '采样接管': 'Sampling takeover',
    'seed(空=随机)': 'seed (empty = random)',
    '输出max_tok(空=跟随思考上限)': 'max_tokens (empty = follow thinking cap)',
    '发送策略': 'Send policy',
    '跟随': 'Follow',
    '等待': 'Wait',
    '打断': 'Interrupt',
    '隐藏思考': 'Hide thinking',
    '对话存档': 'Chat archive',
    '计算口径：—': 'Basis: —',
    '每轮新增 / 动态压缩比 / 当前历史 / 每轮输出与「成本建议」页共用。': 'New/turn, dynamic ratio, current history and output/turn are shared with the Cost advice tab.',
    '最大上下文': 'Max context',
    'token（去社区查：该模型记得最稳的区间；原生 1M 也建议先填 200000）': 'tokens (check the community: the range this model remembers most reliably; even native 1M — fill 200000 first)',
    '自动（推荐）': 'Auto (recommended)',
    '只改上面两个数：想记得更多就把「建议上下文」调大；想更快/更省钱就调小。压缩时机、热层、复位都会自动算。': 'Only change the two numbers above: raise Suggested context to remember more, lower it to go faster / spend less. Compression timing, hot layer and reset are derived automatically.',
    '记录原始数据与转发数据': 'Record raw and forwarded data',
    '打开数据目录': 'Open data folder',
    '分析数据': 'Analyze data',
    '开启后，系统会保存您发送的原始请求和收到的转发回应，方便日后核对或排查问题。': 'When on, raw requests and forwarded responses are saved for later checks or troubleshooting.',
    '动态压缩比': 'Dynamic ratio',
    '压缩比': 'Ratio',
    '生效中：无——列表没有启用项，代理没有任务模型可转发': 'Active: none — nothing enabled in the list, so the proxy has no task model to forward to',
    '未命名': 'Unnamed',
    '(未命名)': '(unnamed)',
    '是': 'yes',
    '(空)': '(empty)',
    '(本地 127.0.0.1:8080)': '(local 127.0.0.1:8080)',
    '（透传客户端模型名）': "(pass through the client's model name)",
    '（未填地址）': '(no URL)',
    '路由监控直通：等待请求（内容逐字节原样转发）': 'Route-monitor passthrough: waiting for requests (content forwarded byte-for-byte)',
    '上下文调制监测：等待请求（原文直通，台账全速）': 'Context-modulation monitor: waiting for requests (raw passthrough, ledger at full speed)',
    ' · 路由监控直通 {n} 次': ' · route-monitor passthrough {n}×',
    '（超阈 {n} 次，未拦截）': ' ({n} over threshold, not blocked)',
    ' · 调制监测：原文直通，台账全速': ' · modulation monitor: raw passthrough, ledger at full speed',
    ' 默{n}': ' silent {n}',
    '已保存：{on}': 'Saved: {on}',
    '单轮关': 'in-response off',
    '·跨轮': ' · cross-turn',
    '·跨轮关': ' · cross-turn off',
    ' · 代理已介入：重发 {r} 次 / 掐断 {c} 次 / 工具提醒 {t} 次 / 工具叫停 {h} 次': ' · proxy intervened: retry {r} / cut {c} / tool note {t} / tool stop {h}',
    ' · 代理未运行，读不到介入计数': ' · proxy not running — intervention counts unavailable',
    '未保存过：全部透传（旧行为）': 'Never saved: full passthrough (old behaviour)',
    '接管{state} · 策略{p}{hide}{arch} · 即时生效': 'Takeover {state} · policy {p}{hide}{arch} · live now',
    '开': 'on',
    '关': 'off',
    ' · 思考隐藏': ' · hide thinking',
    ' · 存档中': ' · archiving',
    '手动配置：正文目标按手动值；热层/回灌/锚点用默认值（自动派生只对云端自动窗口生效）': 'Manual config: body target from the manual value; hot layer / refill / anchors use defaults (auto-derivation applies to the cloud auto window only)',
    '（最大上下文未填，按 96K 估算）': ' (max context empty; assuming 96K)',
    '自动参数：窗口 {w}K · 涨到 {gate}K 压到 {to}K · 复位 {reset}K · 热层 {hot}K · 回灌 {cp} · 锚点 {pin}{note}': 'Auto params: window {w}K · trigger at {gate}K → compress to {to}K · reset {reset}K · hot layer {hot}K · refill {cp} · anchors {pin}{note}',
    '当前生效：来自任务模型「{name}」；改这里请到左侧任务模型列表': 'Active: from task model "{name}"; change it in the task model list on the left',
    '当前生效：本配置；任务模型启用后会自动切到任务模型的值': 'Active: this config; once a task model is enabled this switches to its values',
    '区间塌缩为固定值 {hi}': 'band collapsed to a fixed {hi}',
    '实际区间 {lo}~{hi}': 'actual band {lo}~{hi}',
    '默认 {d}，±0.10（{dlo}~{dhi}）；当前 {v} = 保留 {pct}% 正文，{band}': 'Default {d}, ±0.10 ({dlo}~{dhi}); current {v} = keep {pct}% of the body, {band}',
    '{v} = 保留 {pct}% 正文（固定比例）': '{v} = keep {pct}% of the body (fixed ratio)',
    '稳态1段/单路': 'steady 1 chunk / single lane',
    '稳态{c}段/{l}路合计': 'steady {c} chunks / {l}-lane aggregate',
    '稳态{c}段/{l}路线性': 'steady {c} chunks / {l}-lane linear',
    '只有 1 段，按单路': 'Only 1 chunk — single lane',
    '单路': 'single lane',
    '{l} 路合计': '{l}-lane aggregate',
    '{l} 路线性': '{l}-lane linear',
    '无': 'none',
    '{c} 段 / {w} 波，{t}s（{mode}）；打平 {ft}': '{c} chunks / {w} waves, {t}s ({mode}); break-even {ft}',
    '无法计算': 'Cannot compute',
    '按当前速度不划算，无建议阈值': 'Not worth it at current speed; no suggested threshold',
    '{total}（总正文·{mode}）  纯历史 {history}  目标正文 {target}': '{total} (total body · {mode})  pure history {history}  target body {target}',
    '计算口径：阈值按单路；首压 {c} 段按 {b} 路实测合计': 'Basis: threshold per single lane; first compress {c} chunks at measured {b}-lane aggregate',
    '计算口径：按 {b} 路实测合计折算': 'Basis: scaled by measured {b}-lane aggregate',
    '计算口径：未测并发合计，按 {l} 路线性放大': 'Basis: no measured aggregate; scaled linearly by {l} lanes',
    '{th} / 自动 {w}K 窗口（85% 触发，压到 45%）': '{th} / auto {w}K window (trigger at 85%, compress to 45%)',
    '塌缩固定 {hi}': 'collapsed {hi}',
    '{th} / 目标正文 {tm} / 动态压缩比 {ra}（{band}）': '{th} / target body {tm} / dynamic ratio {ra} ({band})',
    '{th} / 目标正文 {tm} / 压缩比 {ra}': '{th} / target body {tm} / ratio {ra}',
    '{start}-{end}  （系统时间 {now}）': '{start}-{end}  (system time {now})',
    '当前时间不在压缩模型价目表内': 'Current time is not covered by the compressor price table',
    '样本 {s}, 中位 {m}, 更新 {u}': 'Samples {s}, median {m}, updated {u}',
    '样本 {samples}，中位 {m}，更新 {u}': 'Samples {samples}, median {m}, updated {u}',
    '近 60 轮（默认）': 'Last 60 turns (default)',
    '近 30 分钟': 'Last 30 minutes',
    '近 1 小时': 'Last 1 hour',
    '近 3 小时': 'Last 3 hours',
    '近 6 小时': 'Last 6 hours',
    '近 12 小时': 'Last 12 hours',
    '近 24 小时': 'Last 24 hours',
    '近 3 天': 'Last 3 days',
    '全部（尾 400 行）': 'All (last 400 rows)',
    '路由监控模式：内容逐字节直通，无检查点台账——回声率/探针/降档建议已暂停；token 实况见下方实况表': 'Route-monitor mode: content forwarded byte-for-byte, no checkpoint ledger — echo/probe/downshift advice paused; token stats in the live table below',
    '绿线依据的时间段（灰线基线不受影响）：': 'Time span for the green line (the grey baseline is unaffected):',
    '清除会话过滤（当前：{f}）': 'Clear session filter (current: {f})',
    '确定': 'OK',
    '取消': 'Cancel',
    '还没有 kpi.jsonl，代理跑起来再说。': 'No kpi.jsonl yet — start the proxy first.',
    '图上没有数据。': 'No data in the chart.',
    '调取线图：绿线数据来源': 'Chart source: data for the green line',
    '用哪款模型的历史数据生成绿线走势（灰线仍由「基线」下拉决定）：': "Which model's history should drive the green line (the grey baseline still follows the Baseline dropdown):",
    '当前档（跟随实际运行：{m}）': 'Current (follows live traffic: {m})',
    '{m}（{c} 轮）': '{m} ({c} turns)',
    '换了模型，用哪条基线？': 'Model changed — which baseline?',
    '任务模型换成了「{m}」，台账里还没有它的线。\n共用=只当参照、不给本档出降档建议；\n自成=攒够 20 合格轮再画灰线。': 'The task model changed to "{m}", and the ledger has no line for it yet.\nShare = reference only, no downshift advice for this model;\nOwn = collect 20 valid turns before drawing a grey baseline.',
    '共用「{g}」（{m}·{p}%·n={n}·{s}）': 'Share "{g}" ({m} · {p}% · n={n} · {s})',
    '先不共用——自己攒': "Don't share yet — collect my own",
    '好': 'OK',
    '更新基线：选择模型': 'Update baseline: choose a model',
    '用哪款模型的全部有效数据生成新基线（覆盖该模型基线组的旧基线）：': "Use all valid data from which model to build the new baseline (overwrites that group's old baseline):",
    '{m}（共 {c} 轮）': '{m} ({c} turns total)',
    '还没有数据，无从更新。': 'No data yet — nothing to update.',
    '删除“{name}”？': 'Delete "{name}"?',
    '删除': 'Delete',
    '至少要保留一条压缩模型。': 'Keep at least one compressor model.',
    'API 链接和 API Key 都要填。': 'Both API URL and API Key are required.',
    '测试连接': 'Test connection',
    '按当前价格压缩永远不划算，没有可用的阈值。': 'At current prices compression never pays off; no usable threshold.',
    '按当前速度，压缩在时间上不划算，没有可用的触发阈值。\n把压缩模型的生成速度填成实际值再看，或不要开压缩。': "At current speeds compression does not pay in time; no usable trigger threshold.\nFill the compressor's real decode speed and retry, or leave compression off.",
    '本地模型': 'Local model',
    '成本建议': 'Cost advice',
    '先在左侧选一条任务模型，并填 API 链接。': 'Select a task model on the left and fill its API URL.',
    'Key 留空是透传模式：这里没有 Key 可测。\n请在 Cherry Studio 里直接发一条消息验证。': 'An empty key means pass-through mode: there is no key to test here.\nSend a message from Cherry Studio to verify.',
    '代理正在运行，退出会一起停止它。继续？': 'The proxy is running; quitting will stop it too. Continue?',
    '退出': 'Quit',
    '没有收到流式内容（服务端可能不支持 stream）': 'No streaming content received (server may not support stream)',
    'Key 不对或没有权限。': 'Wrong key or no permission.',
    '地址或模型名不对：链接应到 /v1 这一级，模型名按服务商文档填。': 'Wrong URL or model name: the URL should end at /v1 and the model name should follow the provider docs.',
    '目标端口拒绝连接：本地配置要先把 127.0.0.1:8080 的引擎启动；要测云端模型，先在左侧列表选中云端那条配置再测。': 'Connection refused: for a local config start the engine on 127.0.0.1:8080 first; to benchmark a cloud model, select that config in the list on the left first.',
    '先在「压缩模型列表」里选一条。': 'Select a row in the compressor list first.',
    '先在「任务模型列表」里选一条。': 'Select a row in the task model list first.',
    '服务 IP 不能为空': 'Service IP cannot be empty',
    '服务端口必须是数字': 'Service port must be a number',
    '服务端口需在 1-65535 之间': 'Service port must be between 1 and 65535',
    '格式应为 IP:端口，例如 127.0.0.1:8082': 'Format must be IP:port, e.g. 127.0.0.1:8082',
    '已有一个 longctx GUI 实例在运行。\n多开会用旧内存状态覆盖配置（任务模型切换会被回滚），请用已有窗口。': 'Another longctx GUI instance is already running.\nMultiple instances overwrite config with stale in-memory state (task-model switches get rolled back); please use the existing window.',
    '压缩速度按单路实测填；测速自动填单路与合计。': 'Fill compressor speed per single lane; the benchmark fills in both the single-lane and aggregate speeds.',  # fix
    '计算口径': 'Basis',  # fix
    '锚点回声': 'Anchor echo',  # fix
    '（待提醒 {missed}）': ' ({missed} pending reminders)',  # fix
    '任务模型实况 {total} tok · 正文 {body} + 工具 {tools} · 压缩前 {raw}': 'Task-model live {total} tok · body {body} + tools {tools} · pre-compress {raw}',  # fix
    '任务模型实况 {total} tok · 正文 {body} + 工具 {tools} · 压缩前 {raw} · 引擎实测 {usage}': 'Task-model live {total} tok · body {body} + tools {tools} · pre-compress {raw} · engine reported {usage}',  # fix
    ' · 引擎实测 {usage}': ' · engine reported {usage}',  # fix
    ' · 缓存命中 {hit}（{rate}）': ' · cache hit {hit} ({rate})',  # fix
})

# ---- 5.1.8 part 2: dialog/popup strings
TR.update({
    '（透传客户端模型名）': "(pass through the client's model name)",
    '（未填地址）': '(no URL)',
    '生效中：{n} @ {u}': 'Active: {n} @ {u}',
    '历史实况里还没有会话，没有可导出的内容。': 'No sessions in the live table yet — nothing to export.',
    '导出': 'Export',
    '写文件失败：{e}': 'Could not write file: {e}',
    '导出失败': 'Export failed',
    '导出完成': 'Export complete',
    '已导出：\n{path}\n': 'Exported:\n{path}\n',
    '\n（这条会话还没有检查点台账，文件里只有实况统计。）': '\n(This session has no checkpoint ledger yet; the file has live stats only.)',
    '\n要打开所在文件夹吗？': '\nOpen the containing folder?',
    '导出出错：{e}': 'Export error: {e}',
    '降档建议': 'Downshift advice',
    '重心连续 {below} 轮低于上期基线，模型注意力效能下滑。二选一：\n\n① 把「建议上下文」改小一档（如 320k→265k）——这条在你侧；\n\n② 把本会话历史导出成 .md，新开客户端窗口贴入，轻装上阵恢复推理效能——这条代理代办，点下面按钮即可。': "The centroid has been below the previous baseline for {below} turns in a row: attention efficiency is dropping. Pick one:\n\n① Lower Suggested context by one step (e.g. 320k→265k) — this one is on your side;\n\n② Export this session's history as .md and paste it into a fresh client window to recover reasoning efficiency — the proxy does this one; click the button below.",
    '（本弹窗每个降档周期只提醒一次；判据解除后再次成立才会再弹。）': '(This popup fires once per downshift cycle; it returns only after the condition clears and triggers again.)',
    '一键导出本会话为 .md': 'Export this session as .md',
    '知道了': 'Got it',
    '「{model}」→ 组「{grp}」：{note}\n门槛：池≥{pool} · 前 {maxk} 千 token · 非退避轮。\n多跑几轮再更新。': '"{model}" → group "{grp}": {note}\nGate: pool ≥ {pool} · first {maxk}k tokens · non-backoff turns.\nRun more turns before updating.',
    '已把「{grp}」的基线更新为 {pct}%（口径：{metric}，用「{model}」的 {n} 轮有效数据）。\n台账：{path}': 'Baseline for "{grp}" updated to {pct}% (basis: {metric}, from {n} valid turns of "{model}").\nLedger: {path}',
    '更新失败：{e}': 'Update failed: {e}',
    '回声率': 'echo rate',
    '探针存活率': 'probe survival',
    '还没扫到同键不同值的冲突句。': 'No conflicting values for the same key found yet.',
    '（当前会话过滤 {f}）': ' (session filter: {f})',
    '共 {n} 个键出现了互相打架的值。轮数大的是新值；选中键组点「钉最新」＝下一轮起旧对手句直接从转发上下文删行（压缩/监测模式都生效），钉定值同时追加进检查点。同轮出现多个值多半是回声噪声，先人工核对。': '{n} keys have conflicting values. The higher turn count is the new value; select a key group and click "Pin latest" → from the next turn the old rival lines are dropped from the forwarded context (works in compress/monitor modes) and the pinned value is appended to the checkpoint. Multiple values in the same turn are likely echo noise — check manually first.',
    '会话 · 键（对手值）': 'Session · key (rival values)',
    '键': 'Key',
    '值': 'Value',
    '状态': 'State',
    '轮': 'Turn',
    '角色': 'Role',
    '原句': 'Sentence',
    '同轮·存疑': 'same turn · unclear',
    '当前值': 'current',
    '旧·可钉砍': 'old · pinnable',
    '先点选一个键组（第一层行）': 'Select a key group first (top-level row)',
    '这一行不是键组': 'This row is not a key group',
    '「{key}」多个值同轮出现，分不出新旧——先人工确认': '"{key}" has multiple values in the same turn — cannot tell new from old; check manually',
    '钉最新': 'Pin latest',
    '关闭': 'Close',
    '还没有弃答/更新/终态判分事件——要会话体量过开口线、回问探针问过题才有。': 'No abstain/update/terminal scoring events yet — they appear once a session passes the threshold and follow-up probes have asked questions.',
    '更新失败·逐题事件': 'Update fails · per-question events',
    '时间': 'Time',
    '题型': 'Kind',
    '判定': 'Verdict',
    '旧值': 'Old value',
    '新值': 'New value',
    '题干/说明': 'Question / note',
    '正确弃答': 'correct abstain',
    '编造': 'fabricated',
    '答新值': 'answered new',
    '答旧值(失败)': 'answered old (fail)',
    '新旧都报': 'reported both',
    '弃答': 'abstain',
    '更新': 'update',
    '终态': 'terminal',
    '自成一组（自己攒）': 'Own group (self-built)',
    'qwen3.8 flash历史统计数据': 'qwen3.8-flash historical data',
    '回声重心': 'echo centroid',
    '·自显': '·self',
    '·跨轮': ' · cross-turn',
    '（空）': '(empty)',
})

# ---- 5.1.8 part 3: KPI status line + baseline notes
TR.update({
    '（池子未成型：多为旧任务约束，看探针）': ' (pool not mature yet: mostly legacy task constraints — watch probes)',
    '（复位无效 {n} 轮，查日志）': ' (reset ineffective for {n} turns — check the log)',
    ' 换说法 {qh}/{qm}': ' paraphrase {qh}/{qm}',
    ' · 远期 {a}/{t}（盯 {w} 重锚 {re}{para}）': ' · long-range {a}/{t} (watch {w} re-anchor {re}{para})',
    ' 弃答 {a}/{t}': ' abstain {a}/{t}',
    ' 更新失败 {f}/{t}': ' update-fail {f}/{t}',
    ' 终态 g{g}/u{u}/c{c}/n{n}': ' terminal g{g}/u{u}/c{c}/n{n}',
    ' · 换说法命中 {p}%': ' · paraphrase hit {p}%',
    ' · 换说法已问 {n}': ' · paraphrase asked {n}',
    ' · 重心连续 {n} 轮低于基线 → 建议降一档': ' · centroid below baseline for {n} turns → consider one step down',
    ' · 低于基线 {n} 轮（未满 3，不出建议）': ' · below baseline for {n} turn(s) (< 3, no advice)',
    ' · 放弃率连升 {n} 轮：模型提前躺平——现在压缩/重喂比继续堆上下文有用': ' · give-up rate rising for {n} turns: the model is giving up early — compress/refeed instead of adding context',
    ' · 过滤 {c}': ' · filter {c}',
    '基线未成型：{note}': 'Baseline not built: {note}',
    '基线 {p}%（{grp}·{metric}·n={n}·{src}）{ref}{cross}': 'Baseline {p}% ({grp}·{metric}·n={n}·{src}){ref}{cross}',
    '探针存活': 'probe survival',
    '·共用参照不出降档建议': ' · shared reference — no downshift advice',
    '·探针口径·与回声绿线跨口径不互相打分': ' · probe basis — not cross-scored against the echo green line',
    ' · 当前档 {m}': ' · current {m}',
    ' · 历史统计档（qwen3.8-flash 早期数据）': ' · historical bucket (early qwen3.8-flash data)',
    ' · 绿线数据 {m}': ' · green-line data {m}',
    ' · 时间范围 {r}': ' · time range {r}',
    '探针 {a}/{t} · 回声率 {e}% {g} {c} · {base} · k {k} · 数据锚 {d} · 退役 {r} · 退避 {thr} 轮': 'Probes {a}/{t} · echo rate {e}% {g} {c} · {base} · k {k} · anchors {d} · retired {r} · backoff {thr} turns',
    '合格 0 轮：池<{pool} 拦 {np} · 超 10 万拦 {nu} · 退避 {nt}': '0 valid turns: pool<{pool} blocked {np} · >100k blocked {nu} · backoff {nt}',
    '该模型没有数据': 'No data for this model',
    '回声率恒 {p}%（零方差）→ 无区分度': 'Echo rate constant at {p}% (zero variance) → no discriminative power',
    '探针存活率恒 {p}%（全活）→ 无区分度': 'Probe survival constant at {p}% (all alive) → no discriminative power',
    '探针存活率恒 {p}%（全活/零方差）→ 无区分度，不作参照': 'Probe survival constant at {p}% (all alive / zero variance) → no discriminative power, not used as reference',
    '合格样本不足：回声 {en} / 探针 {pn} 轮，最低要 {mn} 轮': 'Not enough valid samples: echo {en} / probe {pn} turns, need at least {mn}',
    '回声率合格 {en}/{n} 不足 → 基线改用探针存活率': 'Echo valid turns {en}/{n} too few → baseline falls back to probe survival',
    '池<{pool} 的轮次不进回声率基线 → 用探针存活率': 'Turns with pool<{pool} are excluded from the echo baseline → using probe survival',
    '合格样本 {n}/{mn} 不足': 'Valid samples {n}/{mn} too few',
    '该模型没有可用轮次': 'No usable turns for this model',
    '合格 0 轮': '0 valid turns',
})
