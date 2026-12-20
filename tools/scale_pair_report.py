# -*- coding: utf-8 -*-
"""新旧两臂逐题配对对比 + 需求 §4.2 门槛判定。

用法（保持不变）：
    python -m tools.scale_pair_report --old artifacts/e2e-20/20261218-scale-old \
        --new artifacts/e2e-20/20261218-scale-new --half artifacts/e2e-20/20261218-scale-half \
        --json artifacts/e2e-20/scale-pair-report.json

旧口径（summary / gates / pairs / oldRows / newRows / halfRows，字段与取值全部保留）：
  * 分母 = 该臂实际发起的 40 个任务（未交付/超时/缺证据都不算通过）；
  * 数字可拼装：已交付 ∧ 断言 generic_tier 无错误（未交付任务没有断言证据，一律不计入）；
  * 部位/几何：feature_checks 全部通过；
  * 最终造型通过 = 数字可拼装 ∧ 部位/几何；
  * 完整需求通过 = requirement_tier.ok（沿用历史 B/N ≥ 0.5 单边下限，不改口径）；
  * 目标块数命中 = 0.70 ≤ B/N ≤ 1.30（本轮新指标，与历史口径并列，不并入 requirement_tier）；
  * 费用取 run 记录 usage.listCost；缺失记未知，不按零计算。

新口径（caliberV2，2026-12-19 修正；旧字段不删不改，新口径只写进新字段）：
  1) 费用按模式分别判定（需求 §4.2 末行：快速、高保真分别不超过旧版 115%）：
     P50 耗时与总费用各自按 fast / fidelity 判定，同时披露 P90；
     费用未知不按零计算，费用不可全量核验时不得判定达标。
  2) 缺证据 = 不通过（§4.2「未交付、超时和缺证据不算通过」）：数字可拼装 / 块数区间命中 /
     最终造型三项都额外要求「任务已交付 ∧ 断言证据存在」。
  3) 难度分层唯一来源 = 冻结案例池 M_CASES 的 tier（M14 = 复杂；旧代码按题号 ≥ 11 推断，
     与冻结分层当前同一结果，改为读冻结字段以免题号口径漂移）。
  4) 评审三态分离：review_unavailable（评审不可用）/ review_failed（有评审但未达标）/
     review_stale（评审过期），互不等价，逐题记录并分臂计数披露。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.scale_round_report import collect  # noqa: E402
from tools.scale_assert_eval import load_metrics  # noqa: E402

BAND_LO, BAND_HI = 0.70, 1.30
# 需求 §4.2 末行门槛：快速、高保真分别不超过旧版的 115%。
COST_GATE_RATIO = 1.15
# 评审三态（与生产侧语义一致，见 tools/e2e_assert_mode20 的同名常量）。
REVIEW_UNAVAILABLE = "review_unavailable"
REVIEW_FAILED = "review_failed"
REVIEW_STALE = "review_stale"
REVIEW_STATES = (REVIEW_UNAVAILABLE, REVIEW_FAILED, REVIEW_STALE)
REVIEW_STATE_ORDER = ("scored", REVIEW_UNAVAILABLE, REVIEW_FAILED, REVIEW_STALE,
                      "missing", "not_reviewed", "not_delivered")
REVIEW_STATE_LABELS = {
    "scored": "评审已执行并落盘",
    REVIEW_UNAVAILABLE: "评审不可用（评审服务不可用，没评审）",
    REVIEW_FAILED: "有评审但未达标（评过了，分低于验收线 7）",
    REVIEW_STALE: "评审过期（最终稿哈希 ≠ 已评审稿哈希，证据链问题）",
    "missing": "缺证据（该模式无评审结果，也无如实标记）",
    "not_reviewed": "未评审（快速模式，不评审）",
    "not_delivered": "未交付（无评审证据）",
}


def _first(*values):
    for value in values:
        if value is not None:
            return value
    return None


def _tier_of(case_id):
    """难度分层唯一来源：冻结 M 案例池的 tier（M14 = 复杂）。取不到返回 None。"""
    try:
        from tools.e2e_cases_mode20 import find_m_case
    except Exception:  # noqa: BLE001 - 案例池不可用时如实留空，不按题号推断
        return None
    case = find_m_case(case_id)
    return (case or {}).get("tier")


def _review_state(flag, unavailable, failed, stale, has_review, delivered, mode):
    """评审三态归类：过期 > 未达标 > 不可用 > 已评审 > 缺证据（互不等价，分开记）。"""
    if mode == "fast":
        return "not_reviewed"
    if stale:
        return REVIEW_STALE
    if failed:
        return REVIEW_FAILED
    if unavailable:
        return REVIEW_UNAVAILABLE
    if has_review:
        return "scored"
    return "missing" if delivered else "not_delivered"


def _metrics_of(case_json, round_dir=None, case_id=None, arm=None):
    """取该单例的断言指标。

    优先用离线补算结果（assertion-eval.json）：半目标 S 组案例不在 M 案例池里，
    跑批时的内联断言会被跳过；离线补算与内联断言已在两臂验证逐题一致。
    """
    metrics = errors = None
    if round_dir and case_id and arm:
        metrics, errors = load_metrics(round_dir, case_id, arm)
    if metrics is None:
        d = json.load(open(case_json, encoding="utf-8"))
        m = (d.get("assertion") or {}).get("metrics") or {}
        errors = list(m.get("assertion_errors") or [])
    else:
        d = json.load(open(case_json, encoding="utf-8"))
        m = metrics
    rt = m.get("requirement_tier") or {}
    generic = m.get("generic_tier")
    features = m.get("feature_checks") or rt.get("feature_checks") or []
    # 需求 §4.2：未交付、超时和缺证据不算通过。
    # 未交付任务没有断言证据（generic_tier 缺失），若只判 `not generic` 会把它空转计成
    # 「数字可拼装」通过（旧臂 4 例、新臂 6 例），因此这里必须先要求任务已交付。
    delivered = bool(d.get("taskOk"))
    digital_ok = delivered and not generic
    feature_ok = bool(features) and all(f.get("ok") for f in features)
    bricks = m.get("bricks")
    target = m.get("target_blocks")
    ratio = (bricks / float(target)) if (bricks and target) else None
    band = rt.get("target_band") or {}
    in_band = band.get("inBand")
    if in_band is None and ratio is not None:
        in_band = BAND_LO <= ratio <= BAND_HI
    rr = d.get("runRecord") or {}
    usage = (m.get("usage") or rr.get("usage") or
             (d.get("result") or {}).get("usage") or {})
    cost = usage.get("listCost") if isinstance(usage, dict) else None
    # ---- 新口径：断言证据是否存在（缺证据一律不通过） ----
    evidence = bool(m) and isinstance(generic, list)
    digital_ok_strict = delivered and evidence and not generic
    feature_ok_strict = delivered and evidence and bool(features) \
        and all(f.get("ok") for f in features)
    band_ok_strict = bool(delivered and evidence and in_band)
    final_work_ok_strict = bool(delivered and digital_ok_strict and feature_ok_strict)
    requirement_ok_strict = bool(delivered and evidence and rt.get("ok"))
    # ---- 评审三态（互不等价，分开记录） ----
    res = d.get("result") or {}
    mf = m.get("mode_facts") if isinstance(m.get("mode_facts"), dict) else {}
    flag = _first(res.get("review_flag"), res.get("reviewFlag"),
                  rr.get("reviewFlag"), rr.get("review_flag"),
                  m.get("review_flag"), mf.get("review_flag"))
    unavailable = bool(res.get("review_unavailable") or res.get("reviewUnavailable")
                       or rr.get("reviewUnavailable") or rr.get("review_unavailable")
                       or mf.get("review_unavailable") or flag == REVIEW_UNAVAILABLE)
    failed = bool(res.get("review_failed") or rr.get("review_failed")
                  or mf.get("review_failed") or flag == REVIEW_FAILED)
    stale = bool(res.get("review_stale") or res.get("reviewStale")
                 or rr.get("reviewStale") or rr.get("review_stale")
                 or mf.get("review_stale") or flag == REVIEW_STALE)
    has_review = bool(res.get("review") or rr.get("review") or m.get("review"))
    mode_hint = arm or d.get("mode")
    review_state = _review_state(flag, unavailable, failed, stale, has_review,
                                  delivered, mode_hint)
    review_score = m.get("review_overall")
    return {
        "taskOk": bool(d.get("taskOk")),
        "assertionOk": m.get("assertion_ok"),
        "digitalOk": digital_ok,
        "featureOk": feature_ok,
        "finalWorkOk": bool(d.get("taskOk")) and digital_ok and feature_ok,
        "requirementOk": bool(rt.get("ok")),
        "bandOk": bool(in_band) if in_band is not None else None,
        "bricks": bricks, "target": target,
        "ratio": round(ratio, 4) if ratio is not None else None,
        "voxels": m.get("voxels"), "layers": m.get("layers"), "grid": m.get("grid"),
        "elapsedS": d.get("elapsedFinal") or d.get("elapsedS"),
        "cost": cost,
        "outcome": d.get("outcome"), "status": d.get("status"),
        "errors": list(m.get("assertion_errors") or []),
        # ---- 新口径字段（与旧字段并存，旧字段不改） ----
        "evidencePresent": evidence,
        "digitalOkStrict": digital_ok_strict,
        "featureOkStrict": feature_ok_strict,
        "bandOkStrict": band_ok_strict,
        "finalWorkOkStrict": final_work_ok_strict,
        "requirementOkStrict": requirement_ok_strict,
        "finalWorkAndBandStrict": bool(final_work_ok_strict and band_ok_strict),
        "reviewFlag": flag,
        "reviewState": review_state,
        "reviewStateLabel": REVIEW_STATE_LABELS.get(review_state),
        "reviewUnavailable": unavailable,
        "reviewFailed": failed,
        "reviewStale": stale,
        # 有效终稿评审 = 评审已执行并落盘 ∧ 该模式已交付（未交付的评审不算有效终稿评审）
        "reviewValid": bool(review_state == "scored" and delivered),
        "reviewScore": review_score,
        "tier": _tier_of(case_id) if case_id else None,
    }


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[idx]


def _aggregate(rows, label):
    n = len(rows)
    times = [r["elapsedS"] for r in rows if r.get("elapsedS")]
    costs = [r["cost"] for r in rows if r.get("cost") is not None]
    states = {}
    for row in rows:
        state = row.get("reviewState") or "missing"
        states[state] = states.get(state, 0) + 1
    return {
        "arm": label,
        "tasks": n,
        "delivered": len([r for r in rows if r["taskOk"]]),
        "digitalOk": len([r for r in rows if r["digitalOk"]]),
        "featureOk": len([r for r in rows if r["featureOk"]]),
        "finalWorkOk": len([r for r in rows if r["finalWorkOk"]]),
        "requirementOk": len([r for r in rows if r["requirementOk"]]),
        "bandOk": len([r for r in rows if r["bandOk"]]),
        "bandUnder": len([r for r in rows if r["ratio"] is not None and r["ratio"] < BAND_LO]),
        "bandOver": len([r for r in rows if r["ratio"] is not None and r["ratio"] > BAND_HI]),
        "legacyOk": len([r for r in rows if r["ratio"] is not None and r["ratio"] >= 0.5]),
        "finalWorkAndBand": len([r for r in rows if r["finalWorkOk"] and r["bandOk"]]),
        "costKnown": len(costs), "costSum": round(sum(costs), 6) if costs else None,
        "p50S": _pct(times, 0.5), "p90S": _pct(times, 0.9),
        # ---- 新口径 ----
        "digitalOkStrict": len([r for r in rows if r["digitalOkStrict"]]),
        "featureOkStrict": len([r for r in rows if r["featureOkStrict"]]),
        "finalWorkOkStrict": len([r for r in rows if r["finalWorkOkStrict"]]),
        "requirementOkStrict": len([r for r in rows if r["requirementOkStrict"]]),
        "bandOkStrict": len([r for r in rows if r["bandOkStrict"]]),
        "finalWorkAndBandStrict": len([r for r in rows if r["finalWorkAndBandStrict"]]),
        "evidenceRows": len([r for r in rows if r["evidencePresent"]]),
        "costP50": _pct(costs, 0.5), "costP90": _pct(costs, 0.9),
        "reviewStates": states,
    }


def _by_mode(rows, label, mode):
    sub = [r for r in rows if r["mode"] == mode]
    agg = _aggregate(sub, f"{label}:{mode}")
    agg["tasks"] = len(sub)
    return agg


def _by_tier(rows, label):
    """按冻结案例池 tier 分列（简单/复杂；M14 = 复杂）。非 M 案例单列。"""
    out = {"arm": label}
    for tier in ("简单", "复杂"):
        sub = [r for r in rows if r.get("tier") == tier]
        costs = [r["cost"] for r in sub if r.get("cost") is not None]
        out[tier] = {
            "tasks": len(sub),
            "delivered": len([r for r in sub if r["taskOk"]]),
            "digitalOkStrict": len([r for r in sub if r["digitalOkStrict"]]),
            "featureOkStrict": len([r for r in sub if r["featureOkStrict"]]),
            "bandOkStrict": len([r for r in sub if r["bandOkStrict"]]),
            "finalWorkOkStrict": len([r for r in sub if r["finalWorkOkStrict"]]),
            "finalWorkAndBandStrict": len([r for r in sub if r["finalWorkAndBandStrict"]]),
            "requirementOkStrict": len([r for r in sub if r["requirementOkStrict"]]),
            "costKnown": len(costs),
            "costSum": round(sum(costs), 6) if costs else None,
            "cases": sorted({r["case"] for r in sub}),
        }
    other = [r for r in rows if r.get("tier") not in ("简单", "复杂")]
    if other:
        out["其他（非 M 冻结案例，如半目标 S 组）"] = {
            "tasks": len(other),
            "cases": sorted({r["case"] for r in other}),
        }
    return out


def load_arm(round_dir):
    """读该臂的逐题指标（以 <CASE>/<mode>/<CASE>.json 为准）。"""
    rows = []
    base = os.path.abspath(round_dir)
    for case in sorted(os.listdir(base)):
        cdir = os.path.join(base, case)
        if not os.path.isdir(cdir):
            continue
        for mode in sorted(os.listdir(cdir)):
            mdir = os.path.join(cdir, mode)
            if not os.path.isdir(mdir) or mode not in ("fast", "fidelity"):
                continue
            path = os.path.join(mdir, f"{case}.json")
            if not os.path.isfile(path):
                continue
            row = _metrics_of(path, round_dir, case, mode)
            row["case"] = case
            row["mode"] = mode
            row["path"] = path
            rows.append(row)
    return rows


def _gate(name, threshold, old, new, ok, note=None):
    gate = {"指标": name, "门槛": threshold, "旧版": old, "新版": new, "达成": ok}
    if note:
        gate["备注"] = note
    return gate


def _legacy_gates(summary, elapsed_compare, cost_compare):
    """旧口径门槛列表（保留未删，供历史报告对照）。

    纪律：耗时 / 费用**缺失一律判「无法判定」**，不得用 `or 0` 参与比较——
    否则「费用缺失」会变成 0 ≤ 0 的**假通过**（这是本工具此前的一处真实缺陷）。
    """
    old_cost = summary["old"]["costSum"]
    new_cost = summary["new"]["costSum"]
    cost_known = old_cost is not None and new_cost is not None
    return [
        {"指标": "最终造型通过（数字可拼装 ∧ 部位/几何）", "门槛": "≥34/40 且不低于同期旧版",
         "旧版": summary["old"]["finalWorkOk"], "新版": summary["new"]["finalWorkOk"],
         "达成": summary["new"]["finalWorkOk"] >= 34 and summary["new"]["finalWorkOk"] >= summary["old"]["finalWorkOk"]},
        {"指标": "完整需求通过（历史 B/N ≥ 0.5 口径）", "门槛": "≥28/40",
         "旧版": summary["old"]["requirementOk"], "新版": summary["new"]["requirementOk"],
         "达成": summary["new"]["requirementOk"] >= 28},
        {"指标": "数字可拼装", "门槛": "≥37/40 且不低于同期旧版",
         "旧版": summary["old"]["digitalOk"], "新版": summary["new"]["digitalOk"],
         "达成": summary["new"]["digitalOk"] >= 37 and summary["new"]["digitalOk"] >= summary["old"]["digitalOk"]},
        {"指标": "目标块数命中（0.70 ≤ B/N ≤ 1.30）", "门槛": "≥28/40",
         "旧版": summary["old"]["bandOk"], "新版": summary["new"]["bandOk"],
         "达成": summary["new"]["bandOk"] >= 28},
        {"指标": "最终造型 ∧ 目标块数同时通过", "门槛": "≥28/40，复杂题 ≥12/20",
         "旧版": summary["old"]["finalWorkAndBand"], "新版": summary["new"]["finalWorkAndBand"],
         "达成": summary["new"]["finalWorkAndBand"] >= 28 and summary["newComplex"]["finalWorkAndBand"] >= 12},
        {"指标": "端到端 P50 耗时（快速 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": summary["oldByMode"][0]["p50S"], "新版": summary["newByMode"][0]["p50S"],
         "达成": elapsed_compare["fast"]["verdict"],
         "备注": elapsed_compare["fast"]["note"]},
        {"指标": "端到端 P50 耗时（高保真 ≤115%）", "门槛": "≤旧版 115%",
         "旧版": summary["oldByMode"][1]["p50S"], "新版": summary["newByMode"][1]["p50S"],
         "达成": elapsed_compare["fidelity"]["verdict"],
         "备注": elapsed_compare["fidelity"]["note"]},
        {"指标": "总费用（≤115%）", "门槛": "≤旧版 115%",
         "旧版": old_cost, "新版": new_cost,
         "达成": bool(cost_known and new_cost <= old_cost * 1.15),
         "备注": (None if cost_known else
                  "无法判定：费用未知不按零计算（按 fast/fidelity 分别判定见 caliberV2.gates）")},
    ]


def _ratio(new_value, old_value):
    if new_value is None or old_value in (None, 0):
        return None
    return round(new_value / float(old_value), 4)


def _cost_compare(old_agg, new_agg, mode_label):
    """费用按模式判定：费用未知不按零算；不可全量核验时不得判定达标。"""
    old_sum = old_agg.get("costSum")
    new_sum = new_agg.get("costSum")
    old_known = old_agg.get("costKnown") or 0
    new_known = new_agg.get("costKnown") or 0
    old_tasks = old_agg.get("tasks") or 0
    new_tasks = new_agg.get("tasks") or 0
    ratio = _ratio(new_sum, old_sum)
    if old_sum is None or new_sum is None:
        ok, note = False, "无法判定：旧版或新版费用缺失（费用未知不按零计算）"
    elif old_known < old_tasks or new_known < new_tasks:
        ok, note = False, (f"无法判定：费用未全量可核验"
                           f"（旧 {old_known}/{old_tasks}、新 {new_known}/{new_tasks}）")
    else:
        ok = new_sum <= old_sum * COST_GATE_RATIO
        note = None
    return {"mode": mode_label, "oldCostSum": old_sum, "newCostSum": new_sum,
            "ratio": ratio, "threshold": COST_GATE_RATIO,
            "oldCostKnown": old_known, "oldTasks": old_tasks,
            "newCostKnown": new_known, "newTasks": new_tasks,
            "verdict": ok, "note": note}


def _elapsed_compare(old_agg, new_agg, mode_label):
    """P50 耗时按模式判定（P90 一并披露）。"""
    old_p50 = old_agg.get("p50S")
    new_p50 = new_agg.get("p50S")
    old_p90 = old_agg.get("p90S")
    new_p90 = new_agg.get("p90S")
    if old_p50 is None or new_p50 is None:
        ok, note = False, "无法判定：耗时缺失（P50 不可核验）"
    else:
        ok = new_p50 <= old_p50 * COST_GATE_RATIO
        note = None
    return {"mode": mode_label, "oldP50": old_p50, "newP50": new_p50,
            "p50Ratio": _ratio(new_p50, old_p50),
            "oldP90": old_p90, "newP90": new_p90,
            "p90Ratio": _ratio(new_p90, old_p90),
            "threshold": COST_GATE_RATIO, "verdict": ok, "note": note}


def _mode_pair_compare(rows, strict=True):
    """§4.4 双模式配对的可比较性（§4.2 同源指标）。

    判据：双方均交付 ∧ 均命中目标块数区间 ∧ 均通过数字可拼装检查
    ∧ 高保真侧有**有效终稿评审**（评审已执行并落盘且已交付）。
    评审三态分开：review_unavailable / review_failed / review_stale 都不算有效终稿评审，
    但三者原因不同，不可比原因必须分别写清。
    strict=True 用新口径（缺证据=不通过）；strict=False 用旧口径字段。
    """
    band_key = "bandOkStrict" if strict else "bandOk"
    digital_key = "digitalOkStrict" if strict else "digitalOk"
    by_case = {}
    for row in rows:
        by_case.setdefault(row["case"], {})[row["mode"]] = row
    items = []
    for case in sorted(by_case):
        fast = by_case[case].get("fast") or {}
        fid = by_case[case].get("fidelity") or {}
        reasons = []
        if not fast.get("taskOk"):
            reasons.append("快速侧未交付")
        if not fid.get("taskOk"):
            reasons.append("高保真侧未交付")
        if fast.get("taskOk") and not fast.get(band_key):
            reasons.append("快速侧未命中目标块数区间")
        if fid.get("taskOk") and not fid.get(band_key):
            reasons.append("高保真侧未命中目标块数区间")
        if fast.get("taskOk") and not fast.get(digital_key):
            reasons.append("快速侧数字可拼装未通过")
        if fid.get("taskOk") and not fid.get(digital_key):
            reasons.append("高保真侧数字可拼装未通过")
        if fid.get("taskOk") and not fid.get("reviewValid"):
            reasons.append("高保真侧无有效终稿评审（%s）"
                           % (fid.get("reviewStateLabel") or "未知"))
        items.append({
            "case": case,
            "tier": (fid or fast).get("tier"),
            "comparable": not reasons,
            "reasons": reasons,
            "fastOutcome": fast.get("outcome"), "fidelityOutcome": fid.get("outcome"),
            "fastReviewState": fast.get("reviewState"),
            "fidelityReviewState": fid.get("reviewState"),
            "fidelityReviewFlag": fid.get("reviewFlag"),
            "fidelityReviewScore": fid.get("reviewScore"),
        })
    comparable = [i for i in items if i["comparable"]]
    by_tier = {}
    for tier in ("简单", "复杂"):
        sub = [i for i in items if i.get("tier") == tier]
        by_tier[tier] = {"total": len(sub),
                         "comparable": len([i for i in sub if i["comparable"]]),
                         "comparableCases": [i["case"] for i in sub if i["comparable"]]}
    other = [i for i in items if i.get("tier") not in ("简单", "复杂")]
    if other:
        by_tier["其他（非 M 冻结案例）"] = {"total": len(other),
                                          "comparable": len([i for i in other if i["comparable"]]),
                                          "comparableCases": [i["case"] for i in other
                                                              if i["comparable"]]}
    return {"items": items, "comparable": len(comparable),
            "comparableCases": [i["case"] for i in comparable], "byTier": by_tier}


def main():
    ap = argparse.ArgumentParser(description="新旧两臂配对对比与门槛判定")
    ap.add_argument("--old", required=True)
    ap.add_argument("--new", required=True)
    ap.add_argument("--half", default=None)
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    old_rows = load_arm(args.old)
    new_rows = load_arm(args.new)
    half_rows = load_arm(args.half) if args.half and os.path.isdir(args.half) else []

    old_map = {(r["case"], r["mode"]): r for r in old_rows}
    new_map = {(r["case"], r["mode"]): r for r in new_rows}

    pairs = []
    for key in sorted(set(old_map) | set(new_map)):
        o = old_map.get(key)
        n = new_map.get(key)
        pairs.append({
            "case": key[0], "mode": key[1],
            "old": {k: o.get(k) for k in ("taskOk", "finalWorkOk", "requirementOk", "bandOk",
                                          "bricks", "target", "ratio", "elapsedS", "cost",
                                          "outcome")} if o else None,
            "new": {k: n.get(k) for k in ("taskOk", "finalWorkOk", "requirementOk", "bandOk",
                                          "bricks", "target", "ratio", "elapsedS", "cost",
                                          "outcome")} if n else None,
            "ratioDelta": (round(n["ratio"] - o["ratio"], 4)
                           if o and n and o.get("ratio") is not None and n.get("ratio") is not None
                           else None),
            # ---- 新口径附加信息 ----
            "tier": (n or o or {}).get("tier"),
            "oldReviewState": (o or {}).get("reviewState"),
            "newReviewState": (n or {}).get("reviewState"),
            "oldFinalWorkOkStrict": (o or {}).get("finalWorkOkStrict"),
            "newFinalWorkOkStrict": (n or {}).get("finalWorkOkStrict"),
        })

    summary = {
        "old": _aggregate(old_rows, "old"),
        "new": _aggregate(new_rows, "new"),
        "oldByMode": [_by_mode(old_rows, "old", "fast"), _by_mode(old_rows, "old", "fidelity")],
        "newByMode": [_by_mode(new_rows, "new", "fast"), _by_mode(new_rows, "new", "fidelity")],
    }
    if half_rows:
        summary["half"] = _aggregate(half_rows, "half")
        summary["halfByMode"] = [_by_mode(half_rows, "half", "fast"),
                                 _by_mode(half_rows, "half", "fidelity")]

    def _complex(rows):
        """复杂题 = 冻结案例池 tier 为「复杂」的 M 案例（M11–M20，含 M14）。"""
        sub = [r for r in rows if r.get("tier") == "复杂"]
        return {
            "tasks": len(sub),
            "finalWorkOk": len([r for r in sub if r["finalWorkOk"]]),
            "bandOk": len([r for r in sub if r["bandOk"]]),
            "finalWorkAndBand": len([r for r in sub if r["finalWorkOk"] and r["bandOk"]]),
            "delivered": len([r for r in sub if r["taskOk"]]),
        }

    summary["oldComplex"] = _complex(old_rows)
    summary["newComplex"] = _complex(new_rows)

    # 费用 / 耗时的分模式比较（先算，两套口径共用；口径见文件头 caliberV2 说明）
    cost_compare = {
        "fast": _cost_compare(summary["oldByMode"][0], summary["newByMode"][0], "fast"),
        "fidelity": _cost_compare(summary["oldByMode"][1], summary["newByMode"][1], "fidelity"),
    }
    elapsed_compare = {
        "fast": _elapsed_compare(summary["oldByMode"][0], summary["newByMode"][0], "fast"),
        "fidelity": _elapsed_compare(summary["oldByMode"][1], summary["newByMode"][1], "fidelity"),
    }

    gates = _legacy_gates(summary, elapsed_compare, cost_compare)

    # ---------------------------------------------------------------- 新口径（caliberV2）
    old_strict, new_strict = summary["old"], summary["new"]
    def _complex_strict(rows):
        """复杂题（M_CASES.tier = 复杂，含 M14）的新口径计数。"""
        sub = [r for r in rows if r.get("tier") == "复杂"]
        return {
            "tasks": len(sub),
            "finalWorkAndBand": len([r for r in sub if r["finalWorkAndBandStrict"]]),
            "finalWorkOk": len([r for r in sub if r["finalWorkOkStrict"]]),
            "bandOk": len([r for r in sub if r["bandOkStrict"]]),
            "delivered": len([r for r in sub if r["taskOk"]]),
            "cases": sorted({r["case"] for r in sub}),
        }

    old_complex_strict = _complex_strict(old_rows)
    new_complex_strict = _complex_strict(new_rows)
    gates_v2 = [
        _gate("最终造型通过（数字可拼装 ∧ 部位/几何）", "≥34/40 且不低于同期旧版",
              old_strict["finalWorkOkStrict"], new_strict["finalWorkOkStrict"],
              new_strict["finalWorkOkStrict"] >= 34
              and new_strict["finalWorkOkStrict"] >= old_strict["finalWorkOkStrict"],
              "缺证据（无断言证据/未交付）一律不通过"),
        _gate("完整需求通过（历史 B/N ≥ 0.5 口径）", "≥28/40",
              old_strict["requirementOkStrict"], new_strict["requirementOkStrict"],
              new_strict["requirementOkStrict"] >= 28,
              "缺证据/未交付一律不通过"),
        _gate("数字可拼装", "≥37/40 且不低于同期旧版",
              old_strict["digitalOkStrict"], new_strict["digitalOkStrict"],
              new_strict["digitalOkStrict"] >= 37
              and new_strict["digitalOkStrict"] >= old_strict["digitalOkStrict"],
              "缺证据一律不通过"),
        _gate("目标块数命中（已交付且 0.70 ≤ B/N ≤ 1.30）", "≥28/40",
              old_strict["bandOkStrict"], new_strict["bandOkStrict"],
              new_strict["bandOkStrict"] >= 28,
              "缺证据/未交付一律不通过"),
        _gate("最终造型 ∧ 目标块数同时通过", "≥28/40，复杂题 ≥12/20",
              old_strict["finalWorkAndBandStrict"], new_strict["finalWorkAndBandStrict"],
              new_strict["finalWorkAndBandStrict"] >= 28
              and new_complex_strict["finalWorkAndBand"] >= 12,
              "复杂题分层以 M_CASES.tier 为准（M14 = 复杂）"),
        _gate("端到端 P50 耗时（快速 ≤115%）", "≤旧版 115%",
              elapsed_compare["fast"]["oldP50"], elapsed_compare["fast"]["newP50"],
              elapsed_compare["fast"]["verdict"], elapsed_compare["fast"]["note"]),
        _gate("端到端 P50 耗时（高保真 ≤115%）", "≤旧版 115%",
              elapsed_compare["fidelity"]["oldP50"], elapsed_compare["fidelity"]["newP50"],
              elapsed_compare["fidelity"]["verdict"], elapsed_compare["fidelity"]["note"]),
        _gate("总费用（快速 ≤115%）", "≤旧版 115%",
              cost_compare["fast"]["oldCostSum"], cost_compare["fast"]["newCostSum"],
              cost_compare["fast"]["verdict"], cost_compare["fast"]["note"]),
        _gate("总费用（高保真 ≤115%）", "≤旧版 115%",
              cost_compare["fidelity"]["oldCostSum"], cost_compare["fidelity"]["newCostSum"],
              cost_compare["fidelity"]["verdict"], cost_compare["fidelity"]["note"]),
    ]
    caliber_v2 = {
        "schema": "scale-pair-report/caliber-v2",
        "note": "新口径：① 费用按快速/高保真分别判定（P50 耗时与总费用各自 ≤旧版 115%，"
                "同时披露 P90，费用未知不按零计算）；② 缺证据 = 不通过（数字可拼装 / "
                "块数区间命中 / 最终造型均要求已交付 ∧ 断言证据存在）；③ 难度分层以冻结案例池 "
                "M_CASES.tier 为准（M14 = 复杂）；④ 评审三态分离（review_unavailable / "
                "review_failed / review_stale 互不等价）。旧字段全部保留未改。",
        "costCompare": cost_compare,
        "elapsedCompare": elapsed_compare,
        "reviewStates": {
            "old": summary["old"]["reviewStates"],
            "new": summary["new"]["reviewStates"],
            "labels": REVIEW_STATE_LABELS,
            "order": list(REVIEW_STATE_ORDER),
        },
        "byTier": {
            "old": _by_tier(old_rows, "old"),
            "new": _by_tier(new_rows, "new"),
            "half": _by_tier(half_rows, "half") if half_rows else None,
            "tierSource": "tools/e2e_cases_mode20.M_CASES[].tier（冻结案例池）",
        },
        "complexStrict": {"old": old_complex_strict, "new": new_complex_strict},
        # §4.4 双模式配对可比较性：三态口径（有效终稿评审 = 评审已执行并落盘 ∧ 已交付）
        "modeCompareV2": _mode_pair_compare(new_rows, strict=True),
        "modeCompareLegacy": _mode_pair_compare(new_rows, strict=False),
        "gates": gates_v2,
    }

    out = {"summary": summary, "gates": gates, "pairs": pairs,
           "oldRows": old_rows, "newRows": new_rows, "halfRows": half_rows,
           "caliberV2": caliber_v2}

    print("=== 汇总 ===")
    for key in ("old", "new"):
        a = summary[key]
        print(f"{key:5s} 任务={a['tasks']} 交付={a['delivered']} 数字可拼装={a['digitalOk']} "
              f"最终造型={a['finalWorkOk']} 完整需求={a['requirementOk']} "
              f"区间命中={a['bandOk']}（偏小{a['bandUnder']}/偏大{a['bandOver']}） "
              f"最终∧区间={a['finalWorkAndBand']} 费用={a['costSum']} "
              f"P50={a['p50S']}s P90={a['p90S']}s")
    if half_rows:
        a = summary["half"]
        print(f"half 任务={a['tasks']} 交付={a['delivered']} 区间命中={a['bandOk']} "
              f"偏小{a['bandUnder']}/偏大{a['bandOver']} 费用={a['costSum']}")
    print("\n=== 门槛判定（旧口径，保留） ===")
    for g in gates:
        print(f"  [{'达成' if g['达成'] else '未达成'}] {g['指标']}: 旧={g['旧版']} 新={g['新版']} "
              f"（门槛 {g['门槛']}）")

    print("\n=== 新口径（caliberV2：费用分模式 + 缺证据不通过 + tier 取冻结案例池） ===")
    for key in ("old", "new"):
        a = summary[key]
        print(f"{key:5s} 数字可拼装={a['digitalOkStrict']} 最终造型={a['finalWorkOkStrict']} "
              f"完整需求={a['requirementOkStrict']} 区间命中={a['bandOkStrict']} "
              f"最终∧区间={a['finalWorkAndBandStrict']} 证据齐备={a['evidenceRows']}/{a['tasks']}")
    for mode in ("fast", "fidelity"):
        cost = cost_compare[mode]
        elapsed = elapsed_compare[mode]
        label = "快速" if mode == "fast" else "高保真"
        print(f"  {label} 费用：旧={cost['oldCostSum']} 新={cost['newCostSum']} "
              f"比值={cost['ratio']} 门槛≤1.15 判定={'达成' if cost['verdict'] else '未达成'}"
              + (f"（{cost['note']}）" if cost.get("note") else ""))
        print(f"  {label} 耗时：P50 旧={elapsed['oldP50']}s 新={elapsed['newP50']}s "
              f"比值={elapsed['p50Ratio']}；P90 旧={elapsed['oldP90']}s 新={elapsed['newP90']}s "
              f"比值={elapsed['p90Ratio']}")
    for key in ("old", "new"):
        states = summary[key]["reviewStates"]
        detail = "，".join(f"{REVIEW_STATE_LABELS.get(s, s)}={states[s]}"
                           for s in REVIEW_STATE_ORDER if s in states)
        print(f"  {key:5s} 评审三态：{detail}")
    for key in ("old", "new"):
        tiers = caliber_v2["byTier"][key]
        print(f"  {key:5s} 分层：简单题 任务={tiers['简单']['tasks']} "
              f"最终∧区间={tiers['简单']['finalWorkAndBandStrict']}；"
              f"复杂题 任务={tiers['复杂']['tasks']} "
              f"最终∧区间={tiers['复杂']['finalWorkAndBandStrict']}")
    mode_cmp = caliber_v2["modeCompareV2"]
    mode_cmp_legacy = caliber_v2["modeCompareLegacy"]
    print(f"  §4.4 双模式可比较（三态口径）={mode_cmp['comparable']} 组 "
          f"{mode_cmp['comparableCases']}；"
          f"简单题 {mode_cmp['byTier']['简单']['comparable']} 组 / "
          f"复杂题 {mode_cmp['byTier']['复杂']['comparable']} 组")
    print(f"  §4.4 双模式可比较（旧 outcome 口径对照）={mode_cmp_legacy['comparable']} 组 "
          f"{mode_cmp_legacy['comparableCases']}")
    for g in gates_v2:
        print(f"  [{'达成' if g['达成'] else '未达成'}] {g['指标']}: 旧={g['旧版']} 新={g['新版']} "
              f"（门槛 {g['门槛']}）" + (f"（{g['备注']}）" if g.get("备注") else ""))

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        print(f"\n已写出：{args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
