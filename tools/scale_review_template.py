# -*- coding: utf-8 -*-
"""从匿名对照 manifest 生成「真人评审表」骨架（JSON + Markdown）。

用途：需求方评审时不需要手抄 pairId，也**接触不到左右↔版本映射**
（模板里刻意不含 left.side / right.side），保证匿名；填完后由
`tools/scale_review_split.py --human-review <json>` 统一揭晓与统计。

用法：
    python -m tools.scale_review_template \
        --manifest artifacts/e2e-20/20261219c-analysis/views-version/manifest.json \
        --out-json artifacts/e2e-20/20261219c-analysis/views-version/human-review.json \
        --out-md   artifacts/e2e-20/20261219c-analysis/views-version/human-review-sheet.md \
        --reviewer "需求方本人"
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WINNER_HINT = ("判定只填一个：left / right / tie（left=左边那张更好，"
               "right=右边那张更好，tie=看不出差别）")


def _abs(path):
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return path.replace(os.sep, "/")


def _load(path):
    with io.open(_abs(path), encoding="utf-8") as fh:
        return json.load(fh)


def build(manifest, reviewer=None, note=None):
    pairs = manifest.get("pairs") or []
    reviews = []
    rows = []
    for pair in pairs:
        left = pair.get("left") or {}
        right = pair.get("right") or {}
        reviews.append({
            "pairId": pair.get("pairId"),
            "case": pair.get("case"),
            "mode": pair.get("mode"),
            "winner": "",
            "reason": "",
            "detailDiff": [],
        })
        rows.append({
            "pairId": pair.get("pairId"),
            "case": pair.get("case"),
            "mode": pair.get("mode"),
            "tier": pair.get("tier"),
            "leftImage": left.get("image"),
            "rightImage": right.get("image"),
            "requirement": pair.get("requirement"),
        })
    sheet_path = (manifest.get("paths") or {}).get("reviewSheet")
    payload = {
        "schemaVersion": "scale-human-review/1",
        "reviewer": reviewer or "",
        "reviewSheet": sheet_path or "",
        "note": note or "",
        "instructions": WINNER_HINT,
        "reviews": reviews,
    }
    return payload, rows, sheet_path


def render_md(rows, manifest_path, reviewer):
    lines = [
        "# 真人评审表（匿名左右对照）",
        "",
        "> 评审材料：`%s`" % manifest_path,
        "> 评审者：%s" % (reviewer or "（待填）"),
        "",
        "## 评审须知（请先读完再逐对打分）",
        "",
        "1. **只看左右两张图**。左/右的版本归属在本表中**不提供**——这是匿名的关键。",
        "2. 判断依据是**需求原文点名的造型要素**（主体轮廓、点名部件、比例、开口/层次）"
        "与成品观感；**不要看实际块数、目标块数、机器评分、模式标签**。",
        "3. **不要用画面占比判断精细度**：对照图已按等尺寸轮廓渲染（见 §4.3 要求），"
        "但仍以造型是否做到原文要求为准。",
        "4. 逐对判定填 **left / right / tie** 三选一，并写一句**可见理由**"
        "（例如「新版有头与四肢，旧版只是方块堆」）。",
        "5. **全部评完后再交回**，中途不要查看任何揭晓信息。",
        "6. 无法判断的可以填 `tie`；确实没把握的填 `tie` 并在理由里写「难以区分」，"
        "不要留空（留空会计入「未答」，不计入胜率分母）。",
        "",
        "## 逐对评审",
        "",
        "| pairId | 题·模式 | 难度 | 左图 | 右图 | 判定(left/right/tie) | 可见理由 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append("| %s | %s·%s | %s | `%s` | `%s` |  |  |" % (
            r.get("pairId"), r.get("case"), r.get("mode"), r.get("tier"),
            r.get("leftImage"), r.get("rightImage")))
    lines += [
        "",
        "## 各题需求原文（对照造型要素时看这里）",
        "",
        "| pairId | 需求原文 |",
        "|---|---|",
    ]
    for r in rows:
        lines.append("| %s | %s |" % (r.get("pairId"),
                                      str(r.get("requirement") or "").replace("|", "｜")))
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成真人评审表骨架")
    ap.add_argument("--manifest", required=True, help="匿名对照 manifest.json")
    ap.add_argument("--out-json", required=True, help="输出：human-review.json 骨架")
    ap.add_argument("--out-md", default=None, help="输出：可打印的评审表 Markdown")
    ap.add_argument("--reviewer", default="", help="评审者标注（写入 JSON 与表头）")
    ap.add_argument("--note", default="", help="备注（写入 JSON）")
    args = ap.parse_args(argv)

    manifest = _load(args.manifest)
    payload, rows, sheet_path = build(manifest, args.reviewer, args.note)
    out_json = _abs(args.out_json)
    os.makedirs(os.path.dirname(out_json) or ".", exist_ok=True)
    with io.open(out_json, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, indent=1))
    print("评审表 JSON 骨架：%s（%d 对，winner 留空待填）"
          % (_rel(out_json), len(payload["reviews"])))
    if not sheet_path:
        print("⚠️ manifest 里没有 paths.reviewSheet —— 填表时请把 reviewSheet 字段"
              "改成评审表自身的路径，否则统计工具会以「口径不匹配」整体忽略。")
    if args.out_md:
        out_md = _abs(args.out_md)
        os.makedirs(os.path.dirname(out_md) or ".", exist_ok=True)
        with io.open(out_md, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(render_md(rows, _rel(args.manifest), args.reviewer))
        print("评审表 Markdown：%s" % _rel(out_md))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
