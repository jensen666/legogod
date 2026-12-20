# -*- coding: utf-8 -*-
"""§4.3 / §4.4 评审揭晓与分基线统计：AI 代评与真人评审分开记录、分开统计。

需求 §4.3 原文：
  「评审时先隐藏版本、目标块数、实际块数和机器评分，依据原文造型要求记录左胜、右胜或持平，
    并指出可见理由。揭晓后逐项复核退化和单侧未交付。AI 代评与真人评审分开记录，
    不把不同评审方式的胜率当成同一基线。」

本工具只做「揭晓与统计」：
  * 从 tools/scale_outline 生成的 views/manifest.json 读左右↔版本映射（left.side / right.side），
    揭晓每一对的左、右分别是谁；
  * AI 代评与真人评审**分别统计、分别输出两套基线**，不合并成同一个胜率；
    任一来源缺失 → 该来源标「缺证据」，其胜率不作为达标依据；
  * 门槛判定默认用 AI 代评基线（用户验收表：「新版视觉胜率（现有 AI 代评）≥65%」），
    真人基线单列为参考，并注明真人未做时不算达标；
  * 逐题明细、分模式（fast/fidelity）、分难度（简单/复杂）统计。

用法：
    # §4.3 新旧版本对照
    python -m tools.scale_review_split \
        --manifest artifacts/e2e-20/_probe_version/views/manifest.json \
        --ai-review artifacts/e2e-20/_probe_version/ai-review.json \
        --human-review artifacts/e2e-20/_probe_version/human-review.json \
        --focus-side new --gate-min 0.65 \
        --json artifacts/e2e-20/_probe_version/review-split.json \
        --md artifacts/e2e-20/_probe_version/review-split.md

    # §4.1 规模对照（pairing=size，焦点侧是 full）
    python -m tools.scale_review_split --manifest <size 配对的 manifest> --focus-side full
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SCHEMA = "scale-review-split/1"
DEFAULT_GATE_MIN = 0.65
DEFAULT_FOCUS = {"version": "new", "size": "full", "mode": "fidelity"}
SIDE_LABEL = {"new": "新版", "old": "旧版", "full": "原目标", "half": "半目标",
              "fast": "快速", "fidelity": "高保真"}
BASELINE_SEPARATION_NOTE = (
    "AI 代评与真人评审是不同基线，不可互相替代：两者的胜率分别统计、分别列出，"
    "不得合成同一个胜率基线；任一来源缺失即标「缺证据」，其胜率不作为达标依据。"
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


def _tier_of(pair):
    """难度分层：优先 manifest pair 自带 tier，否则取冻结 M 案例池的 tier。"""
    tier = pair.get("tier")
    if tier:
        return tier
    case = pair.get("case")
    try:
        from tools.e2e_cases_mode20 import find_m_case
        return (find_m_case(case) or {}).get("tier")
    except Exception:  # noqa: BLE001
        return None


def _short(text, limit=48):
    text = str(text or "").replace("|", "｜").replace("\n", " ").strip()
    if len(text) > limit:
        return text[:limit] + "…"
    return text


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
    """把评审条目按 pairId 对齐到 manifest 的 pair，并核对评审口径。

    返回 (entries, notes)：entries = {pairId: 条目}；notes 记录口径说明与忽略原因。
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


def _sides_of(pair):
    """取一对的左右归属。

    两类配对的 manifest 字段不同：
      * 版本/规模配对（pairing=version|size）：`leftSide` / `rightSide` 是版本语义
        （new/old、full/half）；
      * 模式配对（pairing=mode）：左右是**模式**语义，用 `leftMode` / `rightMode`
        （或 left.mode / right.mode），没有 leftSide/rightSide。
    旧实现只认 leftSide/rightSide，导致模式配对的「胜方」恒为 None，
    把所有非平局对误记成负场——§4.4 的判定会完全失真。
    """
    left = pair.get("leftSide")
    right = pair.get("rightSide")
    if left or right:
        return left, right
    left_mode = pair.get("leftMode") or (pair.get("left") or {}).get("mode")
    right_mode = pair.get("rightMode") or (pair.get("right") or {}).get("mode")
    return left_mode, right_mode


