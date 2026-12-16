# -*- coding: utf-8 -*-
"""实验观测层测试：LLM 用量/费用/采样参数的真实采集与汇总（不调用真实模型）。"""
import json
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from legogod import llm, run_observability as obs  # noqa: E402

SAMPLE_CALL = {
    "model": "test-model", "temperature": 0.2, "maxTokens": 65536,
    "reasoningEffort": "low", "elapsedS": 12.5, "outcome": "ok", "finish": "stop",
    "requests": 1,
    "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200,
              "prompt_tokens_details": {"cached_tokens": 40},
              "completion_tokens_details": {"reasoning_tokens": 50},
              "billing": {"list_cost": 0.0012}},
}


class UsageSummaryTest(unittest.TestCase):
    """summarize_usage / summarize_sampling 的口径与缺失处理。"""

    def test_totals_and_cost(self):
        calls = [SAMPLE_CALL, {**SAMPLE_CALL, "requests": 2,
                               "usage": {"prompt_tokens": 500, "completion_tokens": 100,
                                         "total_tokens": 600,
                                         "billing": {"list_cost": 0.0008}}}]
        u = obs.summarize_usage(calls)
        self.assertTrue(u["known"])
        self.assertEqual(u["requests"], 3)
        self.assertEqual(u["promptTokens"], 1500)
        self.assertEqual(u["completionTokens"], 300)
        self.assertEqual(u["reasoningTokens"], 50)
        self.assertEqual(u["cachedTokens"], 40)
        self.assertEqual(u["totalTokens"], 1800)
        self.assertTrue(u["costKnown"])
        self.assertAlmostEqual(u["listCost"], 0.002)
        self.assertEqual(u["costSource"], "usage.billing.list_cost")

    def test_missing_usage_is_unknown_not_zero_cost(self):
        calls = [{k: v for k, v in SAMPLE_CALL.items() if k != "usage"}]
        u = obs.summarize_usage(calls)
        self.assertFalse(u["known"])
        self.assertFalse(u["costKnown"])
        self.assertIsNone(u["listCost"], "无 usage 时费用必须标未知，不得按 0")
        self.assertEqual(u["requests"], 1)

    def test_error_call_counts_request_but_no_usage(self):
        calls = [{"outcome": "error", "errorType": "URLError", "model": "m"}]
        u = obs.summarize_usage(calls)
        self.assertEqual(u["requests"], 0)
        self.assertFalse(u["known"])

    def test_sampling_dedup(self):
        calls = [SAMPLE_CALL, dict(SAMPLE_CALL), {**SAMPLE_CALL, "reasoningEffort": None,
                                                  "temperature": 0.7}]
        s = obs.summarize_sampling(calls)
        self.assertEqual(s["models"], ["test-model"])
        self.assertEqual(len(s["combinations"]), 2)


class LlmTrackingTest(unittest.TestCase):
    """llm.chat 在 usage_reset 后逐次记录；未启用时不记录。"""

    def _block_response(self, usage=True):
        class _Resp:
            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *a):
                return False

            def read(self_inner):
                data = {"choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}
                if usage:
                    data["usage"] = {"prompt_tokens": 34, "completion_tokens": 3,
                                     "total_tokens": 37,
                                     "billing": {"list_cost": 6.9e-06}}
                return json.dumps(data).encode()

        return _Resp()

    def test_block_call_recorded_with_usage_and_sampling(self):
        llm.usage_reset()
        with mock.patch.object(llm, "_request", return_value=self._block_response()):
            llm.chat([{"role": "user", "content": "hi"}], max_tokens=99,
                     temperature=0, verbose=False, model="m-test")
        snap = llm.usage_snapshot()
        self.assertEqual(len(snap), 1)
        call = snap[0]
        self.assertEqual(call["model"], "m-test")
        self.assertEqual(call["maxTokens"], 99)
        self.assertEqual(call["temperature"], 0)
        self.assertEqual(call["outcome"], "ok")
        self.assertEqual(call["usage"]["total_tokens"], 37)
        u = obs.summarize_usage(snap)
        self.assertTrue(u["costKnown"])
        self.assertAlmostEqual(u["listCost"], 6.9e-06)

    def test_stream_call_captures_usage_from_final_chunk(self):
        lines = [
            ("data: " + json.dumps({"choices": [{"delta": {"content": "OK"}}]}) + "\n").encode(),
            ("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": 10, "completion_tokens": 2,
                                              "total_tokens": 12,
                                              "billing": {"list_cost": 1e-05}}}) + "\n").encode(),
            b"data: [DONE]\n",
        ]

        class _Resp:
            def __enter__(self_inner):
                return iter(lines)

            def __exit__(self_inner, *a):
                return False

        llm.usage_reset()
        with mock.patch.object(llm, "_request", return_value=_Resp()), \
                mock.patch.object(llm, "REASONING_MIN_INTERVAL", 0):
            out = llm.chat([{"role": "user", "content": "hi"}], max_tokens=99,
                           temperature=0.2, verbose=False, model="m-test",
                           on_progress=lambda t, e: None)
        self.assertEqual(out["content"], "OK")
        snap = llm.usage_snapshot()
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap[0]["usage"]["total_tokens"], 12)
        self.assertTrue(obs.summarize_usage(snap)["costKnown"])

    def test_not_tracking_without_reset(self):
        llm._CALLS.log = None  # 模拟未启用观测
        with mock.patch.object(llm, "_request", return_value=self._block_response()):
            llm.chat([{"role": "user", "content": "hi"}], verbose=False, model="m-test")
        self.assertEqual(llm.usage_snapshot(), [])

    def test_error_call_recorded_then_reraised(self):
        llm.usage_reset()
        with mock.patch.object(llm, "_request", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                llm.chat([{"role": "user", "content": "hi"}], verbose=False, model="m-test")
        snap = llm.usage_snapshot()
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap[0]["outcome"], "error")
        self.assertEqual(snap[0]["errorType"], "RuntimeError")


