# 共享 LLM 访问层：OpenAI 兼容接口（支持 SSE 流式）+ JSON 提取
#
# 统一约定：
# - chat() 统一返回 {"content","reasoning_content","finish","requests"}，流式与普通一致；
# - deadline 为 time.monotonic() 绝对时刻：连接、读取和流式等待都受剩余时间约束，
#   到点抛 LLMDeadline，截止或取消后不回退重发；
# - 流式已收到部分数据后中断不自动重发（LLMStreamBroken）；
# - requests 记录本次调用实际发出的 HTTP 请求数（流式失败回退普通 = 2），
#   由调用方并入「每阶段最多 2 次实际请求」的预算。
import json, os, re, threading, time, urllib.request, urllib.error
from .paths import ENV_FILE
from . import llm_anthropic

# 不内置任何第三方模型默认值：公开版要求用户显式配置 LEGOGOD_MODEL，
# 避免把某一服务商的模型名当成项目约定（不同端点支持的模型名不同）。
MODEL_DEFAULT = ""
_CONFIG = None
# 模型调用允许清单（可选）：环境变量 LEGOGOD_ALLOWED_MODELS 指定，逗号分隔；
# 未配置时不做限制（由所用服务端点自行校验），配置后未列入的模型一律拒绝，
# 防止误用未授权模型产生费用。示例见 .env.example。
ENV_ALLOWED_MODELS = "LEGOGOD_ALLOWED_MODELS"
# 凭据惰性读取：允许把 API Key 指向一个**文件路径**（每请求前重读），
# 供长跑批场景使用短效 token（如桌面端 OAuth accessToken 约 8 小时过期）。
# 文件不存在或读不到时回退到环境变量本身的值（启动时快照）。
ENV_API_KEY_FILE = "LEGOGOD_API_KEY_FILE"
# 推理原文回调最小间隔（秒）：比正文的 1.0s 更密，逐字增长才看得出来
REASONING_MIN_INTERVAL = 0.35

# 逐次调用观测（线程本地）：仅在 run_generation 开头 usage_reset() 后启用，
# 由同一线程里的模型调用自动追加；用于把用量/费用/采样参数写入 run 记录。
# 未 reset 时保持关闭，避免长期进程/单测里累积无关调用。
_CALLS = threading.local()
_LAST_USAGE = threading.local()


def usage_reset():
    """清空并启用当前线程的逐次模型调用记录（每次 run_generation 开始前调用）。"""
    _CALLS.log = []


def usage_snapshot():
    """当前线程自上次 reset 以来的模型调用记录副本（未启用时返回空列表）。"""
    return [dict(c) for c in (getattr(_CALLS, "log", None) or [])]


def _append_call(entry):
    log = getattr(_CALLS, "log", None)
    if log is not None:
        log.append(entry)


def _set_last_usage(usage):
    """记录最近一次 HTTP 响应的 usage（服务端返回原样，不伪造）。"""
    _LAST_USAGE.value = dict(usage) if isinstance(usage, dict) else {}


def _load_env(path=ENV_FILE):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                v = v.strip().strip('"').strip("'")
                os.environ.setdefault(k.strip(), v.strip())


