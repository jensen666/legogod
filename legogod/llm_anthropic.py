# -*- coding: utf-8 -*-
"""Anthropic 协议适配层（`/messages`）。

**为什么需要**：`.env` 配置的聚合中继（api.earnrmb.online）在 2026-12-19 已对全部
候选模型返回 403 insufficient_quota / 429 Token Plan 用量上限，第 3 轮真实 E2E
无法开跑。桌面端自身的模型网关（agent.minimaxi.com/mavis/api/v1/llm/v1）经实测
**只开放 Anthropic 协议**（`/messages` 返回 200；OpenAI 兼容的 `/chat/completions`
返回 503 `direct_route_not_configured`，即该直连路由未配置）。

因此在 `legogod/llm.py` 与 OpenAI 兼容协议之间加一层适配，使同一个调用面
（`chat()` → {content, reasoning_content, finish, requests}）同时支持两种协议。

**协议差异与映射**：

| 语义 | OpenAI 兼容 | Anthropic `/messages` | 本模块处理 |
|---|---|---|---|
| 端点 | `/chat/completions` | `/messages` | 按 `LEGOGOD_API_PROTOCOL` 或自动识别 |
| 鉴权 | `Authorization: Bearer` | `Authorization: Bearer` + `anthropic-version` | 均用 Bearer |
| system 提示 | messages 里 role=system | **顶层 `system` 字段** | 拆出并提升 |
| 最大输出 | `max_tokens` | `max_tokens`（**必填**） | 直接传 |
| 推理预算 | `reasoning_effort: "low"` | `thinking: {type, budget_tokens}` | low→budget_tokens（见下） |
| 正文 | `choices[0].message.content` | `content[]` 里 type=text 块 | 拼接 |
| 推理原文 | `message.reasoning_content` | `content[]` 里 type=thinking 块 | 拼接 |
| 结束原因 | `finish_reason` | `stop_reason` | 归一化为 stop/length |
| 用量 | `usage.prompt_tokens` 等 | `usage.input_tokens` / `output_tokens` | 归一化为 OpenAI 命名 |

**推理预算映射**（`reasoning_effort` → `thinking.budget_tokens`）：
Anthropic 的预算以 **token** 计，且必须 ≥1024、< max_tokens。实测该模型
`thinking.type="disabled"` 会被拒（400：requires adaptive thinking），因此
「不限制推理」不能映射成 disabled，只能映射成**大预算**；「低推理预算」映射成
**小预算**（默认 1024，可由 `LEGOGOD_THINKING_BUDGET_TOKENS` 覆盖）。

**协议选择**：默认 `auto`——按 base_url 判定（`agent.minimaxi.com` 或路径含
`/mavis/` 走 Anthropic，其余走 OpenAI 兼容），可用 `LEGOGOD_API_PROTOCOL`
显式指定 `anthropic` / `openai` / `auto`。
"""
from __future__ import annotations

import json
import os

# Anthropic 的 thinking budget 下限（服务端要求 budget_tokens ≥ 1024）
THINKING_BUDGET_MIN = 1024
# 默认的低推理预算：与产品里 `reasoning_effort="low"` 的语义对应
THINKING_BUDGET_DEFAULT = 1024
# 未限制推理时的「高预算」：留足空间，但仍给正文留出余量
THINKING_BUDGET_UNLIMITED = 24576
# 正文至少要保留的输出空间：预算吃满 max_tokens 会让正文为 0
# （实测 max_tokens=4096 且不限预算时 → 正文 0 字符、stop_reason=max_tokens）。
CONTENT_RESERVE_MIN = 512
# max_tokens 的下限：必须同时容得下「最小推理预算 + 正文空间」
MAX_TOKENS_FLOOR = THINKING_BUDGET_MIN + CONTENT_RESERVE_MIN

ENV_PROTOCOL = "LEGOGOD_API_PROTOCOL"
ENV_THINKING_BUDGET = "LEGOGOD_THINKING_BUDGET_TOKENS"

PROTO_AUTO = "auto"
PROTO_ANTHROPIC = "anthropic"
PROTO_OPENAI = "openai"

