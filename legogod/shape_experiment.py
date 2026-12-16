# ============================================================
# 造型生成路线实验入口（仅 LEGOGOD_SHAPE_EXPERIMENT=1 时启用；默认关闭生产行为不变）。
#
# 控制变量约定：
# - A = 现有自然语言生成三维算子（原样走 workflow_phases 的 plan/draw，本模块不介入）；
# - B/C/D/E 只替换「造型生成方式」：共用同一 plan 阶段、同一算子闭集编译、
#   部位绑定、突显门禁、几何契约、版本链、统一校验与求解/产物主链；
# - 候选产物必须是标准 save_design3 args，经 check_save3_schema + accept_design3 进入主链，
#   不允许绕过门禁或直接 promote；
# - 路线专属服务（参考图/视觉/网格）请求与失败如实写入 routeExperiment，不伪造。
# ============================================================
import os

from . import llm
from . import run_observability as obs
from . import workflow_ops as wops
from . import workflow_phases as wph
from .paths import ARTIFACTS_DIR

MAX_ROUTE_ATTEMPTS = 2
ROUTE_INFO = {
    "A": {"designMode": "natural_language_operator_llm", "plan": "llm", "draw": "llm"},
    "B": {"designMode": "parametric_operator_dsl", "plan": "shared_llm",
          "draw": "llm_dsl_expand_to_standard_ops"},
    "C": {"designMode": "part_layout_then_refine_merge", "plan": "shared_llm",
          "draw": "layout_then_per_part_refine_merge"},
    "D": {"designMode": "image_guided_operator_llm", "plan": "shared_llm",
          "draw": "reference_image_then_vision_to_ops"},
    "E": {"designMode": "mesh_to_voxel", "plan": "shared_llm",
          "draw": "mesh_then_voxelize"},
}


def _failure(message, kind="route", stage="shape", info=None):
    from .workflow import GenerationFailure
    return GenerationFailure(message, kind=kind, stage=stage, info=info or {})


def route_status(route):
    """路线可用状态：ready=可运行；unverified/pending=未验证（方案允许记未验证，不算失败）。"""
    route = obs.resolve_route(route)
    if route in ("A", "B", "C"):
        return "ready"
    try:
        from . import shape_route_de
        return (getattr(shape_route_de, "ROUTE_STATUS", {}) or {}).get(route, "pending")
    except ImportError:
        return "pending"


def route_notes(route):
    """路线状态说明（未验证原因/探测结论）。"""
    try:
        from . import shape_route_de
        return (getattr(shape_route_de, "ROUTE_NOTES", {}) or {}).get(route, "")
    except ImportError:
        return "路线模块未接入"


def available_routes():
    """当前可真实运行的路线（供运行编排跳过未验证路线）。"""
    return [r for r in obs.VALID_ROUTES if route_status(r) == "ready"]


