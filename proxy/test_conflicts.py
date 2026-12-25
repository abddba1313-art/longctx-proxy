# -*- coding: utf-8 -*-
"""冲突源扫描单测（3.42）。"""
import sys, json, tempfile, importlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import conflicts

def fresh(tmp):
    conflicts.CONFLICTS_PATH = Path(tmp) / "conflicts.jsonl"
    conflicts._SEEN.clear()
    conflicts.PINS.clear()

def msgs(*turns):
    return [{"role": r, "content": c} for r, c in turns]

def test_cn_budget_conflict():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "项目预算：12万"), ("assistant", "好的"),
                 ("user", "项目预算：15万"))
        rows = conflicts.scan_round("c1", m)
        vals = {r["value"] for r in rows}
        assert vals == {"12万", "15万"}, vals
        assert all(r["nk"] == "项目预算" for r in rows)
        assert rows[0]["rivals"] == ["12万", "15万"]
    print("PASS cn budget")

def test_same_value_no_conflict():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "端口：8080"), ("assistant", "端口：8080 已确认"))
        assert conflicts.scan_round("c2", m) == []
    print("PASS same value")

def test_version_conflict():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "GUI 版本: 5.1.2"), ("user", "GUI 版本: 5.1.3"))
        rows = conflicts.scan_round("c3", m)
        assert len(rows) == 2 and {r["value"] for r in rows} == {"5.1.2", "5.1.3"}
    print("PASS version")

def test_noise_filtered():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "今天天气：不错\n整体情况：良好"))
        assert conflicts.scan_round("c4", m) == []
    print("PASS noise")

def test_dedup_rerun():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "预算：12万"), ("user", "预算：15万"))
        n1 = len(conflicts.scan_round("c5", m))
        n2 = len(conflicts.scan_round("c5", m))
        assert n1 == 2 and n2 == 0, (n1, n2)
    print("PASS dedup")

def test_persist_and_load():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "预算：12万"), ("user", "预算：15万"))
        conflicts.scan_round("c6", m)
        rows = conflicts.load_recent()
        assert len(rows) == 2 and rows[0]["conv"] == "c6"[:8]
    print("PASS persist")

def test_list_content_parts():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = [{"role": "user", "content": [{"type": "text", "text": "阈值：0.6"},
                                          {"type": "text", "text": "阈值：0.8"}]}]
        rows = conflicts.scan_round("c7", m)
        assert len(rows) == 2
    print("PASS list content")


def test_key_alias_merge():
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "项目预算：12万"), ("user", "刚才说错了，预算：15万"))
        rows = conflicts.scan_round("c8", m)
        vals = {r["value"] for r in rows}
        assert vals == {"12万", "15万"}, vals
        assert all(r["nk"] == "预算" for r in rows)
    print("PASS alias merge")

def test_key_blacklist():
    """3.42.1：https/http/cite/id/url 键名黑名单——引用标记/URL/KB id 不是竞争事实。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("assistant", "见 https://arxiv.org/abs/2404.06654 与 https://arxiv.org/abs/2407.11963"),
                 ("assistant", "来源 [cite:3d35af10-10] 与 [cite:3df99b7e-5]"),
                 ("user", "id: 06515b4e-2048-4604-844b 与 id: 2ba8b28f-89a1-4c"))
        assert conflicts.scan_round("c9", m) == []
        # 黑名单不误伤真键：编号/版本仍照常竞争
        m2 = msgs(("user", "编号：1001"), ("user", "编号：1002"))
        rows = conflicts.scan_round("c10", m2)
        assert len(rows) == 2, rows
        # 3.42.1 补：盘符路径——"D:\llama-…" 被拆成 键"D"值"\llama-…"，单字符键全跳
        m3 = msgs(("user", r"改动前先 Read D:\llama-b11541-bin-win-cpu-x64\输入翻译桥12.0.txt"),
                  ("user", r"产物在 D:\Strata\longctx-proxy-2.9\app"))
        assert conflicts.scan_round("c11", m3) == []
    print("PASS key blacklist")

def test_update_pairs():
    """3.43②：update_pairs 题源——同键旧值→新值按轮序；单值键不出题。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "预算：12万"), ("user", "预算：15万"),
                 ("user", "端口：8080"))
        conflicts.scan_round("c12", m)
        ps = conflicts.update_pairs("c12")
        assert len(ps) == 1, ps
        assert ps[0]["old"] == "12万" and ps[0]["new"] == "15万", ps
        assert ps[0]["old_turn"] < ps[0]["new_turn"]
    print("PASS update pairs")