# Anthropic 端点特征：base_url 命中即默认走 /messages
_ANTHROPIC_HOST_HINTS = ("agent.minimaxi.com",)
_ANTHROPIC_PATH_HINTS = ("/mavis/", "/anthropic")


def protocol_of(base_url, explicit=None):
    """判定本次调用使用的协议：anthropic / openai。

    explicit 优先（LEGOGOD_API_PROTOCOL）；否则按 base_url 特征自动识别。
    识别不出来时返回 openai（保持既有默认行为，不改变现有用户的调用路径）。
    """
    want = (explicit or "").strip().lower()
    if want in (PROTO_ANTHROPIC, PROTO_OPENAI):
        return want
    url = (base_url or "").lower()
    for hint in _ANTHROPIC_HOST_HINTS:
        if hint in url:
            return PROTO_ANTHROPIC
    for hint in _ANTHROPIC_PATH_HINTS:
        if hint in url:
            return PROTO_ANTHROPIC
    return PROTO_OPENAI


def default_budget():
    """低推理预算的默认值（`reasoning_effort="low"` 时使用）。

    可由 `LEGOGOD_THINKING_BUDGET_TOKENS` 覆盖（便于按端点调整）；
    覆盖值同样会被钳到服务端下限 THINKING_BUDGET_MIN。
    """
    raw = os.environ.get(ENV_THINKING_BUDGET)
    if raw:
        try:
            val = int(str(raw).strip())
        except (TypeError, ValueError):
            return THINKING_BUDGET_DEFAULT
        if val > 0:
            return val
    return THINKING_BUDGET_DEFAULT


def effective_max_tokens(max_tokens):
    """把 max_tokens 抬到「推理预算 + 正文空间」都容得下的下限。

    低于 MAX_TOKENS_FLOOR 时，推理预算（服务端要求 ≥1024）会把输出空间吃光，
    正文必然为 0（实测 stop_reason=max_tokens）。因此这里抬高上限而不是压缩
    预算——压缩会低于服务端下限而被拒。
    """
    cap = int(max_tokens) if max_tokens else 4096
    return max(cap, MAX_TOKENS_FLOOR)


def thinking_budget(effort, max_tokens):
    """`reasoning_effort` → Anthropic 的 thinking.budget_tokens。

    - `effort` 为 None/空 → 「不限制推理」→ 给一个大预算（**不能映射成 disabled**：
      实测该模型拒绝 `thinking.type="disabled"`，返回 400 requires adaptive thinking）。
    - `effort == "low"` → 小预算（默认 1024，可由环境变量覆盖）。
    - 其他取值（如 "medium"/"high"）→ 按档位放大。

    预算始终被夹在 [THINKING_BUDGET_MIN, max_tokens-1] 内：小于下限服务端会拒
    （400 invalid params），大于等于 max_tokens 会让正文没有输出空间。
    """
    cap = effective_max_tokens(max_tokens)
    hi = cap - 1
    if not effort:
        want = THINKING_BUDGET_UNLIMITED
    elif str(effort).strip().lower() == "low":
        want = default_budget()
    else:
        want = THINKING_BUDGET_UNLIMITED
    return max(THINKING_BUDGET_MIN, min(int(want), hi))


def split_system(messages):
    """把 role=system 的消息拆出来（Anthropic 的 system 是顶层字段）。"""
    system_parts, rest = [], []
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") == "system":
            c = m.get("content")
            if isinstance(c, str):
                system_parts.append(c)
            elif isinstance(c, list):
                system_parts.extend(x.get("text", "") for x in c
                                   if isinstance(x, dict) and x.get("type") == "text")
        else:
            rest.append(m)
    return ("\n\n".join(p for p in system_parts if p), rest)


def build_request(body, protocol, thinking_budget_tokens=None):
    """把统一的请求体翻译成目标协议的请求体。"""
    if protocol != PROTO_ANTHROPIC:
        return dict(body)
    messages = body.get("messages") or []
    system, msgs = split_system(messages)
    max_tokens = effective_max_tokens(body.get("max_tokens") or 4096)
    out = {
        "model": body.get("model"),
        "max_tokens": max_tokens,
        "messages": msgs,
    }
    if body.get("temperature") is not None:
        out["temperature"] = body.get("temperature")
    if system:
        out["system"] = system
    budget = thinking_budget_tokens
    if budget is None:
        budget = thinking_budget(body.get("reasoning_effort"), out["max_tokens"])
    if budget:
        out["thinking"] = {"type": "enabled", "budget_tokens": int(budget)}
    if body.get("stream"):
        out["stream"] = True
    return out


