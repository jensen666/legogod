# -*- coding: utf-8 -*-
"""生成质量评价体系：指标抽取、汇总、合格判定与同题配对（方案 02）。

以“用户发起的一次任务”为单位（一个单例记录 / 一个 run 交付），只读轮次证据，不调用模型、不伪造分数：
  1. 数字可拼装性 = 统一校验重算通过 ∧ 最终门禁重放通过 ∧ 版本与哈希一致 ∧ 步骤可读
     ∧ 3D 产物可读（最终 model JSON + viz HTML）；任一不满足或证据缺失即不合格。
  2. 主体辨识度 / 美观度 = 3 人盲评（预设“盲评可接受主体名称”≥2 人命中；美观度 1–5 取中位数）。
     本轮未执行盲评：一律标“待盲评/不可判定”，不补 0、不用高保真自带模型评分代替。
  3. 需求还原度 = 原 `requirement_tier` 全部通过；另报“仅部位与几何特征通过数”（排除块数规模项），
     把“仅块数不达标”与“造型/部位/几何不达标”分开计数。
  4. 块数偏差 = 实际/目标/`abs(实际-目标)/目标`；保留 `实际/目标 >= 0.5` 冻结门槛但不把过线当接近目标。
  5. 耗时与成本 = 全部任务端到端 P50/P90、各阶段耗时、draw/评审/修订/LLM/图像/Mesh 请求数、
     用量与总费用；图像、Mesh、重试、保底均计入，无法获得时标未知（不按 0 比较）。
  6. 合格判定 = 数字可拼装性 ∧ 主体辨识度 ∧ 需求还原度；缺盲评时合格数标“不可判定（缺盲评）”。

复用于三类轮次：基线（M20 × fast/fidelity）、路线初筛（6 题 × 路线）、冻结确认（M20+R10 × A/候选）。
兼容 run 记录新增可选字段（缺失降级为未知，不伪造）：`shapeRoute`、`usage`、`llmCalls`、
`routeExperiment`（D 参考图/视觉 meta、E 未验证 meta）；旧记录无这些字段时按历史口径读取并标未知。

用法：
    python -m tools.shape_eval --round <轮次目录> [--default-route A] [--blind <盲评.json>]
        [--json-out <out.json>] [--label <标签>]
    python -m tools.shape_eval --round artifacts/e2e-20/20261114-1332-mode20-paired \
        --default-route A --trial --out <试算.md>
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:  # 私有部署可覆盖默认输出目录；公开版无此模块时用中性默认
    from tools import _private_config
except Exception:  # noqa: BLE001
    _private_config = None

from legogod.run_observability import extract_usage_cost  # noqa: E402
from legogod.validate import validate_solution  # noqa: E402
from legogod.workflow_artifacts import model_hash  # noqa: E402
from tools.e2e_assert import draw_request_count, final_gate_state  # noqa: E402
from tools.e2e_assert_mode20 import check_objects_m  # noqa: E402
from tools.e2e_assert_r import check_objects_r  # noqa: E402
from tools.e2e_cases_mode20 import M_CASES, M_TARGET_TOLERANCE, find_m_case  # noqa: E402
from tools.e2e_cases_r import R_CASES, R_TARGET_TOLERANCE, find_r_case  # noqa: E402
from tools.e2e_mode20_report import percentile  # noqa: E402
from tools.shape_manifest import (  # noqa: E402
    BLIND_ACCEPTABLE_SUBJECTS, CASE_SET_ID, FROZEN_ON, compute_assertion_version,
)

SCHEMA_VERSION = "shape-eval/1"
TRIAL_MD = getattr(_private_config, "TRIAL_MD", "") or os.path.join(
    ROOT, "artifacts", "shape-eval", "trial.md")
SKIP_JSON = {"summary.json", "environment.json", "mode20-comparison.json", "round-summary.json"}
CASE_RE = re.compile(r"^([MR])(\d{2})$")
ROUTES = ("A", "B", "C", "D", "E")
MODE_ORDER = {"fast": 0, "fidelity": 1}
GROUP_ORDER = {"M-简单": 0, "M-复杂": 1, "R-压力复核": 2}
# 3 件历史试算：角色、选例与选择依据（生成时按机器判定条件校验角色，不满足即拒绝出文档）。
TRIAL_SELECTION = [
    {"case": "M17", "arm": "fast", "role": "成功",
     "reason": "快速模式复杂题：需求断言全过、交付 322 块（目标 260）；数字可拼装与需求还原均满足，"
               "因本轮未盲评，合格判定应为“不可判定（缺盲评）”；同时块数偏差 +23.85%，用于说明“过线≠接近目标”。"},
    {"case": "M09", "arm": "fast", "role": "仅块数不达标",
     "reason": "快速模式简单题：需求失败项唯一为“实际 47 / 目标 100 = 47.0% < 50%”，部位与几何特征全部通过，"
               "属“仅规模不达标”而非造型失败；同题高保真 0.55 达标且断言通过，可作对照。"},
    {"case": "M11", "arm": "fast", "role": "未交付",
     "reason": "快速模式复杂题：求解阶段 disconnected 硬失败（无最终 solution/md/viz），仅留模型初稿与 run 记录；"
               "用于验证未交付任务计入分母、判不合格、不编造视觉分与费用。"},
]


# ================================================================ 基础小工具
def _load_json(path, default=None):
    """读取 JSON；缺失/损坏返回 default（不抛异常）。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _rel(path, root=ROOT):
    """转为相对仓库根的 POSIX 路径（便于文档复核）。"""
    if not path:
        return None
    try:
        return os.path.relpath(os.path.abspath(path), root).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _num(value):
    """转 float；布尔/非数值返回 None。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value):
    """转 int；布尔/非数值返回 None。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _first(*values):
    """返回第一个非 None 值。"""
    for value in values:
        if value is not None:
            return value
    return None


def _norm_rev(value):
    """版本号归一为 rNNN（兼容 int / 'r3' / 'r003'）。"""
    if isinstance(value, int) and not isinstance(value, bool):
        return f"r{value:03d}"
    text = str(value or "").strip()
    if re.match(r"^[rR]\d+$", text):
        return f"r{int(text[1:]):03d}"
    return text or None


def _quantiles(values):
    """{n, p50, p90}；忽略 None/非数值，空集返回 n=0。"""
    clean = [v for v in (_num(x) for x in values) if v is not None]
    if not clean:
        return {"n": 0, "p50": None, "p90": None}
    return {"n": len(clean), "p50": round(percentile(clean, 0.5), 2),
            "p90": round(percentile(clean, 0.9), 2)}


def _round(value, ndigits=4):
    return None if value is None else round(float(value), ndigits)


def _line_of(path, needle):
    """返回文件里首个包含 needle 的 1-based 行号；找不到返回 None（试算文档复核用）。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for lineno, line in enumerate(f, 1):
                if needle in line:
                    return lineno
    except OSError:
        pass
    return None


def _line_of_from(path, needle, start=1):
    """从 start 行起查找首个包含 needle 的行号（用于限定断言区段）。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for lineno, line in enumerate(f, 1):
                if lineno >= start and needle in line:
                    return lineno
    except OSError:
        pass
    return None


def _norm_subject(text):
    """主体名归一：去空白/标点，转小写。"""
    return re.sub(r"[\s，。,.、;；:：!！?？\"'“”‘’()（）【】\[\]《》<>—\-_/\\]+", "", str(text or "")).lower()


def _subject_match(written, acceptable):
    """盲评主体匹配：归一后相等或互相包含（均至少 2 字）。"""
    w, a = _norm_subject(written), _norm_subject(acceptable)
    return len(w) >= 2 and len(a) >= 2 and (w == a or w in a or a in w)


# ================================================================ 案例与发现
def _specs():
    """M/R 案例规格表（直接取冻结单源，不复制原文/阈值）。"""
    specs = {}
    for case in M_CASES:
        specs[case["id"]] = {"id": case["id"], "set": "M", "spec": case,
                             "group": f"M-{case['tier']}", "tier": case["tier"],
                             "target": int(case["target_blocks"]),
                             "tolerance": M_TARGET_TOLERANCE,
                             "names": BLIND_ACCEPTABLE_SUBJECTS[case["id"]]}
    for case in R_CASES:
        specs[case["id"]] = {"id": case["id"], "set": "R", "spec": case, "group": "R-压力复核",
                             "tier": "压力复核", "target": int(case["target_blocks"]),
                             "tolerance": R_TARGET_TOLERANCE,
                             "names": BLIND_ACCEPTABLE_SUBJECTS[case["id"]]}
    return specs


def discover_round(round_dir):
    """发现轮次内所有任务单例（兼容 <CASE>/<arm>/<CASE>.json 与扁平 <CASE>.json）。"""
    round_dir = os.path.abspath(round_dir)
    env = _load_json(os.path.join(round_dir, "environment.json")) or {}
    specs = _specs()
    entries = []
    for path in sorted(glob.glob(os.path.join(round_dir, "**", "*.json"), recursive=True)):
        parts = os.path.relpath(path, round_dir).replace("\\", "/").split("/")
        if "evidence" in parts or parts[-1] in SKIP_JSON:
            continue
        data = _load_json(path)
        if not isinstance(data, dict):
            continue
        cid = str(data.get("case") or "").strip().upper()
        if not CASE_RE.match(cid) or cid not in specs:
            continue
        # 只认规范记录文件名 <CASE>.json：同目录下的辅助文件（如离线补算结果
        # assertion-eval.json、环境类复跑归档 *_attemptN_infra.json）不是任务单例。
        if parts[-1] != f"{cid}.json":
            continue
        if not any(k in data for k in ("assertion", "result", "runRecord", "runId", "taskOk", "outcome")):
            continue
        parent = os.path.dirname(path)
        arm = data.get("arm") or (os.path.basename(parent) if os.path.abspath(parent) != round_dir else None)
        entries.append({"case": cid, "arm": str(arm) if arm else None, "path": path, "data": data})
    entries.sort(key=lambda e: (e["case"], str(e["arm"] or ""), e["path"]))
    return entries, env


# ================================================================ 字段解析（路线/模式/证据）
def _route_of(rec, result, runrecord, arm, default_route):
    """解析路线：shapeRoute（核对值）优先于 routeCheck/runRecord/route 字段与臂名；缺省用 --default-route。"""
    cands = []

    def add(src, val):
        text = str(val or "").strip().upper()
        if text:
            cands.append((src, text))

    add("record.shapeRoute", rec.get("shapeRoute"))
    rc = rec.get("routeCheck") if isinstance(rec.get("routeCheck"), dict) else {}
    seen = rc.get("seen") if isinstance(rc.get("seen"), dict) else {}
    for key in ("run", "job", "result"):
        add(f"routeCheck.seen.{key}", seen.get(key))
    add("result.shapeRoute", result.get("shapeRoute"))
    add("runRecord.shapeRoute", runrecord.get("shapeRoute") if isinstance(runrecord, dict) else None)
    meta = runrecord.get("routeExperiment") if isinstance(runrecord, dict) else None
    if not isinstance(meta, dict):
        meta = rec.get("routeExperiment") if isinstance(rec.get("routeExperiment"), dict) else {}
    add("routeExperiment.route", meta.get("route"))
    add("record.route", rec.get("route"))
    if arm:
        m = re.match(r"^(?:route[-_]?)?([A-E])(?:[-_].*)?$", str(arm).strip().upper())
        if m:
            add("arm", m.group(1))
    valid = [(src, val) for src, val in cands if val in ROUTES]
    if valid:
        source, route = valid[0]
        conflict = sorted({val for _, val in valid})
        return route, source, (conflict if len(conflict) > 1 else [])
    if default_route:
        return str(default_route).upper(), "round_override", []
    return "未知", None, []


def _mode_outcome(rec, result, runrecord, arm, run_route_meta):
    """解析请求模式/结果四态/交付模式，并标出保底与不一致。"""
    mode = _first(rec.get("mode"), result.get("mode"),
                  runrecord.get("mode") if isinstance(runrecord, dict) else None)
    if mode:
        mode = str(mode).strip().lower()
    if not mode and arm:
        tail = str(arm).lower().rsplit("-", 1)[-1]
        mode = tail if tail in ("fast", "fidelity") else None
    mode = mode if mode in ("fast", "fidelity") else "未知"
    outcome = _first(rec.get("outcome"), result.get("outcome"))
    task_ok = bool(rec.get("taskOk")) if "taskOk" in rec else bool(result.get("ok"))
    if not outcome:
        outcome = "success" if task_ok else "failed"
    delivery = None
    if outcome in ("fidelity_success", "fidelity_degraded"):
        delivery = "fidelity"
    elif outcome in ("fast_success", "fast_fallback"):
        delivery = "fast"
    run_mode = runrecord.get("mode") if isinstance(runrecord, dict) else None
    run_mode = str(run_mode).strip().lower() if run_mode else None
    return mode, outcome, task_ok, delivery, run_mode


def _failure_of(rec, result, runrecord):
    """提取失败类别/阶段/信息（任务失败时用于单列原因）。"""
    for obj in (result.get("failure"), runrecord.get("failure") if isinstance(runrecord, dict) else None,
                rec.get("failure")):
        if isinstance(obj, dict):
            inner = obj.get("failure") if isinstance(obj.get("failure"), dict) else {}
            kind = obj.get("kind") or inner.get("kind")
            stage = obj.get("stage") or inner.get("stage")
            message = obj.get("message") or inner.get("message") or (result.get("error") or "")
            info = obj.get("info") if isinstance(obj.get("info"), dict) else {}
            return {"kind": kind, "stage": stage, "message": str(message or "")[:300],
                    "notes": info.get("notes") or (inner.get("info") or {}).get("notes")}
    error = _first(result.get("error"), rec.get("error"), runrecord.get("error") if isinstance(runrecord, dict) else None)
    return {"kind": None, "stage": None, "message": str(error)[:300] if error else None, "notes": None}


def _collect_runs(rec, result, runrecord, case_dir, root, run_id):
    """收集本任务各次尝试的 run 记录：优先 evidence/run_*.json，其次 artifacts/run_*.json、case.runRecord。"""
    ev = os.path.join(case_dir, "evidence")
    detail = result.get("attempts_detail") or (runrecord.get("attempts_detail") if isinstance(runrecord, dict) else None) or []
    ids = [str(a.get("run_id")) for a in detail if isinstance(a, dict) and a.get("run_id")]
    if run_id:
        ids.append(str(run_id))
    runs = {}
    for rid in dict.fromkeys(ids):
        cand = os.path.join(ev, f"run_{rid}.json")
        data = _load_json(cand)
        if isinstance(data, dict):
            runs[rid] = {"record": data, "path": cand, "source": "evidence"}
            continue
        if rid == str(run_id) and isinstance(runrecord, dict) and runrecord:
            runs[rid] = {"record": runrecord, "path": None, "source": "case.runRecord"}
            continue
        cand = os.path.join(root, "artifacts", f"run_{rid}.json")
        data = _load_json(cand)
        if isinstance(data, dict):
            runs[rid] = {"record": data, "path": cand, "source": "artifacts"}
    return runs, list(dict.fromkeys(ids))


def _find_any(names, dirs):
    """在候选目录里找首个存在的文件。"""
    for name in names:
        if not name:
            continue
        for d in dirs:
            path = os.path.join(d, name)
            if os.path.isfile(path):
                return path
    return None


