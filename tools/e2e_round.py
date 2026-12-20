# -*- coding: utf-8 -*-
"""真实 E2E 全量轮运行器（工作包验收协议的命令封装）。

职责（只做编排与取证，不改动被测代码）：
1. 记录环境快照：代码 HEAD、工作区差异、实际模型名、Python 版本、启动时间、并发、案例清单；
2. 启动真实 `python -m legogod <port>` 服务（使用 .env 真实配置，不注入 mock），等待就绪；
3. 调 `python -m tools.e2e_browser_20` 跑真实浏览器流程（真实 UI 提交 / 轮询 /api/job / 四 Tab）；
4. 停服并把每例的 run JSON、模型、方案、拼装步骤复制到 <out>/<CASE>/evidence/，便于离线复核；
5. 写出 environment.json 与 round-summary.md（含各例结果与证据路径）。

用法：
    python -m tools.e2e_round --label dev \
        --cases "H01-H10,C02,C03,C05,C06,C07,C10,C11,C13,C14,C16,G01-G10" \
        --concurrency 3 --out artifacts/e2e-20/<stamp>-full30

    路线对照（方案 05；--routes 自动注入 LEGOGOD_SHAPE_EXPERIMENT=1，证据按
    <out>/<CASE>/<route>-<mode>/ 落盘；--modes 只用于 M 组，R 组不传并核对实际 fast）：
    python -m tools.e2e_round --cases M01-M20 --modes fast --routes A,B --budget 2 \
        --concurrency 3 --timeout 2100 --label shape-AB-m --out artifacts/e2e-20/<stamp>-shape-m
    python -m tools.e2e_round --cases R01-R10 --routes A,B --budget 2 \
        --concurrency 3 --timeout 2100 --label shape-AB-r --out artifacts/e2e-20/<stamp>-shape-r
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 路线对照实验与浏览器执行器共用同一份路线解析/臂展开逻辑，避免两边不一致。
from tools.e2e_browser_20 import parse_cases as parse_browser_cases, parse_routes  # noqa: E402
from legogod import layer_limit  # noqa: E402

ENV_SHAPE_EXPERIMENT = "LEGOGOD_SHAPE_EXPERIMENT"
# 目标规模功能开关与费用取证开关（单变量对照用；旧版轮次必须关闭前者）。
ENV_SCALE_DETAIL = "LEGOGOD_SCALE_DETAIL"
ENV_RECORD_USAGE = "LEGOGOD_RECORD_USAGE"
# 层数上限（纵向单轴）开关：只注入服务端子进程；不传时剥离继承值，走服务端默认 32 层。
ENV_MAX_LAYERS = layer_limit.ENV_MAX_LAYERS


def log(msg):
    """控制台可能是 GBK：打印失败不得把已经运行的任务打成崩溃。"""
    line = f"[e2e-round] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)


def _git(args):
    try:
        out = subprocess.check_output(["git"] + args, cwd=ROOT, stderr=subprocess.STDOUT)
        return out.decode("utf-8", "replace").strip()
    except Exception as exc:  # noqa: BLE001
        return f"(git 失败：{exc})"


def _experiment_requested(args, routes):
    """本轮是否要求启用实验路由：--routes 自动开启，或显式 --experiment。"""
    return bool(routes) or bool(getattr(args, "experiment", False))


def _service_env(args, routes):
    """启动服务用的子进程环境：按需注入 LEGOGOD_SHAPE_EXPERIMENT=1；未请求时显式移除。

    未请求实验时移除继承的同名开关，保证常规轮次（无 --routes/--experiment）服务默认关闭，
    不被父进程环境意外打开实验路由。

    LEGOGOD_SCALE_DETAIL / LEGOGOD_RECORD_USAGE 按本轮需要显式注入或移除：
    旧版轮次必须保证目标规模开关关闭（单变量对照），验收轮次需要费用取证。
    LEGOGOD_MAX_LAYERS 由 --max-layers 显式控制（14=旧基线，32=当前默认）：
    传了就注入该值；未传时移除继承值，确保服务端走默认层数上限，不混入外部环境。
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if _experiment_requested(args, routes):
        env[ENV_SHAPE_EXPERIMENT] = "1"
    else:
        env.pop(ENV_SHAPE_EXPERIMENT, None)
    scale = (getattr(args, "scale_detail", None) or "").strip().lower()
    if scale in ("on", "1", "true", "yes"):
        env[ENV_SCALE_DETAIL] = "1"
    else:
        env.pop(ENV_SCALE_DETAIL, None)
    if (getattr(args, "record_usage", None) or False):
        env[ENV_RECORD_USAGE] = "1"
    else:
        env.pop(ENV_RECORD_USAGE, None)
    max_layers = getattr(args, "max_layers", None)
    if max_layers is not None:
        env[ENV_MAX_LAYERS] = str(int(max_layers))
    else:
        env.pop(ENV_MAX_LAYERS, None)
    return env


