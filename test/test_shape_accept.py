# -*- coding: utf-8 -*-
"""同题验收工具（tools/shape_accept.py）测试。

覆盖：
- 门槛边界：首次画稿净增/复杂题/fast/fidelity 不下降、最终作品净增、完整需求不下降、
  费用与 P50 的 110% 边界、缺 firstDraw 证据不可判定、测量修正翻转单列不计产品收益；
- 四类分类、P50/P90/费用/请求统计、单侧交付与可靠性；
- 匿名左右映射可复现、匿名评审材料不泄露版本/模式/题号/原文件名、人工评审解析；
- 首次画稿解析：run.firstDraw 元数据+first_draw 文件、draft 门禁失败、内联 model、
  保底场景取原尝试、旧证据推断（inferred/missing，不伪装真实取证）；
- 合成临时轮次（tmp_path）端到端 CLI；真实基线只读自检不崩溃。

不调用真实模型；真实基线 artifacts 只读。
"""
import json
import os
import re
import shutil
import sys
import glob

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_accept as sa  # noqa: E402
from tools.e2e_cases_mode20 import find_m_case  # noqa: E402
from tools.shape_manifest import compute_assertion_version  # noqa: E402

BASELINE = os.path.join(ROOT, "artifacts", "e2e-20", "shape-baseline-m")
BASELINE_EVAL = os.path.join(ROOT, "artifacts", "shape-eval", "baseline-m.json")
MEASUREMENT_REPLAY = os.path.join(ROOT, "artifacts", "shape-accept", "measurement-replay.json")
HAS_BASELINE = os.path.isdir(BASELINE) and os.path.isfile(BASELINE_EVAL)
HAS_REPLAY = os.path.isfile(MEASUREMENT_REPLAY)

ALL_KEYS = [(f"M{i:02d}", mode) for i in range(1, 21) for mode in ("fast", "fidelity")]
COMPLEX_KEYS = [(f"M{i:02d}", mode) for i in range(11, 21) for mode in ("fast", "fidelity")]
FAST_KEYS = [(f"M{i:02d}", "fast") for i in range(1, 21)]
FID_KEYS = [(f"M{i:02d}", "fidelity") for i in range(1, 21)]


# ================================================================ 测试构造工具
def _k(case, mode="fast"):
    return f"{case}:{mode}"


def _state(present=True, delivered=True, digital=None, parts=None, req=False,
           elapsed=100.0, cost=0.1, cost_known=True, draw=1, revise=0, review=0, llm=2,
           attempts=1, fallback=False, anomalies=None, replay_match=True,
           outcome=None, delivery=None):
    """构造验收行的单侧状态（只填汇总所需字段）。"""
    if digital is None:
        digital = delivered
    final = bool(delivered and digital and parts is True)
    if not present:
        return {
            "present": False, "delivered": False, "digital": False, "partsGeometry": None,
            "requirementPass": False, "finalWork": False, "endToEndS": None, "cost": None,
            "costKnown": False,
            "requests": {k: None for k in ("draw", "review", "revise", "llmTotal", "image", "mesh", "attempts")},
            "attempts": [], "attemptCount": None, "fallbackUsed": False, "anomalies": [],
            "assertionReplayMatch": None, "outcome": None, "delivery": None,
            "undeliveredReason": "任务缺失",
        }
    return {
        "present": True, "delivered": bool(delivered), "digital": bool(delivered and digital),
        "partsGeometry": parts,
        "requirementPass": bool(delivered and req), "finalWork": final,
        "endToEndS": elapsed, "cost": cost if cost_known else None,
        "costKnown": bool(cost_known and cost is not None),
        "requests": {"draw": draw, "review": review, "revise": revise, "llmTotal": llm,
                     "image": 0, "mesh": 0, "attempts": attempts},
        "attempts": [], "attemptCount": attempts, "fallbackUsed": fallback,
        "anomalies": list(anomalies or []), "assertionReplayMatch": replay_match,
        "outcome": outcome or ("fast_success" if delivered else "failed"),
        "delivery": delivery, "undeliveredReason": None if delivered else "测试未交付",
    }


def _fd_ev(passed, source="recorded", gate_ok=None, feature_ok=None, certified=None,
           model_available=None):
    """构造首次画稿证据摘要；默认 recorded 且可认证。"""
    if source == "missing":
        return {"source": "missing", "pass": False, "certified": False, "gateOk": None,
                "featureOk": None, "modelAvailable": False, "status": "missing_evidence",
                "outcome": None, "failingChecks": [], "missingReasons": ["测试缺证据"],
                "inference": False}
    if gate_ok is None:
        gate_ok = bool(passed)
    if feature_ok is None and gate_ok:
        feature_ok = bool(passed)
    if model_available is None:
        model_available = gate_ok is not False
    if certified is None:
        certified = source == "recorded" and (gate_ok is False or feature_ok is not None)
    status = "pass" if passed else ("fail_gate" if gate_ok is False else
                                    ("missing_model" if feature_ok is None else "fail_feature"))
    return {"source": source, "pass": bool(passed), "certified": bool(certified),
            "gateOk": gate_ok, "featureOk": feature_ok,
            "modelAvailable": bool(model_available), "status": status,
            "outcome": "accepted" if gate_ok else "draft", "failingChecks": [],
            "missingReasons": [], "inference": source == "inferred"}


def mk_row(case, mode, old=None, new=None, old_fd=False, new_fd=False,
           old_fd_ev=None, new_fd_ev=None, affected=False):
    """构造一行（与 build_acceptance_rows 输出同构的最小结构）。"""
    old = old or _state()
    new = new or _state()
    if old.get("delivery") is None and old.get("delivered"):
        old = dict(old, delivery=mode)
    if new.get("delivery") is None and new.get("delivered"):
        new = dict(new, delivery=mode)
    old_present, new_present = old.get("present", True), new.get("present", True)
    old_fd_ev = old_fd_ev or _fd_ev(old_fd)
    new_fd_ev = new_fd_ev or _fd_ev(new_fd)
    old_final = bool(old_present and old["delivered"] and old["digital"]
                     and old["partsGeometry"] is True)
    new_final = bool(new_present and new["delivered"] and new["digital"]
                     and new["partsGeometry"] is True)
    old_req = bool(old_present and old["delivered"] and old["requirementPass"])
    new_req = bool(new_present and new["delivered"] and new["requirementPass"])
    one_sided = ("old_only" if old["delivered"] and not new["delivered"]
                 else "new_only" if new["delivered"] and not old["delivered"] else None)
    tier = "复杂" if int(case[1:]) >= 11 else "简单"
    row = {
        "key": _k(case, mode), "case": case, "mode": mode, "tier": tier,
        "group": f"M-{tier}", "target": 100,
        "old": old, "new": new,
        "firstDrawOld": old_fd_ev, "firstDrawNew": new_fd_ev,
        "firstDraw": sa._metric_entry(old_fd_ev.get("pass"), new_fd_ev.get("pass"),
                                      old_present, new_present, affected),
        "finalWork": sa._metric_entry(old_final, new_final, old_present, new_present, affected),
        "requirement": sa._metric_entry(old_req, new_req, old_present, new_present, affected),
        "oneSided": one_sided, "measurementAffected": affected,
        "measurementReasons": [], "notes": [],
    }
    return row


def _rows(keys=ALL_KEYS, old_fd=(), new_fd=(), old_final=(), new_final=(),
          old_req=(), new_req=(), affected=(), old_kwargs=None, new_kwargs=None):
    """按题对集合批量造行：集合元素为 `M01:fast` 形式。"""
    old_fd, new_fd = set(old_fd), set(new_fd)
    old_final, new_final = set(old_final), set(new_final)
    old_req, new_req = set(old_req), set(new_req)
    affected = set(affected)
    out = []
    for case, mode in keys:
        key = _k(case, mode)
        old = _state(delivered=True, digital=True, parts=key in old_final,
                     req=key in old_req, **(old_kwargs or {}))
        new = _state(delivered=True, digital=True, parts=key in new_final,
                     req=key in new_req, **(new_kwargs or {}))
        out.append(mk_row(case, mode, old=old, new=new, old_fd=key in old_fd,
                          new_fd=key in new_fd, affected=key in affected))
    return out


def _first_draw_sets():
    """首次画稿边界用例：旧通过 10、新通过 16（总 +6、复杂 +3、fast/fidelity 均不降）。"""
    old_fd = {"M01:fast", "M02:fast", "M03:fast", "M11:fast", "M12:fast",
              "M01:fidelity", "M02:fidelity", "M03:fidelity", "M11:fidelity", "M12:fidelity"}
    # fast 新增 3（M04 简单 + M13/M14 复杂）；fidelity 新增 3（M04/M05 简单 + M13 复杂）
    new_fd = old_fd | {"M04:fast", "M13:fast", "M14:fast",
                       "M04:fidelity", "M05:fidelity", "M13:fidelity"}
    return old_fd, new_fd


# ================================================================ 纯汇总/门槛测试
def test_four_category_classification():
    assert sa._classify(True, True, True, True) == "both_pass"
    assert sa._classify(False, True, True, True) == "new_pass"
    assert sa._classify(True, False, True, True) == "regressed"
    assert sa._classify(False, False, True, True) == "both_fail"
    assert sa._classify(True, True, True, False) == "missing"
    assert sa._classify(False, False, False, True) == "missing"
    entry = sa._metric_entry(False, True, True, True, affected=True)
    assert entry == {"old": False, "new": True, "category": "new_pass", "measurementExcluded": True}
    assert sa._metric_entry(True, False, True, True, affected=True)["measurementExcluded"] is True
    assert sa._metric_entry(True, True, True, True, affected=True)["measurementExcluded"] is False


def test_first_draw_threshold_exact_boundary_passes():
    old_fd, new_fd = _first_draw_sets()
    rows = _rows(old_fd=old_fd, new_fd=new_fd)
    res = sa.summarize_first_draw(rows)
    assert res["pass"] is True and res["status"] == "达到"
    assert res["overall"]["oldPass"] == 10 and res["overall"]["newPass"] == 16
    assert res["overall"]["rawNetGain"] == 6 and res["overall"]["productNetGain"] == 6
    assert res["complex"]["productNetGain"] == 3
    assert res["fast"]["productNetGain"] == 3 and res["fidelity"]["productNetGain"] == 3
    assert res["evidence"]["complete"] is True
    assert res["evidence"]["old"]["recorded"] == 40 and res["evidence"]["new"]["recorded"] == 40
    assert res["conditions"]["totalGainAtLeast"]["pass"] is True
    assert res["conditions"]["complexGainAtLeast"]["pass"] is True
    # 恰好达到门槛必须提示双侧配对复核
    assert any("恰好等于门槛" in flag for flag in res["boundaryFlags"])
    cats = sa._category_lists(rows, "firstDraw")
    assert len(cats["new_pass"]) == 6 and len(cats["both_pass"]) == 10
    assert len(cats["both_fail"]) == 24 and len(cats["regressed"]) == 0