class ObservabilityFieldsTest(unittest.TestCase):
    """run 记录附加字段：实验关闭不写；开启时含路线/用量/采样/逐次调用。"""

    def _chain(self, route="A", meta=None):
        c = types.SimpleNamespace(shape_route=route)
        if meta is not None:
            c.route_experiment = meta
        return c

    def test_experiment_off_route_a_returns_empty(self):
        env = {k: v for k, v in os.environ.items() if k != "LEGOGOD_SHAPE_EXPERIMENT"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(obs.observability_fields(self._chain("A")), {})

    def test_experiment_on_includes_default_A_meta(self):
        with mock.patch.dict(os.environ, {"LEGOGOD_SHAPE_EXPERIMENT": "1"}, clear=False), \
                mock.patch.object(llm, "usage_snapshot", return_value=[SAMPLE_CALL]):
            fields = obs.observability_fields(self._chain("A"))
        self.assertEqual(fields["shapeRoute"], "A")
        self.assertTrue(fields["experiment"])
        self.assertEqual(fields["routeExperiment"]["route"], "A")
        self.assertEqual(fields["llmCalls"], [SAMPLE_CALL])
        self.assertTrue(fields["usage"]["costKnown"])
        self.assertEqual(fields["sampling"]["models"], ["test-model"])

    def test_route_meta_merge(self):
        c = self._chain("B", {"route": "B", "designMode": "parametric_operator_dsl"})
        with mock.patch.dict(os.environ, {"LEGOGOD_SHAPE_EXPERIMENT": "1"}, clear=False), \
                mock.patch.object(llm, "usage_snapshot", return_value=[]):
            fields = obs.observability_fields(c)
        self.assertEqual(fields["shapeRoute"], "B")
        self.assertEqual(fields["routeExperiment"]["designMode"], "parametric_operator_dsl")
        self.assertFalse(fields["usage"]["known"])

    def test_record_route_meta_merges_without_dropping_fields(self):
        c = self._chain("C", {"route": "C", "attempts": []})
        obs.record_route_meta(c, {"outcome": "accepted", "attempts": [{"attempt": 1}]})
        self.assertEqual(c.route_experiment["route"], "C")
        self.assertEqual(c.route_experiment["outcome"], "accepted")
        self.assertEqual(len(c.route_experiment["attempts"]), 1)


class ExperimentEnvTest(unittest.TestCase):
    """路线解析与环境开关边界。"""

    def test_resolve_route_case_and_invalid(self):
        self.assertEqual(obs.resolve_route(" b "), "B")
        self.assertIsNone(obs.resolve_route(""))
        with self.assertRaises(ValueError):
            obs.resolve_route("Z")

    def test_default_route_requires_experiment(self):
        env = {k: v for k, v in os.environ.items() if k not in
               ("LEGOGOD_SHAPE_EXPERIMENT", "LEGOGOD_SHAPE_ROUTE")}
        env["LEGOGOD_SHAPE_ROUTE"] = "C"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(obs.default_route(), "A", "实验关闭时默认路线必须为 A")
        env["LEGOGOD_SHAPE_EXPERIMENT"] = "1"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(obs.default_route(), "C")
        env["LEGOGOD_SHAPE_ROUTE"] = "bad"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(obs.default_route(), "A", "非法默认值回退 A")


if __name__ == "__main__":
    unittest.main()
