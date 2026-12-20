# -*- coding: utf-8 -*-
"""同题验收工具：旧版 vs 候选版（M01–M20 × fast/fidelity），只读轮次证据，不调用模型。

依据：《2026-12-15-初稿造型质量提升需求》§5.1–§5.3。核心口径：
  1. 首次画稿 = 原任务完成规划后的第一次 draw 请求输出（任何反馈/重画/修订/保底之前）。
     - 生产记录：首次尝试 run 记录的 `firstDraw`（元数据）+ evidence 目录
       `first_draw_<slug>_<runid>.json`（完整 model 几何、parts、ops 等）；
     - 通过 = 该输出有效（outcome=accepted、编译成功、门禁无错误）且以当前冻结断言
       独立复算「部位存在性 + 全部几何/颜色特征」通过；不判目标块数；
     - 兼容旧记录：无 firstDraw 时，只从原任务首次尝试的 drawAttempts[0] 与 r001 model
       做「推断」，输出逐题标注 inferred / missing_first_draw，绝不当作真实取证；
     - 缺证据任务保留在分母，首次画稿门槛判为不可判定（需旧版先补齐同口径只读取证）。
  2. 最终作品 = 数字可拼装性 ∧ 部位+几何特征（不含目标块数）；完整需求 = requirement_tier
     （含目标块数）。同题配对四类：新通过 / 退化 / 均通过 / 均未通过（缺失另列）。
  3. 测量修正翻转单列：读取 `artifacts/shape-accept/measurement-replay.json`（schema
     measurement-replay/1）并以「记录内断言 vs 当前断言复算」交叉校验；翻转题单列且
     从产品净增中剔除（同时给出 raw 净增与剔除后的产品净增）。
  4. 单侧交付单列，仅两侧都交付的同题对进入匿名多视图与产品验收，不作为视觉胜场。
  5. 门槛按 §5.2：首次画稿净增 ≥6/40、复杂 ≥3/20、fast/fidelity 各自不下降；最终作品
     净增 ≥4/40、完整需求不下降；交付数与数字可拼装数不下降、无新增异常；两种模式
     P50 与总费用各 ≤ 旧版 110%；产品验收未提供人工逐对评审时标「待验收」，不伪造。

用法：
    # 同题验收（自动复算或读取评估，含测量修正后断言）
    python -m tools.shape_accept --old artifacts/e2e-20/<old> --new artifacts/e2e-20/<new> \
        [--old-eval artifacts/shape-eval/<old>.json --new-eval artifacts/shape-eval/<new>.json] \
        [--out-dir artifacts/shape-accept] [--views] [--product-review review.json]

    # 基线自检（旧版无 firstDraw，输出推断值与证据缺口）
    python -m tools.shape_accept --baseline-only

    # 仅生成匿名成品对照图（少量题验证）
    python -m tools.shape_accept --views-only --old <oldRound> --new <newRound> \
        --view-cases M01:fast,M04:fast --out-dir artifacts/shape-accept/views-smoke
"""
from __future__ import annotations

import argparse
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_eval as se  # noqa: E402
from tools import shape_views as sv  # noqa: E402
from tools.e2e_cases_mode20 import find_m_case  # noqa: E402
from tools.shape_manifest import compute_assertion_version  # noqa: E402
from tools.shape_review import _eval_case as review_eval_case  # noqa: E402

SCHEMA_VERSION = "shape-accept/1"
BASELINE_AUDIT_SCHEMA = "shape-accept-baseline-audit/1"
VIEWS_SCHEMA = "shape-accept-views/1"
DEFAULT_OUT_DIR = "artifacts/shape-accept"
DEFAULT_BASELINE_ROUND = "artifacts/e2e-20/shape-baseline-m"
DEFAULT_BASELINE_EVAL = "artifacts/shape-eval/baseline-m.json"
DEFAULT_MEASUREMENT_REPLAY = "artifacts/shape-accept/measurement-replay.json"
DEFAULT_SEED = 20261215
MODES = ("fast", "fidelity")
CASE_RE = re.compile(r"^([MR])(\d{2})$")
ROUND_EPS = 1e-9

# 首次画稿 outcome 语义（生产：accepted/draft/compile_failed/protocol_failed；兼容旧 drawAttempts）
FIRST_DRAW_ACCEPTED = {"accepted", "success", "ok"}
FIRST_DRAW_GATE_FAILED = {"draft", "gate_rejected", "gate_failed"}
FIRST_DRAW_INVALID = {"compile_failed", "compile_fail", "compile_retry", "protocol_failed",
                      "protocol_retry", "redraw_rejected", "redraw_exhausted"}
FIRST_DRAW_KEYS = ("firstDraw", "first_draw", "firstDrawEvidence", "firstDrawRecord",
                   "firstDrawPayload")
FIRST_DRAW_EVIDENCE_KEYS = ("evidence", "evidenceFile", "file", "path", "firstDrawFile",
                            "evidencePath")
FIRST_DRAW_MODEL_KEYS = ("model", "geometry")
FIRST_DRAW_MODEL_PATH_KEYS = ("modelPath", "model_path", "modelFile")

CATEGORY_LABEL = {
    "new_pass": "新通过", "regressed": "退化", "both_pass": "均通过",
    "both_fail": "均未通过", "missing": "缺失",
}
METRIC_LABEL = {
    "firstDraw": "首次画稿", "finalWork": "最终作品", "requirement": "完整需求",
}


# ================================================================ 基础工具
def _now_iso():
    """当前本地时间（ISO，秒精度），写入报告便于复核。"""
    return datetime.datetime.now().isoformat(timespec="seconds")


def _load_json(path, default=None):
    """读取 JSON；缺失/损坏返回 default，不抛异常。"""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    """写 JSON（UTF-8、2 空格缩进、LF）；自动建父目录。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _write_text(path, text):
    """写文本（UTF-8、LF）；自动建父目录。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _abs(path):
    """相对仓库根解析路径；空值返回 None。"""
    if not path:
        return None
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _rel(path):
    """转为相对仓库根的 POSIX 路径；无法转换时返回原路径。"""
    if not path:
        return None
    try:
        return os.path.relpath(os.path.abspath(path), ROOT).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _sha256_file(path):
    """文件 SHA-256（十六进制）；读取失败返回 None。"""
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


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


def _ratio(new, old):
    """new/old 比值；old 为空/0 返回 None。"""
    new, old = _num(new), _num(old)
    if new is None or old is None or old == 0:
        return None
    return round(new / old, 4)


def _fmt(value, ndigits=2, suffix=""):
    """数值展示；None 一律显示“未知”，不显示 0。"""
    if value is None:
        return "未知"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.{ndigits}f}{suffix}"
    return f"{value}{suffix}"


def _fmt_bool(value):
    """通过/未过/未知三态展示。"""
    if value is True:
        return "通过"
    if value is False:
        return "未过"
    return "未知"


def _pass_label(passed):
    """门槛判定展示：达到/未达到/不可判定。"""
    if passed is True:
        return "达到"
    if passed is False:
        return "未达到"
    return "不可判定"


def _current_versions():
    """当前冻结断言版本（M/R），用于校验缓存评估与测量重放是否过期。"""
    out = {}
    for kind in ("M", "R"):
        version = compute_assertion_version(kind)
        out[kind] = {"id": version["id"], "aggregateSha256": version["aggregateSha256"]}
    return out


def _version_ids(versions):
    """把 {M: {id...}, R: {...}} 压成 {M: id, R: id}。"""
    return {k: (v or {}).get("id") if isinstance(v, dict) else v for k, v in (versions or {}).items()}


# ================================================================ 期望任务与评估加载
def _specs():
    """案例规格表（直接复用 shape_eval 单源，避免口径漂移）。"""
    return se._specs()


def _parse_case_list(spec, specs):
    """解析 `M01-M20` / `M11,M13` 为有序题号列表；非法题号报错。"""
    text = str(spec or "M01-M20").strip()
    out = []
    for part in text.split(","):
        part = part.strip().upper()
        if not part:
            continue
        match = re.match(r"^([MR])(\d{2})-([MR])(\d{2})$", part)
        if match:
            if match.group(1) != match.group(3):
                raise SystemExit(f"题号范围不能跨 M/R：{part}")
            for idx in range(int(match.group(2)), int(match.group(4)) + 1):
                cid = f"{match.group(1)}{idx:02d}"
                if cid not in specs:
                    raise SystemExit(f"未知题号：{cid}")
                out.append(cid)
            continue
        match = CASE_RE.match(part)
        if not match or part not in specs:
            raise SystemExit(f"非法或未知题号：{part}")
        out.append(part)
    return list(dict.fromkeys(out))


def _parse_modes(spec):
    """解析模式列表（只允许 fast/fidelity）。"""
    modes = [x.strip().lower() for x in str(spec or "fast,fidelity").split(",") if x.strip()]
    bad = [x for x in modes if x not in MODES]
    if bad:
        raise SystemExit(f"非法模式：{bad}（只允许 fast/fidelity）")
    return list(dict.fromkeys(modes)) or list(MODES)


def _expected_keys(cases, modes):
    """期望的同题同模式键列表（有序）：[(case, mode), ...]。"""
    return [(case, mode) for case in cases for mode in modes]


def _key(case, mode):
    """统一任务键：`M01:fast`。"""
    return f"{case}:{mode}"


def _split_key(key):
    """拆分 `M01:fast` → (case, mode)。"""
    case, mode = str(key).split(":", 1)
    return case, mode


def _mode_of_task(task):
    """从评估任务解析请求模式（fast/fidelity）；无法解析返回 None。"""
    mode = str(task.get("mode") or "").strip().lower()
    if mode in MODES:
        return mode
    arm = str(task.get("arm") or "").strip().lower()
    for item in MODES:
        if arm == item or arm.endswith("-" + item):
            return item
    return None


def _load_or_evaluate(round_dir, eval_path, route, label, specs, out_eval_path=None):
    """读取缓存评估或按当前冻结断言重新评估；缓存断言版本/轮次不符时自动重算。

    返回 {report, tasks, source, warnings, roundDir, evalPath, outputEval}。
    """
    round_dir = os.path.abspath(round_dir)
    if not os.path.isdir(round_dir):
        raise SystemExit(f"轮次目录不存在：{round_dir}")
    current = _current_versions()
    warnings = []
    cached = None
    if eval_path:
        cached = _load_json(_abs(eval_path))
        if not isinstance(cached, dict) or not isinstance(cached.get("tasks"), list):
            warnings.append(f"缓存评估不可用（缺失或格式异常），改为重新评估：{eval_path}")
            cached = None
        else:
            cached_versions = _version_ids(cached.get("assertionVersions"))
            cached_round = cached.get("roundDir")
            round_abs = _abs(cached_round)
            same_round = bool(round_abs and os.path.normcase(os.path.abspath(round_abs))
                              == os.path.normcase(round_dir))
            if cached_versions != _version_ids(current):
                warnings.append(
                    f"缓存评估断言版本 {cached_versions} 与当前冻结断言 {_version_ids(current)} 不一致，"
                    "已按当前断言重新评估（含测量修正）")
                cached = None
            elif not same_round:
                warnings.append(f"缓存评估轮次 {cached_round} 与 --round {_rel(round_dir)} 不一致，已重新评估")
                cached = None
    if cached is not None:
        return {"report": cached, "tasks": cached.get("tasks") or [], "source": "cached-eval",
                "warnings": warnings, "roundDir": round_dir, "evalPath": _rel(_abs(eval_path)),
                "outputEval": None}
    report, tasks = se.build_report(round_dir, default_route=route, label=label)
    output_eval = None
    if out_eval_path:
        _write_json(out_eval_path, report)
        output_eval = _rel(out_eval_path)
    return {"report": report, "tasks": tasks, "source": "recomputed", "warnings": warnings,
            "roundDir": round_dir, "evalPath": _rel(_abs(eval_path)) if eval_path else None,
            "outputEval": output_eval}


def _select_route_tasks(tasks, route, side_label):
    """按路线过滤任务；未指定路线且存在多路线时优先 A，否则报错。"""
    warnings = []
    if not tasks:
        return [], warnings
    routes = sorted({str(t.get("route") or "未知") for t in tasks})
    if route:
        target = str(route).strip().upper()
        selected = [t for t in tasks if str(t.get("route") or "未知") == target]
        if not selected:
            raise SystemExit(f"{side_label} 轮次未找到路线 {target} 的任务（观察到路线：{routes}）")
        return selected, warnings
    if len(routes) == 1:
        return list(tasks), warnings
    if "A" in routes:
        warnings.append(f"{side_label} 轮次存在多路线 {routes}，未指定 --old-route/--new-route，默认取 A")
        return [t for t in tasks if str(t.get("route") or "未知") == "A"], warnings
    raise SystemExit(f"{side_label} 轮次存在多路线 {routes[:6]}，请用路线参数指定唯一比较路线")


def _index_tasks(tasks, expected, side_label):
    """把评估任务按 (case, mode) 建索引；重复键报错，缺失键在 rows 中单列。"""
    index = {}
    duplicates = []
    for task in tasks:
        case = str(task.get("case") or "").strip().upper()
        mode = _mode_of_task(task)
        if not case or not mode:
            continue
        key = _key(case, mode)
        if key in index:
            duplicates.append(key)
            continue
        index[key] = task
    if duplicates:
        raise SystemExit(f"{side_label} 轮次存在重复的同题同模式任务（可能包含多路线）：{sorted(set(duplicates))}")
    expected_keys = {_key(case, mode) for case, mode in expected}
    extra = sorted(set(index) - expected_keys)
    missing = sorted(expected_keys - set(index))
    return index, {"missing": missing, "extra": extra}


# ================================================================ 首次画稿证据解析
def _arm_dir_of(round_dir, task, case, mode):
    """解析任务所在臂目录（<round>/<CASE>/<arm>）；用于定位 evidence 与归档尝试。"""
    evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    for candidate in (evidence.get("caseRecord"), task.get("recordPath")):
        path = _abs(candidate)
        if path and os.path.isfile(path):
            return os.path.dirname(os.path.abspath(path))
    for arm in (mode, task.get("arm")):
        if not arm:
            continue
        path = os.path.join(round_dir, case, str(arm))
        if os.path.isdir(path):
            return path
    return None


def _load_case_record(round_dir, task, case, mode):
    """读取 (路径, 记录) 的案例记录；优先评估任务内缓存，其次 evidence/recordPath。"""
    rec = task.get("_caseRecord") if isinstance(task.get("_caseRecord"), dict) else None
    paths = []
    evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    for candidate in (evidence.get("caseRecord"), task.get("recordPath")):
        path = _abs(candidate)
        if path:
            paths.append(os.path.abspath(path))
    arm_dir = _arm_dir_of(round_dir, task, case, mode)
    if arm_dir:
        paths.append(os.path.join(arm_dir, f"{case}.json"))
    for path in paths:
        if rec is None and os.path.isfile(path):
            data = _load_json(path)
            if isinstance(data, dict):
                rec = data
        if os.path.isfile(path):
            return path, rec or {}
    return (paths[0] if paths else None), rec or {}


def _original_attempt(task, case_record, round_dir, case, mode):
    """识别原任务首次尝试（保底场景取 attempts_detail 首项，而非保底 run）。"""
    result = case_record.get("result") if isinstance(case_record.get("result"), dict) else {}
    run_record = case_record.get("runRecord") if isinstance(case_record.get("runRecord"), dict) else {}
    details = []
    for source in (result, run_record, case_record):
        for key in ("attempts_detail", "attemptsDetail"):
            value = source.get(key)
            if isinstance(value, list) and any(isinstance(item, dict) for item in value):
                details = [item for item in value if isinstance(item, dict)]
                break
        if details:
            break
    attempts = []
    for item in details:
        rid = item.get("run_id") or item.get("runId")
        if rid:
            attempts.append({"runId": str(rid), "mode": str(item.get("mode") or "").lower() or None,
                             "ok": item.get("ok"), "elapsedS": item.get("elapsed_s")})
    final_run_id = _first(case_record.get("runId"), task.get("runId"), run_record.get("runId"))
    final_run_id = str(final_run_id) if final_run_id else None
    if attempts:
        original = attempts[0]
    else:
        original = {"runId": final_run_id, "mode": mode, "ok": None, "elapsedS": None}
        attempts = [original] if final_run_id else []
    original["attemptIndex"] = 1
    original["attemptCount"] = len(attempts) or 1
    original["finalRunId"] = final_run_id
    original["fallback"] = bool(len(attempts) > 1 and original.get("mode")
                                and original.get("mode") != mode)
    return {"runId": original.get("runId"), "mode": original.get("mode"),
            "attemptIndex": 1, "attemptCount": len(attempts) or 1,
            "finalRunId": final_run_id, "fallback": original["fallback"],
            "attempts": attempts, "caseRecordPath": None}


def _run_candidates(round_dir, arm_dir, case_record, task, run_id, attempt_runs):
    """列出某 run_id 的 run 记录候选路径（evidence、归档尝试、artifacts、记录内嵌）。"""
    paths = []
    if arm_dir:
        evidence = os.path.join(arm_dir, "evidence")
        paths += [os.path.join(evidence, f"run_{run_id}.json"),
                  os.path.join(evidence, "attempts", f"run_{run_id}.json")]
        paths += sorted(glob.glob(os.path.join(evidence, "**", f"run_{run_id}.json"), recursive=True))
    paths.append(os.path.join(ROOT, "artifacts", f"run_{run_id}.json"))
    for item in attempt_runs or []:
        if isinstance(item, dict) and str(item.get("runId")) == str(run_id):
            path = _abs(item.get("path"))
            if path:
                paths.append(path)
            break
    task_evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    if str(task.get("runId") or "") == str(run_id):
        path = _abs(task_evidence.get("runRecord"))
        if path:
            paths.append(path)
    embedded = case_record.get("runRecord") if isinstance(case_record.get("runRecord"), dict) else None
    if embedded and (str(embedded.get("runId") or "") == str(run_id) or not embedded.get("runId")):
        paths.append("__embedded__")
    seen, out = set(), []
    for path in paths:
        if path == "__embedded__":
            if "__embedded__" not in seen:
                seen.add("__embedded__")
                out.append(path)
            continue
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def _find_run_record(round_dir, arm_dir, case_record, task, run_id, attempt_runs):
    """查找并加载指定 run_id 的 run 记录；返回 (record, path)，缺失返回 (None, None)。"""
    if not run_id:
        return None, None
    for path in _run_candidates(round_dir, arm_dir, case_record, task, run_id, attempt_runs):
        if path == "__embedded__":
            return case_record.get("runRecord"), None
        if os.path.isfile(path):
            data = _load_json(path)
            if isinstance(data, dict):
                return data, os.path.abspath(path)
    return None, None


def _first_key_value(obj, keys):
    """按顺序取字典中首个非空值。"""
    for key in keys:
        value = obj.get(key)
        if value is not None and value != "":
            return value
    return None


def _resolve_evidence_file(arm_dir, round_dir, name, payload=None):
    """按元数据文件名/runId 在 evidence（含 attempts 归档）中查找 first_draw 文件。"""
    if not name:
        return None
    name = str(name)
    if os.path.isabs(name) and os.path.isfile(name):
        return os.path.abspath(name)
    bases = []
    if arm_dir:
        bases += [os.path.join(arm_dir, "evidence"), os.path.join(arm_dir, "evidence", "attempts"), arm_dir]
    bases += [round_dir, ROOT, os.path.join(ROOT, "artifacts")]
    for base in bases:
        if not base:
            continue
        candidate = os.path.join(base, name)
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    # 递归查找只限本臂 evidence/attempts，避免为每道题扫描整个仓库
    if arm_dir:
        for base in (os.path.join(arm_dir, "evidence"), arm_dir):
            if not os.path.isdir(base):
                continue
            hits = sorted(glob.glob(os.path.join(base, "**", os.path.basename(name)), recursive=True))
            if hits:
                return os.path.abspath(hits[0])
    return None


def _first_draw_files(arm_dir, round_dir):
    """列出臂 evidence 目录下所有 first_draw 文件（含 attempts 归档）。"""
    files = []
    bases = [os.path.join(arm_dir, "evidence")] if arm_dir else [round_dir]
    for base in bases:
        if base and os.path.isdir(base):
            files += glob.glob(os.path.join(base, "**", "first_draw*.json"), recursive=True)
    seen, out = set(), []
    for path in sorted(files, key=lambda p: (("attempts" in p.replace("\\", "/")), p)):
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen and os.path.isfile(path):
            seen.add(key)
            out.append(os.path.abspath(path))
    return out


def _pick_first_draw_file(files, orig_run_id, attempt_count):
    """从候选 first_draw 文件中匹配原任务 runId（文件名或 payload.runId）。"""
    if not files:
        return None, None, None
    matched = []
    for path in files:
        base = os.path.basename(path)
        data = _load_json(path)
        if not isinstance(data, dict):
            continue
        if isinstance(data.get("firstDraw"), dict):
            data = data["firstDraw"]
        rid = str(data.get("runId") or data.get("run_id") or "")
        name_match = bool(orig_run_id and orig_run_id in base)
        id_match = bool(orig_run_id and rid == str(orig_run_id))
        if name_match or id_match:
            matched.append((path, data, name_match, id_match))
    if matched:
        path, data, name_match, id_match = matched[0]
        reasons = []
        if id_match:
            reasons.append("payload.runId 匹配")
        if name_match:
            reasons.append("文件名匹配")
        return path, data, "、".join(reasons)
    # 仅当单尝试且唯一文件无 runId 时，才按文件兜底（避免把保底/其他尝试误认）
    if attempt_count == 1 and len(files) == 1:
        path = files[0]
        data = _load_json(path)
        if isinstance(data, dict):
            if isinstance(data.get("firstDraw"), dict):
                data = data["firstDraw"]
            if not data.get("runId") and not data.get("run_id"):
                return path, data, "单尝试臂唯一 first_draw 文件（无 runId，按文件名兜底）"
    return None, None, None


def _merge_meta_payload(file_payload, meta):
    """合并 run.firstDraw 元数据与 first_draw 文件内容；文件几何/ops 优先保留。"""
    merged = dict(file_payload or {})
    for key, value in (meta or {}).items():
        if value is not None:
            merged[key] = value
    return merged


def _extract_first_draw(round_dir, arm_dir, orig_run, orig_run_id, case_record, final_run,
                        final_run_id, attempt_count, task):
    """提取首次画稿原始 payload；返回 (payload, origin, evidencePath, notes)。"""
    notes = []
    evidence_files = _first_draw_files(arm_dir, round_dir)
    evidence_path = None
    file_payload = None
    file_how = None
    meta = None
    meta_origin = None

    def _meta_from_run(run_record, label):
        if not isinstance(run_record, dict):
            return None, None, None
        for key in FIRST_DRAW_KEYS:
            value = run_record.get(key)
            if value is None or value == "":
                continue
            if isinstance(value, dict):
                return value, f"{label}.{key}", None
            if isinstance(value, str):
                # 字符串可能是取证文件名或路径
                if value.endswith(".json") or "/" in value or "\\" in value:
                    return {}, f"{label}.{key}", value
                return {"runId": value}, f"{label}.{key}", None
        return None, None, None

    meta, meta_origin, meta_file = _meta_from_run(orig_run, "首次尝试run")
    if meta is None and final_run is not None and final_run_id and final_run_id != orig_run_id:
        # 保底场景：允许从最终 run 的元数据读取，但仅当其明确指向原尝试 runId/取证文件
        cand_meta, cand_origin, cand_file = _meta_from_run(final_run, "最终run")
        if cand_meta is not None:
            target_hint = " ".join(str(x) for x in (
                cand_meta.get("runId"), cand_meta.get("run_id"), cand_meta.get("evidence"),
                cand_meta.get("evidenceFile"), cand_file) if x)
            if str(orig_run_id) in target_hint:
                meta, meta_origin, meta_file = cand_meta, cand_origin + "（指向原尝试）", cand_file
            else:
                notes.append("最终 run 的 firstDraw 未指向原尝试 runId，未采用（避免把保底画稿当首次画稿）")

    # 1) 元数据/字符串指向的取证文件
    for name in [meta_file] + ([_first_key_value(meta, FIRST_DRAW_EVIDENCE_KEYS)] if meta else []):
        if not name:
            continue
        resolved = _resolve_evidence_file(arm_dir, round_dir, name)
        if resolved:
            data = _load_json(resolved)
            if isinstance(data, dict):
                file_payload = data
                evidence_path = resolved
                file_how = f"元数据指向 {os.path.basename(resolved)}"
                break
        else:
            notes.append(f"firstDraw 元数据指向的取证文件未找到：{name}")

    # 2) 按 runId 在 first_draw*.json 中匹配
    if file_payload is None and evidence_files:
        picked_path, picked_payload, how = _pick_first_draw_file(evidence_files, orig_run_id, attempt_count)
        if picked_path:
            file_payload = picked_payload
            evidence_path = picked_path
            file_how = how
    # 3) 案例记录顶层 firstDraw（兼容）
    if meta is None and file_payload is None and isinstance(case_record.get("firstDraw"), dict):
        meta = case_record["firstDraw"]
        meta_origin = "案例记录.firstDraw"

    if meta is None and file_payload is None:
        return None, None, None, notes
    if file_payload is not None and isinstance(file_payload.get("firstDraw"), dict):
        file_payload = file_payload["firstDraw"]
    if meta is not None and isinstance(meta.get("firstDraw"), dict):
        meta = meta["firstDraw"]
    payload = _merge_meta_payload(file_payload, meta)
    origin_parts = [p for p in (meta_origin, file_how) if p]
    return payload, " + ".join(origin_parts) or "firstDraw", evidence_path, notes


