# -*- coding: utf-8 -*-
"""路线 D/E 最小实验模块测试：全部用假响应，不发起真实网络调用，不写主链/生产状态。

覆盖：与 shape_experiment 入口契约（feedback/attempt/__feedback__）、参考图媒体请求与第 2 次复用、
费用可得性与不重复计费、视觉输入真实附带参考图（image_url data URL）、解析（包装/直接 args/代码块/
多对象/推理恢复/错误 action）、最多 2 次请求与入口反馈重试、失败标记（图片/截止/取消/请求错误）、
门禁延后到入口（不预拦截、不绕过）、E 未验证、体素化底座关键边界。
"""
import base64
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from legogod import llm
from legogod import shape_experiment as se
from legogod import shape_route_de as rd
from legogod import workflow_ops as wops
from legogod.workflow import CancelledError, GenerationFailure
from tools.shape_media_probe import fit_mesh_vertices, voxelize_mesh

# 1x1 合法 PNG（用于验证 b64 解码、落盘、PNG IHDR 尺寸读取与视觉 data URL）
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PNG_B64 = base64.b64encode(TINY_PNG).decode("ascii")

DESC = "用积木拼一个红色小汽车，带四个黑色车轮"
PARTS = [
    {"id": "body", "name": "车身", "required": True, "source": "红色小汽车", "role": "solid"},
    {"id": "wheel", "name": "车轮", "required": True, "source": "车轮", "role": "solid"},
]
PLAN = {"features": ["红色车身", "四个车轮"], "structure": "长方形车身加四个外凸车轮",
        "grid": {"w": 6, "d": 4}, "layers": 4, "estimatedVoxels": 300, "parts": PARTS}
# 车身 y=0..1,z=1..2；四轮在 z=0/3 外凸 2 格：编译通过且通过突显门禁（共 32 体素）
OPS_OK = [
    {"op": "box", "x": 0, "y": 0, "z": 1, "w": 6, "d": 2, "h": 2, "part": "body", "color": "红色"},
    {"op": "box", "x": 1, "y": 0, "z": 0, "w": 1, "d": 1, "h": 2, "part": "wheel", "color": "黑色"},
    {"op": "box", "x": 4, "y": 0, "z": 0, "w": 1, "d": 1, "h": 2, "part": "wheel", "color": "黑色"},
    {"op": "box", "x": 1, "y": 0, "z": 3, "w": 1, "d": 1, "h": 2, "part": "wheel", "color": "黑色"},
    {"op": "box", "x": 4, "y": 0, "z": 3, "w": 1, "d": 1, "h": 2, "part": "wheel", "color": "黑色"},
]
ARGS_OK = {"name": "红色小汽车", "slug": "red-car", "notes": "参考图引导", "features": ["红色车身", "四个车轮"],
           "defaultPart": "body", "ops": OPS_OK}
# 车轮只占 1 格 → 编译通过但门禁应拦截（立体部位最小体量 2）
OPS_BAD_GATE = [
    {"op": "box", "x": 0, "y": 0, "z": 1, "w": 6, "d": 2, "h": 2, "part": "body", "color": "红色"},
    {"op": "box", "x": 2, "y": 0, "z": 1, "w": 1, "d": 1, "h": 1, "part": "wheel", "color": "黑色"},
]
OPS_BAD_PART = [
    {"op": "box", "x": 0, "y": 0, "z": 1, "w": 6, "d": 2, "h": 2, "part": "body", "color": "红色"},
    {"op": "box", "x": 1, "y": 0, "z": 0, "w": 1, "d": 1, "h": 2, "part": "wing", "color": "黑色"},
]


class FakeClock:
    """单调递增的假时钟（每次调用 +0.1s）。"""

    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        self.t += 0.1
        return self.t


