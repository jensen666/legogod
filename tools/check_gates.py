# -*- coding: utf-8 -*-
"""需求 §4.1 / §4.2 / §4.3 / §4.4 的**统一门槛判定**（默认启用的前置闸门）。

把散落在四个工具里的判定汇成一张表，并给出唯一结论：
    allowDefaultEnable = 全部必过项都达成（缺证据 = 不通过）。

口径要点（与需求一致，不得放宽）：
  * §4.2 分母 = 该臂**发起任务数**（40）；未交付/超时/缺证据**不算通过**；
  * §4.3 视觉胜率门槛以 **AI 代评**为判定基线，真人评审单列为参考（§4.3「不把不同
    评审方式的胜率当成同一基线」）；真人未做 → 该项标「缺证据」；
  * §4.4 双模式专项：在**可比较**配对中，高保真胜场须多于快速胜场，
    且**至少 3 个不同复杂题**上高保真胜出；
  * §4.1 规模对照：每种模式至少两题「高目标实际用更多零件」。

用法：
    python -m tools.check_gates \
        --pair-report artifacts/e2e-20/20261219c-analysis/scale-pair-report.json \
        --half-compare artifacts/e2e-20/20261219c-analysis/scale-half-compare.json \
        --review-split artifacts/e2e-20/20261219c-analysis/review-split.json \
        --mode-manifest artifacts/e2e-20/20261219c-analysis/views-mode/manifest.json \
        --mode-review-split artifacts/e2e-20/20261219c-analysis/review-split-mode.json \
        --json artifacts/e2e-20/20261219c-analysis/gates.json \
        --md   artifacts/e2e-20/20261219c-analysis/gates.md
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

VISUAL_GATE = 0.65
MODE_COMPLEX_WINS_MIN = 3


def _abs(path):
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return str(path).replace(os.sep, "/")


def _load(path):
    if not path:
        return None
    target = _abs(path)
    if not os.path.isfile(target):
        return None
    try:
        with io.open(target, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _item(name, threshold, old, new, ok, note=None, required=True):
    row = {"项": name, "门槛": threshold, "旧版/基准": old, "新版/实测": new,
           "达成": bool(ok), "必过": bool(required)}
    if note:
        row["备注"] = note
    return row


def _missing(name, threshold, required=True, note="缺证据"):
    return _item(name, threshold, None, None, False, note, required)


def section_42(pair_report):
    if not pair_report:
        return [_missing("§4.2 新旧版本对照（8 项）", "全部达成", note="缺 scale-pair-report.json")]
    # 优先用新口径（caliberV2）：缺证据 = 不通过、费用按模式分判且未知不按零算。
    # 旧口径的「费用缺失按 0 参与比较」会造成 0 ≤ 0 的假通过，不能作为判定依据。
    caliber = pair_report.get("caliberV2") or {}
    gates = caliber.get("gates") or pair_report.get("gates") or []
    if not gates:
        return [_missing("§4.2 新旧版本对照（8 项）", "全部达成", note="gates 为空")]
    rows = []
    for g in gates:
        note = g.get("备注")
        row = _item(g.get("指标"), g.get("门槛"), g.get("旧版"), g.get("新版"),
                    g.get("达成"), note=note)
        # 费用类且「无法判定」的行：可被**需求方显式豁免**（--waive-unverifiable-cost），
        # 默认仍按阻塞项处理；豁免会单独成节披露，不混入达标项。
        row["可豁免"] = bool("总费用" in str(g.get("指标") or "")
                             and "无法判定" in str(note or ""))
        rows.append(row)
    return rows


def section_41(half_compare):
    if not half_compare:
        return [_missing("§4.1 规模对照", "每种模式至少 2 题高目标用更多零件",
                         note="缺 scale-half-compare.json")]
    verdict = half_compare.get("verdict") or {}
    ok = bool(verdict.get("每种模式至少两题"))
    return [_item("§4.1 规模对照（每种模式至少 2 题高目标用更多零件）",
                  "每种模式至少两题",
                  "可比较 %s 对" % verdict.get("可比较对数"),
                  "快速 %s / 高保真 %s" % (verdict.get("快速高目标用更多零件"),
                                          verdict.get("高保真高目标用更多零件")),
                  ok)]


def _visual_of(review_split, label):
    """从 review-split 结果取某基线的已答数与胜率。"""
    if not review_split:
        return None, None, None
    base = (review_split.get("baselines") or {}).get(label) or {}
    answered = base.get("已答") or 0
    ratio = base.get("胜率_平局计入分母")
    return answered, ratio, base


def section_43(review_split):
    rows = []
    ai_answered, ai_ratio, _ = _visual_of(review_split, "AI代评")
    if not review_split:
        rows.append(_missing("§4.3 新旧视觉胜率（AI 代评基线）",
                             "≥%d%%（平局计入分母）" % int(VISUAL_GATE * 100),
                             note="缺 review-split.json"))
        rows.append(_missing("§4.3 真人评审基线（参考，不作达标依据）", "已评审并记录",
                             required=False, note="缺 review-split.json"))
        return rows
    ok = bool(ai_answered) and ai_ratio is not None and ai_ratio >= VISUAL_GATE
    rows.append(_item("§4.3 新旧视觉胜率（AI 代评基线）",
                      "≥%d%%（平局计入分母）" % int(VISUAL_GATE * 100),
                      "—", "%s（已答 %s 对）" % (ai_ratio, ai_answered), ok,
                      note=None if ai_answered else "AI 代评缺证据"))
    h_answered, h_ratio, _ = _visual_of(review_split, "真人评审")
    rows.append(_item("§4.3 真人评审基线（参考，不作达标依据）", "已评审并记录",
                      "—", "%s（已答 %s 对）" % (h_ratio, h_answered), bool(h_answered),
                      required=False,
                      note=None if h_answered else "真人评审未做（缺证据）——按 §4.3 不算达标"))
    return rows


def section_44(mode_manifest, mode_review_split):
    rows = []
    if not mode_manifest or not mode_review_split:
        return [_missing("§4.4 双模式专项（高保真 vs 快速）",
                         "可比较配对中高保真胜场 > 快速胜场，且 ≥%d 个不同复杂题胜出"
                         % MODE_COMPLEX_WINS_MIN,
                         note="缺 mode manifest 或 mode review-split")]
    pairs = mode_manifest.get("pairs") or []
    comparable = {}
    for p in pairs:
        if p.get("comparable"):
            comparable[p.get("pairId")] = p.get("case")
    detail = {}
    for row in mode_review_split.get("pairs") or []:
        detail[row.get("pairId")] = row
    fid_wins = fast_wins = ties = unanswered = 0
    complex_win_cases = set()
    for pid, case in comparable.items():
        row = detail.get(pid) or {}
        ai = (row.get("ai") or {})
        winner = ai.get("胜方版本")
        if ai.get("状态") != "已评审" or not winner:
            unanswered += 1
            continue
        if winner == "tie":
            ties += 1
            continue
        if winner == "fidelity":
            fid_wins += 1
            tier = row.get("tier")
            if tier == "复杂":
                complex_win_cases.add(case)
        else:
            fast_wins += 1
    ok = (fid_wins > fast_wins) and len(complex_win_cases) >= MODE_COMPLEX_WINS_MIN
    rows.append(_item(
        "§4.4 双模式专项（高保真 vs 快速，AI 代评基线）",
        "可比较配对中高保真胜场 > 快速胜场，且 ≥%d 个不同复杂题胜出" % MODE_COMPLEX_WINS_MIN,
        "可比较 %d 对" % len(comparable),
        "高保真 %s 胜 / 快速 %s 胜 / 平 %s / 未答 %s；复杂题高保真胜出 %d 个"
        % (fid_wins, fast_wins, ties, unanswered, len(complex_win_cases)),
        ok,
        note="复杂题胜出题号：%s" % (", ".join(sorted(complex_win_cases)) or "无")))
    return rows


def render_md(result):
    lines = ["# 验收门槛统一判定", "",
             "- 生成时间：%s" % result["generatedAt"],
             "- **总判定：%s**" % result["总判定"],
             "- **是否允许默认启用 `LEGOGOD_SCALE_DETAIL`：%s**"
             % ("允许" if result["allowDefaultEnable"] else "不允许"),
             ""]
    if result.get("waiver"):
        w = result["waiver"]
        lines += ["## ⚠ 豁免项（需求方显式指示）", "",
                  "- 原因：%s" % w.get("reason"),
                  "- 范围：仅限下列**无法核验**的门槛项；其余门槛口径一律未放宽。",
                  ""]
        for row in w.get("items") or []:
            lines.append("- %s（门槛 %s，实测 %s，原判定 %s）"
                         % (row.get("项"), row.get("门槛"), row.get("新版/实测"),
                            "未达成" if not row.get("原达成") else "达成"))
        lines.append("")
    for sec in result["sections"]:
        lines += ["## %s" % sec["需求条款"], "",
                  "| 项 | 门槛 | 旧版/基准 | 新版/实测 | 达成 | 必过 | 备注 |",
                  "|---|---|---|---|---|---|---|"]
        for row in sec["项"]:
            lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                row.get("项"), row.get("门槛"), row.get("旧版/基准"), row.get("新版/实测"),
                "✅" if row.get("达成") else "❌", "是" if row.get("必过") else "否",
                row.get("备注") or ""))
        lines.append("")
    if result["blockers"]:
        lines += ["## 未达成项（阻塞默认启用）", ""]
        for b in result["blockers"]:
            lines.append("- %s" % b)
        lines.append("")
    lines += ["> 判定纪律：缺证据 = 不通过；未交付、超时、缺证据都不计入通过数；"
              "分母为该臂发起任务数；不同评审方式的胜率不合并成同一基线。", ""]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="§4.1/§4.2/§4.3/§4.4 统一门槛判定")
    ap.add_argument("--pair-report", default=None)
    ap.add_argument("--half-compare", default=None)
    ap.add_argument("--review-split", default=None)
    ap.add_argument("--mode-manifest", default=None)
    ap.add_argument("--mode-review-split", default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("--md", default=None)
    ap.add_argument("--waive-unverifiable-cost", action="store_true",
                    help="按需求方指示豁免「总费用」中**无法核验**的门槛项（不改变其余门槛口径）")
    ap.add_argument("--waive-reason", default=None,
                    help="豁免原因（必填，须写明需求方指示的原始要求）")
    args = ap.parse_args(argv)
    if args.waive_unverifiable_cost and not (args.waive_reason or "").strip():
        print("!! 使用 --waive-unverifiable-cost 必须同时给 --waive-reason（豁免必须可归因）")
        return 2

    pair_report = _load(args.pair_report)
    half_compare = _load(args.half_compare)
    review_split = _load(args.review_split)
    mode_manifest = _load(args.mode_manifest)
    mode_review = _load(args.mode_review_split)

    sections = [
        {"需求条款": "§4.2 同期新旧版本对照（8 项门槛）", "项": section_42(pair_report)},
        {"需求条款": "§4.1 规模对照", "项": section_41(half_compare)},
        {"需求条款": "§4.3 成品评审（匿名左右对照）", "项": section_43(review_split)},
        {"需求条款": "§4.4 双模式横评", "项": section_44(mode_manifest, mode_review)},
    ]

    # 需求方显式豁免：只挪走「费用且无法判定」的行，其余门槛口径一律不动。
    waiver = None
    if args.waive_unverifiable_cost:
        waived = []
        for sec in sections:
            keep = []
            for row in sec["项"]:
                if row.pop("可豁免", False):
                    row["原达成"] = bool(row.get("达成"))
                    # 豁免项不再是「必过项」，但保留在报告里单独披露（不计入达标）
                    row["必过"] = False
                    row["豁免"] = True
                    waived.append(row)
                else:
                    keep.append(row)
            sec["项"] = keep
        if waived:
            waiver = {"reason": args.waive_reason, "items": waived}
            sections.append({"需求条款": "豁免项（需求方指示：费用不可核验，不计入门槛判定）",
                             "项": waived})
        else:
            # 给了豁免指示但本轮没有可豁免行（费用可核验或已达标）→ **原因也要留痕**，
            # 不能静默丢弃，否则事后无法证明「是否请示过豁免」。
            waiver = {"reason": args.waive_reason, "items": [],
                      "note": "本次未发生实际豁免（无「费用不可核验」项）"}

    required = [row for sec in sections for row in sec["项"] if row.get("必过")]
    blockers = ["%s（门槛 %s，实测 %s）" % (row.get("项"), row.get("门槛"),
                                          row.get("新版/实测"))
                for row in required if not row.get("达成")]
    allow = not blockers
    result = {
        "schemaVersion": "scale-gates/1",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "inputs": {
            "pairReport": _rel(_abs(args.pair_report)) if args.pair_report else None,
            "halfCompare": _rel(_abs(args.half_compare)) if args.half_compare else None,
            "reviewSplit": _rel(_abs(args.review_split)) if args.review_split else None,
            "modeManifest": _rel(_abs(args.mode_manifest)) if args.mode_manifest else None,
            "modeReviewSplit": (_rel(_abs(args.mode_review_split))
                                 if args.mode_review_split else None),
        },
        "sections": sections,
        "必过项总数": len(required),
        "必过项通过": len(required) - len(blockers),
        "blockers": blockers,
        "waiver": waiver,
        "allowDefaultEnable": allow,
        "总判定": ("全部门槛达成 → 允许默认启用 LEGOGOD_SCALE_DETAIL"
                   if allow else
                   "存在未达成门槛 → 保持 LEGOGOD_SCALE_DETAIL 默认关闭"),
        "note": ("缺证据 = 不通过；分母为该臂发起任务数；未交付/超时/缺证据不计通过；"
                 "AI 代评与真人评审分列，不合并成同一基线"
                 + ("；本次按需求方指示豁免了费用不可核验项（见 waiver）"
                    if waiver else "")),
    }
    if args.json:
        target = _abs(args.json)
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with io.open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(result, ensure_ascii=False, indent=1))
    if args.md:
        target = _abs(args.md)
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with io.open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(render_md(result))
    print("必过项：%d/%d 达成" % (result["必过项通过"], result["必过项总数"]))
    print("允许默认启用：%s" % result["allowDefaultEnable"])
    for b in blockers:
        print("  ✗ %s" % b)
    return 0 if allow else 1


if __name__ == "__main__":
    raise SystemExit(main())