def _assignment_cells(assignment):
    """把 assignment 解析为 {partId: {(x,y,z)}}；兼容 dict / list 两种 JSON 形态。"""
    out = {}
    if isinstance(assignment, dict):
        for key, part in assignment.items():
            coords = None
            if isinstance(key, str):
                nums = re.findall(r"-?\d+", key)
                if len(nums) == 3:
                    coords = tuple(int(n) for n in nums)
            elif isinstance(key, (list, tuple)) and len(key) == 3:
                coords = tuple(int(n) for n in key)
            if coords and part:
                out.setdefault(str(part), set()).add(coords)
    elif isinstance(assignment, list):
        for item in assignment:
            if isinstance(item, (list, tuple)) and len(item) >= 4:
                x, y, z, part = item[0], item[1], item[2], item[3]
            elif isinstance(item, dict):
                x, y, z = item.get("x"), item.get("y"), item.get("z")
                part = _first(item.get("part"), item.get("partId"), item.get("id"))
            else:
                continue
            try:
                coords = (int(x), int(y), int(z))
            except (TypeError, ValueError):
                continue
            if part:
                out.setdefault(str(part), set()).add(coords)
    return out


def _normalize_parts_list(parts):
    """把 parts 的 dict/list 形态统一为 list；缺 id 的补 id。"""
    if isinstance(parts, dict):
        items = []
        for pid, value in parts.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("id", pid)
                items.append(item)
            else:
                items.append({"id": pid})
        return items
    if isinstance(parts, list):
        return [dict(p) for p in parts if isinstance(p, dict)]
    return []


def _cells_to_boxes(cells):
    """逐格转 1×1×1 boxes（仅当 parts 缺 boxes 时兜底，保证断言按真实占用复算）。"""
    return [{"x1": x, "x2": x, "y1": y, "y2": y, "z1": z, "z2": z}
            for (x, y, z) in sorted(cells)]


def _merge_first_draw_geometry(payload, arm_dir, round_dir, evidence_path, notes):
    """从 firstDraw payload 还原完整 model：合并 model/parts/assignment，返回 (model, source, error, modelPath)。"""
    model = None
    source = None
    model_path = None
    for key in FIRST_DRAW_MODEL_KEYS:
        value = payload.get(key)
        if isinstance(value, dict):
            model = dict(value)
            source = f"payload.{key}"
            break
        if isinstance(value, str) and value:
            path = _resolve_evidence_file(arm_dir, round_dir, value)
            if path:
                loaded = _load_json(path)
                if isinstance(loaded, dict):
                    model = dict(loaded.get("model")) if isinstance(loaded.get("model"), dict) else dict(loaded)
                    source = f"payload.{key}={os.path.basename(path)}"
                    model_path = path
                    break
    if model is None:
        for key in FIRST_DRAW_MODEL_PATH_KEYS:
            value = payload.get(key)
            if not value:
                continue
            path = _resolve_evidence_file(arm_dir, round_dir, value)
            if path:
                loaded = _load_json(path)
                if isinstance(loaded, dict):
                    model = dict(loaded.get("model")) if isinstance(loaded.get("model"), dict) else dict(loaded)
                    source = f"payload.{key}={os.path.basename(path)}"
                    model_path = path
                    break
            else:
                notes.append(f"firstDraw modelPath 不存在：{value}")
    if model is None and isinstance(payload.get("layers"), list):
        # 取证文件本身即完整 model（含 layers/parts/ops）
        model = {k: v for k, v in payload.items()
                 if k in ("name", "slug", "grid", "totalVoxels", "layers", "parts", "ops",
                          "features", "modules", "openings", "revision", "runId", "track",
                          "schemaVersion", "slopeVoxels", "hasSlopes", "components")}
        source = "payload 本体（含 layers）"
    if model is None:
        return None, None, "缺少可复算模型（payload 既无 model/modelPath，也非完整几何）", None
    if evidence_path:
        notes.append(f"取证文件：{_rel(evidence_path)}")
        if source and source.startswith("payload."):
            source = f"{source}（{os.path.basename(evidence_path)}）"
    # 合并 parts（model.parts 优先，缺失/缺 boxes 时用 payload.parts 补齐）
    payload_parts = _normalize_parts_list(
        _first(payload.get("parts"), payload.get("modelParts"),
               (payload.get("model") or {}).get("parts") if isinstance(payload.get("model"), dict) else None))
    existing_parts = _normalize_parts_list(model.get("parts"))
    if existing_parts:
        by_id = {str(p.get("id")): p for p in existing_parts}
        for pp in payload_parts:
            pid = str(pp.get("id"))
            if pid in by_id:
                target = by_id[pid]
                if pp.get("boxes") and not target.get("boxes"):
                    target["boxes"] = pp["boxes"]
                for field in ("coreCells", "voxels", "name", "role", "required", "source"):
                    if target.get(field) in (None, "", []) and pp.get(field) not in (None, "", []):
                        target[field] = pp[field]
            else:
                existing_parts.append(pp)
        model["parts"] = existing_parts
    elif payload_parts:
        model["parts"] = payload_parts
    # 合并 assignment；parts 缺 boxes 时按赋值逐格补 boxes（与最终作品同一冻结断言复算）
    assignment = _first(payload.get("assignment"), payload.get("assign"), model.get("assignment"))
    if assignment is not None:
        model["assignment"] = assignment
        cells_by_part = _assignment_cells(assignment)
        parts = _normalize_parts_list(model.get("parts"))
        if not parts and cells_by_part:
            parts = [{"id": pid, "name": pid, "role": "solid", "voxels": len(cells),
                      "boxes": _cells_to_boxes(cells)} for pid, cells in cells_by_part.items()]
        else:
            for part in parts:
                if not part.get("boxes"):
                    cells = cells_by_part.get(str(part.get("id")))
                    if cells:
                        part["boxes"] = _cells_to_boxes(cells)
                        part["voxels"] = len(cells)
        model["parts"] = parts
    if not _normalize_parts_list(model.get("parts")):
        notes.append("firstDraw 模型缺少 parts（部位绑定未成功或未记录），部位/几何断言将无法通过")
    return model, source, None, model_path


def _gate_verdict(payload):
    """判定首次画稿是否通过原有门禁；返回 {gateOk, gateKnown, outcome, compiled, gateErrorCount, reasons}。"""
    raw_outcome = str(payload.get("outcome") or payload.get("status") or "").strip().lower()
    compiled = payload.get("compiled")
    gate_errors = payload.get("gateErrors")
    gate_error_count = _as_int(payload.get("gateErrorCount"))
    if gate_errors is None and gate_error_count:
        gate_errors = [f"门禁错误 {gate_error_count} 项（取证未保留原文）"]
    if gate_errors is not None and not isinstance(gate_errors, list):
        gate_errors = [str(gate_errors)] if gate_errors else []
    if gate_errors is None:
        gate_errors = []
    if gate_error_count is None:
        gate_error_count = len(gate_errors)
    failed_parts = payload.get("failedParts")
    gate_failed = payload.get("gateFailed")
    reasons = []
    gate_known = True
    gate_ok = False
    if raw_outcome in FIRST_DRAW_ACCEPTED:
        if compiled is False:
            gate_known, gate_ok = True, False
            reasons.append("outcome=accepted 但 compiled=false（输出无效）")
        elif gate_failed is True:
            gate_known, gate_ok = True, False
            reasons.append("outcome=accepted 但 gateFailed=true（不一致，按未过门禁保守处理）")
        elif gate_error_count > 0 or gate_errors:
            gate_known, gate_ok = True, False
            reasons.append(f"outcome=accepted 但记录门禁错误 {gate_error_count} 项（不一致，按未过门禁保守处理）")
        else:
            gate_ok = True
    elif raw_outcome in FIRST_DRAW_GATE_FAILED:
        reasons.append(f"首次画稿门禁未过（outcome={raw_outcome}，门禁错误 {gate_error_count} 项）")
    elif raw_outcome in FIRST_DRAW_INVALID:
        reasons.append(f"首次画稿无有效输出（outcome={raw_outcome}，compiled={compiled}）")
    elif not raw_outcome:
        gate_known = False
        reasons.append("首次画稿缺少 outcome，无法判定是否通过门禁")
    else:
        gate_known = False
        reasons.append(f"首次画稿 outcome 未知：{raw_outcome}")
    if gate_known and gate_failed is False and raw_outcome in FIRST_DRAW_GATE_FAILED:
        reasons.append("outcome 与 gateFailed=false 不一致")
    return {
        "gateOk": gate_ok if gate_known else None,
        "gateKnown": gate_known,
        "outcome": raw_outcome or None,
        "compiled": compiled if isinstance(compiled, bool) else None,
        "gateFailed": gate_failed if isinstance(gate_failed, bool) else None,
        "gateErrorCount": gate_error_count,
        "gateErrors": [str(e) for e in gate_errors][:8],
        "failedParts": [str(p) for p in (failed_parts or [])][:12] if isinstance(failed_parts, list) else [],
        "reasons": reasons,
    }


def _evaluate_first_draw_features(case_id, model):
    """用与最终作品相同冻结版本断言，对首次画稿模型独立复算部位+几何特征（不判目标块数）。"""
    case = find_m_case(case_id)
    if case is None:
        return {"evaluated": False, "featureOk": None, "requirePartsErrors": [],
                "featureChecks": [], "failingChecks": [], "error": f"未知案例 {case_id}"}
    if not isinstance(model, dict):
        return {"evaluated": False, "featureOk": None, "requirePartsErrors": [],
                "featureChecks": [], "failingChecks": [], "error": "首次画稿模型缺失"}
    try:
        require_errors, checks = review_eval_case(case, model)
    except BaseException as exc:  # noqa: BLE001 - 单题复算失败必须可读
        return {"evaluated": False, "featureOk": None, "requirePartsErrors": [],
                "featureChecks": [], "failingChecks": [],
                "error": f"{type(exc).__name__}: {exc}"}
    feature_checks = [{"name": c.get("name"), "ok": not c.get("errors"),
                       "errors": [str(e) for e in (c.get("errors") or [])][:5]}
                      for c in checks]
    failing = [c["name"] for c in feature_checks if not c["ok"]]
    feature_ok = (not require_errors) and not failing
    return {"evaluated": True, "featureOk": bool(feature_ok),
            "requirePartsErrors": [str(e) for e in require_errors][:8],
            "featureChecks": feature_checks, "failingChecks": failing, "error": None}


def _find_r001_model(arm_dir, orig_run, orig_run_id, task):
    """查找原任务 r001 模型（推断首次画稿用）；返回路径或 None。"""
    if not orig_run_id:
        return None
    candidates = []
    artifacts = orig_run.get("artifacts") if isinstance(orig_run.get("artifacts"), dict) else {}
    name = artifacts.get("model_r001")
    evidence_dirs = []
    if arm_dir:
        evidence_dirs += [os.path.join(arm_dir, "evidence"), os.path.join(arm_dir, "evidence", "attempts")]
    if name:
        for base in evidence_dirs + [ROOT, os.path.join(ROOT, "artifacts")]:
            candidates.append(os.path.join(base, name))
        if arm_dir:
            candidates += sorted(glob.glob(os.path.join(arm_dir, "evidence", "**", name), recursive=True))
    if arm_dir:
        candidates += sorted(glob.glob(os.path.join(arm_dir, "evidence", "**",
                                                    f"model_*_r001_{orig_run_id}.json"), recursive=True))
    candidates += sorted(glob.glob(os.path.join(ROOT, "artifacts",
                                                f"model_*_r001_{orig_run_id}.json")))
    evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    if str(task.get("runId") or "") == str(orig_run_id) and evidence.get("model"):
        candidates.append(_abs(evidence.get("model")))
    for candidate in candidates:
        if not candidate or not os.path.isfile(candidate):
            continue
        model = _load_json(candidate)
        if not isinstance(model, dict):
            continue
        rev = se._norm_rev(model.get("revision"))
        if rev not in (None, "r001"):
            continue
        if model.get("runId") and str(model.get("runId")) != str(orig_run_id):
            continue
        return os.path.abspath(candidate)
    return None


def _empty_first_draw(case, mode, status, source, missing_reasons, orig_info=None):
    """构造首次画稿缺证据结构（保留分母，逐题标注原因）。"""
    return {
        "status": status, "source": source, "inference": source == "inferred",
        "certified": False, "pass": False,
        "gateOk": None, "featureOk": None, "gateKnown": False,
        "outcome": None, "compiled": None, "gateFailed": None,
        "request": None, "attempt": None, "action": None,
        "gateErrorCount": None, "gateErrors": [], "failedParts": [],
        "signature": None, "elapsedS": None,
        "modelAvailable": False, "modelSource": None, "modelPath": None,
        "featureChecks": [], "failingChecks": [], "requirePartsErrors": [],
        "featureChecked": False, "missingReasons": list(missing_reasons),
        "notes": [], "inferenceType": None,
        "runId": (orig_info or {}).get("runId"),
        "originalAttempt": {k: (orig_info or {}).get(k) for k in
                            ("runId", "mode", "attemptIndex", "attemptCount", "finalRunId", "fallback")},
        "origin": None, "evidencePath": None,
    }


def resolve_first_draw(round_dir, task, case, mode, attempt_runs=None):
    """解析单题首次画稿：优先真实 firstDraw 取证；缺失时按旧证据推断并显式标注。"""
    round_dir = os.path.abspath(round_dir)
    arm_dir = _arm_dir_of(round_dir, task, case, mode)
    case_path, case_record = _load_case_record(round_dir, task, case, mode)
    orig_info = _original_attempt(task, case_record, round_dir, case, mode)
    orig_info["caseRecordPath"] = case_path
    orig_run_id = orig_info.get("runId")
    orig_run, orig_run_path = _find_run_record(round_dir, arm_dir, case_record, task, orig_run_id,
                                               attempt_runs)
    final_run_id = orig_info.get("finalRunId")
    final_run, final_run_path = (orig_run, orig_run_path) if final_run_id == orig_run_id else \
        _find_run_record(round_dir, arm_dir, case_record, task, final_run_id, attempt_runs)
    if orig_run is None and final_run is not None and len(orig_info.get("attempts") or []) <= 1:
        orig_run, orig_run_path = final_run, final_run_path
    # 1) 真实 firstDraw 取证
    notes = []
    payload, origin, evidence_path, extract_notes = _extract_first_draw(
        round_dir, arm_dir, orig_run or {}, orig_run_id, case_record, final_run,
        final_run_id, orig_info.get("attemptCount") or 1, task)
    notes += extract_notes
    if payload is not None:
        gate = _gate_verdict(payload)
        model, model_source, model_error, model_path = _merge_first_draw_geometry(
            payload, arm_dir, round_dir, evidence_path, notes)
        feature = _evaluate_first_draw_features(case, model) if model is not None else {
            "evaluated": False, "featureOk": None, "requirePartsErrors": [],
            "featureChecks": [], "failingChecks": [], "error": model_error}
        request = _as_int(payload.get("request"))
        attempt = _as_int(payload.get("attempt"))
        action = payload.get("action")
        missing_reasons = []
        anomaly_notes = []
        if request is None:
            missing_reasons.append("首次画稿取证缺少请求序号 request，无法确认是第一次画稿请求")
        if attempt is None:
            missing_reasons.append("首次画稿取证缺少生成尝试序号 attempt，无法确认是第一次尝试")
        if request is not None and request != 1:
            anomaly_notes.append(f"firstDraw.request={request}（应为 1）")
        if attempt is not None and attempt != 1:
            anomaly_notes.append(f"firstDraw.attempt={attempt}（应为 1）")
        if not gate["gateKnown"]:
            missing_reasons.append("首次画稿 outcome 缺失/未知，无法判定是否通过原门禁")
        if gate["gateOk"] is True and feature["featureOk"] is None:
            missing_reasons.append("首次画稿通过门禁但缺少可复算模型/部位证据，无法确认特征检查通过")
            if feature.get("error"):
                missing_reasons.append(f"特征复算失败：{feature['error']}")
        if gate["gateOk"] is True and model is not None:
            notes.append(f"首次画稿特征复算：{len(feature.get('featureChecks') or [])} 项检查，"
                         f"失败 {len(feature.get('failingChecks') or [])} 项")
        if model is not None and not feature.get("evaluated"):
            missing_reasons.append(f"特征复算失败：{feature.get('error')}")
        gate_ok = gate["gateOk"]
        feature_ok = feature.get("featureOk")
        if gate_ok is False:
            passed = False
        elif gate_ok is True and feature_ok is True:
            passed = True
        elif gate_ok is True and feature_ok is False:
            passed = False
        else:
            passed = False
        if gate_ok is True and feature_ok is True:
            status = "pass"
        elif gate_ok is False:
            status = "fail_gate"
        elif gate_ok is True and feature_ok is False:
            status = "fail_feature"
        elif gate_ok is True:
            status = "missing_model"
        else:
            status = "missing_evidence"
        request_ok = request == 1
        attempt_ok = attempt == 1
        certified = bool(
            (not missing_reasons)
            and (gate_ok is False or (gate_ok is True and feature_ok is not None))
            and request_ok and attempt_ok
        )
        return {
            "status": status, "source": "recorded", "inference": False,
            "certified": certified, "pass": bool(passed),
            "gateOk": gate_ok, "featureOk": feature_ok, "gateKnown": gate["gateKnown"],
            "outcome": gate["outcome"], "compiled": gate["compiled"],
            "gateFailed": gate["gateFailed"], "request": request, "attempt": attempt,
            "action": action, "gateErrorCount": gate["gateErrorCount"],
            "gateErrors": gate["gateErrors"], "failedParts": gate["failedParts"],
            "signature": payload.get("signature"), "elapsedS": _num(payload.get("elapsedS")),
            "modelAvailable": model is not None, "modelSource": model_source,
            "modelPath": _rel(model_path) if model_path else None,
            "featureChecks": feature.get("featureChecks") or [],
            "failingChecks": feature.get("failingChecks") or [],
            "requirePartsErrors": feature.get("requirePartsErrors") or [],
            "featureChecked": bool(feature.get("evaluated")),
            "missingReasons": missing_reasons, "notes": notes + anomaly_notes,
            "inferenceType": None,
            "runId": orig_run_id,
            "originalAttempt": {k: orig_info.get(k) for k in
                                ("runId", "mode", "attemptIndex", "attemptCount", "finalRunId", "fallback")},
            "origin": origin, "evidencePath": _rel(evidence_path) if evidence_path else None,
        }
    # 2) 旧证据推断（显式标注 inferred；绝不当作真实取证）
    draw_attempts = orig_run.get("drawAttempts") if isinstance(orig_run, dict) else None
    draw_attempts = draw_attempts if isinstance(draw_attempts, list) else []
    base = _empty_first_draw(case, mode, "missing_evidence", "missing", [], orig_info)
    base["notes"] = notes
    if not draw_attempts:
        base["missingReasons"] = ["旧记录既无 firstDraw 取证，也无 drawAttempts，无法推断首次画稿"]
        return base
    first = draw_attempts[0] if isinstance(draw_attempts[0], dict) else {}
    first_outcome = str(first.get("outcome") or "").strip().lower()
    first_request = _as_int(first.get("request"))
    first_attempt = _as_int(first.get("attempt"))
    first_compiled = first.get("compiled")
    first_gate_n = _as_int(first.get("gateErrorCount")) or 0
    base.update({
        "source": "inferred", "inference": True, "inferenceType": "drawAttempts[0]",
        "outcome": first_outcome or None, "compiled": first_compiled if isinstance(first_compiled, bool) else None,
        "request": first_request, "attempt": first_attempt, "action": first.get("action"),
        "gateErrorCount": first_gate_n,
        "failedParts": list(first.get("failedParts") or [])[:12],
        "signature": first.get("signature"), "elapsedS": _num(first.get("elapsedS")),
        "origin": f"推断：首次尝试 run ({_rel(orig_run_path) or '记录内嵌'}) drawAttempts[0]",
    })
    if first_request not in (None, 1) or first_attempt not in (None, 1):
        base["notes"].append(f"首次尝试记录 attempt={first_attempt}/request={first_request}（应为 1）")
    accepted_first = (first_outcome in FIRST_DRAW_ACCEPTED and first_compiled is not False
                      and first_gate_n == 0)
    if accepted_first:
        base["gateOk"] = True
        base["gateKnown"] = True
        model_path = _find_r001_model(arm_dir, orig_run, orig_run_id, task)
        if model_path:
            model = _load_json(model_path)
            feature = _evaluate_first_draw_features(case, model)
            base.update({
                "modelAvailable": True, "modelPath": _rel(model_path), "modelSource": "r001",
                "featureChecks": feature.get("featureChecks") or [],
                "failingChecks": feature.get("failingChecks") or [],
                "requirePartsErrors": feature.get("requirePartsErrors") or [],
                "featureOk": feature.get("featureOk"), "featureChecked": bool(feature.get("evaluated")),
                "pass": bool(feature.get("featureOk") is True),
                "inferenceType": "accepted_attempt1+r001",
                "missingReasons": [] if feature.get("evaluated") else
                [f"r001 特征复算失败：{feature.get('error')}"],
                "notes": base["notes"] + [
                    f"推断依据：首次尝试 accepted（请求 1/尝试 1），r001 模型 {_rel(model_path)}；"
                    "旧记录无独立 firstDraw 取证，结论仅为推断"],
            })
            base["status"] = "pass" if base["pass"] else (
                "fail_feature" if feature.get("featureOk") is False else "missing_model")
            if not feature.get("evaluated"):
                base["certified"] = False
            return base
        base.update({
            "gateOk": True, "gateKnown": True, "pass": False,
            "status": "missing_model", "inferenceType": "accepted_attempt1_no_r001",
            "missingReasons": ["首次尝试 accepted，但旧证据未找到该尝试 r001 模型，无法复算特征"],
            "notes": base["notes"] + ["旧记录无 firstDraw 取证且 r001 缺失；不计首次通过"],
        })
        return base
    # 首次尝试未通过门禁/无有效输出：明确不算通过，但旧证据通常没有首稿模型可做特征诊断
    base.update({
        "gateOk": False, "gateKnown": True, "pass": False, "status": "fail_gate",
        "inferenceType": "first_attempt_not_accepted",
        "missingReasons": [
            f"首次尝试 outcome={first_outcome or '未知'}（compiled={first_compiled}，门禁错误 {first_gate_n} 项），"
            "确定不算首次通过；旧证据未落盘首次画稿模型，特征项不可复算"],
        "notes": base["notes"] + ["旧记录无 firstDraw 取证；仅能从尝试结果确定未通过门禁"],
    })
    return base


# ================================================================ 单任务状态与测量修正
def _empty_side_state(case, mode, spec):
    """缺失任务占位状态（保留在分母，显式标 missing）。"""
    return {
        "present": False, "case": case, "mode": mode, "tier": spec.get("tier"),
        "group": spec.get("group"), "target": spec.get("target"), "arm": None, "route": None,
        "runId": None, "outcome": None, "delivery": None, "delivered": False, "taskOk": False,
        "digital": False, "digitalReasons": ["任务缺失"], "partsGeometry": None,
        "requirementTierOk": None, "requirementEvaluated": False,
        "finalWork": False, "requirementPass": False, "machinePass": False,
        "endToEndS": None, "cost": None, "costStatus": "missing", "costKnown": False,
        "requests": {k: None for k in ("draw", "review", "revise", "llmTotal", "image", "mesh", "attempts")},
        "attempts": [], "attemptCount": None, "fallbackUsed": False,
        "anomalies": [], "assertionReplayMatch": None, "recordedPresent": False,
        "recorded": {"present": False, "requirementOk": None, "partsGeometryOk": None,
                     "changed": {"requirement": False, "partsGeometry": False,
                                 "checks": [], "requireParts": False},
                     "reasons": []},
        "routeUnverified": False, "undeliveredReason": "任务记录缺失",
        "evidence": {},
    }


