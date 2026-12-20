# -*- coding: utf-8 -*-
"""Anthropic 协议适配层的回归测试。

只验机制，不调用真实模型（HTTP 层全部打桩）：
- 协议判定：显式配置优先，其次按 base_url 特征识别，识别不出保持 OpenAI；
- 请求体映射：system 提升为顶层字段、max_tokens 必填、thinking 预算换算；
- 推理预算：low → 小预算；不限推理 → 大预算（**不得映射成 disabled**——
  实测该模型拒绝 thinking.type=disabled，返回 400 requires adaptive thinking）；
- 响应解析：正文/推理分块拼接、stop_reason 归一化、usage 字段归一化；
- 流式事件：text_delta / thinking_delta / message_delta 各自归位；
- OpenAI 兼容路径**完全不受影响**（原路径的请求体与解析保持原样）。
"""
import io
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from legogod import llm, llm_anthropic  # noqa: E402


class ProtocolSelectTest(unittest.TestCase):
    def test_explicit_wins_over_detection(self):
        self.assertEqual(
            llm_anthropic.protocol_of("https://agent.minimaxi.com/x", "openai"),
            llm_anthropic.PROTO_OPENAI)
        self.assertEqual(
            llm_anthropic.protocol_of("https://api.example.com/v1", "anthropic"),
            llm_anthropic.PROTO_ANTHROPIC)

    def test_detects_anthropic_endpoint(self):
        self.assertEqual(
            llm_anthropic.protocol_of("https://agent.minimaxi.com/mavis/api/v1/llm/v1"),
            llm_anthropic.PROTO_ANTHROPIC)
        self.assertEqual(
            llm_anthropic.protocol_of("https://x.example.com/mavis/api/v1/llm/v1"),
            llm_anthropic.PROTO_ANTHROPIC)

    def test_unknown_endpoint_stays_openai(self):
        """识别不出来必须保持既有默认行为，不得擅自改变现有用户的调用路径。"""
        self.assertEqual(
            llm_anthropic.protocol_of("https://api.earnrmb.online/v1"),
            llm_anthropic.PROTO_OPENAI)
        self.assertEqual(llm_anthropic.protocol_of(""), llm_anthropic.PROTO_OPENAI)

    def test_garbage_explicit_value_falls_back_to_detection(self):
        self.assertEqual(
            llm_anthropic.protocol_of("https://agent.minimaxi.com/v1", "bogus"),
            llm_anthropic.PROTO_ANTHROPIC)