def test_first_draw_net_gain_short_fails():
    old_fd, new_fd = _first_draw_sets()
    rows = _rows(old_fd=old_fd, new_fd=new_fd - {"M14:fast"})
    res = sa.summarize_first_draw(rows)
    assert res["overall"]["productNetGain"] == 5
    assert res["pass"] is False and res["status"] == "未达到"
    assert res["conditions"]["totalGainAtLeast"]["pass"] is False


def test_first_draw_complex_insufficient_fails():
    old_fd, new_fd = _first_draw_sets()
    # 总 +6 但复杂仅 +2：去掉一个复杂新通过（M14:fast），补一个简单新通过（M05:fast）
    rows = _rows(old_fd=old_fd, new_fd=(new_fd - {"M14:fast"}) | {"M05:fast"})
    res = sa.summarize_first_draw(rows)
    assert res["overall"]["productNetGain"] == 6
    assert res["complex"]["productNetGain"] == 2
    assert res["fast"]["productNetGain"] == 3 and res["fidelity"]["productNetGain"] == 3
    assert res["conditions"]["complexGainAtLeast"]["pass"] is False
    assert res["pass"] is False


def test_first_draw_mode_decrease_fails():
    old_fd, new_fd = _first_draw_sets()
    # 总 +6、复杂 +3，但 fast 退化 1（去掉 M01:fast 及 3 个 fast 新通过），fidelity 多补 4
    new_fd_mode = (new_fd - {"M01:fast", "M04:fast", "M13:fast", "M14:fast"}) | {
        "M06:fidelity", "M07:fidelity", "M14:fidelity", "M15:fidelity"}
    rows = _rows(old_fd=old_fd, new_fd=new_fd_mode)
    res = sa.summarize_first_draw(rows)
    assert res["overall"]["productNetGain"] == 6
    assert res["complex"]["productNetGain"] == 3
    assert res["fast"]["productNetGain"] == -1
    assert res["fidelity"]["productNetGain"] == 7
    assert res["conditions"]["fastNonDecrease"]["pass"] is False
    assert res["pass"] is False and res["status"] == "未达到"


def test_first_draw_missing_or_inferred_evidence_undetermined():
    old_fd, new_fd = _first_draw_sets()
    rows = _rows(old_fd=old_fd, new_fd=new_fd)
    # 旧版一题推断、一题缺证据 → 保留分母但门槛不可判定
    inferred = _fd_ev(True, source="inferred")
    missing = _fd_ev(False, source="missing")
    rows[0]["firstDrawOld"] = inferred
    rows[0]["firstDraw"] = sa._metric_entry(True, rows[0]["firstDrawNew"]["pass"], True, True, False)
    miss_idx = next(i for i, row in enumerate(rows) if row["key"] == "M06:fast")
    rows[miss_idx]["firstDrawOld"] = missing
    rows[miss_idx]["firstDraw"] = sa._metric_entry(False, rows[miss_idx]["firstDrawNew"]["pass"],
                                                   True, True, False)
    res = sa.summarize_first_draw(rows)
    floor = res["evidence"]
    assert floor["expected"] == 40 and floor["complete"] is False
    assert floor["old"]["recorded"] == 38 and floor["old"]["inferred"] == 1 and floor["old"]["missing"] == 1
    assert res["pass"] is None
    assert "不可判定" in res["status"] and "推断" in res["status"]
    # 分母仍是 40：旧通过包含推断通过（不包含缺失），不会把缺证据当通过
    assert res["overall"]["total"] == 40
    assert res["overall"]["oldPass"] == 10  # M01:fast 的推断通过仍计入；缺证据的 M06:fast 原未通过
    # 通过门禁但缺模型（accepted 无模型）→ 不认证且记 modelMissing
    rows2 = _rows(old_fd=old_fd, new_fd=new_fd)
    rows2[0]["firstDrawOld"] = _fd_ev(False, gate_ok=True, feature_ok=None, certified=False,
                                      model_available=False)
    res2 = sa.summarize_first_draw(rows2)
    assert res2["evidence"]["old"]["modelMissing"] == 1
    assert res2["evidence"]["complete"] is False
    assert res2["pass"] is None


def test_first_draw_recorded_gate_fail_is_certified_and_not_pass():
    old_fd, new_fd = _first_draw_sets()
    rows = _rows(old_fd=old_fd, new_fd=new_fd)
    # 旧版两题首稿记录为门禁未过（无模型）：确定不算通过，但取证可认证
    for key in ("M06:fast", "M07:fast"):
        row = next(r for r in rows if r["key"] == key)
        assert row["firstDrawOld"]["pass"] is False  # 这两题原本不是旧通过
        row["firstDrawOld"] = _fd_ev(False, gate_ok=False, feature_ok=None)
        row["firstDrawOld"]["outcome"] = "draft"
    res = sa.summarize_first_draw(rows)
    floor = res["evidence"]
    assert floor["complete"] is True
    assert floor["old"]["certified"] == 40
    assert res["overall"]["oldPass"] == 10
    # 新通过仍 16、复杂 +3；门禁失败门禁记录不阻止认证，也不被当通过
    assert res["complex"]["productNetGain"] == 3
    assert res["pass"] is True
    assert res["status"] == "达到"


def test_final_works_and_requirement_thresholds():
    old_final = {_k(c, m) for c, m in ALL_KEYS[:20]}
    new_final = old_final | {_k(c, m) for c, m in ALL_KEYS[20:24]}
    old_req = {_k(c, m) for c, m in ALL_KEYS[:9]}
    rows = _rows(old_final=old_final, new_final=new_final, old_req=old_req, new_req=old_req)
    res = sa.summarize_final_works(rows)
    assert res["finalWork"]["oldPass"] == 20 and res["finalWork"]["newPass"] == 24
    assert res["finalWork"]["productNetGain"] == 4 and res["finalWork"]["rawNetGain"] == 4
    assert res["requirement"]["productNetGain"] == 0
    assert res["pass"] is True and res["status"] == "达到"
    assert res["conditions"]["finalWorkGainAtLeast"]["pass"] is True
    assert res["conditions"]["requirementNonDecrease"]["pass"] is True
    assert any("最终作品净增" in f for f in res["boundaryFlags"])
    assert any("完整需求" in f for f in res["boundaryFlags"])

    # 净增 3 → 未达到
    rows3 = _rows(old_final=old_final, new_final=new_final - {_k(*ALL_KEYS[23])},
                  old_req=old_req, new_req=old_req)
    res3 = sa.summarize_final_works(rows3)
    assert res3["finalWork"]["productNetGain"] == 3
    assert res3["pass"] is False and res3["status"] == "未达到"

    # 最终作品达标但完整需求下降 → 未达到
    rows_req = _rows(old_final=old_final, new_final=new_final,
                     old_req=old_req, new_req=old_req - {"M01:fast"})
    res_req = sa.summarize_final_works(rows_req)
    assert res_req["finalWork"]["productNetGain"] == 4
    assert res_req["requirement"]["productNetGain"] == -1
    assert res_req["conditions"]["requirementNonDecrease"]["pass"] is False
    assert res_req["pass"] is False


def test_group_stats_breakdown():
    old_final = {_k(c, m) for c, m in ALL_KEYS[:20]}
    new_final = old_final | {_k(c, m) for c, m in ALL_KEYS[20:24]}
    old_req = {_k(c, m) for c, m in ALL_KEYS[:9]}
    rows = _rows(old_final=old_final, new_final=new_final, old_req=old_req, new_req=old_req)
    stats = sa.build_group_stats(rows)
    assert [(item["group"], item["mode"]) for item in stats] == [
        ("M-简单", "fast"), ("M-简单", "fidelity"), ("M-复杂", "fast"), ("M-复杂", "fidelity")]
    assert all(item["total"] == 10 for item in stats)
    by_key = {(item["group"], item["mode"]): item for item in stats}
    # 前 20 个旧通过全是简单题（M01–M10 × 2 模式），新增 4 个为复杂题（M11–M12 × 2 模式）
    assert by_key[("M-简单", "fast")]["finalWork"]["oldPass"] == 10
    assert by_key[("M-复杂", "fast")]["finalWork"]["newPass"] == 2
    assert by_key[("M-复杂", "fidelity")]["finalWork"]["productNetGain"] == 2
    assert by_key[("M-简单", "fast")]["firstDraw"]["oldPass"] == 0
    assert by_key[("M-复杂", "fast")]["endToEnd"]["old"]["n"] == 10
    # 分组净增之和 = 全局净增
    assert sum(item["finalWork"]["productNetGain"] for item in stats) == 4
    assert sum(item["finalWork"]["oldPass"] for item in stats) == 20


def test_measurement_flip_excluded_from_product_gain():
    old_final = {_k(c, m) for c, m in ALL_KEYS[:20]}
    added = [_k(*ALL_KEYS[i]) for i in range(20, 25)]
    new_final = old_final | set(added)
    affected = set(added[:2])  # 2 例测量修正翻转
    rows = _rows(old_final=old_final, new_final=new_final, affected=affected)
    res = sa.summarize_final_works(rows)
    assert res["finalWork"]["rawNetGain"] == 5
    assert res["finalWork"]["productNetGain"] == 3
    assert set(res["finalWork"]["measurementFlipGains"]) == affected
    assert res["finalWork"]["measurementFlipRegressions"] == []
    assert res["finalWork"]["productOldPass"] == 20 and res["finalWork"]["productNewPass"] == 23
    # 剔除测量翻转后仅 +3 < 4 → 未达到（raw 5 不能直接当产品收益）
    assert res["pass"] is False and res["status"] == "未达到"

    # 测量修正造成的退化同样剔除：raw 0 但产品净增 +1
    old_final2 = {_k(c, m) for c, m in ALL_KEYS[:21]}
    reg = "M01:fast"
    add = _k(*ALL_KEYS[21])
    new_final2 = (old_final2 - {reg}) | {add}
    rows2 = _rows(old_final=old_final2, new_final=new_final2, affected={reg})
    res2 = sa.summarize_final_works(rows2)
    assert res2["finalWork"]["rawNetGain"] == 0
    assert res2["finalWork"]["productNetGain"] == 1
    assert res2["finalWork"]["measurementFlipRegressions"] == [reg]
    assert res2["finalWork"]["measurementFlipGains"] == []

    # 首次画稿：raw +6、其中 2 例测量影响 → 产品 +4，门槛不达标
    old_fd, new_fd = _first_draw_sets()
    new_keys = sorted(new_fd - old_fd)
    rows3 = _rows(old_fd=old_fd, new_fd=new_fd, affected=set(new_keys[:2]))
    res3 = sa.summarize_first_draw(rows3)
    assert res3["overall"]["rawNetGain"] == 6
    assert res3["overall"]["productNetGain"] == 4
    assert len(res3["overall"]["measurementFlipGains"]) == 2
    assert res3["pass"] is False


