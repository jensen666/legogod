# -*- coding: utf-8 -*-
"""典型多视图渲染工具（决策报告附件用；只读证据，不调用模型）。

从轮次证据目录的 `<CASE>/<arm>/evidence/` 选择最终版本模型，
用 `legogod.render.render_views` 渲染四视图并拼成一张同规格多视图（正/侧/顶/等轴测），
输出 PNG 与清单 JSON，供决策报告「典型多视图」与后续盲评复用。

**版本严格关联（2026-12-19 修正）**
同一臂的证据目录里可能同时躺着多个 run 的 `model_*` / `solution_*`（重试、补跑、
保底都会留下不同 run_id 的文件）。旧的 `find_final_model` / `find_final_solution`
只按「版本号 + 修改时间」挑文件，既不按 run_id 筛选，也不回查 run 记录的
`artifacts` 指针，于是会渲染出「A run 的模型 + B run 的方案」的串版本成品图
（20261218-scale-new 的 M13/M14 高保真即是如此）。

现在新增 `find_delivered_version`：只认 run 记录里**交付成功**的那一版
（`ok` 为真 + `artifacts` 同时含 `model_rNNN` / `solution_rNNN`），并强制
model 与 solution 来自**同一个 run**；拿不到唯一可交付版本就如实报错，
绝不静默回退到别的 run 的文件。`render_item` 默认走该严格模式。

用法：
    python -m tools.shape_views --round artifacts/e2e-20/shape-baseline-m \
        --items M04:fast,M11:fidelity --out artifacts/shape-eval/views

    # 版本关联自检（验收证据：逐题打印并可导出 JSON）
    python -m tools.shape_views --check-links --round artifacts/e2e-20/20261218-scale-new \
        --json artifacts/e2e-20/20261218-scale-new/links-check.json
"""
import argparse
import glob
import json
import os
import re
import sys
from collections import namedtuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

DELIVERED_SCHEMA = "shape-views-delivered/1"
LINKS_SCHEMA = "shape-views-links/1"

#: 严格关联结果：(model_path, solution_path, run_id, revision, delivered, reason)
DeliveredVersion = namedtuple(
    "DeliveredVersion", ["model_path", "solution_path", "run_id", "revision", "delivered", "reason"])


def _load_json(path):
    """读取 JSON；缺失/损坏返回 None（不抛异常）。"""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _rel(path):
    """转为相对仓库根的 POSIX 路径；无法转换返回原路径。"""
    if not path:
        return None
    try:
        return os.path.relpath(os.path.abspath(path), ROOT).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _model_revision(path):
    """从 `model_<slug>_rNNN_<run>.json` 提取版本号；无法解析返回 -1。"""
    m = re.search(r"_r(\d{3})_", os.path.basename(path))
    return int(m.group(1)) if m else -1


def _rev_tag(revision):
    """版本号统一成 rNNN（兼容 int / 'r003' / 'r3'）；无法解析返回 None。"""
    if isinstance(revision, bool) or revision is None:
        return None
    if isinstance(revision, int):
        return f"r{revision:03d}"
    text = str(revision).strip()
    if text.startswith("r") and text[1:].isdigit():
        return f"r{int(text[1:]):03d}"
    if text.isdigit():
        return f"r{int(text):03d}"
    return None


def _artifact_run_id(path):
    """从 `model_<slug>_rNNN_<runid>.json` 文件名尾部提取 run_id；取不到返回 None。"""
    if not path:
        return None
    m = re.search(r"_r\d{3}_([0-9A-Za-z]{6,})\.json$", os.path.basename(path))
    return m.group(1) if m else None


def _arm_mode(arm):
    """从臂名推断模式（fast/fidelity）；无法推断返回 None。"""
    text = str(arm or "").strip().lower()
    for mode in ("fast", "fidelity"):
        if text == mode or text.endswith("-" + mode):
            return mode
    return None


def _arm_evidence_dirs(round_dir, case_id, arm):
    """该臂的证据目录：优先 `<case>/<arm>/evidence`；没有则回退旧的扁平 `<case>/evidence`。

    返回 [(目录, 是否共享扁平目录), ...]；共享目录里 fast/fidelity 的 run 混在一起，
    需要按记录里的 mode 过滤，专用臂目录则以目录归属为准（记录里的 mode 可能与目录矛盾）。
    """
    if arm:
        per_arm = os.path.join(round_dir, case_id, arm, "evidence")
        if os.path.isdir(per_arm):
            return [(per_arm, False)]
    flat = os.path.join(round_dir, case_id, "evidence")
    return [(flat, True)] if os.path.isdir(flat) else []