def _artifacts_of(rec, result, runrecord, case_dir, root, run_id):
    """解析最终版本的 model/solution/md/viz 文件路径（版本取记录 revision）。"""
    ev = os.path.join(case_dir, "evidence")
    base_dirs = [ev, case_dir, os.path.join(root, "artifacts")]
    rev = _norm_rev(_first(runrecord.get("revision") if isinstance(runrecord, dict) else None,
                           result.get("revision"), rec.get("revision")))
    arts = runrecord.get("artifacts") if isinstance(runrecord, dict) and isinstance(runrecord.get("artifacts"), dict) else {}
    names = {
        "model": [arts.get(f"model_{rev}"), result.get("model_path")],
        "solution": [arts.get(f"solution_{rev}"), result.get("solution_path")],
        "md": [arts.get(f"md_{rev}"), result.get("md_path")],
        "viz": [arts.get(f"viz_{rev}"), result.get("viz_file")],
    }
    dirs = {"model": base_dirs, "solution": base_dirs, "md": base_dirs,
            "viz": [ev, case_dir, os.path.join(root, "artifacts", "viz"), os.path.join(root, "artifacts")]}
    found = {kind: _find_any(names[kind], dirs[kind]) for kind in names}
    # 兜底：evidence 中按 run_id 匹配最终 revision 的产物（记录缺 artifacts 字段时）
    if run_id:
        if not found["model"]:
            for cand in sorted(glob.glob(os.path.join(ev, f"model_*_{run_id}.json"))):
                m = _load_json(cand) or {}
                if _norm_rev(m.get("revision")) == rev:
                    found["model"] = cand
                    break
        if not found["solution"]:
            for cand in sorted(glob.glob(os.path.join(ev, f"solution_*_{run_id}.json"))):
                s = _load_json(cand) or {}
                if _norm_rev(s.get("revision")) == rev:
                    found["solution"] = cand
                    break
    return {"revision": rev, "paths": found, "run_id": run_id,
            "declared": {k: [n for n in v if n] for k, v in names.items()}}


# ================================================================ 数字可拼装性
def _digital_block(task, recorded_validation_ok):
    """数字可拼装性五项：统一校验、最终门禁重放、版本与哈希、步骤可读、3D 产物可读。"""
    blank = {
        "unified_validation": {"ok": False, "errors": []},
        "final_gate_replay": {"ok": False, "source": None, "errors": []},
        "version_hash": {"ok": False, "errors": [], "details": {}},
        "steps_readable": {"ok": False, "errors": [], "details": {}},
        "model_3d_readable": {"ok": False, "errors": [], "details": {}},
    }
    reasons = []
    if not task["delivered"]:
        reason = task["undeliveredReason"] or "未交付（无最终产物）"
        for key in blank:
            if key == "final_gate_replay":
                blank[key]["errors"] = [reason]
            elif key == "unified_validation":
                blank[key]["errors"] = [reason]
            else:
                blank[key]["errors"] = [reason]
        return {"ok": False, "evaluated": False, "checks": blank, "reasons": [reason]}
    model, solution = task["_model"], task["_solution"]
    runrecord = task["_runrecord"] or {}
    result = task["_result"]
    # 1) 统一校验：按同一模型重算（不信任 solution 缓存）
    v_ok, v_errs = False, []
    try:
        report = validate_solution(model, solution)
        v_ok = bool(report.get("ok"))
        v_errs = [str(e) for e in (report.get("errors") or [])][:5]
    except Exception as exc:  # noqa: BLE001 - 产物异常必须判失败
        v_errs = [f"统一校验执行异常：{type(exc).__name__}: {exc}"]
    blank["unified_validation"].update({"ok": v_ok, "recomputed": v_ok, "recorded": recorded_validation_ok,
                                        "errors": [] if v_ok else (v_errs or ["统一校验未通过"])})
    # 2) 最终门禁重放：只认 replay 结论；缺失/未知不算通过
    gate_record = runrecord if "finalGateReplay" in runrecord else (
        result if "finalGateReplay" in result else (task["_caseRecord"] if "finalGateReplay" in task["_caseRecord"] else {}))
    src, gate_ok, gate_errs = final_gate_state(gate_record)
    replay_ok = src == "replay" and gate_ok is True
    g_errs = []
    if gate_ok is False:
        g_errs = [str(e) for e in gate_errs][:5] or ["最终门禁重放未通过"]
    elif not replay_ok:
        g_errs = ["缺少可用的最终门禁重放结果（finalGateReplay），证据不完整"]
    blank["final_gate_replay"].update({"ok": replay_ok, "source": src, "errors": g_errs})
    # 3) 版本与哈希一致性
    details, v_errors = {}, []
    mh = model_hash(model)
    rev_rec = _norm_rev(_first(runrecord.get("revision"), result.get("revision"), task["_caseRecord"].get("revision")))
    rev_model = _norm_rev(model.get("revision"))
    rev_sol = _norm_rev(solution.get("revision"))
    rc = runrecord.get("revisionChain") or []
    rc_last = rc[-1] if isinstance(rc, list) and rc and isinstance(rc[-1], dict) else {}
    reviewed = runrecord.get("reviewedModelHash") or result.get("reviewedModelHash")
    final_m = runrecord.get("finalModelHash") or result.get("finalModelHash")
    details.update({
        "recordRevision": rev_rec, "modelRevision": rev_model, "solutionRevision": rev_sol,
        "computedModelHash": mh, "solutionModelHash": solution.get("modelHash"),
        "resultModelHash": result.get("model_hash"),
        "revisionChainLastHash": rc_last.get("modelHash"),
        "recordFinalModelHash": final_m, "reviewedModelHash": reviewed,
        "versionOverwriteCount": runrecord.get("versionOverwriteCount"),
        "reviewStale": runrecord.get("reviewStale"),
        "finalModelHashRule": "run 记录 finalModelHash 为运行期内存模型哈希（不含版本字段），"
                              "仅用于评审过期判断；文件哈希一致性以 solution.modelHash、"
                              "result.model_hash、revisionChain 与实算 model_hash 为准。",
    })
    if not rev_rec or rev_model != rev_rec or rev_sol != rev_rec:
        v_errors.append(f"版本不一致：记录 {rev_rec} / 模型 {rev_model} / 方案 {rev_sol}")
    if solution.get("modelHash") != mh:
        v_errors.append("方案 modelHash 与最终模型实算哈希不一致")
    if result.get("model_hash") and result.get("model_hash") != mh:
        v_errors.append("result.model_hash 与最终模型实算哈希不一致")
    if rc_last:
        if _norm_rev(rc_last.get("revision")) != rev_rec:
            v_errors.append(f"revisionChain 末项版本 {rc_last.get('revision')} != 记录版本 {rev_rec}")
        if rc_last.get("modelHash") != mh:
            v_errors.append("revisionChain 末项 modelHash 与最终模型实算哈希不一致")
    overwrites = runrecord.get("versionOverwriteCount")
    if isinstance(overwrites, int) and not isinstance(overwrites, bool) and overwrites > 0:
        v_errors.append(f"版本覆盖 {overwrites} 次（版本/哈希一致性退化）")
    if runrecord.get("reviewStale") is True:
        v_errors.append("评审已过期（reviewStale=true，评审稿与终稿哈希不一致）")
    if reviewed and final_m and reviewed != final_m:
        v_errors.append("评审哈希与终稿哈希不一致（reviewedModelHash != finalModelHash）")
    desc = _first(runrecord.get("desc"), result.get("desc"), task["_caseRecord"].get("desc"))
    desc_ok = None if desc is None else (desc == task["spec"]["desc"])
    details["descFrozen"] = desc_ok
    if desc_ok is False:
        v_errors.append("运行记录需求原文与冻结清单原文不一致（证据不可归属/跑中改题）")
    blank["version_hash"].update({"ok": not v_errors, "errors": v_errors, "details": details})
    # 4) 步骤可读：solution.steps 非空 + 拼装步骤 md 可读
    steps = solution.get("steps") if isinstance(solution.get("steps"), list) else []
    md_path = task["_artifacts"]["paths"].get("md")
    md_lines, s_errors = 0, []
    if not steps:
        s_errors.append("最终方案 steps 为空")
    if not md_path:
        s_errors.append("拼装步骤 md 缺失（证据不完整）")
    else:
        try:
            with open(md_path, encoding="utf-8", errors="replace") as f:
                md_lines = sum(1 for _ in f)
            if md_lines <= 0:
                s_errors.append("拼装步骤 md 为空文件")
        except OSError as exc:
            s_errors.append(f"拼装步骤 md 不可读：{exc}")
    blank["steps_readable"].update({"ok": not s_errors, "errors": s_errors,
                                    "details": {"steps": len(steps), "mdPath": _rel(md_path),
                                                "mdLines": md_lines}})
    # 5) 3D 产物可读：最终 model JSON 结构有效 + viz HTML 可读
    m_path = task["_artifacts"]["paths"].get("model")
    v_path = task["_artifacts"]["paths"].get("viz")
    m_errors, layers = [], []
    layers = model.get("layers") if isinstance(model.get("layers"), list) else []
    if not m_path:
        m_errors.append("最终 model JSON 缺失（证据不完整）")
    if not layers or not any((layer or {}).get("rows") for layer in layers if isinstance(layer, dict)):
        m_errors.append("最终 model JSON 缺少有效 layers/rows（3D 产物不可读）")
    viz_bytes = 0
    if not v_path:
        m_errors.append("3D 可视化产物（viz HTML）缺失（证据不完整）")
    else:
        try:
            with open(v_path, "rb") as f:
                head = f.read(4096)
                viz_bytes = os.path.getsize(v_path)
            if viz_bytes <= 0 or b"<" not in head:
                m_errors.append("3D 可视化 HTML 为空或非 HTML")
        except OSError as exc:
            m_errors.append(f"3D 可视化产物不可读：{exc}")
    blank["model_3d_readable"].update({"ok": not m_errors, "errors": m_errors, "details": {
        "modelPath": _rel(m_path), "vizPath": _rel(v_path), "layers": len(layers),
        "totalVoxels": model.get("totalVoxels"), "vizBytes": viz_bytes,
        "vizSource": "evidence" if v_path and os.path.dirname(v_path).startswith(os.path.join(ROOT, "artifacts", "viz")) else None}})
    for key, item in blank.items():
        if not item["ok"]:
            reasons.extend(f"{key}：{e}" for e in (item["errors"] or ["未通过"]))
    return {"ok": all(item["ok"] for item in blank.values()), "evaluated": True,
            "checks": blank, "reasons": reasons}


# ================================================================ 需求还原度 / 块数 / 断言重放
def _assertion_metrics(task):
    """重放冻结断言（优先）；失败/无产物时退回记录内断言 metrics。返回 (metrics, source, replay, error)。"""
    recorded = ((task["_caseRecord"].get("assertion") or {}).get("metrics"))
    recorded = recorded if isinstance(recorded, dict) else None
    if not task["delivered"]:
        return None, "undelivered", None, None
    try:
        fn = check_objects_m if task["set"] == "M" else check_objects_r
        _errs, fresh = fn(task["_runrecord"] or {}, task["_model"], task["_solution"], task["spec"])
    except BaseException as exc:  # noqa: BLE001 - 断言重放失败必须可读
        fresh = None
        err = f"{type(exc).__name__}: {exc}"
        return (recorded, "recorded", None, err) if recorded else (None, "none", None, err)
    replay = None
    if recorded is not None:
        replay = (_req_ok(recorded, task["set"], task["target"]) == _req_ok(fresh, task["set"], task["target"])
                  and recorded.get("assertion_ok") == fresh.get("assertion_ok")
                  and recorded.get("bricks") == fresh.get("bricks"))
    return fresh, "recomputed", replay, None


def _req_ok(metrics, kind, target):
    """requirement_tier 是否全通过（M 为 dict.ok；R 为失败列表为空）。"""
    req = (metrics or {}).get("requirement_tier")
    if kind == "M":
        return bool(req.get("ok")) if isinstance(req, dict) else None
    return (not req) if isinstance(req, list) else None


def _parse_requirement(metrics, task):
    """拆分 requirement_tier：总体、仅部位与几何特征、仅规模项、数据/评审项与逐项检查。"""
    kind, target = task["set"], task["target"]
    req = (metrics or {}).get("requirement_tier")
    checks = list((metrics or {}).get("feature_checks") or [])
    bricks = _as_int((metrics or {}).get("bricks"))
    req_ok = _req_ok(metrics, kind, target)
    if kind == "M" and isinstance(req, dict):
        errors = [str(e) for e in (req.get("errors") or [])]
        rp = req.get("require_parts") if isinstance(req.get("require_parts"), dict) else {}
        rp_errors = [str(e) for e in (rp.get("errors") or [])]
        checks = list(req.get("feature_checks") or checks)
        target_ok = req.get("target_blocks_ok")
        feature_errs = [str(e) for c in checks for e in (c.get("errors") or [])]
        parts_errors = rp_errors + feature_errs
        data_errors = [e for e in errors if ("需求原文" in e or "评审已过期" in e or "冻结" in e)]
        scale_errors = [e for e in errors if "目标块数未达标" in e]
        if target_ok is False and not scale_errors:
            scale_errors = [f"目标块数未达标（实际 {bricks}/{target}）"]
        known = set(parts_errors + data_errors + scale_errors)
        other_errors = [e for e in errors if e not in known]
        parts_ok = bool(rp.get("ok", not rp_errors)) and all(c.get("ok") for c in checks)
        target_met = target_ok if target_ok is not None else ((bricks / target >= task["_spec"]["tolerance"]) if bricks else None)
    elif isinstance(req, list):
        errors = [str(e) for e in req]
        scale_errors = [e for e in errors if e.startswith("目标块数未达标")]
        data_errors = [e for e in errors if e.startswith("运行记录需求原文")]
        other_errors = [e for e in errors if e not in scale_errors and e not in data_errors]
        parts_errors = other_errors
        parts_ok = all(c.get("ok") for c in checks) and not other_errors
        target_met = (bricks / target >= task["_spec"]["tolerance"]) if bricks else None
    else:
        return {"evaluated": False, "requirementTierOk": False, "partsGeometryOk": False,
                "partsGeometryEvaluated": False, "requirementErrors": [], "partsErrors": [],
                "scaleErrors": [], "dataErrors": [], "featureChecks": [], "requirePartsErrors": [],
                "category": "not_evaluated"}
    # 分类：仅块数不达标 / 造型-部位-几何不达标 / 其它（数据/评审/未分类）
    if req_ok:
        category = "pass"
    elif parts_ok and not target_met:
        category = "scale_only_fail"
    elif not parts_ok:
        category = "shape_fail"
    else:
        category = "other"
    return {
        "evaluated": True,
        "requirementTierOk": bool(req_ok),
        "partsGeometryOk": bool(parts_ok),
        "partsGeometryEvaluated": True,
        "requirementErrors": errors,
        "partsErrors": parts_errors,
        "scaleErrors": scale_errors,
        "dataErrors": data_errors,
        "otherErrors": other_errors,
        "featureChecks": [{"name": c.get("name"), "ok": bool(c.get("ok")),
                           "errors": list(c.get("errors") or [])[:3]} for c in checks],
        "featureChecksPassed": sum(1 for c in checks if c.get("ok")),
        "featureChecksTotal": len(checks),
        "requirePartsErrors": rp_errors if kind == "M" else [],
        "targetBlocksOk": target_met,
        "category": category,
    }