def test_time_cost_p50_p90_and_110pct_boundary():
    def build(new_fast_elapsed=110.0, new_fast_cost=0.055, new_fast_cost_known=True,
              fallback=False):
        rows = []
        for case, mode in ALL_KEYS:
            old = _state(elapsed=100.0 if mode == "fast" else 200.0,
                         cost=0.05 if mode == "fast" else 0.1)
            new = _state(elapsed=new_fast_elapsed if mode == "fast" else 200.0,
                         cost=(new_fast_cost if mode == "fast" else 0.1) if new_fast_cost_known else None,
                         cost_known=new_fast_cost_known if mode == "fast" else True,
                         fallback=fallback and mode == "fast" and case == "M01")
            rows.append(mk_row(case, mode, old=old, new=new))
        return rows

    # 恰好 110% 边界：fast P50 110/100=1.10、费用 1.10/1.00=1.10 → 通过但需复核
    res = sa.summarize_time_cost(build())
    fast = res["modes"]["fast"]
    assert fast["times"]["old"]["p50"] == 100.0 and fast["times"]["new"]["p50"] == 110.0
    assert fast["times"]["p50Ratio"] == 1.1
    assert fast["cost"]["oldTotal"] == 1.0 and fast["cost"]["newTotal"] == 1.1
    assert fast["cost"]["ratio"] == 1.1
    assert fast["p50Pass"] is True and fast["costPass"] is True and fast["pass"] is True
    assert fast["boundary"]["p50ExactBoundary"] is True
    assert fast["boundary"]["costExactBoundary"] is True
    assert res["modes"]["fidelity"]["times"]["p50Ratio"] == 1.0
    assert res["pass"] is True
    assert any("P50 比值恰好" in flag for flag in res["boundaryFlags"])
    assert any("总费用比值恰好" in flag for flag in res["boundaryFlags"])
    # 费用门槛与 P50 门槛可分别配置，边界判定不混用两个阈值
    res_alt = sa.summarize_time_cost(build(), max_p50_ratio=1.10, max_cost_ratio=1.05)
    assert res_alt["modes"]["fast"]["p50Pass"] is True
    assert res_alt["modes"]["fast"]["costPass"] is False
    assert res_alt["modes"]["fast"]["boundary"]["costExactBoundary"] is False
    assert res_alt["pass"] is False

    # 费用 1.1002 超限 → 未达到
    res_cost = sa.summarize_time_cost(build(new_fast_cost=0.05501))
    assert res_cost["modes"]["fast"]["cost"]["ratio"] > 1.1
    assert res_cost["modes"]["fast"]["costPass"] is False
    assert res_cost["modes"]["fast"]["pass"] is False
    assert res_cost["pass"] is False

    # P50 110.01/100=1.1001 超限 → 未达到
    res_p50 = sa.summarize_time_cost(build(new_fast_elapsed=110.01))
    assert res_p50["modes"]["fast"]["p50Pass"] is False
    assert res_p50["pass"] is False

    # 费用未知不按 0 计 → 不可判定
    res_unknown = sa.summarize_time_cost(build(new_fast_cost_known=False))
    assert res_unknown["modes"]["fast"]["costPass"] is None
    assert res_unknown["modes"]["fast"]["pass"] is None
    assert res_unknown["pass"] is None

    # P50/P90 精确计算与请求/保底披露
    rows = []
    for i, (elapsed_old, elapsed_new, c_old, c_new) in enumerate(
            [(100, 110, 0.1, 0.11), (200, 220, 0.2, 0.22),
             (300, 330, 0.3, 0.33), (400, 440, 0.4, 0.44)]):
        case = f"M0{i + 1}"
        old = _state(elapsed=elapsed_old, cost=c_old, draw=1, revise=0, llm=2,
                     fallback=(i == 0), attempts=2 if i == 0 else 1)
        new = _state(elapsed=elapsed_new, cost=c_new, draw=2, revise=1, llm=3)
        rows.append(mk_row(case, "fast", old=old, new=new))
    block = sa._time_cost_block(rows, 1.10)
    assert block["times"]["old"] == {"n": 4, "p50": 250.0, "p90": 370.0}
    assert block["times"]["new"] == {"n": 4, "p50": 275.0, "p90": 407.0}
    assert block["cost"]["oldTotal"] == 1.0 and block["cost"]["newTotal"] == 1.1
    assert block["times"]["p50Ratio"] == 1.1
    assert block["requests"]["old"]["draw"] == 4 and block["requests"]["new"]["draw"] == 8
    assert block["requests"]["old"]["revise"] == 0 and block["requests"]["new"]["revise"] == 4
    assert block["requests"]["old"]["fallbackTasks"] == 1
    assert block["requests"]["new"]["fallbackTasks"] == 0
    assert block["requests"]["old"]["attemptCount"] == 5


def test_reliability_one_sided_and_new_anomalies():
    keys = [("M01", "fast"), ("M02", "fast"), ("M03", "fast"), ("M04", "fast")]
    old_rows = []
    for case, mode in keys:
        old_rows.append(mk_row(case, mode, old=_state(delivered=True, digital=True, parts=True, req=True),
                               new=_state(delivered=True, digital=True, parts=True, req=True)))
    # 单侧交付：new 未交付 → 交付数下降；单侧单列
    rows_one = [dict(row) for row in old_rows]
    rows_one[0] = mk_row("M01", "fast",
                         old=_state(delivered=True, digital=True, parts=True, req=True),
                         new=_state(present=True, delivered=False, digital=False, parts=None, req=False,
                                    cost_known=False, elapsed=None))
    rel = sa.summarize_reliability(rows_one, {"affected": set()})
    assert rel["delivered"] == {"old": 4, "new": 3}
    assert rel["conditions"]["deliveredNotLower"]["pass"] is False
    assert rel["pass"] is False
    assert rel["oneSidedCount"] == 1 and rel["oneSided"][0]["side"] == "old_only"

    # 新版独有异常 → 可靠性未过
    rows_anom = []
    for idx, (c, m) in enumerate(keys):
        new_state = _state(anomalies=["新版校验绕过：测试异常"] if idx == 0 else [])
        rows_anom.append(mk_row(c, m, old=_state(), new=new_state))
    rel_anom = sa.summarize_reliability(rows_anom, {"affected": set()})
    assert len(rel_anom["newOnlyAnomalies"]) == 1
    assert rel_anom["conditions"]["noNewAnomalies"]["pass"] is False
    assert rel_anom["pass"] is False

    # 新增完整性失败：新版已交付但数字可拼装未过
    rows_int = [mk_row(c, m, old=_state(), new=_state(digital=False))
                for c, m in keys]
    rel_int = sa.summarize_reliability(rows_int, {"affected": set()})
    assert rel_int["digital"] == {"old": 4, "new": 0}
    assert len(rel_int["newlyAddedIntegrityFailures"]) == 4
    assert rel_int["pass"] is False

    # 断言重放不一致：非测量修正解释 → 未过；测量修正影响可解释 → 通过
    rows_rep = [mk_row(c, m, old=_state(), new=_state(replay_match=False))
                for c, m in keys]
    rel_rep = sa.summarize_reliability(rows_rep, {"affected": set()})
    assert rel_rep["unexplainedReplayMismatches"] == ["M01:fast", "M02:fast", "M03:fast", "M04:fast"]
    assert rel_rep["pass"] is False
    rel_rep2 = sa.summarize_reliability(rows_rep, {"affected": {"M01:fast", "M02:fast", "M03:fast", "M04:fast"}})
    assert rel_rep2["unexplainedReplayMismatches"] == []
    assert rel_rep2["pass"] is True

    # 全部不变 → 通过
    rel_ok = sa.summarize_reliability(old_rows, {"affected": set()})
    assert rel_ok["pass"] is True and rel_ok["oneSidedCount"] == 0


# ================================================================ 产品验收与匿名映射
def _product_rows():
    """5 对双侧交付（M11–M15 fast，M15 退化）+ 1 对单侧交付（M16 fast）；复杂题胜场可覆盖。"""
    rows = []
    for case in ("M11", "M12", "M13", "M14"):
        old = _state(delivered=True, digital=True, parts=True, req=True)
        new = _state(delivered=True, digital=True, parts=True, req=True)
        rows.append(mk_row(case, "fast", old=old, new=new))
    # M15：最终作品与完整需求退化（双侧交付，可进入匿名对照；评审应复核）
    rows.append(mk_row("M15", "fast",
                       old=_state(delivered=True, digital=True, parts=True, req=True),
                       new=_state(delivered=True, digital=True, parts=False, req=False)))
    # M16：单侧交付（旧交付、新未交付）→ 不进入视觉对照，仅单列
    rows.append(mk_row("M16", "fast",
                       old=_state(delivered=True, digital=True, parts=True, req=True),
                       new=_state(present=True, delivered=False, digital=False, parts=None,
                                  req=False, cost_known=False, elapsed=None)))
    return rows


def _write_manifest(out_dir, specs):
    """为 _product_rows 的 5 对双侧交付写匿名映射 manifest（P01–P05）。"""
    keys = [(f"M{i:02d}", "fast") for i in range(11, 16)]
    left_sides = ["old", "new", "old", "new", "old"]
    pairs = []
    for idx, ((case, mode), left_side) in enumerate(zip(keys, left_sides), 1):
        right_side = "new" if left_side == "old" else "old"
        pair_id = f"P{idx:02d}"
        pairs.append({
            "pairId": pair_id, "case": case, "mode": mode,
            "left": {"side": left_side, "image": f"_anon/pair-{idx:03d}-L.png"},
            "right": {"side": right_side, "image": f"_anon/pair-{idx:03d}-R.png"},
        })
    manifest = {"schemaVersion": "shape-accept-views/1", "generatedAt": "2026-12-15T00:00:00",
                "seed": 123, "pairs": pairs}
    os.makedirs(os.path.join(out_dir, "views"), exist_ok=True)
    with open(os.path.join(out_dir, "views", "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, ensure_ascii=False)
    return manifest


def _write_review(path, reviews):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"reviews": reviews}, fh, ensure_ascii=False)


