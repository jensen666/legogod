# -*- coding: utf-8 -*-
"""造型路线 D（图片引导）与 E（Mesh 转积木）最小实验接口（对接 legogod/shape_experiment.py）。

入口契约：builder(chain, helpers, feedback="", attempt=1) -> (args, meta)。
D 每次调用：第 1 次生成 1 张主视角参考图（第 2 次复用，不重复请求/计费）→ 1 次视觉请求据图 + 需求 + 规划 +
入口 feedback 输出 save_design3 args；解析/Schema/请求失败返回 {"__feedback__": 纠错说明} 供入口下一轮
（MAX_ROUTE_ATTEMPTS=2 → 视觉请求合计 ≤2 次），图片/计划/截止/取消直接抛错。args 由入口做
check_save3_schema + accept_design3；本模块不写主链状态、不 promote、不绕过门禁/契约/求解。
视觉调用用量由 chat_fn/llm.chat 的 run 级观测汇总；图像媒体用量与费用记在 meta.media。
E：服务端无文本→3D Mesh 模型/端点，按约定记「未验证」并抛错；tools/shape_media_probe.py 的 voxelize_mesh
只是未来接入真实 Mesh 的体素化底座，不作为本轮 E 路线结果。
"""
import base64, hashlib, json, os, re, time, urllib.error, urllib.request

from . import llm
from . import workflow_ops as wops
from .agent import AGENT_SYSTEM
from .paths import ARTIFACTS_DIR
from .run_observability import extract_usage_cost

ROUTE_STATUS = {"D": "unverified", "E": "unverified"}
ROUTE_NOTES = {
    "D": ("本轮未验证：当前环境未接入可用的图像生成模型；图片引导原型已实现，"
          "在配置允许的图像模型（LEGOGOD_IMAGE_MODEL）后可按既有原型接入，"
          "本轮不运行 D、不计入路线对比。"),
    "E": ("未验证：当前环境未提供可用的文本→3D Mesh 模型或端点；"
          "不生成网格、不以算子伪装 Mesh，不计入路线失败。"),
}
IMAGE_DEFAULT_MODEL = ""  # 无内置默认：由 LEGOGOD_IMAGE_MODEL 或 helpers.image_model 指定
IMAGE_DEFAULT_SIZE, IMAGE_DEFAULT_QUALITY, IMAGE_TIMEOUT_S, OPS_RESERVE_S = "1024x1024", "low", 300, 90
MAX_ROUTE_ATTEMPTS, OPS_REASONING_EFFORT, UA = 2, "low", "legogod/1.0"
OPS_MAX_TOKENS = int(os.environ.get("LEGOGOD_ROUTE_D_MAX_TOKENS") or 24000)  # 实测简单题用 11689/12000，留余量
D_MODE_SUFFIX = """

## 图片引导模式（路线 D，仅本轮生效）
现在不是 plan_design 阶段，也不需要画图后标注。用户消息里有一张参考图（image_url）与规划结果，
请只输出一个 JSON 对象：{"thought":"1~2句","action":"save_design3","args":{…}}。
- 参考图只用于确定轮廓、比例、层次与配色分区，不是逐像素搬运，也不要在图里数砖块；背面与侧面未明确时按对称与常识补全。
- args 必须含 name、slug、notes、features、defaultPart、ops；ops 只用算子闭集（box/cylinder/wedge/loft/hollow/mirror/paint），
  每个几何算子写 part 与 color；坐标不越界：x∈[0,{W})、y∈[0,{L})、z∈[0,{D})。
- 必需部位都必须被算子真实写到且不被后续算子完全覆盖/挖空；小面积平面色点用 paint 或 role="surface"。
- 立体部位要真实凸出/有截面阶跃/薄壁或斜面，不能是贴着主体的 1 格厚平齐墙皮；整体连成一体、y=0 有落地支撑。
- 若用户消息给出上一轮未通过反馈，必须逐条修正后重新输出完整新 JSON，不要重复同一错误。
- 不要输出 markdown 代码块或额外解释，不要改用 save_design / revise_ops。
"""
MESH_PROBE_EVIDENCE = {
    "probedAt": "2026-12-15", "endpointHits": 0,
    "conclusion": "当前环境未提供可用的文本→3D Mesh 模型或端点；外部 Mesh 生成能力未验证（不视作失败）",
}