def _target_block(task, metrics, solution):
    """块数偏差：实际/目标/绝对相对误差；门槛保留但另报误差与临近目标计数。"""
    target = task["target"]
    actual = _as_int((metrics or {}).get("bricks"))
    if actual is None and isinstance(solution, dict):
        actual = len(solution.get("steps") or []) or None
    if actual is None:
        return {"target": target, "actual": None, "ratio": None, "signedDelta": None,
                "absError": None, "errorPct": None, "threshold": task["_spec"]["tolerance"],
                "thresholdMet": None, "within10Pct": None, "within20Pct": None,
                "note": "无实际块数（未交付/无方案），不计算偏差；不按 0 或目标值填补"}
    ratio = actual / float(target) if target else None
    delta = actual - target
    abs_error = abs(delta) / float(target) if target else None
    return {
        "target": target, "actual": actual, "ratio": _round(ratio, 4),
        "signedDelta": delta, "absError": _round(abs_error, 6),
        "errorPct": _round(abs_error * 100, 2) if abs_error is not None else None,
        "threshold": task["_spec"]["tolerance"],
        "thresholdMet": None if ratio is None else bool(ratio >= task["_spec"]["tolerance"]),
        "within10Pct": None if abs_error is None else bool(abs_error <= 0.10),
        "within20Pct": None if abs_error is None else bool(abs_error <= 0.20),
        "note": "门槛仅是最低下限；接近目标另看 absError（<=10%/20% 仅作诊断，不改变门槛判定）",
    }


# ================================================================ 耗时 / 请求 / 用量 / 媒体 / 费用
def _phase_timings(runrecord):
    """从 timeline 解析全部阶段耗时与轮次；未闭合阶段 seconds=None（不编造）。"""
    timeline = runrecord.get("timeline") if isinstance(runrecord, dict) else None
    if not isinstance(timeline, list):
        return {}, None
    order, started, totals, rounds, complete = [], {}, {}, {}, {}
    for event in timeline:
        if not isinstance(event, dict) or not event.get("phase"):
            continue
        phase = str(event["phase"])
        if phase not in order:
            order.append(phase)
        if "started" in event:
            started[phase] = _num(event.get("started"))
            totals.setdefault(phase, 0.0)
            rounds[phase] = rounds.get(phase, 0) + 1
            complete[phase] = True
        elif "ended" in event:
            begin, end = started.pop(phase, None), _num(event.get("ended"))
            if begin is None or end is None:
                if begin is None and phase not in totals:
                    totals[phase] = 0.0  # 仅 ended 的 init 事件：耗时 0
                    complete[phase] = True
                else:
                    complete[phase] = False
                continue
            totals[phase] = totals.get(phase, 0.0) + max(0.0, end - begin)
    for phase in started:
        complete[phase] = False
    out = {}
    for phase in order:
        done = complete.get(phase, True)
        out[phase] = {"seconds": (_round(totals.get(phase), 1) if done and phase in totals else None),
                      "rounds": rounds.get(phase, 0), "complete": bool(done)}
    return out, all(v["complete"] for v in out.values())


def _attempts_of(rec, result, runrecord, mode, run_id, task_ok):
    """尝试明细（含高保真→快速保底）；无 attempts_detail 时按单次尝试推断并标注来源。"""
    detail = result.get("attempts_detail") or (runrecord.get("attempts_detail") if isinstance(runrecord, dict) else None) or []
    attempts = []
    for idx, item in enumerate(detail, 1):
        if not isinstance(item, dict):
            continue
        attempts.append({"index": idx, "mode": item.get("mode"), "ok": item.get("ok"),
                         "runId": item.get("run_id"), "elapsedS": _num(item.get("elapsed_s")),
                         "status": item.get("status"), "error": str(item.get("error") or "")[:160] or None,
                         "source": "attempts_detail"})
    source = "attempts_detail" if attempts else "inferred_single"
    if not attempts:
        attempts = [{"index": 1, "mode": mode if mode != "未知" else None, "ok": task_ok,
                     "runId": run_id, "elapsedS": _num(result.get("elapsed_s")),
                     "status": rec.get("status"), "error": str(result.get("error") or "")[:160] or None,
                     "source": "inferred_single"}]
    attempts[0]["source"] = source
    fallback_used = any(a.get("mode") == "fast" for a in attempts[1:])
    fallback_elapsed = sum(a["elapsedS"] for a in attempts[1:] if a.get("elapsedS") is not None) if fallback_used else 0.0
    return attempts, source, fallback_used, (_round(fallback_elapsed, 1) if fallback_used else 0.0)


def _timings_of(rec, result, runrecord, attempts, fallback_used, fallback_elapsed, last_stages):
    """总耗时/各阶段/尝试与保底耗时；端到端优先 elapsedFinal→elapsedS→result.elapsed_s。"""
    total = _first(_num(rec.get("elapsedFinal")), _num(rec.get("elapsedS")), _num(result.get("elapsed_s")))
    total_source = ("elapsedFinal（浏览器端到端）" if _num(rec.get("elapsedFinal")) is not None else
                    "elapsedS" if _num(rec.get("elapsedS")) is not None else
                    "result.elapsed_s" if _num(result.get("elapsed_s")) is not None else None)
    first_attempt = attempts[0].get("elapsedS") if attempts else None
    return {
        "endToEndS": _round(total, 1), "endToEndSource": total_source,
        "browserElapsedS": _num(rec.get("elapsedS")), "serverElapsedS": _num(result.get("elapsed_s")),
        "attemptCount": len(attempts), "attempts": [{"mode": a.get("mode"), "ok": a.get("ok"),
                                                     "runId": a.get("runId"), "elapsedS": a.get("elapsedS"),
                                                     "status": a.get("status")} for a in attempts],
        "firstAttemptS": first_attempt, "fallbackUsed": bool(fallback_used),
        "fallbackElapsedS": fallback_elapsed if fallback_used else None,
        "stages": last_stages, "stagesNote": ("stages 取最终交付尝试的 run 记录 timeline；"
                                              "多尝试时总耗时含保底、各尝试耗时见 attempts"),
    }


def _request_counts_one(runrecord):
    """单条 run 记录的 draw/评审/修订请求数（draw 累计最大值；评审/修订显式字段或 timeline 轮次）。"""
    draw = review = revise = None
    if isinstance(runrecord, dict):
        if isinstance(runrecord.get("drawAttempts"), list):
            draw = draw_request_count(runrecord.get("drawAttempts"))
        if draw is None:
            draw = _as_int(_first(runrecord.get("draw_requests"), runrecord.get("drawRequests")))
        review = _as_int(_first(runrecord.get("review_requests"), runrecord.get("reviewRequests"),
                                runrecord.get("reviewRounds")))
        revise = _as_int(_first(runrecord.get("revise_requests"), runrecord.get("reviseRequests"),
                                runrecord.get("reviseRounds")))
        stages, _ = _phase_timings(runrecord)
        if review is None and stages:
            review = stages.get("review", {}).get("rounds", 0) if runrecord.get("timeline") is not None else None
        if revise is None and stages:
            revise = stages.get("revise", {}).get("rounds", 0) if runrecord.get("timeline") is not None else None
    return draw, review, revise


def _requests_of(attempts, runs, run_ids, mode, route, route_meta):
    """请求数：各尝试求和（缺任一尝试记录则 None）；LLM 总请求/图像/Mesh 来自 usage 与 routeExperiment。"""
    notes, per_attempt = [], []
    totals = {"draw": [], "review": [], "revise": []}
    for a in attempts:
        rid = a.get("runId")
        run = (runs.get(str(rid)) or {}).get("record") if rid else None
        if run is None:
            per_attempt.append({"mode": a.get("mode"), "runId": rid, "known": False})
            continue
        d, rv, rs = _request_counts_one(run)
        per_attempt.append({"mode": a.get("mode"), "runId": rid, "known": True,
                            "draw": d, "review": rv, "revise": rs})
        totals["draw"].append(d)
        totals["review"].append(rv)
        totals["revise"].append(rs)
    known_attempts = len(per_attempt) == len(attempts) and all(p.get("known") for p in per_attempt)
    out = {}
    for key in ("draw", "review", "revise"):
        vals = totals[key]
        out[key] = sum(vals) if (known_attempts and all(v is not None for v in vals)) else None
    # LLM/图像/Mesh 请求数：由 usage/media 区块回填（见 build_task 组装）
    out.update({"llmTotal": None, "image": None, "mesh": None, "attempts": len(attempts),
                "totalService": None, "perAttempt": per_attempt, "notes": notes})
    return out


def _summarize_calls(calls):
    """由 llmCalls 汇总用量（与 legogod.run_observability.summarize_usage 同口径，缺 usage 标未知）。"""
    out = {"known": False, "calls": len(calls), "requests": 0, "promptTokens": 0,
           "completionTokens": 0, "reasoningTokens": 0, "cachedTokens": 0, "totalTokens": 0,
           "listCost": None, "costKnown": False, "costSource": None, "costCurrency": None,
           "models": []}
    list_cost = 0.0
    cost_sources = set()
    for call in calls:
        if not isinstance(call, dict):
            continue
        model = call.get("model")
        if model and model not in out["models"]:
            out["models"].append(model)
        if call.get("outcome") == "ok":
            out["requests"] += _as_int(call.get("requests")) or 1
        usage = call.get("usage")
        if not isinstance(usage, dict) or not usage:
            continue
        out["known"] = True
        out["promptTokens"] += _as_int(usage.get("prompt_tokens")) or 0
        out["completionTokens"] += _as_int(usage.get("completion_tokens")) or 0
        out["totalTokens"] += _as_int(usage.get("total_tokens")) or 0
        details = usage.get("completion_tokens_details") or {}
        pdet = usage.get("prompt_tokens_details") or {}
        out["reasoningTokens"] += _as_int(details.get("reasoning_tokens")) or 0
        out["cachedTokens"] += _as_int(pdet.get("cached_tokens")) or 0
        cost, source = extract_usage_cost(usage)
        if cost is not None:
            list_cost += cost
            out["costKnown"] = True
            cost_sources.add(source)
    if out["costKnown"]:
        out["listCost"] = round(list_cost, 8)
        out["costSource"] = next(iter(cost_sources)) if len(cost_sources) == 1 else "usage.list_cost"
    return out


def _run_usage(runrecord):
    """提取单条 run 记录的 LLM 用量/token 与 llmCalls（兼容 usage 摘要或仅 llmCalls）。"""
    if not isinstance(runrecord, dict):
        return None, None
    usage = runrecord.get("usage")
    calls = runrecord.get("llmCalls") if isinstance(runrecord.get("llmCalls"), list) else None
    if isinstance(usage, dict) and any(k in usage for k in ("totalTokens", "promptTokens", "completionTokens",
                                                            "calls", "costKnown", "listCost")):
        norm = {"known": bool(usage.get("known", usage.get("calls", 0) > 0)), "calls": _as_int(usage.get("calls")),
                "requests": _as_int(usage.get("requests")), "promptTokens": _as_int(usage.get("promptTokens")),
                "completionTokens": _as_int(usage.get("completionTokens")),
                "reasoningTokens": _as_int(usage.get("reasoningTokens")),
                "cachedTokens": _as_int(usage.get("cachedTokens")),
                "totalTokens": _as_int(usage.get("totalTokens")),
                "listCost": _num(usage.get("listCost")), "costKnown": bool(usage.get("costKnown")),
                "costSource": usage.get("costSource"), "costCurrency": usage.get("costCurrency"),
                "models": (usage.get("sampling") or {}).get("models") if isinstance(usage.get("sampling"), dict) else None,
                "source": "runRecord.usage"}
        return norm, calls
    if calls:
        return _summarize_calls(calls) | {"source": "runRecord.llmCalls"}, calls
    return None, calls


def _media_of(runs, attempts, route, route_meta):
    """提取图像/Mesh 媒体请求（D 参考图：routeExperiment.builderMeta[*].media 或顶层 media；E 未验证）。"""
    metas = []
    for a in attempts:
        rid = a.get("runId")
        run = (runs.get(str(rid)) or {}).get("record") if rid else None
        if isinstance(run, dict) and isinstance(run.get("routeExperiment"), dict):
            metas.append(run["routeExperiment"])
    if isinstance(route_meta, dict) and route_meta not in metas:
        metas.append(route_meta)

    def media_items(meta):
        """D 路线媒体 meta：优先 builderMeta[*].media（lead 实际落盘），兼容顶层 media / attempts[*].buildMeta。"""
        items = []
        if isinstance(meta.get("media"), dict):
            items.append(meta["media"])
        builder = meta.get("builderMeta")
        if isinstance(builder, list):
            for bm in builder:
                if isinstance(bm, dict) and isinstance(bm.get("media"), dict):
                    items.append(bm["media"])
        elif not items:
            for att in meta.get("attempts") or []:
                bm = att.get("buildMeta") if isinstance(att, dict) else None
                if isinstance(bm, dict) and isinstance(bm.get("media"), dict):
                    items.append(bm["media"])
        return items

    image = {"requests": None, "elapsedS": None, "cost": None, "costKnown": None, "costSource": None,
             "usage": None, "referenceImages": [], "status": "unknown", "notes": []}
    mesh = {"requests": None, "elapsedS": None, "cost": None, "costKnown": None, "costSource": None,
            "usage": None, "status": "unknown", "notes": []}
    items = [item for meta in metas for item in media_items(meta)]
    img_req_known, img_el_known, img_cost_known = True, True, bool(items)
    for media in items:
        req, el = _as_int(media.get("requestCount")), _num(media.get("elapsedS"))
        if req is None:
            img_req_known = False
        else:
            image["requests"] = (image["requests"] or 0) + req
        if el is None:
            img_el_known = False
        else:
            image["elapsedS"] = (image["elapsedS"] or 0.0) + el
        ref = media.get("referenceImagePath") or media.get("imagePath")
        if ref and ref not in image["referenceImages"]:
            image["referenceImages"].append(ref)
        image["usage"] = media.get("usage") or image["usage"]
        if media.get("costKnown") is True and _num(media.get("cost")) is not None:
            image["cost"] = (image["cost"] or 0.0) + _num(media.get("cost"))
        else:
            img_cost_known = False
        if media.get("costSource"):
            image["costSource"] = media.get("costSource")
    if items:
        image["costKnown"] = img_cost_known
        if not img_cost_known:
            image["cost"] = None
    if not img_req_known:
        image["requests"] = None
    if not img_el_known:
        image["elapsedS"] = None
    verified, status = True, None
    for meta in metas:
        if meta.get("status") == "unverified" or meta.get("verified") is False:
            verified = False
            status = "unverified"
            mesh["notes"].append(str(meta.get("notes") or "路线未验证（缺少外部服务/原型）")[:240])
        if isinstance(meta.get("mesh"), dict):
            mesh_meta = meta["mesh"]
            mesh["requests"] = (mesh["requests"] or 0) + (_as_int(mesh_meta.get("requestCount")) or 0)
            mesh["elapsedS"] = (mesh["elapsedS"] or 0.0) + (_num(mesh_meta.get("elapsedS")) or 0.0)
            mesh["status"] = "known"
    if items and image["requests"] is not None:
        image["status"] = "known"
    if route in ("A", "B", "C") and not items:
        image.update({"requests": 0, "elapsedS": 0.0, "cost": 0.0, "costKnown": True,
                      "status": "not_applicable", "notes": ["路线定义不含图像服务，请求数按 0"]})
        mesh.update({"requests": 0, "elapsedS": 0.0, "cost": 0.0, "costKnown": True,
                     "status": "not_applicable", "notes": ["路线定义不含 Mesh 服务，请求数按 0"]})
    elif route == "D":
        if image["status"] == "unknown":
            image["notes"].append("路线 D 应有参考图请求，但 run 记录缺少 routeExperiment.builderMeta[*].media（未知，不补 0）")
        if mesh["status"] == "unknown":
            mesh.update({"requests": 0, "elapsedS": 0.0, "cost": None, "costKnown": True,
                         "status": "not_applicable", "notes": ["路线 D 不使用 Mesh 服务，请求数按 0"]})
    elif route == "E":
        if not any(m.get("verified") is True for m in metas):
            verified, status = False, "unverified"  # E 无外部 Mesh 服务：未验证，不编造费用/调用
            mesh.update({"status": "unverified", "costKnown": False,
                         "requests": 0 if mesh["requests"] is None else mesh["requests"],
                         "elapsedS": 0.0 if mesh["elapsedS"] is None else mesh["elapsedS"]})
            image["notes"].append("E 路线未验证：无外部 Mesh 调用；不声称图像/Mesh 调用或成本为 0")
    elif route not in ("A", "B", "C", "D", "E"):
        mesh["notes"].append("路线未知：无法确认是否使用 Mesh 服务，请求/费用按未知")
    return {"image": image, "mesh": mesh, "routeVerified": verified, "routeStatus": status,
            "routeMeta": metas[-1] if metas else None}