class RouteHelpers:
    """候选路线共用上下文：统一走 chain.chat_fn（用量/截止/取消受主链约束），
    并提供媒体目录与视觉模型调用入口。"""

    def __init__(self, chain, meta):
        self.chain = chain
        self.meta = meta
        self.route = getattr(chain, "shape_route", "A")
        self.clock = chain.clock
        self.deadline = chain.model_deadline
        self.run_id = chain.run_id
        self.out_dir = os.path.join(ARTIFACTS_DIR, "shape-eval", "media", chain.run_id)
        self.chat_fn = chain.chat_fn
        self.requests = 0

    def emit(self, kind, text, meta=None):
        self.chain.emit(kind, text, meta)

    def vision_chat_fn(self, messages, **kw):
        """路线专属视觉模型调用：必须显式配置 LEGOGOD_VISION_MODEL，经同一增量观测记录。"""
        model = kw.pop("model", None) or (os.environ.get(obs.ENV_VISION_MODEL) or "").strip()
        if not model:
            raise RuntimeError("未配置视觉模型（LEGOGOD_VISION_MODEL）")
        return self.chat_fn(messages, model=model, **kw)

    def chat(self, phase, messages, max_tokens=65536, temperature=0.2,
             reasoning_effort=None, model=None, timeout=600):
        """受截止/取消/主链预算约束的一次非流式模型调用；返回响应 dict。"""
        from .workflow import CancelledError
        chain = self.chain
        chain.check_cancel()
        remaining = chain.remaining_model()
        if remaining <= 0:
            raise _failure("距模型调用截止不足 90 秒余量，停止造型路线调用",
                           kind="deadline", stage=phase)
        if chain.phase != phase:
            chain.begin_phase(phase)
        chain.phase_requests += 1
        self.requests += 1
        kw = {"max_tokens": max_tokens, "temperature": temperature,
              "deadline": self.deadline, "timeout": min(timeout, max(1.0, remaining))}
        if reasoning_effort:
            kw["reasoning_effort"] = reasoning_effort
        if model:
            kw["model"] = model
        try:
            resp = self.chat_fn(messages, **kw)
        except llm.LLMCancelled:
            raise CancelledError() from None
        except llm.LLMDeadline:
            raise _failure("模型调用截止已到，停止造型路线调用", kind="deadline", stage=phase) from None
        except Exception as exc:  # noqa: BLE001 - 路线模型失败按任务失败如实上报
            raise _failure(f"路线 {self.route} 模型调用失败（{type(exc).__name__}）：{exc}",
                           kind="route_llm", stage=phase) from exc
        chain.emit("info", f"路线 {self.route} · 阶段 {phase}：模型返回 {len(resp.get('content') or '')} 字符，"
                           f"finish={resp.get('finish')}，HTTP {resp.get('requests', 1)} 次")
        return resp

    def parse_json(self, resp, phase):
        """从模型文本提取 JSON 对象；失败抛带阶段信息的异常，由调用方按重试处理。"""
        text = (resp or {}).get("content") or ""
        obj = None
        try:
            obj = llm.parse_json(text)
        except Exception:  # noqa: BLE001
            for cand in llm.iter_json_objects(text):
                if isinstance(cand, dict):
                    obj = cand
                    break
        if not isinstance(obj, dict):
            raise ValueError(f"阶段 {phase} 未返回可解析的 JSON 对象（finish={(resp or {}).get('finish')}）")
        return obj


def _normalize_args(chain, args, route):
    """补齐 save_design3 顶层必需字段（不代写 ops/部位；缺 ops 由 Schema 校验打回）。"""
    args = dict(args or {})
    plan = chain.plan or {}
    if "ops" not in args and isinstance(args.get("design"), dict):
        args = dict(args["design"])
    args.setdefault("name", "乐高模型")
    args.setdefault("slug", f"shape-route-{route.lower()}")
    if not args.get("features"):
        args["features"] = list(plan.get("features") or [])
    if not args.get("defaultPart"):
        solid = [p["id"] for p in (chain.parts_norm or []) if (p.get("role") or "solid") == "solid"]
        pool = solid or [p["id"] for p in (chain.parts_norm or [])]
        args["defaultPart"] = pool[0] if pool else ""
    args.setdefault("notes", f"造型路线 {route} 实验产物")
    return args


def _accept_feedback(chain):
    """把最近一次编译/门禁/契约拒绝整理成给路线模型的修正反馈。"""
    errors = []
    if chain.failures:
        last = chain.failures[-1]
        errors += [str(e) for e in (last.get("errors") or [])[:6]]
    if chain.last_rejection:
        summary = str(chain.last_rejection.get("summary") or "").strip()
        if summary and summary not in errors:
            errors.append(summary[:240])
    if not errors and getattr(chain, "last_compile_reject", None):
        errors.append("算子编译失败（详见上一轮错误）")
    if not errors:
        errors.append("候选未通过编译或突显门禁")
    return ("上次造型未通过编译/门禁/部位契约，请逐条修正后输出完整 save_design3：\n- "
            + "\n- ".join(errors[:8]))


def _builder_for(route):
    if route in ("B", "C"):
        from . import shape_route_bc
        return shape_route_bc.build_route_b if route == "B" else shape_route_bc.build_route_c
    from . import shape_route_de
    return shape_route_de.build_route_d if route == "D" else shape_route_de.build_route_e