class ThinkingBudgetTest(unittest.TestCase):
    def test_low_uses_small_budget(self):
        self.assertEqual(llm_anthropic.thinking_budget("low", 65536),
                         llm_anthropic.THINKING_BUDGET_DEFAULT)

    def test_no_effort_means_high_budget_not_disabled(self):
        """不限推理不得映射成 disabled（服务端会 400），必须给大预算。"""
        budget = llm_anthropic.thinking_budget(None, 65536)
        self.assertGreater(budget, llm_anthropic.THINKING_BUDGET_DEFAULT)
        self.assertLess(budget, 65536)

    def test_budget_respects_server_minimum(self):
        """budget_tokens 必须 ≥1024，否则服务端拒绝（400 invalid params）。"""
        self.assertGreaterEqual(llm_anthropic.thinking_budget("low", 2048), 1024)

    def test_budget_override_is_clamped_to_server_minimum(self):
        """环境变量可覆盖低预算，但覆盖值低于服务端下限时必须被钳住。"""
        old = os.environ.get(llm_anthropic.ENV_THINKING_BUDGET)
        os.environ[llm_anthropic.ENV_THINKING_BUDGET] = "500"
        try:
            self.assertEqual(llm_anthropic.thinking_budget("low", 65536), 1024)
        finally:
            if old is None:
                os.environ.pop(llm_anthropic.ENV_THINKING_BUDGET, None)
            else:
                os.environ[llm_anthropic.ENV_THINKING_BUDGET] = old

    def test_budget_override_above_minimum_is_used(self):
        old = os.environ.get(llm_anthropic.ENV_THINKING_BUDGET)
        os.environ[llm_anthropic.ENV_THINKING_BUDGET] = "4096"
        try:
            self.assertEqual(llm_anthropic.thinking_budget("low", 65536), 4096)
        finally:
            if old is None:
                os.environ.pop(llm_anthropic.ENV_THINKING_BUDGET, None)
            else:
                os.environ[llm_anthropic.ENV_THINKING_BUDGET] = old

    def test_budget_leaves_room_for_content(self):
        """预算不得吃满 max_tokens：否则正文为 0（实测 stop_reason=max_tokens）。"""
        budget = llm_anthropic.thinking_budget("low", 1200)
        self.assertLess(budget, 1200)

    def test_budget_never_exceeds_max_tokens(self):
        """max_tokens 很小也要给正文留出空间：预算必须小于实际发送的 max_tokens。"""
        eff = llm_anthropic.effective_max_tokens(1024)
        self.assertGreaterEqual(eff, llm_anthropic.MAX_TOKENS_FLOOR)
        self.assertLess(llm_anthropic.thinking_budget(None, 1024), eff)

    def test_small_max_tokens_is_raised_to_floor(self):
        """max_tokens 低于下限时要抬高（压缩预算会低于服务端下限而被拒）。"""
        self.assertGreaterEqual(llm_anthropic.effective_max_tokens(10),
                                llm_anthropic.MAX_TOKENS_FLOOR)
        self.assertEqual(llm_anthropic.effective_max_tokens(65536), 65536)

    def test_build_request_raises_max_tokens_to_floor(self):
        out = llm_anthropic.build_request(
            {"model": "M1", "max_tokens": 1024, "messages": []},
            llm_anthropic.PROTO_ANTHROPIC)
        self.assertGreaterEqual(out["max_tokens"], llm_anthropic.MAX_TOKENS_FLOOR)
        self.assertLess(out["thinking"]["budget_tokens"], out["max_tokens"])


class BuildRequestTest(unittest.TestCase):
    def test_system_promoted_to_top_level(self):
        body = {"model": "m", "max_tokens": 1024, "messages": [
            {"role": "system", "content": "你是积木生成器"},
            {"role": "user", "content": "造一座塔"}]}
        out = llm_anthropic.build_request(body, llm_anthropic.PROTO_ANTHROPIC)
        self.assertEqual(out.get("system"), "你是积木生成器")
        self.assertEqual([m["role"] for m in out["messages"]], ["user"])

    def test_max_tokens_present_and_model_kept(self):
        out = llm_anthropic.build_request(
            {"model": "M1", "max_tokens": 2048, "messages": []},
            llm_anthropic.PROTO_ANTHROPIC)
        self.assertEqual(out["model"], "M1")
        self.assertEqual(out["max_tokens"], 2048)

    def test_thinking_enabled_with_budget(self):
        out = llm_anthropic.build_request(
            {"model": "M1", "max_tokens": 4096, "messages": [],
             "reasoning_effort": "low"},
            llm_anthropic.PROTO_ANTHROPIC)
        self.assertEqual(out["thinking"]["type"], "enabled")
        self.assertGreaterEqual(out["thinking"]["budget_tokens"], 1024)
        self.assertLess(out["thinking"]["budget_tokens"], 4096)

    def test_openai_body_unchanged(self):
        """OpenAI 路径的请求体必须原样保留（含 reasoning_effort）。"""
        body = {"model": "m", "max_tokens": 100, "messages": [
            {"role": "system", "content": "s"}], "reasoning_effort": "low"}
        out = llm_anthropic.build_request(body, llm_anthropic.PROTO_OPENAI)
        self.assertEqual(out, body)
        self.assertNotIn("thinking", out)
        self.assertNotIn("system", out)