def _usage_cost_of(attempts, runs, media, route, route_meta):
    """汇总 LLM 用量/费用与图像/Mesh 费用：重试/保底计入；未知不按 0；费用分账且总额需各分项已知。"""
    usage_rows, calls_all, notes = [], [], []
    for a in attempts:
        rid = a.get("runId")
        run = (runs.get(str(rid)) or {}).get("record") if rid else None
        u, calls = _run_usage(run)
        usage_rows.append({"runId": rid, "mode": a.get("mode"), "usage": u})
        if calls:
            calls_all.extend(calls)
    known = [row["usage"] for row in usage_rows if row["usage"] and row["usage"].get("known")]
    usage = {"status": "unknown", "known": False, "calls": None, "requests": None,
             "promptTokens": None, "completionTokens": None, "reasoningTokens": None,
             "cachedTokens": None, "totalTokens": None, "listCost": None, "costKnown": False,
             "costSource": None, "costCurrency": None, "models": [], "perAttempt": usage_rows,
             "sources": [], "notes": []}
    if len(known) == len(attempts) and known:
        fields = ("calls", "requests", "promptTokens", "completionTokens", "reasoningTokens",
                  "cachedTokens", "totalTokens")
        for f in fields:
            vals = [u.get(f) for u in known if u.get(f) is not None]
            usage[f] = sum(vals) if len(vals) == len(known) else None
        usage["status"], usage["known"] = "known", True
        usage["models"] = sorted({m for u in known for m in (u.get("models") or [])})
        if all(u.get("costKnown") for u in known):
            usage["costKnown"] = True
            usage["listCost"] = round(sum(u.get("listCost") or 0.0 for u in known), 8)
            usage["costSource"] = known[0].get("costSource") or "usage.list_cost"
            usage["costCurrency"] = known[0].get("costCurrency")
        usage["sources"] = sorted({u.get("source") for u in known if u.get("source")})
    elif known:
        usage["status"] = "partial"
        usage["notes"].append("部分尝试缺少 usage/llmCalls，用量不完整（不求和冒充总量）")
    else:
        usage["notes"].append("run 记录缺少 usage/llmCalls（历史记录），LLM 用量/费用未知（不按 0）")
    # D 路线兜底：run 级 usage 缺失时读 routeExperiment.attempts[*].cost（costKnown 才计入）
    attempts_meta = route_meta.get("attempts") if isinstance(route_meta, dict) and isinstance(route_meta.get("attempts"), list) else []
    meta_cost, meta_cost_known = 0.0, False
    for entry in attempts_meta:
        if isinstance(entry, dict) and entry.get("costKnown") is True and _num(entry.get("cost")) is not None:
            meta_cost += _num(entry.get("cost"))
            meta_cost_known = True
        elif isinstance(entry, dict) and entry.get("costKnown") is False:
            meta_cost_known = False
    if usage["status"] == "unknown" and meta_cost_known and attempts_meta:
        usage["notes"].append("run 级 usage 缺失，LLM 费用回退读 routeExperiment.attempts[*].cost（仅当 costKnown）")
    # 费用分账：LLM + 图像 + Mesh；各分项均已知才给总额
    comps = {}
    llm_status = "known" if usage["costKnown"] else "unknown"
    comps["llm"] = {"status": llm_status, "cost": usage["listCost"] if usage["costKnown"] else None,
                    "source": usage["costSource"] or ("usage/llmCalls" if usage["known"] else None),
                    "notes": [] if usage["costKnown"] else [usage["notes"][0] if usage["notes"] else "LLM 费用未知"]}
    if route == "D" and not usage["costKnown"] and meta_cost_known and attempts_meta:
        comps["llm"].update({"status": "known", "cost": round(meta_cost, 8),
                             "source": "routeExperiment.attempts[*].cost"})
    img, mesh = media["image"], media["mesh"]
    if route == "E" and media.get("routeStatus") == "unverified":
        comps["image"] = {"status": "unverified", "cost": None, "source": None,
                          "notes": ["E 路线未验证，不声称图像费用为 0"]}
        comps["mesh"] = {"status": "unverified", "cost": None, "source": None,
                         "notes": ["E 路线未验证，无外部 Mesh 调用；不声称 Mesh 费用为 0"]}
    else:
        for name, item in (("image", img), ("mesh", mesh)):
            if item.get("status") == "not_applicable":
                comps[name] = {"status": "not_applicable", "cost": None, "source": "route_definition",
                               "notes": item.get("notes") or []}
            elif item.get("costKnown") is True and item.get("cost") is not None:
                comps[name] = {"status": "known", "cost": round(item["cost"], 8),
                               "source": item.get("costSource") or "routeExperiment.media",
                               "notes": item.get("notes") or []}
            elif item.get("status") in ("known", "unknown"):
                comps[name] = {"status": "unknown", "cost": None, "source": item.get("costSource"),
                               "notes": item.get("notes") or ["费用未知（服务未返回费用或未记录）"]}
    required = ["llm"] + [k for k, v in comps.items() if k != "llm" and v["status"] != "not_applicable"]
    known_costs = [comps[k]["cost"] for k in required if comps[k]["status"] == "known"]
    all_known = all(comps[k]["status"] == "known" for k in required)
    cost = {"status": "known" if all_known else ("partial" if known_costs else "unknown"),
            "total": round(sum(known_costs), 8) if all_known else None,
            "currency": usage.get("costCurrency"),
            "components": comps, "requiredComponents": required,
            "notes": []}
    if not all_known:
        missing = [k for k in required if comps[k]["status"] != "known"]
        cost["notes"].append("费用未知/不完整（缺：" + "、".join(missing) + "）；不按 0 成本比较")
    else:
        cost["notes"].append("总费用 = LLM 文本费用 + 图像 + Mesh（已计入重试与保底各尝试）；"
                             "服务端 listCost 未声明币种，跨路线按同一服务原值比较")
    if not usage["costKnown"] and route in ("A", "B", "C"):
        cost["notes"].append("历史记录无 usage 费用字段；不按 0 成本比较")
    return usage, cost


# ================================================================ 盲评与合格判定
def load_blind(path):
    """读取盲评结果 JSON（未来使用）：{reviewers, tasks:[{runId|case+route+mode, reviews:[{reviewer,subject,aesthetic}]}]}。"""
    if not path:
        return None
    data = _load_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise SystemExit(f"盲评文件格式非法：{path}（需含 tasks 列表）")
    return data


def _lookup_blind(task, blind):
    """按 runId 优先、其次 (case, route, mode) 匹配盲评条目。"""
    if not blind:
        return None
    items = [x for x in (blind.get("tasks") or []) if isinstance(x, dict)]
    if task["runId"]:
        for item in items:
            if str(item.get("runId") or item.get("run_id") or "") == str(task["runId"]):
                return item
    hits = [item for item in items if str(item.get("case") or "").upper() == task["case"]
            and (item.get("route") in (None, task["route"]))
            and (item.get("mode") in (None, task["mode"]))]
    return hits[0] if len(hits) == 1 else None


def _blind_block(task, blind):
    """主体辨识度/美观度：只认 3 人有效盲评；缺失标“待盲评/不可判定”，无成品不编造。"""
    base = {"status": "待盲评/不可判定", "executed": False, "valid": False, "validReviews": 0,
            "subjectRecognized": None, "subjectHits": None, "aestheticMedian": None,
            "aestheticScores": [], "acceptableSubjects": list(task["_spec"]["names"]),
            "reviews": [], "note": "本轮未执行盲评（用户决定）；不伪造、不补 0"}
    if not task["delivered"]:
        base.update({"status": "不可判定（无成品）", "note": "无成品不进入盲评；不编造视觉分"})
        return base
    entry = _lookup_blind(task, blind)
    if entry is None:
        return base
    reviews = [r for r in (entry.get("reviews") or []) if isinstance(r, dict)]
    subjects = [str(r.get("subject") or "").strip() for r in reviews]
    scores = [_as_int(r.get("aesthetic")) for r in reviews]
    reviewers = [str(r.get("reviewer") or "").strip() for r in reviews]
    valid = (len(reviews) == 3 and len({x for x in reviewers if x}) == 3
             and all(subjects) and all(s is not None and 1 <= s <= 5 for s in scores))
    if not valid:
        base.update({"status": "不可判定（盲评不完整）", "executed": True, "reviews": [
            {"reviewer": reviewers[i], "subject": subjects[i], "aesthetic": scores[i]} for i in range(len(reviews))],
            "note": "盲评需 3 名不同评审且主体/1–5 分齐全；不完整不补分"})
        return base
    hits = sum(1 for s in subjects
               if any(_subject_match(s, name) for name in task["_spec"]["names"]))
    base.update({
        "status": "已盲评", "executed": True, "valid": True, "validReviews": 3,
        "subjectRecognized": hits >= 2, "subjectHits": hits,
        "aestheticMedian": statistics.median(scores), "aestheticScores": scores,
        "reviews": [{"reviewer": reviewers[i], "subject": subjects[i], "aesthetic": scores[i]} for i in range(3)],
        "note": "3 人独立盲评；主体≥2 人命中预设名称算可辨；美观度取中位数",
    })
    return base


def _qualified_block(task):
    """合格判定 = 数字可拼装性 ∧ 主体辨识度 ∧ 需求还原度；缺盲评标不可判定（不判合格）。"""
    if task["routeUnverified"]:
        return {"status": "不适用（路线未验证）", "qualified": None, "machinePass": None,
                "reasons": ["路线未验证：不计入路线失败/合格分母"]}
    if not task["delivered"]:
        return {"status": "不合格（未交付）", "qualified": False, "machinePass": False,
                "reasons": [task["undeliveredReason"] or "未交付"]}
    digital_ok, req_ok = task["digital"]["ok"], task["requirement"]["requirementTierOk"]
    machine = digital_ok and req_ok
    blind = task["blind"]
    reasons = []
    if not digital_ok:
        reasons.append("数字可拼装性未通过：" + "；".join(task["digital"]["reasons"][:3]))
    if not req_ok:
        reasons.append("需求还原度未通过：" + "；".join(task["requirement"]["requirementErrors"][:3]))
    if blind.get("valid"):
        if not blind.get("subjectRecognized"):
            reasons.append(f"主体辨识度未通过：3 人中仅 {blind.get('subjectHits')} 人命中预设主体名")
        qualified = machine and bool(blind.get("subjectRecognized"))
        return {"status": "合格" if qualified else "不合格", "qualified": qualified,
                "machinePass": machine, "reasons": reasons}
    reasons.append("盲评缺失（主体辨识度/美观度待盲评），合格不可判定")
    return {"status": "不可判定（缺盲评）" if blind.get("status", "").startswith("待盲评")
            else f"不可判定（{blind.get('status')}）", "qualified": None,
            "machinePass": machine, "reasons": reasons}


# ================================================================ 单任务评估
def _undelivered_reason(task):
    """未交付原因（区分任务失败、产物缺失、证据不完整）。"""
    if not task["taskOk"]:
        f = task["failure"]
        kind, stage = f.get("kind"), f.get("stage")
        tail = f"（{kind}" + (f"@{stage}" if stage else "") + "）" if kind else ""
        return f"任务失败{tail}：{(f.get('message') or '无错误信息')[:120]}"
    if not task["_model"]:
        return "任务记录成功但最终模型缺失（证据不完整）"
    if not task["_solution"]:
        return "任务记录成功但最终方案缺失（证据不完整）"
    return "未交付（无最终产物）"


