# -*- coding: utf-8 -*-
"""实心化护栏标定（需求 §三.3 / §三.5）。

上一轮视觉代评的根因不是「块数不够」，而是新版把造型撑实：
旧臂 → 新臂逐题对照（40 组配对）实测中位变化为
  体素 +397、包围盒填充率 +0.083、内部不可见填充占比 +0.152、高宽比 −0.173。
评审原文对应的退化正是「圆胖块体 / 厚大方箱 / 实心阶梯块堆 / 实心圆盘」。

本工具用**被评审认可的旧臂**作为标定来源，按主体取向（tall/wide/radial/compact）
给出「填充率 / 内部填充占比 / 高宽比」的实测分位数，并把新臂超限的样本列出来，
用于确定护栏阈值（只按取向分组，不按题号、主题词或模型名特判）。

用法：
    python -m tools.scale_fill_calib --old artifacts/e2e-20/20261218-scale-old \
        --new artifacts/e2e-20/20261218-scale-new --json artifacts/e2e-20/_fill_calib.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.scale_space_probe import scan  # noqa: E402
from tools.e2e_cases_mode20 import M_CASES  # noqa: E402
from legogod import scale_plan  # noqa: E402

DESC_BY_ID = {c["id"]: c.get("desc") or "" for c in M_CASES}


def _quantile(values, q):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(vals) - 1)
    frac = pos - lo
    return round(vals[lo] + (vals[hi] - vals[lo]) * frac, 4)


def _band(rows, key):
    out = {}
    for asp in ("tall", "wide", "radial", "compact"):
        vals = [r.get(key) for r in rows if r.get("aspect") == asp]
        if not vals:
            continue
        out[asp] = {
            "n": len(vals),
            "p50": _quantile(vals, 0.50),
            "p75": _quantile(vals, 0.75),
            "p90": _quantile(vals, 0.90),
            "max": _quantile(vals, 1.0),
        }
    return out


def enrich(rows):
    for r in rows:
        desc = DESC_BY_ID.get(r.get("case") or "")
        r["aspect"] = scale_plan.aspect_of(desc)
        r["desc"] = desc
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="实心化护栏标定")
    ap.add_argument("--old", required=True, help="旧臂轮次目录")
    ap.add_argument("--new", required=True, help="新版轮次目录")
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)

    old = enrich(scan(args.old))
    new = enrich(scan(args.new))

    bands = {
        "fill": _band(old, "bboxFill"),
        "interiorRatio": _band(old, "interiorRatio"),
        "heightRatio": _band(old, "heightRatio"),
    }

    def exceed(rows, key, band_key, mode="over"):
        out = []
        for r in rows:
            band = bands[band_key].get(r.get("aspect"))
            if not band:
                continue
            limit = band.get("p90")
            val = r.get(key)
            if val is None or limit is None:
                continue
            bad = val > limit if mode == "over" else val < limit
            if bad:
                out.append({"case": r.get("case"), "mode": r.get("mode"),
                            "aspect": r.get("aspect"), "value": val, "limit": limit})
        return out

    report = {
        "oldRound": args.old,
        "newRound": args.new,
        "oldModels": len(old),
        "newModels": len(new),
        "bandsFromOldArm": bands,
        "newExceedsOldP90": {
            "fill": exceed(new, "bboxFill", "fill"),
            "interiorRatio": exceed(new, "interiorRatio", "interiorRatio"),
            "heightRatioBelow": exceed(new, "heightRatio", "heightRatio", mode="under"),
        },
    }
    for key in ("fill", "interiorRatio"):
        rep = report["newExceedsOldP90"][key]
        report["newExceedsOldP90"][key + "Rate"] = round(len(rep) / float(len(new)), 4) if new else None
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    print(json.dumps({"bandsFromOldArm": bands,
                      "newExceedsOldP90": {
                          k: (len(v) if isinstance(v, list) else v)
                          for k, v in report["newExceedsOldP90"].items()}},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