def _shape_experiment_snapshot(args, routes, started_service):
    """记录实验开关的请求来源、是否由本轮注入、服务端实际值与外部服务说明。"""
    routes = list(routes or [])
    requested = _experiment_requested(args, routes)
    source = "routes" if routes else ("--experiment" if getattr(args, "experiment", False) else "none")
    parent = os.environ.get(ENV_SHAPE_EXPERIMENT)
    snap = {"envVar": ENV_SHAPE_EXPERIMENT, "requested": requested, "source": source,
            "injected": requested and started_service,
            "serverEnvValue": "1" if requested and started_service else None,
            "effective": requested if started_service else None,
            "parentEnvValue": parent, "note": None}
    if not started_service:
        snap["note"] = ("未由本轮启动服务（--no-server/--skip-run）：实验开关由外部服务决定，"
                        "路线是否生效以响应/记录中的 shapeRoute 核对为准")
    elif requested:
        snap["note"] = "由本轮启动服务时显式注入 LEGOGOD_SHAPE_EXPERIMENT=1"
    elif parent:
        snap["note"] = "父进程环境含该开关但本轮未请求，启动服务时已移除（默认关闭）"
    else:
        snap["note"] = "默认关闭（未注入实验开关）"
    return snap


def _parse_case_ids(spec):
    """解析案例清单：支持 C01,C02 与同前缀区间 C01-C05 / M01-M20（保持既有语义）。"""
    out = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        if "-" in part:
            lo, hi = part.split("-", 1)
            out += [f"{lo[0].upper()}{i:02d}" for i in range(int(lo[1:]), int(hi[1:]) + 1)]
        else:
            out.append(part)
    return out


def _arm_route_mode(arm, rec):
    """路线臂展示字段：rec 的真实 route/mode 优先，缺记录时从臂名 <route>-<mode> 还原。"""
    mode = rec.get("mode")
    route = rec.get("route")
    if arm and "-" in arm:
        arm_route, arm_mode = arm.split("-", 1)
        route = route or arm_route
        mode = mode or arm_mode
    return route or "—", mode or (arm or "—")


def _scale_detail_effective(records):
    """从逐题证据回填服务端实际生效值（scaleDetail.effective）。

    requested 是本轮请求/注入值，effective 必须是服务端实际生效值，二者不得混用。
    逐题证据由 tools/e2e_browser_20.py 从 /api/job 的 run_record.scaleMetrics 反推；
    没有逐题证据时返回 (None, 原因, [])，由调用方留 null 并写明原因，不猜。
    """
    values = []
    for key, rec in (records or {}).items():
        eff = (rec or {}).get("scaleDetailEffective") or {}
        value = eff.get("value")
        if value:
            values.append((str(key), value))
    if not values:
        return None, "无逐题证据（未采集服务端生效值）", []
    uniq = sorted({v for _, v in values})
    if len(uniq) == 1:
        return uniq[0], f"{len(values)} 例逐题取值一致（{uniq[0]}）", values
    return "mixed", "逐题取值不一致：" + "，".join(f"{k}={v}" for k, v in values), values


def _layer_cap_effective(records):
    """从逐题运行记录回填服务端实际生效的层数上限（scalePlan.layerCap）。

    requested 只是本轮请求/注入值；只有逐题证据里的 scalePlan.layerCap 才代表
    服务端在产线里真正生效的 MAX_LAYERS。无证据返回 (None, 原因, [])，不猜。
    """
    values = []
    for key, rec in (records or {}).items():
        rec = rec if isinstance(rec, dict) else {}
        rr = rec.get("runRecord") if isinstance(rec.get("runRecord"), dict) else {}
        result = rec.get("result") if isinstance(rec.get("result"), dict) else {}
        plan = rr.get("scalePlan") or result.get("scalePlan") or {}
        cap = plan.get("layerCap") if isinstance(plan, dict) else None
        if isinstance(cap, bool) or not isinstance(cap, (int, float)):
            continue
        values.append((str(key), int(cap)))
    if not values:
        return None, "无逐题证据（未采集服务端生效层数上限）", []
    uniq = sorted({v for _, v in values})
    if len(uniq) == 1:
        return uniq[0], f"{len(values)} 例逐题取值一致（{uniq[0]}）", values
    return "mixed", "逐题取值不一致：" + "，".join(f"{k}={v}" for k, v in values), values


def _check_failures(keys, records):
    """汇总路线/模式核对未通过的臂名：供 round-summary.md 与运行日志共用。"""
    bad_route, bad_mode = [], []
    for cid, arm in keys:
        rec = records.get((cid, arm)) or {}
        if (rec.get("routeCheck") or {}).get("ok") is False:
            bad_route.append(f"{cid}-{arm}")
        if (rec.get("modeCheck") or {}).get("ok") is False:
            bad_mode.append(f"{cid}-{arm}")
    return bad_route, bad_mode