def evaluate_entry(entry, specs, root, default_route=None, blind=None):
    """把单例记录评估为一个“用户发起任务”的完整指标 dict（含内部 _model 等字段，输出前剥离）。"""
    rec, path = entry["data"], entry["path"]
    spec = specs[entry["case"]]
    case_dir = os.path.dirname(path)
    result = rec.get("result") if isinstance(rec.get("result"), dict) else {}
    case_runrecord = rec.get("runRecord") if isinstance(rec.get("runRecord"), dict) else {}
    run_id = _first(rec.get("runId"), result.get("run_id"), case_runrecord.get("runId"))
    run_id = str(run_id) if run_id else None
    runs, run_ids = _collect_runs(rec, result, case_runrecord, case_dir, root, run_id)
    final_run = (runs.get(run_id) or {}).get("record") if run_id else None
    final_run = final_run if isinstance(final_run, dict) and final_run else (case_runrecord or {})
    route, route_src, route_conflict = _route_of(rec, result, final_run, entry.get("arm"), default_route)
    mode, outcome, task_ok, delivery, run_mode = _mode_outcome(rec, result, final_run, entry.get("arm"), None)
    failure = _failure_of(rec, result, final_run)
    route_meta = final_run.get("routeExperiment") if isinstance(final_run.get("routeExperiment"), dict) else (
        rec.get("routeExperiment") if isinstance(rec.get("routeExperiment"), dict) else {})
    unverified = failure.get("kind") == "route_unverified" or route_meta.get("status") == "unverified" \
        or route_meta.get("verified") is False
    artifacts = _artifacts_of(rec, result, final_run, case_dir, root, run_id)
    model = _load_json(artifacts["paths"]["model"]) if artifacts["paths"]["model"] else None
    solution = _load_json(artifacts["paths"]["solution"]) if artifacts["paths"]["solution"] else None
    model = model if isinstance(model, dict) else None
    solution = solution if isinstance(solution, dict) else None
    delivered = bool(task_ok and model is not None and solution is not None
                     and outcome not in ("failed", "cancelled", "route_unverified") and not unverified)
    attempts, attempts_src, fallback_used, fallback_elapsed = _attempts_of(rec, result, final_run, mode, run_id, task_ok)
    stages, stages_complete = _phase_timings(final_run)
    media = _media_of(runs, attempts, route, route_meta)
    if unverified or (route == "E" and media.get("routeStatus") == "unverified"):
        media["routeVerified"], media["routeStatus"] = False, "unverified"
        unverified = True
    # 图像阶段耗时/耗时并表
    for key, label in (("image", "image"), ("mesh", "mesh")):
        item = media[key]
        if item.get("status") in ("known", "unverified") and label not in stages and item.get("elapsedS") is not None:
            stages[label] = {"seconds": _round(item.get("elapsedS"), 1), "rounds": item.get("requests"),
                             "complete": True, "source": "routeExperiment"}
    timings = _timings_of(rec, result, final_run, attempts, fallback_used, fallback_elapsed, stages)
    timings["stagesComplete"] = stages_complete
    requests = _requests_of(attempts, runs, run_ids, mode, route, route_meta)
    usage, cost = _usage_cost_of(attempts, runs, media, route, route_meta)
    requests["llmTotal"] = usage.get("requests") if usage.get("status") == "known" else None
    requests["image"] = media["image"].get("requests")
    requests["mesh"] = media["mesh"].get("requests")
    if requests["llmTotal"] is not None:
        service_vals = [requests["llmTotal"]]
        if media["image"].get("status") not in ("not_applicable", None) or route in ("D",):
            service_vals.append(requests["image"])
        if route in ("E",) or media["mesh"].get("status") not in ("not_applicable",):
            service_vals.append(requests["mesh"])
        requests["totalService"] = (sum(v for v in service_vals if v is not None)
                                    if all(v is not None for v in service_vals) else None)
    task = {
        "case": entry["case"], "set": spec["set"], "group": spec["group"], "tier": spec["tier"],
        "name": spec["spec"].get("name"), "target": spec["target"], "spec": spec["spec"],
        "_spec": spec,
        "arm": entry.get("arm") or (f"{route}-{mode}" if route != "未知" else mode),
        "armKey": f"{route}|{mode}", "route": route, "routeSource": route_src,
        "routeConflicts": route_conflict, "mode": mode, "runMode": run_mode,
        "outcome": outcome, "delivery": delivery, "taskOk": task_ok,
        "runId": run_id, "jobId": _first(rec.get("jobId"), rec.get("job_id")),
        "failure": failure, "routeUnverified": unverified,
        "recordPath": _rel(path, root), "evidence": {
            "caseRecord": _rel(path, root),
            "runRecord": _rel((runs.get(run_id) or {}).get("path") if run_id else None, root),
            "runSource": (runs.get(run_id) or {}).get("source") if run_id else None,
            "model": _rel(artifacts["paths"]["model"], root),
            "solution": _rel(artifacts["paths"]["solution"], root),
            "md": _rel(artifacts["paths"]["md"], root),
            "viz": _rel(artifacts["paths"]["viz"], root),
            "attemptRuns": [{"runId": rid, "mode": (runs.get(rid) or {}).get("record", {}).get("mode"),
                             "path": _rel((runs.get(rid) or {}).get("path"), root),
                             "source": (runs.get(rid) or {}).get("source")} for rid in run_ids],
        },
        "anomalies": [],
        "_caseRecord": rec, "_result": result, "_runrecord": final_run, "_runs": runs,
        "_model": model, "_solution": solution, "_artifacts": artifacts,
    }
    task["delivered"] = delivered
    task["undeliveredReason"] = None if delivered else _undelivered_reason(task)
    # 模式/路线一致性异常（只记录，不改变指标口径）
    if rec.get("mode") and result.get("mode") and str(rec["mode"]).lower() != str(result["mode"]).lower():
        task["anomalies"].append(f"模式不一致：rec.mode={rec.get('mode')} vs result.mode={result.get('mode')}")
    if isinstance(rec.get("routeCheck"), dict) and rec["routeCheck"].get("ok") is False:
        task["anomalies"].append(f"路线核对失败：{rec['routeCheck'].get('mismatches')}")
    if isinstance(rec.get("modeCheck"), dict) and rec["modeCheck"].get("ok") is False:
        task["anomalies"].append(f"模式路由不一致：{rec['modeCheck'].get('mismatches')}")
    if fallback_used and outcome != "fast_fallback":
        task["anomalies"].append(f"出现 fast 保底尝试但 outcome={outcome}")
    if outcome == "fast_fallback" and not fallback_used:
        task["anomalies"].append("outcome=fast_fallback 但 attempts_detail 中无 fast 保底尝试")
    if run_mode and mode != "未知" and run_mode != mode and not fallback_used:
        task["anomalies"].append(f"run.mode={run_mode} 与请求 mode={mode} 不一致（非保底）")
    if route_conflict:
        task["anomalies"].append(f"路线字段不一致：{route_conflict}，取 {route}（来源 {route_src}）")
    # 断言重放 + 需求/块数
    metrics, assertion_source, replay, assertion_err = _assertion_metrics(task)
    recorded_metrics = ((rec.get("assertion") or {}).get("metrics"))
    recorded_validation = recorded_metrics.get("validation_ok") if isinstance(recorded_metrics, dict) else None
    task["assertion"] = {
        "source": assertion_source, "replayMatch": replay, "error": assertion_err,
        "recordedPresent": bool(recorded_metrics), "recordedAssertionOk": (
            recorded_metrics.get("assertion_ok") if isinstance(recorded_metrics, dict) else None),
        "freshAssertionOk": metrics.get("assertion_ok") if isinstance(metrics, dict) else None,
    }
    if replay is False:
        task["anomalies"].append("断言重放结果与记录内断言不一致（以重放结果为准，已标注）")
    task["digital"] = _digital_block(task, recorded_validation)
    if delivered and isinstance(recorded_metrics, dict) and recorded_validation is not None:
        if bool(recorded_validation) != bool(task["digital"]["checks"]["unified_validation"].get("recomputed")):
            task["anomalies"].append("记录内 validation_ok 与重算统一校验不一致（以重算为准）")
    req = _parse_requirement(metrics, task) if isinstance(metrics, dict) else _parse_requirement({}, task)
    task["requirement"] = req
    if delivered and req.get("evaluated"):
        # 数据项（原文/评审过期）单独归入证据/一致性，不混同造型问题
        if req.get("dataErrors"):
            task["anomalies"].extend(f"需求断言数据项：{e}" for e in req["dataErrors"])
    task["targetBlock"] = _target_block(task, metrics, solution)
    if delivered and metrics and _as_int(metrics.get("target_blocks")) not in (None, spec["target"]):
        task["anomalies"].append(f"断言 target_blocks={metrics.get('target_blocks')} != 清单目标 {spec['target']}")
    # 自带评审仅诊断（不代替盲评、不补 0）
    rv = metrics.get("review_overall") if isinstance(metrics, dict) else None
    if rv is None and isinstance(recorded_metrics, dict):
        rv = recorded_metrics.get("review_overall")
    task["diagnostic"] = {"builtinReviewOverall": rv, "reviewFlag": _first(
        final_run.get("reviewFlag"), result.get("reviewFlag")),
        "role": "高保真自带模型评分只作诊断，不代替盲评；快速模式无评审不补 0"}
    task["timings"] = timings
    task["requests"] = requests
    task["usage"] = usage
    task["cost"] = cost
    task["media"] = {"image": media["image"], "mesh": media["mesh"],
                     "routeVerified": media["routeVerified"], "routeStatus": media["routeStatus"]}
    task["blind"] = _blind_block(task, blind)
    task["qualified"] = _qualified_block(task)
    return task


# ================================================================ 汇总
def _rate(count, denom):
    return _round(count / float(denom), 4) if denom else None


def _summarize_tasks(tasks):
    """对一组任务汇总各维度：计数/分母、块数偏差、盲评、合格判定、耗时/请求/用量/费用。"""
    n = len(tasks)
    delivered = [t for t in tasks if t["delivered"]]
    scored = [t for t in tasks if not t["routeUnverified"]]
    digital = sum(1 for t in scored if t["digital"]["ok"])
    req_eval = [t for t in scored if t["delivered"] and t["requirement"].get("evaluated")]
    req_ok = sum(1 for t in req_eval if t["requirement"]["requirementTierOk"])
    parts_ok = sum(1 for t in req_eval if t["requirement"]["partsGeometryOk"])
    breakdown = {k: 0 for k in ("pass", "scale_only_fail", "shape_fail", "other", "undelivered", "not_evaluated", "unverified")}
    for t in tasks:
        cat = "unverified" if t["routeUnverified"] else (
            "undelivered" if not t["delivered"] else
            (t["requirement"].get("category") if t["requirement"].get("evaluated") else "not_evaluated"))
        breakdown[cat] = breakdown.get(cat, 0) + 1
    target_vals = [t["targetBlock"] for t in delivered if t["targetBlock"].get("ratio") is not None]
    errors = [x["absError"] for x in target_vals if x.get("absError") is not None]
    ratios = [x["ratio"] for x in target_vals]
    scale = {
        "evaluated": len(target_vals), "met": sum(1 for x in target_vals if x.get("thresholdMet")),
        "metOfAll": sum(1 for x in target_vals if x.get("thresholdMet")),
        "meanAbsError": _round(statistics.mean(errors), 4) if errors else None,
        "medianAbsError": _round(statistics.median(errors), 4) if errors else None,
        "ratioP50": _round(statistics.median(ratios), 4) if ratios else None,
        "within10Pct": sum(1 for x in target_vals if x.get("within10Pct")),
        "within20Pct": sum(1 for x in target_vals if x.get("within20Pct")),
        "threshold": 0.5,
    }
    # 盲评/合格
    valid_blind = [t for t in scored if t["blind"].get("valid")]
    recog = sum(1 for t in valid_blind if t["blind"].get("subjectRecognized"))
    medians = [t["blind"]["aestheticMedian"] for t in valid_blind]
    blind = {
        "executed": any(t["blind"].get("executed") for t in scored),
        "validTasks": len(valid_blind), "pendingTasks": sum(1 for t in scored if t["blind"]["status"].startswith("待盲评")),
        "incompleteTasks": sum(1 for t in scored if t["blind"]["status"] == "不可判定（盲评不完整）"),
        "undeliveredTasks": sum(1 for t in scored if not t["delivered"]),
        "subjectRecognized": recog, "subjectRecognizedDenominator": len(valid_blind),
        "aestheticMedian": _round(statistics.median(medians), 2) if medians else None,
        "aestheticValidN": len(medians),
        "status": ("已盲评" if len(valid_blind) == len(scored) and scored else
                   "盲评不完整" if valid_blind else "待盲评/不可判定"),
    }
    machine_ids = [t["case"] + ":" + str(t["arm"]) for t in scored if t["qualified"].get("machinePass")]
    q_state = "可判定"
    if not scored:
        q_state = "不适用（路线未验证）"
    elif not valid_blind:
        q_state = "不可判定（缺盲评）"
    elif len(valid_blind) < len([t for t in scored if t["delivered"]]):
        q_state = "不可判定（盲评不完整）"
    if not scored:
        q = {"status": q_state, "count": None, "denominator": 0,
             "note": "路线未验证/无已评分任务，不计入合格分母"}
    elif q_state == "可判定":
        q_count = sum(1 for t in scored if t["qualified"].get("qualified") is True)
        q = {"status": q_state, "count": q_count, "denominator": len(scored)}
    else:
        q = {"status": q_state, "count": None, "denominator": len(scored),
             "knownFailures": sum(1 for t in scored if t["qualified"].get("qualified") is False),
             "undetermined": sum(1 for t in scored if t["qualified"].get("qualified") is None),
             "note": "缺盲评时合格数不计算，不把未知当 0 或当合格"}
    stages = {}
    for t in scored:
        for phase, item in (t["timings"].get("stages") or {}).items():
            if item.get("seconds") is not None:
                stages.setdefault(phase, []).append(item["seconds"])
    timings = {
        "endToEnd": _quantiles([t["timings"].get("endToEndS") for t in scored]),
        "attempts": {"knownTasks": sum(1 for t in scored if t["timings"].get("attemptCount")),
                     "fallbackUsed": sum(1 for t in scored if t["timings"].get("fallbackUsed")),
                     "totalAttempts": sum(t["timings"].get("attemptCount") or 0 for t in scored)},
        "stages": {phase: {**_quantiles(vals), "phase": phase} for phase, vals in stages.items()},
    }
    reqs = {
        "draw": {"known": sum(1 for t in scored if t["requests"].get("draw") is not None),
                 "total": sum(t["requests"]["draw"] for t in scored if t["requests"].get("draw") is not None),
                 "p50": _quantiles([t["requests"].get("draw") for t in scored]).get("p50")},
        "review": {"known": sum(1 for t in scored if t["requests"].get("review") is not None),
                   "total": sum(t["requests"]["review"] for t in scored if t["requests"].get("review") is not None)},
        "revise": {"known": sum(1 for t in scored if t["requests"].get("revise") is not None),
                   "total": sum(t["requests"]["revise"] for t in scored if t["requests"].get("revise") is not None)},
        "llmTotal": {"known": sum(1 for t in scored if t["requests"].get("llmTotal") is not None),
                     "total": sum(t["requests"]["llmTotal"] for t in scored if t["requests"].get("llmTotal") is not None),
                     "p50": _quantiles([t["requests"].get("llmTotal") for t in scored]).get("p50")},
        "image": {"known": sum(1 for t in scored if t["requests"].get("image") is not None),
                  "total": sum(t["requests"]["image"] for t in scored if t["requests"].get("image") is not None)},
        "mesh": {"known": sum(1 for t in scored if t["requests"].get("mesh") is not None),
                 "total": sum(t["requests"]["mesh"] for t in scored if t["requests"].get("mesh") is not None)},
        "attempts": {"known": sum(1 for t in scored if t["requests"].get("attempts") is not None),
                     "total": sum(t["requests"]["attempts"] for t in scored if t["requests"].get("attempts") is not None)},
    }
    usage_known = [t for t in scored if t["usage"].get("status") == "known"]
    usage = {"knownTasks": len(usage_known), "unknownTasks": len(scored) - len(usage_known),
             "calls": sum(t["usage"].get("calls") or 0 for t in usage_known) if usage_known else None,
             "requests": sum(t["usage"].get("requests") or 0 for t in usage_known) if usage_known else None,
             "promptTokens": sum(t["usage"].get("promptTokens") or 0 for t in usage_known) if usage_known else None,
             "completionTokens": sum(t["usage"].get("completionTokens") or 0 for t in usage_known) if usage_known else None,
             "totalTokens": sum(t["usage"].get("totalTokens") or 0 for t in usage_known) if usage_known else None,
             "note": "仅汇总已知 usage 的任务；未知任务不按 0 计入" if usage_known else "全部任务 usage 未知（历史记录无 usage/llmCalls）"}
    known_cost = [t for t in scored if t["cost"].get("status") == "known"]
    cost = {"knownTasks": len(known_cost), "unknownOrPartialTasks": len(scored) - len(known_cost),
            "total": _round(sum(t["cost"]["total"] for t in known_cost), 8) if known_cost and len(known_cost) == len(scored) else None,
            "knownTotal": _round(sum(t["cost"]["total"] for t in known_cost), 8) if known_cost else None,
            "status": "known" if known_cost and len(known_cost) == len(scored) else ("partial" if known_cost else "unknown"),
            "note": "费用未知的任务不按 0 计入；总费用仅在全部任务已知时给出" }
    media = {
        "imageRequests": {"known": sum(1 for t in scored if t["media"]["image"].get("requests") is not None),
                          "total": sum(t["media"]["image"].get("requests") or 0 for t in scored)},
        "meshRequests": {"known": sum(1 for t in scored if t["media"]["mesh"].get("requests") is not None),
                         "total": sum(t["media"]["mesh"].get("requests") or 0 for t in scored)},
        "unverifiedTasks": sum(1 for t in tasks if t["routeUnverified"]),
    }
    return {
        "total": n, "scored": len(scored), "unverifiedExcluded": n - len(scored),
        "delivered": len(delivered), "deliveredRate": _rate(len(delivered), n),
        "digitalAssemblable": {"count": digital, "denominator": len(scored), "rate": _rate(digital, len(scored)),
                               "ofDelivered": _rate(digital, len(delivered))},
        "requirementRestored": {"count": req_ok, "denominator": len(scored), "evaluated": len(req_eval),
                                "rate": _rate(req_ok, len(scored)), "rateOfEvaluated": _rate(req_ok, len(req_eval))},
        "partsGeometryPass": {"count": parts_ok, "denominator": len(scored), "evaluated": len(req_eval),
                              "rate": _rate(parts_ok, len(scored))},
        "requirementBreakdown": breakdown,
        "targetScale": scale,
        "blind": blind,
        "qualified": q,
        "machinePass": {"count": len(machine_ids), "denominator": len(scored), "taskIds": machine_ids},
        "timings": timings, "requests": reqs, "usage": usage, "cost": cost, "media": media,
        "taskKeys": [t["case"] + ":" + str(t["arm"]) for t in tasks],
    }