class ShapeRouteError(Exception):
    """路线 D/E 的明确失败；携带结构化 meta 供 run 记录使用。"""

    def __init__(self, message, *, route="D", reason="route_failed", meta=None):
        super().__init__(message)
        self.route, self.reason, self.meta = route, reason, meta or {}


# ---------------- helpers 访问与基础工具 ----------------
def _h(helpers, name, default=None):
    """兼容 dict 与属性对象形式的 helpers。"""
    return helpers.get(name, default) if isinstance(helpers, dict) else getattr(helpers, name, default)


def _clock(helpers):
    fn = _h(helpers, "clock")
    return fn if callable(fn) else time.monotonic


def _remaining(helpers):
    """返回 (deadline|None, 剩余秒|None)。"""
    deadline = _h(helpers, "deadline")
    return (deadline, deadline - _clock(helpers)()) if deadline is not None else (None, None)


def _emit(helpers, kind, text, meta=None):
    fn = _h(helpers, "emit")
    if callable(fn):
        try:
            fn(kind, text, meta)
        except Exception:  # noqa: BLE001 - 观测通道失败不得中断路线
            pass


def _out_dir(helpers):
    return _h(helpers, "out_dir") or os.path.join(
        ARTIFACTS_DIR, "shape-eval", "media", str(_h(helpers, "run_id") or "run"))


def _save_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def _configured_model():
    try:
        return str(llm.config().get("model") or "")
    except Exception:  # noqa: BLE001 - 单测/无 .env 环境
        return ""


def _resolve_vision_model(helpers):
    """视觉模型：LEGOGOD_VISION_MODEL 优先；其次 helpers.vision_model；缺省用当前配置模型。"""
    env = str(os.environ.get("LEGOGOD_VISION_MODEL") or "").strip()
    if env:
        return env, "env:LEGOGOD_VISION_MODEL"
    model = str(_h(helpers, "vision_model") or "").strip()
    if model:
        return model, "helpers.vision_model"
    model = _configured_model()
    return model, "configured-model" if model else "configured-default"


def _resolve_image_model(helpers):
    env = str(os.environ.get("LEGOGOD_IMAGE_MODEL") or "").strip()
    if env:
        return env, "env:LEGOGOD_IMAGE_MODEL"
    model = str(_h(helpers, "image_model") or "").strip()
    return (model, "helpers.image_model") if model else (IMAGE_DEFAULT_MODEL, "unset")


def _route_deadline_error(message, attempt, meta):
    """截止类失败交给主链 GenerationFailure(kind=deadline)，便于运行记录正确归因。"""
    from .workflow import GenerationFailure
    return GenerationFailure(message, kind="deadline", stage="draw", info={
        "route": "D", "attempt": attempt, "media": meta.get("media"), "notes": meta.get("notes")})


# ---------------- 提示词 ----------------
def _plan_bits(chain):
    """提取规划要素（缺省安全降级）：(plan, parts, gw, gd, layers)。"""
    plan = getattr(chain, "plan", None) or {}
    parts = getattr(chain, "parts_norm", None) or []
    grid = plan.get("grid") if isinstance(plan.get("grid"), dict) else {}
    try: gw, gd, layers = int(grid.get("w") or 0), int(grid.get("d") or 0), int(plan.get("layers") or 0)
    except (TypeError, ValueError): gw = gd = layers = 0
    return plan, parts, gw, gd, layers


