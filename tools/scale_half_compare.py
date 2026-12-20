# -*- coding: utf-8 -*-
"""§4.1 规模对照检查：原目标作品 vs 半目标作品的规模与可见差异。

用法：
    python -m tools.scale_half_compare --full artifacts/e2e-20/20261218-scale-new \
        --half artifacts/e2e-20/20261218-scale-half --json out.json

判定口径（需求 §4.1）：
  * 每题只改变目标块数（半目标原文由冻结原文程序化只改数字生成）；
  * 「高目标作品实际使用更多零件」= 同一题同一模式下 full.bricks > half.bricks；
  * 「不损失原有特征」由断言结果（assertOk / 部位与几何检查）佐证，不靠本工具判定；
  * 半目标任务不进 40 题分母。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools.scale_assert_eval import load_metrics  # noqa: E402

PAIRS = (("S16", "M16"), ("S17", "M17"), ("S18", "M18"))
MODES = ("fast", "fidelity")


def load(round_dir):
    out = {}
    base = os.path.abspath(round_dir)
    for case in sorted(os.listdir(base)):
        cdir = os.path.join(base, case)
        if not os.path.isdir(cdir):
            continue
        for arm in sorted(os.listdir(cdir)):
            adir = os.path.join(cdir, arm)
            if not os.path.isdir(adir) or arm not in MODES:
                continue
            path = os.path.join(adir, f"{case}.json")
            if not os.path.isfile(path):
                continue
            j = json.load(open(path, encoding="utf-8"))
            m, errors = load_metrics(round_dir, case, arm)
            m = m or {}
            rr = j.get("runRecord") or {}
            usage = rr.get("usage") or {}
            out[(case, arm)] = {
                "bricks": m.get("bricks"),
                "target": m.get("target_blocks"),
                "voxels": m.get("voxels"),
                "layers": m.get("layers"),
                "ratio": m.get("bricks_ratio"),
                "band": (m.get("target_band") or {}).get("status"),
                "unitRatio": m.get("unitRatio"),
                "delivered": j.get("taskOk"),
                "assertOk": bool(errors) is False and bool(m.get("assertion_ok")),
                "assertionErrors": errors,
                "outcome": j.get("outcome"),
                "cost": usage.get("listCost"),
                "elapsedS": j.get("elapsedFinal"),
            }
    return out


def main():
    ap = argparse.ArgumentParser(description="半目标与原目标规模对照")
    ap.add_argument("--full", required=True, help="原目标轮次（新版候选臂）")
    ap.add_argument("--half", required=True, help="半目标轮次")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    full = load(args.full)
    half = load(args.half)
    rows = []
    for small, big in PAIRS:
        for mode in MODES:
            h = half.get((small, mode))
            f = full.get((big, mode))
            row = {"half": small, "full": big, "mode": mode, "halfData": h, "fullData": f}
            if h and f and h.get("bricks") and f.get("bricks"):
                row["moreParts"] = f["bricks"] - h["bricks"]
                row["morePartsRatio"] = round(f["bricks"] / float(h["bricks"]), 3) if h["bricks"] else None
                row["fullUsesMore"] = f["bricks"] > h["bricks"]
                row["featureKept"] = bool(f.get("assertOk"))
            rows.append(row)
            print(f"{small}/{mode}: 半目标 {None if not h else (h['bricks'], h['target'], h['ratio'], h['delivered'], h['assertOk'])} "
                  f"| 原目标 {None if not f else (f['bricks'], f['target'], f['ratio'], f['delivered'], f['assertOk'])} "
                  f"| 更多零件={row.get('moreParts')} 倍数={row.get('morePartsRatio')}")
    usable = [r for r in rows if r.get("fullUsesMore") is not None]
    fast_more = [r for r in usable if r["mode"] == "fast" and r["fullUsesMore"]]
    fid_more = [r for r in usable if r["mode"] == "fidelity" and r["fullUsesMore"]]
    verdict = {
        "可比较对数": len(usable),
        "快速高目标用更多零件": len(fast_more),
        "高保真高目标用更多零件": len(fid_more),
        "每种模式至少两题": len(fast_more) >= 2 and len(fid_more) >= 2,
    }
    print(json.dumps(verdict, ensure_ascii=False, indent=2))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"rows": rows, "verdict": verdict}, f, ensure_ascii=False, indent=2)
        print(f"已写出：{args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
