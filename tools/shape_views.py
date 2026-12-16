# -*- coding: utf-8 -*-
"""典型多视图渲染工具（决策报告附件用；只读证据，不调用模型）。

从轮次证据目录的 `<CASE>/<arm>/evidence/model_*_rNNN_*.json` 选择最终版本模型，
用 `legogod.render.render_views` 渲染四视图并拼成一张同规格多视图（正/侧/顶/等轴测），
输出 PNG 与清单 JSON，供决策报告「典型多视图」与后续盲评复用。

用法：
    python -m tools.shape_views --round artifacts/e2e-20/shape-baseline-m \
        --items M04:fast,M11:fidelity --out artifacts/shape-eval/views
"""
import argparse
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _model_revision(path):
    """从 `model_<slug>_rNNN_<run>.json` 提取版本号；无法解析返回 -1。"""
    m = re.search(r"_r(\d{3})_", os.path.basename(path))
    return int(m.group(1)) if m else -1


def find_final_model(round_dir, case_id, arm):
    """返回 (model_path, revision) —— 该案例该臂最终版本模型；缺失返回 (None, None)。"""
    arm_dir = os.path.join(round_dir, case_id, arm)
    candidates = glob.glob(os.path.join(arm_dir, "evidence", "model_*.json"))
    if not candidates:
        # 兼容扁平证据目录（旧轮次）
        candidates = glob.glob(os.path.join(round_dir, case_id, "evidence", "model_*.json"))
    if not candidates:
        return None, None
    # 优先按版本号；同版本取最新修改时间
    best = max(candidates, key=lambda p: (_model_revision(p), os.path.getmtime(p)))
    return best, _model_revision(best)


def parse_items(spec):
    """解析 `M01:fast,M11:fidelity` → [(case, arm), ...]。"""
    out = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise SystemExit(f"条目格式应为 CASE:ARM，实际 {part!r}")
        case, arm = part.split(":", 1)
        out.append((case.strip(), arm.strip()))
    return out


def render_item(round_dir, case_id, arm, out_dir, scale=14):
    """渲染单件四视图拼图；返回清单条目（失败如实记录 reason）。"""
    from legogod.render import compose_sheet, render_views
    model_path, revision = find_final_model(round_dir, case_id, arm)
    entry = {"case": case_id, "arm": arm, "round": round_dir,
             "modelPath": model_path, "revision": revision,
             "sheet": None, "views": {}, "ok": False, "error": None}
    if not model_path:
        entry["error"] = "未找到最终 model 产物"
        return entry
    try:
        with open(model_path, encoding="utf-8") as f:
            model = json.load(f)
        prefix = f"{case_id}_{arm}"
        work = os.path.join(out_dir, "_views", prefix)
        os.makedirs(work, exist_ok=True)
        views = render_views(model, None, out_dir=work, scale=scale, name_prefix=prefix)
        sheet = compose_sheet(list(views.values()), os.path.join(out_dir, f"{prefix}_views.png"))
        entry.update({"ok": True, "sheet": os.path.abspath(sheet),
                      "views": {k: os.path.abspath(v) for k, v in views.items()},
                      "name": model.get("name"), "voxels": model.get("totalVoxels"),
                      "parts": len(model.get("parts") or []),
                      "grid": model.get("grid")})
    except Exception as exc:  # noqa: BLE001 - 单件渲染失败不影响其他条目
        entry["error"] = f"{type(exc).__name__}: {exc}"
    return entry


def main(argv=None):
    ap = argparse.ArgumentParser(description="典型多视图渲染（四视图拼图，供报告/盲评材料复用）")
    ap.add_argument("--round", required=True, help="轮次证据目录（如 artifacts/e2e-20/shape-baseline-m）")
    ap.add_argument("--items", required=True, help="CASE:ARM 列表，逗号分隔，如 M04:fast,M11:fidelity")
    ap.add_argument("--out", required=True, help="输出目录（PNG + views-manifest.json）")
    ap.add_argument("--scale", type=int, default=14)
    args = ap.parse_args(argv)
    round_dir = os.path.abspath(args.round)
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    entries = [render_item(round_dir, case, arm, out_dir, scale=args.scale)
               for case, arm in parse_items(args.items)]
    manifest = {"round": round_dir, "items": entries,
                "ok": sum(1 for e in entries if e["ok"]), "total": len(entries),
                "note": "四视图=正视图/侧视图/俯视图/等轴测图，同规格 scale 渲染；"
                        "仅用于报告典型展示与未来盲评，不替代 3 人独立盲评"}
    with open(os.path.join(out_dir, "views-manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    for e in entries:
        print(f"[shape-views] {e['case']} {e['arm']}: "
              + (f"ok -> {os.path.basename(e['sheet'])}" if e["ok"] else f"FAILED: {e['error']}"))
    print(f"[shape-views] 完成 {manifest['ok']}/{manifest['total']}，清单：{os.path.join(out_dir, 'views-manifest.json')}")
    return 0 if manifest["ok"] == manifest["total"] else 2


if __name__ == "__main__":
    sys.exit(main())