def _recorded_judgment(task, case_record, spec):
    """解析记录内断言（旧断言口径），并与当前冻结断言复算值比对，识别测量修正影响。"""
    assertion = case_record.get("assertion") if isinstance(case_record.get("assertion"), dict) else {}
    recorded_metrics = assertion.get("metrics") if isinstance(assertion.get("metrics"), dict) else None
    out = {"present": bool(recorded_metrics), "requirementOk": None, "partsGeometryOk": None,
           "requirePartsErrors": [], "featureChecks": [],
           "changed": {"requirement": False, "partsGeometry": False, "checks": [],
                       "requireParts": False},
           "reasons": []}
    if recorded_metrics is None or not task.get("delivered"):
        return out
    task_like = {"set": spec["set"], "target": spec["target"], "_spec": spec}
    try:
        parsed = se._parse_requirement(recorded_metrics, task_like)
    except Exception as exc:  # noqa: BLE001 - 记录断言异常需可读
        out["reasons"].append(f"记录内断言解析失败：{type(exc).__name__}: {exc}")
        return out
    if not parsed.get("evaluated"):
        return out
    requirement = task.get("requirement") if isinstance(task.get("requirement"), dict) else {}
    if not requirement.get("evaluated"):
        return out
    recorded_req = bool(parsed.get("requirementTierOk"))
    recorded_parts = bool(parsed.get("partsGeometryOk"))
    now_req = bool(requirement.get("requirementTierOk"))
    now_parts = bool(requirement.get("partsGeometryOk"))
    rec_checks = parsed.get("featureChecks") or []
    now_checks = requirement.get("featureChecks") or []
    changed_checks = []
    for idx in range(max(len(rec_checks), len(now_checks))):
        rec_item = rec_checks[idx] if idx < len(rec_checks) else None
        now_item = now_checks[idx] if idx < len(now_checks) else None
        rec_ok = bool(rec_item.get("ok")) if rec_item is not None else None
        now_ok = bool(now_item.get("ok")) if now_item is not None else None
        name = (rec_item or now_item or {}).get("name")
        if rec_ok != now_ok:
            changed_checks.append({"index": idx + 1, "name": name,
                                   "recordedOk": rec_ok, "recomputedOk": now_ok})
    rec_parts_errors = parsed.get("requirePartsErrors") or []
    now_parts_errors = requirement.get("requirePartsErrors") or []
    parts_changed = bool(rec_parts_errors) != bool(now_parts_errors)
    req_changed = recorded_req != now_req
    changed = {"requirement": req_changed, "partsGeometry": recorded_parts != now_parts,
               "checks": changed_checks, "requireParts": parts_changed}
    reasons = []
    if req_changed:
        reasons.append(f"完整需求原判{'通过' if recorded_req else '未过'}→当前复算"
                       f"{'通过' if now_req else '未过'}")
    if recorded_parts != now_parts:
        reasons.append(f"仅部位+几何原判{'通过' if recorded_parts else '未过'}→当前复算"
                       f"{'通过' if now_parts else '未过'}")
    for item in changed_checks:
        reasons.append(f"检查项 #{item['index']} {item['name']}：原判"
                       f"{'通过' if item['recordedOk'] else '未过'}→复算"
                       f"{'通过' if item['recomputedOk'] else '未过'}")
    if parts_changed:
        reasons.append(f"部位存在性：原判{'有错' if rec_parts_errors else '通过'}→复算"
                       f"{'有错' if now_parts_errors else '通过'}")
    out.update({
        "present": True, "requirementOk": recorded_req, "partsGeometryOk": recorded_parts,
        "requirePartsErrors": [str(e) for e in rec_parts_errors][:8],
        "featureChecks": [{"name": c.get("name"), "ok": bool(c.get("ok"))} for c in rec_checks],
        "changed": changed, "reasons": reasons,
    })
    return out


def _task_side_state(task, spec, round_dir):
    """把 shape_eval 单任务压成验收用紧凑状态（兼容缓存评估与重算任务）。"""
    case, mode = task.get("case"), _mode_of_task(task)
    case_path, case_record = _load_case_record(round_dir, task, case, mode)
    digital = task.get("digital") if isinstance(task.get("digital"), dict) else {}
    requirement = task.get("requirement") if isinstance(task.get("requirement"), dict) else {}
    timings = task.get("timings") if isinstance(task.get("timings"), dict) else {}
    requests = task.get("requests") if isinstance(task.get("requests"), dict) else {}
    cost = task.get("cost") if isinstance(task.get("cost"), dict) else {}
    assertion = task.get("assertion") if isinstance(task.get("assertion"), dict) else {}
    evidence = task.get("evidence") if isinstance(task.get("evidence"), dict) else {}
    delivered = bool(task.get("delivered"))
    digital_ok = bool(digital.get("ok")) if delivered else False
    parts_ok = requirement.get("partsGeometryOk") if requirement.get("evaluated") else None
    req_ok = requirement.get("requirementTierOk") if requirement.get("evaluated") else None
    cost_status = cost.get("status") or "unknown"
    cost_known = cost_status == "known" and _num(cost.get("total")) is not None
    attempts = timings.get("attempts") if isinstance(timings.get("attempts"), list) else []
    request_counts = {}
    for field in ("draw", "review", "revise", "llmTotal", "image", "mesh", "attempts"):
        request_counts[field] = _as_int(requests.get(field))
    recorded = _recorded_judgment(task, case_record, spec)
    return {
        "present": True, "case": case, "mode": mode, "tier": spec.get("tier"),
        "group": spec.get("group"), "target": spec.get("target"), "arm": task.get("arm"),
        "route": task.get("route"), "runId": task.get("runId"), "outcome": task.get("outcome"),
        "delivery": task.get("delivery"), "delivered": delivered, "taskOk": bool(task.get("taskOk")),
        "digital": digital_ok,
        "digitalReasons": list(digital.get("reasons") or [])[:6],
        "partsGeometry": bool(parts_ok) if parts_ok is not None else None,
        "requirementTierOk": bool(req_ok) if req_ok is not None else None,
        "requirementEvaluated": bool(requirement.get("evaluated")),
        "finalWork": bool(delivered and digital_ok and parts_ok is True),
        "requirementPass": bool(delivered and req_ok is True),
        "machinePass": bool(delivered and digital_ok and req_ok is True),
        "endToEndS": _num(timings.get("endToEndS")),
        "cost": _num(cost.get("total")) if cost_known else None,
        "costStatus": cost_status, "costKnown": cost_known,
        "requests": request_counts,
        "attempts": [{"runId": a.get("runId"), "mode": a.get("mode"), "ok": a.get("ok"),
                      "elapsedS": _num(a.get("elapsedS")), "status": a.get("status")}
                     for a in attempts if isinstance(a, dict)],
        "attemptCount": _as_int(timings.get("attemptCount")),
        "fallbackUsed": bool(timings.get("fallbackUsed")),
        "anomalies": [str(a) for a in (task.get("anomalies") or [])],
        "assertionReplayMatch": assertion.get("replayMatch"),
        "recordedPresent": bool(recorded.get("present")),
        "recorded": recorded,
        "routeUnverified": bool(task.get("routeUnverified")),
        "undeliveredReason": task.get("undeliveredReason"),
        "evidence": {"caseRecord": _rel(case_path),
                     "runRecord": evidence.get("runRecord"), "model": evidence.get("model"),
                     "solution": evidence.get("solution"),
                     "attemptRuns": evidence.get("attemptRuns") or []},
    }


def _replay_mode(entry):
    """解析 measurement-replay 任务的模式（arm 为 fast/fidelity 或 A-fast/A-fidelity）。"""
    for field in ("mode", "arm"):
        value = str(entry.get(field) or "").strip().lower()
        if value in MODES:
            return value
        for item in MODES:
            if value.endswith("-" + item):
                return item
    return None


def _load_measurement_replay(path, specs):
    """读取测量修正离线重放结果（measurement-replay/1）；不存在时返回 available=False。"""
    info = {"path": _rel(path) if path else None, "available": False, "valid": False,
            "schemaVersion": None, "generatedAt": None, "beforeAssertionVersion": None,
            "afterAssertionVersion": None, "versionMatchesCurrent": None,
            "summary": None, "entries": [], "affectedKeys": [], "warnings": []}
    if not path or not os.path.isfile(path):
        if path:
            info["warnings"].append(f"未找到测量修正重放文件：{_rel(path)}")
        return info
    data = _load_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        info["warnings"].append(f"测量修正重放文件格式异常：{_rel(path)}")
        return info
    info["available"] = True
    info["valid"] = str(data.get("schemaVersion") or "").startswith("measurement-replay/")
    if not info["valid"]:
        info["warnings"].append(f"测量修正重放 schemaVersion 非 measurement-replay/1：{data.get('schemaVersion')}")
    info["schemaVersion"] = data.get("schemaVersion")
    info["generatedAt"] = data.get("generatedAt")
    info["beforeAssertionVersion"] = _version_ids({"M": data.get("beforeAssertionVersion")}).get("M") \
        if isinstance(data.get("beforeAssertionVersion"), dict) else data.get("beforeAssertionVersion")
    after = data.get("afterAssertionVersion")
    after_id = after.get("id") if isinstance(after, dict) else after
    info["afterAssertionVersion"] = after_id
    current_ids = _version_ids(_current_versions())
    info["versionMatchesCurrent"] = (after_id == current_ids.get("M")) if after_id else None
    if after_id is None:
        info["warnings"].append("测量修正重放缺少 afterAssertionVersion，无法确认是否与当前断言一致")
    elif after_id != current_ids.get("M"):
        info["warnings"].append(f"测量修正重放 afterAssertionVersion={after_id} 与当前冻结 M 断言 "
                                f"{current_ids.get('M')} 不一致，重放可能已过期")
    entries, affected = [], []
    for item in data.get("tasks") or []:
        if not isinstance(item, dict):
            continue
        case = str(item.get("case") or "").strip().upper()
        mode = _replay_mode(item)
        if not CASE_RE.match(case) or case not in specs or not mode:
            continue
        key = _key(case, mode)
        flipped = [str(x) for x in (item.get("flippedChecks") or [])]
        newly_failed = [str(x) for x in (item.get("newlyFailedChecks") or [])]
        flipped_parts = bool(item.get("flippedRequireParts"))
        before_fail = [str(x) for x in (item.get("beforeFail") or [])]
        after_fail = [str(x) for x in (item.get("afterFail") or [])]
        fail_cat_diff = sorted(set(before_fail) ^ set(after_fail))
        parts_related = any(c == "require_parts" or c.startswith("check:") for c in fail_cat_diff)
        verdict = str(item.get("verdict") or "")
        is_affected = bool(verdict in ("flipped_pass", "regression") or flipped or newly_failed
                           or flipped_parts or parts_related)
        entry = {
            "key": key, "case": case, "mode": mode, "verdict": verdict,
            "beforeOk": item.get("beforeOk"), "afterOk": item.get("afterOk"),
            "beforeAssertionOk": item.get("beforeAssertionOk"), "afterAssertionOk": item.get("afterAssertionOk"),
            "flippedChecks": flipped, "newlyFailedChecks": newly_failed,
            "flippedRequireParts": flipped_parts, "beforeFail": before_fail, "afterFail": after_fail,
            "reason": str(item.get("reason") or ""), "affected": is_affected,
        }
        entries.append(entry)
        if is_affected:
            affected.append(key)
    info["entries"] = entries
    info["affectedKeys"] = sorted(set(affected))
    info["summary"] = data.get("summary")
    return info


def _build_measurement_context(old_states, new_states, replay_path, specs):
    """汇总测量修正影响题：重放清单 ∪ 记录断言 vs 当前断言复算差异。"""
    replay = _load_measurement_replay(replay_path, specs)
    recorded_changes = []
    for side_label, states in (("old", old_states), ("new", new_states)):
        for key, state in states.items():
            if not state.get("present"):
                continue
            recorded = state.get("recorded") or {}
            changed = recorded.get("changed") or {}
            if not any((changed.get("requirement"), changed.get("partsGeometry"),
                        changed.get("checks"), changed.get("requireParts"))):
                continue
            recorded_changes.append({
                "side": side_label, "key": key, "case": state.get("case"),
                "mode": state.get("mode"), "reasons": recorded.get("reasons") or [],
                "recordedRequirementOk": recorded.get("requirementOk"),
                "recomputedRequirementOk": state.get("requirementTierOk"),
                "recordedPartsGeometryOk": recorded.get("partsGeometryOk"),
                "recomputedPartsGeometryOk": state.get("partsGeometry"),
                "changedChecks": changed.get("checks") or [],
                "changedRequireParts": bool(changed.get("requireParts")),
            })
    affected = set(replay["affectedKeys"]) | {x["key"] for x in recorded_changes}
    reasons_by_key = {}
    for entry in replay["entries"]:
        if not entry.get("affected"):
            continue
        texts = []
        if entry.get("verdict") in ("flipped_pass", "regression"):
            texts.append(f"测量重放 verdict={entry['verdict']}")
        if entry.get("flippedChecks"):
            texts.append("检查项翻转：" + "、".join(entry["flippedChecks"]))
        if entry.get("newlyFailedChecks"):
            texts.append("检查项新失败：" + "、".join(entry["newlyFailedChecks"]))
        if entry.get("flippedRequireParts"):
            texts.append("部位存在性断言翻转")
        if entry.get("reason"):
            texts.append(entry["reason"][:160])
        reasons_by_key.setdefault(entry["key"], []).extend(texts)
    for item in recorded_changes:
        reasons_by_key.setdefault(item["key"], []).append(
            f"{'旧版' if item['side'] == 'old' else '新版'}记录断言与当前复算不一致："
            + "；".join(item["reasons"][:3]))
    warnings = list(replay.get("warnings") or [])
    if not replay["available"]:
        warnings.append("未提供 measurement-replay.json；测量修正翻转仅按「记录断言 vs 当前复算」检测")
    return {"replay": replay, "recordedChanges": recorded_changes,
            "affectedKeys": sorted(affected), "affected": affected,
            "reasonsByKey": reasons_by_key, "warnings": warnings}


# ================================================================ 逐题行与聚合
def _classify(old_pass, new_pass, old_present, new_present):
    """四类判定：新通过 / 退化 / 均通过 / 均未通过（任一侧任务缺失 → missing）。"""
    if not old_present or not new_present:
        return "missing"
    if new_pass and not old_pass:
        return "new_pass"
    if old_pass and not new_pass:
        return "regressed"
    return "both_pass" if old_pass else "both_fail"


def _metric_entry(old_pass, new_pass, old_present, new_present, affected):
    """构造单指标四类条目；测量修正影响题的新通过/退化标记为不计产品收益。"""
    category = _classify(bool(old_pass), bool(new_pass), old_present, new_present)
    excluded = bool(category in ("new_pass", "regressed") and affected)
    return {"old": bool(old_pass), "new": bool(new_pass), "category": category,
            "measurementExcluded": excluded}


def build_acceptance_rows(old_bundle, new_bundle, old_index, new_index, expected, specs,
                          measurement, progress=None):
    """构造逐题验收行（含首次画稿解析、四类判定、测量修正标记、单侧交付）。"""
    rows = []
    affected = measurement["affected"]
    total = len(expected)
    for pos, (case, mode) in enumerate(expected):
        key = _key(case, mode)
        spec = specs[case]
        old_task, new_task = old_index.get(key), new_index.get(key)
        old_present, new_present = old_task is not None, new_task is not None
        old_state = _task_side_state(old_task, spec, old_bundle["roundDir"]) if old_present \
            else _empty_side_state(case, mode, spec)
        new_state = _task_side_state(new_task, spec, new_bundle["roundDir"]) if new_present \
            else _empty_side_state(case, mode, spec)
        old_attempts = ((old_task or {}).get("evidence") or {}).get("attemptRuns")
        new_attempts = ((new_task or {}).get("evidence") or {}).get("attemptRuns")
        old_fd = resolve_first_draw(old_bundle["roundDir"], old_task, case, mode, old_attempts) \
            if old_present else _empty_first_draw(case, mode, "missing_evidence", "missing",
                                                 ["任务记录缺失"])
        new_fd = resolve_first_draw(new_bundle["roundDir"], new_task, case, mode, new_attempts) \
            if new_present else _empty_first_draw(case, mode, "missing_evidence", "missing",
                                                 ["任务记录缺失"])
        measured = key in affected
        row = {
            "key": key, "case": case, "mode": mode, "tier": spec.get("tier"),
            "group": spec.get("group"), "target": spec.get("target"),
            "old": old_state, "new": new_state,
            "firstDrawOld": old_fd, "firstDrawNew": new_fd,
            "firstDraw": _metric_entry(old_fd.get("pass"), new_fd.get("pass"),
                                       old_present, new_present, measured),
            "finalWork": _metric_entry(old_state["finalWork"], new_state["finalWork"],
                                       old_present, new_present, measured),
            "requirement": _metric_entry(old_state["requirementPass"], new_state["requirementPass"],
                                         old_present, new_present, measured),
            "oneSided": ("old_only" if old_state["delivered"] and not new_state["delivered"]
                         else "new_only" if new_state["delivered"] and not old_state["delivered"]
                         else None),
            "measurementAffected": measured,
            "measurementReasons": list(measurement["reasonsByKey"].get(key) or []),
            "notes": [],
        }
        if not old_present:
            row["notes"].append("旧版任务记录缺失")
        if not new_present:
            row["notes"].append("新版任务记录缺失")
        if old_fd.get("source") != "recorded":
            row["notes"].append(f"旧版首次画稿：{old_fd.get('source')}")
        if new_fd.get("source") != "recorded":
            row["notes"].append(f"新版首次画稿：{new_fd.get('source')}")
        rows.append(row)
        if progress and (pos + 1) % 10 == 0:
            progress(f"首次画稿解析 {pos + 1}/{total}")
    return rows


def summarize_metric(rows, metric, threshold=None):
    """汇总单指标：计数、四类、raw 净增、测量翻转、剔除后产品净增与前缀键列表。"""
    categories = {name: 0 for name in CATEGORY_LABEL}
    for row in rows:
        categories[row[metric]["category"]] = categories.get(row[metric]["category"], 0) + 1
    old_pass = sum(1 for row in rows if row[metric]["old"] is True)
    new_pass = sum(1 for row in rows if row[metric]["new"] is True)
    new_pass_keys = [row["key"] for row in rows
                     if row[metric]["category"] == "new_pass"]
    regressed_keys = [row["key"] for row in rows
                      if row[metric]["category"] == "regressed"]
    flip_gains = [row["key"] for row in rows
                  if row[metric]["category"] == "new_pass" and row[metric]["measurementExcluded"]]
    flip_regressions = [row["key"] for row in rows
                        if row[metric]["category"] == "regressed" and row[metric]["measurementExcluded"]]
    raw_net = new_pass - old_pass
    product_new = new_pass - len(flip_gains)
    product_old = old_pass - len(flip_regressions)
    product_net = product_new - product_old
    return {
        "total": len(rows), "oldPass": old_pass, "newPass": new_pass,
        "rawNetGain": raw_net, "threshold": threshold,
        "measurementFlipGains": flip_gains, "measurementFlipRegressions": flip_regressions,
        "productOldPass": product_old, "productNewPass": product_new,
        "productNetGain": product_net,
        "categoryCounts": categories,
        "newPassKeys": new_pass_keys, "regressedKeys": regressed_keys,
    }


def _category_lists(rows, metric):
    """按四类列出逐题键（供 Markdown 与测试使用）。"""
    out = {name: [] for name in CATEGORY_LABEL}
    for row in rows:
        out[row[metric]["category"]].append(row["key"])
    return out


def _subset(rows, mode=None, tier=None):
    """按模式/难度筛行。"""
    out = []
    for row in rows:
        if mode is not None and row["mode"] != mode:
            continue
        if tier is not None and row["tier"] != tier:
            continue
        out.append(row)
    return out


def _firstdraw_evidence(rows):
    """首次画稿取证质量汇总：recorded/inferred/missing、首尝试结果、模型缺失与认证情况。"""
    out = {"expected": len(rows)}
    for side, field in (("old", "firstDrawOld"), ("new", "firstDrawNew")):
        items = [row[field] for row in rows]
        present_tasks = [row for row in rows if row[side]["present"]]
        recorded = [row["key"] for row in rows if row[field].get("source") == "recorded"]
        inferred = [row["key"] for row in rows if row[field].get("source") == "inferred"]
        missing = [row["key"] for row in rows if row[field].get("source") == "missing"]
        missing_tasks = [row["key"] for row in rows if not row[side]["present"]]
        certified = [row["key"] for row in rows if row[field].get("certified")]
        not_certified = [row["key"] for row in rows if not row[field].get("certified")]
        model_missing = [row["key"] for row in rows
                         if row[field].get("gateOk") is True and not row[field].get("modelAvailable")]
        no_model_any = [row["key"] for row in rows if not row[field].get("modelAvailable")]
        id_gaps = [row["key"] for row in rows
                   if row[field].get("pass") is False and row[field].get("featureOk") is None
                   and row[field].get("gateOk") is not True and row[field].get("source") != "missing"]
        out[side] = {
            "present": len(present_tasks), "recorded": len(recorded),
            "inferred": len(inferred), "missing": len(missing),
            "missingTasks": missing_tasks, "inferredKeys": inferred, "missingKeys": missing,
            "certified": len(certified), "notCertifiedKeys": not_certified,
            "modelMissing": len(model_missing), "modelMissingKeys": model_missing,
            "noModelKeys": no_model_any, "inferredGateFailKeys": id_gaps,
            "recordedKeys": recorded,
            "inferredGateFail": sum(1 for row in rows if row[field].get("inference")
                                    and row[field].get("gateOk") is False),
            "inferredAccepted": sum(1 for row in rows if row[field].get("inference")
                                    and row[field].get("gateOk") is True),
        }
    complete_parts = []
    for row in rows:
        for side, field in (("old", "firstDrawOld"), ("new", "firstDrawNew")):
            fd = row[field]
            if not row[side]["present"] or fd.get("source") != "recorded" or not fd.get("certified"):
                complete_parts.append(f"{side}:{row['key']}")
                break
    out["complete"] = not complete_parts
    out["incompleteKeys"] = complete_parts
    out["certifiedAll"] = all(row["firstDrawOld"].get("certified") and row["firstDrawNew"].get("certified")
                              for row in rows) if rows else False
    out["recordedAll"] = all(row["firstDrawOld"].get("source") == "recorded"
                             and row["firstDrawNew"].get("source") == "recorded" for row in rows) if rows else False
    return out


def _boundary_check_metric(value, threshold, label, flags):
    """净增恰好等于门槛时标记需双侧配对复核（§5.2）。"""
    if value is not None and threshold is not None and value == threshold:
        flags.append(f"{label} 恰好等于门槛 {threshold}（{value}），按 §5.2 需对受影响难度分组做双侧配对复核")


def summarize_first_draw(rows, threshold_total=6, threshold_complex=3):
    """首次画稿汇总与门槛判定（需两侧真实取证完整；推断/缺证据一律不可判定）。"""
    floor = _firstdraw_evidence(rows)
    overall = summarize_metric(rows, "firstDraw", threshold_total)
    fast = summarize_metric(_subset(rows, mode="fast"), "firstDraw", 0)
    fidelity = summarize_metric(_subset(rows, mode="fidelity"), "firstDraw", 0)
    complex_rows = _subset(rows, tier="复杂")
    simple_rows = _subset(rows, tier="简单")
    complex_gain = summarize_metric(complex_rows, "firstDraw", threshold_complex)
    simple_gain = summarize_metric(simple_rows, "firstDraw", threshold_complex)
    flags = []
    _boundary_check_metric(overall["productNetGain"], threshold_total, "首次画稿总净增", flags)
    _boundary_check_metric(complex_gain["productNetGain"], threshold_complex, "首次画稿复杂题净增", flags)
    for mode_label, summary in (("fast", fast), ("fidelity", fidelity)):
        if summary["productNetGain"] == 0:
            flags.append(f"首次画稿 {mode_label} 净增恰好 0（不下降边界），单个退化/新通过即可改变结论")
    conditions = {
        "totalGainAtLeast": {"value": overall["productNetGain"], "threshold": threshold_total,
                             "pass": overall["productNetGain"] >= threshold_total},
        "complexGainAtLeast": {"value": complex_gain["productNetGain"], "threshold": threshold_complex,
                               "pass": complex_gain["productNetGain"] >= threshold_complex},
        "fastNonDecrease": {"value": fast["productNetGain"], "threshold": 0,
                            "pass": fast["productNetGain"] >= 0},
        "fidelityNonDecrease": {"value": fidelity["productNetGain"], "threshold": 0,
                                "pass": fidelity["productNetGain"] >= 0},
    }
    if not floor["complete"]:
        passed = None
        status = ("不可判定（首次画稿真实取证不完整：旧版 recorded "
                  f"{floor['old']['recorded']}/{floor['expected']}、新版 recorded "
                  f"{floor['new']['recorded']}/{floor['expected']}；推断 "
                  f"{floor['old']['inferred']}/{floor['new']['inferred']} 不计为真实取证）")
        flags = []  # 取证不完整时不做门槛边界复核提示
    else:
        passed = all(item["pass"] for item in conditions.values())
        status = "达到" if passed else "未达到"
    if not rows:
        passed, status = None, "不可判定（无任务记录）"
        flags = []
    return {
        "evidence": floor, "overall": overall, "fast": fast, "fidelity": fidelity,
        "complex": complex_gain, "simple": simple_gain,
        "categories": _category_lists(rows, "firstDraw"),
        "conditions": conditions, "thresholds": {"total": threshold_total, "complex": threshold_complex,
                                                 "modeMin": 0},
        "pass": passed, "status": status, "boundaryFlags": flags,
    }


