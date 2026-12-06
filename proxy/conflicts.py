# -*- coding: utf-8 -*-
"""冲突源扫描（3.42）：找上下文里"同一个键、不同值"的对手句。

背景（arXiv 2611.04169）：长上下文里让模型答错的不是长度，是同键不同值的
竞争信息。本模块在每轮请求里确定性抽取"键:值"断言，按归一化键分组，
≥2 个不同值即记一条冲突，落盘 conflicts.jsonl 供 GUI「冲突源」按钮展示。

只做确定性正则，不调模型；宁漏报不误报——值必须数字开头且不含代码标点，键长 ≤16。
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFLICTS_PATH = HERE / "conflicts.jsonl"

# 键:值 断言（值必须含数字，过滤"天气:不错"类噪声）
_PAT_COLON = re.compile(
    r"([一-龥A-Za-z_][一-龥A-Za-z0-9_·]{0,15})\s*[:：=]\s*"
    r"([^\s,，。；;、]{1,24})")
_PAT_COPULA = re.compile(
    r"(预算|价格|单价|总价|版本|数量|编号|ID|id|日期|端口|阈值|尺寸|重量|额度|"
    r"目标|上限|下限|比例|汇率|温度|压力|流量|样本|轮数)\s*(?:是|为|=|:)\s*"
    r"([0-9][0-9,.万wWkK%％]{0,15})")
_PAT_EN = re.compile(
    r"\b([A-Za-z][A-Za-z0-9_ ]{1,20}?)\s+(?:=|is|:)\s+([0-9][0-9.,%]{0,12})\b")

_MAX_MSG_CHARS = 20000          # 单条消息扫描上限
# 3.42.1：键名黑名单——引用标记/URL/KB id 不是"同一事实的竞争值"，是不同实体
# （用户 2026-12-04 实机反馈：面板 3 个键全是 https://…、[cite:…]、id: …uuid 噪声）。
# 代价：ID：xxx 合法断言一并跳过（编号/版本/预算 等白名单键不受影响）。
_KEY_BLACKLIST = {"https", "http", "cite", "id", "url"}
# 同批反馈：清完黑名单后幸存 3 条全是盘符路径——"D:\llama-…" 被冒号正则拆成
# 键"D"值"\llama-…"。单字符键（含归一化后）一律不是事实键，跳过。
# 3.43.1：值形态校验——冒号正则把 JSON 尾巴当值（"阈值：0.6"}]}" 抽出 0.6"}]}），
# 用户 2026-12-04 实机反馈面板全是这类噪声。值必须数字开头、不含代码标点；
# 整行带反引号或消息 JSON 标记（"role"/"content"）直接跳过（COPULA 白名单键
# 能从 JSON 回显里抽出"干净"的 0.6，光校验值拦不住）。
# 代价：约12万/-5/`15万` 这类带前缀或反引号包裹的值一并漏掉——宁漏不误报。
_VAL_BAD = set("\"'`{}[]()<>|/\\")
# 3.44：代理自己注入的检查点块会被 scan_round 当"会话事实"再扫一遍——块内
# 事实断言节自指（"在本段共出现 2 次"、被引用的测试代码行），越扫噪声越多。
# 抽取前整块剔除（阈值：0/Gate:925/版本 5.1.2 这类回声的根因）。
_CK_BLOCK = re.compile(
    r"\[longctx:checkpoint[^\]]*\][\s\S]*?\[longctx:checkpoint end\]")
_LOCK = threading.Lock()
_SEEN: dict[str, set[str]] = {}  # ckey -> {dedup_id}
# 3.44：GUI「钉最新」命令写入的钉定值 conv[:8] -> {nk: {"key","value"}}
PINS: dict[str, dict[str, dict]] = {}


def _norm_key(k: str) -> str:
    return re.sub(r"[\s_]+", "", k).lower()


def _norm_val(v: str) -> str:
    return v.replace(",", "").replace("，", "").strip().rstrip("。.;；")


def _has_digit(s: str) -> bool:
    return any(c.isdigit() for c in s)


def _valid_val(v: str) -> bool:
    """3.43.1：事实值形态——数字开头、不含代码标点（JSON 尾/路径/编码名全拒）。"""
    return bool(v) and v[0].isdigit() and not any(c in _VAL_BAD for c in v)


def extract_assertions(text: str) -> list[tuple[str, str, str]]:
    """返回 [(键, 值, 原句)]；原句取断言所在行，截 120 字符。"""
    out: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or len(line) > 400:
            continue
        if "`" in line or '"role"' in line or '"content"' in line:
            continue
        found: list[tuple[str, str]] = []
        for m in _PAT_COPULA.finditer(line):
            found.append((m.group(1), m.group(2)))
        for m in _PAT_COLON.finditer(line):
            k, v = m.group(1), m.group(2)
            if _has_digit(v) and len(_norm_key(k)) <= 16:
                found.append((k, v))
        for m in _PAT_EN.finditer(line):
            found.append((m.group(1).strip(), m.group(2)))
        for k, v in found:
            nk = _norm_key(k)
            if len(nk) < 2 or nk in _KEY_BLACKLIST:
                continue
            v = _norm_val(v)
            if not _valid_val(v):
                continue
            sent = line if len(line) <= 120 else line[:120] + "…"
            out.append((k, v, sent))
    # 同行同键值去重
    return list(dict.fromkeys(out))


def _turn_texts(messages: list) -> list[tuple[int, str, str]]:
    """[(轮序, role, 文本)]，只扫 user/assistant 纯文本。"""
    turns = []
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        c = msg.get("content")
        if isinstance(c, list):
            c = "\n".join(str(p.get("text", "")) for p in c
                          if isinstance(p, dict))
        c = str(c or "")[:_MAX_MSG_CHARS]
        c = _CK_BLOCK.sub(" ", c)      # 3.44：剔除代理注入的检查点块，防自指回声
        if c.strip():
            turns.append((i, role, c))
    return turns


def _canonical_keys(groups: dict) -> dict:
    """键名别名合并：nk 是另一 nk 的后缀（"项目预算"⊃"预算"）时并入更短的键。
    只在同轮已出现的键之间合并，不做跨语言/模糊匹配——宁保守。"""
    keys = sorted(groups, key=len)
    remap: dict[str, str] = {}
    for nk in keys:
        for shorter in keys:
            if shorter != nk and nk.endswith(shorter) and len(shorter) >= 2:
                remap[nk] = shorter
                break
    merged: dict[str, dict] = {}
    for nk, g in groups.items():
        tgt = remap.get(nk, nk)
        m = merged.setdefault(tgt, {"key": g["key"], "values": {}})
        if len(g["key"]) < len(m["key"]):
            m["key"] = g["key"]
        for v, hits in g["values"].items():
            m["values"].setdefault(v, []).extend(hits)
    return merged


def _line_rival(ln: str, pins: dict) -> bool:
    """该行是否断言了钉定键、值又不是钉定值（=旧对手句，该砍）。"""
    for pat in (_PAT_COLON, _PAT_COPULA):
        for m in pat.finditer(ln):
            nk = _norm_key(m.group(1))
            if nk in pins and _norm_val(m.group(2)) != pins[nk]["value"]:
                return True
    return False


def cut_rivals(messages: list, pins: dict | None) -> int:
    """3.44：转发前把钉定键的旧对手句逐行删掉（就地改 messages）。

    判据与抽取同一套正则：行内断言了钉定键、值≠钉定值→删该行。record
    （上下文调制监测）模式同样生效，不等压缩线。返回删除行数。
    代价：改史一次=引擎前缀缓存从改动点重算一次，之后稳定。
    """
    if not pins:
        return 0
    n = 0

    def _fix(text: str) -> str:
        nonlocal n
        out = []
        for ln in text.splitlines(keepends=True):
            if ln.strip() and _line_rival(ln.rstrip("\n"), pins):
                n += 1
                continue
            out.append(ln)
        return "".join(out)

    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant"):
            continue
        c = msg.get("content")
        if isinstance(c, list):
            for p in c:
                if isinstance(p, dict) and isinstance(p.get("text"), str):
                    p["text"] = _fix(p["text"])
        elif isinstance(c, str):
            msg["content"] = _fix(c)
    return n


def scan_round(ckey: str, messages: list) -> list[dict]:
    """扫本轮消息，新发现的冲突追加落盘；返回本轮新增列表。"""
    groups: dict[str, dict] = {}
    for idx, role, text in _turn_texts(messages):
        for k, v, sent in extract_assertions(text):
            nk = _norm_key(k)
            g = groups.setdefault(nk, {"key": k, "values": {}})
            g["values"].setdefault(_norm_val(v), []).append(
                {"turn": idx, "role": role, "sent": sent})
    groups = _canonical_keys(groups)
    new_rows = []
    with _LOCK:
        seen = _SEEN.setdefault(ckey, set())
        for nk, g in groups.items():
            if len(g["values"]) < 2:
                continue
            for val, hits in g["values"].items():
                for h in hits:
                    did = f"{nk}|{val}|{h['turn']}|{h['sent'][:60]}"
                    if did in seen:
                        continue
                    seen.add(did)
                    new_rows.append({
                        "conv": ckey[:8], "key": g["key"], "nk": nk,
                        "value": val, "turn": h["turn"], "role": h["role"],
                        "sent": h["sent"],
                        "rivals": sorted(g["values"].keys())})
        if new_rows:
            try:
                with CONFLICTS_PATH.open("a", encoding="utf-8") as f:
                    for r in new_rows:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
            except OSError:
                pass
    return new_rows


def load_recent(limit: int = 4000) -> list[dict]:
    """读 conflicts.jsonl 尾部，供 GUI 展示。"""
    try:
        lines = CONFLICTS_PATH.read_text(encoding="utf-8").splitlines()[-limit:]
    except OSError:
        return []
    rows = []
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        # 3.43.1：修复前落盘的旧噪声行按现行规则复验，不合格不进面板/题源
        if not isinstance(r, dict):
            continue
        nk = str(r.get("nk") or "")
        if len(nk) < 2 or nk in _KEY_BLACKLIST:
            continue
        if not _valid_val(str(r.get("value") or "")):
            continue
        rows.append(r)
    return rows


def update_pairs(conv: str) -> list[dict]:
    """3.43②：知识更新回问的题源——同键 ≥2 个不同值，按轮序给（旧值→新值）。

    纯读 conflicts.jsonl，扫描逻辑一行不动。old=最早轮的值，new=最新轮的值；
    调用方（proxy 回问探针）每个键只问一次。值必含数字（scan_round 现成约束），
    判分端做逐字数字比对即可，零裁判。
    """
    want = (conv or "")[:8]
    groups: dict[str, dict[str, list[dict]]] = {}
    names: dict[str, str] = {}
    for r in load_recent():
        if r.get("conv") != want or not r.get("nk"):
            continue
        nk = r["nk"]
        names.setdefault(nk, r.get("key") or nk)
        groups.setdefault(nk, {}).setdefault(str(r.get("value", "")), []).append(r)
    out: list[dict] = []
    for nk, vals in groups.items():
        if len(vals) < 2:
            continue
        seq = sorted((max(int(h["turn"]) for h in hs), v) for v, hs in vals.items())
        if seq[0][1] == seq[-1][1]:
            continue
        out.append({"nk": nk, "key": names[nk],
                    "old": seq[0][1], "new": seq[-1][1],
                    "old_turn": seq[0][0], "new_turn": seq[-1][0]})
    # 3.44：钉定值优先——用户钉过的键，"新值"以钉定为准（哪怕扫描对手句里
    # 没出现过这个值），回问判分基准跟着走。
    for nk, pv in (PINS.get(want) or {}).items():
        for d in out:
            if d["nk"] == nk:
                d["new"] = pv["value"]
    out.sort(key=lambda d: -d["new_turn"])
    return out
