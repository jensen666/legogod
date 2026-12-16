# -*- coding: utf-8 -*-
"""实验入口 HTTP/任务层测试：请求头路线、默认关闭兼容、非法路线 400、重试继承路线。

不调用真实模型：ApiFixture 注入立即成功的 runner。
"""
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "test"))

from _helpers import ApiFixture  # noqa: E402

EXP_ENV = {"LEGOGOD_SHAPE_EXPERIMENT": "1"}
ROUTE_HEADER = "X-Legogod-Shape-Route"


def _env_without_experiment(extra=None):
    env = {k: v for k, v in os.environ.items()
           if k not in ("LEGOGOD_SHAPE_EXPERIMENT", "LEGOGOD_SHAPE_ROUTE")}
    env.update(extra or {})
    return env


class ShapeExperimentApiTest(unittest.TestCase):
    def setUp(self):
        self.fx = ApiFixture().start()
        self.addCleanup(self.fx.stop)

    def _capture_runner(self):
        captured = []

        def fake_run(desc, **kw):
            captured.append({"desc": desc, **kw})
            return {"ok": True, "outcome": "fast_success", "name": desc}

        self.fx.set_runner(fake_run)
        return captured, fake_run

    def _wait_done(self, job_id):
        return self.fx.wait_status(job_id, ("done", "error"))

    def test_experiment_off_ignores_header_and_response_unchanged(self):
        captured, _ = self._capture_runner()
        with mock.patch.dict(os.environ, _env_without_experiment(), clear=True):
            code, body, _ = self.fx.post_json(
                "/api/build", {"desc": "一座小塔", "mode": "fast"},
                headers={ROUTE_HEADER: "B"})
        self.assertEqual(code, 200, body)
        self.assertEqual(body.get("mode"), "fast")
        self.assertNotIn("shapeRoute", body, "实验关闭时响应不得新增 shapeRoute")
        job = self._wait_done(body["id"])
        self.assertNotIn("shapeRoute", job, "实验关闭时任务详情不得新增 shapeRoute")
        self.assertNotIn("shape_route", captured[0], "实验关闭时 runner 不应收到路线参数")

    def test_experiment_on_header_routes_job_and_runner(self):
        captured, _ = self._capture_runner()
        with mock.patch.dict(os.environ, _env_without_experiment(EXP_ENV), clear=True):
            code, body, _ = self.fx.post_json(
                "/api/build", {"desc": "一座小塔", "mode": "fast"},
                headers={ROUTE_HEADER: "C"})
            self.assertEqual(code, 200, body)
            self.assertEqual(body.get("mode"), "fast")
            self.assertEqual(body.get("shapeRoute"), "C")
            job = self._wait_done(body["id"])
            self.assertEqual(job.get("shapeRoute"), "C")
            _, listing, _ = self.fx.get_json("/api/jobs")
        self.assertEqual(captured[0].get("shape_route"), "C")
        self.assertEqual(captured[0].get("mode"), "fast")
        rows = {j["id"]: j for j in listing.get("jobs", [])}
        self.assertEqual(rows[body["id"]].get("shapeRoute"), "C")

    def test_invalid_route_rejected_without_starting_job(self):
        captured, _ = self._capture_runner()
        with mock.patch.dict(os.environ, _env_without_experiment(EXP_ENV), clear=True):
            code, body, _ = self.fx.post_json(
                "/api/build", {"desc": "一座小塔", "mode": "fast"},
                headers={ROUTE_HEADER: "Z"})
            _, listing, _ = self.fx.get_json("/api/jobs")
        self.assertEqual(code, 400, body)
        self.assertEqual(body.get("code"), "invalid_route")
        self.assertEqual(len(listing.get("jobs", [])), 0)
        self.assertEqual(captured, [], "非法路线不得启动任务/调用模型")

    def test_default_route_from_env_when_no_header(self):
        captured, _ = self._capture_runner()
        with mock.patch.dict(os.environ,
                             _env_without_experiment({**EXP_ENV, "LEGOGOD_SHAPE_ROUTE": "B"}),
                             clear=True):
            code, body, _ = self.fx.post_json(
                "/api/build", {"desc": "一座小塔", "mode": "fast"})
            self.assertEqual(code, 200, body)
            self.assertEqual(body.get("shapeRoute"), "B")
            self._wait_done(body["id"])
        self.assertEqual(captured[0].get("shape_route"), "B")

    def test_invalid_default_env_falls_back_to_safe_case(self):
        captured, _ = self._capture_runner()
        with mock.patch.dict(os.environ,
                             _env_without_experiment({**EXP_ENV, "LEGOGOD_SHAPE_ROUTE": "bad"}),
                             clear=True):
            code, body, _ = self.fx.post_json(
                "/api/build", {"desc": "一座小塔", "mode": "fast"})
            self.assertEqual(code, 200, body)
            self.assertEqual(body.get("shapeRoute"), "A")
            self._wait_done(body["id"])
        self.assertEqual(captured[0].get("shape_route"), "A")

    def test_retry_inherits_shape_route(self):
        captured, _ = self._capture_runner()
        with mock.patch.dict(os.environ, _env_without_experiment(EXP_ENV), clear=True):
            code, body, _ = self.fx.post_json(
                "/api/build", {"desc": "一座小塔", "mode": "fast"},
                headers={ROUTE_HEADER: "B"})
            self.assertEqual(code, 200, body)
            self._wait_done(body["id"])
            captured.clear()
            code, retry_body, _ = self.fx.post_json("/api/retry", {"jobId": body["id"]})
            self.assertEqual(code, 200, retry_body)
            self.assertEqual(retry_body.get("shapeRoute"), "B")
            self._wait_done(retry_body["id"])
        self.assertEqual(captured[0].get("shape_route"), "B", "手动重试应继承原任务路线")
        self.assertEqual(captured[0].get("mode"), "fast")

    def test_error_job_keeps_route_for_troubleshooting(self):
        captured, _ = self._capture_runner()

        def failing_run(desc, **kw):
            captured.append({"desc": desc, **kw})
            return {"ok": False, "error": "模拟造型失败", "failure": {"kind": "route"}}

        self.fx.set_runner(failing_run)
        with mock.patch.dict(os.environ, _env_without_experiment(EXP_ENV), clear=True):
            code, body, _ = self.fx.post_json(
                "/api/build", {"desc": "一座小塔", "mode": "fast"},
                headers={ROUTE_HEADER: "B"})
            job = self._wait_done(body["id"])
        self.assertEqual(code, 200, body)
        self.assertEqual(job.get("status"), "error")
        self.assertEqual(job.get("shapeRoute"), "B")
        self.assertEqual(captured[0].get("shape_route"), "B")


if __name__ == "__main__":
    unittest.main()