def summarize_final_works(rows, threshold_final=4):
    """最终作品（数字∧部位+几何）与完整需求汇总与门槛判定。"""
    complete = all(row["old"]["present"] and row["new"]["present"] for row in rows) and bool(rows)
    final = summarize_metric(rows, "finalWork", threshold_final)
    requirement = summarize_metric(rows, "requirement", 0)
    parts_old = sum(1 for row in rows if row["old"]["partsGeometry"] is True)
    parts_new = sum(1 for row in rows if row["new"]["partsGeometry"] is True)
    digital_old = sum(1 for row in rows if row["old"]["digital"] is True)
    digital_new = sum(1 for row in rows if row["new"]["digital"] is True)
    delivered_old = sum(1 for row in rows if row["old"]["delivered"])
    delivered_new = sum(1 for row in rows if row["new"]["delivered"])
    flags = []
    _boundary_check_metric(final["productNetGain"], threshold_final, "最终作品净增", flags)
    if requirement["productNetGain"] == 0:
        flags.append("完整需求通过数净增恰好 0（不下降边界），单个退化/新通过即可改变结论")
    conditions = {
        "finalWorkGainAtLeast": {"value": final["productNetGain"], "threshold": threshold_final,
                                 "pass": final["productNetGain"] >= threshold_final},
        "requirementNonDecrease": {"value": requirement["productNetGain"], "threshold": 0,
                                   "pass": requirement["productNetGain"] >= 0},
    }
    if not complete:
        passed, status = None, "不可判定（存在未发起/缺失任务）"
    else:
        passed = all(item["pass"] for item in conditions.values())
        status = "达到" if passed else "未达到"
    return {
        "definition": "最终作品=成功交付 ∧ 数字可拼装性 ∧ 部位+几何特征（不含目标块数）",
        "complete": complete, "finalWork": final, "requirement": requirement,
        "counts": {"deliveredOld": delivered_old, "deliveredNew": delivered_new,
                   "digitalOld": digital_old, "digitalNew": digital_new,
                   "partsGeometryOld": parts_old, "partsGeometryNew": parts_new},
        "categories": {"finalWork": _category_lists(rows, "finalWork"),
                       "requirement": _category_lists(rows, "requirement")},
        "conditions": conditions, "thresholds": {"finalWork": threshold_final},
        "pass": passed, "status": status, "boundaryFlags": flags,
    }


def summarize_reliability(rows, measurement):
    """交付可靠性：交付数、数字可拼装数、新增完整性失败/异常、单侧交付单列。"""
    delivered_old = sum(1 for row in rows if row["old"]["delivered"])
    delivered_new = sum(1 for row in rows if row["new"]["delivered"])
    digital_old = sum(1 for row in rows if row["old"]["digital"] is True)
    digital_new = sum(1 for row in rows if row["new"]["digital"] is True)
    old_integrity = [row["key"] for row in rows
                     if row["old"]["delivered"] and not row["old"]["digital"]]
    new_integrity = [row["key"] for row in rows
                     if row["new"]["delivered"] and not row["new"]["digital"]]
    newly_added_integrity = sorted(set(new_integrity) - set(old_integrity))
    old_anomalies = [{"key": row["key"], "anomaly": text} for row in rows
                     for text in (row["old"]["anomalies"] or [])]
    new_anomalies = [{"key": row["key"], "anomaly": text} for row in rows
                     for text in (row["new"]["anomalies"] or [])]
    old_set = {(item["key"], item["anomaly"]) for item in old_anomalies}
    new_only_anomalies = [item for item in new_anomalies
                          if (item["key"], item["anomaly"]) not in old_set]
    replay_mismatch_new = [row["key"] for row in rows
                           if row["new"]["assertionReplayMatch"] is False]
    unexplained_replay = [key for key in replay_mismatch_new if key not in measurement["affected"]]
    one_sided = [{"key": row["key"], "side": row["oneSided"],
                  "oldDelivered": row["old"]["delivered"], "newDelivered": row["new"]["delivered"],
                  "oldOutcome": row["old"]["outcome"], "newOutcome": row["new"]["outcome"],
                  "oldFailure": row["old"].get("undeliveredReason"),
                  "newFailure": row["new"].get("undeliveredReason")}
                 for row in rows if row["oneSided"]]
    conditions = {
        "deliveredNotLower": {"old": delivered_old, "new": delivered_new,
                              "pass": delivered_new >= delivered_old},
        "digitalNotLower": {"old": digital_old, "new": digital_new,
                            "pass": digital_new >= digital_old},
        "noNewIntegrityFailures": {"items": newly_added_integrity, "pass": not newly_added_integrity},
        "noNewAnomalies": {"items": new_only_anomalies, "pass": not new_only_anomalies},
        "noUnexplainedReplayMismatch": {"items": unexplained_replay, "pass": not unexplained_replay},
    }
    passed = all(item["pass"] for item in conditions.values())
    return {
        "complete": all(row["old"]["present"] and row["new"]["present"] for row in rows) and bool(rows),
        "delivered": {"old": delivered_old, "new": delivered_new},
        "digital": {"old": digital_old, "new": digital_new},
        "oldIntegrityFailures": old_integrity, "newIntegrityFailures": new_integrity,
        "newlyAddedIntegrityFailures": newly_added_integrity,
        "oldAnomalies": old_anomalies, "newAnomalies": new_anomalies,
        "newOnlyAnomalies": new_only_anomalies,
        "newReplayMismatches": replay_mismatch_new, "unexplainedReplayMismatches": unexplained_replay,
        "oneSided": one_sided, "oneSidedCount": len(one_sided),
        "bothDeliveredKeys": [row["key"] for row in rows
                              if row["old"]["delivered"] and row["new"]["delivered"]],
        "conditions": conditions, "pass": passed,
        "status": "达到" if passed else "未达到",
    }


def _time_cost_block(rows, relation):
    """单组时间/费用统计：P50/P90、总费用、比值与 110% 判定；缺失/未知不给 0。"""
    old_times = [row["old"]["endToEndS"] for row in rows if row["old"]["endToEndS"] is not None]
    new_times = [row["new"]["endToEndS"] for row in rows if row["new"]["endToEndS"] is not None]
    old_q = se._quantiles(old_times)
    new_q = se._quantiles(new_times)
    old_cost_known = all(row["old"]["costKnown"] for row in rows) and bool(rows)
    new_cost_known = all(row["new"]["costKnown"] for row in rows) and bool(rows)
    old_total = round(sum(row["old"]["cost"] for row in rows if row["old"]["costKnown"]), 8) \
        if old_cost_known else None
    new_total = round(sum(row["new"]["cost"] for row in rows if row["new"]["costKnown"]), 8) \
        if new_cost_known else None
    old_p50, new_p50 = old_q.get("p50"), new_q.get("p50")
    p50_ratio = _ratio(new_p50, old_p50)
    cost_ratio = _ratio(new_total, old_total)
    times_complete = len(old_times) == len(rows) and len(new_times) == len(rows) and bool(rows)
    p50_pass = None
    if times_complete and p50_ratio is not None:
        p50_pass = p50_ratio <= relation + ROUND_EPS
    cost_pass = None
    if old_cost_known and new_cost_known and old_total is not None and new_total is not None:
        cost_ratio = _ratio(new_total, old_total)
        cost_pass = cost_ratio is not None and cost_ratio <= relation + ROUND_EPS
    def _count(side, field):
        values = [row[side]["requests"].get(field) for row in rows
                  if row[side]["requests"].get(field) is not None]
        return sum(values) if values else None
    requests = {}
    for side in ("old", "new"):
        requests[side] = {
            "draw": _count(side, "draw"), "review": _count(side, "review"),
            "revise": _count(side, "revise"), "llmTotal": _count(side, "llmTotal"),
            "attempts": _count(side, "attempts"),
            "fallbackTasks": sum(1 for row in rows if row[side]["fallbackUsed"]),
            "attemptCount": sum(row[side]["attemptCount"] or 0 for row in rows),
            "deliveryModes": {
                "fast": sum(1 for row in rows if row[side]["delivery"] == "fast"),
                "fidelity": sum(1 for row in rows if row[side]["delivery"] == "fidelity"),
                "none": sum(1 for row in rows if row[side]["delivery"] is None),
            },
            "outcomes": _outcome_counts(rows, side),
        }
    return {
        "n": len(rows), "timesComplete": times_complete,
        "times": {"old": old_q, "new": new_q, "p50Ratio": p50_ratio,
                  "p90Ratio": _ratio(new_q.get("p90"), old_q.get("p90"))},
        "cost": {"oldTotal": old_total, "newTotal": new_total, "ratio": cost_ratio,
                 "oldKnown": old_cost_known, "newKnown": new_cost_known},
        "requests": requests,
        "p50Pass": p50_pass, "costPass": cost_pass,
        "pass": (p50_pass is True and cost_pass is True) if (p50_pass is not None and cost_pass is not None)
        else None,
        "boundary": {
            "p50ExactBoundary": bool(p50_ratio is not None and abs(p50_ratio - relation) <= 1e-4),
            "costExactBoundary": bool(cost_ratio is not None and abs(cost_ratio - relation) <= 1e-4),
        },
    }


def _outcome_counts(rows, side):
    """统计一侧交付结果四态（如 fast_success / fidelity_degraded / fast_fallback / failed）。"""
    counts = {}
    for row in rows:
        outcome = str(row[side].get("outcome") or "未知")
        counts[outcome] = counts.get(outcome, 0) + 1
    return counts


def summarize_time_cost(rows, max_p50_ratio=1.10, max_cost_ratio=1.10):
    """两种模式分别比较 P50 与总费用（均 ≤ 旧版 110%），并披露 P90 与请求/修订/保底。"""
    modes = {}
    flags = []
    for mode in MODES:
        selected = _subset(rows, mode=mode)
        block = _time_cost_block(selected, max_p50_ratio)
        block["costThresholdRatio"] = max_cost_ratio
        # 费用门槛与耗时门槛可能不同，单独重算费用通过
        if block["cost"]["oldKnown"] and block["cost"]["newKnown"] and block["cost"]["ratio"] is not None:
            block["costPass"] = block["cost"]["ratio"] <= max_cost_ratio + ROUND_EPS
            block["cost"]["thresholdRatio"] = max_cost_ratio
            block["boundary"]["costExactBoundary"] = abs(block["cost"]["ratio"] - max_cost_ratio) <= 1e-4
        block["pass"] = (block["p50Pass"] is True and block["costPass"] is True) \
            if (block["p50Pass"] is not None and block["costPass"] is not None) else None
        modes[mode] = block
        if block["boundary"]["p50ExactBoundary"]:
            flags.append(f"{mode} 模式 P50 比值恰好为 {max_p50_ratio:.2f}，按 §5.2 需复核")
        if block["boundary"]["costExactBoundary"]:
            flags.append(f"{mode} 模式总费用比值恰好为 {max_cost_ratio:.2f}，按 §5.2 需复核")
    overall = _time_cost_block(rows, max_p50_ratio)
    if overall["cost"]["oldKnown"] and overall["cost"]["newKnown"] and overall["cost"]["ratio"] is not None:
        overall["costPass"] = overall["cost"]["ratio"] <= max_cost_ratio + ROUND_EPS
        overall["boundary"]["costExactBoundary"] = abs(overall["cost"]["ratio"] - max_cost_ratio) <= 1e-4
    overall["costThresholdRatio"] = max_cost_ratio
    overall["pass"] = (overall["p50Pass"] is True and overall["costPass"] is True) \
        if (overall["p50Pass"] is not None and overall["costPass"] is not None) else None
    for mode in MODES:
        if modes[mode]["n"] == 0:
            modes[mode]["notApplicable"] = True
            modes[mode]["pass"] = None
    mode_passes = [modes[mode]["pass"] for mode in MODES if modes[mode]["n"] > 0]
    if any(value is False for value in mode_passes):
        passed = False
    elif mode_passes and all(value is True for value in mode_passes):
        passed = True
    else:
        passed = None
    return {"modes": modes, "overall": overall, "thresholds": {
        "p50Ratio": max_p50_ratio, "costRatio": max_cost_ratio},
        "conditions": {mode: {"p50Pass": modes[mode]["p50Pass"],
                              "costPass": modes[mode]["costPass"]} for mode in MODES},
        "pass": passed, "status": _pass_label(passed), "boundaryFlags": flags}


def build_group_stats(rows):
    """分组统计：简单/复杂 × fast/fidelity 的通过数、净增、交付/数字/部位几何、P50/P90 与费用。"""
    out = []
    for tier in ("简单", "复杂"):
        for mode in MODES:
            selected = [row for row in rows if row["tier"] == tier and row["mode"] == mode]
            if not selected:
                continue
            def compact(metric):
                summary = summarize_metric(selected, metric)
                return {"oldPass": summary["oldPass"], "newPass": summary["newPass"],
                        "rawNetGain": summary["rawNetGain"],
                        "productNetGain": summary["productNetGain"],
                        "measurementFlipGains": summary["measurementFlipGains"],
                        "measurementFlipRegressions": summary["measurementFlipRegressions"]}
            block = _time_cost_block(selected, 1.10)
            out.append({
                "group": f"M-{tier}", "tier": tier, "mode": mode, "total": len(selected),
                "firstDraw": compact("firstDraw"), "finalWork": compact("finalWork"),
                "requirement": compact("requirement"),
                "delivered": {"old": sum(1 for r in selected if r["old"]["delivered"]),
                              "new": sum(1 for r in selected if r["new"]["delivered"])},
                "digital": {"old": sum(1 for r in selected if r["old"]["digital"] is True),
                            "new": sum(1 for r in selected if r["new"]["digital"] is True)},
                "partsGeometry": {"old": sum(1 for r in selected if r["old"]["partsGeometry"] is True),
                                  "new": sum(1 for r in selected if r["new"]["partsGeometry"] is True)},
                "endToEnd": block["times"], "cost": block["cost"],
                "requests": block["requests"],
            })
    return out


# ================================================================ 匿名对照图与产品验收
WINNER_MAP = {
    "left": "left", "左": "left", "左更符合": "left", "左侧": "left", "左边": "left",
    "right": "right", "右": "right", "右更符合": "right", "右侧": "right", "右边": "right",
    "tie": "tie", "持平": "tie", "平局": "tie", "一样": "tie", "相同": "tie", "equal": "tie",
    "new": "new", "candidate": "new", "候选": "new", "候选版": "new", "新版": "new",
    "old": "old", "baseline": "old", "旧版": "old", "基线": "old",
}


def _normalize_winner(value):
    """归一评审结果（左/右/持平/候选/旧版）；非法返回 None。"""
    return WINNER_MAP.get(str(value or "").strip().lower())


def _pair_side_mapping(seed, case, mode):
    """匿名左右映射：sha256(seed|case|mode) 最低位，0→old 在左、1→new 在左；同种子可复现。"""
    digest = hashlib.sha256(f"{seed}|{case}|{mode}".encode("utf-8")).digest()
    return "old" if (digest[0] & 1) == 0 else "new"


def _pair_id(index):
    """匿名题对编号：P01、P02…（不暴露题号/模式/版本）。"""
    return f"P{index:02d}"


def _arm_name_of(round_dir, side_state, case, mode):
    """解析渲染用臂目录名（<CASE>/<arm>）；优先案例记录所在目录名。"""
    evidence = side_state.get("evidence") if isinstance(side_state.get("evidence"), dict) else {}
    case_record = _abs(evidence.get("caseRecord"))
    if case_record and os.path.isfile(case_record):
        return os.path.basename(os.path.dirname(os.path.abspath(case_record)))
    for candidate in (side_state.get("arm"), mode, f"{side_state.get('route')}-{mode}"):
        if not candidate:
            continue
        if os.path.isdir(os.path.join(round_dir, case, str(candidate))):
            return str(candidate)
    return mode


def _reset_dir(path):
    """仅清空 out_dir 下的视图生成子目录（重建匿名材料，避免残留旧映射）。"""
    if os.path.isdir(path):
        shutil.rmtree(path)
    os.makedirs(path, exist_ok=True)


def _copy_views_anon(entry, anon_dir, pair_label):
    """把 render_item 产物复制为匿名文件名；返回 (sheet_rel, view_map)。"""
    sheet = entry.get("sheet")
    if not sheet or not os.path.isfile(sheet):
        return None, {}
    ext = os.path.splitext(sheet)[1] or ".png"
    sheet_name = f"{pair_label}{ext}"
    shutil.copy2(sheet, os.path.join(anon_dir, sheet_name))
    views_dir = os.path.join(anon_dir, "_views", pair_label)
    os.makedirs(views_dir, exist_ok=True)
    view_names = {}
    for view_key, source in (entry.get("views") or {}).items():
        if source and os.path.isfile(source):
            target_name = f"{view_key}.png"
            shutil.copy2(source, os.path.join(views_dir, target_name))
            view_names[view_key] = f"_anon/_views/{pair_label}/{target_name}"
    return f"_anon/{sheet_name}", view_names


def generate_pair_views(rows, old_round, new_round, out_dir, seed=DEFAULT_SEED,
                        view_cases=None, limit=None, scale=14, progress=None):
    """生成两侧都交付同题的匿名正/侧/顶/等轴对照图与清单；返回清单摘要（含映射，供验收记录）。"""
    views_dir = os.path.join(out_dir, "views")
    anon_dir = os.path.join(views_dir, "_anon")
    review_dir = os.path.join(views_dir, "review")
    _reset_dir(anon_dir)
    _reset_dir(review_dir)
    os.makedirs(anon_dir, exist_ok=True)
    work_root = os.path.join(views_dir, ".work")
    if os.path.isdir(work_root):
        shutil.rmtree(work_root)
    os.makedirs(work_root, exist_ok=True)
    selected_filter = None
    if view_cases:
        selected_filter = {item.strip() for item in str(view_cases).split(",") if item.strip()}
    eligible = [row for row in rows if row["old"]["delivered"] and row["new"]["delivered"]]
    excluded_one_sided = [row["key"] for row in rows if row["oneSided"]]
    candidates = [row for row in eligible if selected_filter is None or row["key"] in selected_filter]
    if limit is not None and limit >= 0:
        candidates = candidates[:limit]
    pairs, failed, skipped = [], [], []
    all_case_keys = {row["key"] for row in eligible}
    for row in rows:
        if row["key"] not in all_case_keys:
            skipped.append({"key": row["key"], "reason": "非双侧交付"})
    for row in eligible:
        if row not in candidates:
            skipped.append({"key": row["key"], "reason": "未选中（--view-cases/--views-limit）"})
    for row in candidates:
        case, mode = row["case"], row["mode"]
        old_arm = _arm_name_of(old_round, row["old"], case, mode)
        new_arm = _arm_name_of(new_round, row["new"], case, mode)
        # 严格关联：按 run 记录取「交付成功且 model+solution 同 run」的那一版；
        # 关联不上就单列，绝不渲染跨 run 的串版本图。
        old_delivered = sv.find_delivered_version(old_round, case, old_arm)
        new_delivered = sv.find_delivered_version(new_round, case, new_arm)
        unlinked = []
        for side_name, delivered in (("old", old_delivered), ("new", new_delivered)):
            if not delivered.delivered:
                unlinked.append({"side": side_name, "reason": delivered.reason})
        if unlinked:
            failed.append({
                "key": row["key"],
                "reason": "无法严格关联交付版本（model 与 solution 必须同 run）",
                "sides": unlinked,
                "oldArm": old_arm, "newArm": new_arm,
            })
            continue
        old_model, old_rev = old_delivered.model_path, old_delivered.revision
        new_model, new_rev = new_delivered.model_path, new_delivered.revision
        left_side = _pair_side_mapping(seed, case, mode)
        sides = {"left": left_side, "right": "new" if left_side == "old" else "old"}
        pair_no = len(pairs) + 1
        pair_id = _pair_id(pair_no)
        label = f"pair-{pair_no:03d}"
        rendered = {}
        ok = True
        for pos in ("left", "right"):
            side_name = sides[pos]
            round_dir = old_round if side_name == "old" else new_round
            arm = old_arm if side_name == "old" else new_arm
            work_dir = os.path.join(work_root, f"{label}-{pos[0].upper()}")
            entry = sv.render_item(round_dir, case, arm, work_dir, scale=scale)
            if not entry.get("ok"):
                failed.append({"key": row["key"], "side": side_name,
                               "reason": entry.get("error") or "渲染失败"})
                ok = False
                break
            sheet_rel, views_rel = _copy_views_anon(entry, anon_dir, f"{label}-{pos[0].upper()}")
            if not sheet_rel:
                failed.append({"key": row["key"], "side": side_name, "reason": "渲染产物缺失"})
                ok = False
                break
            delivered = old_delivered if side_name == "old" else new_delivered
            rendered[pos] = {
                "side": side_name, "image": sheet_rel,
                "imageAbs": os.path.join(views_dir, sheet_rel.replace("/", os.sep)),
                "views": views_rel, "sha256": _sha256_file(os.path.join(views_dir, sheet_rel)),
                "modelPath": _rel(old_model if side_name == "old" else new_model),
                "revision": old_rev if side_name == "old" else new_rev,
                "runId": delivered.run_id,
                "solutionPath": _rel(delivered.solution_path),
                "sameRun": entry.get("sameRun"),
                "voxels": entry.get("voxels"), "parts": entry.get("parts"),
            }
        if not ok:
            continue
        case_spec = find_m_case(case) or {}
        pair = {
            "pairId": pair_id, "case": case, "mode": mode, "tier": row["tier"],
            "group": row["group"], "requirement": case_spec.get("desc") or "",
            "left": rendered["left"], "right": rendered["right"],
            "leftSide": sides["left"], "rightSide": sides["right"],
            "seedRule": f"sha256({seed}|{case}|{mode}) 最低位：0→old 在左，1→new 在左",
        }
        pairs.append(pair)
        if progress:
            progress(f"匿名对照图 {pair_id} {case}:{mode} 完成")
    if os.path.isdir(work_root):
        shutil.rmtree(work_root)
    manifest = {
        "schemaVersion": VIEWS_SCHEMA,
        "generatedAt": _now_iso(),
        "oldRound": _rel(old_round), "newRound": _rel(new_round),
        "seed": seed,
        "mappingRule": "左右按 sha256(seed|case|mode) 最低位随机：0→old 在左、1→new 在左；同种子可复现",
        "anonymity": "评审材料隐藏版本、模式、评分与原始文件名；匿名图名 pair-NNN-L/R.png；"
                     "左右映射仅保存在本 manifest（勿发给评审人）",
        "eligiblePairs": len(eligible), "selectedPairs": len(candidates),
        "renderedPairs": len(pairs), "failed": failed, "skipped": skipped,
        "excludedOneSided": excluded_one_sided,
        "pairs": pairs,
        "paths": {"manifest": _rel(os.path.join(views_dir, "manifest.json")),
                  "anonDir": _rel(anon_dir),
                  "reviewSheet": _rel(os.path.join(review_dir, "review-sheet.json")),
                  "reviewSheetMd": _rel(os.path.join(review_dir, "review-sheet.md")),
                  "reviewTemplate": _rel(os.path.join(review_dir, "review-template.json"))},
        "versionRule": "每侧按 run 记录严格关联交付版本：只认 ok 为真且 artifacts 同时含 "
                       "model_rNNN/solution_rNNN 的 run，并强制 model 与 solution 同 run；"
                       "关联不上单列 failed/skipped 并写明原因，绝不渲染串版本图",
        "note": "仅两侧都交付的同题进入匿名对照；单侧交付单列于可靠性指标，不作为视觉胜场。",
    }
    _write_json(os.path.join(views_dir, "manifest.json"), manifest)
    review_pairs = [{"pairId": pair["pairId"], "requirement": pair["requirement"],
                     "leftImage": "../" + pair["left"]["image"],
                     "rightImage": "../" + pair["right"]["image"]} for pair in pairs]
    review_sheet = {
        "schemaVersion": "shape-accept-review-sheet/1",
        "generatedAt": manifest["generatedAt"],
        "instructions": "逐对查看需求原文与左右匿名成品多视图，独立记录：左更符合 / 右更符合 / 持平，"
                        "并写下可见理由（主体轮廓、部件数量、比例、负空间、配色）。"
                        "请勿查看 views/manifest.json；它包含左右与版本的映射。",
        "pairs": review_pairs,
        "resultFormat": {"reviews": [{"pairId": "P01", "winner": "left|right|tie", "reason": "可见理由"}]},
    }
    _write_json(os.path.join(review_dir, "review-sheet.json"), review_sheet)
    _write_json(os.path.join(review_dir, "review-template.json"), {
        "schemaVersion": "shape-accept-review/1",
        "reviews": [{"pairId": pair["pairId"], "winner": None, "reason": ""} for pair in pairs],
    })
    md_lines = [
        "# 匿名成品对照图评审表", "",
        f"> 生成时间：{manifest['generatedAt']}；共 {len(pairs)} 对（仅两侧都交付的同题）。",
        "> 左右顺序已随机打乱；本表不显示版本、模式、评分与原始文件名。"
        "请只使用 `review/` 与本表引用的匿名图片，勿查看 `views/manifest.json`。", "",
        "## 评审方法", "",
        "逐对查看原需求与左右两张多视图（正/侧/顶/等轴），记录「左更符合 / 右更符合 / 持平」"
        "及可见理由；重点看主体轮廓、部件数量、比例、负空间与配色。", "",
        "## 对照清单", "",
        "| 编号 | 原需求 | 左图 | 右图 |", "|---|---|---|---|",
    ]
    for item in review_pairs:
        req_text = str(item["requirement"]).replace("|", "｜").replace("\n", " ")
        md_lines.append(f"| {item['pairId']} | {req_text} | [左图]({item['leftImage']}) | "
                        f"[右图]({item['rightImage']}) |")
    md_lines += ["", "## 填写方式", "",
                 "复制 `review-template.json` 填写后另存（如 `product-review.json`），"
                 "交给验收工具负责人汇总（工具会按内部映射把左右还原为新旧两版）；"
                 "或直接在 Markdown 中逐对记录。", ""]
    _write_text(os.path.join(review_dir, "review-sheet.md"), "\n".join(md_lines))
    return manifest