def _group_key(t):
    return (t["group"], t["mode"], t["route"])


def _sort_group_key(key):
    group, mode, route = key
    return (GROUP_ORDER.get(group, 9), MODE_ORDER.get(mode, 9), ROUTES.index(route) if route in ROUTES else 99, route)


def build_summary(tasks, env, expected_routes=None, min_gain=3):
    """按组/模式/路线汇总 + 路线状态 + 同题配对/臂比较 + 数据质量。"""
    groups = {}
    for task in tasks:
        groups.setdefault(_group_key(task), []).append(task)
    group_rows = []
    for key in sorted(groups, key=_sort_group_key):
        row = {"group": key[0], "mode": key[1], "route": key[2]}
        row.update(_summarize_tasks(groups[key]))
        row["anomalies"] = sorted({a for t in groups[key] for a in t["anomalies"]})
        group_rows.append(row)
    # 臂 = 路线|模式（同题配对与逐题对照）
    arms = {}
    for task in tasks:
        arms.setdefault(task["armKey"], {})[task["case"]] = task
    # 路线状态（含未验证/未运行）
    planned = set()
    env_routes = env.get("routes") if isinstance(env, dict) else None
    if isinstance(env_routes, str):
        env_routes = [x.strip().upper() for x in env_routes.split(",") if x.strip()]
    for r in (env_routes or []) + list(expected_routes or []):
        if str(r).upper() in ROUTES:
            planned.add(str(r).upper())
    observed = {t["route"] for t in tasks if t["route"] in ROUTES}
    routes_info = {}
    for route in sorted(planned | observed, key=lambda r: ROUTES.index(r)):
        r_tasks = [t for t in tasks if t["route"] == route]
        unverified = [t for t in r_tasks if t["routeUnverified"]]
        scored = [t for t in r_tasks if not t["routeUnverified"]]
        if not r_tasks:
            status, reason = "未运行/未验证", "计划路线未产生任务（缺少外部服务或预算，记为未验证，不视作失败）"
        elif unverified and not scored:
            status = "未验证"
            reason = next((t["failure"].get("notes") or t["failure"].get("message") for t in unverified if t["failure"]), None) or "路线未验证（缺少外部服务/原型未接入）"
        elif unverified:
            status, reason = "部分未验证", "部分任务未验证，已从评分分母排除"
        else:
            status, reason = "已运行", None
        routes_info[route] = {"status": status, "reason": reason, "planned": route in planned,
                              "tasks": len(r_tasks), "scoredTasks": len(scored),
                              "unverifiedTasks": len(unverified),
                              "taskIds": [t["case"] + ":" + str(t["arm"]) for t in r_tasks]}
    # 同题配对表：每题各臂指标
    case_ids = sorted({t["case"] for t in tasks})
    paired_cases = []
    for cid in case_ids:
        row = {"case": cid, "group": next(t["group"] for t in tasks if t["case"] == cid), "arms": {}}
        for arm_key in sorted(arms, key=lambda k: (k.split("|")[0], MODE_ORDER.get(k.split("|")[-1], 9), k)):
            t = arms[arm_key].get(cid)
            if not t:
                continue
            row["arms"][arm_key] = {
                "delivered": t["delivered"], "digital": t["digital"]["ok"],
                "requirement": t["requirement"]["requirementTierOk"] if t["requirement"].get("evaluated") else None,
                "partsGeometry": t["requirement"]["partsGeometryOk"] if t["requirement"].get("evaluated") else None,
                "breakdown": "unverified" if t["routeUnverified"] else t["requirement"].get("category"),
                "bricks": t["targetBlock"].get("actual"), "target": t["target"],
                "ratio": t["targetBlock"].get("ratio"), "absError": t["targetBlock"].get("absError"),
                "endToEndS": t["timings"].get("endToEndS"),
                "machinePass": t["qualified"].get("machinePass"),
                "qualifiedStatus": t["qualified"]["status"],
                "costStatus": t["cost"].get("status"),
            }
        paired_cases.append(row)
    comparisons = _build_comparisons(tasks, arms, min_gain=min_gain)
    anomalies = sorted({a for t in tasks for a in t["anomalies"]})
    return {
        "overall": _summarize_tasks(tasks),
        "groups": group_rows,
        "arms": [{"armKey": k, "route": k.split("|")[0], "mode": k.split("|")[-1],
                  "cases": sorted(v)} for k, v in sorted(arms.items())],
        "routes": routes_info,
        "pairedCases": paired_cases,
        "comparisons": comparisons,
        "dataQuality": {
            "anomalies": anomalies,
            "assertionReplayMismatches": sorted({t["case"] + ":" + str(t["arm"]) for t in tasks if t["assertion"].get("replayMatch") is False}),
            "missingEvidence": sorted({t["case"] + ":" + str(t["arm"]) for t in tasks
                                       if t["delivered"] and not t["digital"]["checks"]["model_3d_readable"]["ok"]}),
            "routeUnverifiedTasks": sorted({t["case"] + ":" + str(t["arm"]) for t in tasks if t["routeUnverified"]}),
        },
    }


def _arm_counts(tasks):
    """臂级计数（用于同题配对比较）。"""
    scored = [t for t in tasks if not t["routeUnverified"]]
    blind_valid = [t for t in scored if t["blind"].get("valid")]
    return {
        "total": len(tasks), "scored": len(scored), "delivered": sum(1 for t in scored if t["delivered"]),
        "digital": sum(1 for t in scored if t["digital"]["ok"]),
        "requirement": sum(1 for t in scored if t["requirement"].get("evaluated") and t["requirement"]["requirementTierOk"]),
        "partsGeometry": sum(1 for t in scored if t["requirement"].get("evaluated") and t["requirement"]["partsGeometryOk"]),
        "scaleOnlyFail": sum(1 for t in scored if t["requirement"].get("category") == "scale_only_fail"),
        "machinePass": sum(1 for t in scored if t["qualified"].get("machinePass")),
        "blindValid": len(blind_valid),
        "subjectRecognized": sum(1 for t in blind_valid if t["blind"].get("subjectRecognized")),
        "qualified": (sum(1 for t in scored if t["qualified"].get("qualified") is True)
                      if blind_valid and len(blind_valid) == len([t for t in scored if t["delivered"]]) else None),
    }


def _build_comparisons(tasks, arms, min_gain=3):
    """同题配对比较：同模式不同路线（A/B/C/D/E）、同路线不同模式（基线 fast/fidelity）。"""
    arm_keys = sorted(arms, key=lambda k: (ROUTES.index(k.split("|")[0]) if k.split("|")[0] in ROUTES else 99,
                                           MODE_ORDER.get(k.split("|")[-1], 9), k))
    out = []
    for i, left in enumerate(arm_keys):
        for right in arm_keys[i + 1:]:
            l_route, l_mode = left.split("|")[0], left.split("|")[-1]
            r_route, r_mode = right.split("|")[0], right.split("|")[-1]
            if not (l_route == r_route or l_mode == r_mode):
                continue
            common = sorted(set(arms[left]) & set(arms[right]))
            if not common:
                continue
            has_m = any(c.startswith("M") for c in common)
            has_r = any(c.startswith("R") for c in common)
            scopes = [("M", "M")] if has_m else []
            scopes += [("R", "R")] if has_r else []
            if has_m and has_r:
                scopes.append(("all", None))
            for scope, prefix in scopes:
                cases = [c for c in common if (prefix is None or c.startswith(prefix))]
                if not cases:
                    continue
                l_tasks = [arms[left][c] for c in cases]
                r_tasks = [arms[right][c] for c in cases]
                lc, rc = _arm_counts(l_tasks), _arm_counts(r_tasks)
                flips = {}
                for metric, key in (("digital", lambda t: t["digital"]["ok"]),
                                    ("requirement", lambda t: t["requirement"].get("requirementTierOk") if t["requirement"].get("evaluated") else None),
                                    ("machinePass", lambda t: t["qualified"].get("machinePass"))):
                    flips[metric] = [c for c in cases if key(arms[left][c]) != key(arms[right][c])]
                l_el = _quantiles([t["timings"].get("endToEndS") for t in l_tasks])
                r_el = _quantiles([t["timings"].get("endToEndS") for t in r_tasks])
                diffs = [arms[right][c]["timings"]["endToEndS"] - arms[left][c]["timings"]["endToEndS"]
                         for c in cases if arms[right][c]["timings"].get("endToEndS") is not None
                         and arms[left][c]["timings"].get("endToEndS") is not None]
                l_cost = all(t["cost"].get("status") == "known" for t in l_tasks)
                r_cost = all(t["cost"].get("status") == "known" for t in r_tasks)
                l_total = sum(t["cost"]["total"] for t in l_tasks) if l_cost else None
                r_total = sum(t["cost"]["total"] for t in r_tasks) if r_cost else None
                entry = {
                    "left": {"armKey": left, "route": l_route, "mode": l_mode},
                    "right": {"armKey": right, "route": r_route, "mode": r_mode},
                    "scope": scope, "pairs": len(cases), "cases": cases,
                    "leftCounts": lc, "rightCounts": rc,
                    "delta": {"digital": rc["digital"] - lc["digital"],
                              "requirement": rc["requirement"] - lc["requirement"],
                              "partsGeometry": rc["partsGeometry"] - lc["partsGeometry"],
                              "machinePass": rc["machinePass"] - lc["machinePass"]},
                    "flips": flips,
                    "elapsed": {"left": l_el, "right": r_el,
                                "ratioP50": _round(r_el["p50"] / l_el["p50"], 3) if l_el.get("p50") and r_el.get("p50") else None,
                                "pairedDiffMedian": _round(statistics.median(diffs), 2) if diffs else None},
                    "cost": {"leftKnown": l_cost, "rightKnown": r_cost, "leftTotal": l_total,
                             "rightTotal": r_total,
                             "ratio": _round(r_total / l_total, 3) if l_total and r_total is not None else None,
                             "note": None if l_cost and r_cost else "费用未知/不完整，不按 0 比较"},
                }
                entry["decisionPreconditions"] = _decision_preconditions(
                    l_tasks, r_tasks, lc, rc, entry, l_route, r_route, min_gain=min_gain)
                out.append(entry)
    return out


def _decision_preconditions(l_tasks, r_tasks, lc, rc, entry, l_route, r_route, min_gain=3):
    """方案 05 决策门槛的可判定性核对（左=基线，右=候选；只核对可机算条件，不作路线胜负结论）。"""
    if l_route == r_route or "A" not in (l_route, r_route):
        return {"applicable": False, "note": "同一路线不同模式（基线 fast vs fidelity）或双方均非基线 A：不套用路线决策门槛"}
    base, cand = (lc, rc) if l_route == "A" else (rc, lc)
    blind_ready = (base["blindValid"] == base["delivered"] and cand["blindValid"] == cand["delivered"]
                   and base["delivered"] > 0 and cand["delivered"] > 0)
    q_gain = (cand["qualified"] - base["qualified"]) if blind_ready else None
    if blind_ready:
        gain = {"status": "可判定", "baseline": base["qualified"], "candidate": cand["qualified"],
                "gain": q_gain, "pass": q_gain >= min_gain, "threshold": min_gain,
                "verdict": (f"达到（≥{min_gain} 件）" if q_gain >= min_gain else
                            (f"差 1 件（需复核）" if q_gain == min_gain - 1 else "未达到"))}
        if entry["scope"] == "R":
            r_cond = {"status": "可判定", "baseline": base["qualified"], "candidate": cand["qualified"],
                      "pass": cand["qualified"] >= base["qualified"]}
        elif entry["scope"] == "M":
            r_cond = {"status": "不适用（本比较仅 M 组）", "pass": None}
        else:
            r_cond = {"status": "不可判定（本比较范围混含 M/R，需单独看 R 组配对）", "pass": None}
    else:
        gain = {"status": "不可判定（缺盲评或盲评不完整）", "pass": None,
                "note": "合格数依赖盲评；本轮不执行盲评，不能给出合格数增减"}
        r_cond = {"status": "不可判定（缺盲评）", "pass": None}
    new_integrity = sorted({t["case"] for t in r_tasks if t["delivered"] and not t["digital"]["ok"]}
                           - {t["case"] for t in l_tasks if t["delivered"] and not t["digital"]["ok"]})
    el_ratio = entry["elapsed"].get("ratioP50")
    cost_ratio = entry["cost"].get("ratio")
    cost_ok = entry["cost"].get("leftKnown") and entry["cost"].get("rightKnown")
    return {
        "applicable": True, "baselineRoute": "A", "minQualifiedGain": min_gain,
        "conditions": {
            "qualifiedGainAtLeast3": gain,
            "rGroupQualifiedNonDecrease": r_cond,
            "digitalNonDecrease": {"status": "可判定", "baseline": base["digital"], "candidate": cand["digital"],
                                   "pass": cand["digital"] >= base["digital"]},
            "noNewIntegrityFailures": {"status": "可判定", "newFailures": new_integrity,
                                       "pass": not new_integrity,
                                       "note": "完整性失败 = 已交付但数字可拼装性未过；新增即未过"},
            "costWithin120Pct": {"status": "可判定" if cost_ok else "不可判定（成本未知/不完整）",
                                 "ratio": cost_ratio,
                                 "pass": (cost_ratio is not None and cost_ratio <= 1.2) if cost_ok else None},
            "p50Within120Pct": {"status": "可判定" if el_ratio is not None else "不可判定（耗时缺失）",
                                "ratio": el_ratio, "pass": (el_ratio is not None and el_ratio <= 1.2) if el_ratio is not None else None},
        },
        "overall": "不可判定（缺盲评）" if not blind_ready else (
            "全部可判定条件满足" if all((c.get("pass") is True) for c in (
                gain, r_cond, {"pass": cand["digital"] >= base["digital"]},
                {"pass": not new_integrity}, {"pass": (cost_ratio is not None and cost_ratio <= 1.2) if cost_ok else None},
                {"pass": (el_ratio is not None and el_ratio <= 1.2) if el_ratio is not None else None})) else "存在未满足或不可判定条件"),
        "note": "仅核对方案 05 决策门槛的可判定条件；不作路线胜负结论，最终裁定见决策报告。",
    }