def test_product_acceptance_pending_and_manual_review(tmp_path):
    rows = _product_rows()
    out_dir = tmp_path / "out"
    manifest = _write_manifest(str(out_dir), sa._specs())
    views_info = {"seed": 123}

    # 未提供人工评审 → 待验收，不用机器分代替
    pending = sa.summarize_product_acceptance(rows, None, manifest, str(out_dir), views_info)
    assert pending["status"] == "待验收" and pending["pass"] is None
    assert pending["eligiblePairs"] == 5
    assert pending["oneSidedExcluded"] == ["M16:fast"]
    assert sorted(pending["regressionCases"]) == ["M15:fast", "M16:fast"]
    assert pending["reviewableRegressionCases"] == ["M15:fast"]
    assert pending["nonReviewableRegressionCases"] == ["M16:fast"]
    assert "不用机器分" not in pending["reason"] or "不得用机器分代替" in pending["reason"]

    # 完整人工评审：4 胜 1 负（M15 退化已由评审确认旧版更符合），覆盖 4 个复杂题 → 通过
    review_path = tmp_path / "review.json"
    reviews_pass = [
        {"pairId": "P01", "winner": "右更符合", "reason": "右侧四角塔与垛口更清晰"},
        {"pairId": "P02", "winner": "左更符合", "reason": "左侧屋顶坡度与双层体量更明确"},
        {"pairId": "P03", "winner": "右更符合", "reason": "右侧三拱贯通、桥墩独立"},
        {"pairId": "P04", "winner": "左更符合", "reason": "左侧车轮与车身比例更合理"},
        {"pairId": "P05", "winner": "左更符合", "reason": "退化案例：左侧城堡部件完整"},
    ]
    _write_review(review_path, reviews_pass)
    passed = sa.summarize_product_acceptance(rows, str(review_path), manifest, str(out_dir), views_info)
    assert passed["status"] == "已通过" and passed["pass"] is True
    assert (passed["wins"], passed["losses"], passed["ties"]) == (4, 1, 0)
    assert passed["complexWinCases"] == ["M11", "M12", "M13", "M14"]
    assert passed["reviewedRegressionCases"] == ["M15:fast"]
    assert passed["unreviewedRegressionCases"] == []
    assert passed["conditions"]["winsMoreThanLosses"]["pass"] is True
    assert passed["conditions"]["complexWinCoverageAtLeast3"]["pass"] is True
    assert passed["conditions"]["allRegressionsReviewed"]["pass"] is True

    # 缺少一对评审 → 待验收（不完整），不得判通过
    incomplete = [r for r in reviews_pass if r["pairId"] != "P03"]
    _write_review(review_path, incomplete)
    inc = sa.summarize_product_acceptance(rows, str(review_path), manifest, str(out_dir), views_info)
    assert inc["status"] == "待验收（人工评审不完整）" and inc["pass"] is None
    assert inc["missingPairs"] == ["M13:fast"]

    # 无匿名对照图 / 未覆盖全部双侧交付 → 待验收
    no_views = sa.summarize_product_acceptance(rows, str(review_path), None, str(out_dir), views_info)
    assert no_views["status"] == "待验收（匿名对照图未覆盖全部双侧交付题）" and no_views["pass"] is None

    # 胜负不占优 → 未通过
    reviews_lose = [
        {"pairId": "P01", "winner": "left", "reason": "旧版更符合"},
        {"pairId": "P02", "winner": "right", "reason": "旧版更符合"},
        {"pairId": "P03", "winner": "left", "reason": "旧版更符合"},
        {"pairId": "P04", "winner": "right", "reason": "旧版更符合"},
        {"pairId": "P05", "winner": "right", "reason": "新版更符合"},
    ]
    _write_review(review_path, reviews_lose)
    lose = sa.summarize_product_acceptance(rows, str(review_path), manifest, str(out_dir), views_info)
    # P01→左(old)、P02→右(old)、P03→左(old)、P04→右(old)、P05→右(new) → 胜 1 负 4
    assert (lose["wins"], lose["losses"]) == (1, 4)
    assert lose["status"] == "未通过" and lose["pass"] is False
    assert lose["conditions"]["winsMoreThanLosses"]["pass"] is False

    # 无效条目：缺理由、单侧交付、重复评审、未知 pairId → 不计入有效评审
    reviews_bad = [
        {"pairId": "P01", "winner": "left", "reason": ""},
        {"case": "M16", "mode": "fast", "winner": "new", "reason": "单侧交付不参与视觉胜场"},
        {"pairId": "P99", "winner": "left", "reason": "未知"},
        {"pairId": "P02", "winner": "left", "reason": "ok"},
        {"pairId": "P02", "winner": "right", "reason": "重复"},
    ]
    _write_review(review_path, reviews_bad)
    bad = sa.summarize_product_acceptance(rows, str(review_path), manifest, str(out_dir), views_info)
    assert len(bad["invalidReviews"]) == 4
    assert bad["pass"] is None and "待验收" in bad["status"]
    assert len(bad["reviews"]) == 1


def test_product_acceptance_complex_win_coverage_requires_three(tmp_path):
    rows = []
    for case in ("M01", "M02", "M11", "M12"):
        old = _state(delivered=True, digital=True, parts=True, req=True)
        new = _state(delivered=True, digital=True, parts=True, req=True)
        rows.append(mk_row(case, "fast", old=old, new=new))
    rows.append(mk_row("M15", "fast",
                       old=_state(delivered=True, digital=True, parts=True, req=True),
                       new=_state(delivered=True, digital=True, parts=False, req=False)))
    out_dir = str(tmp_path / "out")
    os.makedirs(os.path.join(out_dir, "views"), exist_ok=True)
    # 本用例按 M01/M02/M11/M12/M15 重建匿名映射
    keys = [("M01", "fast"), ("M02", "fast"), ("M11", "fast"), ("M12", "fast"), ("M15", "fast")]
    pairs = []
    for idx, (case, mode) in enumerate(keys, 1):
        left_side = "old" if idx % 2 else "new"
        pairs.append({"pairId": f"P{idx:02d}", "case": case, "mode": mode,
                      "left": {"side": left_side}, "right": {"side": "new" if left_side == "old" else "old"}})
    manifest = {"schemaVersion": "shape-accept-views/1", "seed": 123, "pairs": pairs}
    # 映射：P01(old左/右new)、P02(new左/old右)、P03(old左/右new)、P04(new左/old右)、P05(old左/右new)
    review_path = str(tmp_path / "review.json")
    # 新增胜场：P01 右→new、P02 左→new、P03 右→new(M11)、P04 左→new(M12)；P05 左→old（M15 退化）
    _write_review(review_path, [
        {"pairId": "P01", "winner": "right", "reason": "新版更好"},
        {"pairId": "P02", "winner": "left", "reason": "新版更好"},
        {"pairId": "P03", "winner": "right", "reason": "新版更好"},
        {"pairId": "P04", "winner": "left", "reason": "新版更好"},
        {"pairId": "P05", "winner": "left", "reason": "退化，旧版更好"},
    ])
    res = sa.summarize_product_acceptance(rows, review_path, manifest, out_dir, {"seed": 123})
    assert (res["wins"], res["losses"]) == (4, 1)
    assert res["complexWinCases"] == ["M11", "M12"]  # 仅 2 个不同复杂题
    assert res["conditions"]["winsMoreThanLosses"]["pass"] is True
    assert res["conditions"]["complexWinCoverageAtLeast3"]["pass"] is False
    assert res["status"] == "未通过" and res["pass"] is False


