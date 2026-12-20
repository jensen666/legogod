# -*- coding: utf-8 -*-
"""§4.1 规模对照重新判定：原目标 vs 半目标（机器闸门 + 评审证据，AI 代评与真人评审分列）。

需求 §4.1 原文：
  「选取 M16、M17、M18 三个主体，在候选版的快速、高保真模式下分别做同模式对照。
    每题只改变目标块数：铁塔 160/320、歌剧院 130/260、摩天轮 140/280。
    记录尺寸、体素数、实际块数、关键部位和四视图。每种模式至少两题的高目标作品
    实际使用更多零件，并能在不损失原有特征的前提下指出新增的可见细节。
    原目标的 6 个结果直接取自 §4.2 候选版，另跑 6 个半目标真实 E2E 任务。
    半目标任务不进入正式 40 题分母。」

本工具只做「测量与判定」，不改产品代码、不改题面、不改断言：

  * 规模事实：尺寸（体素包围盒）、体素数、实际块数（solution.steps 数量）、目标块数
    （各自冻结原文解析）、块数比 B/N、双边区间 0.70≤B/N≤1.30、用时、费用
    （取 run 记录 usage.listCost；未知就写未知，不按零计算）。
  * 交付物用 tools/shape_views.find_delivered_version 的**严格口径**取（model 与
    solution 必须来自同一个 run）；关联不上就如实记失败，不回退到宽松口径。
  * 逐题指标复用 tools/scale_round_report.collect（不另写一套口径）。
  * 特征检查逐项对比两侧 assertion.metrics.feature_checks；某侧没有证据就标
    「不可判定」，不按通过算。
  * 「能指出新增的可见细节」**只认评审证据**（AI 代评与真人评审分开记录、分开统计），
    只判「full 块数更多」不算。

用法：
    python -m tools.scale_size_effect \
        --full-round artifacts/e2e-20/20261218-scale-new \
        --half-round artifacts/e2e-20/20261218-scale-half \
        --outline-manifest artifacts/e2e-20/_probe_size/views/manifest.json \
        --ai-review artifacts/e2e-20/_probe_size/ai-review.json \
        --human-review artifacts/e2e-20/_probe_size/human-review.json \
        --json artifacts/e2e-20/_probe_size/size-effect.json \
        --md artifacts/e2e-20/_probe_size/size-effect.md
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_views as sv  # noqa: E402

SCHEMA = "scale-size-effect/1"
BAND_LO, BAND_HI = 0.70, 1.30
MODES = ("fast", "fidelity")
MODE_LABEL = {"fast": "快速", "fidelity": "高保真"}
SIDE_LABEL = {"full": "原目标", "half": "半目标"}

DENOMINATOR_NOTE = (
    "半目标 6 个任务（S16/S17/S18 × fast/fidelity）是 §4.1 的规模对照专用任务，"
    "不进入正式 40 题分母；本工具只做 §4.1 判定，不改写任何轮次的分母统计。"
)


# ================================================================ 基础工具
def _now_iso():
    import datetime
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def _abs(path):
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _rel(path):
    if not path:
        return None
    try:
        return os.path.relpath(os.path.abspath(path), ROOT).replace(os.sep, "/")
    except ValueError:
        return str(path).replace(os.sep, "/")


def _norm(path):
    """归一化路径用于「评审来源口径」比对。"""
    if not path:
        return None
    target = os.path.normpath(os.path.abspath(_abs(path)))
    try:
        target = os.path.relpath(target, ROOT)
    except ValueError:
        pass
    return os.path.normcase(target.replace(os.sep, "/"))


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    target = _abs(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
        fh.write("\n")


def _write_text(path, text):
    target = _abs(path)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _voxel_box(model):
    """模型的体素包围盒 (x, y, z) 与逐格体素数（口径同 tools/scale_outline._voxel_size）。"""
    xs, ys, zs = [], [], []
    count = 0
    for layer in (model or {}).get("layers") or []:
        y = layer.get("y")
        for z, row in enumerate(layer.get("rows") or []):
            for x, ch in enumerate(row):
                if ch != ".":
                    count += 1
                    xs.append(x)
                    ys.append(y)
                    zs.append(z)
    if not xs:
        return None, 0
    return [max(xs) - min(xs) + 1, max(ys) - min(ys) + 1, max(zs) - min(zs) + 1], count


def _frozen_desc(case):
    """冻结原文：M 案例取 M 组，S 案例取半目标组；取不到返回 None（不按题号推断）。"""
    try:
        from tools.e2e_cases_mode20 import find_m_case
        spec = find_m_case(case) or {}
        if spec.get("desc"):
            return spec["desc"], "tools/e2e_cases_mode20.find_m_case"
    except Exception:  # noqa: BLE001
        pass
    try:
        from tools.e2e_cases_scale import find_scale_case
        spec = find_scale_case(case) or {}
        if spec.get("desc"):
            return spec["desc"], "tools/e2e_cases_scale.find_scale_case"
    except Exception:  # noqa: BLE001
        pass
    return None, None


def _target_blocks(desc):
    """目标块数 N：按冻结原文解析（生产单源），解析不到返回 None。"""
    if not desc:
        return None
    try:
        from tools.e2e_cases_mode20 import parse_target_blocks
        return int(parse_target_blocks(desc))
    except Exception:  # noqa: BLE001
        return None


def _tier_of(case):
    """难度分层唯一来源：冻结 M 案例池的 tier。"""
    try:
        from tools.e2e_cases_mode20 import find_m_case
        return (find_m_case(case) or {}).get("tier")
    except Exception:  # noqa: BLE001
        return None


# ================================================================ 特征检查证据
def _norm_checks(checks):
    """统一 feature_checks 结构：{name, ok, errors:[...]}（errors 可能是 "" 或列表）。"""
    out = []
    for item in checks or []:
        if not isinstance(item, dict):
            continue
        errors = item.get("errors")
        if errors is None or errors == "":
            errors = []
        elif isinstance(errors, str):
            errors = [errors]
        elif not isinstance(errors, list):
            errors = [str(errors)]
        out.append({"name": str(item.get("name") or ""), "ok": bool(item.get("ok")),
                    "errors": [str(e) for e in errors]})
    return out


def _feature_evidence(round_dir, case, arm):
    """取该侧的特征检查证据。

    优先内联断言（`<CASE>/<arm>/<CASE>.json` 的 assertion.metrics.feature_checks）；
    内联断言被跳过时回落到同目录的离线补算结果（`assertion-eval.json`），并如实标注来源。
    两处都没有 → 「无特征检查证据」。
    """
    result = {"有证据": False, "来源": None, "检查项": [], "失败项": [],
              "内联断言跳过原因": None, "两处不一致": False,
              "说明": "无特征检查证据"}
    adir = os.path.join(_abs(round_dir), case, arm)
    inline = _load_json(os.path.join(adir, f"{case}.json"))
    eval_data = _load_json(os.path.join(adir, "assertion-eval.json"))

    inline_checks = []
    if isinstance(inline, dict):
        assertion = inline.get("assertion") or {}
        result["内联断言跳过原因"] = assertion.get("skipped")
        inline_checks = _norm_checks(((assertion.get("metrics") or {}).get("feature_checks")))
    eval_checks = []
    if isinstance(eval_data, dict):
        eval_checks = _norm_checks(((eval_data.get("metrics") or {}).get("feature_checks")))

    if inline_checks:
        result.update({"有证据": True, "来源": f"{case}/{arm}/{case}.json",
                       "检查项": inline_checks})
    elif eval_checks:
        result.update({"有证据": True, "来源": f"{case}/{arm}/assertion-eval.json",
                       "检查项": eval_checks,
                       "说明": "内联断言被跳过，特征检查取自同目录离线补算结果"})
    else:
        return result

    if inline_checks and eval_checks:
        key = lambda items: [(c["name"], c["ok"]) for c in items]  # noqa: E731
        result["两处不一致"] = key(inline_checks) != key(eval_checks)
    result["失败项"] = [c for c in result["检查项"] if not c["ok"]]
    return result


def _feature_gate(full_ev, half_ev):
    """featuresNotDegraded：原目标不得出现半目标没有的失败检查项（新增失败 = 退化）。"""
    full_failed = Counter(c["name"] for c in full_ev["检查项"] if not c["ok"])
    half_failed = Counter(c["name"] for c in half_ev["检查项"] if not c["ok"])
    evidence = {
        "原目标失败项": sorted(full_failed),
        "半目标失败项": sorted(half_failed),
        "原目标检查项来源": full_ev["来源"],
        "半目标检查项来源": half_ev["来源"],
    }
    if not full_ev["有证据"] or not half_ev["有证据"]:
        missing = []
        if not full_ev["有证据"]:
            missing.append("原目标")
        if not half_ev["有证据"]:
            missing.append("半目标")
        evidence["缺证据侧"] = missing
        return {"ok": None, "判定": "不可判定（无特征检查证据）", "证据": evidence}
    new_failures = sorted(name for name, count in full_failed.items() if count > half_failed.get(name, 0))
    evidence["原目标新增失败项"] = new_failures
    return {
        "ok": not new_failures,
        "判定": "通过（无新增失败项）" if not new_failures else "退化（出现半目标没有的失败项）",
        "证据": evidence,
    }


# ================================================================ 评审文件
def _load_review_file(path, label):
    """读评审文件。返回 (data, note)；缺文件/坏文件返回 (None, note)。"""
    if not path:
        return None, "未提供%s评审文件（缺证据）" % label
    target = _abs(path)
    if not os.path.isfile(target):
        return None, "%s评审文件不存在（缺证据）：%s" % (label, _rel(target))
    data = _load_json(target)
    if not isinstance(data, dict):
        return None, "%s评审文件不是合法 JSON 对象（缺证据）：%s" % (label, _rel(target))
    if not isinstance(data.get("reviews"), list):
        return None, "%s评审文件缺少 reviews 列表（缺证据）：%s" % (label, _rel(target))
    note = "已读取%s评审文件：%s" % (label, _rel(target))
    if data.get("reviewer"):
        note += "；评审者标注：%s" % data.get("reviewer")
    if data.get("note"):
        note += "；备注：%s" % data.get("note")
    return data, note


def _match_reviews(review_data, manifest, pairs_by_id, label):
    """把评审条目按 pairId 对齐到 manifest 的 pair 上，并核对评审口径。

    返回 (entries, notes)：
      entries: {pairId: 评审条目}（口径不符的条目不进来）
      notes:   如实记录的口径说明 / 忽略原因
    """
    notes = []
    if review_data is None:
        return {}, notes
    sheet = review_data.get("reviewSheet")
    manifest_sheet = (manifest.get("paths") or {}).get("reviewSheet")
    if sheet and manifest_sheet and _norm(sheet) != _norm(manifest_sheet):
        notes.append("口径不匹配：%s评审来自 %s，本次对照材料来自 %s；该来源整体不计入"
                     % (label, sheet, manifest_sheet))
        return {}, notes
    if not sheet:
        notes.append("%s评审文件未标注来源评审表，无法核对口径，仅按 pairId 对齐" % label)
    entries = {}
    for item in review_data.get("reviews") or []:
        if not isinstance(item, dict):
            continue
        pair_id = item.get("pairId")
        pair = pairs_by_id.get(pair_id)
        if pair is None:
            notes.append("%s评审条目 %s 不在本次对照清单内，已忽略" % (label, pair_id))
            continue
        case, mode = item.get("case"), item.get("mode")
        if ((case and str(case) != str(pair.get("case"))) or
                (mode and str(mode) != str(pair.get("mode")))):
            notes.append("%s评审条目 %s 的题号/模式与本次对照不一致（%s/%s vs %s/%s），已忽略"
                         % (label, pair_id, case, mode, pair.get("case"), pair.get("mode")))
            continue
        entries[pair_id] = item
    return entries, notes


def _review_evidence(entry, pair, source_label):
    """单个 pair 的评审证据：把 left/right 还原成 full/half，并判断能否指出新增可见细节。"""
    side_of = {"left": pair.get("leftSide"), "right": pair.get("rightSide")}
    out = {"来源": source_label, "状态": "待评审", "winner": None, "揭晓胜方": None,
           "理由": None, "detailDiff": [], "能指出新增可见细节": False, "判定": ""}
    if entry is None:
        out["判定"] = "缺证据（该来源未评审），不计入通过"
        return out
    winner = str(entry.get("winner") or "").strip().lower()
    reason = str(entry.get("reason") or "").strip()
    detail = entry.get("detailDiff") or []
    out["理由"] = reason or None
    out["detailDiff"] = detail
    if winner not in ("left", "right", "tie"):
        out["状态"] = "未答"
        out["判定"] = "评审未给出有效判定（left/right/tie），不计入通过"
        return out
    out["状态"] = "已评审"
    out["winner"] = winner
    side = "tie" if winner == "tie" else side_of.get(winner)
    out["揭晓胜方"] = side
    if side != "full":
        out["判定"] = "胜方不是原目标（full），不算高目标新增可见细节"
        return out
    if not reason:
        out["判定"] = "胜方是原目标，但理由为空，无法指出新增可见细节"
        return out
    if not (reason or detail):
        out["判定"] = "胜方是原目标，但没有可指出的可见证据"
        return out
    out["能指出新增可见细节"] = True
    out["判定"] = "胜方是原目标，且给出可见理由，可指出新增可见细节"
    return out


# ================================================================ 单侧事实
def _side_facts(round_dir, case, arm, row, desc, desc_source):
    """一侧（某个 case/arm）的规模事实与交付证据。"""
    facts = {
        "case": case, "mode": arm,
        "交付": None, "严格关联": None, "关联原因": None,
        "runId": None, "revision": None,
        "modelPath": None, "solutionPath": None,
        "尺寸": None, "体素数": None, "体素数来源": None,
        "实际块数": None, "目标块数": None, "目标块数来源": None,
        "块数比 B/N": None, "命中双边区间": None, "命中状态": None,
        "用时S": None, "费用": None, "费用已知": None,
        "关键部位": [], "四视图": {}, "成品拼图": None,
        "特征检查": _feature_evidence(round_dir, case, arm),
        "轮次逐题指标": None,
    }
    if desc:
        facts["目标块数"] = _target_blocks(desc)
        facts["目标块数来源"] = desc_source or "冻结原文解析"
    if row:
        facts["轮次逐题指标"] = {k: row.get(k) for k in
                                 ("case", "arm", "taskOk", "assertOk", "target", "bricks",
                                  "ratio", "band", "elapsedS", "cost", "costKnown",
                                  "outcome", "assertionErrors")}

    case_json = _load_json(os.path.join(_abs(round_dir), case, arm, f"{case}.json")) or {}
    usage = (case_json.get("runRecord") or {}).get("usage") or {}
    facts["用时S"] = (row or {}).get("elapsedS") or case_json.get("elapsedFinal") or case_json.get("elapsedS")
    cost = (row or {}).get("cost")
    if cost is None:
        cost = usage.get("listCost")
    facts["费用"] = cost
    facts["费用已知"] = bool(cost is not None and (row or {}).get("costKnown") is not False)

    delivered = sv.find_delivered_version(_abs(round_dir), case, arm)
    facts["交付"] = bool(delivered.delivered)
    facts["严格关联"] = bool(delivered.delivered)
    facts["关联原因"] = delivered.reason or None
    if delivered.delivered:
        facts["runId"] = delivered.run_id
        facts["revision"] = delivered.revision
        facts["modelPath"] = _rel(delivered.model_path)
        facts["solutionPath"] = _rel(delivered.solution_path)
        model = _load_json(delivered.model_path) or {}
        solution = _load_json(delivered.solution_path) or {}
        box, count = _voxel_box(model)
        facts["尺寸"] = box
        if model.get("totalVoxels") is not None:
            facts["体素数"] = model.get("totalVoxels")
            facts["体素数来源"] = "model.totalVoxels"
        else:
            facts["体素数"] = count
            facts["体素数来源"] = "模型体素逐格统计"
        steps = solution.get("steps") or []
        facts["实际块数"] = len(steps)
        facts["关键部位"] = [
            {"id": part.get("id"), "名称": part.get("name"), "角色": part.get("role"),
             "required": part.get("required"), "体素": part.get("voxels"),
             "来源要求": part.get("source")}
            for part in (model.get("parts") or []) if isinstance(part, dict)
        ]
    ratio = None
    if facts["实际块数"] is not None and facts["目标块数"]:
        ratio = round(facts["实际块数"] / float(facts["目标块数"]), 4)
    facts["块数比 B/N"] = ratio
    if ratio is not None:
        facts["命中双边区间"] = bool(BAND_LO <= ratio <= BAND_HI)
        facts["命中状态"] = ("hit" if facts["命中双边区间"]
                             else ("under" if ratio < BAND_LO else "over"))
    row_bricks = (row or {}).get("bricks")
    facts["块数与轮次指标差异"] = (
        None if (row_bricks is None or facts["实际块数"] is None) else facts["实际块数"] - row_bricks)
    return facts


def _attach_views(facts, side_entry, views_dir):
    """把 manifest 里的成品四视图与轮廓图路径挂到该侧（解析成仓库相对路径）。"""
    if not side_entry:
        return
    facts["成品拼图"] = _rel(os.path.join(views_dir, side_entry.get("image") or ""))
    views = {}
    for name, rel in (side_entry.get("views") or {}).items():
        views[name] = _rel(os.path.join(views_dir, rel))
    facts["四视图"] = views


# ================================================================ 逐题记录
def _build_record(full_case, half_case, mode, pair, full_facts, half_facts,
                  ai_entry, human_entry):
    """一组对照（M/S 同题同模式）的一条记录。"""
    gates = {}
    both = bool(full_facts["交付"] and half_facts["交付"])
    gates["bothDelivered"] = {
        "ok": both,
        "证据": {"原目标": {"交付": full_facts["交付"], "runId": full_facts["runId"],
                            "revision": full_facts["revision"],
                            "关联原因": full_facts["关联原因"]},
                 "半目标": {"交付": half_facts["交付"], "runId": half_facts["runId"],
                            "revision": half_facts["revision"],
                            "关联原因": half_facts["关联原因"]}},
    }
    fb, hb = full_facts["实际块数"], half_facts["实际块数"]
    if fb is None or hb is None:
        gates["moreParts"] = {"ok": None, "判定": "不可判定", "差值": None, "倍数": None,
                              "证据": "两侧实际块数不全（缺证据）"}
    else:
        diff = fb - hb
        gates["moreParts"] = {
            "ok": bool(diff > 0), "差值": diff,
            "倍数": (round(fb / float(hb), 3) if hb else None),
            "证据": "原目标 %s 块 vs 半目标 %s 块" % (fb, hb),
        }
    gates["bandOk"] = {
        "ok": bool(full_facts["命中双边区间"] is True and half_facts["命中双边区间"] is True),
        "证据": {"原目标": {"块数比 B/N": full_facts["块数比 B/N"],
                            "命中": full_facts["命中双边区间"],
                            "状态": full_facts["命中状态"]},
                 "半目标": {"块数比 B/N": half_facts["块数比 B/N"],
                            "命中": half_facts["命中双边区间"],
                            "状态": half_facts["命中状态"]}},
    }
    gates["featuresNotDegraded"] = _feature_gate(full_facts["特征检查"], half_facts["特征检查"])

    machine_ok = all(gate.get("ok") is True for gate in gates.values())

    if pair:
        ai_ev = _review_evidence(ai_entry, pair, "AI 代评")
        human_ev = _review_evidence(human_entry, pair, "真人评审")
    else:
        ai_ev = {"来源": "AI 代评", "状态": "待评审", "判定": "无对照材料，缺证据，不计入通过",
                 "能指出新增可见细节": False}
        human_ev = {"来源": "真人评审", "状态": "待评审", "判定": "无对照材料，缺证据，不计入通过",
                    "能指出新增可见细节": False}

    ai_ok = ai_ev.get("能指出新增可见细节") is True
    human_ok = human_ev.get("能指出新增可见细节") is True
    combined_ok = bool(machine_ok and (ai_ok or human_ok))
    return {
        "对照": "%s vs %s / %s" % (full_case, half_case, mode),
        "case": full_case, "halfCase": half_case, "mode": mode,
        "模式": MODE_LABEL.get(mode, mode),
        "tier": _tier_of(full_case),
        "pairId": (pair or {}).get("pairId"),
        "有对照材料": bool(pair),
        "sides": {"full": full_facts, "half": half_facts},
        "gates": gates,
        "机器闸门全部通过": machine_ok,
        "reviewEvidence": {"ai": ai_ev, "human": human_ev},
        "通过判定": {
            "机器闸门全部通过": machine_ok,
            "AI代评能指出full新增可见细节": ai_ok,
            "真人评审能指出full新增可见细节": human_ok,
            "合并视图通过": combined_ok,
            "结论": ("机器闸门全通过且至少一个评审来源指出原目标的新增可见细节"
                     if combined_ok else
                     ("机器闸门未全通过" if not machine_ok else "机器闸门通过但没有评审证据指出新增可见细节")),
        },
    }


def _group(records, mode):
    sub = [r for r in records if r["mode"] == mode]
    machine = [r for r in sub if r["机器闸门全部通过"]]
    ai_hit = [r for r in machine if r["通过判定"]["AI代评能指出full新增可见细节"]]
    human_hit = [r for r in machine if r["通过判定"]["真人评审能指出full新增可见细节"]]
    combined = [r for r in machine
                if (r["通过判定"]["AI代评能指出full新增可见细节"]
                    or r["通过判定"]["真人评审能指出full新增可见细节"])]
    return {
        "记录数": len(sub),
        "有对照材料": len([r for r in sub if r["有对照材料"]]),
        "机器闸门全通过": len(machine),
        "AI代评命中": len(ai_hit),
        "真人评审命中": len(human_hit),
        "合并视图命中": len(combined),
        "合并视图命中题号": [r["对照"] for r in combined],
        "机器闸门通过题号": [r["对照"] for r in machine],
    }


# ================================================================ 主流程
def build(full_round, half_round, manifest_path, ai_review_path, human_review_path):
    """跑完 §4.1 的全部测量与判定，返回结果字典。"""
    manifest = _load_json(_abs(manifest_path))
    if not isinstance(manifest, dict):
        raise SystemExit("无法读取 outline manifest：%s" % manifest_path)
    pairing = manifest.get("pairing")
    if pairing != "size":
        raise SystemExit("outline manifest 的 pairing=%r 不是 size，左右↔版本映射口径不符，"
                         "请用 tools/scale_outline --pairing size 生成的 manifest" % pairing)
    pairs = manifest.get("pairs") or []
    pairs_by_id = {p.get("pairId"): p for p in pairs if isinstance(p, dict)}
    views_dir = os.path.dirname(os.path.abspath(_abs(manifest_path)))

    from tools.scale_round_report import collect
    full_rows = {(r["case"], r["arm"]): r for r in collect(_abs(full_round))}
    half_rows = {(r["case"], r["arm"]): r for r in collect(_abs(half_round))}

    ai_data, ai_note = _load_review_file(ai_review_path, "AI 代评")
    human_data, human_note = _load_review_file(human_review_path, "真人评审")
    ai_entries, ai_notes = _match_reviews(ai_data, manifest, pairs_by_id, "AI 代评")
    human_entries, human_notes = _match_reviews(human_data, manifest, pairs_by_id, "真人评审")

    try:
        from tools.e2e_cases_scale import SCALE_PAIRS
    except Exception:  # noqa: BLE001
        SCALE_PAIRS = (("M16", "S16", 160), ("M17", "S17", 130), ("M18", "S18", 140))

    records = []
    for full_case, half_case, _half_target in SCALE_PAIRS:
        for mode in MODES:
            pair = None
            for item in pairs:
                if (item.get("case") == full_case and item.get("mode") == mode):
                    pair = item
                    break
            full_desc, full_src = _frozen_desc(full_case)
            half_desc, half_src = _frozen_desc(half_case)
            full_facts = _side_facts(_abs(full_round), full_case, mode,
                                     full_rows.get((full_case, mode)), full_desc, full_src)
            half_facts = _side_facts(_abs(half_round), half_case, mode,
                                     half_rows.get((half_case, mode)), half_desc, half_src)
            if pair:
                # manifest 的 left/right 顺序由匿名随机决定，需按 leftSide/rightSide 对齐。
                left_is_full = pair.get("leftSide") == "full"
                _attach_views(full_facts, pair.get("left") if left_is_full else pair.get("right"),
                              views_dir)
                _attach_views(half_facts, pair.get("right") if left_is_full else pair.get("left"),
                              views_dir)
                if pair.get("outlineEqual"):
                    outline = _rel(os.path.join(views_dir, pair["outlineEqual"]))
                    full_facts["等尺寸轮廓对照"] = outline
                    half_facts["等尺寸轮廓对照"] = outline
                if pair.get("outlineOverlay"):
                    overlay = _rel(os.path.join(views_dir, pair["outlineOverlay"]))
                    full_facts["叠加轮廓对照"] = overlay
                    half_facts["叠加轮廓对照"] = overlay
            records.append(_build_record(
                full_case, half_case, mode, pair, full_facts, half_facts,
                ai_entries.get((pair or {}).get("pairId")),
                human_entries.get((pair or {}).get("pairId"))))

    groups = {mode: _group(records, mode) for mode in MODES}
    ai_answered = len([r for r in records if r["reviewEvidence"]["ai"]["状态"] == "已评审"])
    human_answered = len([r for r in records if r["reviewEvidence"]["human"]["状态"] == "已评审"])
    # 有证据：评审文件与本次对照材料同口径且至少一条条目对上了；
    # 可用：有该来源的有效判定（已答 > 0）。缺有效判定一律不计入通过。
    ai_available = bool(ai_entries)
    human_available = bool(human_entries)
    ai_usable = ai_answered > 0
    human_usable = human_answered > 0

    def _threshold(key, available):
        """某来源是否满足「每种模式至少两题」；来源缺有效判定时返回 None（不可判定）。"""
        if not available:
            return None
        return bool(groups["fast"][key] >= 2 and groups["fidelity"][key] >= 2)

    per_source = {
        "AI代评": {
            "来源": _rel(_abs(ai_review_path)) if ai_review_path else None,
            "有证据": ai_available,
            "已答数": ai_answered,
            "每种模式至少两题": _threshold("AI代评命中", ai_usable),
            "命中数": {"fast": groups["fast"]["AI代评命中"],
                       "fidelity": groups["fidelity"]["AI代评命中"]},
        },
        "真人评审": {
            "来源": _rel(_abs(human_review_path)) if human_review_path else None,
            "有证据": human_available,
            "已答数": human_answered,
            "每种模式至少两题": _threshold("真人评审命中", human_usable),
            "命中数": {"fast": groups["fast"]["真人评审命中"],
                       "fidelity": groups["fidelity"]["真人评审命中"]},
        },
        "合并视图": {
            "来源": "AI 代评与真人评审中任一来源",
            "有证据": bool(ai_available or human_available),
            "已答数": ai_answered + human_answered,
            "每种模式至少两题": _threshold("合并视图命中", bool(ai_usable or human_usable)),
            "命中数": {"fast": groups["fast"]["合并视图命中"],
                       "fidelity": groups["fidelity"]["合并视图命中"]},
        },
    }
    combined_ok = per_source["合并视图"]["每种模式至少两题"]
    ai_ok = per_source["AI代评"]["每种模式至少两题"]
    human_ok = per_source["真人评审"]["每种模式至少两题"]

    if combined_ok is None:
        conclusion = ("缺证据：没有可用的评审来源（AI 代评与真人评审均未提供有效判定），不得判定达标")
    elif combined_ok and not human_usable:
        conclusion = ("AI 代评口径下达成，真人评审待补"
                      "（快速 %s/2、高保真 %s/2；真人基线缺证据，不作达标依据）"
                      % (groups["fast"]["合并视图命中"], groups["fidelity"]["合并视图命中"]))
    elif combined_ok and human_ok:
        conclusion = ("达成：AI 代评与真人评审两套基线均满足每种模式至少两题"
                      "（快速 %s/2、高保真 %s/2）"
                      % (groups["fast"]["合并视图命中"], groups["fidelity"]["合并视图命中"]))
    elif combined_ok:
        conclusion = ("合并视图口径下达成，但真人评审基线未达标"
                      "（快速 %s/2、高保真 %s/2）"
                      % (groups["fast"]["合并视图命中"], groups["fidelity"]["合并视图命中"]))
    else:
        conclusion = ("未达成：合并视图口径下快速 %s/2、高保真 %s/2（门槛为每种模式至少两题）"
                      % (groups["fast"]["合并视图命中"], groups["fidelity"]["合并视图命中"]))

    return {
        "schemaVersion": SCHEMA,
        "generatedAt": _now_iso(),
        "requirement": "§4.1 先证明额外零件有用（原目标 vs 半目标，同题同模式）",
        "inputs": {
            "fullRound": _rel(_abs(full_round)),
            "halfRound": _rel(_abs(half_round)),
            "outlineManifest": _rel(_abs(manifest_path)),
            "aiReview": _rel(_abs(ai_review_path)) if ai_review_path else None,
            "humanReview": _rel(_abs(human_review_path)) if human_review_path else None,
            "manifestPairing": pairing,
        },
        "denominatorNote": DENOMINATOR_NOTE,
        "baselineNote": ("AI 代评与真人评审是不同基线，不可互相替代；"
                         "两侧缺证据一律不计入通过。"),
        "reviewProvenance": {"ai": [ai_note] + ai_notes, "human": [human_note] + human_notes},
        "records": records,
        "groups": groups,
        "verdict": {
            "门槛": "每种模式至少两题（机器闸门全通过 且 至少一个评审来源指出原目标的新增可见细节）",
            "每种模式至少两题": combined_ok,
            "按来源": per_source,
            "门槛结论": conclusion,
        },
    }


# ================================================================ Markdown 报告
def _fmt(value, unknown="未知"):
    if value is None:
        return unknown
    if isinstance(value, bool):
        return "是" if value else "否"
    return str(value)


def _side_table(facts):
    lines = ["| 项目 | 原目标 | 半目标 |", "|---|---|---|"]
    lines.append("| 交付（严格同 run 关联） | %s | %s |" %
                 (_fmt(facts["full"]["交付"]), _fmt(facts["half"]["交付"])))
    lines.append("| runId / revision | %s / %s | %s / %s |" %
                 (_fmt(facts["full"]["runId"]), _fmt(facts["full"]["revision"]),
                  _fmt(facts["half"]["runId"]), _fmt(facts["half"]["revision"])))
    lines.append("| 尺寸（体素包围盒 x/y/z） | %s | %s |" %
                 (_fmt(facts["full"]["尺寸"]), _fmt(facts["half"]["尺寸"])))
    lines.append("| 体素数 | %s | %s |" %
                 (_fmt(facts["full"]["体素数"]), _fmt(facts["half"]["体素数"])))
    lines.append("| 实际块数 | %s | %s |" %
                 (_fmt(facts["full"]["实际块数"]), _fmt(facts["half"]["实际块数"])))
    lines.append("| 目标块数 | %s | %s |" %
                 (_fmt(facts["full"]["目标块数"]), _fmt(facts["half"]["目标块数"])))
    lines.append("| 块数比 B/N | %s | %s |" %
                 (_fmt(facts["full"]["块数比 B/N"]), _fmt(facts["half"]["块数比 B/N"])))
    lines.append("| 命中双边区间 0.70≤B/N≤1.30 | %s | %s |" %
                 (_fmt(facts["full"]["命中双边区间"]), _fmt(facts["half"]["命中双边区间"])))
    lines.append("| 命中状态 | %s | %s |" %
                 (_fmt(facts["full"]["命中状态"]), _fmt(facts["half"]["命中状态"])))
    lines.append("| 用时（秒） | %s | %s |" %
                 (_fmt(facts["full"]["用时S"]), _fmt(facts["half"]["用时S"])))
    lines.append("| 费用（run usage.listCost） | %s | %s |" %
                 (_fmt(facts["full"]["费用"]), _fmt(facts["half"]["费用"])))
    return lines


def _parts_table(facts):
    lines = ["| 部位 id | 名称 | 角色 | 体素 |", "|---|---|---|---|"]
    for part in facts["关键部位"]:
        lines.append("| %s | %s | %s | %s |" % (_fmt(part.get("id")), _fmt(part.get("名称")),
                                                _fmt(part.get("角色")), _fmt(part.get("体素"))))
    if len(lines) == 2:
        lines.append("| - | 无部位清单证据 | - | - |")
    return lines


def _check_table(facts):
    lines = ["| 检查项 | 原目标 | 半目标 |", "|---|---|---|"]
    full = {c["name"]: c for c in facts["full"]["特征检查"]["检查项"]}
    half = {c["name"]: c for c in facts["half"]["特征检查"]["检查项"]}
    for name in sorted(set(full) | set(half)):
        lines.append("| %s | %s | %s |" % (
            name,
            "通过" if full.get(name, {}).get("ok") else ("失败" if name in full else "无证据"),
            "通过" if half.get(name, {}).get("ok") else ("失败" if name in half else "无证据")))
    if len(lines) == 2:
        lines.append("| - | 无特征检查证据 | 无特征检查证据 |")
    return lines


def render_md(result):
    lines = ["# §4.1 规模对照判定（原目标 vs 半目标）", "",
             "> 生成时间：%s" % result["generatedAt"],
             "> 原目标轮次：%s" % result["inputs"]["fullRound"],
             "> 半目标轮次：%s" % result["inputs"]["halfRound"],
             "> 对照材料：%s" % result["inputs"]["outlineManifest"],
             "> AI 代评评审：%s" % _fmt(result["inputs"]["aiReview"], "未提供"),
             "> 真人评审：%s" % _fmt(result["inputs"]["humanReview"], "未提供"), "",
             "**分母声明**：%s" % result["denominatorNote"], "",
             "**基线声明**：%s" % result["baselineNote"], ""]

    verdict = result["verdict"]
    lines += ["## 一、结论", "",
              "| 口径 | 来源 | 快速 | 高保真 | 每种模式至少两题 |",
              "|---|---|---|---|---|"]
    for key, item in verdict["按来源"].items():
        lines.append("| %s | %s | %s/2 | %s/2 | %s |" % (
            key, item["来源"] or "-", item["命中数"]["fast"], item["命中数"]["fidelity"],
            "缺证据" if item["每种模式至少两题"] is None else _fmt(item["每种模式至少两题"])))
    lines += ["", "**门槛结论**：%s" % verdict["门槛结论"], "",
              "**门槛定义**：%s" % verdict["门槛"], ""]

    lines += ["## 二、逐题明细", ""]
    for record in result["records"]:
        facts = record["sides"]
        lines += ["### %s（pairId：%s）" % (record["对照"], _fmt(record["pairId"], "无对照材料")), ""]
        lines += _side_table(facts) + [""]
        lines += ["**机器闸门**", "", "| 闸门 | 结论 | 证据 |", "|---|---|---|"]
        for name, gate in record["gates"].items():
            evidence = gate.get("证据")
            if isinstance(evidence, dict):
                text = "；".join("%s=%s" % (k, v) for k, v in evidence.items()
                                 if not isinstance(v, (dict, list)))
                detail = "；".join(
                    "%s：%s" % (k, ("，".join(str(x) for x in v) if isinstance(v, list)
                                   else json.dumps(v, ensure_ascii=False)))
                    for k, v in evidence.items() if isinstance(v, (dict, list)))
                text = (text + "；" + detail) if text else detail
            else:
                text = str(evidence)
            lines.append("| %s | %s | %s |" % (name, _fmt(gate.get("ok"), gate.get("判定", "不可判定")),
                                              text))
        lines += ["", "**特征检查逐项对比**", ""] + _check_table(facts) + [""]
        lines += ["**关键部位清单**", ""]
        lines += ["原目标：", ""] + _parts_table(facts["full"]) + [""]
        lines += ["半目标：", ""] + _parts_table(facts["half"]) + [""]
        lines += ["**四视图与成品图**", "",
                  "| 侧 | 成品拼图 | 正视图 | 侧视图 | 顶视图 | 等轴图 | 等尺寸轮廓 | 叠加轮廓 |",
                  "|---|---|---|---|---|---|---|---|"]
        for key, label in (("full", "原目标"), ("half", "半目标")):
            views = facts[key]["四视图"]
            lines.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
                label, facts[key].get("成品拼图") or "-",
                views.get("front", "-"), views.get("side", "-"),
                views.get("top", "-"), views.get("iso", "-"),
                facts[key].get("等尺寸轮廓对照", "-"), facts[key].get("叠加轮廓对照", "-")))
        lines += [""]
        lines += ["**可见细节证据（AI 代评与真人评审分开记录）**", "",
                  "| 来源 | 状态 | 原始判定 | 揭晓胜方 | 理由 | 能否指出原目标新增可见细节 |",
                  "|---|---|---|---|---|---|"]
        for key, label in (("ai", "AI 代评"), ("human", "真人评审")):
            ev = record["reviewEvidence"][key]
            lines.append("| %s | %s | %s | %s | %s | %s |" % (
                label, ev.get("状态"), _fmt(ev.get("winner"), "-"),
                _fmt(ev.get("揭晓胜方"), "-"), _fmt(ev.get("理由"), "-"),
                _fmt(ev.get("能指出新增可见细节"), ev.get("判定", "-"))))
        lines += ["", "**本题判定**：%s" % record["通过判定"]["结论"], ""]

    lines += ["## 三、证据来源说明", ""]
    for label in ("ai", "human"):
        lines.append("- %s：%s" % ("AI 代评" if label == "ai" else "真人评审",
                                   "；".join(result["reviewProvenance"][label]) or "无"))
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="§4.1 规模对照判定（机器闸门 + AI/真人评审分列）")
    ap.add_argument("--full-round", required=True, help="原目标轮次目录（§4.2 候选版）")
    ap.add_argument("--half-round", required=True, help="半目标轮次目录（6 个半目标任务）")
    ap.add_argument("--outline-manifest", required=True,
                    help="tools/scale_outline --pairing size 生成的 views/manifest.json")
    ap.add_argument("--ai-review", default=None, help="AI 代评结果 JSON（可选）")
    ap.add_argument("--human-review", default=None, help="真人评审结果 JSON（可选）")
    ap.add_argument("--json", default=None, help="输出 JSON 路径")
    ap.add_argument("--md", default=None, help="输出 Markdown 路径")
    args = ap.parse_args(argv)

    result = build(args.full_round, args.half_round, args.outline_manifest,
                    args.ai_review, args.human_review)
    if args.json:
        _write_json(args.json, result)
    if args.md:
        _write_text(args.md, render_md(result))

    groups = result["groups"]
    print("§4.1 规模对照判定：%s 组记录" % len(result["records"]))
    for mode in MODES:
        group = groups[mode]
        print("  %-8s 记录 %s：机器闸门全通过 %s ｜ AI 代评命中 %s ｜ 真人评审命中 %s ｜ 合并视图命中 %s"
              % (MODE_LABEL[mode], group["记录数"], group["机器闸门全通过"],
                 group["AI代评命中"], group["真人评审命中"], group["合并视图命中"]))
    print("  每种模式至少两题：%s" % _fmt(result["verdict"]["每种模式至少两题"]))
    print("  门槛结论：%s" % result["verdict"]["门槛结论"])
    print("  %s" % result["denominatorNote"])
    if args.json:
        print("已写出 JSON：%s" % _rel(_abs(args.json)))
    if args.md:
        print("已写出 Markdown：%s" % _rel(_abs(args.md)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