def test_json_tail_rejected():
    """3.43.1：消息 JSON 回显/反引号代码行整行跳过——COPULA 能从 JSON 里抽出
    "干净"的 0.6，光校验值拦不住；真事实（纯文本 阈值：0.6/0.8）不受影响。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", '- m = [{"role": "user", "content": [{"type": "text", "text": "阈值：0.6"},'),
                 ("user", '- {"type": "text", "text": "阈值：0.8"}]}]'),
                 ("assistant", '复现：`阈值：0.6"}]}]` 抽出值带 JSON 尾巴'))
        assert conflicts.scan_round("c13", m) == []
        m2 = msgs(("user", "阈值：0.6"), ("user", "阈值：0.8"))
        assert len(conflicts.scan_round("c14", m2)) == 2
    print("PASS json tail")

def test_value_shape():
    """3.43.1：值必须数字开头且不含代码标点——编码名/路径不是事实值；
    约12万 这类带前缀的值一并漏掉（宁漏不误报， documented trade-off）。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "coding: utf-8"), ("user", "coding: utf-8-sig"),
                 ("user", r"路径: \Strata\longctx-proxy-2"),
                 ("user", r"路径: \llama-b11541-bin"))
        assert conflicts.scan_round("c15", m) == []
        m2 = msgs(("user", "预算：约12万"), ("user", "预算：约15万"))
        assert conflicts.scan_round("c16", m2) == []
    print("PASS value shape")

def test_load_filters_stale():
    """3.43.1：load_recent 按现行规则复验——修复前落盘的噪声行不进面板/题源。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        stale = [
            {"conv": "dd3539c4", "key": "阈值", "nk": "阈值", "value": "0.6\"}",
             "turn": 81, "role": "user", "sent": "…", "rivals": []},
            {"conv": "dd3539c4", "key": "cite", "nk": "cite", "value": "3d35af10-10]",
             "turn": 81, "role": "user", "sent": "…", "rivals": []},
            {"conv": "dd3539c4", "key": "D", "nk": "d", "value": "\\Strata\\x",
             "turn": 81, "role": "user", "sent": "…", "rivals": []},
            {"conv": "c17", "key": "预算", "nk": "预算", "value": "12万",
             "turn": 1, "role": "user", "sent": "预算：12万", "rivals": ["12万", "15万"]},
            {"conv": "c17", "key": "预算", "nk": "预算", "value": "15万",
             "turn": 2, "role": "user", "sent": "预算：15万", "rivals": ["12万", "15万"]},
        ]
        conflicts.CONFLICTS_PATH.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in stale) + "\n",
            encoding="utf-8")
        rows = conflicts.load_recent()
        assert len(rows) == 2 and all(r["nk"] == "预算" for r in rows), rows
        ps = conflicts.update_pairs("c17")
        assert len(ps) == 1 and ps[0]["old"] == "12万" and ps[0]["new"] == "15万"
    print("PASS load filter")

def test_checkpoint_selfecho_skipped():
    """3.44：代理注入的检查点块整块剔除——块内自指事实不再被当会话事实扫
    （阈值：0/Gate:925/版本 5.1.2 这类回声噪声的根因）。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        ck = ("[longctx:checkpoint v1]\n## 事实断言（逐字）\n"
              "- GUI 版本: 5.1.2\n- 阈值：0.6\n[longctx:checkpoint end]")
        m = msgs(("user", "继续干活\n" + ck), ("user", "阈值：0.8"))
        assert conflicts.scan_round("c18", m) == []
        m2 = msgs(("user", "阈值：0.6"), ("user", "阈值：0.8"))
        assert len(conflicts.scan_round("c19", m2)) == 2
    print("PASS ck selfecho")

def test_cut_rivals():
    """3.44：钉定后转发前直接砍——旧对手句删行，钉定值行与未钉键保留，
    system 消息不动。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        conflicts.PINS["c21"] = {"版本": {"key": "版本", "value": "5.1.4"}}
        m = [{"role": "user", "content":
              "GUI 版本: 5.1.2\nGUI 版本: 5.1.3\n端口：8080\n「版本」= 5.1.4 钉定"},
             {"role": "system", "content": "GUI 版本: 5.1.2"}]
        n = conflicts.cut_rivals(m, conflicts.PINS["c21"])
        assert n == 2, n
        c = m[0]["content"]
        assert "5.1.2" not in c and "5.1.3" not in c
        assert "端口：8080" in c and "5.1.4" in c
        assert m[1]["content"] == "GUI 版本: 5.1.2"
    print("PASS cut rivals")

def test_update_pairs_pin():
    """3.44：钉定值优先当"新值"——哪怕扫描对手句里没出现过它。"""
    with tempfile.TemporaryDirectory() as t:
        fresh(t)
        m = msgs(("user", "版本: 5.1.2"), ("user", "版本: 5.1.3"))
        conflicts.scan_round("c22", m)
        conflicts.PINS["c22"] = {"版本": {"key": "版本", "value": "5.1.4"}}
        ps = conflicts.update_pairs("c22")
        assert len(ps) == 1 and ps[0]["new"] == "5.1.4" and ps[0]["old"] == "5.1.2", ps
    print("PASS pin pairs")

if __name__ == "__main__":
    for fn in [test_cn_budget_conflict, test_same_value_no_conflict,
               test_version_conflict, test_noise_filtered, test_dedup_rerun,
               test_persist_and_load, test_list_content_parts, test_key_alias_merge,
               test_key_blacklist, test_update_pairs, test_json_tail_rejected,
               test_value_shape, test_load_filters_stale,
               test_checkpoint_selfecho_skipped, test_cut_rivals,
               test_update_pairs_pin]:
        fn()
    print("ALL 16 PASS")