def api_key():
    """当前使用的 API Key。

    若设置了 `LEGOGOD_API_KEY_FILE`，则**每次调用都重读该文件**——长跑批场景
    的凭据可能是短效 token（如桌面端 OAuth accessToken 约 8 小时过期），
    启动时把值固化进环境变量会在跑批中途 401，把「环境过期」误记成产品缺陷。
    文件缺失/读不到时回退到环境变量里的值（启动时快照）。
    """
    path = (os.environ.get(ENV_API_KEY_FILE) or "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                val = fh.read().strip()
            if val:
                return val
        except OSError:
            pass
    return os.environ.get("LEGOGOD_API_KEY", "")


def config():
    """LLM 配置（延迟到首次请求时读取并校验；import 本模块不再要求已配置）。

    - 环境变量：LEGOGOD_BASE_URL / LEGOGOD_API_KEY 必填，LEGOGOD_MODEL 可选；
    - LEGOGOD_API_KEY_FILE 指向的文件会被**每次请求前重读**（短效凭据用）；
    - 校验失败在首次调用时抛 RuntimeError，纯静态接口（如 /api/parts）不再被连坐。
    """
    global _CONFIG
    if _CONFIG is None:
        _load_env()
        base_url = os.environ.get("LEGOGOD_BASE_URL", "")
        key = api_key()
        if not (base_url and key):
            raise RuntimeError(
                "请先设置环境变量 LEGOGOD_BASE_URL 与 LEGOGOD_API_KEY"
                "（本地 .env 已配好，勿提交；参见 .env.example）")
        model = os.environ.get("LEGOGOD_MODEL") or MODEL_DEFAULT
        if not model:
            raise RuntimeError(
                "请设置环境变量 LEGOGOD_MODEL 为你的服务端支持的对话模型名"
                "（OpenAI 兼容端点；参见 .env.example）")
        protocol = llm_anthropic.protocol_of(
            base_url, os.environ.get(llm_anthropic.ENV_PROTOCOL))
        _CONFIG = {"base_url": base_url, "api_key": key, "model": model,
                   "protocol": protocol}
    return _CONFIG


def allowed_models():
    """当前允许的模型清单（环境变量 LEGOGOD_ALLOWED_MODELS，逗号分隔；未配置返回空=不限制）。"""
    _load_env()
    raw = os.environ.get(ENV_ALLOWED_MODELS, "")
    return tuple(item.strip() for item in raw.replace("，", ",").split(",") if item.strip())


def model_allowed(model):
    """模型允许清单校验：未配置清单时不限制；配置后仅允许清单内模型（精确匹配）。"""
    allow = allowed_models()
    if not allow:
        return True
    return str(model or "").strip() in allow


class LLMCancelled(Exception):
    """on_progress 回调抛出此异常 = 外部要求中止本次 LLM 调用（会穿透 _safe_cb）"""


class LLMDeadline(Exception):
    """模型调用的绝对截止已到：不再发起新请求，也不回退重发"""


class LLMStreamBroken(Exception):
    """流式响应已收到部分数据后中断：按协议不得自动重发"""


def _remaining(deadline):
    """返回距截止的剩余秒数；已到截止则抛 LLMDeadline。deadline=None 表示不限。"""
    if deadline is None:
        return None
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise LLMDeadline("模型调用截止已到，不再发起新请求")
    return rem


def _request(body, timeout):
    cfg = config()
    model = body.get("model")
    if not model_allowed(model):
        raise RuntimeError(
            f"模型 {model!r} 不在允许清单内（LEGOGOD_ALLOWED_MODELS）；本次请求已拒绝，未发出")
    protocol = cfg.get("protocol") or llm_anthropic.PROTO_OPENAI
    url = llm_anthropic.endpoint_for(cfg["base_url"], protocol)
    payload = llm_anthropic.build_request(body, protocol) \
        if protocol == llm_anthropic.PROTO_ANTHROPIC else body
    # 凭据每次重读（短效 token 的长跑批场景）
    headers = llm_anthropic.headers_for(protocol, api_key(),
                                         stream=bool(body.get("stream")))
    headers["User-Agent"] = "legogod/1.0"
    if protocol != llm_anthropic.PROTO_ANTHROPIC:
        headers["Accept"] = "text/event-stream" if body.get("stream") else "application/json"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers,
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _chat_block(body, timeout, verbose):
    """普通（非流式）请求。返回 (content, reasoning_content, finish, requests)。"""
    t0 = time.time()
    with _request(body, timeout) as r:
        data = json.loads(r.read().decode())
    protocol = _current_protocol()
    if protocol == llm_anthropic.PROTO_ANTHROPIC:
        content, reasoning, finish, usage = llm_anthropic.parse_block(data)
        _set_last_usage(usage or {})
        if verbose:
            print(f"  [api] {time.time() - t0:.1f}s, finish={finish}, "
                  f"usage={usage.get('completion_tokens')} tokens")
        return content, reasoning, finish, 1
    _set_last_usage(data.get("usage") or {})
    msg = data["choices"][0]["message"]
    if verbose:
        print(f"  [api] {time.time() - t0:.1f}s, finish={data['choices'][0].get('finish_reason')}, "
              f"usage={data.get('usage', {}).get('completion_tokens')} tokens")
    return (msg.get("content") or "", msg.get("reasoning_content") or "",
            data["choices"][0].get("finish_reason"), 1)


def _safe_cb(cb, *a):
    try:
        cb(*a)
    except LLMCancelled:
        raise
    except Exception:
        pass


def _chat_stream(body, timeout, verbose, on_progress, deadline=None, on_reasoning=None):
    """SSE 流式请求。返回 (content, reasoning_content, finish, requests)。

    - 每收到一条数据检查一次绝对截止；
    - 已收到任何增量数据后发生传输错误 → 抛 LLMStreamBroken（调用方不得重发）；
    - 未收到任何数据时的错误原样抛出，由调用方决定是否回退普通请求；
    - on_reasoning(text_so_far, elapsed_s)：推理原文增量回调，
      与 on_progress 各自独立节流；结束时补发一次完整推理，保证末尾不丢。
    """
    body = {**body, "stream": True}
    t0, chunks, reasoning, finish, usage = time.time(), [], [], None, None
    received = False
    last_cb = 0.0
    last_rz = 0.0
    protocol = _current_protocol()
    anthropic = protocol == llm_anthropic.PROTO_ANTHROPIC
    try:
        with _request(body, timeout) as r:
            for raw in r:
                if deadline is not None and time.monotonic() > deadline:
                    raise LLMDeadline("流式等待超出模型调用截止，中止本次请求")
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                if anthropic:
                    # Anthropic 事件结构与 OpenAI 不同，但对外契约一致：
                    # 正文增量 / 推理增量 / finish / usage 各自归位。
                    c_delta, r_delta, f, u = llm_anthropic.parse_stream_event(obj)
                    if c_delta:
                        chunks.append(c_delta)
                        received = True
                    if r_delta:
                        reasoning.append(r_delta)
                        received = True
                    if f:
                        finish = f
                        received = True
                    if isinstance(u, dict) and u:
                        usage = llm_anthropic.normalize_usage(u)
                else:
                    ch = (obj.get("choices") or [{}])[0]
                    if isinstance(obj.get("usage"), dict) and obj["usage"]:
                        # 服务端在末尾 chunk 带回 usage（计费字段由各服务端自行命名）；缺省则记未知
                        usage = obj["usage"]
                    delta = ch.get("delta") or {}
                    if delta.get("content"):
                        chunks.append(delta["content"])
                        received = True
                    if delta.get("reasoning_content"):
                        reasoning.append(delta["reasoning_content"])
                        received = True
                    if ch.get("finish_reason"):
                        finish = ch["finish_reason"]
                        received = True
                now = time.time()
                if on_progress and now - last_cb >= 1.0:
                    last_cb = now
                    _safe_cb(on_progress, "".join(chunks), now - t0)
                # 推理原文走独立节流：0.35s 一次，肉眼已是连续增长，又不至于刷爆回调
                if on_reasoning and now - last_rz >= REASONING_MIN_INTERVAL:
                    last_rz = now
                    _safe_cb(on_reasoning, "".join(reasoning), now - t0)
    except (LLMCancelled, LLMDeadline):
        raise
    except Exception:
        if received:
            raise LLMStreamBroken("流式已收到部分数据后中断，按协议不自动重发")
        raise
    text = "".join(chunks)
    _set_last_usage(usage or {})
    if on_progress:
        _safe_cb(on_progress, text, time.time() - t0)
    if on_reasoning and reasoning:
        _safe_cb(on_reasoning, "".join(reasoning), time.time() - t0)
    if verbose:
        print(f"  [api] 流式 {time.time() - t0:.1f}s, finish={finish}, {len(text)} 字符")
    return text, "".join(reasoning), finish, 1


def _default_model():
    """读取配置的模型名（不强制校验 API Key，供组装请求体与无 .env 单测使用）。"""
    if _CONFIG is not None:
        return _CONFIG["model"]
    _load_env()
    return os.environ.get("LEGOGOD_MODEL") or MODEL_DEFAULT


def _current_protocol():
    """当前对话协议：已配置时取配置值；无 .env/无凭据的离线单测环境默认 OpenAI。

    凭据校验只在 `_request()` 真正发起请求时执行；解析响应时不得因缺少配置再次抛错
    （mock 了 `_request` 的单元测试与无 .env 的公开 CI 都依赖这一点）。
    """
    if _CONFIG is not None:
        return _CONFIG.get("protocol") or llm_anthropic.PROTO_OPENAI
    try:
        cfg = config()
    except RuntimeError:
        return llm_anthropic.PROTO_OPENAI
    return cfg.get("protocol") or llm_anthropic.PROTO_OPENAI


def _chat_impl(messages, max_tokens=16384, temperature=0.2, timeout=600, verbose=True,
               on_progress=None, deadline=None, reasoning_effort=None, on_reasoning=None,
               model=None, disable_thinking=False):
    """对话补全。返回 {"content", "reasoning_content", "finish", "requests"}。

    - on_progress(text_so_far, elapsed_s)：流式期间的节流回调（约 1s 一次）；
      传入 on_progress 时优先走 SSE 流式。
    - on_reasoning(text_so_far, elapsed_s)：推理原文的节流回调（约 0.35s 一次）。
      只传 on_reasoning 不传 on_progress 时也走流式（推理需要逐 delta 才有意义）；
      最后 1 个请求槽位调用方会同时关掉两个回调，非流式路径返回后仍补发一次完整推理。
    - deadline：time.monotonic() 绝对时刻。连接/读取/流式等待都受剩余时间约束；
      已到截止抛 LLMDeadline；流式收到部分数据后中断抛 LLMStreamBroken——两者都不回退重发。
      只有「未收到任何流数据 + 未到截止」的流式失败才回退一次普通请求（requests=2）。
    - reasoning_effort：透传给服务端（如 "low"），画图与补丁阶段用低推理预算。
    - 密钥校验延迟到真正发起 HTTP 请求的 _request() 内执行，保证无 .env 环境下全部单测可运行。
    """
    rem = _remaining(deadline)
    _LAST_USAGE.value = None
    body = {"model": model or _default_model(), "messages": messages,
            "max_tokens": max_tokens, "temperature": temperature}
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    if disable_thinking and _current_protocol() == llm_anthropic.PROTO_OPENAI and "deepseek" in body["model"].lower():
        body["thinking"] = {"type": "disabled"}
    eff_timeout = min(timeout, rem) if rem is not None else timeout
    if on_progress is not None or on_reasoning is not None:
        try:
            content, reasoning, finish, n = _chat_stream(
                body, eff_timeout, verbose, on_progress, deadline, on_reasoning)
            return {"content": content, "reasoning_content": reasoning,
                    "finish": finish, "requests": n}
        except (LLMCancelled, LLMDeadline, LLMStreamBroken):
            raise
        except Exception as e:
            rem = _remaining(deadline)  # 已到截止则直接抛 LLMDeadline，不回退
            print(f"  [api] 流式请求失败，回退普通模式：{e}")
            eff_timeout = min(timeout, rem) if rem is not None else timeout
            t_block = time.time()
            content, reasoning, finish, n = _chat_block(body, eff_timeout, verbose)
            _emit_block_reasoning(on_reasoning, reasoning, time.time() - t_block)
            # 首次流式 + 回退普通请求合并计数 = 2
            return {"content": content, "reasoning_content": reasoning,
                    "finish": finish, "requests": n + 1}
    t_block = time.time()
    content, reasoning, finish, n = _chat_block(body, eff_timeout, verbose)
    _emit_block_reasoning(on_reasoning, reasoning, time.time() - t_block)
    return {"content": content, "reasoning_content": reasoning,
            "finish": finish, "requests": n}


def chat(messages, max_tokens=16384, temperature=0.2, timeout=600, verbose=True,
         on_progress=None, deadline=None, reasoning_effort=None, on_reasoning=None,
         model=None, disable_thinking=False):
    """对话补全。返回 {"content", "reasoning_content", "finish", "requests"}。

    与 _chat_impl 行为完全一致，额外在启用观测（usage_reset 之后）的线程里
    把每次调用的耗时、采样参数与 usage 追加到线程本地记录，供 run 记录汇总；
    未启用观测时不产生记录，也不改变请求体与返回值。
    model 可选：路线专属服务（如视觉理解模型）可显式指定，缺省用配置模型。
    """
    tracking = getattr(_CALLS, "log", None) is not None
    t0 = time.time()
    try:
        res = _chat_impl(messages, max_tokens=max_tokens, temperature=temperature,
                         timeout=timeout, verbose=verbose, on_progress=on_progress,
                         deadline=deadline, reasoning_effort=reasoning_effort,
                         on_reasoning=on_reasoning, model=model,
                         **({"disable_thinking": True} if disable_thinking else {}))
    except BaseException as exc:
        if tracking:
            _append_call({
                "model": model or _safe_model(), "temperature": temperature,
                "maxTokens": max_tokens, "reasoningEffort": reasoning_effort,
                "elapsedS": round(time.time() - t0, 2), "outcome": "error",
                "errorType": type(exc).__name__, "error": str(exc)[:200],
            })
        raise
    if tracking:
        _append_call({
            "model": model or _safe_model(), "temperature": temperature,
            "maxTokens": max_tokens, "reasoningEffort": reasoning_effort,
            "elapsedS": round(time.time() - t0, 2), "outcome": "ok",
            "finish": res.get("finish"), "requests": res.get("requests", 1),
            "usage": getattr(_LAST_USAGE, "value", None) or {},
        })
    return res


def _safe_model():
    """组装观测元数据用的模型名；配置缺失时不抛异常（观测不得影响主链）。"""
    try:
        return _default_model()
    except Exception:  # noqa: BLE001 - 观测字段失败不能影响生成
        return ""


def _emit_block_reasoning(on_reasoning, reasoning, elapsed=0.0):
    """非流式路径：返回后一次性补发完整推理原文（无逐字过程但不丢内容）。"""
    if on_reasoning and reasoning:
        _safe_cb(on_reasoning, reasoning, elapsed)


def iter_json_objects(text):
    """按顺序产出文本中每个「顶层」完整 JSON 对象（容忍 markdown 代码块与前后杂质）。

    推理模型有时会把多个动作连在一起输出；恢复空输出时要求「恰好一个」候选，
    所以这里逐个产出而不是只取第一个。注意嵌套对象不算独立候选：
    顶层对象匹配后从其结尾继续扫描。
    """
    text = re.sub(r"```(?:json)?", "", text or "")
    start = text.find("{")
    while start >= 0:
        depth, in_str, escape = 0, False, False
        end = -1
        for k in range(start, len(text)):
            ch = text[k]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = k
                    try:
                        yield json.loads(text[start:k + 1])
                    except json.JSONDecodeError:
                        pass
                    break
        start = text.find("{", (end + 1) if end >= 0 else start + 1)


def parse_json(text):
    """从模型输出中提取第一个完整 JSON 对象。

    容错：markdown 代码块、JSON 前后杂质、以及「一次输出多个 JSON 对象」（取第一个完整对象）。
    """
    text = re.sub(r"```(?:json)?", "", text or "").strip().strip("`")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for obj in iter_json_objects(text):
        return obj
    raise json.JSONDecodeError("no complete JSON object found", (text or "")[:200], 0)