def _judge(entry, pair):
    """把一条评审结果还原成「胜方版本」。返回 (状态, 原始判定, 胜方版本, 理由, detailDiff)。"""
    if entry is None:
        return "待评审", None, None, None, []
    winner = str(entry.get("winner") or "").strip().lower()
    reason = str(entry.get("reason") or "").strip() or None
    detail = entry.get("detailDiff") or []
    if winner not in ("left", "right", "tie"):
        return "未答", None, None, reason, detail
    if winner == "tie":
        return "已评审", winner, "tie", reason, detail
    left_side, right_side = _sides_of(pair)
    side = left_side if winner == "left" else right_side
    if not side:
        # 左右归属取不到：不能当成负场（会把胜负记反），按未答处理并如实披露
        return "未答", winner, None, reason, detail
    return "已评审", winner, side, reason, detail


# ================================================================ 基线统计
def _baseline(entries, pairs, focus_side, label, source_path, review_data=None):
    """统计一个评审来源的基线（焦点侧胜/负/平/未答 + 两种胜率口径）。"""
    wins = losses = ties = unanswered = 0
    rows = []
    for pair in pairs:
        pair_id = pair.get("pairId")
        status, winner, side, reason, detail = _judge(entries.get(pair_id), pair)
        other = None
        if side and side != "tie":
            left_side, right_side = _sides_of(pair)
            other = right_side if side == left_side else left_side
        if status == "已评审":
            if side == "tie":
                ties += 1
            elif side == focus_side:
                wins += 1
            else:
                losses += 1
        else:
            unanswered += 1
        left_side, right_side = _sides_of(pair)
        rows.append({
            "pairId": pair_id, "case": pair.get("case"), "mode": pair.get("mode"),
            "tier": _tier_of(pair),
            "左": left_side, "右": right_side,
            "状态": status, "判定": winner, "胜方版本": side, "理由": reason,
            "detailDiff": detail,
            "焦点侧": focus_side, "焦点侧结果": ("胜" if side == focus_side else
                                              ("平" if side == "tie" else
                                               ("负" if side else "未答"))),
            "对手版本": other,
        })
    answered = wins + losses + ties
    win_rate = round(wins / float(answered), 4) if answered else None
    win_rate_no_tie = round(wins / float(wins + losses), 4) if (wins + losses) else None
    return {
        "来源": label,
        "文件": _rel(_abs(source_path)) if source_path else None,
        "评审者": (review_data or {}).get("reviewer"),
        "备注": (review_data or {}).get("note"),
        "有证据": bool(entries),
        "有有效判定": answered > 0,
        "焦点侧": focus_side,
        "对照对数": len(pairs),
        "已答": answered,
        "未答": unanswered,
        "焦点侧胜场": wins,
        "焦点侧负场": losses,
        "平局": ties,
        "胜率_平局计入分母": win_rate,
        "胜率_平局不计入胜场": win_rate_no_tie,
        "分母口径": "已答对数（胜场+负场+平局）；未答对不计入分母但已披露",
        "未答明细": [row["pairId"] for row in rows if row["状态"] != "已评审"],
        "rows": rows,
    }


def _subset_stats(baseline, rows_subset, focus_side):
    """按子集（模式 / 难度）统计同一来源的基线。"""
    wins = losses = ties = unanswered = 0
    for row in rows_subset:
        if row["状态"] != "已评审":
            unanswered += 1
            continue
        side = row["胜方版本"]
        if side == "tie":
            ties += 1
        elif side == focus_side:
            wins += 1
        else:
            losses += 1
    answered = wins + losses + ties
    return {
        "对照对数": len(rows_subset),
        "已答": answered,
        "未答": unanswered,
        "焦点侧胜场": wins,
        "焦点侧负场": losses,
        "平局": ties,
        "胜率_平局计入分母": round(wins / float(answered), 4) if answered else None,
        "胜率_平局不计入胜场": round(wins / float(wins + losses), 4) if (wins + losses) else None,
    }