def _views_summary_from_manifest(manifest, requested, seed):
    """从 manifest 提取 acceptance.json 所需的匿名映射摘要（可复现）。"""
    pairs = manifest.get("pairs") or []
    mapping = []
    for pair in pairs:
        mapping.append({
            "pairId": pair.get("pairId"), "case": pair.get("case"), "mode": pair.get("mode"),
            "left": (pair.get("left") or {}).get("side"),
            "right": (pair.get("right") or {}).get("side"),
            "leftImage": (pair.get("left") or {}).get("image"),
            "rightImage": (pair.get("right") or {}).get("image"),
            "leftSha256": (pair.get("left") or {}).get("sha256"),
            "rightSha256": (pair.get("right") or {}).get("sha256"),
        })
    paths = manifest.get("paths") or {}
    return {
        "requested": requested, "generated": True,
        "seed": manifest.get("seed", seed), "mappingRule": manifest.get("mappingRule"),
        "manifestPath": paths.get("manifest") or _rel(os.path.join(DEFAULT_OUT_DIR, "views", "manifest.json")),
        "reviewSheet": paths.get("reviewSheet"), "reviewSheetMd": paths.get("reviewSheetMd"),
        "reviewTemplate": paths.get("reviewTemplate"),
        "eligiblePairs": manifest.get("eligiblePairs"), "renderedPairs": manifest.get("renderedPairs"),
        "renderFailed": manifest.get("failed") or [], "excludedOneSided": manifest.get("excludedOneSided") or [],
        "selectedPairs": manifest.get("selectedPairs"),
        "mapping": mapping,
        "mappingNote": "mapping 记录每对匿名左右分别对应 old/new 的映射与图片哈希；仅保存于验收 JSON/manifest，"
                       "审阅人材料中不含映射。",
        "anonymity": manifest.get("anonymity"),
    }


def _empty_views_info(seed, requested=False, note=None):
    """未生成对照图时的 views 摘要（保留种子与说明，明确未完成）。"""
    return {"requested": requested, "generated": False, "seed": seed, "mappingRule": None,
            "manifestPath": None, "reviewSheet": None, "reviewSheetMd": None, "reviewTemplate": None,
            "eligiblePairs": None, "renderedPairs": 0, "renderFailed": [], "excludedOneSided": [],
            "mapping": [], "mappingNote": note or "本次未生成匿名对照图；使用 --views 生成。",
            "anonymity": None}


def _load_views_manifest(out_dir):
    """读取已有匿名对照图 manifest；不存在返回 None。"""
    return _load_json(os.path.join(out_dir, "views", "manifest.json"))


def summarize_product_acceptance(rows, review_path, manifest, out_dir, views_info):
    """产品验收：匿名多视图人工逐对评审；未完成/不完整一律标待验收，不用机器分代替。"""
    eligible_rows = [row for row in rows
                     if row["old"]["delivered"] and row["new"]["delivered"]]
    eligible_keys = [row["key"] for row in eligible_rows]
    regression_final = [row["key"] for row in rows if row["finalWork"]["category"] == "regressed"]
    regression_req = [row["key"] for row in rows if row["requirement"]["category"] == "regressed"]
    regression_cases = sorted(set(regression_final) | set(regression_req))
    reviewable_regressions = [key for key in regression_cases if key in eligible_keys]
    nonreviewable_regressions = [key for key in regression_cases if key not in eligible_keys]
    firstdraw_regressions = [row["key"] for row in rows if row["firstDraw"]["category"] == "regressed"]
    pair_by_id, pair_by_key = {}, {}
    if isinstance(manifest, dict):
        for pair in manifest.get("pairs") or []:
            pair_by_id[pair.get("pairId")] = pair
            pair_by_key[_key(pair.get("case"), pair.get("mode"))] = pair
    covered_keys = set(pair_by_key)
    missing_view_keys = [key for key in eligible_keys if key not in covered_keys]
    views_available = bool(manifest and not missing_view_keys and eligible_keys)
    base = {
        "eligiblePairs": len(eligible_keys), "eligibleKeys": eligible_keys,
        "viewsAvailable": views_available, "missingViewKeys": missing_view_keys,
        "oneSidedExcluded": [row["key"] for row in rows if row["oneSided"]],
        "finalWorkRegressions": regression_final, "requirementRegressions": regression_req,
        "regressionCases": regression_cases, "firstDrawRegressions": firstdraw_regressions,
        "reviewableRegressionCases": reviewable_regressions,
        "nonReviewableRegressionCases": nonreviewable_regressions,
        "reviewPath": _rel(_abs(review_path)) if review_path else None,
        "viewsSeed": views_info.get("seed"),
        "note": "仅两侧都交付的同题进入匿名对照；单侧交付单列，不作为视觉胜场。"
                "产品验收须由验收人逐对查看匿名多视图，不能用机器评分代替。",
    }
    if not review_path:
        base.update({"status": "待验收", "pass": None, "reviews": [], "invalidReviews": [],
                     "wins": None, "losses": None, "ties": None,
                     "complexWinCases": [], "missingPairs": eligible_keys,
                     "reviewedRegressionCases": [], "unreviewedRegressionCases": reviewable_regressions,
                     "conditions": {}, "reason": "未提供人工逐对评审文件；产品验收未完成，不得用机器分代替"})
        return base
    review_abs = _abs(review_path)
    data = _load_json(review_abs)
    if data is None:
        base.update({"status": "待验收", "pass": None, "reviews": [], "invalidReviews": [],
                     "wins": None, "losses": None, "ties": None,
                     "complexWinCases": [], "missingPairs": eligible_keys,
                     "reviewedRegressionCases": [], "unreviewedRegressionCases": reviewable_regressions,
                     "conditions": {}, "reason": f"评审文件不可读：{_rel(review_abs)}"})
        return base
    raw_entries = data.get("reviews") if isinstance(data, dict) else None
    if raw_entries is None and isinstance(data, dict):
        raw_entries = data.get("tasks")
    if raw_entries is None and isinstance(data, list):
        raw_entries = data
    raw_entries = [item for item in (raw_entries or []) if isinstance(item, dict)]
    reviews, invalid = [], []
    seen_keys = set()
    for idx, item in enumerate(raw_entries, 1):
        pair_id = item.get("pairId") or item.get("pair")
        case = str(item.get("case") or "").strip().upper()
        mode = str(item.get("mode") or "").strip().lower()
        pair = pair_by_id.get(pair_id) if pair_id else None
        if pair is None and case and mode:
            pair = pair_by_key.get(_key(case, mode))
        key = _key(pair.get("case"), pair.get("mode")) if pair else (_key(case, mode) if case and mode else None)
        winner_raw = _first(item.get("winner"), item.get("result"), item.get("verdict"))
        reason = str(_first(item.get("reason"), item.get("reasons"), item.get("note")) or "").strip()
        winner = _normalize_winner(winner_raw)
        entry = {"index": idx, "pairId": pair_id, "key": key, "winnerRaw": winner_raw,
                 "winnerResolved": None, "reason": reason, "valid": False, "note": ""}
        if pair_id and pair is None:
            entry["note"] = f"未知 pairId：{pair_id}"
            invalid.append(entry)
            continue
        if key is None:
            entry["note"] = "缺少 pairId 或 case/mode"
            invalid.append(entry)
            continue
        if key not in eligible_keys:
            entry["note"] = "该题非双侧交付，不计入视觉胜场（单侧交付已单列）"
            invalid.append(entry)
            continue
        if key in seen_keys:
            entry["note"] = "重复评审同一题对，仅保留首条"
            invalid.append(entry)
            continue
        if winner is None:
            entry["note"] = f"评审结果非法：{winner_raw!r}"
            invalid.append(entry)
            continue
        if not reason:
            entry["note"] = "缺少可见理由"
            invalid.append(entry)
            continue
        if winner in ("left", "right"):
            if pair is None:
                entry["note"] = "缺少匿名左右映射，无法解析 left/right"
                invalid.append(entry)
                continue
            side = (pair.get("left") or {}).get("side") if winner == "left" \
                else (pair.get("right") or {}).get("side")
            resolved = "new" if side == "new" else "old"
            entry["winnerResolved"] = resolved
        elif winner == "tie":
            entry["winnerResolved"] = "tie"
        else:
            entry["winnerResolved"] = winner
            entry["note"] = "评审直接给出 new/old（未经匿名左右映射，未盲）"
        entry["valid"] = True
        seen_keys.add(key)
        entry["pairId"] = pair.get("pairId") if pair else pair_id
        reviews.append(entry)
    reviewed_by_key = {entry["key"]: entry for entry in reviews}
    wins = [entry["key"] for entry in reviews if entry["winnerResolved"] == "new"]
    losses = [entry["key"] for entry in reviews if entry["winnerResolved"] == "old"]
    ties = [entry["key"] for entry in reviews if entry["winnerResolved"] == "tie"]
    tier_by_key = {row["key"]: row["tier"] for row in rows}
    complex_wins = sorted({_split_key(key)[0] for key in wins if tier_by_key.get(key) == "复杂"})
    missing_pairs = [key for key in eligible_keys if key not in reviewed_by_key]
    reviewed_reg = [key for key in reviewable_regressions if key in reviewed_by_key]
    unreviewed_reg = [key for key in reviewable_regressions if key not in reviewed_by_key]
    conditions = {
        "viewsAvailable": {"value": views_available, "pass": views_available},
        "allEligibleReviewed": {"value": len(reviewed_by_key), "denominator": len(eligible_keys),
                                "missing": missing_pairs, "pass": not missing_pairs},
        "winsMoreThanLosses": {"wins": len(wins), "losses": len(losses),
                               "pass": len(wins) > len(losses)},
        "complexWinCoverageAtLeast3": {"value": len(complex_wins), "cases": complex_wins,
                                       "threshold": 3, "pass": len(complex_wins) >= 3},
        "allRegressionsReviewed": {"cases": reviewable_regressions,
                                   "nonReviewable": nonreviewable_regressions,
                                   "reviewed": reviewed_reg, "unreviewed": unreviewed_reg,
                                   "pass": not unreviewed_reg},
    }
    if not views_available:
        passed, status = None, "待验收（匿名对照图未覆盖全部双侧交付题）"
    elif missing_pairs or invalid:
        passed, status = None, "待验收（人工评审不完整）"
    else:
        passed = all(item["pass"] for item in conditions.values())
        status = "已通过" if passed else "未通过"
    base.update({
        "status": status, "pass": passed, "reviews": reviews, "invalidReviews": invalid,
        "wins": len(wins), "losses": len(losses), "ties": len(ties),
        "winKeys": wins, "lossKeys": losses, "tieKeys": ties,
        "complexWinCases": complex_wins,
        "missingPairs": missing_pairs,
        "reviewedRegressionCases": reviewed_reg,
        "unreviewedRegressionCases": unreviewed_reg,
        "nonReviewableRegressionCases": nonreviewable_regressions,
        "conditions": conditions,
        "reason": ("人工逐对评审完成" if passed else
                   ("未提供完整匿名对照图或评审；保持待验收" if passed is None else "产品验收未通过")),
    })
    return base


def summarize_overall(first, final, reliability, time_cost, product):
    """总体门槛判定：机器项 + 产品验收；产品未完成时绝不给出“达到门槛/可上线”。"""
    machine = {
        "firstDraw": first["pass"], "finalWork": final["pass"],
        "deliveryReliability": reliability["pass"], "timeCost": time_cost["pass"],
    }
    failed = [name for name, value in machine.items() if value is False]
    undetermined = [name for name, value in machine.items() if value is None]
    boundary = list(first.get("boundaryFlags") or []) + list(final.get("boundaryFlags") or []) \
        + list(time_cost.get("boundaryFlags") or [])
    if failed or product.get("pass") is False:
        status = "未达到门槛"
        passed = False
        reason = "未达标项：" + "、".join(failed + ([] if product.get("pass") is not False else ["产品验收"]))
    elif undetermined:
        status = "不可判定（机器项存在不可判定/证据缺口）"
        passed = None
        reason = "不可判定项：" + "、".join(undetermined)
    elif product.get("pass") is None:
        status = "机器项达到，产品验收待验收"
        passed = None
        reason = "机器门槛均达到；产品验收未完成，不能仅凭机器分上线"
    else:
        status = "达到门槛"
        passed = True
        reason = "机器门槛与产品验收均通过"
    if boundary:
        reason += "；存在恰好达到门槛/零差值边界，按 §5.2 先对受影响难度分组做双侧配对复核"
    return {
        "status": status, "pass": passed, "reason": reason,
        "machine": machine, "failedItems": failed, "undeterminedItems": undetermined,
        "productAcceptance": product.get("status"),
        "boundaryFlags": boundary, "reviewRequired": bool(boundary),
        "note": "产品验收未完成时标「待验收」，不得用机器分代替或伪造；"
                "结论为“达到门槛”才可进入默认启用评审。",
    }


# ================================================================ 验收报告组装
def _evidence_gaps(report):
    """汇总证据缺口（首次画稿取证、任务缺失、费用/耗时、产品验收、测量重放）。"""
    gaps = []
    first = report.get("firstDraw") or {}
    floor = first.get("evidence") or {}
    if not floor.get("complete"):
        gaps.append("首次画稿真实取证不完整：旧版 recorded "
                    f"{(floor.get('old') or {}).get('recorded', 0)}/{floor.get('expected')}，"
                    f"新版 recorded {(floor.get('new') or {}).get('recorded', 0)}/{floor.get('expected')}；"
                    f"旧版推断 {(floor.get('old') or {}).get('inferred', 0)} 题、新版推断 "
                    f"{(floor.get('new') or {}).get('inferred', 0)} 题（推断不计真实取证）")
        for side, label in (("old", "旧版"), ("new", "新版")):
            side_info = floor.get(side) or {}
            if side_info.get("modelMissing"):
                gaps.append(f"{label}首次画稿缺模型 {side_info['modelMissing']} 题："
                            + "、".join(side_info.get("modelMissingKeys") or []))
            if side_info.get("missingKeys"):
                gaps.append(f"{label}首次画稿缺证据（source=missing）{len(side_info['missingKeys'])} 题："
                            + "、".join(side_info["missingKeys"]))
    completeness = report.get("completeness") or {}
    for side, label in (("old", "旧版"), ("new", "新版")):
        missing = (completeness.get(side) or {}).get("missing") or []
        if missing:
            gaps.append(f"{label}缺少任务记录 {len(missing)} 题：{'、'.join(missing)}")
    time_cost = report.get("timeCost") or {}
    for mode in MODES:
        block = (time_cost.get("modes") or {}).get(mode) or {}
        if block.get("p50Pass") is None:
            gaps.append(f"{mode} 模式 P50 耗时不可判定（任务耗时缺失或未完整发起）")
        if block.get("costPass") is None:
            gaps.append(f"{mode} 模式总费用不可判定（费用未知/不完整，不按 0 比较）")
    product = report.get("productAcceptance") or {}
    if product.get("pass") is None:
        gaps.append(f"产品验收：{product.get('status')}（{product.get('reason')}）")
    views = report.get("views") or {}
    if not views.get("generated"):
        gaps.append("本次未生成匿名成品对照图（可用 --views 生成；产品验收需人工逐对查看）")
    replay = ((report.get("measurement") or {}).get("replay") or {})
    if replay.get("warnings"):
        gaps.extend(replay["warnings"])
    return gaps


def build_acceptance_report(args, old_bundle, new_bundle, old_index, new_index, expected,
                            specs, rows, measurement, views_info, product, out_dir,
                            old_missing, new_missing):
    """汇总全部指标与门槛判定，返回 acceptance.json 结构。"""
    first = summarize_first_draw(rows, args.min_firstdraw_gain, args.min_complex_gain)
    final = summarize_final_works(rows, args.min_final_gain)
    reliability = summarize_reliability(rows, measurement)
    time_cost = summarize_time_cost(rows, args.max_p50_ratio, args.max_cost_ratio)
    overall = summarize_overall(first, final, reliability, time_cost, product)
    replay = measurement["replay"]
    same_round = (os.path.normcase(os.path.abspath(old_bundle["roundDir"]))
                  == os.path.normcase(os.path.abspath(new_bundle["roundDir"])))
    report = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": _now_iso(),
        "mode": "acceptance",
        "sameRound": same_round,
        "old": {
            "roundDir": _rel(old_bundle["roundDir"]), "label": old_bundle["report"].get("label"),
            "evalSource": old_bundle["source"], "evalPath": old_bundle["evalPath"],
            "outputEval": old_bundle.get("outputEval"),
            "assertionVersions": old_bundle["report"].get("assertionVersions"),
            "warnings": old_bundle["warnings"],
            "completeness": {"expected": len(expected),
                             "present": len(expected) - len(old_missing),
                             "missing": old_missing},
        },
        "new": {
            "roundDir": _rel(new_bundle["roundDir"]), "label": new_bundle["report"].get("label"),
            "evalSource": new_bundle["source"], "evalPath": new_bundle["evalPath"],
            "outputEval": new_bundle.get("outputEval"),
            "assertionVersions": new_bundle["report"].get("assertionVersions"),
            "warnings": new_bundle["warnings"],
            "completeness": {"expected": len(expected),
                             "present": len(expected) - len(new_missing),
                             "missing": new_missing},
        },
        "assertion": {
            "currentVersions": _current_versions(),
            "note": "两轮均按当前冻结断言（含测量修正）复算；缓存评估断言版本不符时自动重算",
        },
        "policy": {
            "denominator": "全部期望发起任务（默认 M01–M20 × fast/fidelity = 40/版）；缺失/未交付保留在分母",
            "firstDraw": "原任务首次 draw 输出；通过=有效输出 ∧ 原门禁通过 ∧ 部位+几何特征全部通过（不判目标块数）；"
                         "必须两侧均为真实 firstDraw 取证，推断/缺失不计通过且门槛不可判定",
            "finalWork": "成功交付 ∧ 数字可拼装 ∧ 部位+几何特征（不含目标块数）",
            "requirement": "原 requirement_tier 全通过（含目标块数）",
            "measurementFlips": "单列因测量修正翻转的题；从产品净增中剔除（保守口径），同时披露 raw 净增",
            "productAcceptance": "人工逐对查看匿名多视图；未完成/不完整标「待验收」，不用机器分代替",
            "views": "仅双侧交付同题；隐藏版本/模式/评分/原文件名；左右按种子随机并记录映射",
        },
        "thresholds": {
            "firstDraw": {"total": args.min_firstdraw_gain, "complex": args.min_complex_gain,
                          "fastMin": 0, "fidelityMin": 0},
            "finalWork": {"total": args.min_final_gain},
            "requirement": {"nonDecrease": 0},
            "time": {"p50Ratio": args.max_p50_ratio},
            "cost": {"costRatio": args.max_cost_ratio},
        },
        "completeness": {"expected": len(expected), "expectedKeys": [_key(c, m) for c, m in expected],
                         "old": {"missing": old_missing}, "new": {"missing": new_missing},
                         "complete": not old_missing and not new_missing},
        "firstDraw": first,
        "finalWorks": final,
        "groupStats": build_group_stats(rows),
        "deliveryReliability": reliability,
        "timeCost": time_cost,
        "measurement": {
            "replay": {k: replay.get(k) for k in
                       ("path", "available", "valid", "schemaVersion", "generatedAt",
                        "beforeAssertionVersion", "afterAssertionVersion", "versionMatchesCurrent",
                        "summary", "affectedKeys", "warnings")},
            "recordedChanges": measurement["recordedChanges"],
            "affectedKeys": measurement["affectedKeys"],
            "note": "测量修正翻转单列；命中受影响题的新通过/退化不计入产品净增（保守口径）。"
                    "若新旧两轮均已在当前冻结断言下运行，测量修正已同时计入两轮；本工具仍按重放受影响题"
                    "保守剔除，raw 与产品净增并列披露，便于与历史旧断言基线区分。",
        },
        "views": views_info,
        "productAcceptance": product,
        "overall": overall,
        "rows": rows,
        "limitations": [
            "单轮、每版每例 1 次；不宣称统计显著。",
            "数字校验通过不等于实物拼装验证。",
            "首次画稿推断（旧记录无 firstDraw 时）仅作诊断，不能作为正式取证或门槛依据。",
            "测量修正重放仅覆盖基线最终模型；首次画稿的测量影响按受影响题保守剔除。",
            "产品验收须由验收人完成匿名逐对评审；未完成时不得据此上线。",
        ],
    }
    report["evidenceGaps"] = _evidence_gaps(report)
    return report


# ================================================================ 验收报告渲染
def _md_table(headers, rows):
    """生成 Markdown 表；单元格中的竖线与换行做转义。"""
    def cell(value):
        return str(value if value is not None else "—").replace("|", "｜").replace("\n", " ")
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(cell(v) for v in row) + " |")
    return lines


def _first_draw_label(fd):
    """首次画稿单题展示：区分 recorded/inferred/missing 与失败原因。"""
    source = fd.get("source")
    status = fd.get("status")
    prefix = "" if source == "recorded" else ("推断" if source == "inferred" else "缺失")
    label = {"pass": "通过", "fail_gate": "未过(门禁)", "fail_feature": "未过(特征)",
             "missing_model": "缺模型", "missing_evidence": "缺证据"}.get(status, status or "未知")
    if source == "missing":
        return "缺失"
    return f"{prefix}{label}" if prefix else label


def _keys_text(keys):
    """键列表展示；空列表显示“—”。"""
    return "、".join(keys) if keys else "—"