def environment_snapshot(args, started_at, routes=None, started_service=True):
    """记录可审计的环境事实（绝不记录 API Key）。"""
    routes = parse_routes(routes)
    env_model = os.environ.get("LEGOGOD_MODEL")
    model_file = ""
    try:
        from legogod.llm import config  # 延迟导入：避免未配置时启动失败
        cfg = config()
        model_file = cfg.get("model")
    except Exception as exc:  # noqa: BLE001
        model_file = f"(配置读取失败：{exc})"
    # 本轮请求的目标规模开关取值（注入值）；服务端实际生效值由逐题证据回填。
    scale_requested = str(getattr(args, "scale_detail", "") or "").strip().lower() in (
        "on", "1", "true", "yes")
    snap = {
        "label": args.label,
        "startedAt": started_at,
        "outdir": os.path.abspath(args.out),
        "cases": args.cases,
        "concurrency": args.concurrency,
        "timeoutS": args.timeout,
        "port": args.port,
        "baseUrl": f"http://127.0.0.1:{args.port}",
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "modelEnvVar": env_model,
        "modelConfigured": model_file,
        "actualModel": model_file,
        "codeHead": _git(["rev-parse", "HEAD"]),
        "codeBranch": _git(["rev-parse", "--abbrev-ref", "HEAD"]),
        "worktreeDirty": bool(_git(["status", "--porcelain"]).strip()),
        "worktreeStatus": _git(["status", "--porcelain"])[:4000],
        "frozenNote": args.frozen_note or "",
        # 本轮版本标签（old/new）：新旧对照必须显式标注，避免混淆两轮产物
        "variant": getattr(args, "variant", None),
        # 目标规模功能开关：requested 是本轮请求/注入值，effective 必须是服务端实际生效值，
        # 两者不得混用——LEGOGOD_SCALE_DETAIL 只注入服务端子进程，跑批器进程自己的环境
        # 说明不了服务端行为（逐题 env 快照曾因此恒为 off，不能当开关证据）。
        # effective 由逐题证据回填（main 里按 records 汇总），没有逐题证据时留 null 并写明原因。
        "scaleDetail": {"envVar": ENV_SCALE_DETAIL,
                        "requested": getattr(args, "scale_detail", None),
                        "injected": bool(scale_requested and started_service),
                        "effective": None,
                        "effectiveSource": "逐题 /api/job 的 result.run_record.scaleMetrics",
                        "effectiveNote": None,
                        "effectiveValues": [],
                        "note": "requested=本轮请求值；injected=是否真的注入了服务端子进程；"
                                "effective=服务端实际生效值（由逐题证据回填，无证据时为 null）"},
        # 层数上限（纵向单轴）单变量留证：requested=--max-layers 值（None=走默认）；
        # injected=是否注入服务端子进程；effective 由逐题 scalePlan.layerCap 回填。
        "layerCap": {"envVar": ENV_MAX_LAYERS,
                     "requested": getattr(args, "max_layers", None),
                     "default": layer_limit.DEFAULT_MAX_LAYERS,
                     "allowedRange": [layer_limit.MIN_MAX_LAYERS,
                                      layer_limit.MAX_MAX_LAYERS],
                     "injected": bool(getattr(args, "max_layers", None) is not None
                                      and started_service),
                     "effective": None,
                     "effectiveSource": "逐题 /api/job 的 result.run_record.scalePlan.layerCap",
                     "effectiveNote": None,
                     "effectiveValues": [],
                     "note": f"requested=本轮请求值（None=不注入，服务端默认 "
                             f"{layer_limit.DEFAULT_MAX_LAYERS} 层）；"
                             "effective=服务端实际生效值（由逐题证据回填，无证据时为 null）"},
        "recordUsage": {"envVar": ENV_RECORD_USAGE,
                        "requested": bool(getattr(args, "record_usage", False)),
                        "note": "开启后 run 记录落盘逐次调用/用量/费用；未开启时费用不可核验"},
        # 环境原因（模型端点 429）同条件复跑：只复跑、不排除失败样本。
        # 首跑失败记录归档在 <CASE>/<arm>/env-failed-r*.json，复跑记录带 envRetried 标记。
        "envRetry": {"rounds": int(getattr(args, "env_retry_rounds", 0) or 0),
                     "cooldownS": float(getattr(args, "env_retry_cooldown", 0) or 0),
                     "policy": "模型端点 429 属环境原因，同条件复跑并逐条披露；产品类失败不重跑；"
                               "分母仍为发起任务数，不排除任何失败样本"},
        # 路线对照实验：routes 为 None 表示常规轮次；实验开关与注入情况逐轮留证。
        "routes": list(routes) if routes else None,
        "shapeExperiment": _shape_experiment_snapshot(args, routes, started_service),
        # 单题费用上限：仓库暂无自动预算配置，提供 --budget 时如实记录，未提供记未知
        "budget": {"perTask": getattr(args, "budget", None),
                   "source": "--budget" if getattr(args, "budget", None) is not None else None,
                   "note": "单题费用上限；未提供时为未知，不按零成本比较"},
        # 单变量实验的环境开关（值空表示未设置，使用默认行为）
        # 2026-11-14 几何契约 A/B：LEGOGOD_GEOMETRY_CONTRACT 是唯一实验变量，必须逐轮留证。
        "experimentEnv": {name: os.environ.get(name)
                          for name in ("LEGOGOD_SHAPE_IMPROVE",
                                       "LEGOGOD_CHAIN_ORDER", "LEGOGOD_DYNAMIC_QUOTA",
                                       "LEGOGOD_STRUCT_CANDIDATES", "LEGOGOD_DYNAMIC_DRAW_BUDGET",
                                       "LEGOGOD_GEOMETRY_CONTRACT",
                                       ENV_SCALE_DETAIL, ENV_RECORD_USAGE,
                                       ENV_MAX_LAYERS,
                                       ENV_SHAPE_EXPERIMENT, "LEGOGOD_SHAPE_ROUTE",
                                       "LEGOGOD_VISION_MODEL", "LEGOGOD_IMAGE_MODEL")},
        # 注意：experimentEnv 读的是跑批器进程自身的环境；服务端子进程的实际环境见
        # scaleDetail.injected / scaleDetail.effective（后者才是服务端生效值）。
        "experimentEnvNote": "跑批器进程自身的环境变量，不代表服务端子进程的实际环境",
    }
    return snap