# ================================================================ 报告渲染
def _public(task):
    """剥离内部大字段，得到可 JSON 序列化的任务结果。"""
    return {k: v for k, v in task.items() if not k.startswith("_") and k != "spec"}


def build_report(round_dir, default_route=None, blind=None, expected_routes=None, label=None, min_gain=3):
    """评估整轮：返回 (report, tasks)。"""
    round_dir = os.path.abspath(round_dir)
    entries, env = discover_round(round_dir)
    specs = _specs()
    tasks = [evaluate_entry(e, specs, ROOT, default_route, blind) for e in entries]
    versions = {"M": compute_assertion_version("M"), "R": compute_assertion_version("R")}
    summary = build_summary(tasks, env, expected_routes, min_gain=min_gain)
    report = {
        "schemaVersion": SCHEMA_VERSION,
        "caseSetId": CASE_SET_ID,
        "frozenOn": FROZEN_ON,
        "label": label or env.get("label") or os.path.basename(round_dir),
        "roundDir": _rel(round_dir),
        "environment": {k: env.get(k) for k in ("label", "startedAt", "finishedAt", "cases", "modes",
                                                 "routes", "concurrency", "timeoutS", "modelConfigured",
                                                 "codeHead", "worktreeDirty", "shapeExperiment") if k in env},
        "assertionVersions": {k: v["id"] for k, v in versions.items()},
        "policy": {
            "unit": "用户发起的一次任务（一个单例记录）",
            "denominator": "全部发起任务数（含失败/未交付；路线未验证任务单列并排除评分分母）",
            "digitalAssemblability": "统一校验重算 ∧ 最终门禁重放 ∧ 版本与哈希一致 ∧ 步骤可读（steps+md） ∧ 3D 产物可读（model+viz）",
            "requirementRestoration": "原 requirement_tier 全通过；另报仅部位与几何特征通过数（不含块数规模项）",
            "qualified": "数字可拼装性 ∧ 主体辨识度 ∧ 需求还原度；缺盲评标“不可判定（缺盲评）”，不判合格",
            "targetScale": "保留 bricks/targetBlocks >= 0.5 门槛；另报 abs(实际-目标)/目标，过线不等于接近目标",
            "cost": "端到端与阶段耗时含保底/重试；请求数含 draw/评审/修订/LLM/图像/Mesh；费用未知不按 0 比较",
            "blindReview": "本轮未执行（用户决定）；不伪造、不补 0、不用高保真自带模型评分代替",
            "minQualifiedGain": min_gain,
        },
        "blindReview": {
            "executed": bool(blind), "status": "已提供盲评输入" if blind else "待盲评/不可判定",
            "note": ("用户已决定本轮盲评先不做；评价器只发布机器指标，不作路线胜负结论。" if not blind else
                     "盲评结果已提供；仅按合法 3 人盲评计算主体辨识度与美观度。"),
        },
        "tasks": [_public(t) for t in tasks],
        "summary": summary,
        "limitations": [
            "单轮、每臂每例 1 次；不宣称统计显著。",
            "数字校验通过不等于实物拼装验证。",
            "历史记录缺少 usage/llmCalls/费用与 shapeRoute：用量/费用标未知，路线按调用方显式声明或标未知。",
            "高保真自带模型评分仅为诊断，不代替 3 人盲评。",
        ],
    }
    return report, tasks


def _trial_group_for(tasks):
    """试算 3 件的机器判定校验（角色与指标必须一致，避免选例与结论不符）。"""
    selected = []
    for item in TRIAL_SELECTION:
        hits = [t for t in tasks if t["case"] == item["case"]
                and (t["arm"] == item["arm"] or str(t["arm"]).endswith("-" + item["arm"])
                     or (t["mode"] == item["arm"] and t["route"] in ("A", "未知")))]
        if not hits:
            raise SystemExit(f"试算选例未找到：{item['case']} {item['arm']}")
        task = hits[0]
        role = item["role"]
        if role == "成功":
            ok = task["delivered"] and task["digital"]["ok"] and task["requirement"]["requirementTierOk"]
        elif role == "仅块数不达标":
            ok = (task["delivered"] and task["digital"]["ok"] and task["requirement"]["evaluated"]
                  and not task["requirement"]["requirementTierOk"] and task["requirement"]["partsGeometryOk"]
                  and task["targetBlock"].get("thresholdMet") is False
                  and task["requirement"].get("category") == "scale_only_fail")
        else:
            ok = not task["delivered"]
        if not ok:
            raise SystemExit(f"试算选例 {item['case']} {item['arm']} 不满足角色「{role}」的机器判定条件，拒绝生成试算文档")
        selected.append({"task": task, "role": role, "reason": item["reason"]})
    return selected


def _fmt(value, unit=""):
    """数字/空值展示（未知一律“未知”，不显示 0）。"""
    if value is None:
        return "未知"
    if isinstance(value, float):
        return f"{value:.2f}{unit}"
    return f"{value}{unit}"


def _line_hints(task):
    """为试算文档生成“文件:行号”定位：单例/run 关键字段与产物路径（生成时读取真实文件）。"""
    root = ROOT
    rec_path = os.path.join(root, task["recordPath"]) if task["recordPath"] else None
    run_rel = task["evidence"].get("runRecord")
    run_path = os.path.join(root, run_rel) if run_rel else None
    hints = {"case": [], "assertionStart": None, "run": [], "files": []}
    rec_needles = [f'"case": "{task["case"]}"', f'"runId": "{task["runId"]}"' if task["runId"] else None,
                   f'"taskOk": {str(task["taskOk"]).lower()}']
    for needle in [x for x in rec_needles if x]:
        line = _line_of(rec_path, needle) if rec_path else None
        if line:
            hints["case"].append((needle, line))
    # 断言区段（assertion.metrics）起点：bricks 等字段在 runRecord.scaleMetrics 也会出现，优先定位断言区
    assert_start = _line_of(rec_path, '"assertion": {') if rec_path else None
    hints["assertionStart"] = assert_start
    mt = task["targetBlock"]
    if assert_start:
        asserted = [f'"bricks": {mt["actual"]}', f'"bricks_ratio": {mt["ratio"]}',
                    f'"target_blocks": {mt["target"]}',
                    f'"final_gate_ok": {str(task["digital"]["checks"]["final_gate_replay"]["ok"]).lower()}',
                    f'"assertion_ok": {str(task["assertion"].get("freshAssertionOk")).lower()}']
        if not task["delivered"]:
            asserted += ['"skipped": "任务未成功（无最终产物）"', '"outcome": "failed"']
        for needle in asserted:
            if task["targetBlock"].get("actual") is None and needle.startswith(('"bricks":', '"bricks_ratio"', '"target_blocks"')):
                continue
            line = _line_of_from(rec_path, needle, assert_start)
            if line:
                hints["case"].append((needle, line))
    run_needles = [f'"runId": "{task["runId"]}"' if task["runId"] else None,
                   '"finalGateReplay":', '"revisionChain":', '"drawAttempts":', '"timeline":',
                   '"finalModelHash":']
    for needle in [x for x in run_needles if x]:
        line = _line_of(run_path, needle) if run_path else None
        if line:
            hints["run"].append((needle, line))
    for key in ("model", "solution", "md", "viz"):
        rel = task["evidence"].get(key)
        if rel:
            full = os.path.join(root, rel)
            try:
                size = os.path.getsize(full)
            except OSError:
                size = None
            hints["files"].append({"kind": key, "path": rel, "bytes": size})
    return hints