class HeaderEndpointTest(unittest.TestCase):
    def test_anthropic_headers(self):
        h = llm_anthropic.headers_for(llm_anthropic.PROTO_ANTHROPIC, "K")
        self.assertEqual(h["Authorization"], "Bearer K")
        self.assertEqual(h["anthropic-version"], "2023-06-01")

    def test_openai_headers_have_no_anthropic_version(self):
        h = llm_anthropic.headers_for(llm_anthropic.PROTO_OPENAI, "K")
        self.assertNotIn("anthropic-version", h)
        self.assertEqual(h["Authorization"], "Bearer K")

    def test_endpoints(self):
        self.assertTrue(llm_anthropic.endpoint_for("https://x/v1", "anthropic").endswith("/messages"))
        self.assertTrue(llm_anthropic.endpoint_for("https://x/v1", "openai").endswith("/chat/completions"))

    def test_accept_header_differs_by_stream(self):
        """Accept 必须按请求形态区分。

        非流式路径（阶段最后一个请求槽位会关掉两个回调）走普通请求，
        Accept 若给成 text/event-stream，服务端会按 SSE 返回，
        调用方 `json.loads(r.read())` 就会解析失败。
        """
        block = llm_anthropic.headers_for(llm_anthropic.PROTO_ANTHROPIC, "K", stream=False)
        stream = llm_anthropic.headers_for(llm_anthropic.PROTO_ANTHROPIC, "K", stream=True)
        self.assertEqual(block["Accept"], "application/json")
        self.assertEqual(stream["Accept"], "text/event-stream")


class ParseBlockTest(unittest.TestCase):
    def test_splits_text_and_thinking(self):
        data = {"content": [
            {"type": "thinking", "thinking": "先想一下"},
            {"type": "text", "text": "最终答案"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 10, "output_tokens": 20,
                      "cache_read_input_tokens": 5,
                      "output_tokens_details": {"thinking_tokens": 8}}}
        content, reasoning, finish, usage = llm_anthropic.parse_block(data)
        self.assertEqual(content, "最终答案")
        self.assertEqual(reasoning, "先想一下")
        self.assertEqual(finish, "stop")
        self.assertEqual(usage["prompt_tokens"], 10)
        self.assertEqual(usage["completion_tokens"], 20)
        self.assertEqual(usage["total_tokens"], 30)
        self.assertEqual(usage["prompt_tokens_details"]["cached_tokens"], 5)
        self.assertEqual(usage["completion_tokens_details"]["reasoning_tokens"], 8)

    def test_stop_reason_max_tokens_becomes_length(self):
        _, _, finish, _ = llm_anthropic.parse_block(
            {"content": [{"type": "text", "text": "x"}], "stop_reason": "max_tokens"})
        self.assertEqual(finish, "length")

    def test_empty_content_is_safe(self):
        content, reasoning, finish, usage = llm_anthropic.parse_block({})
        self.assertEqual(content, "")
        self.assertEqual(reasoning, "")
        self.assertIsNone(finish)
        self.assertEqual(usage, {})


class ParseStreamEventTest(unittest.TestCase):
    def test_text_delta(self):
        c, r, f, u = llm_anthropic.parse_stream_event(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "abc"}})
        self.assertEqual(c, "abc")
        self.assertEqual(r, "")
        self.assertIsNone(f)

    def test_thinking_delta(self):
        c, r, _, _ = llm_anthropic.parse_stream_event(
            {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "想"}})
        self.assertEqual(r, "想")
        self.assertEqual(c, "")

    def test_message_delta_gives_finish_and_usage(self):
        _, _, f, u = llm_anthropic.parse_stream_event(
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
             "usage": {"input_tokens": 3, "output_tokens": 4}})
        self.assertEqual(f, "stop")
        self.assertEqual(u["input_tokens"], 3)

    def test_message_start_usage(self):
        _, _, _, u = llm_anthropic.parse_stream_event(
            {"type": "message_start", "message": {"usage": {"input_tokens": 7}}})
        self.assertEqual(u["input_tokens"], 7)