def build_reference_prompt(chain):
    """参考图提示词：仅 1 张主视角（正面偏右 3/4），控制 D 路线出图成本。"""
    desc = str(getattr(chain, "desc", "") or "").strip()[:2000]
    plan, parts, gw, gd, layers = _plan_bits(chain)
    feats = [str(f).strip() for f in (plan.get("features") or []) if str(f).strip()][:8]
    pnames = [str(p.get("name") or p.get("id") or "").strip() for p in parts][:10]
    aspect = f"{gw}:{gd}:{layers}" if gw and gd and layers else "按需求比例"
    return (f"请生成一张乐高积木模型的实物参考图。用户需求：{desc}\n"
            "画面要求：完整展示主体，不裁切、不拆解，主体居中；正面偏右约 45° 三分之四视角；纯白或浅灰无缝背景；"
            "柔和棚拍光，色彩准确鲜明；必须是乐高式积木（带凸点、砖块接缝）拼成的实体模型，不是说明书、步骤图、"
            "分解图或多视图拼图；不要文字、标注、水印、边框。\n"
            f"结构与比例参考：规划网格 {gw}×{gd} 格、共 {layers} 层（宽:深:高≈{aspect}）；"
            f"可辨识特征：{'、'.join(feats) if feats else '按需求'}"
            + (f"；主要部位：{'、'.join(n for n in pnames if n)}" if any(pnames) else "")
            + "。背面与侧面未说明时按对称与常识补全。")


def _image_data_url(image_path):
    """读取参考图并编码为 data URL（与 review.py 的 image_url 格式一致）。"""
    with open(image_path, "rb") as f:
        raw = f.read()
    low = image_path.lower()
    mime = "image/jpeg" if low.endswith((".jpg", ".jpeg")) else ("image/webp" if low.endswith(".webp") else "image/png")
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}", raw


def build_ops_messages(chain, image_path, feedback=""):
    """构造视觉模型消息：真实附带参考图（image_url data URL）+ 需求 + 规划 + 入口反馈 + 输出协议。"""
    desc = str(getattr(chain, "desc", "") or "").strip()
    plan, parts, gw, gd, layers = _plan_bits(chain)
    data_url, _raw = _image_data_url(image_path)
    part_lines = [f"- {p.get('id')}（{p.get('name') or p.get('id')}，role={p.get('role') or 'solid'}，"
                  f"{'必需' if p.get('required', True) else '可选'}）来源：{p.get('source') or '—'}" for p in parts]
    feats = [str(f).strip() for f in (plan.get("features") or []) if str(f).strip()]
    text = (f"用户需求：{desc}\n\n规划结果：网格 {gw}×{gd}、恰好 {layers} 层；预估体素 {plan.get('estimatedVoxels')}；"
            f"结构说明：{plan.get('structure') or '—'}\n几何特征清单：\n- " + "\n- ".join(feats) + "\n"
            "部位清单（ops 的 part 只能用这些 id）：\n" + "\n".join(part_lines) + "\n\n"
            "上面附带参考图（主视角）。请据图 + 需求 + 规划只输出一个 JSON：\n"
            '{"thought":"1~2句","action":"save_design3","args":{"name":"中文名","slug":"ascii-id","notes":"…",'
            '"features":["…"],"defaultPart":"主体部位id","ops":[{"op":"box","x":0,"y":0,"z":0,"w":6,"d":4,"h":2,'
            '"part":"部位id","color":"红色"}, …]}}\n'
            f"硬约束：ops 不越界（x∈[0,{gw})、y∈[0,{layers})、z∈[0,{gd})）；每个必需部位都要有真实体素；"
            "立体部位不是 1 格厚平齐墙皮/单格突起；整体连成一体、y=0 有支撑；只输出这一个 JSON。")
    fb = str(feedback or "").strip()
    if fb:
        text = f"上一轮尝试未通过，入口反馈如下（必须逐条修正，不要重复同一错误）：\n{fb[:1800]}\n\n" + text
    suffix = D_MODE_SUFFIX.replace("{W}", str(gw)).replace("{L}", str(layers)).replace("{D}", str(gd))
    return [{"role": "system", "content": AGENT_SYSTEM + suffix},
            {"role": "user", "content": [{"type": "text", "text": text},
                                         {"type": "image_url", "image_url": {"url": data_url}}]}]


