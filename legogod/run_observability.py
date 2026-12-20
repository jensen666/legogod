# ============================================================
# 实验观测与路线入口常量：
# - 造型路线实验开关（默认关闭，关闭时生产行为/运行记录不变）；
# - 逐次 LLM 调用、用量/费用与采样参数的汇总（供 run 记录与评价体系读取）。
#
# 设计约束：
# - 用量与费用只汇总服务端真实返回的 usage；缺失时标未知，不按 0 计；
# - 本模块只读观测，不改请求体、不改生成结果、不参与门禁/校验。
# ============================================================
from . import llm
from .experiment_env import (  # noqa: F401 - 兼容既有导入面
    DEFAULT_ROUTE, ENV_EXPERIMENT, ENV_IMAGE_MODEL, ENV_ROUTE, ENV_VISION_MODEL,
    ROUTE_HEADER, VALID_ROUTES, default_route, experiment_enabled, resolve_route,
)

import os

# 无条件记录逐次调用/用量/费用的开关（默认关；验收取证时打开）。
ENV_RECORD_USAGE = "LEGOGOD_RECORD_USAGE"


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def extract_usage_cost(usage):
    """从服务端返回的 usage 提取可见计费原值；返回 (cost|None, 来源字段|None)。

    兼容两种常见结构：顶层 `list_cost` / `cost` / `total_cost`，以及 `usage` 下任意
    子对象里的 `list_cost`（不同服务端对计费字段的命名/嵌套方式不同）。只读取数值，
    缺失返回 (None, None)，调用方按「未知」记录，不按 0 计。
    """
    if not isinstance(usage, dict) or not usage:
        return None, None
    nested = []
    for key, value in usage.items():
        if isinstance(value, dict) and isinstance(value.get("list_cost"), (int, float)) \
                and not isinstance(value.get("list_cost"), bool):
            nested.append((f"usage.{key}.list_cost", value.get("list_cost")))
    candidates = nested + [
        ("usage.list_cost", usage.get("list_cost")),
        ("usage.cost", usage.get("cost")),
        ("usage.total_cost", usage.get("total_cost")),
    ]
    for source, value in candidates:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value), source
    return None, None


def summarize_usage(calls):
    """把逐次调用记录汇总成用量/费用摘要（只统计服务端真实返回的 usage）。"""
    totals = {
        "calls": len(calls), "requests": 0, "known": False,
        "promptTokens": 0, "completionTokens": 0, "reasoningTokens": 0,
        "cachedTokens": 0, "totalTokens": 0,
        "listCost": None, "costKnown": False,
        "costSource": None, "costCurrency": None,
        "costNote": "listCost 为服务端 usage 返回的计费原值（如 list_cost / cost）；"
                    "服务未声明币种，图像/Mesh 专属服务费用不在此项内",
    }
    list_cost = 0.0
    cost_sources = set()
    for call in calls:
        if call.get("outcome") == "ok":
            totals["requests"] += _as_int(call.get("requests")) or 1
        usage = call.get("usage")
        if not isinstance(usage, dict) or not usage:
            continue
        totals["known"] = True
        totals["promptTokens"] += _as_int(usage.get("prompt_tokens"))
        totals["completionTokens"] += _as_int(usage.get("completion_tokens"))
        totals["totalTokens"] += _as_int(usage.get("total_tokens"))
        pdet = usage.get("prompt_tokens_details") or {}
        cdet = usage.get("completion_tokens_details") or {}
        totals["cachedTokens"] += _as_int(pdet.get("cached_tokens"))
        totals["reasoningTokens"] += _as_int(cdet.get("reasoning_tokens"))
        cost, source = extract_usage_cost(usage)
        if cost is not None:
            list_cost += cost
            totals["costKnown"] = True
            cost_sources.add(source)
    if totals["costKnown"]:
        totals["listCost"] = round(list_cost, 8)
        totals["costSource"] = next(iter(cost_sources)) if len(cost_sources) == 1 else "usage.list_cost"
    return totals


def summarize_sampling(calls):
    """逐次采样参数的去重摘要（方案要求记录采样参数）。"""
    combos, models = [], []
    for call in calls:
        model = call.get("model") or ""
        if model and model not in models:
            models.append(model)
        combo = {"model": model, "temperature": call.get("temperature"),
                 "maxTokens": call.get("maxTokens"),
                 "reasoningEffort": call.get("reasoningEffort")}
        if combo not in combos:
            combos.append(combo)
    return {"models": models, "combinations": combos}


def _route_meta(chain):
    meta = getattr(chain, "route_experiment", None)
    return dict(meta) if isinstance(meta, dict) else None


def usage_record_enabled():
    """是否无条件把逐次调用/用量/费用写进 run 记录（默认关）。

    需求 §4.4 要求逐题证据里有「各阶段请求记录与响应状态」「服务端返回的用量和费用」，
    且「费用未知不按零计算」。默认生产路径不落盘这些字段（保持既有运行记录不变），
    验收跑批时用 LEGOGOD_RECORD_USAGE=1 打开即可拿到费用证据。
    """
    raw = (os.environ.get(ENV_RECORD_USAGE) or "").strip().lower()
    return raw in ("1", "on", "true", "yes")


def observability_fields(chain):
    """run 记录附加字段；实验入口未开启且非候选路线时返回空（生产记录不变）。

    LEGOGOD_RECORD_USAGE=1 时，即使不是实验入口也落盘逐次调用/用量/费用
    （验收取证用；费用缺失仍记未知，不按 0 计）。
    """
    route = getattr(chain, "shape_route", DEFAULT_ROUTE) or DEFAULT_ROUTE
    meta = _route_meta(chain)
    record_usage = usage_record_enabled()
    if not experiment_enabled() and route == DEFAULT_ROUTE and not meta and not record_usage:
        return {}
    calls = llm.usage_snapshot()
    if route == DEFAULT_ROUTE and meta is None:
        meta = {"route": "A", "designMode": "natural_language_operator_llm",
                "plan": "llm", "draw": "llm"}
    out = {
        "shapeRoute": route,
        "experiment": experiment_enabled(),
        "sampling": summarize_sampling(calls),
        "llmCalls": calls,
        "usage": summarize_usage(calls),
    }
    if meta is not None:
        out["routeExperiment"] = meta
    return out


def record_route_meta(chain, meta):
    """写入/合并路线实验元数据（候选路线与入口共用）。"""
    existing = _route_meta(chain) or {}
    existing.update(meta or {})
    chain.route_experiment = existing
    return existing