def _run_records(evidence_dir, arm, shared=False):
    """读取证据目录下的 run 记录；共享扁平目录里按模式过滤，避免 fast/fidelity 互相串。"""
    records = []
    want_mode = _arm_mode(arm) if shared else None
    for path in sorted(glob.glob(os.path.join(evidence_dir, "run_*.json"))):
        data = _load_json(path)
        if not isinstance(data, dict):
            continue
        mode = str(data.get("mode") or "").strip().lower()
        if want_mode and mode and mode != want_mode:
            continue
        records.append((os.path.abspath(path), data))
    return records


def _resolve_artifact(evidence_dir, value):
    """解析 run 记录里的产物文件名 → 绝对路径（相对证据目录；回退仓库 artifacts 目录）。"""
    if not value:
        return None
    if os.path.isabs(value):
        return value if os.path.isfile(value) else None
    candidate = os.path.join(evidence_dir, value)
    if os.path.isfile(candidate):
        return os.path.abspath(candidate)
    fallback = os.path.join(ROOT, "artifacts", value)
    if os.path.isfile(fallback):
        return os.path.abspath(fallback)
    return None


def _delivered_candidates(round_dir, case_id, arm):
    """列出该臂所有「交付成功且带 model+solution 产物指针」的 run 记录。"""
    candidates = []
    for evidence_dir, shared in _arm_evidence_dirs(round_dir, case_id, arm):
        for record_path, data in _run_records(evidence_dir, arm, shared):
            if not data.get("ok"):
                continue
            tag = _rev_tag(data.get("revision"))
            if not tag or tag == "r000":
                continue
            artifacts = data.get("artifacts") or {}
            model_value = artifacts.get(f"model_{tag}")
            solution_value = artifacts.get(f"solution_{tag}")
            if not model_value or not solution_value:
                continue
            model_path = _resolve_artifact(evidence_dir, model_value)
            solution_path = _resolve_artifact(evidence_dir, solution_value)
            if not model_path or not solution_path:
                continue
            run_id = str(data.get("runId") or data.get("run_id")
                         or os.path.splitext(os.path.basename(record_path))[0][4:])
            candidates.append({
                "evidenceDir": evidence_dir,
                "recordPath": record_path,
                "record": data,
                "runId": run_id,
                "revision": int(tag[1:]),
                "revisionTag": tag,
                "modelPath": model_path,
                "solutionPath": solution_path,
                "mtime": os.path.getmtime(record_path),
            })
    return candidates


def _same_run_problem(candidate):
    """校验 model/solution 与 run 记录同 run、同版本；不一致返回原因（None 表示通过）。"""
    run_id = candidate["runId"]
    tag = candidate["revisionTag"]
    for label, path in (("model", candidate["modelPath"]), ("solution", candidate["solutionPath"])):
        file_run = _artifact_run_id(path)
        if file_run and file_run != run_id:
            return (f"{label} 产物 {os.path.basename(path)} 属于 run {file_run}，"
                    f"与记录 run {run_id} 不一致")
    for label, path in (("model", candidate["modelPath"]), ("solution", candidate["solutionPath"])):
        data = _load_json(path)
        if not isinstance(data, dict):
            continue
        art_run = data.get("runId") or data.get("run_id")
        if art_run and str(art_run) != run_id:
            return f"{label} 产物内 runId={art_run} 与记录 run {run_id} 不一致"
        art_rev = _rev_tag(data.get("revision"))
        if art_rev and art_rev != tag:
            return f"{label} 产物版本 {art_rev} 与记录最终版本 {tag} 不一致"
    return None