# ================================================================ 主流程
def build(manifest_path, ai_review_path, human_review_path, focus_side=None, gate_min=DEFAULT_GATE_MIN):
    """揭晓左右↔版本映射并分基线统计，返回结果字典。"""
    manifest = _load_json(_abs(manifest_path))
    if not isinstance(manifest, dict):
        raise SystemExit("无法读取 manifest：%s" % manifest_path)
    pairing = manifest.get("pairing")
    pairs = manifest.get("pairs") or []
    pairs_by_id = {p.get("pairId"): p for p in pairs if isinstance(p, dict)}
    if not focus_side:
        focus_side = DEFAULT_FOCUS.get(pairing)
    if not focus_side:
        raise SystemExit("无法推断焦点侧，请显式指定 --focus-side（pairing=%r）" % pairing)

    ai_data, ai_note = _load_review_file(ai_review_path, "AI 代评")
    human_data, human_note = _load_review_file(human_review_path, "真人评审")
    ai_entries, ai_notes = _match_reviews(ai_data, manifest, pairs_by_id, "AI 代评")
    human_entries, human_notes = _match_reviews(human_data, manifest, pairs_by_id, "真人评审")

    ai_baseline = _baseline(ai_entries, pairs, focus_side, "AI 代评", ai_review_path, ai_data)
    human_baseline = _baseline(human_entries, pairs, focus_side, "真人评审",
                               human_review_path, human_data)

    # 逐题明细（AI 与真人分列，不合并）
    detail = []
    for index, pair in enumerate(pairs):
        pair_id = pair.get("pairId")
        ai_row = ai_baseline["rows"][index]
        human_row = human_baseline["rows"][index]
        left_side, right_side = _sides_of(pair)
        detail.append({
            "pairId": pair_id,
            "case": pair.get("case"),
            "halfCase": pair.get("halfCase"),
            "mode": pair.get("mode"),
            "tier": _tier_of(pair),
            "左": left_side,
            "右": right_side,
            "左标签": SIDE_LABEL.get(pair.get("leftSide"), pair.get("leftSide")),
            "右标签": SIDE_LABEL.get(pair.get("rightSide"), pair.get("rightSide")),
            "ai": {"状态": ai_row["状态"], "判定": ai_row["判定"], "胜方版本": ai_row["胜方版本"],
                   "理由": ai_row["理由"], "detailDiff": ai_row["detailDiff"],
                   "焦点侧结果": ai_row["焦点侧结果"]},
            "human": {"状态": human_row["状态"], "判定": human_row["判定"],
                      "胜方版本": human_row["胜方版本"], "理由": human_row["理由"],
                      "detailDiff": human_row["detailDiff"],
                      "焦点侧结果": human_row["焦点侧结果"]},
            "揭晓后的胜者版本_AI": ai_row["胜方版本"],
            "揭晓后的胜者版本_真人": human_row["胜方版本"],
        })

    def _gate(value):
        if value is None:
            return None
        return bool(value >= gate_min)

    ai_gate = _gate(ai_baseline["胜率_平局计入分母"]) if ai_baseline["已答"] else None
    human_gate = _gate(human_baseline["胜率_平局计入分母"]) if human_baseline["已答"] else None

    if ai_baseline["已答"] == 0:
        gate_conclusion = "AI 代评缺证据，不得判定达标"
    elif ai_gate:
        gate_conclusion = ("按 AI 代评基线达到门槛 %s（胜率 %s，平局计入分母）"
                           % (gate_min, ai_baseline["胜率_平局计入分母"]))
    else:
        gate_conclusion = ("按 AI 代评基线未达到门槛 %s（胜率 %s，平局计入分母）"
                           % (gate_min, ai_baseline["胜率_平局计入分母"]))
    if human_baseline["已答"] == 0:
        gate_conclusion += "；真人评审未做（缺证据），不算达标，仅作参考"
    elif human_gate:
        gate_conclusion += "；真人评审基线亦达到门槛 %s（胜率 %s）" % (
            gate_min, human_baseline["胜率_平局计入分母"])
    else:
        gate_conclusion += "；真人评审基线未达到门槛 %s（胜率 %s）" % (
            gate_min, human_baseline["胜率_平局计入分母"])

    by_mode, by_tier = {}, {}
    for key, bucket in (("fast", "fast"), ("fidelity", "fidelity")):
        subset = [r for r in ai_baseline["rows"] if r["mode"] == key]
        by_mode[key] = {
            "AI代评": _subset_stats(ai_baseline, subset, focus_side),
            "真人评审": _subset_stats(human_baseline,
                                      [r for r in human_baseline["rows"] if r["mode"] == key],
                                      focus_side),
        }
    tiers = []
    for row in ai_baseline["rows"]:
        if row["tier"] and row["tier"] not in tiers:
            tiers.append(row["tier"])
    for tier in tiers:
        by_tier[tier] = {
            "AI代评": _subset_stats(ai_baseline,
                                    [r for r in ai_baseline["rows"] if r["tier"] == tier],
                                    focus_side),
            "真人评审": _subset_stats(human_baseline,
                                      [r for r in human_baseline["rows"] if r["tier"] == tier],
                                      focus_side),
        }

    return {
        "schemaVersion": SCHEMA,
        "generatedAt": _now_iso(),
        "pairing": pairing,
        "focusSide": focus_side,
        "focusSideLabel": SIDE_LABEL.get(focus_side, focus_side),
        "gateMin": gate_min,
        "inputs": {
            "manifest": _rel(_abs(manifest_path)),
            "aiReview": _rel(_abs(ai_review_path)) if ai_review_path else None,
            "humanReview": _rel(_abs(human_review_path)) if human_review_path else None,
            "manifestPairing": pairing,
            "seed": manifest.get("seed"),
            "mappingRule": manifest.get("mappingRule"),
        },
        "separationNote": BASELINE_SEPARATION_NOTE,
        "denominatorNote": ("胜率分母按已答对数（胜场+负场+平局）计算，与需求 §4.2 "
                            "「按全部双侧交付对计算，平局计入分母」一致；manifest 的每一对都是"
                            "双侧交付对，未答对单独披露、不计入分母。"),
        "reviewProvenance": {"ai": [ai_note] + ai_notes, "human": [human_note] + human_notes},
        "pairs": detail,
        "baselines": {"AI代评": ai_baseline, "真人评审": human_baseline},
        "gate": {
            "门槛": gate_min,
            "门槛口径": "焦点侧胜率（平局计入分母）",
            "判定基线": "AI 代评",
            "AI代评达标": ai_gate,
            "真人评审达标": human_gate,
            "真人评审说明": ("真人基线单列为参考；真人未做（缺证据）时不计入达标"
                            if human_baseline["已答"] == 0 else "真人基线已给出"),
            "结论": gate_conclusion,
        },
        "byMode": by_mode,
        "byTier": by_tier,
    }