# ---------------- 参考图生成与跨尝试复用（媒体请求） ----------------
def _http_post_json(url, body, timeout):
    """内置 JSON POST；返回 (status|None, payload, elapsed)；网络异常以 payload.error 返回（测试可 monkeypatch）。"""
    model = body.get("model") if isinstance(body, dict) else None
    if not llm.model_allowed(model):
        return 403, {"error": f"模型 {model!r} 不在允许清单内（LEGOGOD_ALLOWED_MODELS）；"
                              "本次请求已拒绝，未发出"}, 0.0
    hdrs = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": UA,
            "Authorization": f"Bearer {llm.config()['api_key']}"}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=hdrs, method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, status = r.read().decode("utf-8", "replace"), getattr(r, "status", 200)
    except urllib.error.HTTPError as e:
        raw, status = e.read().decode("utf-8", "replace"), e.code
    except Exception as e:  # noqa: BLE001 - 网络/超时失败如实记录
        return None, {"error": f"{type(e).__name__}: {e}"}, round(time.time() - t0, 2)
    try: payload = json.loads(raw)
    except ValueError: payload = {"raw": raw[:1000]}
    return status, payload, round(time.time() - t0, 2)


def generate_reference_image(chain, helpers, out_dir, prompt, timeout):
    """生成 1 张参考图并落盘；返回 media 记录（失败也返回，由调用方判定）。"""
    model, model_src = _resolve_image_model(helpers)
    size = str(os.environ.get("LEGOGOD_IMAGE_SIZE") or _h(helpers, "image_size") or IMAGE_DEFAULT_SIZE)
    quality = str(os.environ.get("LEGOGOD_IMAGE_QUALITY") or _h(helpers, "image_quality") or IMAGE_DEFAULT_QUALITY)
    if not model:
        return {"model": "", "modelSource": model_src, "requestCount": 0, "elapsedS": 0.0, "ok": False,
                "referenceImagePath": None, "cost": None, "costKnown": False, "costSource": None,
                "error": "未配置图像模型（LEGOGOD_IMAGE_MODEL）"}
    payload = {"model": model, "prompt": prompt, "n": 1, "size": size, "quality": quality, "response_format": "b64_json"}
    path = os.path.join(out_dir, "route_d_reference.png")
    media = {"model": model, "modelSource": model_src, "request": payload, "requestCount": 1, "elapsedS": 0.0,
             "status": None, "ok": False, "referenceImagePath": None, "imageBytes": 0, "imageSize": None, "sha256": None,
             "responseModel": None, "responseSize": None, "usage": None, "cost": None, "costKnown": False,
             "costSource": None, "error": None, "reused": False, "note": "图像 usage 无费用字段时费用记未知，不按 0 计"}
    status, resp, elapsed = _http_post_json(llm.config()["base_url"] + "/images/generations", payload, timeout)
    media.update({"status": status, "elapsedS": elapsed})
    data = resp.get("data") if isinstance(resp, dict) else None
    item = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else None
    if item is None:
        media["error"] = json.dumps({"status": status, "body": resp}, ensure_ascii=False)[:800]
    else:
        try:
            raw = base64.b64decode(item["b64_json"]) if item.get("b64_json") else b""
            if not raw and item.get("url"):
                req = urllib.request.Request(item["url"], headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=timeout) as r: raw = r.read()
            if raw:
                with open(path, "wb") as f: f.write(raw)
                png = len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n"
                media.update({"ok": True, "referenceImagePath": path, "imageBytes": len(raw),
                              "imageSize": [int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")] if png else None,
                              "sha256": hashlib.sha256(raw).hexdigest()})
            else:
                media["error"] = "响应 data[0] 既无 b64_json 也无 url"
        except Exception as e:  # noqa: BLE001 - 解码/落盘失败如实记录
            media["error"] = f"image_decode_failed: {type(e).__name__}: {e}"
    if isinstance(resp, dict):
        usage = resp.get("usage") if isinstance(resp.get("usage"), dict) else None
        cost, cost_src = extract_usage_cost(usage)
        media.update({"responseModel": resp.get("model"), "responseSize": resp.get("size"), "usage": usage,
                      "cost": cost, "costKnown": cost is not None, "costSource": cost_src})
    return media


def _reuse_media(out_dir, ref_path, image_model, image_src, attempt):
    """第 2 次尝试复用上一轮参考图：不重复请求/计费；上一轮费用见其 builderMeta.media。"""
    prev = {}
    try:
        with open(os.path.join(out_dir, "route_d_media_meta.json"), encoding="utf-8") as f:
            prev = json.load(f) or {}
    except (OSError, ValueError):
        prev = {}
    with open(ref_path, "rb") as f:
        raw = f.read()
    png = len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n"
    media = {k: prev.get(k) for k in ("model", "modelSource", "responseModel", "responseSize", "imageSize",
                                      "sha256", "imageBytes", "status", "usage", "cost", "costSource")}
    media.update({"model": prev.get("model") or image_model, "modelSource": prev.get("modelSource") or image_src,
                  "referenceImagePath": ref_path, "imageBytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                  "imageSize": prev.get("imageSize") or ([int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")] if png else None),
                  "requestCount": 0, "elapsedS": 0.0, "ok": True, "reused": True, "reusedFromAttempt": attempt - 1,
                  "usage": None, "cost": None, "costKnown": False, "costSource": None, "error": None,
                  "note": "复用上一轮参考图：本轮无图像请求、不重复计费；参考图费用见上一轮 builderMeta.media"})
    return media