def _undelivered_reason(round_dir, case_id, arm):
    """给出「无法严格关联」的原因：区分无 run 记录 / run 全部失败 / 产物指针缺失。"""
    evidence_dirs = _arm_evidence_dirs(round_dir, case_id, arm)
    if not evidence_dirs:
        return f"未找到证据目录（{case_id}/{arm}）"
    total, failed, incomplete = 0, [], []
    for evidence_dir, shared in evidence_dirs:
        for record_path, data in _run_records(evidence_dir, arm, shared):
            total += 1
            if not data.get("ok"):
                failed.append(f"{os.path.basename(record_path)}（{data.get('error') or 'ok=false'}）")
                continue
            tag = _rev_tag(data.get("revision"))
            artifacts = data.get("artifacts") or {}
            missing = [k for k in (f"model_{tag}", f"solution_{tag}") if tag and k not in artifacts]
            if missing:
                incomplete.append(f"{os.path.basename(record_path)}（缺 {','.join(missing)}）")
    if not total:
        return f"证据目录无 run 记录，无法按 run 严格关联版本：{_rel(evidence_dirs[0][0])}"
    parts = [f"该臂 {total} 个 run 均无可交付的 model+solution 同 run 产物"]
    if failed:
        parts.append("失败：" + "；".join(failed[:4]))
    if incomplete:
        parts.append("产物缺失：" + "；".join(incomplete[:4]))
    return "（".join(parts) + "）"


def find_delivered_version(round_dir, case_id, arm):
    """按 run 记录**严格关联**该臂的最终交付版本。

    返回 DeliveredVersion(model_path, solution_path, run_id, revision, delivered, reason)：
      - delivered=True：model 与 solution 来自**同一个 run**，且该 run 交付成功
        （ok 为真 + artifacts 同时含 model_rNNN / solution_rNNN）；同一臂有多个
        交付成功 run 时以「revision 最大」为准（同版本取较晚写入的记录）。
      - delivered=False：model/solution 为 None，reason 说明原因（不静默回退到
        别的 run 的文件）。
    """
    candidates = _delivered_candidates(round_dir, case_id, arm)
    if not candidates:
        return DeliveredVersion(None, None, None, None, False,
                                _undelivered_reason(round_dir, case_id, arm))
    candidates.sort(key=lambda c: (c["revision"], c["mtime"], c["runId"]))
    best = candidates[-1]
    problem = _same_run_problem(best)
    if problem:
        # 不静默退到别的 run 的文件；把候选一并列出供人工复核
        others = "；".join(f"run {c['runId']}(r{c['revision']:03d})"
                          for c in reversed(candidates[:-1])) or "无其他候选"
        return DeliveredVersion(None, None, best["runId"], best["revision"], False,
                                f"{problem}；其他可交付候选：{others}")
    return DeliveredVersion(best["modelPath"], best["solutionPath"], best["runId"],
                             best["revision"], True, "")


def find_final_model(round_dir, case_id, arm, strict=False):
    """返回 (model_path, revision) —— 该案例该臂最终版本模型；缺失返回 (None, None)。

    strict=False（默认，兼容旧调用）：按版本号 + 修改时间在证据目录里挑，
      可能挑到别的 run 的文件（**仅用于旧口径对照，新代码请用 strict=True**）。
    strict=True：按 run 记录严格关联（只认交付成功且 model+solution 同 run 的
      版本），拿不到唯一可交付版本时返回 (None, None)，不静默回退。
    """
    if strict:
        delivered = find_delivered_version(round_dir, case_id, arm)
        return (delivered.model_path, delivered.revision) if delivered.delivered else (None, None)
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


def find_final_solution(round_dir, case_id, arm, revision=None, strict=False):
    """返回最终方案的 solution 路径；有方案产物时按版本号对齐模型，缺失返回 None。

    strict=False（默认，兼容旧调用）：旧口径在同版本号匹配不到方案时会**静默回退**
      到别的 run 的方案（串版本来源），仅用于旧口径对照。
    strict=True：按 run 记录严格关联，只返回与 model 同 run 的方案；拿不到返回 None。
    """
    if strict:
        delivered = find_delivered_version(round_dir, case_id, arm)
        return delivered.solution_path if delivered.delivered else None
    arm_dir = os.path.join(round_dir, case_id, arm)
    candidates = glob.glob(os.path.join(arm_dir, "evidence", "solution_*.json"))
    if not candidates:
        candidates = glob.glob(os.path.join(round_dir, case_id, "evidence", "solution_*.json"))
    if not candidates:
        return None
    if revision is not None:
        same = [p for p in candidates if f"_r{revision:03d}_" in os.path.basename(p)]
        if same:
            candidates = same
    return max(candidates, key=lambda p: (_model_revision(p), os.path.getmtime(p)))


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