def headers_for(protocol, api_key, stream=False):
    """目标协议的请求头。

    `Accept` 必须按请求形态区分：流式要 `text/event-stream`，非流式要
    `application/json`——非流式路径（阶段最后一个请求槽位会关掉两个回调，
    见 `legogod/workflow.py` 的 `last_slot`）走的是普通请求，Accept 给错会被
    服务端按 SSE 返回，调用方再 `json.loads(r.read())` 就会解析失败。
    """
    h = {"Content-Type": "application/json"}
    if api_key:
        h["Authorization"] = "Bearer " + api_key
    if protocol == PROTO_ANTHROPIC:
        h["anthropic-version"] = "2023-06-01"
        h["Accept"] = "text/event-stream" if stream else "application/json"
    return h


def endpoint_for(base_url, protocol):
    url = (base_url or "").rstrip("/")
    if protocol == PROTO_ANTHROPIC:
        return url + "/messages"
    return url + "/chat/completions"


_FINISH_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
}


def normalize_finish(stop_reason):
    """Anthropic stop_reason → OpenAI 风格 finish_reason。"""
    if not stop_reason:
        return None
    return _FINISH_MAP.get(stop_reason, stop_reason)


def parse_block(data):
    """非流式响应 → (content, reasoning_content, finish, usage)。

    content 里 type=text 拼成正文，type=thinking 拼成推理原文。
    """
    content, reasoning = [], []
    for block in (data.get("content") or []):
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            content.append(block.get("text") or "")
        elif btype == "thinking":
            reasoning.append(block.get("thinking") or "")
    usage = normalize_usage(data.get("usage"))
    return ("".join(content), "".join(reasoning),
            normalize_finish(data.get("stop_reason")), usage)


def normalize_usage(usage):
    """Anthropic usage → OpenAI 风格命名（保留服务端原值，缺项不补 0 以外的东西）。"""
    if not isinstance(usage, dict) or not usage:
        return {}
    out = dict(usage)
    if "input_tokens" in usage:
        out["prompt_tokens"] = usage.get("input_tokens")
    if "output_tokens" in usage:
        out["completion_tokens"] = usage.get("output_tokens")
    if "input_tokens" in usage or "output_tokens" in usage:
        out["total_tokens"] = (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0)
    if "cache_read_input_tokens" in usage:
        out["prompt_tokens_details"] = {"cached_tokens": usage.get("cache_read_input_tokens")}
    det = usage.get("output_tokens_details")
    if isinstance(det, dict) and "thinking_tokens" in det:
        out["completion_tokens_details"] = {"reasoning_tokens": det.get("thinking_tokens")}
    return out


def parse_stream_event(obj):
    """SSE 事件 → (content_delta, reasoning_delta, finish, usage)。

    Anthropic 的流式事件：
      content_block_delta: delta.type=text_delta → 正文；thinking_delta → 推理
      message_delta: delta.stop_reason → 结束原因（usage 在同一事件里）
      message_start: message.usage → 起始用量
    """
    etype = obj.get("type")
    content, reasoning = "", ""
    finish = None
    usage = None
    if etype == "content_block_delta":
        delta = obj.get("delta") or {}
        dtype = delta.get("type")
        if dtype == "text_delta":
            content = delta.get("text") or ""
        elif dtype == "thinking_delta":
            reasoning = delta.get("thinking") or ""
    elif etype == "message_delta":
        delta = obj.get("delta") or {}
        finish = normalize_finish(delta.get("stop_reason"))
        if isinstance(obj.get("usage"), dict):
            usage = obj["usage"]
    elif etype == "message_start":
        msg = obj.get("message") or {}
        if isinstance(msg.get("usage"), dict):
            usage = msg["usage"]
    elif etype == "message_stop":
        if isinstance(obj.get("usage"), dict):
            usage = obj["usage"]
    return content, reasoning, finish, usage


def dumps(body):
    return json.dumps(body).encode("utf-8")