def render_trial_markdown(report, tasks):
    """生成《评价体系试算.md》：口径、选例依据、3 件逐项试算、汇总分母、复核命令与后续复用。"""
    selected = _trial_group_for(tasks)
    lines = []
    add = lines.append
    add("# 生成质量评价体系 · 历史任务试算")
    add("")
    add("> 对应方案：《2026-12-15-造型生成质量与技术路线对照方案》02 项  ")
    add(f"> 试算数据：`{report['roundDir']}/`（历史 40 臂，只读；轮次标签 `{report['label']}`，"
        f"代码 HEAD `{(report['environment'] or {}).get('codeHead') or '未知'}`）  ")
    add(f"> 评价器：`tools/shape_eval.py`（schema `{report['schemaVersion']}`，清单 `{report['caseSetId']}`，"
        f"冻结日 {report['frozenOn']}）  ")
    add("> 盲评：**本轮未执行**（用户已决定本轮盲评先不做）；合格数按口径标“不可判定（缺盲评）”，"
        "不伪造视觉分、不用高保真自带模型评分代替盲评。")
    add("")
    add("## 一、口径与分母")
    add("")
    add("| 维度 | 判定口径 | 未知/缺失处理 |")
    add("|---|---|---|")
    add("| 1. 数字可拼装性 | 统一校验重算 ∧ 最终门禁重放 ∧ 版本与哈希一致 ∧ 步骤可读（solution.steps+拼装步骤 md）"
        " ∧ 3D 产物可读（最终 model JSON+viz HTML） | 任一项失败或证据缺失即不通过 |")
    add("| 2. 主体辨识度 | 3 人独立盲评，≥2 人写出清单预定义的可接受主体名称 | 本轮未盲评 → **待盲评/不可判定**；无成品不进入盲评 |")
    add("| 3. 需求还原度 | 原 `requirement_tier` 全通过；另报“仅部位与几何特征通过数”（不含块数规模项） | 未交付/无断言 → 不通过；仅块数不达标单列 |")
    add("| 美观度 | 3 人独立打 1–5 分，取每件中位数（仅诊断，不参与合格判定） | 未盲评 → 无数值；高保真自带模型评分仅诊断 |")
    add("| 块数偏差 | 实际/目标、`abs(实际-目标)/目标`；保留 `实际/目标 >= 0.5` 门槛，另报误差是否 ≤10%/20% | 无产物 → 未知；过线不等于接近目标 |")
    add("| 耗时与成本 | 端到端 P50/P90、各阶段耗时、draw/评审/修订/LLM/图像/Mesh 请求数、用量与总费用（含重试/保底） | 无法获得 → **未知**，不按 0 比较 |")
    add("| **合格判定** | 前三项（数字可拼装性 ∧ 主体辨识度 ∧ 需求还原度）同时满足 | 缺盲评 → **不可判定（缺盲评）**；未交付直接判不合格 |")
    add("")
    add("- **分母**：以“用户发起的一次任务”为单位，全部发起任务数作分母（含未交付）；"
        "本次试算为 3 件（1 成功 + 1 仅块数不达标 + 1 未交付），逐项同时给出分子/分母。")
    add("- **结果可复核**：每个结论均给 `文件名:行号`（字段首次出现行）与产物路径；"
        "试算由 `python -m tools.shape_eval --round <轮次> --default-route A --trial --out <本文件>` 生成，"
        "机器判定条件不满足时拒绝出文档。")
    add("- **路线口径**：历史 40 臂记录无 `shapeRoute` 字段（当时未启用路线实验入口）；本次按调用方显式声明 "
        "`--default-route A` 归为路线 A（现有算子；fast/fidelity 为两种模式），"
        "每任务 `routeSource=round_override`，不伪造记录字段。")
    add("")
    add("## 二、试算选例与选择依据")
    add("")
    add("| 角色 | 任务 | 模式/路线 | 选择依据（机器条件 + 说明） | 单例记录 |")
    add("|---|---|---|---|---|")
    for item in selected:
        t = item["task"]
        add(f"| {item['role']} | {t['case']} {t['name']} | {t['mode']} / {t['route']} | {item['reason']} | "
            f"`{t['recordPath']}` |")
    add("")
    add("选例均为 `artifacts/e2e-20/20261114-1332-mode20-paired/` 内历史任务，只读不改；"
        "三件覆盖三种判定边界：成功（机器两项通过但缺盲评）、仅块数不达标（造型通过、规模未过线）、未交付（失败计入分母）。")
    add("")
    add("## 三、逐项试算")
    add("")
    for idx, item in enumerate(selected, 1):
        t, role = item["task"], item["role"]
        hints = _line_hints(t)
        mt, dg, req, q = t["targetBlock"], t["digital"], t["requirement"], t["qualified"]
        add(f"### 3.{idx} {role}：{t['case']} {t['name']}（{t['mode']} / 路线 {t['route']}）")
        add("")
        add(f"- 断言：`{'通过' if t['assertion'].get('freshAssertionOk') else '未通过' if t['assertion'].get('freshAssertionOk') is False else '未评估'}`"
            f"（来源：`{t['assertion'].get('source')}`；记录内断言重放一致："
            f"{'是' if t['assertion'].get('replayMatch') else '否' if t['assertion'].get('replayMatch') is False else '不适用'}）；"
            f"run 记录 `{t['evidence'].get('runRecord') or '缺失'}`；run_id `{t['runId'] or '未知'}`。")
        add("")
        add("**证据定位（文件:行号，字段首次出现行）**")
        add("")
        add("| 文件 | 定位 | 说明 |")
        add("|---|---|---|")
        if t["recordPath"]:
            loc = "；".join(f"`{needle}` → L{line}" for needle, line in hints["case"][:12]) or "—"
            note = "单例记录（顶层字段 + 断言 metrics）"
            if hints.get("assertionStart"):
                note += f"，断言区自 L{hints['assertionStart']} 起"
            add(f"| `{t['recordPath']}` | {loc} | {note} |")
        if hints["run"]:
            loc = "；".join(f"`{needle}` → L{line}" for needle, line in hints["run"][:6])
            add(f"| `{t['evidence'].get('runRecord') or '缺失'}` | {loc} | run 记录（门禁重放/版本链/请求/时间线） |")
        for info in hints["files"]:
            extra = "（初稿模型；无最终方案，不构成交付）" if (info["kind"] == "model" and not t["delivered"]) else ""
            add(f"| `{info['path']}` | {info['bytes']} 字节 | {info['kind']} 产物（已读取，可复核）{extra} |")
        if not hints["files"]:
            add("| — | — | 无最终 model/solution/md/viz 产物（未交付） |")
        add("")
        add("**逐项结果**")
        add("")
        add("| 维度 | 结果 | 证据/原因 |")
        add("|---|---|---|")
        add(f"| 交付 | {'是' if t['delivered'] else '否'} | 四态 `{t['outcome']}`；"
            f"{'最终产物齐全可读' if t['delivered'] else (t.get('undeliveredReason') or '未交付')} |")
        if dg.get("evaluated") is False:
            add(f"| 1. 数字可拼装性 | **未通过（未交付，未评估）** | {'；'.join(dg['reasons'][:2])}；"
                "五项检查未执行（无最终方案/证据） |")
        else:
            dv = "通过" if dg["ok"] else "未通过"
            add(f"| 1. 数字可拼装性 | **{dv}** | 统一校验重算={'通过' if dg['checks']['unified_validation']['ok'] else '未通过'}；"
                f"最终门禁重放={'通过' if dg['checks']['final_gate_replay']['ok'] else '未通过'}；"
                f"版本哈希={'一致' if dg['checks']['version_hash']['ok'] else '不一致'}；"
                f"步骤可读={'是' if dg['checks']['steps_readable']['ok'] else '否'}；"
                f"3D 产物可读={'是' if dg['checks']['model_3d_readable']['ok'] else '否'}"
                + (f"；未过项：{'；'.join(dg['reasons'][:3])}" if not dg["ok"] else "") + " |")
        bl = t["blind"]
        add(f"| 2. 主体辨识度 | **{bl['status']}** | 3 人盲评结果缺失；预设可接受主体名：{'、'.join(bl['acceptableSubjects'])}；"
            f"本轮不执行盲评（用户决定），不补 0、不编造 |")
        add(f"| 美观度（诊断） | **待盲评/不可判定** | 盲评 1–5 分中位数缺失；高保真自带模型评分"
            f"={_fmt(t['diagnostic'].get('builtinReviewOverall'))}（仅诊断，不代替盲评；快速无评审不补 0） |")
        if req.get("evaluated"):
            scale_only = "（仅块数不达标）" if req["category"] == "scale_only_fail" else ""
            add(f"| 3. 需求还原度 | **{'通过' if req['requirementTierOk'] else '未通过'}**{scale_only} | "
                f"requirement_tier={'全通过' if req['requirementTierOk'] else '；'.join(req['requirementErrors'][:3])}；"
                f"部位与几何特征={'通过' if req['partsGeometryOk'] else '未通过'}"
                f"（{req['featureChecksPassed']}/{req['featureChecksTotal']} 项检查通过）"
                + (f"；仅块数项：{'；'.join(req['scaleErrors'][:2])}" if req.get("scaleErrors") else "") + " |")
            add(f"| 仅部位与几何特征通过数 | **{'是' if req['partsGeometryOk'] else '否'}** | "
                f"排除块数规模项后，部位存在性与 {req['featureChecksTotal']} 项逐题检查"
                f"{'全部通过' if req['partsGeometryOk'] else '存在失败'}（分类：{req['category']}） |")
        else:
            add("| 3. 需求还原度 | **未评估（未交付）** | 无最终方案，无法执行 requirement_tier；未交付直接判不合格 |")
            add("| 仅部位与几何特征通过数 | **否（未评估）** | 无最终产物 |")
        if mt.get("actual") is not None:
            add(f"| 块数偏差 | 实际 {mt['actual']} / 目标 {mt['target']} = {mt['ratio']}；"
                f"abs 误差 {mt['errorPct']}% | 门槛 ≥{mt['threshold']:.0%}："
                f"{'达标' if mt['thresholdMet'] else '未达标'}；误差 ≤10%/20%："
                f"{'是' if mt['within10Pct'] else '否'}/{'是' if mt['within20Pct'] else '否'}；"
                f"{mt['note']} |")
        else:
            add("| 块数偏差 | **未知** | 无最终方案，无实际块数；不按 0 或目标值填补 |")
        tg = t["timings"]
        st = "、".join(f"{k} {v['seconds']}s" if v.get("seconds") is not None else f"{k} 未知"
                       for k, v in (tg.get("stages") or {}).items()) or "无"
        add(f"| 耗时 | 端到端 **{_fmt(tg.get('endToEndS'))}s**（{tg.get('endToEndSource') or '未知'}）；"
            f"服务端 {_fmt(tg.get('serverElapsedS'))}s；尝试 {tg.get('attemptCount')} 次；"
            f"保底 {'有' if tg.get('fallbackUsed') else '无'} | 各阶段：{st}（未闭合阶段标未知，不补 0） |")
        rq = t["requests"]
        add(f"| 请求数 | draw {_fmt(rq.get('draw'))}；评审 {_fmt(rq.get('review'))}；修订 {_fmt(rq.get('revise'))}；"
            f"LLM 总请求 {_fmt(rq.get('llmTotal'))}；图像 {_fmt(rq.get('image'))}；Mesh {_fmt(rq.get('mesh'))} | "
            f"draw=各尝试累计编号最大值之和；评审/修订=显式字段或 timeline 轮次；"
            f"历史记录无 llmCalls，LLM 总请求标未知 |")
        us, co = t["usage"], t["cost"]
        add(f"| 用量 | **{us.get('status')}**（LLM tokens {_fmt(us.get('totalTokens'))}，调用 {_fmt(us.get('calls'))} 次） | "
            f"{'；'.join(us.get('notes') or []) or '—'}；图像/Mesh 用量："
            f"图像 {t['media']['image'].get('status')}，Mesh {t['media']['mesh'].get('status')} |")
        add(f"| 总费用 | **{co.get('status')}**（总额 {_fmt(co.get('total'))}） | "
            f"分项：LLM {co['components']['llm']['status']}、图像 {co['components']['image']['status']}、"
            f"Mesh {co['components']['mesh']['status']}；{'；'.join(co.get('notes') or [])} |")
        machine_txt = ("未评估（未交付）" if not t["delivered"] else
                       ("通过" if q.get("machinePass") else "未通过"))
        add(f"| **合格判定** | **{q['status']}** | {'；'.join(q.get('reasons') or []) or '—'}；"
            f"机器两项（数字+需求）={machine_txt} |")
        add("")
    # 汇总
    agg = _summarize_tasks([item["task"] for item in selected])
    add("## 四、试算汇总（分母 = 3 件发起任务）")
    add("")
    add("| 指标 | 分子 / 分母 | 说明 |")
    add("|---|---|---|")
    add(f"| 交付 | {agg['delivered']} / {agg['total']} | 未交付 1 件（M11 fast） |")
    add(f"| 1. 数字可拼装性 | {agg['digitalAssemblable']['count']} / {agg['total']} | "
        f"未过：M11 fast（未交付）；M17/M09 五项全过 |")
    add(f"| 2. 主体辨识度 | 待盲评 / 不可判定 | 有效盲评样本 0；不用高保真自带评分替代 |")
    add(f"| 3. 需求还原度（requirement_tier） | {agg['requirementRestored']['count']} / {agg['total']} | "
        f"已评估 {agg['requirementRestored']['evaluated']} 件；M17 全过、M09 仅块数未过、M11 未评估 |")
    bd = agg["requirementBreakdown"]
    bd_txt = "、".join(f"{label} {bd.get(key, 0)}" for key, label in (
        ("pass", "通过"), ("scale_only_fail", "仅块数不达标"), ("shape_fail", "造型/几何不达标"),
        ("other", "其它"), ("undelivered", "未交付"), ("not_evaluated", "未评估")) if bd.get(key))
    add(f"| 仅部位与几何特征通过数 | {agg['partsGeometryPass']['count']} / {agg['total']} | "
        f"排除块数规模项：M17、M09 通过；M11 未评估（分类：{bd_txt}） |")
    add(f"| 块数达标（≥0.5 门槛） | {agg['targetScale']['met']} / {agg['targetScale']['evaluated']}（已交付） | "
        f"绝对相对误差均值 {_fmt(agg['targetScale']['meanAbsError'])}、中位 {_fmt(agg['targetScale']['medianAbsError'])}；"
        f"≤20% 误差 {agg['targetScale']['within20Pct']} 件 |")
    add(f"| 机器两项同时满足（数字+需求） | {agg['machinePass']['count']} / {agg['total']} | M17 通过；M09 仅块数未过；M11 未交付 |")
    add(f"| **合格（前三项同时满足）** | **不可判定（缺盲评）** | 已知不合格 {agg['qualified'].get('knownFailures')} 件（M11），"
        f"待盲评 {agg['qualified'].get('undetermined')} 件（M17、M09）；不把未知当 0 或当合格 |")
    add(f"| 端到端耗时 | P50 {_fmt(agg['timings']['endToEnd'].get('p50'))}s / P90 {_fmt(agg['timings']['endToEnd'].get('p90'))}s | n={agg['timings']['endToEnd'].get('n')}（3 件）；单轮样本不作显著结论 |")
    add(f"| 费用 | 未知 | 3 件历史 run 记录均无 usage/llmCalls/费用字段；不按 0 成本比较 |")
    add("")
    add("**判定说明**：")
    add("")
    add("1. **合格数**：口径要求“数字可拼装性 ∧ 主体辨识度 ∧ 需求还原度”三项同时满足；"
        "本轮盲评未执行，因此 3 件试算的合格数只能标“不可判定（缺盲评）”，不能写 0 或 1。")
    add("2. **已知不合格**：M11 fast 未交付，按“超时、无产物、证据不完整都不算合格”直接判不合格并单列原因。")
    add("3. **敏感性说明（不改变本轮结论）**：若未来盲评确认 M17 主体可辨（≥2 人写出“悉尼歌剧院/歌剧院/贝壳歌剧院”等预设名），"
        "则 M17 三项全过、合格 1/3；M09 因仅块数不达标仍不合格；M11 未交付不合格。盲评完成前不发布该结论。")
    add("4. **仅块数不达标**：M09 fast 实际 47/目标 100（比值 0.47，误差 53%）；同题高保真 M09 fidelity 实际 55/100=0.55、"
        "需求断言通过，说明差异在规模而非造型检查项；门槛 ≥0.5 保留，但 0.55 也仅略过线（误差 45%），过线不等于接近目标。")
    add("5. **M17 fast 偏差方向**：实际 322/目标 260，比值 1.2385（过线）但绝对误差 23.85%，"
        "说明“达到下限”不等于“接近目标”；块数偏差须与门槛分开报告。")
    add("")
    add("## 五、盲评补做与后续轮次复用")
    add("")
    add("- 未来盲评输入格式（`--blind <盲评.json>`）：")
    add("")
    add("```json")
    add('{"reviewers": 3, "tasks": [{"runId": "…", "case": "M17", "route": "A", "mode": "fast",')
    add('  "reviews": [{"reviewer": "P1", "subject": "歌剧院", "aesthetic": 4},')
    add('              {"reviewer": "P2", "subject": "悉尼歌剧院", "aesthetic": 5},')
    add('              {"reviewer": "P3", "subject": "贝壳歌剧院", "aesthetic": 4}]}]}')
    add("```")
    add("")
    add("  评价器按清单预定义的可接受主体名归一匹配（≥2 人命中算主体可辨），美观度取 3 人中位数；"
        "不足 3 人有效盲评标“不可判定（盲评不完整）”，不补分。")
    add("- 三类轮次复用（同一评价器与分母口径）：")
    add("")
    add("```powershell")
    add("# 基线：M20 × fast/fidelity（无 shapeRoute 时显式声明路线 A）")
    add("python -m tools.shape_eval --round artifacts/e2e-20/<baseline 轮次目录> --default-route A --json-out <baseline.json>")
    add("")
    add("# 路线初筛：6 题 × A–E，每臂目录 <CASE>/<route>-<mode>/；M 组 fast 主对照")
    add("python -m tools.shape_eval --round artifacts/e2e-20/<screening 轮次目录> --default-route A --expected-routes A,B,C,D,E --json-out <screening.json>")
    add("")
    add("# 冻结确认：M20+R10 × A/候选，同题配对；盲评完成后带 --blind")
    add("python -m tools.shape_eval --round artifacts/e2e-20/<confirm 轮次目录> --default-route A --blind <blind.json> --json-out <confirm.json>")
    add("```")
    add("")
    add("  输出包含按组/模式/路线汇总、路线状态（E 未验证单列、不计失败）、同题配对表 `pairedCases`、"
        "臂比较 `comparisons`（含方案 05 决策门槛可判定性核对）。")
    add("")
    add("## 六、限制与未解决项")
    add("")
    add("- 盲评未执行：主体辨识度、美观度与合格数均不可判定；本轮只发布机器指标，不作路线胜负结论。")
    add("- 历史 run 记录无 `usage`/`llmCalls`/费用字段；`server.log` 仅对部分非流式请求记录 completion tokens 且并发交错无 run 归属，无法按任务归集，因此费用标未知。")
    add("- 历史证据目录未复制 viz HTML；3D 产物可读性从 `artifacts/viz/` 读取（本次 3 件中 M17/M09 均存在）。后续轮次应确保 viz 随证据归档，否则按“证据不完整”判不通过。")
    add("- 断言版本只覆盖断言链路源码；统一校验/哈希依赖的生产规则由轮次 `codeHead` 锁定（本试算历史轮次 codeHead=`87ea342`）。")
    add("- 高保真自带模型评分只作诊断，不代替盲评；快速模式无评审不补 0。")
    add("")
    return "\n".join(lines) + "\n"


# ================================================================ CLI
def main(argv=None):
    """CLI：评估轮次（JSON）或生成 3 件历史试算文档（--trial）。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="造型生成质量评价体系（方案 02）")
    parser.add_argument("--round", required=True, help="轮次证据目录")
    parser.add_argument("--default-route", default=None, help="记录缺 shapeRoute 时显式声明的路线（如 A）")
    parser.add_argument("--expected-routes", default=None, help="计划路线，逗号分隔（如 A,B,C,D,E）")
    parser.add_argument("--min-qualified-gain", type=int, default=3,
                        help="决策门槛“合格数至少多 N 件”：冻结确认默认 3；路线初筛传 1（高于同期 A）")
    parser.add_argument("--blind", default=None, help="盲评结果 JSON（未来使用）")
    parser.add_argument("--label", default=None, help="轮次标签")
    parser.add_argument("--trial", action="store_true", help="生成 3 件历史试算 Markdown")
    parser.add_argument("--out", default=None, help="试算 Markdown 输出路径")
    parser.add_argument("--json-out", default=None, help="评估 JSON 输出路径（'-' 输出到 stdout）")
    args = parser.parse_args(argv)
    if not os.path.isdir(args.round):
        print(f"轮次目录不存在：{args.round}")
        return 2
    expected = [x.strip().upper() for x in (args.expected_routes or "").split(",") if x.strip()]
    blind = load_blind(args.blind)
    report, tasks = build_report(args.round, default_route=args.default_route, blind=blind,
                                 expected_routes=expected, label=args.label,
                                 min_gain=args.min_qualified_gain)
    if args.trial:
        if not tasks:
            print("轮次内没有可评估任务（需 M/R 案例单例记录）")
            return 2
        md = render_trial_markdown(report, tasks)
        out = args.out or TRIAL_MD
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            f.write(md)
        print(f"已写出试算文档：{out}")
        print(f"评估任务 {len(tasks)} 件；分组 {len(report['summary']['groups'])} 个；"
              f"数字可拼装 {report['summary']['overall']['digitalAssemblable']['count']}/{report['summary']['overall']['total']}；"
              f"合格：{report['summary']['overall']['qualified']['status']}")
    if args.json_out:
        text = json.dumps(report, ensure_ascii=False, indent=2)
        if args.json_out == "-":
            print(text)
        else:
            os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
            with open(args.json_out, "w", encoding="utf-8", newline="\n") as f:
                f.write(text + "\n")
            print(f"已写出评估 JSON：{args.json_out}")
    if not args.trial and not args.json_out:
        print(json.dumps({"label": report["label"], "tasks": len(tasks),
                          "groups": [{"group": g["group"], "mode": g["mode"], "route": g["route"],
                                      "total": g["total"], "digital": g["digitalAssemblable"]["count"],
                                      "requirement": g["requirementRestored"]["count"],
                                      "qualified": g["qualified"]["status"]} for g in report["summary"]["groups"]],
                          "blind": report["summary"]["overall"]["blind"],
                          "cost": report["summary"]["overall"]["cost"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