def render_item(round_dir, case_id, arm, out_dir, scale=14, mode="pieces", strict=True):
    """渲染单件四视图拼图；返回清单条目（失败如实记录 reason）。

    mode="pieces"（默认）：按最终 solution 的实际零件位置/方向/颜色渲染成品图
    （需求 §4.3：仅有体素预览不能替代成品图）；无方案产物时自动退回体素渲染。
    mode="voxels"：沿用旧的体素预览（对照用）。

    strict=True（默认）：按 run 记录严格关联最终交付版本（model 与 solution 必须
    来自同一个 run）；拿不到唯一可交付版本时如实记 reason 并跳过，绝不渲染跨 run
    的串版本图。strict=False 走旧口径（仅用于对照排查）。
    """
    from legogod.render import compose_sheet, render_views
    entry = {"case": case_id, "arm": arm, "round": round_dir,
             "modelPath": None, "revision": None, "runId": None, "solutionPath": None,
             "sheet": None, "views": {}, "ok": False, "error": None, "mode": mode,
             "strict": bool(strict)}
    if strict:
        delivered = find_delivered_version(round_dir, case_id, arm)
        if not delivered.delivered:
            entry["error"] = f"无法严格关联交付版本：{delivered.reason}"
            entry["reason"] = delivered.reason
            entry["sameRun"] = None
            return entry
        model_path = delivered.model_path
        solution_path = delivered.solution_path
        revision = delivered.revision
        run_id = delivered.run_id
        entry["sameRun"] = True
    else:
        model_path, revision = find_final_model(round_dir, case_id, arm)
        solution_path = find_final_solution(round_dir, case_id, arm, revision)
        run_id = None
        model_run = _artifact_run_id(model_path) if model_path else None
        solution_run = _artifact_run_id(solution_path) if solution_path else None
        entry["sameRun"] = bool(model_run and solution_run and model_run == solution_run)
    entry["modelPath"] = model_path
    entry["revision"] = revision
    entry["runId"] = run_id
    entry["solutionPath"] = solution_path
    entry["modelRunId"] = _artifact_run_id(model_path) if model_path else None
    entry["solutionRunId"] = _artifact_run_id(solution_path) if solution_path else None
    if not model_path:
        entry["error"] = "未找到最终 model 产物"
        return entry
    try:
        with open(model_path, encoding="utf-8") as f:
            model = json.load(f)
        prefix = f"{case_id}_{arm}"
        work = os.path.join(out_dir, "_views", prefix)
        os.makedirs(work, exist_ok=True)
        solution = None
        if solution_path:
            try:
                with open(solution_path, encoding="utf-8") as f:
                    solution = json.load(f)
            except Exception as exc:  # noqa: BLE001 - 方案读不到时的处理分严格/宽松两种口径
                if strict:
                    entry["error"] = f"交付方案读取失败（{type(exc).__name__}: {exc}）"
                    return entry
                solution = None
        if mode == "pieces" and solution:
            from legogod.render_pieces import render_views_pieces
            views = render_views_pieces(model, solution, out_dir=work, scale=scale,
                                        name_prefix=prefix)
        else:
            views = render_views(model, None, out_dir=work, scale=scale, name_prefix=prefix)
        sheet = compose_sheet(list(views.values()), os.path.join(out_dir, f"{prefix}_views.png"))
        entry.update({"ok": True, "sheet": os.path.abspath(sheet),
                      "views": {k: os.path.abspath(v) for k, v in views.items()},
                      "name": model.get("name"), "voxels": model.get("totalVoxels"),
                      "parts": len(model.get("parts") or []),
                      "bricks": len((solution or {}).get("steps") or []),
                      "solutionPath": solution_path,
                      "renderMode": "pieces" if (mode == "pieces" and solution) else "voxels",
                      "grid": model.get("grid")})
    except Exception as exc:  # noqa: BLE001 - 单件渲染失败不影响其他条目
        entry["error"] = f"{type(exc).__name__}: {exc}"
    return entry