class FakeChat:
    """按序返回假响应；若被多调用一次直接失败，用于断言请求上限。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, messages, **kw):
        self.calls.append({"messages": messages, **kw})
        if not self.responses:
            raise AssertionError("出现预期外的额外模型请求")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeImagePost:
    """假的 /images/generations HTTP 响应；记录请求体。"""

    def __init__(self, *, status=200, usage=None, model="test-image-model-v2", size="1536x1024", b64=None, payload=None):
        self.status, self.usage, self.model, self.size, self.b64, self.payload = status, usage, model, size, b64, payload
        self.calls = []

    def __call__(self, url, body, timeout):
        self.calls.append({"url": url, "body": body, "timeout": timeout})
        if self.payload is not None:
            return self.status, self.payload, 12.5
        resp = {"created": 1, "model": self.model, "size": self.size, "quality": body.get("quality"),
                "data": [{"b64_json": PNG_B64 if self.b64 is None else self.b64}]}
        if self.usage is not None:
            resp["usage"] = self.usage
        return self.status, resp, 12.5


def wrap_resp(args, *, requests=1, finish="stop", reasoning=""):
    """把 args 包成主链协议的 action JSON 响应。"""
    return {"content": json.dumps({"thought": "据图生成", "action": "save_design3", "args": args}, ensure_ascii=False),
            "reasoning_content": reasoning, "finish": finish, "requests": requests}


def make_chain(**over):
    data = {"desc": DESC, "plan": PLAN, "parts_norm": PARTS, "mode": "fast"}
    data.update(over)
    return SimpleNamespace(**data)


def make_helpers(tmp_path, chat, **over):
    data = {"chat_fn": chat, "clock": FakeClock(), "emit": lambda *a, **k: None,
            "out_dir": str(tmp_path / "media"), "run_id": "t1", "deadline": 9000.0}
    data.update(over)
    return SimpleNamespace(**data)


def run_entry_attempts(builder, chain, helpers, max_attempts=2):
    """模拟 shape_experiment.run_candidate 的 2 次尝试 + __feedback__ 循环（不触发真实门禁/求解）。"""
    feedback, results = "", []
    for attempt in range(1, max_attempts + 1):
        args, meta = builder(chain, helpers, feedback=feedback, attempt=attempt)
        raw_args = dict(args) if isinstance(args, dict) else args
        results.append((raw_args, meta))
        fb = args.pop("__feedback__", None) if isinstance(args, dict) else None
        if fb:
            feedback = str(fb)
            continue
        return args, meta, results
    return None, results[-1][1], results


def validate_gate(ops, default_part="body", mode="fast"):
    """用现有 validate_ops_candidate 验证夹具（编译+绑定+门禁），模拟入口行为。"""
    ctx = SimpleNamespace(mode=mode, parts_norm=PARTS, emit=lambda *a, **k: None)
    return wops.validate_ops_candidate(ctx, ops, name="红色小汽车", slug="red-car", features=PLAN["features"],
                                       notes="", default_part=default_part, grid=(6, 4), n_layers=4)


@pytest.fixture
def clean_env(monkeypatch):
    """隔离 .env 与外部环境：测试不读真实密钥、不继承路线环境变量。"""
    for key in ("LEGOGOD_VISION_MODEL", "LEGOGOD_IMAGE_MODEL", "LEGOGOD_IMAGE_SIZE",
                "LEGOGOD_IMAGE_QUALITY", "LEGOGOD_ROUTE_D_RESERVE_S", "LEGOGOD_ALLOWED_MODELS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LEGOGOD_IMAGE_MODEL", "test-image-model")
    monkeypatch.setattr(llm, "_load_env", lambda *a, **k: None)
    monkeypatch.setattr(llm, "config", lambda: {"base_url": "https://example.test/v1",
                                                "api_key": "test-key", "model": "test-chat-model"})


# ---------------- 入口契约与状态 ----------------

def test_route_status_notes_and_experiment_bridge():
    # D/E 本轮均未验证、不运行；说明文本只描述状态，不暴露具体模型/服务商信息
    assert rd.ROUTE_STATUS == {"D": "unverified", "E": "unverified"}
    assert "未验证" in rd.ROUTE_NOTES["D"] and "图像" in rd.ROUTE_NOTES["D"]
    assert "未验证" in rd.ROUTE_NOTES["E"] and "Mesh" in rd.ROUTE_NOTES["E"]
    assert se.route_status("D") == "unverified" and se.route_status("E") == "unverified"
    assert se.available_routes() == ["A", "B", "C"], "D/E 未验证时仅 A/B/C 可运行"
    assert "Mesh" in se.route_notes("E")


def test_image_model_missing_fails_clearly(clean_env, monkeypatch, tmp_path):
    """未配置图像模型时不发媒体请求、不伪造参考图，直接给出可操作的失败原因。"""
    monkeypatch.delenv("LEGOGOD_IMAGE_MODEL", raising=False)
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([wrap_resp(ARGS_OK)])
    with pytest.raises(rd.ShapeRouteError) as ei:
        rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    assert ei.value.reason == "image_model_missing"
    assert "LEGOGOD_IMAGE_MODEL" in str(ei.value)
    assert img.calls == [] and chat.calls == []


# ---------------- D：成功路径与 meta/媒体记录 ----------------

def test_success_first_attempt_records_media_and_uses_real_image_input(clean_env, monkeypatch, tmp_path):
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([wrap_resp(ARGS_OK)])
    helpers = make_helpers(tmp_path, chat)
    chain = make_chain()
    args, meta = rd.build_route_d(chain, helpers, feedback="", attempt=1)

    # 1) 返回可直接交给入口门禁校验的完整 save_design3 args；本模块不写主链状态
    assert args["ops"] == OPS_OK
    assert wops.check_save3_schema(args, PLAN, PARTS) == []
    assert validate_gate(args["ops"])[2]["gate_errs"] == []
    assert not hasattr(chain, "model") and not hasattr(chain, "ops")

    # 2) 参考图：仅 1 次媒体请求，参数/落盘/尺寸/费用可得性记录完整
    assert len(img.calls) == 1
    call = img.calls[0]
    assert call["url"] == "https://example.test/v1/images/generations"
    assert call["body"]["model"] == "test-image-model" and call["body"]["size"] == "1024x1024"
    assert call["body"]["quality"] == "low" and call["body"]["response_format"] == "b64_json"
    assert DESC in call["body"]["prompt"] and "四个车轮" in call["body"]["prompt"]
    assert meta["route"] == "D" and meta["attempt"] == 1 and meta["ok"] is True
    assert meta["media"]["requestCount"] == 1 and meta["media"]["elapsedS"] == 12.5
    assert meta["media"]["status"] == 200 and meta["media"]["reused"] is False
    assert meta["media"]["model"] == "test-image-model" and meta["media"]["responseModel"] == "test-image-model-v2"
    assert meta["media"]["usage"] is None  # 该假响应无 usage；费用可得性仍显式记录
    assert meta["media"]["cost"] is None and meta["media"]["costKnown"] is False
    ref = tmp_path / "media" / "route_d_reference.png"
    assert ref.read_bytes() == TINY_PNG and meta["media"]["referenceImagePath"] == str(ref)
    assert meta["media"]["imageSize"] == [1, 1] and meta["media"]["sha256"] == hashlib.sha256(TINY_PNG).hexdigest()

    # 3) 视觉调用：真实附带参考图 data URL，并走视觉模型名（缺省=配置模型）
    assert len(chat.calls) == 1
    cc = chat.calls[0]
    assert cc["model"] == "test-chat-model" and cc["max_tokens"] == rd.OPS_MAX_TOKENS
    assert cc["reasoning_effort"] == "low" and cc["deadline"] == helpers.deadline
    user = cc["messages"][1]["content"]
    assert user[0]["type"] == "text" and DESC in user[0]["text"] and "body" in user[0]["text"]
    assert "上一轮" not in user[0]["text"], "首轮无反馈"
    assert user[1]["type"] == "image_url" and user[1]["image_url"]["url"] == "data:image/png;base64," + PNG_B64
    assert "图片引导模式" in cc["messages"][0]["content"]

    # 4) meta：视觉输入/模型/尝试/写盘（ok=true 仅表示产出 Schema 合法候选，门禁由入口判定）
    assert meta["vision"]["usedImage"] is True and meta["vision"]["imageAttached"] is True
    assert meta["vision"]["imagePath"] == str(ref) and meta["vision"]["imageBytes"] == len(TINY_PNG)
    assert meta["vision"]["imageSha256"] == hashlib.sha256(TINY_PNG).hexdigest()
    assert meta["vision"]["responseOk"] is True and meta["vision"]["feedbackUsed"] is False
    assert meta["model"]["vision"] == "test-chat-model" and meta["model"]["visionSource"] == "configured-model"
    assert meta["model"]["image"] == "test-image-model"
    att = meta["attempts"][0]
    assert att["attempt"] == 1 and att["requests"] == 1 and att["finish"] == "stop"
    assert att["parseOk"] and att["schemaOk"] and att["stage"] == "ops_ready" and att["errors"] == []
    assert att["feedbackUsed"] is False
    assert "门禁/契约/求解由入口执行" in meta["notes"]
    saved = json.loads((tmp_path / "media" / "route_d_meta_attempt_1.json").read_text(encoding="utf-8"))
    assert saved == meta and json.loads((tmp_path / "media" / "route_d_meta.json").read_text(encoding="utf-8")) == meta
    assert (tmp_path / "media" / "route_d_media_meta.json").is_file()
    assert (tmp_path / "media" / "route_d_attempt_1.txt").read_text(encoding="utf-8") == wrap_resp(ARGS_OK)["content"]


def test_image_cost_known_and_env_overrides(clean_env, monkeypatch, tmp_path):
    usage = {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30,
             "billing": {"list_cost": 0.0123, "tokens": {"input": 10, "output": 20}}}
    img = FakeImagePost(usage=usage)
    monkeypatch.setattr(rd, "_http_post_json", img)
    monkeypatch.setenv("LEGOGOD_IMAGE_MODEL", "test-image-model-2.5")
    monkeypatch.setenv("LEGOGOD_IMAGE_SIZE", "1536x1024")
    monkeypatch.setenv("LEGOGOD_IMAGE_QUALITY", "medium")
    chat = FakeChat([wrap_resp(ARGS_OK)])
    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    body = img.calls[0]["body"]
    assert body["model"] == "test-image-model-2.5" and body["size"] == "1536x1024" and body["quality"] == "medium"
    assert meta["model"]["image"] == "test-image-model-2.5" and meta["model"]["imageSource"] == "env:LEGOGOD_IMAGE_MODEL"
    assert meta["media"]["cost"] == 0.0123 and meta["media"]["costKnown"] is True
    assert meta["media"]["costSource"] == "usage.billing.list_cost" and meta["media"]["usage"] == usage
    assert args["ops"] == OPS_OK


# ---------------- D：解析与 2 次尝试/反馈 ----------------

def test_extract_action_args_variants():
    args, err, _ = rd._extract_action_args(wrap_resp(ARGS_OK)["content"])
    assert err is None and args == ARGS_OK
    fenced = "```json\n" + json.dumps({"ops": OPS_OK, "defaultPart": "body"}, ensure_ascii=False) + "\n```"
    args, err, _ = rd._extract_action_args(fenced)
    assert err is None and args["ops"] == OPS_OK  # 直接 args + 代码块容忍
    multi = '{"foo": 1}\n' + wrap_resp(ARGS_OK)["content"]
    args, err, _ = rd._extract_action_args(multi)
    assert err is None and args["ops"] == OPS_OK  # 前面有杂散 JSON
    args, err, _ = rd._extract_action_args(json.dumps({"action": "save_design", "args": {"layers": []}}))
    assert args is None and "非预期 action" in err
    args, err, _ = rd._extract_action_args('{"action":"save_design3","args":[]}')
    assert args is None and "args 必须是对象" in err
    args, err, note = rd._extract_action_args("", reasoning="先想想…" + wrap_resp(ARGS_OK)["content"], finish="length")
    assert err is None and args == ARGS_OK and "推理文本" in note
    args, err, _ = rd._extract_action_args("")
    assert args is None and "未找到" in err


def test_parse_failure_returns_feedback_then_second_attempt_succeeds_with_reused_image(clean_env, monkeypatch, tmp_path):
    usage = {"input_tokens": 5, "output_tokens": 9, "total_tokens": 14, "billing": {"list_cost": 0.02}}
    img = FakeImagePost(usage=usage)
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([{"content": "这不是 JSON", "finish": "stop", "requests": 1}, wrap_resp(ARGS_OK)])
    helpers, chain = make_helpers(tmp_path, chat), make_chain()

    a1, m1 = rd.build_route_d(chain, helpers, feedback="", attempt=1)
    assert isinstance(a1, dict) and list(a1) == ["__feedback__"]
    assert "无法解析" in a1["__feedback__"] and "save_design3" in a1["__feedback__"]
    assert m1["ok"] is False and m1["media"]["requestCount"] == 1 and m1["media"]["cost"] == 0.02
    assert m1["attempts"][0]["stage"] == "parse" and m1["attempts"][0]["parseOk"] is False

    a2, m2 = rd.build_route_d(chain, helpers, feedback=a1["__feedback__"], attempt=2)
    assert a2["ops"] == OPS_OK and m2["ok"] is True and m2["attempt"] == 2
    # 参考图跨尝试复用：不重复请求、不重复计费；反馈与参考图同时进入第 2 次视觉提示词
    assert len(img.calls) == 1 and len(chat.calls) == 2
    assert m2["media"]["requestCount"] == 0 and m2["media"]["reused"] is True
    assert m2["media"]["reusedFromAttempt"] == 1 and m2["media"]["cost"] is None and m2["media"]["costKnown"] is False
    assert m2["media"]["costSource"] is None and m2["media"]["usage"] is None
    assert m2["vision"]["feedbackUsed"] is True and m2["vision"]["feedbackChars"] == len(a1["__feedback__"])
    user_text = chat.calls[1]["messages"][1]["content"][0]["text"]
    assert "上一轮尝试未通过" in user_text and "无法解析" in user_text
    assert "上一轮" in chat.calls[1]["messages"][0]["content"] or "反馈" in chat.calls[1]["messages"][0]["content"]
    assert chat.calls[1]["messages"][1]["content"][1]["type"] == "image_url"
    assert (tmp_path / "media" / "route_d_meta_attempt_1.json").is_file()
    assert (tmp_path / "media" / "route_d_meta_attempt_2.json").is_file()
    assert (tmp_path / "media" / "route_d_attempt_1.txt").read_text(encoding="utf-8") == "这不是 JSON"


def test_two_parse_failures_stop_within_two_attempts_and_no_third_request(clean_env, monkeypatch, tmp_path):
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([{"content": "bad-1", "finish": "stop", "requests": 1},
                     {"content": "bad-2", "finish": "stop", "requests": 2},
                     wrap_resp(ARGS_OK)])  # 第 3 个响应不应被消费
    args, meta, results = run_entry_attempts(rd.build_route_d, make_chain(), make_helpers(tmp_path, chat))
    assert args is None and len(results) == 2
    assert len(chat.calls) == 2, "入口 2 次尝试 → 视觉请求最多 2 次"
    assert len(img.calls) == 1, "参考图仅生成 1 张"
    assert [m["attempt"] for _a, m in results] == [1, 2]
    assert all("__feedback__" in a for a, _m in results)
    assert results[1][1]["media"]["requestCount"] == 0 and results[1][1]["media"]["reused"] is True
    assert [e["requests"] for m in (results[0][1], results[1][1]) for e in m["attempts"]] == [1, 2]
    assert "无法解析" in chat.calls[1]["messages"][1]["content"][0]["text"]


def test_schema_invalid_returns_schema_feedback_with_part_ids(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    chat = FakeChat([wrap_resp({**ARGS_OK, "ops": OPS_BAD_PART}), wrap_resp(ARGS_OK)])
    helpers, chain = make_helpers(tmp_path, chat), make_chain()
    a1, m1 = rd.build_route_d(chain, helpers, feedback="", attempt=1)
    assert "__feedback__" in a1 and "结构校验" in a1["__feedback__"] and "wing" in a1["__feedback__"]
    assert "body" in a1["__feedback__"] and "wheel" in a1["__feedback__"]  # 反馈里给出可用 part id
    assert m1["attempts"][0]["parseOk"] is True and m1["attempts"][0]["schemaOk"] is False
    assert m1["attempts"][0]["stage"] == "schema"
    a2, m2 = rd.build_route_d(chain, helpers, feedback=a1["__feedback__"], attempt=2)
    assert a2["ops"] == OPS_OK and m2["ok"] is True
    assert "wing" in chat.calls[1]["messages"][1]["content"][0]["text"]


def test_gate_failing_args_are_returned_to_entry_not_preblocked(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    bad_args = {**ARGS_OK, "ops": OPS_BAD_GATE}
    chat = FakeChat([wrap_resp(bad_args), wrap_resp(ARGS_OK)])
    helpers, chain = make_helpers(tmp_path, chat), make_chain()

    # 第 1 次：Schema 合法但门禁会拒绝 → builder 不预拦截、不自行判定，交入口 accept_design3
    a1, m1 = rd.build_route_d(chain, helpers, feedback="", attempt=1)
    assert "__feedback__" not in a1 and a1["ops"] == OPS_BAD_GATE and m1["ok"] is True
    assert len(chat.calls) == 1 and len(a1["ops"]) == 2
    errs, _stage, bundle = validate_gate(a1["ops"])
    assert errs == [] and bundle["gate_errs"], "夹具应编译通过但被现有门禁拦截"
    assert not hasattr(chain, "draft") and not hasattr(chain, "model"), "builder 不得写主链或保存草稿"

    # 入口 accept_design3 拒绝后会以门禁错误作为 feedback 再调 builder，第 2 次带反馈修正
    gate_feedback = "上次造型未通过编译/门禁/部位契约，请逐条修正后输出完整 save_design3：\n- " + bundle["gate_errs"][0]
    a2, m2 = rd.build_route_d(chain, helpers, feedback=gate_feedback, attempt=2)
    assert a2["ops"] == OPS_OK and m2["ok"] is True and m2["vision"]["feedbackUsed"] is True
    assert "门禁" in chat.calls[1]["messages"][1]["content"][0]["text"]
    assert "wheel" in chat.calls[1]["messages"][1]["content"][0]["text"]
    assert len(helpers.chat_fn.calls) == 2
    assert validate_gate(a2["ops"])[2]["gate_errs"] == []


def test_defaults_fill_metadata_without_touching_ops_and_direct_args_accepted(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    direct = {"ops": OPS_OK, "name": "小车", "slug": "cart"}  # 直接 args，缺 features/defaultPart
    chat = FakeChat([{"content": "```json\n" + json.dumps(direct, ensure_ascii=False) + "\n```",
                      "finish": "stop", "requests": 1}])
    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    assert args["ops"] == OPS_OK  # 几何原样，不改写
    assert args["features"] == PLAN["features"] and args["defaultPart"] == "body"
    assert args["name"] == "小车" and args["slug"] == "cart"
    assert meta["attempts"][0]["defaultedFields"] == ["features", "defaultPart"]
    assert meta["attempts"][0]["stage"] == "ops_ready" and meta["ok"] is True


def test_reasoning_recovery_when_content_empty(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    final = wrap_resp(ARGS_OK)["content"]
    chat = FakeChat([{"content": "", "reasoning_content": "先看参考图。\n" + final, "finish": "length", "requests": 1}])
    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    assert args["ops"] == OPS_OK and meta["ok"] is True
    assert "推理文本" in meta["attempts"][0]["recovery"] and meta["vision"]["responseOk"] is True


# ---------------- D：视觉模型选择 ----------------

def test_vision_model_env_override(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    monkeypatch.setenv("LEGOGOD_VISION_MODEL", "test-vision-model")
    chat = FakeChat([wrap_resp(ARGS_OK)])
    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    assert chat.calls[0]["model"] == "test-vision-model"
    assert meta["model"]["vision"] == "test-vision-model" and meta["model"]["visionSource"] == "env:LEGOGOD_VISION_MODEL"


def test_entry_vision_chat_fn_used_when_env_model_configured(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    monkeypatch.setenv("LEGOGOD_VISION_MODEL", "test-vision-model")
    chat = FakeChat([wrap_resp(ARGS_OK)])
    vision_calls = []

    def vision_fn(messages, **kw):  # 模拟入口 RouteHelpers.vision_chat_fn：env 指定模型
        vision_calls.append({"messages": messages, **kw})
        return chat(messages, model=os.environ["LEGOGOD_VISION_MODEL"], **kw)

    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat, vision_chat_fn=vision_fn))
    assert args["ops"] == OPS_OK and meta["ok"] is True
    assert len(vision_calls) == 1 and len(chat.calls) == 1 and chat.calls[0]["model"] == "test-vision-model"
    assert vision_calls[0]["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_entry_vision_fn_requires_env_but_builder_falls_back_to_configured_model(clean_env, monkeypatch, tmp_path):
    """入口 vision_chat_fn 缺 env 会抛错；D 应改用 chat_fn + 已验证支持图片的配置模型，而非硬失败。"""
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    chat = FakeChat([wrap_resp(ARGS_OK)])
    vision_calls = []

    def vision_fn(messages, **kw):  # 与入口一致：未配置 LEGOGOD_VISION_MODEL 即抛错
        vision_calls.append(1)
        if not os.environ.get("LEGOGOD_VISION_MODEL"):
            raise RuntimeError("未配置视觉模型（LEGOGOD_VISION_MODEL）")
        return chat(messages, model=os.environ["LEGOGOD_VISION_MODEL"], **kw)

    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat, vision_chat_fn=vision_fn))
    assert args["ops"] == OPS_OK and meta["ok"] is True
    assert vision_calls == [] and len(chat.calls) == 1
    assert chat.calls[0]["model"] == "test-chat-model"
    assert meta["model"]["visionSource"] == "configured-model"


def test_dict_helpers_supported(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    chat = FakeChat([wrap_resp(ARGS_OK)])
    helpers = {"chat_fn": chat, "clock": FakeClock(), "emit": lambda *a, **k: None,
               "out_dir": str(tmp_path / "media"), "run_id": "dict", "deadline": 9000.0}
    args, meta = rd.build_route_d(make_chain(), helpers)
    assert args["ops"] == OPS_OK and meta["ok"] is True


# ---------------- D：失败标记与边界 ----------------

@pytest.mark.parametrize("status,payload,needle", [
    (403, {"error": {"message": "spending-limit"}}, "spending-limit"),
    (200, {"data": []}, "status"),
    (200, {"data": [{"b64_json": "!!!not-base64!!!"}]}, "decode"),
])
def test_image_failure_marks_media_and_skips_vision(clean_env, monkeypatch, tmp_path, status, payload, needle):
    img = FakeImagePost(status=status, payload=payload)
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([wrap_resp(ARGS_OK)])
    with pytest.raises(rd.ShapeRouteError) as ei:
        rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    exc = ei.value
    assert exc.reason == "image_failed" and exc.route == "D"
    assert chat.calls == [], "参考图失败时不得用文字需求假装图片引导"
    assert exc.meta["media"]["requestCount"] == 1 and exc.meta["media"]["ok"] is False
    assert exc.meta["media"]["status"] == status and exc.meta["attempts"] == []
    assert needle in (exc.meta["media"]["error"] or "") or needle in exc.meta["notes"]
    assert exc.meta["vision"]["usedImage"] is False
    assert (tmp_path / "media" / "route_d_meta_attempt_1.json").is_file()


def test_deadline_before_image_skips_media_and_reports_deadline(clean_env, monkeypatch, tmp_path):
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([wrap_resp(ARGS_OK)])
    helpers = make_helpers(tmp_path, chat, deadline=1050.0)  # 剩余约 50s < 预留 90+20s
    with pytest.raises(GenerationFailure) as ei:
        rd.build_route_d(make_chain(), helpers)
    exc = ei.value
    assert exc.kind == "deadline" and exc.info.get("route") == "D"
    assert img.calls == [] and chat.calls == []
    saved = json.loads((tmp_path / "media" / "route_d_meta_attempt_1.json").read_text(encoding="utf-8"))
    assert saved["media"]["requestCount"] == 0 and saved["attempts"] == [] and "截止" in saved["notes"]


def test_plan_missing_fails_fast(clean_env, monkeypatch, tmp_path):
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    with pytest.raises(rd.ShapeRouteError) as ei:
        rd.build_route_d(make_chain(plan=None), make_helpers(tmp_path, FakeChat([])))
    assert ei.value.reason == "plan_missing" and img.calls == []
    assert (tmp_path / "media" / "route_d_meta_attempt_1.json").is_file()


def test_llm_deadline_during_vision_reports_deadline_without_retry(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    chat = FakeChat([llm.LLMDeadline("模型调用截止已到")])
    with pytest.raises(GenerationFailure) as ei:
        rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    assert ei.value.kind == "deadline" and ei.value.info.get("attempt") == 1
    assert len(chat.calls) == 1, "截止后不重试"
    saved = json.loads((tmp_path / "media" / "route_d_meta_attempt_1.json").read_text(encoding="utf-8"))
    assert saved["attempts"][0]["stage"] == "deadline" and "LLMDeadline" in saved["attempts"][0]["errors"][0]


def test_llm_cancelled_during_vision_propagates_cancel(clean_env, monkeypatch, tmp_path):
    monkeypatch.setattr(rd, "_http_post_json", FakeImagePost())
    chat = FakeChat([llm.LLMCancelled()])
    with pytest.raises(CancelledError):
        rd.build_route_d(make_chain(), make_helpers(tmp_path, chat))
    saved = json.loads((tmp_path / "media" / "route_d_meta_attempt_1.json").read_text(encoding="utf-8"))
    assert saved["attempts"][0]["stage"] == "cancelled"


def test_vision_request_error_returns_feedback_and_retry_reuses_image(clean_env, monkeypatch, tmp_path):
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([RuntimeError("connection reset"), wrap_resp(ARGS_OK)])
    helpers, chain = make_helpers(tmp_path, chat), make_chain()
    a1, m1 = rd.build_route_d(chain, helpers, feedback="", attempt=1)
    assert "__feedback__" in a1 and "模型请求失败" in a1["__feedback__"]
    assert "connection reset" in a1["__feedback__"] and m1["ok"] is False
    assert m1["attempts"][0]["stage"] == "request" and m1["attempts"][0]["errors"]
    a2, m2 = rd.build_route_d(chain, helpers, feedback=a1["__feedback__"], attempt=2)
    assert a2["ops"] == OPS_OK and m2["ok"] is True
    assert len(img.calls) == 1 and len(chat.calls) == 2
    assert m2["media"]["reused"] is True and m2["media"]["requestCount"] == 0


def test_attempt1_never_reuses_stale_reference_image(clean_env, monkeypatch, tmp_path):
    """新 run 的第 1 次尝试不得复用目录里遗留参考图（只有 attempt>1 才复用本轮产物）。"""
    out = tmp_path / "media"
    out.mkdir(parents=True)
    (out / "route_d_reference.png").write_bytes(TINY_PNG)
    (out / "route_d_media_meta.json").write_text(json.dumps({"model": "stale-model", "cost": 9.9, "costKnown": True}), encoding="utf-8")
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([wrap_resp(ARGS_OK)])
    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat), feedback="", attempt=1)
    assert args["ops"] == OPS_OK and len(img.calls) == 1
    assert meta["media"]["requestCount"] == 1 and meta["media"]["reused"] is False
    assert meta["media"]["model"] == "test-image-model" and meta["media"]["cost"] is None


def test_attempt2_reuses_existing_reference_even_without_media_meta(clean_env, monkeypatch, tmp_path):
    out = tmp_path / "media"
    out.mkdir(parents=True)
    (out / "route_d_reference.png").write_bytes(TINY_PNG)
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([wrap_resp(ARGS_OK)])
    args, meta = rd.build_route_d(make_chain(), make_helpers(tmp_path, chat), feedback="上一轮门禁未过", attempt=2)
    assert args["ops"] == OPS_OK and img.calls == []
    assert meta["media"]["reused"] is True and meta["media"]["requestCount"] == 0
    assert meta["media"]["imageSize"] == [1, 1] and meta["media"]["imageBytes"] == len(TINY_PNG)
    assert meta["media"]["cost"] is None and meta["media"]["costKnown"] is False


# ---------------- E：未验证 ----------------

def test_route_e_is_unverified_with_evidence_and_no_side_effects(clean_env, monkeypatch, tmp_path):
    img = FakeImagePost()
    monkeypatch.setattr(rd, "_http_post_json", img)
    chat = FakeChat([])
    helpers = make_helpers(tmp_path, chat)
    with pytest.raises(rd.ShapeRouteError) as ei:
        rd.build_route_e(make_chain(), helpers, feedback="", attempt=1)
    exc = ei.value
    assert exc.route == "E" and exc.reason == "mesh_service_unavailable"
    meta = exc.meta
    assert meta["status"] == "unverified" and meta["verified"] is False and meta["ok"] is False
    assert meta["media"]["requestCount"] == 0 and meta["media"]["cost"] is None and meta["media"]["costKnown"] is False
    assert meta["evidence"]["endpointHits"] == 0
    assert "未验证" in meta["notes"]
    assert img.calls == [] and chat.calls == []
    assert (tmp_path / "media" / "route_e_meta.json").is_file()


# ---------------- 体素化底座（未来 Mesh 接入用，不作为 E 路线结果） ----------------

CUBE_V = [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1), (0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)]
CUBE_F = [(0, 1, 2), (0, 2, 3), (4, 6, 5), (4, 7, 6), (0, 4, 5), (0, 5, 1),
          (1, 5, 6), (1, 6, 2), (2, 6, 7), (2, 7, 3), (3, 7, 4), (3, 4, 0)]


def test_voxelize_closed_cube_fills_interior():
    r = voxelize_mesh(CUBE_V, CUBE_F, 8, 8, 8)
    assert r["scale"] == 7.0
    assert len(r["cells"]) == 512, "8×8×8 实心立方体应填满"
    assert r["surfaceCells"] == 296 and r["filledCells"] == 216
    assert all(0 <= x < 8 and 0 <= y < 8 and 0 <= z < 8 for x, y, z in r["cells"])


def test_voxelize_open_sheet_not_filled():
    sheet_v = [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)]
    sheet_f = [(0, 1, 2), (0, 2, 3)]
    r = voxelize_mesh(sheet_v, sheet_f, 8, 8, 8)
    assert len(r["cells"]) == 64 and r["surfaceCells"] == 64 and r["filledCells"] == 0
    assert len({y for _x, y, _z in r["cells"]}) == 1, "零厚度轴应落在网格中轴同一层"


def test_fit_mesh_preserves_aspect_and_centers():
    fitted, scale = fit_mesh_vertices([(0, 0, 0), (2, 1, 1)], 10, 6, 4)
    assert scale == 3.0  # min(9/2, 3/1, 5/1)
    xs, ys, zs = zip(*fitted)
    assert (round(max(xs) - min(xs), 3), round(max(ys) - min(ys), 3), round(max(zs) - min(zs), 3)) == (6.0, 3.0, 3.0)
    assert round((max(xs) + min(xs)) / 2, 3) == 4.5
    assert round((max(ys) + min(ys)) / 2, 3) == 1.5
    assert round((max(zs) + min(zs)) / 2, 3) == 2.5


@pytest.mark.parametrize("vertices,faces,grid,needle", [
    ([], [], (8, 8, 8), "vertices 为空"),
    ([(1, 1, 1), (1, 1, 1)], [(0, 1, 0)], (8, 8, 8), "退化"),
    ([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], (8, 8, 8), "faces 为空"),
    ([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 5)], (8, 8, 8), "越界"),
    ([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2, 3)], (8, 8, 8), "三个顶点下标"),
    ([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [(0, 1, 2)], (1, 8, 8), "至少为 2"),
])
def test_voxelize_rejects_invalid_inputs(vertices, faces, grid, needle):
    with pytest.raises(ValueError) as ei:
        voxelize_mesh(vertices, faces, grid[0], grid[1], grid[2])
    assert needle in str(ei.value)


def test_voxelize_sample_cap():
    with pytest.raises(ValueError) as ei:
        voxelize_mesh(CUBE_V, CUBE_F, 8, 8, 8, max_samples=10)
    assert "采样点超过上限" in str(ei.value)