class LlmIntegrationTest(unittest.TestCase):
    """llm.chat 在两种协议下的对外契约必须一致。"""

    def setUp(self):
        llm._CONFIG = None
        self._env = dict(os.environ)
        for k in ("LEGOGOD_BASE_URL", "LEGOGOD_API_KEY", "LEGOGOD_MODEL",
                  "LEGOGOD_ALLOWED_MODELS", llm_anthropic.ENV_PROTOCOL):
            os.environ.pop(k, None)
        # llm._load_env() 会用 .env 里的值回填环境变量（os.environ.setdefault），
        # 这里显式钉住允许清单，避免 .env 的清单影响断言。
        os.environ["LEGOGOD_ALLOWED_MODELS"] = "M1"

    def tearDown(self):
        llm._CONFIG = None
        os.environ.clear()
        os.environ.update(self._env)

    def _cfg(self, protocol=None):
        llm._CONFIG = {"base_url": "https://agent.minimaxi.com/mavis/api/v1/llm/v1",
                        "api_key": "K", "model": "M1", "protocol": protocol}

    def test_chat_anthropic_block(self):
        self._cfg(llm_anthropic.PROTO_ANTHROPIC)
        payload = {"content": [{"type": "text", "text": "hi"}],
                   "stop_reason": "end_turn",
                   "usage": {"input_tokens": 1, "output_tokens": 2}}
        with mock.patch.object(llm, "_request") as req:
            req.return_value = mock.MagicMock()
            req.return_value.__enter__.return_value.read.return_value = json.dumps(payload).encode()
            res = llm.chat([{"role": "user", "content": "x"}], verbose=False)
        self.assertEqual(res["content"], "hi")
        self.assertEqual(res["finish"], "stop")
        self.assertEqual(res["requests"], 1)

    def test_chat_openai_block_unchanged(self):
        self._cfg(llm_anthropic.PROTO_OPENAI)
        payload = {"choices": [{"message": {"content": "hi", "reasoning_content": "r"},
                                "finish_reason": "stop"}],
                   "usage": {"prompt_tokens": 1, "completion_tokens": 2}}
        with mock.patch.object(llm, "_request") as req:
            req.return_value = mock.MagicMock()
            req.return_value.__enter__.return_value.read.return_value = json.dumps(payload).encode()
            res = llm.chat([{"role": "user", "content": "x"}], verbose=False)
        self.assertEqual(res["content"], "hi")
        self.assertEqual(res["reasoning_content"], "r")
        self.assertEqual(res["finish"], "stop")

    def test_request_uses_messages_endpoint_for_anthropic(self):
        self._cfg(llm_anthropic.PROTO_ANTHROPIC)
        captured = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"content": [{"type": "text", "text": "ok"}]}).encode()

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.headers)
            captured["body"] = json.loads(req.data.decode())
            return _Resp()

        with mock.patch.object(llm.urllib.request, "urlopen", side_effect=fake_urlopen):
            llm.chat([{"role": "system", "content": "sys"},
                      {"role": "user", "content": "u"}], verbose=False)
        self.assertTrue(captured["url"].endswith("/messages"))
        self.assertEqual(captured["body"].get("system"), "sys")
        self.assertIn("anthropic-version", {k.lower() for k in captured["headers"]})

    def test_model_allowlist_still_blocks_before_request(self):
        self._cfg(llm_anthropic.PROTO_ANTHROPIC)
        os.environ["LEGOGOD_ALLOWED_MODELS"] = "other-model"
        with mock.patch.object(llm.urllib.request, "urlopen") as up:
            with self.assertRaises(RuntimeError):
                llm.chat([{"role": "user", "content": "x"}], verbose=False)
        up.assert_not_called()

    def test_request_uses_correct_accept_for_block_path(self):
        """走真实 _request() 时，非流式请求的 Accept 必须是 application/json。

        非流式路径（阶段最后一个请求槽位会关掉两个回调）若把 Accept 写成
        text/event-stream，服务端会按 SSE 返回，调用方 json.loads 会失败。
        """
        self._cfg(llm_anthropic.PROTO_ANTHROPIC)
        captured = {}

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"content": [{"type": "text", "text": "ok"}]}).encode()

        def fake_urlopen(req, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
            return _Resp()

        with mock.patch.object(llm.urllib.request, "urlopen", side_effect=fake_urlopen):
            llm.chat([{"role": "user", "content": "u"}], verbose=False)
        self.assertEqual(captured["headers"].get("accept"), "application/json")


class LazyCredentialTest(unittest.TestCase):
    """短效凭据：每次请求前重读文件，避免长跑批中途 401 被误记成产品缺陷。"""

    def setUp(self):
        llm._CONFIG = None
        self._env = dict(os.environ)
        for k in ("LEGOGOD_BASE_URL", "LEGOGOD_API_KEY", "LEGOGOD_MODEL",
                  "LEGOGOD_ALLOWED_MODELS", llm_anthropic.ENV_PROTOCOL,
                  llm.ENV_API_KEY_FILE):
            os.environ.pop(k, None)
        os.environ["LEGOGOD_ALLOWED_MODELS"] = "M1"
        import tempfile
        self.tmp = tempfile.mkdtemp(prefix="legogod-cred-")
        self.keyfile = os.path.join(self.tmp, "token.txt")

    def tearDown(self):
        llm._CONFIG = None
        os.environ.clear()
        os.environ.update(self._env)
        try:
            os.remove(self.keyfile)
        except OSError:
            pass
        try:
            os.rmdir(self.tmp)
        except OSError:
            pass

    def _write(self, value):
        with io.open(self.keyfile, "w", encoding="utf-8") as fh:
            fh.write(value)

    def test_reads_key_from_file(self):
        self._write("FILE-KEY")
        os.environ[llm.ENV_API_KEY_FILE] = self.keyfile
        self.assertEqual(llm.api_key(), "FILE-KEY")

    def test_file_is_reread_on_each_call(self):
        """文件内容变了，后续调用必须读到新值（这是长跑批不中途 401 的关键）。"""
        self._write("KEY-1")
        os.environ[llm.ENV_API_KEY_FILE] = self.keyfile
        self.assertEqual(llm.api_key(), "KEY-1")
        self._write("KEY-2")
        self.assertEqual(llm.api_key(), "KEY-2")

    def test_falls_back_to_env_when_file_missing(self):
        os.environ["LEGOGOD_API_KEY"] = "ENV-KEY"
        os.environ[llm.ENV_API_KEY_FILE] = os.path.join(self.tmp, "nope.txt")
        self.assertEqual(llm.api_key(), "ENV-KEY")

    def test_request_uses_current_file_content(self):
        """真实请求路径也要用**当次**读到的凭据，而不是启动时的快照。"""
        self._write("KEY-A")
        os.environ[llm.ENV_API_KEY_FILE] = self.keyfile
        llm._CONFIG = {"base_url": "https://agent.minimaxi.com/mavis/api/v1/llm/v1",
                        "api_key": "STALE", "model": "M1",
                        "protocol": llm_anthropic.PROTO_ANTHROPIC}
        seen = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"content": [{"type": "text", "text": "ok"}]}).encode()

        def fake_urlopen(req, timeout=None):
            seen.append(req.headers.get("Authorization"))
            return _Resp()

        self._write("KEY-B")
        with mock.patch.object(llm.urllib.request, "urlopen", side_effect=fake_urlopen):
            llm.chat([{"role": "user", "content": "u"}], verbose=False)
        self.assertEqual(seen, ["Bearer KEY-B"])


if __name__ == "__main__":
    unittest.main()