# ================================================================ 版本关联自检
def iter_round_arms(round_dir):
    """遍历轮次目录下的 (case, arm)：只认含 evidence 目录的臂；旧轮次扁平证据目录按单臂处理。"""
    out = []
    if not os.path.isdir(round_dir):
        return out
    for case_id in sorted(os.listdir(round_dir)):
        case_dir = os.path.join(round_dir, case_id)
        if not os.path.isdir(case_dir):
            continue
        arms = []
        for arm in sorted(os.listdir(case_dir)):
            arm_dir = os.path.join(case_dir, arm)
            if os.path.isdir(arm_dir) and os.path.isdir(os.path.join(arm_dir, "evidence")):
                arms.append(arm)
        if arms:
            out.append((case_id, arms))
        elif os.path.isdir(os.path.join(case_dir, "evidence")):
            out.append((case_id, [""]))
    return out


def _legacy_selection(round_dir, case_id, arm):
    """旧口径（版本号 + 修改时间、不分 run）的选择结果，仅用于修复前后对照。"""
    model_path, revision = find_final_model(round_dir, case_id, arm)
    solution_path = find_final_solution(round_dir, case_id, arm, revision)
    model_run = _artifact_run_id(model_path) if model_path else None
    solution_run = _artifact_run_id(solution_path) if solution_path else None
    return {
        "modelPath": _rel(model_path), "solutionPath": _rel(solution_path),
        "revision": revision,
        "modelRunId": model_run, "solutionRunId": solution_run,
        "sameRun": bool(model_run and solution_run and model_run == solution_run),
        "crossRun": bool(model_run and solution_run and model_run != solution_run),
    }


def _case_record_run_id(round_dir, case_id, arm):
    """案例记录（<case>/<arm>/<case>.json）里记录的最终 runId；取不到返回 None。"""
    candidates = []
    if arm:
        candidates.append(os.path.join(round_dir, case_id, arm, f"{case_id}.json"))
    candidates.append(os.path.join(round_dir, case_id, f"{case_id}.json"))
    for path in candidates:
        data = _load_json(path)
        if isinstance(data, dict) and (data.get("runId") or data.get("run_id")):
            return str(data.get("runId") or data.get("run_id"))
    return None


def check_links(round_dir, json_out=None, printer=print):
    """逐题核对 model/solution 是否来自同一 run；返回报告字典（也是验收证据）。"""
    items = []
    for case_id, arms in iter_round_arms(round_dir):
        for arm in arms:
            delivered = find_delivered_version(round_dir, case_id, arm)
            legacy = _legacy_selection(round_dir, case_id, arm)
            model_run = _artifact_run_id(delivered.model_path) if delivered.model_path else None
            solution_run = _artifact_run_id(delivered.solution_path) if delivered.solution_path else None
            same_run = bool(model_run and solution_run and model_run == solution_run)
            record_run_id = _case_record_run_id(round_dir, case_id, arm)
            items.append({
                "case": case_id, "arm": arm,
                "delivered": bool(delivered.delivered),
                "runId": delivered.run_id,
                "revision": delivered.revision,
                "modelPath": _rel(delivered.model_path),
                "solutionPath": _rel(delivered.solution_path),
                "modelRunId": model_run, "solutionRunId": solution_run,
                "sameRun": same_run if delivered.delivered else None,
                "reason": delivered.reason or None,
                "caseRecordRunId": record_run_id,
                "caseRecordMatch": (bool(record_run_id) and record_run_id == delivered.run_id)
                                   if delivered.delivered else None,
                "legacy": legacy,
            })
    summary = {
        "total": len(items),
        "delivered": sum(1 for i in items if i["delivered"]),
        "skipped": sum(1 for i in items if not i["delivered"]),
        "sameRun": sum(1 for i in items if i["delivered"] and i["sameRun"]),
        "crossRun": sum(1 for i in items if i["delivered"] and not i["sameRun"]),
        "legacyCrossRun": sum(1 for i in items if i["legacy"]["crossRun"]),
        "caseRecordMismatch": sum(1 for i in items if i["caseRecordMatch"] is False),
    }
    report = {
        "schemaVersion": LINKS_SCHEMA,
        "generatedAt": _now_iso(),
        "round": _rel(round_dir),
        "rule": "只认 run 记录里交付成功（ok 为真 + artifacts 同时含 model_rNNN/solution_rNNN）"
                "的版本；model 与 solution 必须来自同一 run；同臂多个交付成功 run 取 revision 最大",
        "summary": summary,
        "items": items,
    }
    _print_links(report, printer)
    if json_out:
        _write_json(json_out, report)
        printer(f"[shape-views][links] 报告已写出：{_rel(os.path.abspath(json_out))}")
    return report


