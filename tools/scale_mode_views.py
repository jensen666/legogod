# -*- coding: utf-8 -*-
"""§4.4 双模式横评材料生成器（候选版内 快速 vs 高保真 配对匿名对照）。

需求 §4.4：在 §4.2 的候选版中，按相同题号、相同原文、相同目标块数配对快速与高保真，
共 20 组，**不额外发起生成请求**；按 §4.3 重新随机左右并独立评审。

用法：
    python -m tools.scale_mode_views \
        --round artifacts/e2e-20/20261218-scale-new \
        --cases M01-M20 \
        --out artifacts/e2e-20/scale-mode-accept --seed 20261218

产出：
    <out>/views/manifest.json            匿名材料清单（含左右↔模式映射，勿发给评审人）
    <out>/views/_anon/pair-NNN-L|R.png   匿名对照图（每张为该侧正/侧/顶/等轴拼图）
    <out>/views/review/review-sheet.json 评审表（需求原文 + 左右图，不含版本与块数）
    <out>/views/review/review-sheet.md   评审表（Markdown）
    <out>/views/review/review-template.json 填写模板

口径：
  * 「可比较」= 两侧都交付 ∧ 两侧都命中目标块数区间 ∧ 两侧都通过数字可拼装检查
    ∧ 高保真侧有有效终稿评审（fidelity_success，不含 fidelity_degraded）。
  * 单侧未交付/未命中/无有效评审的配对列入 notComparable，并在清单中写明原因。
  * 指标一律取自 scale-pair-report.json 的 newRows（与 §4.2 同一来源，不另行计算）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_views as sv  # noqa: E402
from tools import scale_outline  # noqa: E402
from tools.scale_outline import material_layout  # noqa: E402

SCHEMA = "scale-mode-views/1"
DEFAULT_SEED = 20261218


def _abs(path):
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return str(path)


def _now_iso():
    import datetime
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


def _write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _side_mapping(seed, case):
    """匿名左右映射：sha256(seed|case|mode-pair) 最低位，0→快速在左、1→高保真在左。"""
    digest = hashlib.sha256(f"{seed}|{case}|mode-pair".encode("utf-8")).digest()
    return "fast" if (digest[0] & 1) == 0 else "fidelity"


def _case_spec(case):
    """取冻结 M 案例的需求原文（与 §4.3 材料同一来源）。"""
    try:
        from tools.e2e_cases_mode20 import find_m_case
        spec = find_m_case(case) or {}
        return spec.get("desc") or ""
    except Exception:  # noqa: BLE001 - 案例池不可用时如实留空
        return ""


def _parse_cases(spec):
    """题号列表/区间（复用跑批器的解析口径：M01-M20、M01,M03、all）。"""
    try:
        from tools.e2e_browser_20 import parse_cases as _parse
        out = []
        seen = set()
        for item in _parse(spec):
            case = item.get("case") if isinstance(item, dict) else getattr(item, "case", None)
            if not case and isinstance(item, dict):
                case = item.get("id") or item.get("name")
            if case and str(case) not in seen:
                seen.add(str(case))
                out.append(str(case))
        if out:
            return out
    except Exception:  # noqa: BLE001 - 解析失败时回退到逗号分隔
        pass
    return [c.strip() for c in str(spec).split(",") if c.strip()]


def _reset(path):
    if os.path.isdir(path):
        shutil.rmtree(path)
    os.makedirs(path, exist_ok=True)


def _copy_views(entry, anon_dir, label):
    sheet = entry.get("sheet")
    if not sheet or not os.path.isfile(sheet):
        return None, {}
    ext = os.path.splitext(sheet)[1] or ".png"
    sheet_name = f"{label}{ext}"
    shutil.copy2(sheet, os.path.join(anon_dir, sheet_name))
    views_dir = os.path.join(anon_dir, "_views", label)
    os.makedirs(views_dir, exist_ok=True)
    view_names = {}
    for view_key, source in (entry.get("views") or {}).items():
        if source and os.path.isfile(source):
            target = f"{view_key}.png"
            shutil.copy2(source, os.path.join(views_dir, target))
            view_names[view_key] = f"_anon/_views/{label}/{target}"
    return f"_anon/{sheet_name}", view_names

def _review_pair_items(pairs):
    """评审表条目：需求原文 + 左右匿名图 + **等尺寸轮廓对照图**（§4.3；§4.4 按 §4.3）。"""
    items = []
    for p in pairs:
        item = {"pairId": p["pairId"], "requirement": p["requirement"],
                "leftImage": "../" + p["left"]["image"],
                "rightImage": "../" + p["right"]["image"]}
        if p.get("outlineEqual"):
            item["outlineEqualImage"] = "../" + p["outlineEqual"]
        if p.get("outlineOverlay"):
            item["outlineOverlayImage"] = "../" + p["outlineOverlay"]
        items.append(item)
    return items


def _side_masks(delivered, scale):
    """取交付版本的剪影掩码（等尺寸轮廓对照用）；取不到就返回空（不阻断出图）。"""
    try:
        with open(delivered.model_path, encoding="utf-8") as fh:
            model = json.load(fh)
        with open(delivered.solution_path, encoding="utf-8") as fh:
            solution = json.load(fh)
        return scale_outline.silhouette_masks(model, solution, scale)
    except Exception:  # noqa: BLE001 - 轮廓是补充证据，取不到不应让整对失败
        return {}


def build(round_dir, out_dir, cases, seed=DEFAULT_SEED, scale=14, pair_report=None):
    round_dir = _abs(round_dir)
    out_dir = _abs(out_dir)
    # 产物布局与 tools/scale_outline 共用同一份真源（读写必须一致）
    layout = material_layout(out_dir)
    views_dir = layout["viewsDir"]
    anon_dir = layout["anonDir"]
    review_dir = layout["reviewDir"]
    _reset(anon_dir)
    _reset(review_dir)
    work_root = layout["workDir"]
    _reset(work_root)

    metrics = {}
    if pair_report and os.path.isfile(_abs(pair_report)):
        report = json.load(open(_abs(pair_report), encoding="utf-8"))
        for row in report.get("newRows") or []:
            metrics[(row.get("case"), row.get("mode"))] = row

    pairs, failed, not_comparable = [], [], []
    for case in cases:
        m_fast = metrics.get((case, "fast")) or {}
        m_fid = metrics.get((case, "fidelity")) or {}
        reasons = []
        if not m_fast.get("taskOk"):
            reasons.append("快速侧未交付")
        if not m_fid.get("taskOk"):
            reasons.append("高保真侧未交付")
        if m_fast.get("taskOk") and not m_fast.get("bandOk"):
            reasons.append("快速侧未命中目标块数区间")
        if m_fid.get("taskOk") and not m_fid.get("bandOk"):
            reasons.append("高保真侧未命中目标块数区间")
        if m_fast.get("taskOk") and not m_fast.get("digitalOk"):
            reasons.append("快速侧数字可拼装未通过")
        if m_fid.get("taskOk") and not m_fid.get("digitalOk"):
            reasons.append("高保真侧数字可拼装未通过")
        if m_fid.get("taskOk") and m_fid.get("outcome") != "fidelity_success":
            reasons.append("高保真侧无有效终稿评审（%s）" % (m_fid.get("outcome") or "未知"))
        comparable = not reasons

        left_mode = _side_mapping(seed, case)
        sides = {"left": left_mode, "right": "fidelity" if left_mode == "fast" else "fast"}
        label = f"pair-{len(pairs) + 1:03d}"
        rendered = {}
        ok = True
        for pos in ("left", "right"):
            mode = sides[pos]
            # 严格关联（与 render_item 同一口径）：model 与 solution 必须同 run
            delivered = sv.find_delivered_version(round_dir, case, mode)
            if not delivered.delivered:
                failed.append({"case": case, "mode": mode,
                               "reason": f"无法严格关联交付版本：{delivered.reason}"})
                ok = False
                break
            model_path, revision = delivered.model_path, delivered.revision
            work_dir = os.path.join(work_root, f"{case}-{pos[0].upper()}")
            entry = sv.render_item(round_dir, case, mode, work_dir, scale=scale)
            if not entry.get("ok"):
                failed.append({"case": case, "mode": mode,
                               "reason": entry.get("error") or "渲染失败"})
                ok = False
                break
            sheet_rel, views_rel = _copy_views(entry, anon_dir, f"{label}-{pos[0].upper()}")
            if not sheet_rel:
                failed.append({"case": case, "mode": mode, "reason": "渲染产物缺失"})
                ok = False
                break
            rendered[pos] = {
                "mode": mode, "image": sheet_rel,
                "imageAbs": os.path.join(views_dir, sheet_rel.replace("/", os.sep)),
                "views": views_rel,
                "sha256": _sha256_file(os.path.join(views_dir, sheet_rel.replace("/", os.sep))),
                "modelPath": _rel(model_path), "revision": revision,
                "voxels": entry.get("voxels"), "parts": entry.get("parts"),
            }
            # 等尺寸轮廓对照（需求 §4.3「另附等尺寸轮廓对照」，§4.4 按 §4.3 评审）：
            # 需要每侧的剪影掩码，供后面 _emit_outline 生成同比例对照图。
            masks = _side_masks(delivered, scale)
            if masks:
                rendered[pos]["_masks"] = masks
        if not ok:
            continue

        pair = {
            "pairId": label, "case": case,
            "requirement": _case_spec(case),
            "left": rendered["left"], "right": rendered["right"],
            "leftMode": sides["left"], "rightMode": sides["right"],
            "comparable": comparable, "notComparableReasons": reasons,
            "metrics": {
                "fast": {k: m_fast.get(k) for k in
                         ("taskOk", "outcome", "bricks", "target", "ratio", "bandOk", "digitalOk",
                          "featureOk", "finalWorkOk", "requirementOk", "elapsedS", "cost")},
                "fidelity": {k: m_fid.get(k) for k in
                             ("taskOk", "outcome", "bricks", "target", "ratio", "bandOk", "digitalOk",
                              "featureOk", "finalWorkOk", "requirementOk", "elapsedS", "cost")},
            },
        }
        pairs.append(pair)
        if not comparable:
            not_comparable.append({"case": case, "reasons": reasons})

    if os.path.isdir(work_root):
        shutil.rmtree(work_root)

    # 等尺寸轮廓对照（需求 §4.3；§4.4 按 §4.3 评审 → 同样要附）
    scale_outline._emit_outline(out_dir, pairs, scale)

    manifest = {
        "schemaVersion": SCHEMA, "generatedAt": _now_iso(),
        "round": _rel(round_dir), "seed": seed, "scale": scale,
        "pairing": "同一候选版轮次内，同题号、同原文、同目标块数配对快速与高保真；不额外发起生成请求",
        "mappingRule": "左右按 sha256(seed|case|mode-pair) 最低位随机：0→快速在左、1→高保真在左",
        "anonymity": "评审材料隐藏版本、模式、块数与机器评分；左右映射仅保存在本 manifest",
        "totalCases": len(cases), "renderedPairs": len(pairs),
        "comparablePairs": len([p for p in pairs if p["comparable"]]),
        "failed": failed, "notComparable": not_comparable, "pairs": pairs,
        "paths": {
            "manifest": _rel(layout["manifest"]),
            "anonDir": _rel(layout["anonDir"]),
            "outlineDir": _rel(layout["outlineDir"]),
            "reviewSheet": _rel(layout["reviewSheet"]),
            "reviewSheetMd": _rel(layout["reviewSheetMd"]),
            "reviewTemplate": _rel(layout["reviewTemplate"]),
        },
        "note": "「可比较」= 双方均交付 ∧ 均命中区间 ∧ 均通过数字可拼装 ∧ 高保真有有效终稿评审；"
                "评审材料按需求 §4.3 附等尺寸轮廓对照（§4.4 按 §4.3 独立评审）",
    }
    _write_json(layout["manifest"], manifest)

    review_pairs = _review_pair_items(pairs)
    _write_json(os.path.join(review_dir, "review-sheet.json"), {
        "schemaVersion": "scale-mode-review-sheet/1",
        "generatedAt": manifest["generatedAt"],
        "instructions": "逐对查看需求原文与左右匿名成品多视图，独立记录：左更符合 / 右更符合 / 持平，"
                        "并写下可见理由（主体轮廓、部件数量、比例、负空间、配色）。"
                        "判断精细度时请看等尺寸轮廓对照图（两侧同一 px/体素 比例、同一画布、底部对齐、"
                        "带比例尺）：颜色成品图按各自包围盒渲染，画面占比大不代表更精细。"
                        "请勿查看 views/manifest.json；它包含左右与模式的映射。",
        "pairs": review_pairs,
        "resultFormat": {"reviews": [{"pairId": "P01", "winner": "left|right|tie", "reason": "可见理由"}]},
    })
    _write_json(os.path.join(review_dir, "review-template.json"), {
        "schemaVersion": "scale-mode-review/1",
        "reviews": [{"pairId": p["pairId"], "winner": None, "reason": ""} for p in pairs],
    })
    lines = ["# 双模式（快速 vs 高保真）匿名对照评审表", "",
             f"> 生成时间：{manifest['generatedAt']}；共 {len(pairs)} 组（可比较 {manifest['comparablePairs']} 组）。",
             "> 左右顺序已随机打乱；本表不显示模式、块数、评分与原始文件名。", "",
             "## 评审方法", "",
             "逐对查看原需求与左右两张多视图（正/侧/顶/等轴），记录「左更符合 / 右更符合 / 持平」"
             "及可见理由；重点看主体轮廓、部件数量、比例、负空间与配色。", "",
             "## 对照清单", "", "| 编号 | 原需求 | 左图 | 右图 |", "|---|---|---|---|"]
    for item in review_pairs:
        req = str(item["requirement"]).replace("|", "｜").replace("\n", " ")
        lines.append(f"| {item['pairId']} | {req} | [左图]({item['leftImage']}) | [右图]({item['rightImage']}) |")
    lines += ["", "## 填写方式", "",
              "复制 `review-template.json` 填写后另存，交给验收工具负责人汇总"
              "（工具按 manifest 内部映射把左右还原为快速/高保真）。", ""]
    _write_text(os.path.join(review_dir, "review-sheet.md"), "\n".join(lines))
    return manifest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", required=True, help="候选版轮次目录（§4.2 的新版臂）")
    ap.add_argument("--cases", default="M01-M20", help="题号列表或区间")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--scale", type=int, default=14)
    ap.add_argument("--pair-report", default="artifacts/e2e-20/scale-pair-report.json")
    args = ap.parse_args()
    cases = _parse_cases(args.cases)
    manifest = build(args.round, args.out, cases, args.seed, args.scale, args.pair_report)
    print("已生成双模式匿名对照材料：%s 组（可比较 %s 组）→ %s"
          % (manifest["renderedPairs"], manifest["comparablePairs"], _rel(args.out)))
    for item in manifest["notComparable"]:
        print("  不可比：%s —— %s" % (item["case"], "；".join(item["reasons"])))
    if manifest["failed"]:
        print("  渲染失败：%s" % json.dumps(manifest["failed"], ensure_ascii=False))


if __name__ == "__main__":
    main()