# ---------------- 解析、归一化与反馈 ----------------
def _extract_action_args(content, reasoning="", finish=None):
    """从模型输出提取 save_design3 args；兼容 action 包装、直接 args、代码块、多对象与推理恢复。"""
    text, note = (content or "").strip(), None
    objs = [o for o in llm.iter_json_objects(text) if isinstance(o, dict)] if text else []
    if not objs and (not text or finish == "length") and reasoning:
        cands = [o for o in llm.iter_json_objects(reasoning) if isinstance(o, dict)
                 and o.get("action") == "save_design3" and isinstance(o.get("args"), dict)]
        if len(cands) == 1:
            objs, note = cands, "从推理文本恢复唯一 save_design3 JSON"
    if not objs:
        return None, "未找到可解析的 JSON 对象", note
    for obj in objs:
        if obj.get("action") == "save_design3":
            return (obj["args"], None, note) if isinstance(obj.get("args"), dict) else (None, "action=save_design3 的 args 必须是对象", note)
        if "ops" in obj and isinstance(obj.get("ops"), list): return obj, None, note  # 容忍直接输出 args
    actions = [o.get("action") for o in objs if o.get("action") is not None]
    return (None, f"非预期 action（{actions[0]!r}）；当前只接受 save_design3", note) if actions else (None, "JSON 缺少 action=save_design3 与 args.ops", note)


def normalize_ops_args(raw_args, chain, helpers):
    """补齐纯元数据字段（name/slug/features/defaultPart），不改动 ops 几何。"""
    args, defaulted = dict(raw_args or {}), []
    plan, parts, _w, _d, _l = _plan_bits(chain)
    if not str(args.get("name") or "").strip():
        args["name"] = "乐高模型"; defaulted.append("name")
    if not str(args.get("slug") or "").strip():
        args["slug"] = re.sub(r"[^a-z0-9-]+", "-", f"route-d-{_h(helpers, 'run_id') or 'route'}".lower()).strip("-") or "route-d"
        defaulted.append("slug")
    if not isinstance(args.get("features"), list) or not args.get("features"):
        args["features"] = [str(f) for f in (plan.get("features") or []) if str(f).strip()] or ["造型"]
        defaulted.append("features")
    if not str(args.get("defaultPart") or "").strip() and parts:
        args["defaultPart"] = parts[0]["id"]; defaulted.append("defaultPart")
    return args, defaulted