def render_acceptance_md(report):
    """把 acceptance.json 渲染为可复核的 Markdown 报告。"""
    first, final = report["firstDraw"], report["finalWorks"]
    rel, tc, product, overall = report["deliveryReliability"], report["timeCost"], report["productAcceptance"], report["overall"]
    floor = first["evidence"]
    lines = [
        "# 同题验收报告（旧版 vs 候选版）",
        "",
        f"> 生成时间：{report['generatedAt']}；旧版：`{report['old']['roundDir']}`（{report['old']['label']}）；"
        f"新版：`{report['new']['roundDir']}`（{report['new']['label']}）。",
        f"> 断言版本：M={report['assertion']['currentVersions']['M']['id']}、"
        f"R={report['assertion']['currentVersions']['R']['id']}；"
        f"评估来源：旧版 {report['old']['evalSource']} / 新版 {report['new']['evalSource']}。",
        f"> 期望分母：{report['completeness']['expected']} 题（首次画稿净增≥{report['thresholds']['firstDraw']['total']}、"
        f"复杂≥{report['thresholds']['firstDraw']['complex']}；最终作品≥{report['thresholds']['finalWork']['total']}；口径见下）；"
        f"缺失：旧版 {len(report['completeness']['old']['missing'])}、新版 {len(report['completeness']['new']['missing'])}。",
        "",
        "## 一、结论与门槛判定",
        "",
        f"**总体结论：{overall['status']}**（{overall['reason']}）。",
        "",
        "> 产品验收状态：**" + str(product.get("status")) + "**。"
        "未提供人工逐对评审时不得用机器分代替；机器项全部通过但产品待验收时亦不得据此上线。",
        "",
    ]
    if report.get("sameRound"):
        lines += ["> **注意：旧版与新版为同一轮次**（自检/非产品对照）；以下净增与门槛仅用于验证工具，"
                  "不构成旧版 vs 候选版的验收结论。", ""]
    flags = overall.get("boundaryFlags") or []
    if flags:
        lines += ["**边界与复核提醒（§5.2）：**", ""] + [f"- {flag}" for flag in flags] + [""]
    first_evi = ("旧版真实取证 {}/{}、新版 {}/{}；推断旧 {} / 新 {}".format(
        floor["old"]["recorded"], floor["expected"], floor["new"]["recorded"], floor["expected"],
        floor["old"]["inferred"], floor["new"]["inferred"]))
    final_threshold_note = f"≥{final['thresholds']['finalWork']}/{final['finalWork']['total']}"
    req_threshold_note = "不下降"
    first_threshold_note = (f"总净增≥{first['thresholds']['total']}/{first['overall']['total']} 且复杂"
                            f"≥{first['thresholds']['complex']}/{first['complex']['total']} "
                            "且 fast/fidelity 各自不下降")
    rows = [
        ["首次画稿", f"{first['overall']['oldPass']}/{first['overall']['total']}",
         f"{first['overall']['newPass']}/{first['overall']['total']}",
         f"{first['overall']['rawNetGain']:+d} / {first['overall']['productNetGain']:+d}",
         first_threshold_note, first["status"],
         "复杂净增 产品 " + f"{first['complex']['productNetGain']:+d}" + "（raw "
         f"{first['complex']['rawNetGain']:+d}）；fast 产品 {first['fast']['productNetGain']:+d}，"
         f"fidelity 产品 {first['fidelity']['productNetGain']:+d}；" + first_evi],
        ["最终作品", f"{final['finalWork']['oldPass']}/{final['finalWork']['total']}",
         f"{final['finalWork']['newPass']}/{final['finalWork']['total']}",
         f"{final['finalWork']['rawNetGain']:+d} / {final['finalWork']['productNetGain']:+d}",
         final_threshold_note, final["status"], final["definition"]],
        ["完整需求", f"{final['requirement']['oldPass']}/{final['requirement']['total']}",
         f"{final['requirement']['newPass']}/{final['requirement']['total']}",
         f"{final['requirement']['rawNetGain']:+d} / {final['requirement']['productNetGain']:+d}",
         req_threshold_note, _pass_label(final["conditions"]["requirementNonDecrease"]["pass"]),
         "requirement_tier 含目标块数"],
        ["交付可靠性", f"交付 {rel['delivered']['old']}、数字 {rel['digital']['old']}",
         f"交付 {rel['delivered']['new']}、数字 {rel['digital']['new']}",
         f"交付 {rel['delivered']['new'] - rel['delivered']['old']:+d}、数字 "
         f"{rel['digital']['new'] - rel['digital']['old']:+d}", "交付数/数字可拼装数不下降且无新增异常",
         rel["status"], f"新增完整性失败 {len(rel['newlyAddedIntegrityFailures'])}；"
         f"新增异常 {len(rel['newOnlyAnomalies'])}；单侧交付 {rel['oneSidedCount']}"],
    ]
    for mode in MODES:
        block = tc["modes"][mode]
        rows.append([
            f"时间与费用（{mode}）", f"P50 {_fmt(block['times']['old'].get('p50'), 2)}s；费用 "
                                     f"{_fmt(block['cost']['oldTotal'], 4)}",
            f"P50 {_fmt(block['times']['new'].get('p50'), 2)}s；费用 "
            f"{_fmt(block['cost']['newTotal'], 4)}",
            f"P50 {_fmt(block['times']['p50Ratio'], 3)}×；费用 {_fmt(block['cost']['ratio'], 3)}×",
            f"P50≤{tc['thresholds']['p50Ratio']:.2f}× 且费用≤{tc['thresholds']['costRatio']:.2f}×",
            _pass_label(block["pass"]),
            f"P90 {_fmt(block['times']['old'].get('p90'), 2)}→{_fmt(block['times']['new'].get('p90'), 2)}s",
        ])
    rows.append([
        "产品验收（人工）", f"双侧交付 {product['eligiblePairs']} 对", f"已评 {len(product.get('reviews') or [])} 对",
        f"胜 {product.get('wins')} / 负 {product.get('losses')} / 平 {product.get('ties')}",
        "胜场多于负场、覆盖≥3 个复杂题、退化逐项复核", str(product.get("status")),
        "匿名逐对；未完成标待验收",
    ])
    lines += _md_table(["验收项", "旧版", "新版", "净增 / 比值（raw / 产品）", "门槛", "判定", "说明"], rows)
    lines += ["", f"> raw = 未剔除测量修正；产品 = 剔除测量修正翻转后的净增。产品验收：{product.get('reason')}。", ""]

    # 二、首次画稿
    lines += ["## 二、首次画稿", "",
              "口径：原任务首次尝试的第一次 draw 输出（任何反馈/重画/修订/保底之前）；"
              "通过=有效输出 ∧ 原门禁通过 ∧ 部位+几何特征全部通过（不判目标块数）。"
              "旧记录无 `firstDraw` 时仅按 `drawAttempts[0]`+r001 推断，逐题标注 inferred；推断不计真实取证。", ""]
    evi_rows = [
        ["期望任务", floor["expected"], floor["expected"], "-"],
        ["真实 firstDraw 取证（recorded）", floor["old"]["recorded"], floor["new"]["recorded"],
         f"{floor['old']['recorded'] - floor['new']['recorded']:+d}"],
        ["推断（inferred）", floor["old"]["inferred"], floor["new"]["inferred"],
         f"{floor['old']['inferred'] - floor['new']['inferred']:+d}"],
        ["缺证据（missing）", floor["old"]["missing"], floor["new"]["missing"],
         f"{floor['old']['missing'] - floor['new']['missing']:+d}"],
        ["可认证（certified）", floor["old"]["certified"], floor["new"]["certified"],
         f"{floor['old']['certified'] - floor['new']['certified']:+d}"],
        ["首尝试门禁未过（推断）", floor["old"]["inferredGateFail"], floor["new"]["inferredGateFail"],
         f"{floor['old']['inferredGateFail'] - floor['new']['inferredGateFail']:+d}"],
        ["通过门禁但缺首稿模型", floor["old"]["modelMissing"], floor["new"]["modelMissing"],
         f"{floor['old']['modelMissing'] - floor['new']['modelMissing']:+d}"],
    ]
    lines += _md_table(["取证项", "旧版", "新版", "差（旧-新）"], evi_rows)
    lines += ["", "**净增与门槛：**", ""]
    first_rows = []
    for label, summary in (("全部", first["overall"]), ("复杂题", first["complex"]),
                           ("简单题", first["simple"]), ("fast", first["fast"]),
                           ("fidelity", first["fidelity"])):
        threshold_text = {"全部": f"≥{first['thresholds']['total']}",
                          "复杂题": f"≥{first['thresholds']['complex']}",
                          "简单题": "参考", "fast": "不下降", "fidelity": "不下降"}.get(label, "—")
        cond_key = {"全部": "totalGainAtLeast", "复杂题": "complexGainAtLeast",
                    "fast": "fastNonDecrease", "fidelity": "fidelityNonDecrease"}.get(label)
        cond = first["conditions"].get(cond_key) if cond_key else None
        judge = _pass_label(cond["pass"] if cond else None) if floor["complete"] else "不可判定"
        first_rows.append([label, summary["total"], summary["oldPass"], summary["newPass"],
                           f"{summary['rawNetGain']:+d}", f"{summary['productNetGain']:+d}",
                           len(summary["measurementFlipGains"]), threshold_text,
                           judge])
    lines += _md_table(["分组", "任务", "旧通过", "新通过", "raw 净增", "产品净增", "测量剔除", "门槛", "判定"], first_rows)
    if not floor["complete"]:
        lines += ["", "> **首次画稿门槛不可判定**：" + first["status"] + "。"
                  "旧版如不具备 firstDraw 取证能力，须先给新旧版本加入相同只读记录能力再比较；"
                  "本次推断值仅用于自检与证据缺口定位，不作为达标依据。"]
        if floor["old"].get("modelMissingKeys"):
            lines += ["", "- 旧版首尝试未过门禁、缺首稿模型（不可复算特征）："
                      + "、".join(floor["old"]["modelMissingKeys"])]
        if floor["new"].get("modelMissingKeys"):
            lines += ["- 新版首尝试未过门禁、缺首稿模型："
                      + "、".join(floor["new"]["modelMissingKeys"])]
    lines += ["", "**首次画稿四类（按题号:模式）：**", ""]
    for category in ("new_pass", "regressed", "both_pass", "both_fail", "missing"):
        lines.append(f"- {CATEGORY_LABEL[category]}（{len(first['categories'][category])}）："
                     + _keys_text(first["categories"][category]))
    lines += [""]

    # 三、最终作品与完整需求
    counts = final["counts"]
    lines += ["## 三、最终作品与完整需求", "",
              f"口径：{final['definition']}。完整需求=原 `requirement_tier` 全通过（含目标块数）。", ""]
    lines += _md_table(["指标", "旧版", "新版", "差（新-旧）"], [
        ["成功交付", counts["deliveredOld"], counts["deliveredNew"], f"{counts['deliveredNew'] - counts['deliveredOld']:+d}"],
        ["数字可拼装性", counts["digitalOld"], counts["digitalNew"], f"{counts['digitalNew'] - counts['digitalOld']:+d}"],
        ["仅部位+几何特征", counts["partsGeometryOld"], counts["partsGeometryNew"],
         f"{counts['partsGeometryNew'] - counts['partsGeometryOld']:+d}"],
        ["最终作品（数字∧部位+几何）", final["finalWork"]["oldPass"], final["finalWork"]["newPass"],
         f"{final['finalWork']['productNetGain']:+d}（产品）/ {final['finalWork']['rawNetGain']:+d}（raw）"],
        ["完整需求（含块数）", final["requirement"]["oldPass"], final["requirement"]["newPass"],
         f"{final['requirement']['productNetGain']:+d}（产品）/ {final['requirement']['rawNetGain']:+d}（raw）"],
    ])
    old_parts_not_digital = [row["key"] for row in report["rows"]
                             if row["old"]["partsGeometry"] is True and not row["old"]["digital"]]
    new_parts_not_digital = [row["key"] for row in report["rows"]
                             if row["new"]["partsGeometry"] is True and not row["new"]["digital"]]
    lines += ["", f"- 旧版「部位+几何通过但数字可拼装未过」（不计入最终作品）：{_keys_text(old_parts_not_digital)}；"
              f"新版：{_keys_text(new_parts_not_digital)}。",
              "- 完整需求与最终作品判定均使用剔除测量修正翻转后的产品净增；raw 净增一并披露。", ""]
    group_rows = []
    for item in report.get("groupStats") or []:
        group_rows.append([
            item["group"], item["mode"], item["total"],
            f"{item['firstDraw']['oldPass']}→{item['firstDraw']['newPass']}"
            f"（{item['firstDraw']['productNetGain']:+d}）",
            f"{item['finalWork']['oldPass']}→{item['finalWork']['newPass']}"
            f"（{item['finalWork']['productNetGain']:+d}）",
            f"{item['requirement']['oldPass']}→{item['requirement']['newPass']}"
            f"（{item['requirement']['productNetGain']:+d}）",
            f"{item['delivered']['old']}→{item['delivered']['new']}",
            f"{item['digital']['old']}→{item['digital']['new']}",
            f"{item['partsGeometry']['old']}→{item['partsGeometry']['new']}",
            f"{_fmt(item['endToEnd']['old'].get('p50'), 2)}→{_fmt(item['endToEnd']['new'].get('p50'), 2)}",
            f"{_fmt(item['cost']['oldTotal'], 4)}→{_fmt(item['cost']['newTotal'], 4)}",
        ])
    if group_rows:
        lines += ["**分组统计（简单/复杂 × fast/fidelity；通过数 旧→新（产品净增））：**", ""]
        lines += _md_table(["分组", "模式", "任务", "首次画稿", "最终作品", "完整需求", "交付",
                            "数字可拼装", "仅部位+几何", "P50旧→新(s)", "费用旧→新"], group_rows)
        lines += [""]
    lines += ["**最终作品四类：**", ""]
    for category in ("new_pass", "regressed", "both_pass", "both_fail", "missing"):
        lines.append(f"- {CATEGORY_LABEL[category]}（{len(final['categories']['finalWork'][category])}）："
                     + _keys_text(final["categories"]["finalWork"][category]))
    lines += ["", "**完整需求四类：**", ""]
    for category in ("new_pass", "regressed", "both_pass", "both_fail", "missing"):
        lines.append(f"- {CATEGORY_LABEL[category]}（{len(final['categories']['requirement'][category])}）："
                     + _keys_text(final["categories"]["requirement"][category]))
    lines += [""]

    # 四、逐题总表
    lines += ["## 四、逐题验收总表", "",
              "四类：新通过=旧未过→新通过；退化=旧通过→新未过；均通过/均未通过。"
              "首稿栏位含推断标记；最终/需求栏位为当前断言复算原始判定（测量修正剔除仅作用于净增，单列见 §五）。", ""]
    detail_rows = []
    for row in report["rows"]:
        old_fd, new_fd = row["firstDrawOld"], row["firstDrawNew"]
        note_parts = []
        if row["oneSided"]:
            note_parts.append("单侧交付:" + row["oneSided"])
        if row["measurementAffected"]:
            note_parts.append("测量影响")
        if old_fd.get("failingChecks"):
            note_parts.append("旧首稿失败:" + "、".join(old_fd["failingChecks"][:3]))
        if new_fd.get("failingChecks"):
            note_parts.append("新首稿失败:" + "、".join(new_fd["failingChecks"][:3]))
        if not row["old"]["present"]:
            note_parts.append("旧版缺失")
        if not row["new"]["present"]:
            note_parts.append("新版缺失")
        detail_rows.append([
            row["case"], row["mode"], row["tier"],
            _first_draw_label(old_fd), _first_draw_label(new_fd),
            CATEGORY_LABEL[row["firstDraw"]["category"]],
            _fmt_bool(row["old"]["finalWork"]), _fmt_bool(row["new"]["finalWork"]),
            CATEGORY_LABEL[row["finalWork"]["category"]],
            _fmt_bool(row["old"]["requirementPass"]), _fmt_bool(row["new"]["requirementPass"]),
            CATEGORY_LABEL[row["requirement"]["category"]],
            row["oneSided"] or "—", "是" if row["measurementAffected"] else "—",
            "；".join(note_parts) or "—",
        ])
    lines += _md_table(["题号", "模式", "难度", "首稿旧", "首稿新", "首稿四类", "最终旧", "最终新",
                        "最终四类", "需求旧", "需求新", "需求四类", "单侧交付", "测量影响", "备注"],
                       detail_rows)
    lines += [""]

    # 五、测量修正翻转
    measurement = report["measurement"]
    replay = measurement["replay"]
    lines += ["## 五、测量修正翻转（单列，不计产品收益）", "",
              f"- 离线重放：`{replay.get('path') or '未提供'}`；可用={replay.get('available')}；"
              f"schema={replay.get('schemaVersion')}；修改前={replay.get('beforeAssertionVersion')}；"
              f"修改后={replay.get('afterAssertionVersion')}；与当前断言一致={replay.get('versionMatchesCurrent')}。"]
    if replay.get("summary"):
        lines.append(f"- 重放概览：{json.dumps(replay['summary'], ensure_ascii=False)}")
    if measurement.get("recordedChanges"):
        lines.append(f"- 记录断言 vs 当前断言复算差异：{len(measurement['recordedChanges'])} 条（含分检查项变化，见 acceptance.json）。")
    if not measurement["affectedKeys"]:
        lines.append("- 未检测到测量修正影响题（无重放文件且记录断言与当前复算一致）。")
    else:
        lines += ["", "| 题号:模式 | 首稿旧→新 | 最终旧→新 | 需求旧→新 | 四类（首稿/最终/需求） | 计入产品收益 | 原因 |",
                  "|---|---|---|---|---|---|---|"]
        for row in report["rows"]:
            if not row["measurementAffected"]:
                continue
            cat_text = "/".join(CATEGORY_LABEL[row[m]["category"]]
                                for m in ("firstDraw", "finalWork", "requirement"))
            excluded = any(row[m]["measurementExcluded"] for m in ("firstDraw", "finalWork", "requirement"))
            lines.append("| " + " | ".join([
                row["key"], _first_draw_label(row["firstDrawOld"]) + "→" + _first_draw_label(row["firstDrawNew"]),
                _fmt_bool(row["old"]["finalWork"]) + "→" + _fmt_bool(row["new"]["finalWork"]),
                _fmt_bool(row["old"]["requirementPass"]) + "→" + _fmt_bool(row["new"]["requirementPass"]),
                cat_text, "否（单列剔除）" if excluded else "不适用（未翻转，不涉及剔除）",
                "；".join(row["measurementReasons"][:2]) or "—",
            ]) + " |")
    lines += ["", "> 剔除规则：受测量修正影响题的新通过/退化不计入产品净增（raw 与产品净增并列披露）；"
              "首次画稿无独立记录断言可重放，按受影响题保守剔除并单列。若新旧两轮均已在当前冻结断言下运行，"
              "测量修正已同时计入两轮；仍按重放受影响题保守剔除，避免把历史旧断言基线的翻转误算为产品收益。", ""]

    # 六、单侧交付
    lines += ["## 六、单侧交付（单列，不计视觉胜场）", ""]
    if rel["oneSided"]:
        one_rows = [[item["key"], item["side"], _fmt_bool(item["oldDelivered"]), _fmt_bool(item["newDelivered"]),
                     item["oldOutcome"] or "—", item["newOutcome"] or "—",
                     (item["oldFailure"] or "—")[:80], (item["newFailure"] or "—")[:80]]
                    for item in rel["oneSided"]]
        lines += _md_table(["题号:模式", "单侧", "旧交付", "新交付", "旧结果", "新结果", "旧失败原因", "新失败原因"], one_rows)
        lines += ["", "> 单侧交付保留在可靠性指标与分母中；不进入匿名对照图/产品验收视觉胜场。", ""]
    else:
        lines += ["- 无单侧交付任务。", ""]

    # 七、交付可靠性
    lines += ["## 七、交付可靠性", ""]
    lines += _md_table(["核查项", "结果", "判定"], [
        ["成功交付数（旧→新）", f"{rel['delivered']['old']} → {rel['delivered']['new']}",
         _pass_label(rel["conditions"]["deliveredNotLower"]["pass"])],
        ["数字可拼装数（旧→新）", f"{rel['digital']['old']} → {rel['digital']['new']}",
         _pass_label(rel["conditions"]["digitalNotLower"]["pass"])],
        ["新增完整性失败（已交付但数字不通过）", _keys_text(rel["newlyAddedIntegrityFailures"]),
         _pass_label(rel["conditions"]["noNewIntegrityFailures"]["pass"])],
        ["新增异常（新版独有）", "；".join(f"{x['key']} {x['anomaly']}" for x in rel["newOnlyAnomalies"]) or "无",
         _pass_label(rel["conditions"]["noNewAnomalies"]["pass"])],
        ["新版断言重放不一致（非测量修正解释）", _keys_text(rel["unexplainedReplayMismatches"]),
         _pass_label(rel["conditions"]["noUnexplainedReplayMismatch"]["pass"])],
    ])
    if rel["newIntegrityFailures"]:
        lines += ["", f"- 新版已交付但数字可拼装未过：{_keys_text(rel['newIntegrityFailures'])}"
                  f"（旧版：{_keys_text(rel['oldIntegrityFailures'])}）。"]
    lines += ["", "> 数字校验通过不等于实物拼装验证；无新增校验绕过/版本错配/产物损坏仍需结合运行记录人工复核。", ""]

    # 八、时间与费用
    lines += ["## 八、时间、费用与请求", "",
              f"口径：两种模式分别比较端到端 P50 与总费用，均需 ≤ 旧版 {tc['thresholds']['p50Ratio']:.0%}；"
              "费用为服务端 list_cost 原值，未知不按 0 计；重试/保底计入。", ""]
    tc_rows = []
    for label, block in (("fast", tc["modes"]["fast"]), ("fidelity", tc["modes"]["fidelity"]),
                         ("全部", tc["overall"])):
        tc_rows.append([
            label, block["n"],
            _fmt(block["times"]["old"].get("p50"), 2), _fmt(block["times"]["new"].get("p50"), 2),
            _fmt(block["times"]["p50Ratio"], 3),
            _fmt(block["times"]["old"].get("p90"), 2), _fmt(block["times"]["new"].get("p90"), 2),
            _fmt(block["times"]["p90Ratio"], 3),
            _fmt(block["cost"]["oldTotal"], 4), _fmt(block["cost"]["newTotal"], 4),
            _fmt(block["cost"]["ratio"], 3),
            _pass_label(block["pass"]) if label != "全部" else _pass_label(block["pass"]),
        ])
    lines += _md_table(["模式", "任务", "P50旧(s)", "P50新(s)", "P50比", "P90旧(s)", "P90新(s)", "P90比",
                        "费用旧", "费用新", "费用比", "判定"], tc_rows)
    req_rows = []
    for label, block in (("fast", tc["modes"]["fast"]), ("fidelity", tc["modes"]["fidelity"]),
                         ("全部", tc["overall"])):
        old_req, new_req = block["requests"]["old"], block["requests"]["new"]
        req_rows.append([
            label,
            f"{_fmt(old_req['draw'])} / {_fmt(new_req['draw'])}",
            f"{_fmt(old_req['revise'])} / {_fmt(new_req['revise'])}",
            f"{_fmt(old_req['review'])} / {_fmt(new_req['review'])}",
            f"{old_req['fallbackTasks']} / {new_req['fallbackTasks']}",
            f"{old_req['attempts'] if old_req['attempts'] is not None else old_req['attemptCount']} / "
            f"{new_req['attempts'] if new_req['attempts'] is not None else new_req['attemptCount']}",
            f"{_fmt(old_req['llmTotal'])} / {_fmt(new_req['llmTotal'])}",
            "旧 " + json.dumps(old_req["deliveryModes"], ensure_ascii=False)
            + "；新 " + json.dumps(new_req["deliveryModes"], ensure_ascii=False),
        ])
    lines += ["", "**实际画稿请求数 / 修订次数 / 评审次数 / 保底任务数 / 尝试次数 / LLM 调用：**", ""]
    lines += _md_table(["模式", "draw 旧/新", "revise 旧/新", "review 旧/新", "保底旧/新",
                        "尝试旧/新", "LLM调用旧/新", "交付模式分布"], req_rows)
    lines += ["", "> 所有任务纳入统计，不挑选最好的一次；高保真降级与快速保底按结果字段分开披露。", ""]

    # 九、产品验收
    lines += ["## 九、产品验收（匿名成品对照）", "",
              f"- 状态：**{product.get('status')}**（{product.get('reason')}）。",
              f"- 双侧交付可配对 {product['eligiblePairs']} 对；匿名对照图："
              f"{'已生成' if (report['views'].get('generated')) else '未生成'}；"
              f"渲染 {report['views'].get('renderedPairs')} 对；种子 `{report['views'].get('seed')}`；"
              + ("映射已记录于 acceptance.json（views.mapping）。" if report["views"].get("generated")
                 else "本次未生成对照图；使用 --views 后会把左右随机种子与映射记录进 acceptance.json。")]
    if report["views"].get("manifestPath"):
        lines.append(f"- 内部映射清单：`{report['views']['manifestPath']}`（勿发给评审人）；"
                     f"评审表：`{report['views'].get('reviewSheetMd')}`；模板：`{report['views'].get('reviewTemplate')}`。")
    if product.get("reviewPath"):
        lines.append(f"- 评审文件：`{product['reviewPath']}`；有效评审 {len(product.get('reviews') or [])} 条，"
                     f"无效 {len(product.get('invalidReviews') or [])} 条；胜 {product.get('wins')} / "
                     f"负 {product.get('losses')} / 平 {product.get('ties')}；复杂题胜场覆盖 "
                     f"{len(product.get('complexWinCases') or [])} 个：{_keys_text(product.get('complexWinCases') or [])}。")
    regression_cases = product.get("regressionCases") or []
    lines.append(f"- 退化待复核（最终作品/完整需求退化）：{_keys_text(regression_cases)}；"
                 f"已复核：{_keys_text(product.get('reviewedRegressionCases') or [])}；"
                 f"未复核：{_keys_text(product.get('unreviewedRegressionCases') or [])}。")
    if product.get("nonReviewableRegressionCases"):
        lines.append(f"- 单侧交付导致无法进入匿名对照的退化案例（已在可靠性与单侧交付单列）："
                     f"{_keys_text(product['nonReviewableRegressionCases'])}。")
    if product.get("firstDrawRegressions"):
        lines.append(f"- 首次画稿退化（单独披露，不进入视觉对照）：{_keys_text(product['firstDrawRegressions'])}。")
    if product.get("invalidReviews"):
        lines += ["", "**无效评审条目：**", ""]
        for item in product["invalidReviews"][:20]:
            lines.append(f"- #{item.get('index')} {item.get('pairId') or item.get('key') or '—'}：{item.get('note')}")
    if product.get("status") == "待验收":
        lines += ["", "> 产品验收未完成：需验收人逐对查看匿名多视图并记录「左更符合/右更符合/持平」及可见理由；"
                  "本报告不用机器评分代替，也不得据此宣称用户可见改善已通过。"]
    lines += [""]

    # 十、证据缺口与限制
    lines += ["## 十、证据缺口与限制", ""]
    gaps = report.get("evidenceGaps") or []
    lines += [f"- {gap}" for gap in gaps] if gaps else ["- 未发现额外证据缺口。"]
    lines += ["", "### 限制", ""] + [f"- {item}" for item in report.get("limitations") or []]
    lines += ["", "### 复现命令", "", "```powershell",
              f"python -m tools.shape_accept --old {report['old']['roundDir']} --new {report['new']['roundDir']} "
              f"--out-dir {_rel(DEFAULT_OUT_DIR)} --views",
              "```", ""]
    return "\n".join(lines)