def _print_links(report, printer=print):
    """逐题打印 (case, arm, run_id, revision, model, solution, 同 run, 交付成功)。"""
    printer(f"[shape-views][links] 轮次 {report['round']}")
    for item in report["items"]:
        printer("  {case}:{arm}  run={run} rev={rev} delivered={d} sameRun={s} "
                "model={m} solution={sol}".format(
                    case=item["case"], arm=item["arm"],
                    run=item["runId"] or "-",
                    rev=f"r{item['revision']:03d}" if isinstance(item["revision"], int) else "-",
                    d="Y" if item["delivered"] else "N",
                    s=("Y" if item["sameRun"] else "N") if item["sameRun"] is not None else "-",
                    m=os.path.basename(item["modelPath"]) if item["modelPath"] else "-",
                    sol=os.path.basename(item["solutionPath"]) if item["solutionPath"] else "-"))
        if not item["delivered"] and item["reason"]:
            printer(f"      reason: {item['reason']}")
        if item["caseRecordMatch"] is False:
            printer(f"      warn: 案例记录 runId={item['caseRecordRunId']} 与严格关联选中的 "
                    f"run={item['runId']} 不一致")
    summary = report["summary"]
    printer(f"[shape-views][links] 合计 {summary['total']} 题：交付 {summary['delivered']}，"
            f"未交付 {summary['skipped']}，同 run {summary['sameRun']}/{summary['delivered']}，"
            f"串版本 {summary['crossRun']}（旧口径会串 {summary['legacyCrossRun']}）")
    for item in report["items"]:
        legacy = item["legacy"]
        if legacy["crossRun"]:
            printer(f"      [旧口径串版本] {item['case']}:{item['arm']} "
                    f"model={legacy['modelRunId']} + solution={legacy['solutionRunId']}")


def _now_iso():
    """当前本地时间（ISO，秒精度）。"""
    import datetime
    return datetime.datetime.now().isoformat(timespec="seconds")


def _write_json(path, data):
    """写 JSON（UTF-8、2 空格缩进、LF）；自动建父目录。"""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="典型多视图渲染（四视图拼图，供报告/盲评材料复用）")
    ap.add_argument("--round", required=True, help="轮次证据目录（如 artifacts/e2e-20/shape-baseline-m）")
    ap.add_argument("--items", help="CASE:ARM 列表，逗号分隔，如 M04:fast,M11:fidelity")
    ap.add_argument("--out", help="输出目录（PNG + views-manifest.json）")
    ap.add_argument("--scale", type=int, default=14)
    ap.add_argument("--mode", choices=("pieces", "voxels"), default="pieces",
                    help="渲染方式：pieces=按最终方案渲染成品图（默认）；voxels=体素预览")
    ap.add_argument("--check-links", action="store_true",
                    help="版本关联自检：逐题核对 model/solution 是否来自同一 run（不渲染）")
    ap.add_argument("--json", dest="json_out", default=None,
                    help="自检结果 JSON 输出路径（配合 --check-links）")
    args = ap.parse_args(argv)
    round_dir = os.path.abspath(args.round)
    if args.check_links:
        report = check_links(round_dir, json_out=args.json_out)
        summary = report["summary"]
        return 0 if summary["crossRun"] == 0 else 2
    if not args.items or not args.out:
        ap.error("--items 与 --out 为必填（--check-links 模式除外）")
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    entries = [render_item(round_dir, case, arm, out_dir, scale=args.scale, mode=args.mode)
               for case, arm in parse_items(args.items)]
    manifest = {"round": round_dir, "items": entries, "mode": args.mode,
                "ok": sum(1 for e in entries if e["ok"]), "total": len(entries),
                "note": "四视图=正视图/侧视图/俯视图/等轴测图，同规格 scale 渲染；"
                        "mode=pieces 时几何与颜色取自最终 solution 的实际零件摆放；"
                        "默认按 run 记录严格关联（model 与 solution 必须同一 run），"
                        "拿不到唯一可交付版本即跳过并记原因，不渲染串版本图；"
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