# ================================================================ Markdown 报告
def _fmt(value, unknown="未知"):
    if value is None:
        return unknown
    if isinstance(value, bool):
        return "是" if value else "否"
    return str(value)


def _baseline_table(baseline):
    lines = ["| 指标 | 数值 |", "|---|---|",
             "| 来源 | %s |" % baseline["来源"],
             "| 文件 | %s |" % _fmt(baseline["文件"], "未提供"),
             "| 焦点侧 | %s |" % _fmt(baseline["焦点侧"]),
             "| 对照对数 | %s |" % baseline["对照对数"],
             "| 已答 / 未答 | %s / %s |" % (baseline["已答"], baseline["未答"]),
             "| 焦点侧胜场 | %s |" % baseline["焦点侧胜场"],
             "| 焦点侧负场 | %s |" % baseline["焦点侧负场"],
             "| 平局 | %s |" % baseline["平局"],
             "| 胜率（平局计入分母） | %s |" % _fmt(baseline["胜率_平局计入分母"]),
             "| 胜率（平局不计入胜场） | %s |" % _fmt(baseline["胜率_平局不计入胜场"])]
    return lines


def render_md(result):
    gate = result["gate"]
    lines = ["# 评审揭晓与分基线统计（AI 代评 / 真人评审）", "",
             "> 生成时间：%s" % result["generatedAt"],
             "> manifest：%s" % result["inputs"]["manifest"],
             "> 对照口径 pairing：%s" % _fmt(result["pairing"]),
             "> 焦点侧：%s" % _fmt(result["focusSideLabel"]),
             "> AI 代评评审：%s" % _fmt(result["inputs"]["aiReview"], "未提供"),
             "> 真人评审：%s" % _fmt(result["inputs"]["humanReview"], "未提供"), "",
             "**基线声明**：%s" % result["separationNote"], "",
             "**分母声明**：%s" % result["denominatorNote"], ""]

    lines += ["## 一、门槛判定", "",
              "| 项 | 值 |", "|---|---|",
              "| 门槛 | %s |" % gate["门槛"],
              "| 门槛口径 | %s |" % gate["门槛口径"],
              "| 判定基线 | %s |" % gate["判定基线"],
              "| AI 代评达标 | %s |" % _fmt(gate["AI代评达标"], "缺证据"),
              "| 真人评审达标（仅参考） | %s |" % _fmt(gate["真人评审达标"], "缺证据"),
              "| 真人评审说明 | %s |" % gate["真人评审说明"], "",
              "**结论**：%s" % gate["结论"], ""]

    lines += ["## 二、两套基线（分开统计）", "", "### AI 代评基线", ""]
    lines += _baseline_table(result["baselines"]["AI代评"]) + [""]
    lines += ["### 真人评审基线", ""]
    lines += _baseline_table(result["baselines"]["真人评审"]) + [""]

    lines += ["## 三、逐题明细", "",
              "| pairId | case | mode | tier | 左=谁 | 右=谁 | AI 判定 | AI 理由 | 真人判定 | 真人理由 | 揭晓后胜者（AI｜真人） |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in result["pairs"]:
        case = row["case"] or ""
        if row.get("halfCase"):
            case = "%s（半目标 %s）" % (case, row["halfCase"])
        ai, human = row["ai"], row["human"]
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s｜%s |" % (
            row["pairId"], case, row["mode"], _fmt(row["tier"]),
            _fmt(row["左"]), _fmt(row["右"]),
            _fmt(ai["判定"], ai["状态"]), _short(ai["理由"]),
            _fmt(human["判定"], human["状态"]), _short(human["理由"]),
            _fmt(ai["胜方版本"], "-"), _fmt(human["胜方版本"], "-")))
    lines.append("")

    lines += ["## 四、分模式 / 分难度", "",
              "| 分组 | 来源 | 对照对数 | 已答/未答 | 胜 | 负 | 平 | 胜率（平局计入分母） | 胜率（平局不计入胜场） |",
              "|---|---|---|---|---|---|---|---|---|"]
    for title, bucket in (("模式", result["byMode"]), ("难度", result["byTier"])):
        for group, data in bucket.items():
            for source in ("AI代评", "真人评审"):
                stat = data[source]
                lines.append("| %s：%s | %s | %s | %s/%s | %s | %s | %s | %s | %s |" % (
                    title, group, source, stat["对照对数"], stat["已答"], stat["未答"],
                    stat["焦点侧胜场"], stat["焦点侧负场"], stat["平局"],
                    _fmt(stat["胜率_平局计入分母"]), _fmt(stat["胜率_平局不计入胜场"])))
    lines.append("")

    lines += ["## 五、证据来源说明", ""]
    for label in ("ai", "human"):
        lines.append("- %s：%s" % ("AI 代评" if label == "ai" else "真人评审",
                                   "；".join(result["reviewProvenance"][label]) or "无"))
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="评审揭晓与分基线统计（AI 代评 / 真人评审分开记录）")
    ap.add_argument("--manifest", required=True, help="views/manifest.json（左右↔版本映射）")
    ap.add_argument("--ai-review", default=None, help="AI 代评结果 JSON（可选）")
    ap.add_argument("--human-review", default=None, help="真人评审结果 JSON（可选）")
    ap.add_argument("--focus-side", default=None,
                    choices=("new", "full", "old", "half", "fast", "fidelity"),
                    help="要判定的版本侧；缺省按 pairing 推断（version→new、size→full）")
    ap.add_argument("--gate-min", type=float, default=DEFAULT_GATE_MIN, help="胜率门槛（默认 0.65）")
    ap.add_argument("--json", default=None, help="输出 JSON 路径")
    ap.add_argument("--md", default=None, help="输出 Markdown 路径")
    args = ap.parse_args(argv)

    result = build(args.manifest, args.ai_review, args.human_review,
                    focus_side=args.focus_side, gate_min=args.gate_min)
    if args.json:
        _write_json(args.json, result)
    if args.md:
        _write_text(args.md, render_md(result))

    ai = result["baselines"]["AI代评"]
    human = result["baselines"]["真人评审"]
    print("评审揭晓与分基线统计：%s 对（pairing=%s，焦点侧=%s）"
          % (len(result["pairs"]), result["pairing"], result["focusSide"]))
    print("  AI 代评基线：已答 %s / 未答 %s ｜ 焦点侧胜 %s、负 %s、平 %s ｜ 胜率(平局计入分母) %s"
          % (ai["已答"], ai["未答"], ai["焦点侧胜场"], ai["焦点侧负场"], ai["平局"],
             _fmt(ai["胜率_平局计入分母"])))
    print("  真人评审基线：已答 %s / 未答 %s ｜ 焦点侧胜 %s、负 %s、平 %s ｜ 胜率(平局计入分母) %s"
          % (human["已答"], human["未答"], human["焦点侧胜场"], human["焦点侧负场"], human["平局"],
             _fmt(human["胜率_平局计入分母"])))
    print("  %s" % result["separationNote"])
    print("  门槛结论：%s" % result["gate"]["结论"])
    if args.json:
        print("已写出 JSON：%s" % _rel(_abs(args.json)))
    if args.md:
        print("已写出 Markdown：%s" % _rel(_abs(args.md)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