# ================================================================ 基线自检（首次画稿推断与证据缺口）
def _summary_from_eval_tasks(tasks):
    """从评估任务（缓存或重算）提取关键计数与时间/费用，用于基线修改前后对照。"""
    delivered = sum(1 for t in tasks if t.get("delivered"))
    digital_ids, parts_ids, final_ids, req_ids, machine_ids = [], [], [], [], []
    for task in tasks:
        key = _key(task.get("case"), _mode_of_task(task))
        d_ok = bool((task.get("digital") or {}).get("ok")) if task.get("delivered") else False
        req = task.get("requirement") if isinstance(task.get("requirement"), dict) else {}
        parts_ok = bool(req.get("partsGeometryOk")) if req.get("evaluated") and task.get("delivered") else False
        req_ok = bool(req.get("requirementTierOk")) if req.get("evaluated") and task.get("delivered") else False
        if d_ok:
            digital_ids.append(key)
        if parts_ok:
            parts_ids.append(key)
        if d_ok and parts_ok:
            final_ids.append(key)
        if req_ok:
            req_ids.append(key)
        if d_ok and req_ok:
            machine_ids.append(key)
    times = [t["timings"].get("endToEndS") for t in tasks
             if isinstance(t.get("timings"), dict) and t["timings"].get("endToEndS") is not None]
    known_cost = [t for t in tasks if isinstance(t.get("cost"), dict) and t["cost"].get("status") == "known"]
    return {
        "total": len(tasks), "delivered": delivered,
        "digital": len(digital_ids), "partsGeometry": len(parts_ids),
        "finalWork": len(final_ids), "requirement": len(req_ids), "machinePass": len(machine_ids),
        "digitalKeys": sorted(digital_ids), "partsGeometryKeys": sorted(parts_ids),
        "finalWorkKeys": sorted(final_ids), "requirementKeys": sorted(req_ids),
        "machinePassKeys": sorted(machine_ids),
        "times": se._quantiles(times),
        "cost": {"knownTasks": len(known_cost),
                 "total": round(sum(t["cost"]["total"] for t in known_cost), 8) if known_cost else None,
                 "status": "known" if known_cost and len(known_cost) == len(tasks) else
                           ("partial" if known_cost else "unknown")},
        "partsGeometryButNotDigital": sorted(set(parts_ids) - set(digital_ids)),
    }


def _compare_task_judgments(cached_tasks, current_tasks):
    """逐题对比缓存评估（旧断言）与当前断言复算的关键判定差异。"""
    def index(tasks):
        return {_key(t.get("case"), _mode_of_task(t)): t for t in tasks}
    old_index, new_index = index(cached_tasks), index(current_tasks)
    diffs = []
    for key in sorted(set(old_index) | set(new_index)):
        old_task, new_task = old_index.get(key), new_index.get(key)
        def flags(task):
            if not task:
                return None
            req = task.get("requirement") if isinstance(task.get("requirement"), dict) else {}
            delivered = bool(task.get("delivered"))
            digital = bool((task.get("digital") or {}).get("ok")) if delivered else False
            parts = bool(req.get("partsGeometryOk")) if req.get("evaluated") and delivered else False
            req_ok = bool(req.get("requirementTierOk")) if req.get("evaluated") and delivered else False
            return {"delivered": delivered, "digital": digital, "partsGeometry": parts,
                    "requirement": req_ok, "finalWork": digital and parts}
        old_flags, new_flags = flags(old_task), flags(new_task)
        changes = {}
        if old_flags is not None and new_flags is not None:
            for field in ("delivered", "digital", "partsGeometry", "requirement", "finalWork"):
                if old_flags[field] != new_flags[field]:
                    changes[field] = {"cached": old_flags[field], "current": new_flags[field]}
        if changes:
            diffs.append({"key": key, "changes": changes})
    return diffs


def _baseline_firstdraw_audit(round_dir, index, expected, specs, progress=None):
    """基线首次画稿自检：逐题解析推断来源、结果与证据缺口。"""
    rows = []
    outcome_counts = {}
    runs_with_meta = 0
    runs_with_draw_attempts = 0
    fd_files_total = 0
    for pos, (case, mode) in enumerate(expected):
        key = _key(case, mode)
        spec = specs[case]
        task = index.get(key)
        if task is None:
            fd = _empty_first_draw(case, mode, "missing_evidence", "missing", ["任务记录缺失"])
            rows.append({"key": key, "case": case, "mode": mode, "tier": spec.get("tier"),
                         "present": False, "firstDraw": fd})
            outcome_counts["missing"] = outcome_counts.get("missing", 0) + 1
            continue
        attempt_runs = (task.get("evidence") or {}).get("attemptRuns")
        fd = resolve_first_draw(round_dir, task, case, mode, attempt_runs)
        # 额外统计原始 run 是否含 firstDraw 元数据 / drawAttempts / first_draw 文件
        arm_dir = _arm_dir_of(round_dir, task, case, mode)
        case_path, case_record = _load_case_record(round_dir, task, case, mode)
        orig = _original_attempt(task, case_record, round_dir, case, mode)
        orig_run, _ = _find_run_record(round_dir, arm_dir, case_record, task, orig.get("runId"), attempt_runs)
        if orig_run and any(k in orig_run for k in FIRST_DRAW_KEYS):
            runs_with_meta += 1
        if orig_run and orig_run.get("drawAttempts"):
            runs_with_draw_attempts += 1
        fd_files_total += len(_first_draw_files(arm_dir, round_dir))
        outcome = fd.get("outcome") or "unknown"
        outcome_counts[outcome] = outcome_counts.get(outcome, 0) + 1
        rows.append({"key": key, "case": case, "mode": mode, "tier": spec.get("tier"),
                     "present": True, "firstDraw": fd,
                     "originalAttempt": fd.get("originalAttempt")})
        if progress and (pos + 1) % 10 == 0:
            progress(f"基线首次画稿自检 {pos + 1}/{len(expected)}")
    fds = [(row["key"], row["firstDraw"]) for row in rows]
    total = len(rows)
    recorded = [key for key, fd in fds if fd.get("source") == "recorded"]
    inferred = [key for key, fd in fds if fd.get("source") == "inferred"]
    missing = [key for key, fd in fds if fd.get("source") == "missing"]
    certified = [key for key, fd in fds if fd.get("certified")]
    pass_keys = [key for key, fd in fds if fd.get("pass") is True]
    inferred_pass = [key for key, fd in fds if fd.get("pass") is True and fd.get("source") == "inferred"]
    fail_gate = [key for key, fd in fds if fd.get("source") != "missing" and fd.get("gateOk") is False]
    fail_feature = [key for key, fd in fds
                    if fd.get("gateOk") is True and fd.get("featureOk") is False]
    model_missing = [key for key, fd in fds
                     if fd.get("gateOk") is True and not fd.get("modelAvailable")]
    gate_fail_model_missing = [key for key, fd in fds
                               if fd.get("gateOk") is False and not fd.get("modelAvailable")]
    r001_used = [key for key, fd in fds
                 if fd.get("inferenceType") == "accepted_attempt1+r001" and fd.get("modelAvailable")]
    tier_by_key = {row["key"]: row["tier"] for row in rows}
    mode_by_key = {row["key"]: row["mode"] for row in rows}
    counts = {
        "expected": total, "present": sum(1 for row in rows if row["present"]),
        "recorded": len(recorded), "inferred": len(inferred), "missing": len(missing),
        "certified": len(certified),
        "pass": len(pass_keys), "inferredPass": len(inferred_pass),
        "inferredPassFast": sum(1 for k in inferred_pass if mode_by_key[k] == "fast"),
        "inferredPassFidelity": sum(1 for k in inferred_pass if mode_by_key[k] == "fidelity"),
        "inferredPassSimple": sum(1 for k in inferred_pass if tier_by_key[k] == "简单"),
        "inferredPassComplex": sum(1 for k in inferred_pass if tier_by_key[k] == "复杂"),
        "failGate": len(fail_gate), "failFeature": len(fail_feature),
        "modelMissing": len(model_missing), "gateFailModelMissing": len(gate_fail_model_missing),
        "r001Used": len(r001_used),
        "runsWithFirstDrawMeta": runs_with_meta, "runsWithDrawAttempts": runs_with_draw_attempts,
        "firstDrawFiles": fd_files_total,
        "firstAttemptAccepted": sum(1 for _, fd in fds if fd.get("gateOk") is True),
        "firstAttemptNotAccepted": sum(1 for _, fd in fds if fd.get("gateOk") is False),
        "gateKnown": sum(1 for _, fd in fds if fd.get("gateKnown")),
    }
    gaps = []
    if counts["recorded"] == 0:
        gaps.append("真实 firstDraw 取证 0/40：旧记录均无 run.firstDraw 与 first_draw_*.json；"
                    "当前首次画稿结果全部为推断，不能作为正式验收或门槛依据")
    if counts["firstAttemptNotAccepted"]:
        gaps.append(f"首尝试未过门禁 {counts['firstAttemptNotAccepted']} 题（旧证据未落盘首稿模型，"
                    "仅能确定不算首次通过、无法复算特征）：" + "、".join(gate_fail_model_missing))
    if counts["modelMissing"]:
        gaps.append(f"通过门禁但缺 r001/首稿模型 {counts['modelMissing']} 题：" + "、".join(model_missing))
    if counts["r001Used"]:
        gaps.append(f"推断使用原任务 r001 模型 {counts['r001Used']} 题（首尝试 accepted）；"
                    "须与真实取证区分，不能当真实首稿")
    fallback_notes = []
    for row in rows:
        att = row.get("originalAttempt") or {}
        if (att.get("attemptCount") or 1) > 1:
            fallback_notes.append(
                f"{row['key']}：原尝试 {att.get('runId')}（{att.get('mode')}）→ 最终/保底 "
                f"{att.get('finalRunId')}；首次画稿按原尝试解析（不使用保底 run 首稿）")
    if fallback_notes:
        gaps.extend(fallback_notes)
    gaps.append("旧版需先补齐与新版相同的只读 firstDraw 取证（原任务首次尝试 run.firstDraw + "
                "evidence/first_draw_<slug>_<runid>.json，含 model/parts/ops），再做同题验收")
    return {
        "status": "inference_only" if counts["recorded"] == 0 else "partially_recorded",
        "policy": "旧记录无 firstDraw 时，仅按原任务首次尝试 drawAttempts[0] 推断："
                  "首尝试 accepted → 用该尝试 r001 模型按当前冻结断言复算部位+几何特征；"
                  "首尝试未 accepted → 确定不算通过（无模型时不复算特征）；"
                  "推断结果逐题标注 inferred，绝不当作真实取证。",
        "counts": counts, "attemptOutcomeCounts": outcome_counts,
        "passKeys": pass_keys, "inferredPassKeys": inferred_pass,
        "failGateKeys": fail_gate, "failFeatureKeys": fail_feature,
        "modelMissingKeys": model_missing, "r001UsedKeys": r001_used,
        "evidenceGaps": gaps,
        "tasks": [{"key": row["key"], "case": row["case"], "mode": row["mode"],
                   "tier": row["tier"], "present": row["present"],
                   "firstDraw": row["firstDraw"]} for row in rows],
    }


def _baseline_tasks_table(rows):
    """基线逐题表：合并首次画稿推断与缓存/当前最终判定。"""
    out = []
    for row in rows:
        fd = row["firstDraw"]
        cached = row.get("cached") or {}
        current = row.get("current") or {}
        out.append({
            "key": row["key"], "case": row["case"], "mode": row["mode"], "tier": row["tier"],
            "present": row["present"],
            "firstDraw": fd,
            "cached": {"delivered": cached.get("delivered"), "digital": cached.get("digital"),
                       "partsGeometry": cached.get("partsGeometry"),
                       "requirement": cached.get("requirement"),
                       "requirementPass": cached.get("requirementPass"),
                       "finalWork": cached.get("finalWork")},
            "current": {"delivered": current.get("delivered"), "digital": current.get("digital"),
                        "partsGeometry": current.get("partsGeometry"),
                        "requirement": current.get("requirement"),
                        "requirementPass": current.get("requirementPass"),
                        "finalWork": current.get("finalWork")},
        })
    return out


def render_baseline_audit_md(audit):
    """渲染基线首次画稿自检 Markdown。"""
    fd = audit["firstDraw"]
    counts = fd["counts"]
    final = audit["finalWorks"]
    current = final["current"]
    cached_missing = final.get("cached") is None
    cached = final.get("cached") or current
    lines = [
        "# 基线首次画稿自检与证据缺口",
        "",
        f"> 生成时间：{audit['generatedAt']}；轮次：`{audit['baselineRound']}`；"
        f"缓存评估：`{audit['baselineEval']}`；当前断言复算：`{audit.get('currentEvalPath')}`。",
        f"> 当前冻结断言：M={audit['assertion']['currentVersions']['M']['id']}；"
        f"缓存评估断言：M={(audit['assertion']['cachedVersions'] or {}).get('M')}。",
        "",
        "## 一、结论摘要",
        "",
        f"- **首次画稿现状：仅可推断，无真实取证。** 真实 `firstDraw` 记录 {counts['recorded']}/{counts['expected']}，"
        f"`first_draw_*.json` 文件 {counts['firstDrawFiles']} 个，run.firstDraw 元数据 {counts['runsWithFirstDrawMeta']} 个；"
        f"全部 {counts['inferred']}/{counts['expected']} 题按旧证据推断。",
        f"- **推断首次画稿通过：{counts['inferredPass']}/{counts['expected']}**"
        f"（fast {counts['inferredPassFast']}/{counts['expected'] // 2}、fidelity "
        f"{counts['inferredPassFidelity']}/{counts['expected'] // 2}；简单 {counts['inferredPassSimple']}、"
        f"复杂 {counts['inferredPassComplex']}）；其中首尝试 accepted 后经 r001 复算 {counts['r001Used']} 题，"
        f"首尝试未过门禁 {counts['firstAttemptNotAccepted']} 题（确定不算通过，但旧证据未落盘首稿模型）。",
        f"- **最终作品（数字∧部位+几何，不含块数）：当前复算 {current['finalWork']}/{current['total']}**"
        f"（缓存旧断言 {cached['finalWork']}/{cached['total']}）；仅部位+几何 {current['partsGeometry']}/{current['total']}"
        f"（缓存 {cached['partsGeometry']}）；数字可拼装 {current['digital']}/{current['total']}；"
        f"完整需求 {current['requirement']}/{current['total']}（缓存 {cached['requirement']}）；"
        f"交付 {current['delivered']}/{current['total']}。",
        "- **首次画稿门槛不可判定（无真实取证）：** 该基线不能直接用于「首次画稿净增 ≥6/40」门槛判定；"
        "需先给旧版补同口径只读 firstDraw 取证。本自检仅用于量化推断值与证据缺口，"
        "不得当作真实取证或产品收益。",
        "",
    ]
    if cached_missing:
        lines += ["**缓存旧断言评估缺失：** 上表「缓存」列暂以当前复算值占位，无法比较测量修正前后差异。", ""]
    if current["finalWork"] != cached["finalWork"] or current["partsGeometry"] != cached["partsGeometry"]:
        lines += ["**测量修正影响：** 当前断言复算与缓存旧断言不同（见 §四）；"
                  "旧版最终作品基线请以当前冻结断言复算值为准，并单列测量修正翻转。", ""]
    lines += ["## 二、首次画稿推断口径与证据质量", "",
              f"口径：{fd['policy']}", ""]
    lines += _md_table(["证据项", "数量", "说明"], [
        ["期望任务", counts["expected"], "M01–M20 × fast/fidelity"],
        ["真实 firstDraw 取证（recorded）", counts["recorded"], "run.firstDraw 或 evidence/first_draw_*.json"],
        ["推断（inferred）", counts["inferred"], "原尝试 drawAttempts[0] + accepted 时 r001"],
        ["缺证据（missing）", counts["missing"], "既无 firstDraw 也无 drawAttempts"],
        ["可认证（certified）", counts["certified"], "真实取证且可判定；推断一律不认证"],
        ["首尝试 accepted", counts["firstAttemptAccepted"], "可用原尝试 r001 复算特征"],
        ["首尝试未过门禁/无有效输出", counts["firstAttemptNotAccepted"], "确定不算通过；旧证据无首稿模型"],
        ["r001 复算使用", counts["r001Used"], "含 M17-fidelity 原尝试 cbb1fcee 的归档 r001"],
        ["首稿模型缺失（accepted 但无 r001）", counts["modelMissing"], "无法确认特征通过"],
        ["runs 含 firstDraw 元数据", counts["runsWithFirstDrawMeta"], "旧版为 0"],
        ["first_draw 文件数", counts["firstDrawFiles"], "旧版为 0"],
        ["首尝试结果分布", json.dumps(fd["attemptOutcomeCounts"], ensure_ascii=False), "accepted/draft/protocol_retry"],
    ])
    lines += ["", "### 证据缺口", ""] + [f"- {gap}" for gap in fd["evidenceGaps"]] + [""]
    if fd.get("measurementAffectedInferredPass"):
        lines += [
            "- 测量修正对首次画稿推断的影响：推断通过且命中测量影响题的题对为 "
            + "、".join(fd["measurementAffectedInferredPass"])
            + "；当前推断按当前冻结断言复算；旧版无首稿记录断言，无法从产物直接重放旧断言首稿，"
              "首次画稿的测量影响按受影响题保守单列。", ""]
    lines += ["## 三、逐题首次画稿推断（40 题）", "",
              "首稿结论中「推断通过/推断未过(门禁)/推断未过(特征)」均为推断；"
              "「未过(门禁)」表示旧记录首尝试未通过门禁且无首稿模型可复算。", ""]
    fd_rows = []
    for item in fd["tasks"]:
        f = item["firstDraw"]
        att = f.get("originalAttempt") or {}
        basis = f.get("inferenceType") or ("真实取证" if f.get("source") == "recorded" else "缺证据")
        if att.get("attemptCount", 1) > 1:
            basis += f"；原尝试 {att.get('runId')}→最终 {att.get('finalRunId')}"
        fd_rows.append([
            item["case"], item["mode"], item["tier"], f.get("outcome") or "—",
            f"{f.get('request') if f.get('request') is not None else '—'}/"
            f"{f.get('attempt') if f.get('attempt') is not None else '—'}",
            basis,
            _first_draw_label(f), "、".join((f.get("failingChecks") or [])[:4]) or "—",
            _rel(f.get("modelPath") or f.get("evidencePath")) if (f.get("modelPath") or f.get("evidencePath")) else "—",
            "；".join((f.get("missingReasons") or [])[:2]) or "—",
        ])
    lines += _md_table(["题号", "模式", "难度", "首尝试结果", "请求/尝试", "推断依据", "推断结论",
                        "失败特征", "使用模型", "证据缺口/说明"], fd_rows)
    lines += ["", "> 注：M17-fidelity 首尝试为高保真 run `cbb1fcee`（r001 归档于 evidence/attempts/），"
              "其首稿推断取原尝试 r001，不使用快速保底 run `c60592f0` 的首稿；"
              "`cbb1fcee` 最终在 solve 阶段 disconnected，故其首稿通过不代表最终交付通过。", ""]

    # 四、最终作品与修改前后
    lines += ["## 四、最终作品口径与基线数字", "",
              f"定义：{final['definition']}。", ""]
    lines += _md_table(["指标", "缓存评估（旧断言）", "当前冻结断言复算", "说明"], [
        ["任务数", cached["total"], current["total"], "M01–M20 × fast/fidelity"],
        ["交付", cached["delivered"], current["delivered"], "taskOk ∧ model ∧ solution"],
        ["数字可拼装", cached["digital"], current["digital"], "统一校验∧最终门禁重放∧版本哈希∧步骤/3D 可读"],
        ["仅部位+几何特征", cached["partsGeometry"], current["partsGeometry"], "不含目标块数"],
        ["最终作品（数字∧部位+几何）", cached["finalWork"], current["finalWork"], "门槛基线口径（不含块数）"],
        ["完整需求（含块数）", cached["requirement"], current["requirement"], "requirement_tier 全通过"],
        ["机器两项（数字∧需求）", cached["machinePass"], current["machinePass"], "仅参考"],
        ["端到端 P50 / P90 (s)", f"{_fmt(cached['times'].get('p50'), 2)} / {_fmt(cached['times'].get('p90'), 2)}",
         f"{_fmt(current['times'].get('p50'), 2)} / {_fmt(current['times'].get('p90'), 2)}", "浏览器端到端"],
        ["总费用（list_cost）", _fmt(cached["cost"].get("total"), 4), _fmt(current["cost"].get("total"), 4),
         f"状态：缓存 {cached['cost'].get('status')} / 当前 {current['cost'].get('status')}"],
        ["部位+几何通过但数字未过", _keys_text(cached["partsGeometryButNotDigital"]),
         _keys_text(current["partsGeometryButNotDigital"]), "不计入最终作品（M11-fidelity reviewStale）"],
    ])
    if audit.get("measurement", {}).get("cachedVsCurrent"):
        lines += ["", "**缓存旧断言 → 当前断言 判定变化：**", ""]
        for item in audit["measurement"]["cachedVsCurrent"]:
            change_text = "；".join(f"{field} {old['cached']}→{old['current']}"
                                   for field, old in item["changes"].items())
            lines.append(f"- {item['key']}：{change_text}")
    else:
        lines += ["", "- 缓存旧断言与当前断言复算判定一致（未检测到测量修正翻转）。"]
    lines += ["", "**最终作品四类与逐题（当前复算）：**", ""]
    fw_rows = []
    for item in audit["tasks"]:
        f = item["firstDraw"]
        cached_state, current_state = item["cached"], item["current"]
        fw_rows.append([
            item["case"], item["mode"], item["tier"], _first_draw_label(f),
            _fmt_bool(cached_state.get("finalWork")), _fmt_bool(current_state.get("finalWork")),
            _fmt_bool(current_state.get("requirementPass")),
            "；".join((f.get("failingChecks") or [])[:3]) or "—",
        ])
    lines += _md_table(["题号", "模式", "难度", "首稿推断", "最终作品(缓存)", "最终作品(当前)",
                        "完整需求(当前)", "首稿失败特征"], fw_rows)
    lines += [""]

    # 五、测量修正
    measurement = audit.get("measurement") or {}
    replay = measurement.get("replay") or {}
    lines += ["## 五、测量修正重放与翻转单列", "",
              f"- 重放文件：`{replay.get('path') or '未提供'}`；可用={replay.get('available')}；"
              f"修改前={replay.get('beforeAssertionVersion')}；修改后={replay.get('afterAssertionVersion')}；"
              f"与当前断言一致={replay.get('versionMatchesCurrent')}。"]
    if replay.get("summary"):
        lines.append(f"- 重放概览：{json.dumps(replay['summary'], ensure_ascii=False)}")
    if replay.get("entries"):
        flips = [e for e in replay["entries"] if e.get("affected")]
        if flips:
            lines += ["", "| 题号:模式 | verdict | 翻转检查项 | 原判→新判（需求） | 说明 |", "|---|---|---|---|---|"]
            for entry in flips:
                lines.append("| " + " | ".join([
                    entry["key"], entry.get("verdict") or "—",
                    "、".join(entry.get("flippedChecks") or []) or
                    ("部位存在性" if entry.get("flippedRequireParts") else "—"),
                    f"{_fmt_bool(entry.get('beforeOk'))}→{_fmt_bool(entry.get('afterOk'))}",
                    (entry.get("reason") or "—")[:120],
                ]) + " |")
    recorded_changes = measurement.get("recordedChanges") or []
    if recorded_changes:
        lines += ["", f"- 记录断言 vs 当前复算差异 {len(recorded_changes)} 条："]
        for item in recorded_changes[:20]:
            lines.append(f"  - {item['key']}：{'；'.join(item['reasons'][:3])}")
    if not replay.get("available") and not recorded_changes:
        lines.append("- 未找到 measurement-replay.json，且记录断言与当前复算一致；未检测到测量修正翻转。")
    lines += ["", "> 测量修正翻转不计产品收益；旧版最终作品基线以当前冻结断言复算值为准，"
              "同时保留旧断言缓存值便于审计。", ""]

    # 六、建议
    lines += ["## 六、建议与待补取证", ""] + [f"- {item}" for item in audit.get("recommendations") or []] + [""]
    return "\n".join(lines)