def _wait_service(base_url, timeout_s=120):
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base_url + "/api/parts", timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1)
    log(f"服务未就绪：{last}")
    return False


def _copy_evidence(outdir, case_id, record, arm=None):
    """把该例的 run/模型/方案/步骤文件复制进 <out>/<CASE>[/<arm>]/evidence/。"""
    dest = os.path.join(outdir, case_id, arm, "evidence") if arm else os.path.join(
        outdir, case_id, "evidence")
    os.makedirs(dest, exist_ok=True)
    copied = []
    run_id = record.get("runId") or (record.get("result") or {}).get("run_id")
    run_path = os.path.join(ROOT, "artifacts", f"run_{run_id}.json") if run_id else None
    if run_path and os.path.isfile(run_path):
        shutil.copy2(run_path, dest)
        copied.append(os.path.basename(run_path))
        try:
            with open(run_path, encoding="utf-8") as f:
                run = json.load(f)
        except (OSError, ValueError):
            run = {}
        for key, name in (run.get("artifacts") or {}).items():
            src = os.path.join(ROOT, "artifacts", name)
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(dest, os.path.basename(name)))
                copied.append(os.path.basename(name))
        # 路线专属证据（如 D 参考图/探测记录）：复制 routeExperiment 中 artifacts 下已存在文件
        route_meta = run.get("routeExperiment")
        if isinstance(route_meta, dict):
            _copy_route_media_files(dest, route_meta, copied)
    # 拼装步骤文档按 run_id 后 8 位匹配
    if run_id:
        for src in glob.glob(os.path.join(ROOT, "artifacts", f"拼装步骤_*_{run_id}.md")):
            shutil.copy2(src, dest)
            copied.append(os.path.basename(src))
    copied += _copy_attempt_evidence(dest, record, run_id)
    return copied


def _copy_attempt_evidence(dest, record, main_run_id):
    """归档原任务其它尝试（高保真失败后快速保底等）的 run/模型/首次画稿取证到 evidence/attempts/。

    首次画稿口径要求取「原任务首次尝试」的首次画稿，不能只保留最终交付尝试的取证；
    这里按 result.attempts_detail 的 run_id 复制原始尝试产物（受限白名单，不复制无关文件）。
    """
    result = record.get("result") if isinstance(record.get("result"), dict) else {}
    attempts = result.get("attempts_detail")
    if not isinstance(attempts, list):
        return []
    adir = os.path.join(dest, "attempts")
    copied = []
    for item in attempts:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("run_id") or "").strip()
        if not rid or rid == main_run_id:
            continue
        run_path = os.path.join(ROOT, "artifacts", f"run_{rid}.json")
        if not os.path.isfile(run_path):
            continue
        os.makedirs(adir, exist_ok=True)
        target_run = os.path.join(adir, os.path.basename(run_path))
        if not os.path.isfile(target_run):
            shutil.copy2(run_path, target_run)
            copied.append("attempts/" + os.path.basename(run_path))
        try:
            with open(run_path, encoding="utf-8") as f:
                run = json.load(f)
        except (OSError, ValueError):
            run = {}
        for _key, name in (run.get("artifacts") or {}).items():
            src = os.path.join(ROOT, "artifacts", name)
            target = os.path.join(adir, os.path.basename(name))
            if os.path.isfile(src) and not os.path.exists(target):
                shutil.copy2(src, target)
                copied.append("attempts/" + os.path.basename(name))
        for src in glob.glob(os.path.join(ROOT, "artifacts", f"first_draw_*_{rid}.json")):
            target = os.path.join(adir, os.path.basename(src))
            if not os.path.exists(target):
                shutil.copy2(src, target)
                copied.append("attempts/" + os.path.basename(src))
        for src in glob.glob(os.path.join(ROOT, "artifacts", f"拼装步骤_*_{rid}.md")):
            target = os.path.join(adir, os.path.basename(src))
            if not os.path.exists(target):
                shutil.copy2(src, target)
                copied.append("attempts/" + os.path.basename(src))
    return copied