def _retry_feedback(chain, parse_error=None, schema_errors=None, request_error=None):
    """构造返回给入口的 __feedback__（下一轮尝试会原样拼进视觉提示词）。"""
    _plan, parts, gw, gd, layers = _plan_bits(chain)
    pids = "、".join(str(p.get("id")) for p in parts)
    if request_error:
        head = f"上一轮模型请求失败：{request_error}"
    elif parse_error:
        head = f"上一轮输出无法解析：{parse_error}"
    else:
        head = "上一轮输出未通过 save_design3 结构校验："
    return "\n".join([head] + [f"- {e}" for e in (schema_errors or [])[:8]] + [
        "请重新输出完整 save_design3 JSON（action=save_design3，args 内含完整 ops 列表，不要只给片段或改用 save_design）："
        f"网格 {gw}×{gd}、恰好 {layers} 层；ops 的 part 只能用：{pids or '规划部位'}；"
        "每个几何算子写 part 与 color；坐标不越界；必需部位保留真实体素；"
        "立体部位要有真实凸出/截面阶跃/薄壁或斜面，不能是 1 格厚平齐墙皮或单格突起；整体连成一体、y=0 有支撑。"])


# ---------------- 视觉调用与路线 D 主入口 ----------------
def _vision_call(helpers, messages, deadline=None):
    """env 指定视觉模型且入口有 vision_chat_fn 时走它；否则 chat_fn(model=视觉模型)（未配 env 用配置模型）。"""
    kw = {"max_tokens": OPS_MAX_TOKENS, "temperature": 0.2, "reasoning_effort": OPS_REASONING_EFFORT,
          "deadline": deadline, "verbose": False}
    vision_fn, env_model = _h(helpers, "vision_chat_fn"), str(os.environ.get("LEGOGOD_VISION_MODEL") or "").strip()
    if callable(vision_fn) and env_model:
        return vision_fn(messages, **kw)
    fn = _h(helpers, "chat_fn")
    model, _src = _resolve_vision_model(helpers)
    if callable(fn):
        return fn(messages, model=model, **kw) if model else fn(messages, **kw)
    if callable(vision_fn):
        return vision_fn(messages, **kw)
    return llm.chat(messages, model=model, **kw) if model else llm.chat(messages, **kw)