# ================================================================ 轻量发现（仅生成对照图用）
def _light_index(round_dir, expected, specs):
    """不重放断言，仅按记录发现双侧交付候选（--views-only 用，避免重复评估开销）。"""
    entries, _env = se.discover_round(round_dir)
    expected_keys = {_key(case, mode) for case, mode in expected}
    index = {}
    for entry in entries:
        data = entry["data"]
        case = str(data.get("case") or "").strip().upper()
        mode = str(data.get("mode") or "").strip().lower()
        if mode not in MODES:
            arm = str(entry.get("arm") or "").lower()
            mode = next((m for m in MODES if arm == m or arm.endswith("-" + m)), None)
        key = _key(case, mode) if case and mode else None
        if key not in expected_keys:
            continue
        if key in index:
            raise SystemExit(f"轮次 {round_dir} 存在重复任务 {key}（多路线请用 --old-route/--new-route 或先拆分轮次）")
        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        outcome = str(data.get("outcome") or result.get("outcome") or "").strip().lower()
        task_ok = bool(data.get("taskOk")) if "taskOk" in data else bool(result.get("ok"))
        delivered = bool(task_ok and outcome not in ("failed", "cancelled", "route_unverified"))
        spec = specs.get(case) or {}
        arm_dir_name = os.path.basename(os.path.dirname(entry["path"]))
        index[key] = {
            "present": True, "case": case, "mode": mode, "tier": spec.get("tier"),
            "group": spec.get("group"), "target": spec.get("target"),
            "arm": arm_dir_name, "route": data.get("shapeRoute") or data.get("route"),
            "runId": data.get("runId"), "outcome": outcome or None,
            "delivery": data.get("delivery"), "delivered": delivered,
            "evidence": {"caseRecord": _rel(entry["path"])}, "anomalies": [],
        }
    return index


def _discover_light_rows(old_round, new_round, expected, specs):
    """构造 --views-only 所需的最小行（仅交付标记与身份字段）。"""
    old_index = _light_index(old_round, expected, specs)
    new_index = _light_index(new_round, expected, specs)
    rows = []
    for case, mode in expected:
        key = _key(case, mode)
        spec = specs[case]
        old_state = old_index.get(key) or {
            "present": False, "delivered": False, "arm": None, "case": case, "mode": mode,
            "evidence": {}, "route": None, "outcome": None, "delivery": None}
        new_state = new_index.get(key) or {
            "present": False, "delivered": False, "arm": None, "case": case, "mode": mode,
            "evidence": {}, "route": None, "outcome": None, "delivery": None}
        one_sided = ("old_only" if old_state["delivered"] and not new_state["delivered"]
                     else "new_only" if new_state["delivered"] and not old_state["delivered"]
                     else None)
        rows.append({"key": key, "case": case, "mode": mode, "tier": spec.get("tier"),
                     "group": spec.get("group"), "target": spec.get("target"),
                     "old": old_state, "new": new_state, "oneSided": one_sided})
    return rows


def run_views_only(args, out_dir):
    """仅生成匿名成品对照图（不跑验收聚合）。"""
    specs = _specs()
    cases = _parse_case_list(args.expected_cases, specs)
    modes = _parse_modes(args.modes)
    expected = _expected_keys(cases, modes)
    old_round = os.path.abspath(args.old)
    new_round = os.path.abspath(args.new)
    rows = _discover_light_rows(old_round, new_round, expected, specs)
    print(f"[shape-accept] 匿名对照图：双侧交付 "
          f"{sum(1 for r in rows if r['old']['delivered'] and r['new']['delivered'])} 对；"
          f"单侧交付 {sum(1 for r in rows if r['oneSided'])} 对")
    manifest = generate_pair_views(rows, old_round, new_round, out_dir, seed=args.seed,
                                   view_cases=args.view_cases, limit=args.views_limit,
                                   scale=args.scale, progress=lambda msg: print(f"[shape-accept] {msg}"))
    print(f"[shape-accept] 匿名对照图完成 {manifest['renderedPairs']}/{manifest['selectedPairs']} 对；"
          f"失败 {len(manifest['failed'])}；清单：{manifest['paths']['manifest']}")
    print(f"[shape-accept] 评审表：{manifest['paths']['reviewSheetMd']}（不含版本/模式/评分/原文件名）")
    return 0 if not manifest["failed"] else 3


# ================================================================ CLI 主流程
def _resolve_replay_path(arg):
    """解析测量修正重放路径：显式参数优先，否则使用默认路径（存在才读）。"""
    if arg:
        return _abs(arg)
    default = _abs(DEFAULT_MEASUREMENT_REPLAY)
    return default if os.path.isfile(default) else None


def run_acceptance(args):
    """执行旧版 vs 候选版同题验收，写 acceptance.json / tests/acceptance.json / acceptance.md。"""
    out_dir = os.path.abspath(args.out_dir or DEFAULT_OUT_DIR)
    os.makedirs(out_dir, exist_ok=True)
    specs = _specs()
    cases = _parse_case_list(args.expected_cases, specs)
    modes = _parse_modes(args.modes)
    expected = _expected_keys(cases, modes)
    old_round = os.path.abspath(args.old)
    new_round = os.path.abspath(args.new)
    print(f"[shape-accept] 旧版：{_rel(old_round)}；新版：{_rel(new_round)}；期望任务 {len(expected)} 题")
    old_bundle = _load_or_evaluate(
        old_round, args.old_eval, args.old_route,
        args.old_label or os.path.basename(old_round), specs,
        out_eval_path=os.path.join(out_dir, "old-eval.json"))
    new_bundle = _load_or_evaluate(
        new_round, args.new_eval, args.new_route,
        args.new_label or os.path.basename(new_round), specs,
        out_eval_path=os.path.join(out_dir, "new-eval.json"))
    for bundle in (old_bundle, new_bundle):
        for warning in bundle["warnings"]:
            print(f"[shape-accept] 提示：{warning}")
    old_tasks, old_route_warn = _select_route_tasks(old_bundle["tasks"], args.old_route, "旧版")
    new_tasks, new_route_warn = _select_route_tasks(new_bundle["tasks"], args.new_route, "新版")
    old_bundle["warnings"].extend(old_route_warn)
    new_bundle["warnings"].extend(new_route_warn)
    old_index, old_missing_info = _index_tasks(old_tasks, expected, "旧版")
    new_index, new_missing_info = _index_tasks(new_tasks, expected, "新版")
    print(f"[shape-accept] 评估：旧版 {old_bundle['source']}（{len(old_index)}/{len(expected)}），"
          f"新版 {new_bundle['source']}（{len(new_index)}/{len(expected)}）")
    # 测量修正上下文（记录断言 vs 当前复算 ∪ 重放清单）
    old_states = {key: _task_side_state(task, specs[_split_key(key)[0]], old_round)
                  for key, task in old_index.items()}
    new_states = {key: _task_side_state(task, specs[_split_key(key)[0]], new_round)
                  for key, task in new_index.items()}
    measurement = _build_measurement_context(old_states, new_states,
                                             _resolve_replay_path(args.measurement_replay), specs)
    rows = build_acceptance_rows(old_bundle, new_bundle, old_index, new_index, expected, specs,
                                 measurement, progress=lambda msg: print(f"[shape-accept] {msg}"))
    # 匿名对照图（可选；产品验收用）
    manifest = None
    if args.views:
        print("[shape-accept] 生成匿名成品对照图（仅双侧交付同题）…")
        manifest = generate_pair_views(rows, old_round, new_round, out_dir, seed=args.seed,
                                       view_cases=args.view_cases, limit=args.views_limit,
                                       scale=args.scale, progress=lambda msg: print(f"[shape-accept] {msg}"))
        views_info = _views_summary_from_manifest(manifest, True, args.seed)
    else:
        manifest = _load_views_manifest(out_dir)
        views_info = (_views_summary_from_manifest(manifest, False, args.seed)
                      if manifest else _empty_views_info(args.seed, False))
        if manifest:
            views_info["reusedExisting"] = True
    product = summarize_product_acceptance(rows, args.product_review, manifest, out_dir, views_info)
    report = build_acceptance_report(args, old_bundle, new_bundle, old_index, new_index, expected,
                                     specs, rows, measurement, views_info, product, out_dir,
                                     old_missing_info["missing"], new_missing_info["missing"])
    acceptance_json = os.path.join(out_dir, "acceptance.json")
    tests_json = os.path.join(out_dir, "tests", "acceptance.json")
    acceptance_md = os.path.join(out_dir, "acceptance.md")
    _write_json(acceptance_json, report)
    _write_json(tests_json, report)
    _write_text(acceptance_md, render_acceptance_md(report))
    overall = report["overall"]
    print(f"[shape-accept] 总体结论：{overall['status']}（{overall['reason']}）")
    print(f"[shape-accept] 首次画稿：{report['firstDraw']['status']}；"
          f"最终作品 产品净增 {report['finalWorks']['finalWork']['productNetGain']:+d}；"
          f"完整需求 产品净增 {report['finalWorks']['requirement']['productNetGain']:+d}；"
          f"产品验收：{product.get('status')}")
    print(f"[shape-accept] 输出：{_rel(acceptance_json)}、{_rel(tests_json)}、{_rel(acceptance_md)}")
    if args.views:
        print(f"[shape-accept] 匿名对照图：{report['views'].get('renderedPairs')} 对；"
              f"评审表 {report['views'].get('reviewSheetMd')}；映射已记录 acceptance.json views.mapping")
    return 0


def run_baseline_audit(args):
    """基线自检：量化首次画稿推断值/证据缺口与最终作品基线；写 baseline-firstdraw-audit.{json,md}。"""
    out_dir = os.path.abspath(args.out_dir or DEFAULT_OUT_DIR)
    os.makedirs(out_dir, exist_ok=True)
    specs = _specs()
    cases = _parse_case_list(args.expected_cases, specs)
    modes = _parse_modes(args.modes)
    expected = _expected_keys(cases, modes)
    round_dir = os.path.abspath(args.baseline_round or DEFAULT_BASELINE_ROUND)
    eval_path = args.baseline_eval or DEFAULT_BASELINE_EVAL
    route = args.baseline_route or "A"
    print(f"[shape-accept] 基线自检：{_rel(round_dir)}；期望 {len(expected)} 题；缓存评估 {eval_path}")
    cached_raw = _load_json(_abs(eval_path)) if eval_path and os.path.isfile(_abs(eval_path)) else None
    cached_tasks, cached_versions = [], None
    if isinstance(cached_raw, dict) and isinstance(cached_raw.get("tasks"), list):
        cached_tasks, cached_versions = cached_raw.get("tasks") or [], cached_raw.get("assertionVersions")
    else:
        print(f"[shape-accept] 提示：缓存评估缺失/异常（{eval_path}），仅输出当前断言复算")
    current_eval_path = os.path.join(out_dir, "baseline-eval-current.json")
    current_bundle = _load_or_evaluate(round_dir, None, route, "baseline-current", specs,
                                       out_eval_path=current_eval_path)
    current_tasks, _ = _select_route_tasks(current_bundle["tasks"], route, "基线")
    current_index, missing_info = _index_tasks(current_tasks, expected, "基线")
    cached_filtered, _ = _select_route_tasks(cached_tasks, route, "缓存基线") if cached_tasks else ([], [])
    cached_index, _ = _index_tasks(cached_filtered, expected, "缓存基线") if cached_filtered else ({}, {})
    print(f"[shape-accept] 当前断言复算 {len(current_index)}/{len(expected)} 题；"
          f"首次画稿解析中…")
    fd_audit = _baseline_firstdraw_audit(round_dir, current_index, expected, specs,
                                         progress=lambda msg: print(f"[shape-accept] {msg}"))
    current_states = {key: _task_side_state(task, specs[_split_key(key)[0]], round_dir)
                      for key, task in current_index.items()}
    cached_states = {key: _task_side_state(task, specs[_split_key(key)[0]], round_dir)
                     for key, task in cached_index.items()} if cached_index else {}
    measurement = _build_measurement_context(current_states, {}, _resolve_replay_path(args.measurement_replay), specs)
    cached_vs_current = _compare_task_judgments(cached_filtered, current_tasks) if cached_filtered else []
    measurement["cachedVsCurrent"] = cached_vs_current
    affected_keys = set(measurement["affectedKeys"])
    fd_audit["measurementAffectedInferredPass"] = sorted(
        key for key in fd_audit["inferredPassKeys"] if key in affected_keys)
    fd_audit["measurementNote"] = (
        "首次画稿推断按当前冻结断言复算；测量修正同时影响首稿特征判定。"
        "当前推断通过中命中测量影响题的名单见 measurementAffectedInferredPass；"
        "旧版无 firstDraw 记录断言，无法从产物直接重放旧断言首稿。")
    cached_summary = _summary_from_eval_tasks(cached_filtered) if cached_filtered else None
    current_summary = _summary_from_eval_tasks(current_tasks)
    fd_by_key = {item["key"]: item["firstDraw"] for item in fd_audit["tasks"]}
    task_rows = []
    for case, mode in expected:
        key = _key(case, mode)
        spec = specs[case]
        old_state = cached_states.get(key) or _empty_side_state(case, mode, spec)
        now_state = current_states.get(key) or _empty_side_state(case, mode, spec)
        task_rows.append({
            "key": key, "case": case, "mode": mode, "tier": spec.get("tier"),
            "present": key in current_index, "firstDraw": fd_by_key.get(key) or _empty_first_draw(
                case, mode, "missing_evidence", "missing", ["任务记录缺失"]),
            "cached": old_state, "current": now_state,
        })
    tasks_table = _baseline_tasks_table(task_rows)
    current_versions = current_bundle["report"].get("assertionVersions")
    current_versions_full = _current_versions()
    assertion = {
        "cachedVersions": cached_versions,
        "currentVersions": current_versions_full,
        "currentEvalAssertionVersions": current_versions,
        "currentMatchesCached": (_version_ids(cached_versions) == _version_ids(current_versions))
        if cached_versions else False,
        "currentEvalPath": _rel(current_eval_path),
        "note": "基线首次画稿推断与最终作品均按当前冻结断言复算；缓存旧断言评估仅作修改前后对照",
    }
    measurement_out = {
        "replay": {k: measurement["replay"].get(k) for k in
                   ("path", "available", "valid", "schemaVersion", "generatedAt",
                    "beforeAssertionVersion", "afterAssertionVersion", "versionMatchesCurrent",
                    "summary", "affectedKeys", "entries", "warnings")},
        "recordedChanges": measurement["recordedChanges"],
        "cachedVsCurrent": cached_vs_current,
        "affectedKeys": measurement["affectedKeys"],
        "note": "测量修正翻转单列；首次画稿为推断，测量修正对其影响不单独重放旧断言，"
                "以受影响题清单提示。",
    }
    current_counts = {
        "finalWork": current_summary["finalWork"], "partsGeometry": current_summary["partsGeometry"],
        "digital": current_summary["digital"], "requirement": current_summary["requirement"],
        "delivered": current_summary["delivered"], "machinePass": current_summary["machinePass"],
        "total": current_summary["total"],
    }
    recommendations = [
        "旧版先补齐同口径只读 firstDraw 取证（原任务首次尝试 run.firstDraw + "
        "evidence/first_draw_<slug>_<runid>.json，含 model/parts/ops），再与新版做同题验收；"
        "未补齐前首次画稿门槛保持不可判定，不得用推断值充当真实取证。",
        "旧版与新版必须使用同一冻结断言版本重跑/复算；缓存旧断言评估仅作历史对照，"
        "测量修正翻转单列且不计产品收益。",
        "最终作品门槛基线按当前冻结断言复算的交集值（数字∧部位+几何）计算净增；"
        "同时披露仅部位+几何与完整需求，避免把 reviewStale 等数字问题误算进造型收益。",
        "产品验收前生成匿名成品对照图（--views），由验收人逐对评审并记录左右/理由；"
        "未完成时保持「待验收」。",
    ]
    audit = {
        "schemaVersion": BASELINE_AUDIT_SCHEMA,
        "generatedAt": _now_iso(),
        "baselineRound": _rel(round_dir),
        "baselineEval": _rel(_abs(eval_path)) if eval_path else None,
        "currentEvalPath": _rel(current_eval_path),
        "assertion": assertion,
        "policy": {
            "firstDraw": fd_audit["policy"],
            "finalWork": "最终作品=成功交付 ∧ 数字可拼装性 ∧ 部位+几何特征（不含目标块数）",
            "requirement": "原 requirement_tier 全通过（含目标块数）",
            "inference": "推断不是真实取证；旧版无 firstDraw 时首次画稿门槛不可判定",
        },
        "firstDraw": fd_audit,
        "finalWorks": {
            "definition": "最终作品=成功交付 ∧ 数字可拼装性 ∧ 部位+几何特征（不含目标块数）",
            "cached": cached_summary,
            "current": current_summary,
            "difference": cached_vs_current,
            "finalWorkVsPartsGeometry": {
                "cachedPartsGeometry": cached_summary["partsGeometry"] if cached_summary else None,
                "cachedFinalWork": cached_summary["finalWork"] if cached_summary else None,
                "currentPartsGeometry": current_summary["partsGeometry"],
                "currentFinalWork": current_summary["finalWork"],
                "note": "差值为「部位+几何通过但数字可拼装未过」的任务（基线为 M11-fidelity reviewStale）；"
                        "最终作品门槛按交集计。",
            },
        },
        "measurement": measurement_out,
        "tasks": tasks_table,
        "conclusion": {
            "firstDrawInferencePass": fd_audit["counts"]["inferredPass"],
            "firstDrawDenominator": fd_audit["counts"]["expected"],
            "firstDrawRealEvidence": fd_audit["counts"]["recorded"],
            "firstDrawCanJudgeThreshold": False,
            "firstDrawReason": "旧版无真实 firstDraw 取证，推断值不能作为门槛依据",
            "delivered": current_counts["delivered"],
            "digital": current_counts["digital"],
            "partsGeometry": current_counts["partsGeometry"],
            "finalWork": current_counts["finalWork"],
            "requirement": current_counts["requirement"],
            "machinePass": current_counts["machinePass"],
            "total": current_counts["total"],
            "partsGeometryButNotDigitalCurrent": current_summary["partsGeometryButNotDigital"],
            "note": "以上为当前冻结断言复算；缓存旧断言值见 finalWorks.cached 与 §四。",
        },
        "recommendations": recommendations,
        "limitations": [
            "旧记录无 firstDraw；推断口径无法还原被门禁拒绝的首稿几何，也不能区分首次画稿特征失败与后续修订。",
            "单轮、每版每例 1 次；不宣称统计显著；数字校验不等于实物拼装。",
            "M17-fidelity 为高保真失败后快速保底；首次画稿取原尝试 cbb1fcee，最终交付取保底 run。",
        ],
    }
    audit_json = os.path.join(out_dir, "baseline-firstdraw-audit.json")
    audit_md = os.path.join(out_dir, "baseline-firstdraw-audit.md")
    _write_json(audit_json, audit)
    _write_text(audit_md, render_baseline_audit_md(audit))
    print(f"[shape-accept] 基线首次画稿：真实取证 {fd_audit['counts']['recorded']}/{fd_audit['counts']['expected']}；"
          f"推断 {fd_audit['counts']['inferred']}/{fd_audit['counts']['expected']}，"
          f"推断通过 {fd_audit['counts']['inferredPass']}/{fd_audit['counts']['expected']}"
          f"（fast {fd_audit['counts']['inferredPassFast']}、fidelity {fd_audit['counts']['inferredPassFidelity']}；"
          f"简单 {fd_audit['counts']['inferredPassSimple']}、复杂 {fd_audit['counts']['inferredPassComplex']}）；"
          f"首尝试未过门禁 {fd_audit['counts']['firstAttemptNotAccepted']}")
    print(f"[shape-accept] 最终作品（数字∧部位+几何）当前 {current_summary['finalWork']}/{current_summary['total']}"
          f"（仅部位+几何 {current_summary['partsGeometry']}；数字 {current_summary['digital']}；"
          f"完整需求 {current_summary['requirement']}；交付 {current_summary['delivered']}）")
    if cached_summary:
        print(f"[shape-accept] 缓存旧断言：最终作品 {cached_summary['finalWork']}、仅部位+几何 "
              f"{cached_summary['partsGeometry']}、数字 {cached_summary['digital']}、"
              f"完整需求 {cached_summary['requirement']}、交付 {cached_summary['delivered']}")
    print(f"[shape-accept] 输出：{_rel(audit_json)}、{_rel(audit_md)}、{_rel(current_eval_path)}")
    return 0


def build_parser():
    """CLI 参数定义。"""
    parser = argparse.ArgumentParser(
        description="同题验收工具：旧版 vs 候选版（首次画稿/最终作品/可靠性/时间费用/匿名对照图）")
    parser.add_argument("--old", help="旧版轮次目录（如 artifacts/e2e-20/<old>）")
    parser.add_argument("--new", help="候选版轮次目录（如 artifacts/e2e-20/<new>）")
    parser.add_argument("--old-eval", default=None, help="旧版缓存评估 JSON（断言版本/轮次不符时自动重算）")
    parser.add_argument("--new-eval", default=None, help="新版缓存评估 JSON（同上）")
    parser.add_argument("--old-route", default=None, help="旧版路线过滤（缺省：单路线或默认 A）")
    parser.add_argument("--new-route", default=None, help="新版路线过滤（同 --old-route）")
    parser.add_argument("--old-label", default=None, help="旧版标签（报告用）")
    parser.add_argument("--new-label", default=None, help="新版标签（报告用）")
    parser.add_argument("--out-dir", default=DEFAULT_OUT_DIR, help="输出目录（默认 artifacts/shape-accept）")
    parser.add_argument("--expected-cases", default="M01-M20", help="期望题号（默认 M01-M20；支持 M11,M13 或范围）")
    parser.add_argument("--modes", default="fast,fidelity", help="期望模式（默认 fast,fidelity）")
    parser.add_argument("--min-firstdraw-gain", type=int, default=6, help="首次画稿总净增门槛（默认 6）")
    parser.add_argument("--min-complex-gain", type=int, default=3, help="首次画稿复杂题净增门槛（默认 3）")
    parser.add_argument("--min-final-gain", type=int, default=4, help="最终作品净增门槛（默认 4）")
    parser.add_argument("--max-p50-ratio", type=float, default=1.10, help="P50 耗时上限比（默认 1.10）")
    parser.add_argument("--max-cost-ratio", type=float, default=1.10, help="总费用上限比（默认 1.10）")
    parser.add_argument("--measurement-replay", default=None,
                        help="测量修正重放 JSON（默认读 artifacts/shape-accept/measurement-replay.json）")
    parser.add_argument("--views", action="store_true", help="生成匿名成品对照图（仅双侧交付同题）")
    parser.add_argument("--views-only", action="store_true", help="仅生成匿名成品对照图，不做验收聚合")
    parser.add_argument("--view-cases", default=None, help="仅渲染指定题对，如 M01:fast,M04:fast")
    parser.add_argument("--views-limit", type=int, default=None, help="最多渲染 N 对（自检/演示用）")
    parser.add_argument("--scale", type=int, default=14, help="多视图渲染 scale（默认 14）")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED,
                        help=f"匿名左右随机种子（默认 {DEFAULT_SEED}；映射记录入 acceptance.json）")
    parser.add_argument("--product-review", default=None,
                        help="人工逐对评审 JSON（左更符合/右更符合/持平 + 理由）；未提供则标待验收")
    parser.add_argument("--baseline-only", action="store_true",
                        help="基线自检：量首次画稿推断值与证据缺口，写 baseline-firstdraw-audit.{json,md}")
    parser.add_argument("--baseline-round", default=DEFAULT_BASELINE_ROUND, help="基线轮次目录")
    parser.add_argument("--baseline-eval", default=DEFAULT_BASELINE_EVAL, help="基线缓存评估 JSON")
    parser.add_argument("--baseline-route", default="A", help="基线路线（默认 A）")
    return parser


def main(argv=None):
    """CLI 入口：验收 / 基线自检 / 仅匿名对照图 三种模式。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.baseline_only:
        if args.views or args.views_only:
            parser.error("--baseline-only 不与 --views/--views-only 同用（基线无新旧两版可配对）")
        return run_baseline_audit(args)
    if args.views_only:
        if not args.old or not args.new:
            parser.error("--views-only 需要 --old 与 --new")
        return run_views_only(args, os.path.abspath(args.out_dir or DEFAULT_OUT_DIR))
    if not args.old or not args.new:
        parser.error("请提供 --old 与 --new（或使用 --baseline-only / --views-only）")
    return run_acceptance(args)


if __name__ == "__main__":
    sys.exit(main())