@pytest.mark.internal_evidence
def test_anonymous_mapping_reproducible_and_reviewer_material_anonymous(tmp_path):
    # 种子映射可复现，且不同种子产生不同映射；左右两侧都出现
    mapping_a = {key: sa._pair_side_mapping(20261215, *key) for key in ALL_KEYS}
    mapping_b = {key: sa._pair_side_mapping(20261215, *key) for key in ALL_KEYS}
    assert mapping_a == mapping_b
    assert set(mapping_a.values()) == {"old", "new"}
    assert any(sa._pair_side_mapping(seed, *key) != mapping_a[key]
               for seed in (1, 2, 3) for key in ALL_KEYS)

    specs = sa._specs()
    rows = sa._discover_light_rows(BASELINE, BASELINE, [("M03", "fast")], specs)
    out1, out2 = tmp_path / "views1", tmp_path / "views2"
    m1 = sa.generate_pair_views(rows, BASELINE, BASELINE, str(out1), seed=20261215,
                                view_cases="M03:fast")
    m2 = sa.generate_pair_views(rows, BASELINE, BASELINE, str(out2), seed=20261215,
                                view_cases="M03:fast")
    assert m1["renderedPairs"] == 1 and m1["failed"] == []
    pair = m1["pairs"][0]
    assert pair["pairId"] == "P01" and pair["case"] == "M03" and pair["mode"] == "fast"
    assert pair["leftSide"] == m2["pairs"][0]["leftSide"]
    assert pair["left"]["image"] == "_anon/pair-001-L.png"
    assert pair["right"]["image"] == "_anon/pair-001-R.png"
    assert len(pair["left"]["sha256"]) == 64 and pair["left"]["sha256"] == pair["right"]["sha256"]
    views_dir = out1 / "views"
    assert (views_dir / "_anon" / "pair-001-L.png").is_file()
    assert (views_dir / "_anon" / "pair-001-R.png").is_file()
    assert (views_dir / "_anon" / "_views" / "pair-001-L" / "front.png").is_file()
    assert (views_dir / "review" / "review-sheet.md").is_file()
    # 评审材料不得出现版本/模式/题号/原文件名/映射
    reviewer_files = [views_dir / "review" / name for name in
                      ("review-sheet.md", "review-sheet.json", "review-template.json")]
    forbidden = ("fast", "fidelity", "baseline", "candidate", "old", "new", "r001", "model_",
                 "M03", "leftSide", "rightSide", "oldRound", "newRound")
    for path in reviewer_files:
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token.lower() not in text.lower(), f"{path.name} 泄露 {token}"
    review_sheet = json.loads((views_dir / "review" / "review-sheet.json").read_text(encoding="utf-8"))
    assert review_sheet["pairs"][0]["pairId"] == "P01"
    assert review_sheet["pairs"][0]["leftImage"] == "../_anon/pair-001-L.png"
    # CLI --views-only 路径可用且映射一致
    out3 = tmp_path / "views3"
    code = sa.main(["--views-only", "--old", BASELINE, "--new", BASELINE,
                    "--view-cases", "M03:fast", "--out-dir", str(out3), "--seed", "20261215"])
    assert code == 0
    manifest3 = json.loads((out3 / "views" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest3["pairs"][0]["leftSide"] == pair["leftSide"]
    assert manifest3["seed"] == 20261215


# ================================================================ 测量重放解析
def test_measurement_replay_context(tmp_path):
    current_m = compute_assertion_version("M")["id"]
    replay = {
        "schemaVersion": "measurement-replay/1", "generatedAt": "2026-12-15T00:00:00",
        "beforeAssertionVersion": {"id": "old-m"}, "afterAssertionVersion": {"id": current_m},
        "summary": {"flipped_pass": 2},
        "tasks": [
            {"case": "M05", "arm": "fast", "verdict": "flipped_pass",
             "flippedChecks": ["crenellated_top_min"], "flippedRequireParts": False,
             "beforeOk": False, "afterOk": True, "reason": "独立垛口并入"},
            {"case": "M02", "arm": "fidelity", "verdict": "still_fail",
             "flippedChecks": ["part_color_ratio_min"], "flippedRequireParts": False,
             "beforeOk": False, "afterOk": False, "reason": "仍失败但减少误报项"},
            {"case": "M12", "arm": "fast", "verdict": "still_fail",
             "flippedChecks": [], "flippedRequireParts": False,
             "beforeOk": False, "afterOk": False, "reason": "未变化"},
            {"case": "M15", "arm": "fidelity", "verdict": "regression",
             "flippedChecks": [], "flippedRequireParts": False,
             "beforeOk": True, "afterOk": False, "reason": "回归"},
        ],
    }
    path = tmp_path / "measurement-replay.json"
    path.write_text(json.dumps(replay, ensure_ascii=False), encoding="utf-8")
    ctx = sa._build_measurement_context({}, {}, str(path), sa._specs())
    assert ctx["replay"]["available"] is True and ctx["replay"]["valid"] is True
    assert ctx["replay"]["versionMatchesCurrent"] is True
    assert ctx["affectedKeys"] == ["M02:fidelity", "M05:fast", "M15:fidelity"]
    assert "M12:fast" not in ctx["affectedKeys"]
    assert "M05:fast" in ctx["reasonsByKey"] and "未变化" not in ctx["reasonsByKey"].get("M12:fast", [])

    # 版本不一致 → 提示重放可能过期
    replay["afterAssertionVersion"] = {"id": "m-assert-v1-other"}
    path.write_text(json.dumps(replay, ensure_ascii=False), encoding="utf-8")
    ctx_old = sa._build_measurement_context({}, {}, str(path), sa._specs())
    assert ctx_old["replay"]["versionMatchesCurrent"] is False
    assert any("不一致" in w for w in ctx_old["replay"]["warnings"])

    # 缺失文件 → 可用但仅靠记录断言复算交叉校验
    ctx_missing = sa._build_measurement_context({}, {}, None, sa._specs())
    assert ctx_missing["replay"]["available"] is False
    assert ctx_missing["affectedKeys"] == []

    # 记录断言 vs 当前复算差异也能标记受影响题
    state = {
        "present": True, "case": "M05", "mode": "fast",
        "recorded": {"present": True, "requirementOk": False, "partsGeometryOk": False,
                     "changed": {"requirement": True, "partsGeometry": True,
                                 "checks": [{"index": 1, "name": "crenellated_top_min",
                                             "recordedOk": False, "recomputedOk": True}],
                                 "requireParts": False},
                     "reasons": ["完整需求原判未过→当前复算通过"]},
        "requirementTierOk": True, "partsGeometry": True,
    }
    ctx_rec = sa._build_measurement_context({"M05:fast": state}, {}, None, sa._specs())
    assert ctx_rec["affectedKeys"] == ["M05:fast"]
    assert len(ctx_rec["recordedChanges"]) == 1
    assert "旧版记录断言与当前复算不一致" in ctx_rec["reasonsByKey"]["M05:fast"][0]


# ================================================================ 首次画稿解析（合成证据）
def _wjson(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)


def _baseline_r001_source(case="M03", mode="fast"):
    """取真实基线某臂 r001 模型作为合成首稿模型来源（只读）。"""
    ev = os.path.join(BASELINE, case, mode, "evidence")
    paths = sorted(glob.glob(os.path.join(ev, "model_*_r001_*.json")))
    assert paths, f"基线缺少 {case}/{mode} r001 模型"
    match = re.match(r"model_(.+)_r001_", os.path.basename(paths[0]))
    return paths[0], match.group(1) if match else case


def _assignment_from_model(model):
    """从模型 parts boxes 生成 production 同构 assignment：[[x,y,z,part], ...]。"""
    out = []
    for part in model.get("parts") or []:
        pid = part.get("id")
        for box in part.get("boxes") or []:
            for y in range(box["y1"], box["y2"] + 1):
                for x in range(box["x1"], box["x2"] + 1):
                    for z in range(box["z1"], box["z2"] + 1):
                        out.append([x, y, z, pid])
    return out


def _setup_arm(tmp_path, case="M03", mode="fast", run_id="rid1",
               draw_attempts=None, first_draw=None, first_draw_file=None,
               attempts_detail=None, with_model=True, strip_boxes=False,
               source_case=None, source_mode="fast"):
    """构造最小轮次臂（含 r001 模型/run/记录）；返回 (round_dir, arm_dir, task)。"""
    round_dir = tmp_path / f"round-{run_id}"
    arm_dir = round_dir / case / mode
    evidence = arm_dir / "evidence"
    os.makedirs(evidence, exist_ok=True)
    src_path, slug = _baseline_r001_source(source_case or case, source_mode)
    model_name = f"model_{slug}_r001_{run_id}.json"
    if with_model:
        model = json.loads(open(src_path, encoding="utf-8").read())
        model["runId"] = run_id
        model["revision"] = "r001"
        if strip_boxes:
            for part in model.get("parts") or []:
                part.pop("boxes", None)
        _wjson(evidence / model_name, model)
    attempts = attempts_detail if attempts_detail is not None else []
    record = {
        "case": case, "mode": mode, "taskOk": True, "outcome": "fast_success",
        "runId": run_id, "desc": find_m_case(case)["desc"],
        "result": {"ok": True, "mode": mode, "run_id": run_id,
                   "attempts_detail": attempts},
    }
    _wjson(arm_dir / f"{case}.json", record)
    run = {
        "runId": run_id, "mode": mode, "ok": True, "revision": 1,
        "drawAttempts": draw_attempts if draw_attempts is not None else [
            {"attempt": 1, "request": 1, "action": "save_design3", "outcome": "accepted",
             "compiled": True, "gateErrorCount": 0}],
        "artifacts": {"model_r001": model_name} if with_model else {},
        "timeline": [],
    }
    if first_draw is not None:
        run["firstDraw"] = first_draw
    run_path = evidence / f"run_{run_id}.json"
    _wjson(run_path, run)
    if first_draw_file:
        name, payload = first_draw_file
        _wjson(evidence / name, payload)
    task = {
        "case": case, "mode": mode, "runId": run_id, "delivered": True, "taskOk": True,
        "evidence": {"caseRecord": sa._rel(str(arm_dir / f"{case}.json")),
                     "runRecord": sa._rel(str(run_path)),
                     "model": sa._rel(str(evidence / model_name)) if with_model else None,
                     "attemptRuns": []},
    }
    return round_dir, arm_dir, task


def _first_draw_meta(outcome="accepted", request=1, attempt=1, evidence_name=None,
                     gate_errors=None, evidence_path=None, extra=None):
    meta = {
        "status": outcome, "request": request, "attempt": attempt,
        "action": "save_design3", "outcome": outcome,
        "compiled": outcome == "accepted", "gateFailed": outcome != "accepted",
        "gateErrors": list(gate_errors or []), "failedParts": [],
        "evidence": evidence_name, "signature": "test-sig", "elapsedS": 1.2,
    }
    if evidence_path:
        meta["evidence"] = evidence_path
    if extra:
        meta.update(extra)
    return meta


@pytest.mark.internal_evidence
def test_first_draw_recorded_evidence_model_parts_assignment(tmp_path):
    """run.firstDraw 元数据 + first_draw 文件（model+parts+assignment）→ 独立复算通过。"""
    src_path, slug = _baseline_r001_source("M03", "fast")
    orig_model = json.loads(open(src_path, encoding="utf-8").read())
    assignment = _assignment_from_model(orig_model)
    model_no_boxes = json.loads(json.dumps(orig_model))
    model_no_boxes["runId"] = "rid1"
    model_no_boxes["revision"] = "r001"
    for part in model_no_boxes.get("parts") or []:
        part.pop("boxes", None)  # 仅靠 assignment 重建 boxes，验证「模型+parts+赋值」复算
    ev_name = f"first_draw_{slug}_rid1.json"
    payload = {"runId": "rid1", "case": "M03", "mode": "fast", "model": model_no_boxes,
               "ops": orig_model.get("ops") or [], "assignment": assignment,
               "gateErrors": [], "errors": []}
    meta = _first_draw_meta("accepted", evidence_name=ev_name)
    round_dir, arm_dir, task = _setup_arm(
        tmp_path, first_draw=meta, first_draw_file=(ev_name, payload), with_model=True)
    fd = sa.resolve_first_draw(str(round_dir), task, "M03", "fast", [])
    assert fd["source"] == "recorded" and fd["inference"] is False
    assert fd["certified"] is True and fd["pass"] is True
    assert fd["gateOk"] is True and fd["featureOk"] is True and fd["featureChecked"] is True
    assert fd["modelAvailable"] is True and ev_name in fd["modelSource"]
    assert fd["request"] == 1 and fd["attempt"] == 1 and fd["action"] == "save_design3"
    assert fd["gateErrorCount"] == 0 and fd["gateErrors"] == []
    assert fd["evidencePath"].endswith(ev_name)
    assert "first_draw" in (fd["origin"] or "")
    assert not (fd["failingChecks"] or [])


@pytest.mark.internal_evidence
def test_first_draw_draft_gate_fail_keeps_feature_diagnostics(tmp_path):
    """门禁未过的首稿（outcome=draft）不算通过，但保留复算的特征结果用于诊断。"""
    src_path, slug = _baseline_r001_source("M03", "fast")
    model = json.loads(open(src_path, encoding="utf-8").read())
    model["runId"] = "rid1"
    ev_name = f"first_draw_{slug}_rid1.json"
    payload = {"runId": "rid1", "case": "M03", "mode": "fast", "model": model,
               "ops": model.get("ops") or [], "gateErrors": ["部位门禁未过（测试）"]}
    meta = _first_draw_meta("draft", evidence_name=ev_name,
                            gate_errors=["部位门禁未过（测试）"])
    round_dir, arm_dir, task = _setup_arm(
        tmp_path, first_draw=meta, first_draw_file=(ev_name, payload))
    fd = sa.resolve_first_draw(str(round_dir), task, "M03", "fast", [])
    assert fd["source"] == "recorded" and fd["gateOk"] is False
    assert fd["status"] == "fail_gate" and fd["pass"] is False
    assert fd["certified"] is True  # 门禁失败有记录即可认证，不依赖模型
    assert fd["featureOk"] is True and fd["featureChecked"] is True  # 特征诊断仍复算
    assert fd["gateErrorCount"] == 1 and fd["gateErrors"]


@pytest.mark.internal_evidence
def test_first_draw_inline_model_and_request_anomaly(tmp_path):
    """兼容 run.firstDraw 内联完整 model；request/attempt 非 1 时标记异常且不认证。"""
    src_path, slug = _baseline_r001_source("M04", "fast")
    model = json.loads(open(src_path, encoding="utf-8").read())
    model["runId"] = "rid1"
    meta = _first_draw_meta("accepted", request=2, attempt=2,
                            extra={"model": model, "ops": model.get("ops") or []})
    round_dir, arm_dir, task = _setup_arm(tmp_path, case="M04", first_draw=meta)
    fd = sa.resolve_first_draw(str(round_dir), task, "M04", "fast", [])
    assert fd["source"] == "recorded" and fd["gateOk"] is True and fd["featureOk"] is True
    assert fd["pass"] is True
    assert fd["request"] == 2 and fd["attempt"] == 2
    assert fd["certified"] is False  # 不是第一次请求/尝试 → 不计可认证首稿
    assert any("request=2" in note for note in fd["notes"])

    # 元数据指向的取证文件缺失但 outcome=draft：门禁失败可认证，记录缺口说明
    meta2 = _first_draw_meta("draft", evidence_name="missing_first_draw.json",
                             gate_errors=["测试门禁"])
    round_dir2, _, task2 = _setup_arm(tmp_path / "m2", case="M04", first_draw=meta2)
    fd2 = sa.resolve_first_draw(str(round_dir2), task2, "M04", "fast", [])
    assert fd2["gateOk"] is False and fd2["pass"] is False and fd2["certified"] is True
    assert any("未找到" in note for note in fd2["notes"])

    # 首稿取证缺少 request/attempt：无法确认“第一次画稿请求/尝试”，不认证（§5.1）
    meta3 = _first_draw_meta("accepted", request=None, attempt=None,
                             extra={"model": model, "ops": model.get("ops") or []})
    round_dir3, _, task3 = _setup_arm(tmp_path / "m3", case="M04", first_draw=meta3)
    fd3 = sa.resolve_first_draw(str(round_dir3), task3, "M04", "fast", [])
    assert fd3["source"] == "recorded" and fd3["pass"] is True
    assert fd3["certified"] is False
    assert any("request" in text for text in fd3["missingReasons"])
    assert any("attempt" in text for text in fd3["missingReasons"])


@pytest.mark.internal_evidence
def test_first_draw_legacy_inference_and_missing(tmp_path):
    """旧证据推断：accepted→r001、门禁未过→无模型、无 drawAttempts→missing，均标 inferred。"""
    accepted_attempt = [{"attempt": 1, "request": 1, "action": "save_design3",
                         "outcome": "accepted", "compiled": True, "gateErrorCount": 0}]
    round_dir, _, task = _setup_arm(tmp_path / "a", draw_attempts=accepted_attempt)
    fd = sa.resolve_first_draw(str(round_dir), task, "M03", "fast", [])
    assert fd["source"] == "inferred" and fd["inference"] is True
    assert fd["inferenceType"] == "accepted_attempt1+r001"
    assert fd["gateOk"] is True and fd["modelAvailable"] is True
    assert fd["modelPath"].endswith("_r001_rid1.json")
    assert fd["pass"] is True and fd["featureOk"] is True
    assert fd["certified"] is False  # 推断永不计真实取证

    draft_attempt = [{"attempt": 1, "request": 1, "action": "save_design3",
                      "outcome": "draft", "compiled": True, "gateErrorCount": 1}]
    round_dir2, _, task2 = _setup_arm(tmp_path / "b", run_id="rid2", draw_attempts=draft_attempt)
    fd2 = sa.resolve_first_draw(str(round_dir2), task2, "M03", "fast", [])
    assert fd2["source"] == "inferred" and fd2["inferenceType"] == "first_attempt_not_accepted"
    assert fd2["gateOk"] is False and fd2["pass"] is False
    assert fd2["modelAvailable"] is False and fd2["certified"] is False
    assert fd2["missingReasons"] and "未落盘首次画稿模型" in fd2["missingReasons"][0]

    round_dir3, _, task3 = _setup_arm(tmp_path / "c", run_id="rid3", draw_attempts=[],
                                      with_model=False)
    fd3 = sa.resolve_first_draw(str(round_dir3), task3, "M03", "fast", [])
    assert fd3["source"] == "missing" and fd3["status"] == "missing_evidence"
    assert fd3["pass"] is False and fd3["certified"] is False
    assert fd3["missingReasons"]

    # 首尝试 accepted 但旧证据缺 r001 → 不认证、缺模型
    round_dir4, _, task4 = _setup_arm(tmp_path / "d", run_id="rid4",
                                      draw_attempts=accepted_attempt, with_model=False)
    fd4 = sa.resolve_first_draw(str(round_dir4), task4, "M03", "fast", [])
    assert fd4["source"] == "inferred" and fd4["gateOk"] is True
    assert fd4["modelAvailable"] is False and fd4["pass"] is False
    assert fd4["status"] == "missing_model" and fd4["certified"] is False


@pytest.mark.internal_evidence
def test_first_draw_fallback_uses_original_attempt_not_fallback(tmp_path):
    """保底场景：首次画稿取原尝试（fidelity）的首稿，不使用保底 run 的首稿。"""
    src_path, slug = _baseline_r001_source("M03", "fast")
    orig_model = json.loads(open(src_path, encoding="utf-8").read())
    orig_model["runId"] = "rid1"
    fb_model = json.loads(json.dumps(orig_model))
    fb_model["runId"] = "rid2"

    round_dir = tmp_path / "round-fallback"
    arm_dir = round_dir / "M03" / "fidelity"
    evidence = arm_dir / "evidence"
    attempts_dir = evidence / "attempts"
    os.makedirs(attempts_dir, exist_ok=True)
    # r001 模型：rid1 归档到 attempts/；rid2 在 evidence/
    model1_name = f"model_{slug}_r001_rid1.json"
    model2_name = f"model_{slug}_r001_rid2.json"
    _wjson(attempts_dir / model1_name, orig_model)
    _wjson(evidence / model2_name, fb_model)
    # 原尝试 run（归档）：首稿门禁未过；保底 run：首稿 accepted
    meta1 = _first_draw_meta("draft", evidence_name=f"first_draw_{slug}_rid1.json",
                             gate_errors=["原尝试首稿门禁未过"])
    meta2 = _first_draw_meta("accepted", evidence_name=f"first_draw_{slug}_rid2.json")
    run1 = {"runId": "rid1", "mode": "fidelity", "ok": False, "revision": 1,
            "drawAttempts": [{"attempt": 1, "request": 1, "outcome": "draft",
                              "compiled": True, "gateErrorCount": 1}],
            "artifacts": {"model_r001": model1_name}, "firstDraw": meta1, "timeline": []}
    run2 = {"runId": "rid2", "mode": "fast", "ok": True, "revision": 1,
            "drawAttempts": [{"attempt": 1, "request": 1, "outcome": "accepted",
                              "compiled": True, "gateErrorCount": 0}],
            "artifacts": {"model_r001": model2_name}, "firstDraw": meta2, "timeline": []}
    _wjson(attempts_dir / "run_rid1.json", run1)
    _wjson(evidence / "run_rid2.json", run2)
    _wjson(attempts_dir / f"first_draw_{slug}_rid1.json",
           {"runId": "rid1", "model": orig_model, "gateErrors": ["原尝试首稿门禁未过"]})
    _wjson(evidence / f"first_draw_{slug}_rid2.json",
           {"runId": "rid2", "model": fb_model, "gateErrors": []})
    record = {"case": "M03", "mode": "fidelity", "taskOk": True, "outcome": "fast_fallback",
              "runId": "rid2", "desc": find_m_case("M03")["desc"],
              "result": {"ok": True, "mode": "fidelity", "run_id": "rid2",
                         "attempts_detail": [
                             {"run_id": "rid1", "mode": "fidelity", "ok": False},
                             {"run_id": "rid2", "mode": "fast", "ok": True}]}}
    _wjson(arm_dir / "M03.json", record)
    task = {"case": "M03", "mode": "fidelity", "runId": "rid2", "delivered": True,
            "evidence": {"caseRecord": sa._rel(str(arm_dir / "M03.json")),
                         "attemptRuns": [
                             {"runId": "rid1", "mode": "fidelity",
                              "path": sa._rel(str(attempts_dir / "run_rid1.json"))},
                             {"runId": "rid2", "mode": "fast",
                              "path": sa._rel(str(evidence / "run_rid2.json"))}]}}
    fd = sa.resolve_first_draw(str(round_dir), task, "M03", "fidelity",
                               task["evidence"]["attemptRuns"])
    assert fd["source"] == "recorded" and fd["runId"] == "rid1"
    assert fd["gateOk"] is False and fd["pass"] is False
    assert fd["originalAttempt"]["runId"] == "rid1"
    assert fd["originalAttempt"]["finalRunId"] == "rid2"
    assert fd["originalAttempt"]["attemptCount"] == 2
    assert fd["evidencePath"].endswith(f"first_draw_{slug}_rid1.json")

    # 若原尝试没有 firstDraw，保底 run 的 firstDraw 未被标注指向原尝试 → 不采用，改走推断
    run1.pop("firstDraw")
    _wjson(attempts_dir / "run_rid1.json", run1)
    os.remove(attempts_dir / f"first_draw_{slug}_rid1.json")
    fd2 = sa.resolve_first_draw(str(round_dir), task, "M03", "fidelity",
                                task["evidence"]["attemptRuns"])
    assert fd2["source"] == "inferred" and fd2["gateOk"] is False
    assert any("未指向原尝试" in note for note in fd2["notes"])


@pytest.mark.internal_evidence
def test_first_draw_real_baseline_m17_fidelity_uses_original_attempt():
    """真实基线 M17-fidelity：首稿取原尝试 cbb1fcee 的归档 r001，不取保底 run c60592f0。"""
    baseline = json.loads(open(BASELINE_EVAL, encoding="utf-8").read())
    task = next(t for t in baseline["tasks"] if t["case"] == "M17" and t["mode"] == "fidelity")
    fd = sa.resolve_first_draw(BASELINE, task, "M17", "fidelity",
                               (task.get("evidence") or {}).get("attemptRuns"))
    assert fd["source"] == "inferred" and fd["inferenceType"] == "accepted_attempt1+r001"
    assert fd["runId"] == "cbb1fcee"
    assert fd["originalAttempt"]["attemptCount"] == 2
    assert fd["originalAttempt"]["finalRunId"] == "c60592f0"
    assert fd["modelPath"].endswith("evidence/attempts/model_sydney-opera-house_r001_cbb1fcee.json")
    assert fd["modelAvailable"] is True and fd["certified"] is False
    # 原尝试首稿在 solve 前 accepted，但首稿特征仍有失败项（不因最终保底交付而倒填）
    assert fd["gateOk"] is True and fd["featureOk"] is False and fd["pass"] is False
    assert "shell_roof_min" in fd["failingChecks"]

    task_m01 = next(t for t in baseline["tasks"] if t["case"] == "M01" and t["mode"] == "fast")
    fd_m01 = sa.resolve_first_draw(BASELINE, task_m01, "M01", "fast",
                                   (task_m01.get("evidence") or {}).get("attemptRuns"))
    assert fd_m01["source"] == "inferred" and fd_m01["gateOk"] is False
    assert fd_m01["pass"] is False and fd_m01["modelAvailable"] is False
    assert fd_m01["inferenceType"] == "first_attempt_not_accepted"


# ================================================================ 端到端 CLI（合成轮次）
def _copy_arm(dst_round, case, mode="fast"):
    src = os.path.join(BASELINE, case, mode)
    dst = os.path.join(str(dst_round), case, mode)
    shutil.copytree(src, dst, dirs_exist_ok=True)
    return dst


def _inject_first_draw(arm_dir, case, mode="fast", outcome="accepted", with_model=True,
                       strip_boxes=False, gate_errors=None):
    """给复制出的基线臂注入 firstDraw 元数据与 evidence/first_draw 文件（生产同构）。"""
    rec = json.loads(open(os.path.join(arm_dir, f"{case}.json"), encoding="utf-8").read())
    rid = rec["runId"]
    ev_dir = os.path.join(arm_dir, "evidence")
    run_path = os.path.join(ev_dir, f"run_{rid}.json")
    run = json.loads(open(run_path, encoding="utf-8").read())
    models = sorted(glob.glob(os.path.join(ev_dir, f"model_*_r001_{rid}.json")))
    assert models, f"{arm_dir} 缺少 r001 模型"
    slug = re.match(r"model_(.+)_r001_", os.path.basename(models[0])).group(1)
    ev_name = f"first_draw_{slug}_{rid}.json"
    meta = _first_draw_meta(outcome, evidence_name=ev_name, gate_errors=gate_errors)
    run["firstDraw"] = meta
    _wjson(run_path, run)
    if with_model:
        model = json.loads(open(models[0], encoding="utf-8").read())
        assignment = _assignment_from_model(model)
        if strip_boxes:
            for part in model.get("parts") or []:
                part.pop("boxes", None)
        _wjson(os.path.join(ev_dir, ev_name), {
            "runId": rid, "case": case, "mode": mode, "model": model,
            "ops": model.get("ops") or [], "assignment": assignment,
            "gateErrors": [], "errors": []})
    return rid, ev_name


def _write_empty_replay(path):
    current_m = compute_assertion_version("M")["id"]
    _wjson(str(path), {
        "schemaVersion": "measurement-replay/1", "generatedAt": "2026-12-15T00:00:00",
        "beforeAssertionVersion": {"id": "test-before"},
        "afterAssertionVersion": {"id": current_m},
        "summary": {"flipped_pass": 0, "regression": 0}, "tasks": []})
    return str(path)


@pytest.mark.internal_evidence
def test_cli_acceptance_synthetic_rounds_with_recorded_firstdraw(tmp_path, capsys):
    old_round, new_round = tmp_path / "old", tmp_path / "new"
    for case in ("M03", "M04"):
        _copy_arm(old_round, case)
        _copy_arm(new_round, case)
    # 旧版：M03 首稿通过；M04 首稿门禁未过（无模型）
    _inject_first_draw(str(old_round / "M03" / "fast"), "M03", outcome="accepted")
    _inject_first_draw(str(old_round / "M04" / "fast"), "M04", outcome="draft",
                       with_model=False, gate_errors=["部位门禁未过（测试）"])
    # 新版：两题首稿均通过（M04 带 model+parts+assignment）
    _inject_first_draw(str(new_round / "M03" / "fast"), "M03", outcome="accepted")
    _inject_first_draw(str(new_round / "M04" / "fast"), "M04", outcome="accepted")
    replay = _write_empty_replay(tmp_path / "replay.json")
    out = tmp_path / "out"
    code = sa.main([
        "--old", str(old_round), "--new", str(new_round),
        "--old-eval", BASELINE_EVAL,  # 旧断言缓存：应检测版本/轮次不符并重算
        "--expected-cases", "M03,M04", "--modes", "fast",
        "--min-firstdraw-gain", "1", "--min-complex-gain", "0", "--min-final-gain", "0",
        "--measurement-replay", replay, "--views", "--out-dir", str(out),
    ])
    assert code == 0
    report = json.loads((out / "acceptance.json").read_text(encoding="utf-8"))
    assert report["sameRound"] is False
    assert (out / "tests" / "acceptance.json").is_file()
    assert json.loads((out / "tests" / "acceptance.json").read_text(encoding="utf-8")) == report
    assert (out / "acceptance.md").is_file()
    assert (out / "old-eval.json").is_file() and (out / "new-eval.json").is_file()
    assert report["old"]["evalSource"] == "recomputed"
    assert any("缓存评估" in w for w in report["old"]["warnings"])
    assert report["completeness"]["complete"] is True
    assert report["assertion"]["currentVersions"]["M"]["id"] == compute_assertion_version("M")["id"]

    first = report["firstDraw"]
    assert first["evidence"]["complete"] is True
    assert first["evidence"]["old"]["recorded"] == 2 and first["evidence"]["new"]["recorded"] == 2
    assert first["evidence"]["old"]["inferred"] == 0 and first["evidence"]["new"]["inferred"] == 0
    assert first["overall"]["oldPass"] == 1 and first["overall"]["newPass"] == 2
    assert first["overall"]["rawNetGain"] == 1 and first["overall"]["productNetGain"] == 1
    assert first["pass"] is True and first["status"] == "达到"
    # 首次画稿证据完整时，outcome=draft 无模型仍可认证且不算通过
    row_m04 = next(r for r in report["rows"] if r["key"] == "M04:fast")
    assert row_m04["firstDraw"]["category"] == "new_pass"
    assert row_m04["firstDrawOld"]["source"] == "recorded"
    assert row_m04["firstDrawOld"]["gateOk"] is False and row_m04["firstDrawOld"]["certified"] is True
    assert row_m04["firstDrawNew"]["gateOk"] is True and row_m04["firstDrawNew"]["pass"] is True
    assert row_m04["firstDrawNew"]["modelAvailable"] is True
    assert row_m04["firstDrawNew"]["evidencePath"].endswith(".json")
    row_m03 = next(r for r in report["rows"] if r["key"] == "M03:fast")
    assert row_m03["firstDraw"]["category"] == "both_pass"
    assert report["measurement"]["affectedKeys"] == []

    final = report["finalWorks"]
    assert final["counts"]["deliveredOld"] == 2 and final["counts"]["deliveredNew"] == 2
    assert final["counts"]["digitalOld"] == 2 and final["counts"]["digitalNew"] == 2
    assert final["counts"]["partsGeometryOld"] == 2 and final["counts"]["partsGeometryNew"] == 2
    assert final["finalWork"]["oldPass"] == 2 and final["finalWork"]["newPass"] == 2
    assert final["requirement"]["oldPass"] == 1 and final["requirement"]["newPass"] == 1
    assert final["pass"] is True
    assert report["deliveryReliability"]["pass"] is True
    assert report["deliveryReliability"]["oneSidedCount"] == 0
    assert report["timeCost"]["pass"] is True
    assert report["timeCost"]["modes"]["fast"]["n"] == 2
    assert report["timeCost"]["modes"]["fidelity"]["notApplicable"] is True
    assert report["productAcceptance"]["status"] == "待验收"
    assert report["productAcceptance"]["pass"] is None
    # --views：种子与匿名左右映射必须记录进 acceptance.json（可复现）
    views = report["views"]
    assert views["requested"] is True and views["generated"] is True
    assert views["seed"] == sa.DEFAULT_SEED and views["renderedPairs"] == 2
    assert len(views["mapping"]) == 2
    manifest = json.loads((out / "views" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["seed"] == sa.DEFAULT_SEED
    for item in views["mapping"]:
        pair = next(p for p in manifest["pairs"] if p["pairId"] == item["pairId"])
        assert item["case"] == pair["case"] and item["mode"] == pair["mode"]
        assert {item["left"], item["right"]} == {"old", "new"}
        assert item["left"] == pair["left"]["side"] and item["right"] == pair["right"]["side"]
        assert item["leftImage"] == pair["left"]["image"]
        assert (out / "views" / item["leftImage"]).is_file()
        assert (out / "views" / item["rightImage"]).is_file()
        assert len(item["leftSha256"]) == 64 and len(item["rightSha256"]) == 64
    assert (out / "views" / "review" / "review-sheet.md").is_file()
    assert report["productAcceptance"]["viewsAvailable"] is True
    assert report["productAcceptance"]["eligiblePairs"] == 2
    assert report["overall"]["status"] == "机器项达到，产品验收待验收"
    assert report["overall"]["pass"] is None
    md = (out / "acceptance.md").read_text(encoding="utf-8")
    assert "待验收" in md and "机器项达到" in md and "M04" in md


@pytest.mark.internal_evidence
def test_cli_product_review_with_anonymous_views_can_reach_threshold(tmp_path):
    """完整链路：匿名对照图 → 人工评审（左/右→新/旧）→ 机器与产品门槛均达到。"""
    old_round, new_round = tmp_path / "old", tmp_path / "new"
    cases = ("M11", "M12", "M13")  # 三个复杂题，满足复杂题胜场覆盖 ≥3
    for case in cases:
        _copy_arm(old_round, case)
        _copy_arm(new_round, case)
        _inject_first_draw(str(old_round / case / "fast"), case, outcome="accepted")
        _inject_first_draw(str(new_round / case / "fast"), case, outcome="accepted")
    replay = _write_empty_replay(tmp_path / "replay.json")
    out = tmp_path / "out"
    base_args = [
        "--old", str(old_round), "--new", str(new_round),
        "--expected-cases", "M11,M12,M13", "--modes", "fast",
        "--min-firstdraw-gain", "0", "--min-complex-gain", "0", "--min-final-gain", "0",
        "--measurement-replay", replay, "--out-dir", str(out), "--seed", "20261215",
    ]
    # 第一轮：生成匿名对照图；无人工评审 → 产品待验收
    assert sa.main(base_args + ["--views"]) == 0
    report1 = json.loads((out / "acceptance.json").read_text(encoding="utf-8"))
    assert report1["productAcceptance"]["status"] == "待验收"
    assert report1["productAcceptance"]["viewsAvailable"] is True
    assert report1["overall"]["status"] == "机器项达到，产品验收待验收"
    manifest = json.loads((out / "views" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["renderedPairs"] == 3 and manifest["failed"] == []
    # 人工按匿名左右填写：每题都选候选版所在一侧；理由必填
    reviews = []
    for pair in manifest["pairs"]:
        new_side = pair["left"]["side"] if pair["left"]["side"] == "new" else pair["right"]["side"]
        winner = "left" if new_side == "left" else "right"
        reviews.append({"pairId": pair["pairId"], "winner": winner,
                        "reason": "候选版主体轮廓与关键特征更清晰"})
    review_path = tmp_path / "product-review.json"
    _wjson(str(review_path), {"reviews": reviews})
    # 第二轮：复用已生成的匿名对照图与首轮评估，读取人工评审 → 机器与产品门槛均达到
    assert sa.main(base_args + [
        "--old-eval", str(out / "old-eval.json"), "--new-eval", str(out / "new-eval.json"),
        "--product-review", str(review_path)]) == 0
    report2 = json.loads((out / "acceptance.json").read_text(encoding="utf-8"))
    assert report2["old"]["evalSource"] == "cached-eval" and report2["new"]["evalSource"] == "cached-eval"
    product = report2["productAcceptance"]
    assert product["status"] == "已通过" and product["pass"] is True
    assert (product["wins"], product["losses"], product["ties"]) == (3, 0, 0)
    assert product["complexWinCases"] == ["M11", "M12", "M13"]
    assert product["reviewedRegressionCases"] == [] and product["missingPairs"] == []
    assert report2["overall"]["status"] == "达到门槛" and report2["overall"]["pass"] is True
    assert report2["views"]["reusedExisting"] is True
    assert report2["views"]["seed"] == 20261215
    md = (out / "acceptance.md").read_text(encoding="utf-8")
    assert "达到门槛" in md and "已通过" in md
    assert "胜 3 / 负 0" in md and "M11、M12、M13" in md


@pytest.mark.internal_evidence
def test_cli_acceptance_missing_firstdraw_is_undetermined(tmp_path):
    old_round, new_round = tmp_path / "old", tmp_path / "new"
    for case in ("M03", "M04"):
        _copy_arm(old_round, case)
        _copy_arm(new_round, case)
        _inject_first_draw(str(new_round / case / "fast"), case, outcome="accepted")
    # 旧版保持基线原样（无 firstDraw 记录）→ 只能推断，门槛不可判定
    replay = _write_empty_replay(tmp_path / "replay.json")
    out = tmp_path / "out"
    code = sa.main([
        "--old", str(old_round), "--new", str(new_round),
        "--expected-cases", "M03,M04", "--modes", "fast",
        "--min-firstdraw-gain", "0", "--min-complex-gain", "0", "--min-final-gain", "0",
        "--measurement-replay", replay, "--out-dir", str(out),
    ])
    assert code == 0
    report = json.loads((out / "acceptance.json").read_text(encoding="utf-8"))
    first = report["firstDraw"]
    assert first["evidence"]["complete"] is False
    assert first["evidence"]["old"]["recorded"] == 0 and first["evidence"]["old"]["inferred"] == 2
    assert first["evidence"]["old"]["certified"] == 0
    assert first["pass"] is None and "不可判定" in first["status"]
    # 推断值仍计入 raw，但不认证；不因推断而让首次画稿门槛通过
    assert first["overall"]["oldPass"] == 2 and first["overall"]["newPass"] == 2
    assert report["overall"]["status"] == "不可判定（机器项存在不可判定/证据缺口）"
    assert report["overall"]["pass"] is None
    assert any("首次画稿真实取证不完整" in gap for gap in report["evidenceGaps"])
    md = (out / "acceptance.md").read_text(encoding="utf-8")
    assert "首次画稿门槛不可判定" in md and "推断" in md


# ================================================================ 真实基线只读自检
@pytest.mark.internal_evidence
def test_baseline_only_selfcheck_does_not_crash(tmp_path, capsys):
    out = tmp_path / "audit"
    code = sa.main(["--baseline-only", "--out-dir", str(out)])
    assert code == 0
    audit_json = out / "baseline-firstdraw-audit.json"
    audit_md = out / "baseline-firstdraw-audit.md"
    assert audit_json.is_file() and audit_md.is_file()
    assert (out / "baseline-eval-current.json").is_file()
    audit = json.loads(audit_json.read_text(encoding="utf-8"))
    assert audit["schemaVersion"] == sa.BASELINE_AUDIT_SCHEMA
    assert audit["baselineRound"] == "artifacts/e2e-20/shape-baseline-m"
    assert audit["assertion"]["currentVersions"]["M"]["id"] == compute_assertion_version("M")["id"]

    # 缓存旧断言基线数字（baseline-m.json 历史参照）
    cached = audit["finalWorks"]["cached"]
    assert (cached["total"], cached["delivered"], cached["digital"]) == (40, 38, 37)
    assert (cached["partsGeometry"], cached["finalWork"]) == (20, 19)
    assert (cached["requirement"], cached["machinePass"]) == (9, 9)
    assert cached["partsGeometryButNotDigital"] == ["M11:fidelity"]

    # 首次画稿：真实取证 0/40，全部推断；30 首尝试 accepted 用 r001，10 首尝试未过门禁无模型
    fd = audit["firstDraw"]
    counts = fd["counts"]
    assert counts["expected"] == 40 and counts["present"] == 40
    assert counts["recorded"] == 0 and counts["inferred"] == 40 and counts["missing"] == 0
    assert counts["certified"] == 0
    assert counts["firstAttemptAccepted"] == 30 and counts["firstAttemptNotAccepted"] == 10
    assert counts["r001Used"] == 30 and counts["modelMissing"] == 0
    assert counts["gateFailModelMissing"] == 10
    assert counts["runsWithFirstDrawMeta"] == 0 and counts["firstDrawFiles"] == 0
    assert counts["pass"] == counts["inferredPass"]
    assert counts["inferredPassFast"] + counts["inferredPassFidelity"] == counts["inferredPass"]
    assert counts["inferredPassSimple"] + counts["inferredPassComplex"] == counts["inferredPass"]
    assert fd["attemptOutcomeCounts"]["accepted"] == 30
    assert fd["status"] == "inference_only"
    assert audit["conclusion"]["firstDrawCanJudgeThreshold"] is False
    assert audit["conclusion"]["firstDrawRealEvidence"] == 0
    assert any("0/40" in gap for gap in fd["evidenceGaps"])
    assert any("旧版需先补齐" in gap for gap in fd["evidenceGaps"])

    # 逐题核对：M01:fast 推断门禁未过；M17:fidelity 取原尝试 cbb1fcee 的归档 r001
    by_key = {item["key"]: item["firstDraw"] for item in fd["tasks"]}
    assert by_key["M01:fast"]["source"] == "inferred" and by_key["M01:fast"]["gateOk"] is False
    m17 = by_key["M17:fidelity"]
    assert m17["inferenceType"] == "accepted_attempt1+r001"
    assert m17["originalAttempt"]["runId"] == "cbb1fcee"
    assert m17["originalAttempt"]["finalRunId"] == "c60592f0"
    assert m17["modelPath"].endswith("attempts/model_sydney-opera-house_r001_cbb1fcee.json")
    # 与最终作品断言口径交叉核对：首稿模型即最终模型（单版本）时，特征复算必须与 shape_eval 最终判定一致
    current_tasks = {f"{t['case']}:{t['mode']}": t
                     for t in json.loads((out / "baseline-eval-current.json")
                                         .read_text(encoding="utf-8"))["tasks"]}
    compared = 0
    for key, item in by_key.items():
        final_model = (current_tasks[key].get("evidence") or {}).get("model")
        model_path = item.get("modelPath")
        if not final_model or not model_path:
            continue
        if os.path.basename(model_path) != os.path.basename(final_model):
            continue
        compared += 1
        expect_parts = current_tasks[key]["requirement"]["partsGeometryOk"]
        assert item["featureOk"] == expect_parts, f"{key} 首稿复算与最终作品断言口径不一致"
        assert item["pass"] == (item["gateOk"] is True and expect_parts is True)
    assert compared >= 5

    # 最终作品当前复算：与缓存差异来自测量修订；M11-fidelity 仍因 reviewStale 不计最终作品
    cur = audit["finalWorks"]["current"]
    assert cur["delivered"] == 38 and cur["digital"] == 37
    assert cur["partsGeometryButNotDigital"] == ["M11:fidelity"]
    assert cur["finalWork"] == len(cur["finalWorkKeys"])
    assert cur["partsGeometry"] == len(cur["partsGeometryKeys"])
    assert cur["finalWork"] <= cur["digital"] and cur["finalWork"] <= cur["partsGeometry"]
    assert audit["conclusion"]["finalWork"] == cur["finalWork"]
    if HAS_REPLAY:
        replay = audit["measurement"]["replay"]
        assert replay["available"] is True
        assert replay["afterAssertionVersion"] == compute_assertion_version("M")["id"]
        assert replay["versionMatchesCurrent"] is True
        assert replay["summary"]["flipped_pass"] == 5
        flip_keys = sorted(item["key"] for item in audit["measurement"]["cachedVsCurrent"])
        assert flip_keys == ["M05:fast", "M05:fidelity", "M11:fast", "M13:fidelity", "M15:fidelity"]
        assert cur["partsGeometry"] == 25 and cur["finalWork"] == 24
        assert cur["requirement"] == 14 and cur["machinePass"] == 14
        assert cur["requirement"] == cached["requirement"] + replay["summary"]["flipped_pass"]
        for key in flip_keys:
            assert key in audit["measurement"]["affectedKeys"]
    md = audit_md.read_text(encoding="utf-8")
    for needle in ("仅可推断", "M17", "reviewStale", "旧版需先补齐", "首次画稿门槛不可判定",
                   "M11:fidelity"):
        assert needle in md
