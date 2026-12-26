"""Paired fast runs. Offline by default; --live requires an explicit case selection."""
import argparse
import hashlib
import json
import os
import secrets
import statistics
import time
from pathlib import Path

from legogod import llm, plan_scale, requirement_shape, run_observability, workflow
from legogod.component_engine import requested_wheels
from legogod.paths import ARTIFACTS_DIR, ROOT
from tools.component_cases import cases
from tools.e2e_assert import _check_artifact_pair, _rev_id, assert_generic
from tools.e2e_assert_20 import _part_cells_by_pattern, _require_parts


ARMS = ("baseline", "components")
ALIASES = {
    "车身": "机身 底盘 车体 fuselage body chassis", "车轮": "轮胎 轮子 wheel",
    "驾驶室": "驾驶舱 cab", "船舱": "驾驶舱 舱室 cabin", "船体": "船身 艇身 hull",
    "警灯": "灯条 beacon light", "货箱": "集装箱 车厢 cargo", "储罐": "罐体 油罐 tank",
    "太阳能板": "光伏 panel", "雷达": "radar", "天线": "antenna", "标牌": "指示牌 sign",
    "支腿": "支脚 outrigger", "吊臂": "起重臂 boom", "吊钩": "挂钩 hook",
    "主翼": "机翼 wing", "尾翼": "垂尾 tail", "旋翼": "rotor", "长梯": "梯子 ladder",
    "房间": "墙体 外墙 房屋 屋身 墙壁 room wall", "屋顶": "屋面 房顶 roof gable",
    "塔身": "塔体 tower", "底座": "基座 base", "立柱": "柱子 支柱 column",
    "拱门": "拱洞 门拱 arch", "台阶": "楼梯 阶梯 stairs", "展台": "底座 pedestal",
    "旗帜": "红旗 旗面 flag", "树冠": "树叶 canopy", "头部": "机器人头 头顶 head",
    "双腿": "腿部 左腿 右腿 leg", "躯干": "身体 torso", "锥形头": "锥体 尖顶 nose",
    "把手": "提手 手柄 handle", "书本": "图书 书籍 book", "窗户": "玻璃窗 window",
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def manifest():
    items = cases()
    if len({c["desc"] for c in items}) != 100 or len({c["id"] for c in items}) != 100:
        raise ValueError("expected 100 distinct cases")
    for item in items:
        if not item["required"] or plan_scale.parse_target_blocks(item["desc"]) != item["target"]:
            raise ValueError(item["id"])
        item["obligations"] = requirement_shape.compile_obligations(item["desc"])
        item["wheels"] = requested_wheels(item["desc"])
    return items


def grade(item, result):
    errors = []
    if not result.get("ok"):
        return [result.get("error") or "generation failed"]
    record = result["run_record"]
    model = load(Path(ARTIFACTS_DIR) / result["model_path"])
    sol = load(Path(ARTIFACTS_DIR) / result["solution_path"])
    try:
        _check_artifact_pair(record, model, sol, _rev_id(record.get("revision")))
    except SystemExit as exc:
        return [str(exc)]
    assert_generic(record, model, sol, errors)
    if record["desc"] != item["desc"] or sol.get("modelHash") != result.get("model_hash"):
        errors.append("input or model mismatch")
    if not (record.get("finalGateReplay") or {}).get("ok"):
        errors.append("missing or failed final gate")
    needed = [(p, (p, *ALIASES.get(p, "").split())) for p in item["required"]]
    _require_parts(model, errors, item["id"], needed)
    if item.get("wheels"):
        _, cells = _part_cells_by_pattern(model, ("车轮", *ALIASES["车轮"].split()))
        if len(requirement_shape.components_3d(cells)) != item["wheels"]:
            errors.append(f"expected {item['wheels']} separate wheels")
    shape = requirement_shape.check_obligations(model, None, model["parts"], item["obligations"])
    errors.extend(r["label"] for r in shape["results"] if r["hard"] and not r["ok"])
    if not 0.7 <= len(sol["steps"])/item["target"] <= 1.3:
        errors.append("outside 70-130% of target")
    return errors


def run_one(item, arm, deadline):
    start = time.monotonic()
    result = workflow.run_generation(item["desc"], mode="fast", component_engine=arm == "components",
                                     log=lambda *_: None, deadline_s=deadline)
    elapsed = time.monotonic()-start
    record = result["run_record"]
    meta = (record.get("routeExperiment") or {}).get("componentEngine")
    usage = record.get("usage") or {}
    calls = record.get("llmCalls") or []
    known = calls and all(run_observability.extract_usage_cost(c.get("usage"))[0] is not None
                          for c in calls)
    errors = grade(item, result)
    return dict(case=item["id"], group=item["group"], arm=arm, run=result["run_id"],
                seconds=round(elapsed, 3), delivered=result["ok"], passed=not errors,
                fastPass=not errors and elapsed < 60, errors=errors,
                pieces=result.get("pieces"), model=result.get("model_path"),
                solution=result.get("solution_path"), component=meta,
                calls=usage.get("calls"), requests=usage.get("requests"),
                listCost=usage.get("listCost") if known else None)


def render_pair(folder, item, pair):
    from PIL import Image
    from legogod.render_pieces import render_views_pieces

    if not all(r["delivered"] for r in pair):
        return
    path = folder / "blind" / (item["id"] + ".png")
    if path.exists():
        return
    path.parent.mkdir(exist_ok=True)
    sheet = Image.new("RGB", (1040, 640), "white")
    left = load(folder / "order.json")[item["id"]]
    for row in pair:
        col = int(row["arm"] != left)
        views = render_views_pieces(load(Path(ARTIFACTS_DIR)/row["model"]),
                                    load(Path(ARTIFACTS_DIR)/row["solution"]),
                                    str(folder / "views"), scale=20, name_prefix=row["run"])
        for key, x, y, w, h in (("iso", 0, 0, 520, 410), ("front", 0, 420, 260, 220),
                                ("side", 260, 420, 260, 220)):
            with Image.open(views[key]) as im:
                im.thumbnail((w-8, h-8))
                sheet.paste(im, (520*col+x+(w-im.width)//2, y+(h-im.height)//2))
    sheet.save(path)


def metrics(rows):
    return dict(n=len(rows), delivered=sum(r["delivered"] for r in rows),
                passed=sum(r["passed"] for r in rows), fastPass=sum(r["fastPass"] for r in rows),
                direct=sum(bool((r["component"] or {}).get("accepted")) for r in rows),
                fallback=sum(bool((r["component"] or {}).get("fallback")) for r in rows),
                medianS=statistics.median(r["seconds"] for r in rows) if rows else None,
                listCost=sum(r["listCost"] for r in rows)
                if rows and all(r["listCost"] is not None for r in rows) else None)


def report(folder):
    items = load(folder / "manifest.json")["cases"]
    order = load(folder / "order.json")
    votes = load(folder / "votes.json") if (folder / "votes.json").exists() else {}
    tallies = dict(baseline=0, components=0, tie=0, pending=0)
    pairs, incomplete = [], []
    for item in items:
        cid = item["id"]
        paths = [folder / f"{cid}-{a}.json" for a in ARMS]
        if not all(p.exists() for p in paths):
            incomplete.append(cid)
            continue
        pair = [load(p) for p in paths]
        pairs.append(pair)
        if all(r["delivered"] for r in pair):
            left = order[cid]
            winner = {"left": left, "right": next(a for a in ARMS if a != left),
                      "tie": "tie", None: "pending"}[votes.get(cid)]
            tallies[winner] += 1
    counts = {arm: metrics([p[i] for p in pairs]) for i, arm in enumerate(ARMS)}
    old, new = (counts[a] for a in ARMS)
    visual = None
    if not tallies["pending"] and sum(tallies.values()):
        visual = tallies["components"] >= tallies["baseline"]
    ready = not incomplete and visual is not None
    summary = dict(paired=len(pairs), incomplete=incomplete, arms=counts, visual=tallies,
                   meetsTargets=(new["passed"] >= old["passed"] and new["fastPass"] >= 90 and visual)
                   if ready else None)
    save(folder / "summary.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "incomplete"}, ensure_ascii=False))
    return summary


def execute(folder, items, selected, deadline):
    cfg = llm.config()
    os.environ["LEGOGOD_RECORD_USAGE"] = "1"
    signature = hashlib.sha256()
    for path in [*sorted((Path(ROOT)/"legogod").glob("*.py")), Path(__file__)]:
        signature.update(path.read_bytes())
    switches = {k: os.environ.get("LEGOGOD_" + k) for k in (
        "MAX_LAYERS", "SHAPE_IMPROVE", "SCALE_DETAIL", "CHAIN_ORDER", "STRUCT_CANDIDATES",
        "DYNAMIC_DRAW_BUDGET")}
    config = dict(cases=items, model=cfg["model"], protocol=cfg["protocol"], deadline=deadline,
                  switches=switches,
                  code=signature.hexdigest())
    if folder.exists() and any(folder.iterdir()):
        if load(folder/"manifest.json") != json.loads(json.dumps(config)):
            raise ValueError("case, model, deadline or code changed; use a fresh output directory")
    else:
        folder.mkdir(parents=True, exist_ok=True)
        save(folder/"manifest.json", config)
        save(folder/"order.json", {c["id"]: secrets.choice(ARMS) for c in items})
        save(folder/"votes.json", {})
    print(folder, flush=True)
    for index, item in enumerate(items):
        cid = item["id"]
        if cid not in selected:
            continue
        pair = []
        for arm in ARMS[::(-1 if index % 2 == 0 else 1)]:
            path = folder / f"{cid}-{arm}.json"
            if not path.exists():
                row = run_one(item, arm, deadline)
                save(path, row)
                print(cid, arm, row["passed"], row["seconds"], row["run"], flush=True)
            pair.append(load(path))
        render_pair(folder, item, pair)
        report(folder)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="Billable, two workflows per case plus fallback")
    mode.add_argument("--report", type=Path, help="Rescore visual votes without calling a model")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--ids", nargs="+")
    selection.add_argument("--all", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--deadline", type=int, default=workflow.TOTAL_BUDGET_S)
    args = parser.parse_args()
    if args.report:
        return report(args.report)
    items = manifest()
    ids = {c["id"] for c in items}
    if not args.live:
        print(f"{len(items)} cases, {2*len(items)} workflows, offline check only")
        return
    selected = ids if args.all else set(args.ids or [])
    if not selected or not selected <= ids or args.deadline <= workflow.MODEL_STOP_S:
        parser.error("select --ids H001 ... or --all, with a deadline > 90s")
    folder = args.out or Path(ARTIFACTS_DIR)/"e2e-20"/f"component-ab-{time.time_ns()}"
    execute(folder, items, selected, args.deadline)


if __name__ == "__main__":
    main()