def _copy_route_media_files(dest, route_meta, copied):
    """复制 run.routeExperiment 中位于 artifacts 下的证据文件（参考图/媒体 meta/探测记录）。"""
    root_norm = os.path.normcase(os.path.abspath(os.path.join(ROOT, "artifacts")))
    seen, stack = set(), [route_meta]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            stack.extend(item.values())
            continue
        if isinstance(item, (list, tuple)):
            stack.extend(item)
            continue
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or len(text) > 1000 or "\n" in text:
            continue
        src = os.path.abspath(text if os.path.isabs(text) else os.path.join(ROOT, text))
        if src in seen:
            continue
        seen.add(src)
        try:
            under = os.path.commonpath([os.path.normcase(src), root_norm]) == root_norm
        except ValueError:  # 跨盘符等异常路径：不复制
            continue
        name = os.path.basename(src)
        target = os.path.join(dest, name)
        if not under or not os.path.isfile(src) or name in copied or os.path.exists(target):
            continue
        try:
            shutil.copy2(src, target)
            copied.append(name)
        except OSError:
            continue


def _read_case_record(outdir, case_id, arm=None):
    path = (os.path.join(outdir, case_id, arm, f"{case_id}.json") if arm
            else os.path.join(outdir, f"{case_id}.json"))
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _summary_markdown(env, case_ids, records, outdir, modes=None, routes=None, arm_keys=None):
    """写轮次汇总：旧轮/双模式轮格式不变；路线轮增加路线列与逐例核对说明。"""
    dual = bool(modes)
    route_mode = bool(routes)
    lines = ["# 真实 E2E 轮次汇总", "",
             f"- 轮次标签：{env['label']}",
             f"- 开始时间：{env['startedAt']}；结束时间：{env['finishedAt']}",
             f"- 代码 HEAD：`{env['codeHead']}`；工作区有未提交改动：{env['worktreeDirty']}",
             f"- 实际模型配置：`{env['modelConfigured']}`（环境变量覆盖：{env['modelEnvVar'] or '无'}）",
             f"- 并发：{env['concurrency']}；单例墙钟上限：{env['timeoutS']}s；服务：{env['baseUrl']}",
             f"- 案例：{env['cases']}"]
    sd = env.get("scaleDetail") or {}
    if sd:
        # 请求值与生效值分开写清：requested 只是本轮请求/注入值，生效值才有证据支撑
        lines.append(f"- 目标规模开关：请求={sd.get('requested')}；注入服务端子进程="
                     f"{sd.get('injected')}；服务端实际生效值={sd.get('effective') or '未知'}"
                     f"（{sd.get('effectiveNote') or '未回填'}）")
    lc = env.get("layerCap") or {}
    if lc and (lc.get("requested") is not None or lc.get("effective") is not None):
        lines.append(f"- 层数上限：请求={lc.get('requested')}；注入服务端子进程="
                     f"{lc.get('injected')}；服务端实际生效值={lc.get('effective') or '未知'}"
                     f"（{lc.get('effectiveNote') or '未回填'}）")
    if route_mode:
        lines.append(f"- 路线臂：{', '.join(routes)}（同一案例各臂相邻提交，奇偶案例交换先后；"
                     "经 X-Legogod-Shape-Route 请求头路由，实测 shapeRoute 逐例核对）")
        exp = env.get("shapeExperiment") or {}
        if exp:
            lines.append(f"- 实验开关：`{exp.get('envVar')}` 请求={exp.get('requested')} "
                         f"注入={exp.get('injected')} 服务端值={exp.get('serverEnvValue')}")
        budget = env.get("budget") or {}
        if budget.get("perTask") is not None:
            lines.append(f"- 单题费用上限：{budget.get('perTask')}（来源 {budget.get('source')}）")
    elif dual:
        lines.append(f"- 双模式臂：{', '.join(modes)}（同一案例两臂相邻提交，奇偶案例交换先后）")
    if route_mode:
        lines += ["",
                  "| 案例 | 路线 | 模式 | 名称 | job | run | 状态 | 四态 | 任务成功 | 断言通过 | 耗时(s) | 体素 | 部位 | 视觉分 |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        keys = list(arm_keys) if arm_keys is not None else [
            (cid, arm) for cid in case_ids for (c, arm) in records if c == cid]
    else:
        lines += ["",
                  "| 案例 | 模式 | 名称 | job | run | 状态 | 四态 | 任务成功 | 断言通过 | 耗时(s) | 体素 | 部位 | 视觉分 |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        keys = [(cid, arm) for cid in case_ids for arm in (modes or [None])] if dual \
            else [(cid, None) for cid in case_ids]
    total = delivered = asserted = 0
    for cid, arm in keys:
        rec = (records.get((cid, arm)) if (dual or route_mode) else records.get(cid)) or {}
        metrics = (rec.get("assertion") or {}).get("metrics") or {}
        result = rec.get("result") or {}
        ok = bool(rec.get("taskOk"))
        asserted_ok = bool(rec.get("assertOk"))
        delivered += 1 if ok else 0
        asserted += 1 if asserted_ok else 0
        total += 1
        review = metrics.get("review_overall")
        if review is None:
            review = (result.get("review") or {}).get("scores", {}).get("overall")
        if route_mode:
            route_text, mode_text = _arm_route_mode(arm, rec)
            review_text = "未评审" if mode_text == "fast" else review
            lines.append(f"| {cid} | {route_text} | {mode_text} | {rec.get('name')} | "
                         f"`{rec.get('job_id')}` | `{rec.get('runId')}` | {rec.get('status')} | "
                         f"{rec.get('outcome')} | {ok} | {asserted_ok} | "
                         f"{rec.get('elapsedFinal') or rec.get('elapsedS')} | {metrics.get('voxels')} | "
                         f"{metrics.get('parts')} | {review_text} |")
        else:
            review_text = "未评审" if (dual and arm == "fast") else review
            lines.append(f"| {cid} | {arm or '—'} | {rec.get('name')} | `{rec.get('job_id')}` | "
                         f"`{rec.get('runId')}` | {rec.get('status')} | {rec.get('outcome')} | "
                         f"{ok} | {asserted_ok} | "
                         f"{rec.get('elapsedFinal') or rec.get('elapsedS')} | {metrics.get('voxels')} | "
                         f"{metrics.get('parts')} | {review_text} |")
    lines += ["", f"任务完成 {delivered}/{total}；结果断言通过 {asserted}/{total}。", ""]
    retried = []
    for cid, arm in keys:
        rec = (records.get((cid, arm)) if (dual or route_mode) else records.get(cid)) or {}
        if rec.get("envRetried"):
            retried.append("%s/%s(r%s)" % (cid, arm or "—", rec.get("envRetryPass") or "?"))
    if retried:
        lines.append(f"环境原因（模型端点 429）同条件复跑 {len(retried)} 个任务："
                     + "、".join(retried) + "。首跑失败记录见各臂 `env-failed-r*.json`，"
                     "复跑记录带 `envRetried`/`envRetryPass` 标记；分母仍为发起任务数。")
    if route_mode:
        bad_route, bad_mode = _check_failures(keys, records)
        lines.append(f"路线核对未通过：{', '.join(bad_route) or '无'}；"
                     f"模式核对未通过：{', '.join(bad_mode) or '无'}。")
        lines.append("原始证据：各例 `<CASE>/<arm>/<CASE>.json`（任务快照/四 Tab/页面错误/断言）、"
                     "`<CASE>/<arm>/evidence/`（run JSON、模型、方案、拼装步骤）与 "
                     "`<CASE>/<arm>/*.png`；arm 为 `<路线>-<实际模式>`（如 `A-fast`）。")
    else:
        lines.append("原始证据：各例 `<CASE>.json`（任务快照/四 Tab/页面错误/断言）与 "
                     "`<CASE>/evidence/`（run JSON、模型、方案、拼装步骤）、`<CASE>/*.png`（截图）。")
    if dual and not route_mode:
        lines += ["", "双模式逐例对比与耗时/请求数统计见 `mode20-comparison.md`（由 "
                      "`python -m tools.e2e_mode20_report --round <本轮目录>` 生成）。"]
    path = os.path.join(outdir, "round-summary.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="真实 E2E 全量轮运行器（启动真实服务 + 真实浏览器 E2E + 取证）")
    ap.add_argument("--cases", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--label", default="dev")
    ap.add_argument("--port", type=int, default=8611)
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--stagger", type=float, default=0.0,
                    help="相邻任务提交的错峰间隔（秒）：降低模型端点瞬时并发，避免 429 限流")
    ap.add_argument("--timeout", type=int, default=2100)
    ap.add_argument("--frozen-note", default="", help="冻结确认轮填写冻结说明（代码/断言冻结口径）")
    ap.add_argument("--modes", default=None,
                    help="双模式轮（如 fast,fidelity）：转发给浏览器执行器，按 <CASE>/<arm>/ 取证")
    ap.add_argument("--routes", default=None,
                    help="路线对照轮（如 A,B）：转发给浏览器执行器；自动注入 "
                         "LEGOGOD_SHAPE_EXPERIMENT=1；M 组可配 --modes fast，R 组不传 --modes")
    ap.add_argument("--experiment", action="store_true",
                    help="显式启用实验路由（启动服务时注入 LEGOGOD_SHAPE_EXPERIMENT=1）；"
                         "--routes 时自动开启")
    ap.add_argument("--budget", type=float, default=None,
                    help="单题费用上限（记录到 environment.json；不自动拦截）")
    ap.add_argument("--scale-detail", choices=("on", "off"), default="off",
                    help="目标规模功能开关（LEGOGOD_SCALE_DETAIL）：on=本轮启用新功能，"
                         "off=旧版对照（默认关闭，保证单变量对照）")
    ap.add_argument("--max-layers", type=int, default=None,
                    help=f"层数上限（LEGOGOD_MAX_LAYERS，2..32；当前默认 "
                         f"{layer_limit.DEFAULT_MAX_LAYERS}）：如 14=旧基线回退；"
                         "只注入服务端子进程并逐题回填实际生效值。不传=不注入，走服务端默认")
    ap.add_argument("--record-usage", action="store_true",
                    help="在 run 记录里落盘逐次调用/用量/费用（LEGOGOD_RECORD_USAGE=1）；"
                         "验收取证需要，否则费用不可核验")
    ap.add_argument("--env-retry-rounds", type=int, default=0,
                    help="因模型端点限流（HTTP 429）等环境原因失败的任务，同条件复跑的轮数"
                         "（复跑记录留痕，分母不变）")
    ap.add_argument("--env-retry-cooldown", type=float, default=180.0,
                    help="环境原因复跑前的冷却时间（秒）")
    ap.add_argument("--variant", default=None,
                    help="本轮版本标签（如 old/new），写入 environment.json 便于新旧对照")
    ap.add_argument("--skip-boundaries", action="store_true")
    ap.add_argument("--no-server", action="store_true", help="复用外部已启动的服务（调试用）")
    ap.add_argument("--skip-run", action="store_true", help="只做取证/汇总（复用已有单例 JSON）")
    ap.add_argument("--resume", action="store_true",
                    help="断点续跑：跳过本轮已完成案例（与 --skip-run 的「只汇总」不同）")
    args = ap.parse_args(argv)
    if args.max_layers is not None and not (
            layer_limit.MIN_MAX_LAYERS <= args.max_layers <= layer_limit.MAX_MAX_LAYERS):
        ap.error("--max-layers 必须在 %d..%d 之间（当前 %r）"
                 % (layer_limit.MIN_MAX_LAYERS, layer_limit.MAX_MAX_LAYERS,
                    args.max_layers))

    routes = parse_routes(args.routes) if args.routes is not None else None
    modes = [x.strip() for x in args.modes.split(",") if x.strip()] if args.modes else None
    case_ids = _parse_case_ids(args.cases)
    plan, arm_keys = None, None
    if routes and case_ids:
        if modes is None and all(c.upper().startswith("M") for c in case_ids):
            # 主对照用快速模式：M 组路线轮未显式给 --modes 时默认 fast
            modes = ["fast"]
            log("路线对照：M 组未显式给 --modes，按主对照默认 fast")
        # 与浏览器执行器共用同一份展开逻辑，同时提前校验 --modes 只适用于 M 组
        plan = parse_browser_cases(",".join(case_ids), modes, routes)
        arm_keys = [(c["id"], c["arm"]) for c in plan]
        log(f"路线臂计划：{len(arm_keys)} 臂（路线 {','.join(routes)}）")
    elif routes:
        plan, arm_keys = [], []
    outdir = os.path.abspath(args.out)
    os.makedirs(outdir, exist_ok=True)
    started_at = datetime.now().isoformat(timespec="seconds")
    started_service = (not args.skip_run) and (not args.no_server)
    env = environment_snapshot(args, started_at, routes=routes, started_service=started_service)
    base_url = f"http://127.0.0.1:{args.port}"

    proc = None
    try:
        if not args.skip_run:
            if not args.no_server:
                log(f"启动真实服务（{base_url}）…")
                if _experiment_requested(args, routes):
                    log(f"实验开关：注入 {ENV_SHAPE_EXPERIMENT}=1"
                        f"（来源：{'--routes' if routes else '--experiment'}）")
                if getattr(args, "max_layers", None) is not None:
                    log(f"层数上限：注入 {ENV_MAX_LAYERS}={args.max_layers}（服务端子进程）")
                envlog = os.path.join(outdir, "server.log")
                handle = open(envlog, "w", encoding="utf-8")
                child_env = _service_env(args, routes)
                proc = subprocess.Popen([sys.executable, "-m", "legogod", str(args.port)],
                                        cwd=ROOT, env=child_env,
                                        stdout=handle, stderr=subprocess.STDOUT)
                proc._log_handle = handle  # noqa: SLF001
                if not _wait_service(base_url):
                    log("❌ 服务未就绪，终止本轮")
                    return 2
            cmd = [sys.executable, "-m", "tools.e2e_browser_20", "--base-url", base_url,
                   "--cases", args.cases, "--concurrency", str(args.concurrency),
                   "--timeout", str(args.timeout), "--out", outdir, "--allow-failures"]
            if getattr(args, "stagger", 0):
                # 错峰提交：模型端点限流时降低瞬时并发压力（只影响提交节奏，不改判定口径）
                cmd += ["--stagger", str(args.stagger)]
            if modes:
                cmd += ["--modes", ",".join(modes)]
            if routes:
                cmd += ["--routes", ",".join(routes)]
            if args.skip_boundaries:
                cmd.append("--skip-boundaries")
            if getattr(args, "resume", False):
                # 断点续跑：跳过本轮已完成的案例（不是 --skip-run 的「只汇总」语义）
                cmd.append("--resume")
            if int(getattr(args, "env_retry_rounds", 0) or 0) > 0:
                # 环境原因（模型端点 429）同条件复跑：复跑留痕、分母不变
                cmd += ["--env-retry-rounds", str(args.env_retry_rounds),
                        "--env-retry-cooldown", str(args.env_retry_cooldown)]
            log("运行：" + " ".join(cmd))
            code = subprocess.call(cmd, cwd=ROOT, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            log(f"浏览器执行器退出码 {code}（--allow-failures：退出码 0 不代表验收通过）")
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=20)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            handle = getattr(proc, "_log_handle", None)
            if handle is not None:
                try:
                    handle.close()
                except Exception:  # noqa: BLE001
                    pass
            log("服务已停止")

    env["finishedAt"] = datetime.now().isoformat(timespec="seconds")
    env["modes"] = modes
    env["routes"] = list(routes) if routes else None
    if routes:
        env["armPlan"] = [{"case": c["id"], "arm": c.get("arm"), "runKey": c.get("runKey"),
                           "route": c.get("route"), "mode": c.get("mode"),
                           "modeSelect": c.get("modeSelect")} for c in (plan or [])]
    records = {}
    arm_mode = bool(modes) or bool(routes)
    if routes:
        keys = list(arm_keys)
    elif modes:
        keys = [(cid, arm) for cid in case_ids for arm in (modes or [None])]
    else:
        keys = [(cid, None) for cid in case_ids]
    for cid, arm in keys:
        rec = _read_case_record(outdir, cid, arm)
        if rec is None:
            records[(cid, arm) if arm_mode else cid] = {}
            continue
        records[(cid, arm) if arm_mode else cid] = rec
        if rec.get("runId"):
            copied = _copy_evidence(outdir, cid, rec, arm)
            rec["evidenceCopied"] = copied
    if routes or modes:
        bad_route, bad_mode = _check_failures(keys, records)
        if bad_route:
            log(f"⚠ 路线核对未通过：{bad_route}")
        if bad_mode:
            log(f"⚠ 模式核对未通过：{bad_mode}")
    # 服务端实际生效值由逐题证据回填（requested 只是本轮请求/注入值，不得当成生效值）
    effective, effective_note, effective_values = _scale_detail_effective(records)
    env["scaleDetail"]["effective"] = effective
    env["scaleDetail"]["effectiveNote"] = effective_note
    env["scaleDetail"]["effectiveValues"] = effective_values
    log(f"目标规模开关：请求={env['scaleDetail']['requested']} "
        f"注入={env['scaleDetail']['injected']} 服务端生效值={effective or '未知'}"
        f"（{effective_note}）")
    cap_effective, cap_note, cap_values = _layer_cap_effective(records)
    env["layerCap"]["effective"] = cap_effective
    env["layerCap"]["effectiveNote"] = cap_note
    env["layerCap"]["effectiveValues"] = cap_values
    cap_req = env["layerCap"]["requested"]
    expected_cap = cap_req if cap_req is not None else layer_limit.DEFAULT_MAX_LAYERS
    env["layerCap"]["consistent"] = (
        None if (cap_req is None and cap_effective is None) else (cap_effective == expected_cap))
    if cap_req is not None:
        log(f"层数上限：请求={cap_req} 注入={env['layerCap']['injected']} "
            f"服务端生效值={cap_effective or '未知'}（{cap_note}）")
        if cap_effective is not None and cap_effective != expected_cap:
            log(f"⚠ 层数上限请求 {expected_cap} 与服务端生效 {cap_effective} 不一致")
    with open(os.path.join(outdir, "environment.json"), "w", encoding="utf-8") as f:
        json.dump(env, f, ensure_ascii=False, indent=1)
    path = _summary_markdown(env, case_ids, records, outdir, modes=modes,
                             routes=routes, arm_keys=arm_keys if routes else None)
    try:
        shown = os.path.relpath(path, ROOT)
    except ValueError:  # 跨盘符（如临时目录在 C:、项目在 D:）时 relpath 不可用
        shown = path
    log(f"轮次汇总：{shown}")
    recorded = sum(1 for k in keys if records.get(k))
    log(f"记录 {recorded}/{len(keys)} 例")
    missing = [f"{cid}-{arm}" if arm_mode else cid for cid, arm in keys
               if not records.get((cid, arm) if arm_mode else cid)]
    if missing:
        log(f"⚠ 缺结果：{missing}")
    return 0 if not missing else 2


if __name__ == "__main__":
    sys.exit(main())