def build_route_d(chain, helpers, feedback="", attempt=1):
    """路线 D：参考图（第 2 次尝试复用）→ 1 次视觉请求据图 + feedback 输出 save_design3 args。
    成功产出 Schema 合法候选时返回完整 save_design3 args（交入口 check_save3_schema + accept_design3 做门禁/契约
    判定；meta.ok=true 仅表示本模块产出合法候选，不代表门禁通过）；解析/Schema/请求失败返回 {"__feedback__": 纠错
    说明} 供入口下一轮（≤2 次尝试）；图片失败/计划缺失抛 ShapeRouteError；截止/取消抛主链 deadline/Cancelled 异常。
    """
    attempt = max(1, int(attempt or 1))
    clock = _clock(helpers); t_start = clock()
    plan, parts, gw, gd, layers = _plan_bits(chain)
    out_dir = _out_dir(helpers)
    os.makedirs(out_dir, exist_ok=True)
    vision_model, vision_src = _resolve_vision_model(helpers)
    image_model, image_src = _resolve_image_model(helpers)
    meta = {"route": "D", "attempt": attempt, "ok": False, "outDir": out_dir,
            "model": {"ops": str(_h(helpers, "model") or _configured_model() or ""), "vision": vision_model or "(configured-default)",
                      "visionSource": vision_src, "image": image_model, "imageSource": image_src},
            "media": {"referenceImagePath": None, "requestCount": 0, "elapsedS": 0.0,
                      "model": image_model, "cost": None, "costKnown": False, "costSource": None},
            "vision": {"usedImage": False, "imageAttached": False, "responseOk": False,
                       "model": vision_model or "(configured-default)", "modelSource": vision_src},
            "attempts": [], "notes": "", "totalElapsedS": 0.0}

    def save_meta():
        meta["totalElapsedS"] = round(clock() - t_start, 2)
        for name in (f"route_d_meta_attempt_{attempt}.json", "route_d_meta.json"):
            try: _save_json(os.path.join(out_dir, name), meta)
            except OSError: pass

    def fail(message, reason, extra=""):
        if extra:
            meta["notes"] = (meta["notes"] + "；" + extra).strip("；")
        meta["notes"] = (meta["notes"] + "；" + message).strip("；") if meta["notes"] else message
        save_meta()
        return ShapeRouteError(message, route="D", reason=reason, meta=meta)

    def retry(feedback_text, note=""):
        meta["ok"] = False
        meta["notes"] = note or feedback_text[:300]
        save_meta()
        _emit(helpers, "error", f"路线 D 第 {attempt} 次未产出可用设计：{feedback_text[:180]}")
        return {"__feedback__": feedback_text}, meta

    def deadline_fail(message):
        meta["notes"] = message; save_meta()
        return _route_deadline_error(message, attempt, meta)

    if not isinstance(plan, dict) or not parts or gw <= 0 or gd <= 0 or layers <= 0:
        raise fail("路线 D 需要入口先提供合法 plan 与 parts_norm", "plan_missing")
    ref_path = os.path.join(out_dir, "route_d_reference.png")
    _deadline, rem = _remaining(helpers)
    reserve = float(os.environ.get("LEGOGOD_ROUTE_D_RESERVE_S") or OPS_RESERVE_S)
    reuse = attempt > 1 and os.path.isfile(ref_path) and os.path.getsize(ref_path) > 0
    if not image_model and not reuse:
        raise fail("未配置图像模型：请设置 LEGOGOD_IMAGE_MODEL 或 helpers.image_model", "image_model_missing")
    if reuse:
        if rem is not None and rem <= 10:
            raise deadline_fail(f"路线 D 复用参考图后剩余 {rem:.0f}s 不足以调用视觉模型")
        media = _reuse_media(out_dir, ref_path, image_model, image_src, attempt)
        meta["media"] = media
        _emit(helpers, "info", f"路线 D：复用第 {attempt - 1} 次参考图（不重复请求/计费）：{ref_path}")
    else:
        if rem is not None and rem <= reserve + 20:
            raise deadline_fail(f"距模型调用截止仅剩 {rem:.0f}s，不足以完成参考图 + 据图生成算子")
        img_timeout = IMAGE_TIMEOUT_S if rem is None else max(30, min(IMAGE_TIMEOUT_S, rem - reserve))
        _emit(helpers, "tool", f"路线 D：调用图像模型 {image_model}（单张主视角、low/1024x1024、超时 {int(img_timeout)}s）生成参考图")
        media = generate_reference_image(chain, helpers, out_dir, build_reference_prompt(chain), img_timeout)
        meta["media"] = media
        try: _save_json(os.path.join(out_dir, "route_d_media_meta.json"), media)
        except OSError: pass
        if not media.get("ok") or not media.get("referenceImagePath"):
            raise fail(f"参考图生成失败：{media.get('error') or '未知原因'}", "image_failed",
                       f"media status={media.get('status')} elapsed={media.get('elapsedS')}s")
        _emit(helpers, "info", f"路线 D：参考图已生成（{media.get('elapsedS')}s，{media.get('imageSize') or '?'}，费用{'已知' if media.get('costKnown') else '未知'}）：{media['referenceImagePath']}")

    # 1 次视觉请求：真实附带参考图 + 入口反馈
    fb_text = str(feedback or "").strip()
    messages = build_ops_messages(chain, media["referenceImagePath"], feedback=fb_text)
    _url, raw_bytes = _image_data_url(media["referenceImagePath"])
    meta["vision"].update({"usedImage": True, "imageAttached": True, "imagePath": media["referenceImagePath"],
                           "imageBytes": len(raw_bytes), "imageSha256": hashlib.sha256(raw_bytes).hexdigest(),
                           "feedbackUsed": bool(fb_text), "feedbackChars": len(fb_text)})
    _emit(helpers, "tool", f"路线 D：视觉模型据图生成算子（第 {attempt}/{MAX_ROUTE_ATTEMPTS} 次尝试，"
                           f"模型 {vision_model or '默认'}，max_tokens={OPS_MAX_TOKENS}，反馈 {len(fb_text)} 字）")
    entry = {"attempt": attempt, "purpose": "ops_from_image", "model": vision_model or None,
             "requests": 0, "elapsedS": 0.0, "finish": None, "parseOk": False, "schemaOk": False,
             "stage": "request", "errors": [], "feedbackUsed": bool(fb_text)}
    t0 = clock()
    try:
        resp = _vision_call(helpers, messages, deadline=_deadline)
    except Exception as e:  # noqa: BLE001 - 含 LLMDeadline/LLMCancelled/网络错误，统一记录
        raw_error = f"{type(e).__name__}: {e}"
        entry.update({"elapsedS": round(clock() - t0, 2), "errors": [raw_error]})
        meta["attempts"].append(entry)
        if isinstance(e, (llm.LLMDeadline, llm.LLMCancelled)):
            entry["stage"] = "deadline" if isinstance(e, llm.LLMDeadline) else "cancelled"
            if isinstance(e, llm.LLMCancelled):
                save_meta(); from .workflow import CancelledError
                raise CancelledError() from None
            raise deadline_fail(f"路线 D 视觉调用截止：{raw_error}") from None
        return retry(_retry_feedback(chain, request_error=raw_error), f"视觉调用失败：{raw_error[:200]}")
    entry["elapsedS"] = round(clock() - t0, 2)
    entry["requests"] = int(resp.get("requests") or 0)
    content, reasoning = str(resp.get("content") or ""), str(resp.get("reasoning_content") or "")
    entry["finish"] = resp.get("finish")
    meta["vision"].update({"responseOk": bool(content.strip()), "responseChars": len(content)})
    try:
        with open(os.path.join(out_dir, f"route_d_attempt_{attempt}.txt"), "w", encoding="utf-8") as f: f.write(content)
    except OSError: pass
    args_raw, parse_err, recover = _extract_action_args(content, reasoning, resp.get("finish"))
    if recover:
        entry["recovery"] = recover
    if parse_err:
        entry.update({"stage": "parse", "errors": [parse_err]})
        meta["attempts"].append(entry)
        return retry(_retry_feedback(chain, parse_error=parse_err), f"解析失败：{parse_err}")
    args, defaulted = normalize_ops_args(args_raw, chain, helpers)
    if defaulted:
        entry["defaultedFields"] = defaulted
    schema_errs = list(wops.check_save3_schema(args, plan, parts))
    if schema_errs:
        entry.update({"parseOk": True, "stage": "schema", "errors": schema_errs[:12]})
        meta["attempts"].append(entry)
        return retry(_retry_feedback(chain, schema_errors=schema_errs), f"Schema 未通过：{schema_errs[0][:180]}")
    entry.update({"parseOk": True, "schemaOk": True, "stage": "ops_ready", "errors": []})
    meta["attempts"].append(entry)
    meta["vision"].update({"responseOk": True, "responseChars": len(content), "recoveredFromReasoning": bool(recover)})
    meta.update({"ok": True, "notes": f"第 {attempt} 次产出 Schema 合法算子（{entry['requests']} 次 HTTP / {entry['elapsedS']}s）；"
                                      f"参考图 {media['referenceImagePath']}；门禁/契约/求解由入口执行"})
    save_meta()
    _emit(helpers, "info", f"路线 D：第 {attempt} 次产出 Schema 合法算子（{entry['requests']} 次 HTTP / {entry['elapsedS']}s），交入口门禁")
    return args, meta


# ---------------- 路线 E（未验证） ----------------
def build_route_e(chain, helpers, feedback="", attempt=1):
    """路线 E：外部文本→3D Mesh 服务缺失，按方案记「未验证」并抛错，不伪造 Mesh 结果。"""
    out_dir = _out_dir(helpers)
    meta = {"route": "E", "attempt": int(attempt or 1), "ok": False, "status": "unverified", "verified": False,
            "outDir": out_dir, "model": {"mesh": None, "ops": str(_h(helpers, "model") or _configured_model() or "")},
            "media": {"requestCount": 0, "elapsedS": 0.0, "cost": None, "costKnown": False},
            "attempts": [], "evidence": dict(MESH_PROBE_EVIDENCE), "notes": ROUTE_NOTES["E"]}
    try:
        _save_json(os.path.join(out_dir, "route_e_meta.json"), meta)
    except OSError:
        pass
    raise ShapeRouteError("E 路线未验证：当前环境无可用的文本→3D Mesh 模型/端点；"
                          "本轮不实现伪 Mesh 原型", route="E", reason="mesh_service_unavailable", meta=meta)