def run_candidate(chain):
    """候选路线造型生成：共用 plan → 路线生成 → 同一门禁/编译 → 至多两次尝试。

    返回 True 表示已通过门禁并把候选晋升为主链设计；失败抛 GenerationFailure
    （route_unverified 表示路线未验证，按方案不算失败但不得伪装成已运行）。
    """
    route = getattr(chain, "shape_route", "A")
    if route == "A":
        return False
    if not obs.experiment_enabled():
        raise _failure("造型路线实验入口未开启（LEGOGOD_SHAPE_EXPERIMENT=1）",
                       kind="route_disabled", stage="route")
    status = route_status(route)
    if status != "ready":
        raise _failure(f"路线 {route} 未验证（{status}）：{route_notes(route) or '缺少外部服务/原型未接入'}",
                       kind="route_unverified", stage="route",
                       info={"route": route, "status": status, "notes": route_notes(route)})
    from .workflow import CancelledError, GenerationFailure
    chain.max_redraws = 1
    wph.run_plan_phase(chain)
    meta = obs.record_route_meta(chain, {"route": route, "plan": "shared_llm",
                                         "attempts": [], **ROUTE_INFO.get(route, {})})
    helpers = RouteHelpers(chain, meta)
    builder = _builder_for(route)
    feedback = ""
    for attempt in range(1, MAX_ROUTE_ATTEMPTS + 1):
        env_tag = f"路线 {route} · 第 {attempt}/{MAX_ROUTE_ATTEMPTS} 次尝试"
        chain.emit("info", env_tag + "（仅造型生成方式不同，下游门禁/部位/求解共用）")
        if chain.phase == "plan":
            # 让路线阶段出现在 timeline（D/E 不经过 helpers.chat 也会留下可统计的阶段耗时）
            chain.begin_phase(f"route_{route.lower()}")
        try:
            args, build_meta = builder(chain, helpers, feedback=feedback, attempt=attempt)
        except (CancelledError, GenerationFailure) as exc:
            info = getattr(exc, "info", None)
            if isinstance(info, dict) and info:
                meta.setdefault("errorInfo", info)
            obs.record_route_meta(chain, meta)
            raise
        except Exception as exc:  # noqa: BLE001
            meta.setdefault("attempts", []).append({
                "attempt": attempt, "outcome": "builder_error", "error": str(exc)[:300]})
            err_meta = getattr(exc, "meta", None)
            if isinstance(err_meta, dict):
                meta["builderErrorMeta"] = err_meta
                if err_meta.get("media"):
                    meta["media"] = err_meta["media"]
            obs.record_route_meta(chain, meta)
            raise _failure(f"路线 {route} 造型生成异常：{exc}", kind="route",
                           stage=chain.phase or "route") from exc
        if isinstance(build_meta, dict):
            meta.setdefault("builderMeta", []).append(build_meta)
            bm_media = build_meta.get("media")
            if isinstance(bm_media, dict) and (
                    not isinstance(meta.get("media"), dict)
                    or (bm_media.get("requestCount") or 0) > (meta["media"].get("requestCount") or 0)):
                # 路线专属服务（图像/Mesh）请求记录：优先保留真正发出请求的那次尝试
                meta["media"] = bm_media
        custom_feedback = args.pop("__feedback__", None) if isinstance(args, dict) else None
        if custom_feedback:
            feedback = str(custom_feedback)
            meta.setdefault("attempts", []).append({
                "attempt": attempt, "outcome": "builder_retry", "feedback": feedback[:600],
                "buildMeta": build_meta if isinstance(build_meta, dict) else None})
            chain.emit("error", f"路线 {route} 尝试 {attempt} 未产出可用设计：" + feedback[:200])
            continue
        args = _normalize_args(chain, args, route)
        errs = wops.check_save3_schema(args, chain.plan, chain.parts_norm)
        if errs:
            feedback = "上次输出未通过 Schema 校验：\n- " + "\n- ".join(errs[:8])
            meta.setdefault("attempts", []).append({
                "attempt": attempt, "outcome": "schema_error", "errors": errs[:8]})
            chain.emit("error", f"路线 {route} 尝试 {attempt} Schema 未通过：" + "；".join(errs[:3]))
            continue
        if wops.accept_design3(chain, args, max_redraws=1):
            meta.setdefault("attempts", []).append({
                "attempt": attempt, "outcome": "accepted", "opCount": len(chain.ops or []),
                "voxels": (chain.model or {}).get("totalVoxels")})
            meta["outcome"] = "accepted"
            obs.record_route_meta(chain, meta)
            chain.emit("info", f"路线 {route} 造型通过统一编译/部位绑定/突显门禁（尝试 {attempt}）")
            return True
        feedback = _accept_feedback(chain)
        meta.setdefault("attempts", []).append({
            "attempt": attempt, "outcome": "rejected", "feedback": feedback[:600]})
        chain.emit("error", f"路线 {route} 尝试 {attempt} 未通过门禁/编译：" + feedback[:200])
    meta["outcome"] = "rejected"
    obs.record_route_meta(chain, meta)
    raise _failure(f"路线 {route} 在 {MAX_ROUTE_ATTEMPTS} 次尝试后仍未通过门禁/编译",
                   kind="route", stage="route", info={"attempts": meta.get("attempts", [])})
