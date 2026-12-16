# -*- coding: utf-8 -*-
"""造型路线对照 E2E 运行器测试（方案 05 / task-3）。

覆盖：
- --routes 解析（A-E、去重、非法/空报错）与路线臂展开（M 组 × --modes、R 组无 --modes）；
- 同题相邻提交、奇偶交换顺序、runKey 与证据目录 <CASE>/<route>-<mode>/ 不冲突；
- X-Legogod-Shape-Route 只注入 POST /api/build（单元 + 真实 Playwright 本地假服务）；
- 提交后核对 /api/job 的 shapeRoute 与真实 mode；路线/模式不一致必须失败；
- finalize 的 routeCheck/modeCheck 接线、真实模式事实检查与证据落盘；
- e2e_round：--routes 转发、LEGOGOD_SHAPE_EXPERIMENT 注入与默认关闭、environment.json、
  round-summary.md 路线列、--modes 仅 M 组约束、--skip-run 路线汇总；
- 无 --routes 时旧路径/旧字段/旧汇总格式不变。

不发起真实生成：HTTP 全部由本文件内的本地假服务处理；Playwright 测试使用真实 Chromium
访问 127.0.0.1 假服务，临时文件用后删除。Playwright/Chromium 不可用时相关用例自动跳过。
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import e2e_browser_20, e2e_round  # noqa: E402


def _fake_git(args):
    """测试用 git 快照桩：避免每个用例重复调用真实 git（速度慢且与测试目标无关）。"""
    if args and args[0] == "status":
        return ""
    if args and args[0] == "rev-parse" and "--abbrev-ref" in args:
        return "test-branch"
    return "0" * 40


# ------------------------------------------------------------------ 本地假服务
_FAKE_UI = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>假工坊</title></head><body>
<div class="wb-empty">还没有作品</div>
<div id="chips"><span class="chip">示例A</span><span class="chip">示例B</span></div>
<textarea id="desc"></textarea>
<div data-mode-group>
  <label data-mode-option="fast"><input type="radio" name="mode" value="fast" checked>快速</label>
  <label data-mode-option="fidelity"><input type="radio" name="mode" value="fidelity">高保真</label>
</div>
<button id="go" type="button">开始拼装</button>
<div class="wb-status"><span class="wb-name">假任务</span><span data-tag>待提交</span><span data-elapsed>0.0s</span></div>
<div class="wb-log"><div data-log><div>行1</div></div></div>
<div class="wb-result"><a href="/jobs/abcdef01">查看</a></div>
<script>
window.__mode = 'fast';
document.querySelectorAll('[data-mode-option]').forEach(function (el) {
  el.addEventListener('click', function () {
    sessionStorage.setItem('modeClicked', '1');
    window.__mode = el.getAttribute('data-mode-option');
    el.querySelector('input').checked = true;
  });
});
document.getElementById('go').addEventListener('click', async function () {
  var desc = document.getElementById('desc').value;
  if (!desc.trim()) return;
  try {
    var r = await fetch('/api/build', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({desc: desc, mode: window.__mode})
    });
    var data = await r.json();
    location.href = '/?job=' + data.job_id;
  } catch (e) {
    document.querySelector('[data-tag]').textContent = '提交失败';
  }
});
</script></body></html>"""


class _FakeShapeServer:
    """本地假服务：最小工坊页面 + /api/build、/api/job/<id>、/api/parts、/static/*。

    不做任何生成/LLM 调用；记录每次请求路径与 X-Legogod-Shape-Route 请求头，
    用于验证请求头只出现在 POST /api/build。
    """

    def __init__(self):
        self.jobs = {}
        self.builds = []
        self.gets = []
        self.requests = []
        self.force_route = None
        self.force_mode = None
        self.job_seq = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # 静默测试访问日志
                return

            def _reply(self, status, body, ctype="application/json; charset=utf-8"):
                data = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                owner._handle_get(self)

            def do_POST(self):
                owner._handle_post(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def reset(self):
        self.jobs.clear()
        self.builds.clear()
        self.gets.clear()
        self.requests.clear()
        self.force_route = None
        self.force_mode = None
        self.job_seq = 0

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def _handle_get(self, handler):
        raw = handler.path
        path = raw.split("?", 1)[0]
        route_header = handler.headers.get("X-Legogod-Shape-Route")
        self.requests.append(("GET", raw, route_header))
        if path.startswith("/api/job/"):
            jid = path.rsplit("/", 1)[-1]
            self.gets.append((raw, route_header))
            job = self.jobs.get(jid)
            handler._reply(200 if job else 404, json.dumps(job or {"error": "not found"}))
        elif path.startswith("/api/parts"):
            handler._reply(200, json.dumps({"parts": []}))
        elif path.startswith("/static/"):
            handler._reply(200, "console.log('static');", "application/javascript; charset=utf-8")
        elif path in ("/", ""):
            handler._reply(200, _FAKE_UI, "text/html; charset=utf-8")
        else:
            handler._reply(404, json.dumps({"error": "not found"}))

    def _handle_post(self, handler):
        raw = handler.path
        path = raw.split("?", 1)[0]
        length = int(handler.headers.get("Content-Length") or 0)
        raw_body = handler.rfile.read(length) if length else b""
        try:
            body = json.loads(raw_body.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        route_header = handler.headers.get("X-Legogod-Shape-Route")
        self.requests.append(("POST", raw, route_header))
        if path != "/api/build":
            handler._reply(404, json.dumps({"error": "not found"}))
            return
        self.builds.append({"path": raw, "desc": body.get("desc"),
                            "mode": body.get("mode"), "route": route_header})
        self.job_seq += 1
        jid = f"{self.job_seq:08x}"
        mode = self.force_mode if self.force_mode is not None else (body.get("mode") or "fast")
        actual_route = self.force_route if self.force_route is not None else route_header
        job = {"id": jid, "status": "done", "mode": mode, "shapeRoute": actual_route,
               "desc": body.get("desc") or "", "logs": [],
               "result": {"ok": False, "outcome": "failed"}}
        self.jobs[jid] = job
        handler._reply(200, json.dumps({"id": jid, "job_id": jid, "mode": mode,
                                        "shapeRoute": actual_route}))


class _PlaywrightServerCase(unittest.TestCase):
    """真实 Chromium + 本地假服务的测试基类；环境不可用时整类跳过。"""

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"Playwright 不可用：{exc}")
        cls.server = _FakeShapeServer()
        cls._pw = None
        try:
            cls._pw = sync_playwright().start()
            cls.browser = cls._pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            cls.server.close()
            if cls._pw is not None:
                try:
                    cls._pw.stop()
                except Exception:  # noqa: BLE001
                    pass
            raise unittest.SkipTest(f"Chromium 不可用：{exc}")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.browser.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            cls._pw.stop()
        except Exception:  # noqa: BLE001
            pass
        cls.server.close()

    def setUp(self):
        self.server.reset()
        self.ctx = self.browser.new_context(viewport={"width": 1440, "height": 900},
                                            locale="zh-CN")
        self._tmp = tempfile.TemporaryDirectory(prefix="legogod-shape-runner-")
        self.tmp = self._tmp.name

    def tearDown(self):
        try:
            self.ctx.close()
        except Exception:  # noqa: BLE001
            pass
        self._tmp.cleanup()


# ------------------------------------------------------------------ 路线解析与展开
class RouteParseTest(unittest.TestCase):
    def test_parse_routes_normalizes_orders_and_dedupes(self):
        self.assertEqual(e2e_browser_20.parse_routes(" a, c ,A, b "), ("A", "C", "B"))
        self.assertEqual(e2e_browser_20.parse_routes(["B", "a"]), ("B", "A"))
        self.assertEqual(e2e_browser_20.parse_routes("A,B,C,D,E"), ("A", "B", "C", "D", "E"))

    def test_parse_routes_none_means_no_route_mode(self):
        self.assertIsNone(e2e_browser_20.parse_routes(None))

    def test_parse_routes_rejects_invalid_route(self):
        with self.assertRaises(SystemExit) as ctx:
            e2e_browser_20.parse_routes("A,Z")
        self.assertIn("非法路线", str(ctx.exception))
        self.assertIn("Z", str(ctx.exception))

    def test_parse_routes_rejects_empty(self):
        for spec in ("", " , ", []):
            with self.subTest(spec=spec):
                with self.assertRaises(SystemExit) as ctx:
                    e2e_browser_20.parse_routes(spec)
                self.assertIn("至少指定一条路线", str(ctx.exception))


class RouteArmExpansionTest(unittest.TestCase):
    def test_m_fast_routes_adjacent_and_odd_even_swap(self):
        cases = e2e_browser_20.parse_cases("M01-M02", modes=("fast",), routes="A,B")
        self.assertEqual([(c["id"], c["arm"]) for c in cases],
                         [("M01", "A-fast"), ("M01", "B-fast"),
                          ("M02", "B-fast"), ("M02", "A-fast")])
        self.assertEqual([c["runKey"] for c in cases],
                         ["M01-A-fast", "M01-B-fast", "M02-B-fast", "M02-A-fast"])
        for c in cases:
            self.assertEqual(c["mode"], "fast")
            self.assertTrue(c["modeSelect"])
            self.assertNotEqual(c["arm"], c["mode"])
        # 同一案例各臂相邻
        for i in range(0, len(cases), 2):
            self.assertEqual(cases[i]["id"], cases[i + 1]["id"])
        self.assertEqual([c["route"] for c in cases], ["A", "B", "B", "A"])

    def test_r_routes_without_modes_expect_fast_and_do_not_select_mode(self):
        cases = e2e_browser_20.parse_cases("R01-R02", routes="A,B")
        self.assertEqual([(c["id"], c["arm"]) for c in cases],
                         [("R01", "A-fast"), ("R01", "B-fast"),
                          ("R02", "B-fast"), ("R02", "A-fast")])
        for c in cases:
            self.assertEqual(c["mode"], "fast")
            self.assertFalse(c["modeSelect"])
            self.assertTrue(c["runKey"].startswith(c["id"] + "-"))

    def test_mixed_m_and_r_routes_without_modes_work(self):
        cases = e2e_browser_20.parse_cases("M01-M02,R01-R02", routes="A,B")
        self.assertEqual(len(cases), 8)
        self.assertEqual([c["id"] for c in cases],
                         ["M01", "M01", "M02", "M02", "R01", "R01", "R02", "R02"])
        self.assertTrue(all(c["modeSelect"] for c in cases[:4]))
        self.assertTrue(all(not c["modeSelect"] for c in cases[4:]))
        self.assertTrue(all(c["mode"] == "fast" for c in cases))
        # 每个案例两臂仍相邻（跨组也不交错）
        for i in range(0, len(cases), 2):
            self.assertEqual(cases[i]["id"], cases[i + 1]["id"])

    def test_m_modes_and_routes_expand_product(self):
        cases = e2e_browser_20.parse_cases("M01-M02", modes=("fast", "fidelity"), routes="A,B")
        self.assertEqual([(c["id"], c["arm"]) for c in cases[:4]],
                         [("M01", "A-fast"), ("M01", "A-fidelity"),
                          ("M01", "B-fast"), ("M01", "B-fidelity")])
        self.assertEqual([(c["id"], c["arm"]) for c in cases[4:]],
                         [("M02", "B-fidelity"), ("M02", "B-fast"),
                          ("M02", "A-fidelity"), ("M02", "A-fast")])
        self.assertEqual([c["mode"] for c in cases[:4]], ["fast", "fidelity", "fast", "fidelity"])
        self.assertTrue(all(c["modeSelect"] for c in cases))

    def test_routes_with_modes_for_r_group_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            e2e_browser_20.parse_cases("R01", modes=("fast",), routes="A,B")
        self.assertIn("--modes 只适用于 M 组", str(ctx.exception))
        # R 组路线展开（不带 --modes）正常
        self.assertEqual(len(e2e_browser_20.parse_cases("R01-R02", modes=None, routes="A")), 2)

    def test_invalid_route_or_mode_rejected(self):
        with self.assertRaises(SystemExit) as ctx:
            e2e_browser_20.parse_cases("M01", routes="Z")
        self.assertIn("非法路线", str(ctx.exception))
        with self.assertRaises(SystemExit) as ctx:
            e2e_browser_20.parse_cases("M01", modes=("bogus",), routes="A")
        self.assertIn("--modes 只能取", str(ctx.exception))

    def test_no_routes_old_behavior_unchanged(self):
        # M + 指定 fast：臂名仍为 fast，无 route/mode 新字段
        fast_only = e2e_browser_20.parse_cases("M01-M02", modes=("fast",))
        self.assertEqual([(c["id"], c["arm"], c["runKey"]) for c in fast_only],
                         [("M01", "fast", "M01-fast"), ("M02", "fast", "M02-fast")])
        for c in fast_only:
            self.assertNotIn("route", c)
            self.assertNotIn("mode", c)
        # M 默认双模式：奇偶交换保持不变
        dual = e2e_browser_20.parse_cases("M01-M02")
        self.assertEqual([(c["id"], c["arm"]) for c in dual],
                         [("M01", "fast"), ("M01", "fidelity"),
                          ("M02", "fidelity"), ("M02", "fast")])
        # R 无 --routes：扁平不展开
        r_cases = e2e_browser_20.parse_cases("R01-R02")
        self.assertEqual([c["id"] for c in r_cases], ["R01", "R02"])
        self.assertTrue(all("arm" not in c and "route" not in c for c in r_cases))


class EvidencePathTest(unittest.TestCase):
    def test_route_arm_paths_do_not_collide_with_legacy(self):
        """路线臂落 <CASE>/<route>-<mode>/，与旧 fast/fidelity 臂及彼此均不覆盖。"""
        legacy = {"id": "M01", "arm": "fast"}
        route_a = {"id": "M01", "arm": "A-fast", "route": "A"}
        route_b = {"id": "M01", "arm": "B-fast", "route": "B"}
        paths = {arm: e2e_browser_20.record_path("/out", c) for arm, c in
                 (("legacy", legacy), ("A", route_a), ("B", route_b))}
        self.assertEqual(len(set(paths.values())), 3)
        self.assertTrue(paths["legacy"].endswith(os.path.join("M01", "fast", "M01.json")))
        self.assertTrue(paths["A"].endswith(os.path.join("M01", "A-fast", "M01.json")))
        self.assertTrue(paths["B"].endswith(os.path.join("M01", "B-fast", "M01.json")))
        dirs = {e2e_browser_20.case_dir_for("/out", c) for c in (legacy, route_a, route_b)}
        self.assertEqual(len(dirs), 3)
        self.assertTrue(e2e_browser_20.case_dir_for("/out", route_a).endswith(
            os.path.join("M01", "A-fast")))

    def test_r_route_arm_paths_are_nested(self):
        case = {"id": "R01", "arm": "A-fast", "route": "A"}
        self.assertTrue(e2e_browser_20.record_path("/out", case).endswith(
            os.path.join("R01", "A-fast", "R01.json")))
        self.assertTrue(e2e_browser_20.case_dir_for("/out", case).endswith(
            os.path.join("R01", "A-fast")))
        # 无路线旧案例保持扁平
        self.assertTrue(e2e_browser_20.record_path("/out", {"id": "R01"}).endswith("R01.json"))


# ------------------------------------------------------------------ 请求头注入（单元）
class _FakeRequest:
    def __init__(self, method, url, headers=None):
        self.method = method
        self.url = url
        self.headers = dict(headers or {})


class _FakeRoute:
    def __init__(self, fail_times=0):
        self.calls = []
        self.fail_times = fail_times

    def continue_(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("inject boom")


class _FakeRoutePage:
    def __init__(self):
        self.registered = []
        self.unregistered = []

    def route(self, pattern, handler):
        self.registered.append((pattern, handler))

    def unroute(self, pattern, handler):
        self.unregistered.append((pattern, handler))


class HeaderInjectorUnitTest(unittest.TestCase):
    BASE = "http://127.0.0.1:8611"

    def test_url_matching_only_build(self):
        self.assertTrue(e2e_browser_20.is_build_request_url(self.BASE + "/api/build"))
        self.assertTrue(e2e_browser_20.is_build_request_url(self.BASE + "/api/build?x=1"))
        self.assertTrue(e2e_browser_20.is_build_request_url(self.BASE + "/api/build", self.BASE))
        for url in (self.BASE + "/api/job/abcdef01", self.BASE + "/api/parts",
                    self.BASE + "/static/app.js", self.BASE + "/api/build/",
                    "http://localhost:8611/api/build", self.BASE + "/api/buildx"):
            with self.subTest(url=url):
                self.assertFalse(e2e_browser_20.is_build_request_url(url, self.BASE))

    def test_install_injects_header_only_for_post_build(self):
        page = _FakeRoutePage()
        inj = e2e_browser_20.ShapeRouteHeaderInjector(page, "B", base_url=self.BASE)
        inj.install()
        inj.install()  # 重复 install 不重复注册
        self.assertEqual(len(page.registered), 1)
        pattern, handler = page.registered[0]
        self.assertTrue(pattern.match(self.BASE + "/api/build"))
        self.assertFalse(pattern.match(self.BASE + "/api/job/abcdef01"))

        # POST /api/build：加头且保留原始请求头
        route_obj = _FakeRoute()
        handler(route_obj, _FakeRequest("POST", self.BASE + "/api/build",
                                        {"content-type": "application/json",
                                         "x-legogod-shape-route": "Z"}))
        self.assertEqual(len(route_obj.calls), 1)
        headers = route_obj.calls[0]["headers"]
        self.assertEqual(headers["X-Legogod-Shape-Route"], "B")
        self.assertEqual(headers["content-type"], "application/json")
        self.assertNotIn("x-legogod-shape-route", headers)
        self.assertEqual(inj.evidence()["injected"], 1)

        # 非 POST：即使命中匹配式也不加头
        get_route = _FakeRoute()
        handler(get_route, _FakeRequest("GET", self.BASE + "/api/build", {"accept": "*/*"}))
        self.assertEqual(get_route.calls, [{}])
        self.assertEqual(len(inj.evidence()["skipped"]), 1)

        # 非 build 请求即使误入 handler 也不加头
        other_route = _FakeRoute()
        handler(other_route, _FakeRequest("POST", self.BASE + "/api/job/abcdef01", {}))
        self.assertEqual(other_route.calls, [{}])
        self.assertEqual(inj.evidence()["injected"], 1)

        inj.uninstall()
        inj.uninstall()  # 幂等
        self.assertEqual(len(page.unregistered), 1)

    def test_handler_error_is_recorded_and_request_not_hung(self):
        page = _FakeRoutePage()
        inj = e2e_browser_20.ShapeRouteHeaderInjector(page, "A", base_url=self.BASE)
        inj.install()
        _, handler = page.registered[0]
        route_obj = _FakeRoute(fail_times=1)
        handler(route_obj, _FakeRequest("POST", self.BASE + "/api/build", {}))
        self.assertEqual(len(route_obj.calls), 2)  # 失败后兜底 continue_，不挂起请求
        self.assertEqual(len(inj.evidence()["errors"]), 1)
        self.assertEqual(inj.evidence()["injected"], 0)

    def test_invalid_route_letter_rejected(self):
        with self.assertRaises(SystemExit):
            e2e_browser_20.ShapeRouteHeaderInjector(_FakeRoutePage(), "Z", base_url=self.BASE)


# ------------------------------------------------------------------ 核对辅助函数
class SubmissionVerificationTest(unittest.TestCase):
    def test_case_arm_expectations(self):
        legacy = e2e_browser_20._case_arm_expectations({"id": "M01", "arm": "fast"})
        self.assertEqual((legacy["route"], legacy["expectedMode"], legacy["selectMode"]),
                         (None, "fast", True))
        self.assertEqual(legacy["runKey"], "M01-fast")
        flat = e2e_browser_20._case_arm_expectations({"id": "R01"})
        self.assertEqual((flat["expectedMode"], flat["selectMode"], flat["runKey"]),
                         (None, False, "R01"))
        m_route = e2e_browser_20._case_arm_expectations(
            {"id": "M01", "arm": "A-fast", "route": "A", "mode": "fast",
             "modeSelect": True, "runKey": "M01-A-fast"})
        self.assertEqual((m_route["route"], m_route["expectedMode"], m_route["selectMode"]),
                         ("A", "fast", True))
        r_route = e2e_browser_20._case_arm_expectations(
            {"id": "R01", "arm": "B-fast", "route": "B", "mode": "fast",
             "modeSelect": False, "runKey": "R01-B-fast"})
        self.assertEqual((r_route["route"], r_route["expectedMode"], r_route["selectMode"]),
                         ("B", "fast", False))

    def test_verify_submitted_job_checks_route_and_mode(self):
        ok = e2e_browser_20.verify_submitted_job(
            {"mode": "fast", "shapeRoute": "A"}, expected_mode="fast", expected_route="A")
        self.assertEqual(ok, {"mode": "fast", "shapeRoute": "A"})
        with self.assertRaises(RuntimeError) as ctx:
            e2e_browser_20.verify_submitted_job(
                {"mode": "fast", "shapeRoute": "B"}, expected_mode="fast", expected_route="A")
        self.assertIn("shapeRoute", str(ctx.exception))
        with self.assertRaises(RuntimeError) as ctx:
            e2e_browser_20.verify_submitted_job(
                {"mode": "fidelity", "shapeRoute": "A"}, expected_mode="fast", expected_route="A")
        self.assertIn("mode", str(ctx.exception))
        # 实验未生效（缺 shapeRoute）必须失败
        with self.assertRaises(RuntimeError) as ctx:
            e2e_browser_20.verify_submitted_job(
                {"mode": "fast"}, expected_mode="fast", expected_route="A")
        self.assertIn("shapeRoute", str(ctx.exception))
        with self.assertRaises(RuntimeError):
            e2e_browser_20.verify_submitted_job(
                {"error": "网络失败"}, expected_mode="fast", expected_route="A")
        # 旧模式臂（无 route）只核对 mode，不要求 shapeRoute
        self.assertEqual(e2e_browser_20.verify_submitted_job(
            {"mode": "fast"}, expected_mode="fast"), {"mode": "fast", "shapeRoute": None})

    def test_mode_consistency_check(self):
        ok = e2e_browser_20.mode_consistency_check(
            "fast", "fast", {"mode": "fast"}, {"mode": "fast"},
            {"mode": "fast"}, require_present=True)
        self.assertTrue(ok["ok"], ok)
        bad = e2e_browser_20.mode_consistency_check(
            "fast", None, {"mode": "fast"}, {"mode": "fidelity"},
            {"mode": "fast"}, require_present=True)
        self.assertFalse(bad["ok"])
        self.assertIn("result='fidelity'", bad["mismatches"])
        missing = e2e_browser_20.mode_consistency_check(
            "fast", None, {}, {"mode": "fast"}, {"mode": "fast"}, require_present=True)
        self.assertFalse(missing["ok"])
        self.assertTrue(any("api=None" in m for m in missing["mismatches"]))
        # 旧模式臂不要求 API 必给值（保持旧逻辑只标记冲突）
        legacy = e2e_browser_20.mode_consistency_check("fast", "fast", {}, {}, {})
        self.assertTrue(legacy["ok"])

    def test_route_consistency_check(self):
        ok = e2e_browser_20.route_consistency_check(
            "A", {"shapeRoute": "A"}, {}, {"shapeRoute": "A"})
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["seen"], {"job": "A", "result": None, "run": "A"})
        # job 不一致
        bad_job = e2e_browser_20.route_consistency_check("A", {"shapeRoute": "B"}, {}, {"shapeRoute": "A"})
        self.assertFalse(bad_job["ok"])
        self.assertEqual(bad_job["mismatches"], ["job='B'"])
        # run 记录缺 shapeRoute（有 run 记录时必填）
        bad_run = e2e_browser_20.route_consistency_check("A", {"shapeRoute": "A"}, {}, {"mode": "fast"})
        self.assertFalse(bad_run["ok"])
        self.assertEqual(bad_run["mismatches"], ["run=None"])
        # result 带 shapeRoute 时核对；不带不算错
        bad_result = e2e_browser_20.route_consistency_check(
            "A", {"shapeRoute": "A"}, {"shapeRoute": "C"}, {"shapeRoute": "A"})
        self.assertEqual(bad_result["mismatches"], ["result='C'"])
        no_run = e2e_browser_20.route_consistency_check("A", {"shapeRoute": "A"}, {}, None)
        self.assertTrue(no_run["ok"], no_run)


# ------------------------------------------------------------------ 真实浏览器烟测（start_case + 请求头注入）
class PlaywrightShapeRouteTest(_PlaywrightServerCase):
    """真实 Chromium 访问本地假服务：请求头注入边界 + start_case 路线臂行为。"""

    def test_header_only_on_build_post_and_removed_after_uninstall(self):
        """请求头只出现在 POST /api/build，其他资源/API 不受影响；uninstall 后不再注入。"""
        page = self.ctx.new_page()
        try:
            page.goto(self.server.base_url + "/", wait_until="load")
            inj = e2e_browser_20.ShapeRouteHeaderInjector(
                page, "B", base_url=self.server.base_url)
            self.assertTrue(inj.matches(self.server.base_url + "/api/build?x=1"))
            self.assertFalse(inj.matches(self.server.base_url + "/api/job/abcdef01"))
            self.assertFalse(inj.matches("http://localhost:9/api/build"))
            inj.install()
            page.evaluate("""async () => {
                await fetch('/api/build', {method: 'POST',
                    headers: {'Content-Type': 'application/json'}, body: '{}'});
                await fetch('/api/job/abcdef01');
                await fetch('/static/app.js');
                await fetch('/api/parts');
            }""")
            inj.uninstall()
            # uninstall 后的提交不得再带路线头
            page.evaluate("""async () => {
                await fetch('/api/build', {method: 'POST',
                    headers: {'Content-Type': 'application/json'}, body: '{}'});
            }""")
            self.assertEqual(inj.evidence()["injected"], 1)
            self.assertEqual(inj.evidence()["errors"], [])
            posts = [r for r in self.server.requests
                     if r[0] == "POST" and r[1] == "/api/build"]
            self.assertEqual([p[2] for p in posts], ["B", None])
            others = [r for r in self.server.requests if r[1] != "/api/build"]
            self.assertTrue(any(r[1] == "/static/app.js" for r in others))
            self.assertTrue(any(r[1].startswith("/api/job/") for r in others))
            self.assertTrue(any(r[1] == "/api/parts" for r in others))
            self.assertEqual([r[2] for r in others], [None] * len(others))
        finally:
            page.close()

    def test_m_route_arm_selects_fast_injects_header_and_verifies_route(self):
        case = e2e_browser_20.parse_cases("M01", modes=("fast",), routes="A,B")[0]
        rec = e2e_browser_20.start_case(self.ctx, self.server.base_url, case, self.tmp, 60)
        try:
            self.assertEqual(case["arm"], "A-fast")
            self.assertEqual(rec["route"], "A")
            self.assertEqual(rec["shapeRoute"], "A")
            self.assertEqual(rec["mode"], "fast")  # 真实模式，不是臂名
            self.assertEqual(rec["modeExpected"], "fast")
            self.assertEqual(rec["arm"], "A-fast")
            self.assertEqual(rec["runKey"], "M01-A-fast")
            self.assertEqual(rec["ui"]["modeSelected"], "fast")
            self.assertEqual(rec["shapeRouteHeader"]["injected"], 1)
            self.assertEqual(rec["shapeRouteHeader"]["header"], "X-Legogod-Shape-Route")
            self.assertEqual([b["route"] for b in self.server.builds], ["A"])
            self.assertEqual([b["mode"] for b in self.server.builds], ["fast"])
            # 提交后核对 /api/job 的请求不得携带路线头
            self.assertEqual([g[1] for g in self.server.gets], [None])
            clicked = rec["page"].evaluate("() => sessionStorage.getItem('modeClicked')")
            self.assertEqual(clicked, "1")
        finally:
            rec["page"].close()

    def test_r_route_arm_without_modes_keeps_default_and_verifies_fast(self):
        case = e2e_browser_20.parse_cases("R01", routes="A,B")[0]
        self.assertFalse(case["modeSelect"])
        rec = e2e_browser_20.start_case(self.ctx, self.server.base_url, case, self.tmp, 60)
        try:
            self.assertEqual(rec["route"], "A")
            self.assertEqual(rec["shapeRoute"], "A")
            self.assertEqual(rec["mode"], "fast")  # 即使未传 --modes，也必须核对实际 fast
            self.assertEqual(rec["arm"], "A-fast")
            self.assertEqual(rec["runKey"], "R01-A-fast")
            self.assertIsNone(rec["ui"].get("modeSelected"))
            self.assertEqual(rec["ui"].get("modeDefault"), "fast")
            self.assertEqual(rec["shapeRouteHeader"]["injected"], 1)
            self.assertEqual([b["route"] for b in self.server.builds], ["A"])
            self.assertEqual([b["mode"] for b in self.server.builds], ["fast"])
            clicked = rec["page"].evaluate("() => sessionStorage.getItem('modeClicked')")
            self.assertIsNone(clicked)  # R 组路线臂不点击模式控件
        finally:
            rec["page"].close()

    def test_m_route_fidelity_keeps_real_mode_not_arm_label(self):
        case = e2e_browser_20.parse_cases("M01", modes=("fidelity",), routes="A")[0]
        rec = e2e_browser_20.start_case(self.ctx, self.server.base_url, case, self.tmp, 60)
        try:
            self.assertEqual(rec["arm"], "A-fidelity")
            self.assertEqual(rec["mode"], "fidelity")
            self.assertEqual(rec["route"], "A")
            self.assertEqual(rec["ui"]["modeSelected"], "fidelity")
            self.assertEqual([b["mode"] for b in self.server.builds], ["fidelity"])
            self.assertEqual([b["route"] for b in self.server.builds], ["A"])
        finally:
            rec["page"].close()

    def test_shape_route_mismatch_fails_submission(self):
        self.server.force_route = "B"  # 服务端实际路由与请求不一致（实验路由错误）
        case = e2e_browser_20.parse_cases("M01", modes=("fast",), routes="A,B")[0]
        with self.assertRaises(RuntimeError) as ctx:
            e2e_browser_20.start_case(self.ctx, self.server.base_url, case, self.tmp, 60)
        self.assertIn("shapeRoute", str(ctx.exception))
        # 请求确实按 A 提交；失败是因为实测返回 B
        self.assertEqual([b["route"] for b in self.server.builds], ["A"])

    def test_actual_mode_mismatch_fails_submission(self):
        self.server.force_mode = "fidelity"  # R 组路线臂实际跑成高保真：违背控制变量
        case = e2e_browser_20.parse_cases("R01", routes="A,B")[0]
        with self.assertRaises(RuntimeError) as ctx:
            e2e_browser_20.start_case(self.ctx, self.server.base_url, case, self.tmp, 60)
        self.assertIn("mode", str(ctx.exception))
        self.assertIn("fast", str(ctx.exception))

    def test_legacy_mode_arm_without_routes_keeps_old_fields(self):
        case = e2e_browser_20.parse_cases("M01", modes=("fast",))[0]
        rec = e2e_browser_20.start_case(self.ctx, self.server.base_url, case, self.tmp, 60)
        try:
            for key in ("route", "shapeRoute", "shapeRouteHeader", "modeExpected"):
                self.assertNotIn(key, rec)
            self.assertEqual(rec["mode"], "fast")
            self.assertEqual(rec["arm"], "fast")
            self.assertEqual(rec["runKey"], "M01-fast")
            self.assertEqual(rec["ui"]["modeSelected"], "fast")
            self.assertIsNone(self.server.builds[-1]["route"])  # 旧模式不注入路线头
            clicked = rec["page"].evaluate("() => sessionStorage.getItem('modeClicked')")
            self.assertEqual(clicked, "1")
        finally:
            rec["page"].close()

    def test_legacy_flat_case_without_routes(self):
        case = e2e_browser_20.parse_cases("R01")[0]
        rec = e2e_browser_20.start_case(self.ctx, self.server.base_url, case, self.tmp, 60)
        try:
            for key in ("mode", "route", "shapeRoute", "shapeRouteHeader", "arm", "runKey"):
                self.assertNotIn(key, rec)
            self.assertIsNone(self.server.builds[-1]["route"])
            clicked = rec["page"].evaluate("() => sessionStorage.getItem('modeClicked')")
            self.assertIsNone(clicked)
        finally:
            rec["page"].close()


# ------------------------------------------------------------------ finalize 接线（假 page）
class _FakeFinalizePage:
    """finalize_case 所需最小 page 替身：只返回 /api/job 快照与错误采集器。"""

    def __init__(self, job):
        self.job = job
        self.closed = False

    def evaluate(self, script, *args):
        if "fetch('/api/job/'" in script:
            return dict(self.job)
        if "window.__e2e" in script:
            return {"errors": [], "rejections": []}
        return {}

    def goto(self, *args, **kwargs):
        return None

    def wait_for_selector(self, *args, **kwargs):
        return None

    def wait_for_timeout(self, *args, **kwargs):
        return None

    def wait_for_function(self, *args, **kwargs):
        return None

    def screenshot(self, *args, **kwargs):
        return None

    def close(self):
        self.closed = True


class FinalizeRouteCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # finalize 会写单例 env 快照；本类只测路线/模式核对接线，固定快照避免重复 git/配置读取
        cls._env_patch = mock.patch.object(
            e2e_browser_20, "case_env_snapshot",
            return_value={"modelConfigured": "test-model", "note": "test"})
        cls._env_patch.start()

    @classmethod
    def tearDownClass(cls):
        cls._env_patch.stop()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="legogod-finalize-route-")
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _run_finalize(self, job, route="A", run_id=None, root=None, case_dir_name=None):
        page = _FakeFinalizePage(job)
        rec = {"case": "M01", "name": "小房", "desc": "需求", "descHash": "h",
               "started": time.time(), "baseUrl": "http://127.0.0.1:1", "page": page,
               "console_errors": [], "ui": {}, "status": "submitted",
               "route": route, "arm": f"{route}-fast", "mode": "fast",
               "modeExpected": "fast", "runKey": f"M01-{route}-fast",
               "shapeRoute": route,
               "shapeRouteHeader": {"header": "X-Legogod-Shape-Route", "route": route,
                                    "injected": 1, "urls": [], "skipped": [], "errors": []},
               "job_id": job.get("id") or "abcdef01",
               "jobModeAtSubmit": "fast", "jobShapeRouteAtSubmit": route}
        case_dir = os.path.join(self.tmp, route, case_dir_name or "arm")
        os.makedirs(case_dir, exist_ok=True)
        if root is None:
            return e2e_browser_20.finalize_case(rec, self.tmp, case_dir), case_dir
        with mock.patch.object(e2e_browser_20, "ROOT", root):
            return e2e_browser_20.finalize_case(rec, self.tmp, case_dir), case_dir

    def _job(self, shape_route="A", mode="fast", result=None, run_id=None):
        result = result if result is not None else {"ok": False, "outcome": "failed"}
        if run_id:
            result = dict(result, run_id=run_id)
        return {"id": "abcdef01", "status": "done", "mode": mode,
                "shapeRoute": shape_route, "desc": "需求", "logs": [], "result": result}

    def test_finalize_records_route_check_and_saved_evidence(self):
        rec, case_dir = self._run_finalize(self._job())
        self.assertTrue(rec["routeCheck"]["ok"], rec["routeCheck"])
        self.assertEqual(rec["routeCheck"]["expected"], "A")
        self.assertEqual(rec["routeCheck"]["seen"]["job"], "A")
        self.assertTrue(rec["modeCheck"]["ok"], rec["modeCheck"])
        self.assertEqual(rec["shapeRoute"], "A")
        self.assertTrue(rec["modePolicy"]["ok"], rec["modePolicy"])
        with open(os.path.join(case_dir, "M01.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["route"], "A")
        self.assertEqual(saved["shapeRoute"], "A")
        self.assertEqual(saved["runKey"], "M01-A-fast")
        self.assertEqual(saved["mode"], "fast")
        self.assertEqual(saved["job"]["shapeRoute"], "A")
        self.assertTrue(saved["routeCheck"]["ok"])
        self.assertTrue(saved["modeCheck"]["ok"])

    def test_finalize_flags_job_route_mismatch(self):
        rec, case_dir = self._run_finalize(self._job(shape_route="B"))
        self.assertFalse(rec["routeCheck"]["ok"])
        self.assertEqual(rec["routeCheck"]["mismatches"], ["job='B'"])
        self.assertIn("路线路由不一致", rec["routeCheckError"])
        self.assertFalse(rec["assertOk"])
        with open(os.path.join(case_dir, "M01.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertFalse(saved["routeCheck"]["ok"])
        self.assertEqual(saved["job"]["shapeRoute"], "B")

    def test_finalize_checks_run_record_shape_route(self):
        root = os.path.join(self.tmp, "artifacts-root")
        os.makedirs(os.path.join(root, "artifacts"), exist_ok=True)
        with open(os.path.join(root, "artifacts", "run_ab12cd34.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"mode": "fast", "shapeRoute": "A"}, f)
        job = self._job(run_id="ab12cd34")
        rec, _ = self._run_finalize(job, root=root)
        self.assertTrue(rec["routeCheck"]["ok"], rec["routeCheck"])
        self.assertEqual(rec["routeCheck"]["seen"]["run"], "A")
        self.assertTrue(rec["modeCheck"]["ok"], rec["modeCheck"])
        self.assertEqual(rec["modeCheck"]["seen"]["run"], "fast")
        self.assertIn("runRecord", rec)
        self.assertEqual(rec["runRecord"]["shapeRoute"], "A")

    def test_finalize_flags_run_record_missing_or_wrong_shape_route(self):
        root = os.path.join(self.tmp, "artifacts-root-bad")
        os.makedirs(os.path.join(root, "artifacts"), exist_ok=True)
        with open(os.path.join(root, "artifacts", "run_ab12cd34.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"mode": "fast"}, f)  # run 记录缺 shapeRoute
        job = self._job(run_id="ab12cd34")
        rec, _ = self._run_finalize(job, root=root)
        self.assertFalse(rec["routeCheck"]["ok"])
        self.assertEqual(rec["routeCheck"]["mismatches"], ["run=None"])
        self.assertIn("路线路由不一致", rec["routeCheckError"])

        with open(os.path.join(root, "artifacts", "run_ab12cd34.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"mode": "fidelity", "shapeRoute": "B"}, f)
        rec2, _ = self._run_finalize(job, root=root)
        self.assertFalse(rec2["routeCheck"]["ok"])
        self.assertIn("run='B'", rec2["routeCheck"]["mismatches"])
        self.assertFalse(rec2["modeCheck"]["ok"])
        self.assertIn("run='fidelity'", rec2["modeCheck"]["mismatches"])

    def test_finalize_mode_policy_uses_real_mode_for_route_arm(self):
        """路线臂 rec['arm']=A-fast，但模式事实必须按真实 mode=fast 检查。"""
        result = {"ok": False, "outcome": "fidelity_success",
                  "review": {"scores": {"overall": 8}},
                  "attempts_detail": [{"mode": "fast", "ok": True}]}
        rec, _ = self._run_finalize(self._job(result=result))
        self.assertFalse(rec["modePolicy"]["ok"])
        self.assertTrue(any("快速" in e for e in rec["modePolicy"]["errors"]),
                        rec["modePolicy"]["errors"])


# ------------------------------------------------------------------ e2e_round 汇总与证据
class RoundSummaryRouteTest(unittest.TestCase):
    def _env(self, routes=("A", "B")):
        return {"label": "shape", "startedAt": "t0", "finishedAt": "t1", "codeHead": "abc",
                "worktreeDirty": False, "modelConfigured": "m", "modelEnvVar": None,
                "concurrency": 3, "timeoutS": 2100, "baseUrl": "http://127.0.0.1:8611",
                "cases": "M01,R01", "routes": list(routes),
                "shapeExperiment": {"envVar": "LEGOGOD_SHAPE_EXPERIMENT", "requested": True,
                                    "injected": True, "serverEnvValue": "1"},
                "budget": {"perTask": 1.5, "source": "--budget"}}

    def test_route_summary_lists_route_column_and_checks(self):
        records = {
            ("M01", "A-fast"): {"case": "M01", "name": "小房", "job_id": "j1", "runId": "r1",
                                "status": "done", "outcome": "fast_success", "taskOk": True,
                                "assertOk": True, "elapsedFinal": 10.0, "mode": "fast",
                                "route": "A", "routeCheck": {"ok": True},
                                "modeCheck": {"ok": True},
                                "assertion": {"metrics": {"voxels": 12, "parts": 3,
                                                          "review_overall": None}}},
            ("M01", "B-fast"): {"case": "M01", "name": "小房", "job_id": "j2", "runId": "r2",
                                "status": "done", "outcome": "fast_success", "taskOk": True,
                                "assertOk": False, "elapsedFinal": 11.0, "mode": "fast",
                                "route": "B", "routeCheck": {"ok": False, "mismatches": ["job='A'"]},
                                "modeCheck": {"ok": False, "mismatches": ["api=None"]},
                                "assertion": {"metrics": {"voxels": 13, "parts": 4}}},
            ("R01", "A-fast"): {"case": "R01", "name": "压力", "job_id": "j3", "runId": "r3",
                                "status": "done", "outcome": "fast_success", "taskOk": True,
                                "assertOk": True, "elapsedFinal": 12.0, "mode": "fast",
                                "route": "A", "routeCheck": {"ok": True},
                                "modeCheck": {"ok": True},
                                "assertion": {"metrics": {"voxels": 20, "parts": 5}}},
        }
        arm_keys = [("M01", "A-fast"), ("M01", "B-fast"), ("R01", "A-fast"), ("R01", "B-fast")]
        with tempfile.TemporaryDirectory(prefix="legogod-round-summary-") as tmp:
            path = e2e_round._summary_markdown(
                self._env(), ["M01", "R01"], records, tmp, modes=["fast"],
                routes=["A", "B"], arm_keys=arm_keys)
            with open(path, encoding="utf-8") as f:
                text = f.read()
        self.assertIn("| 案例 | 路线 | 模式 |", text)
        self.assertIn("| M01 | A | fast |", text)
        self.assertIn("| M01 | B | fast |", text)
        self.assertIn("| R01 | A | fast |", text)
        self.assertIn("| R01 | B | fast |", text)  # 缺记录时由臂名 <route>-<mode> 还原
        self.assertIn("未评审", text)  # 快速路线臂无评审
        self.assertIn("任务完成 3/4", text)
        self.assertIn("结果断言通过 2/4", text)
        self.assertIn("路线核对未通过：M01-B-fast", text)
        self.assertIn("模式核对未通过：M01-B-fast", text)
        self.assertIn("实验开关", text)
        self.assertIn("单题费用上限：1.5", text)

    def test_no_routes_summary_keeps_old_columns(self):
        env = self._env(routes=())
        env.pop("routes", None)
        env.pop("budget", None)
        env.pop("shapeExperiment", None)
        records = {("M01", "fast"): {"name": "小房", "taskOk": True, "assertOk": True,
                                      "assertion": {"metrics": {"voxels": 1, "parts": 2}}},
                   ("M01", "fidelity"): {"name": "小房", "taskOk": True, "assertOk": True,
                                         "assertion": {"metrics": {"voxels": 2, "parts": 3,
                                                                   "review_overall": 7}}}}
        with tempfile.TemporaryDirectory(prefix="legogod-round-summary-old-") as tmp:
            path = e2e_round._summary_markdown(env, ["M01"], records, tmp,
                                               modes=["fast", "fidelity"])
            with open(path, encoding="utf-8") as f:
                text = f.read()
        self.assertIn("| 案例 | 模式 |", text)
        self.assertNotIn("| 案例 | 路线 |", text)
        self.assertNotIn("路线核对", text)
        self.assertIn("| M01 | fast |", text)
        self.assertIn("双模式臂：fast, fidelity", text)


class RoundEnvironmentTest(unittest.TestCase):
    def setUp(self):
        # environment_snapshot 会跑 git 快照；固定桩避免每个用例重复调用真实 git
        patcher = mock.patch.object(e2e_round, "_git", side_effect=_fake_git)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _args(self, **overrides):
        data = {"label": "unit", "out": "out", "cases": "M01-M02", "concurrency": 3,
                "timeout": 2100, "port": 8611, "frozen_note": "", "budget": None,
                "experiment": False}
        data.update(overrides)
        return SimpleNamespace(**data)

    def test_environment_records_routes_experiment_budget_model(self):
        env = e2e_round.environment_snapshot(
            self._args(budget=1.5), "t0", routes=("A", "B"), started_service=True)
        self.assertEqual(env["routes"], ["A", "B"])
        self.assertEqual(env["timeoutS"], 2100)
        self.assertEqual(env["budget"]["perTask"], 1.5)
        self.assertEqual(env["budget"]["source"], "--budget")
        self.assertEqual(env["actualModel"], env["modelConfigured"])
        exp = env["shapeExperiment"]
        self.assertTrue(exp["requested"])
        self.assertEqual(exp["source"], "routes")
        self.assertTrue(exp["injected"])
        self.assertEqual(exp["serverEnvValue"], "1")
        self.assertTrue(exp["effective"])
        self.assertEqual(env["experimentEnv"].get("LEGOGOD_SHAPE_EXPERIMENT"),
                         os.environ.get("LEGOGOD_SHAPE_EXPERIMENT"))

    def test_experiment_snapshot_explicit_flag_and_external_service(self):
        env = e2e_round.environment_snapshot(
            self._args(experiment=True), "t0", routes=None, started_service=True)
        self.assertIsNone(env["routes"])
        self.assertTrue(env["shapeExperiment"]["requested"])
        self.assertEqual(env["shapeExperiment"]["source"], "--experiment")
        self.assertTrue(env["shapeExperiment"]["injected"])
        # 外部服务（--no-server/--skip-run）：不声称已注入，只记录以 shapeRoute 核对
        env2 = e2e_round.environment_snapshot(
            self._args(), "t0", routes=("A",), started_service=False)
        exp = env2["shapeExperiment"]
        self.assertTrue(exp["requested"])
        self.assertFalse(exp["injected"])
        self.assertIsNone(exp["serverEnvValue"])
        self.assertIsNone(exp["effective"])
        self.assertIn("未由本轮启动服务", exp["note"])

    def test_service_env_injects_only_when_requested_and_strips_inherited(self):
        args = self._args()
        with mock.patch.dict(os.environ, {"LEGOGOD_SHAPE_EXPERIMENT": "1"}, clear=False):
            with_routes = e2e_round._service_env(args, ("A", "B"))
            self.assertEqual(with_routes["LEGOGOD_SHAPE_EXPERIMENT"], "1")
            explicit = e2e_round._service_env(self._args(experiment=True), None)
            self.assertEqual(explicit["LEGOGOD_SHAPE_EXPERIMENT"], "1")
            default_off = e2e_round._service_env(args, None)
            self.assertNotIn("LEGOGOD_SHAPE_EXPERIMENT", default_off)
            self.assertEqual(default_off["PYTHONIOENCODING"], "utf-8")
        # 默认关闭轮的环境证据：父进程值如实记录，服务端值为 None
        env = e2e_round.environment_snapshot(args, "t0", routes=None, started_service=True)
        self.assertFalse(env["shapeExperiment"]["requested"])
        self.assertFalse(env["shapeExperiment"]["injected"])
        self.assertFalse(env["shapeExperiment"]["effective"])
        self.assertIsNone(env["shapeExperiment"]["serverEnvValue"])


class RoundSkipRunRoutesTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(e2e_round, "_git", side_effect=_fake_git)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write_record(self, root, cid, arm, route, mode="fast"):
        d = os.path.join(root, cid, arm)
        os.makedirs(d, exist_ok=True)
        rec = {"case": cid, "arm": arm, "route": route, "mode": mode,
               "runKey": f"{cid}-{arm}", "name": f"案例{cid}", "job_id": "j",
               "runId": None, "status": "done", "outcome": "fast_success",
               "taskOk": True, "assertOk": True, "elapsedFinal": 10.0,
               "routeCheck": {"expected": route, "ok": True, "mismatches": []},
               "modeCheck": {"expected": mode, "ok": True, "mismatches": []},
               "assertion": {"metrics": {"voxels": 10, "parts": 2, "review_overall": None}}}
        with open(os.path.join(d, f"{cid}.json"), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False)

    def test_skip_run_mixed_m_r_routes_summary_and_environment(self):
        with tempfile.TemporaryDirectory(prefix="legogod-round-routes-") as tmp:
            for cid, arm, route in (("M01", "A-fast", "A"), ("M01", "B-fast", "B"),
                                    ("R01", "A-fast", "A"), ("R01", "B-fast", "B")):
                self._write_record(tmp, cid, arm, route)
            code = e2e_round.main(["--cases", "M01,R01", "--routes", "A,B",
                                   "--out", tmp, "--skip-run", "--label", "unit-mixed",
                                   "--budget", "2"])
            self.assertEqual(code, 0)
            with open(os.path.join(tmp, "round-summary.md"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("| 案例 | 路线 | 模式 |", text)
            self.assertIn("| M01 | A | fast |", text)
            self.assertIn("| M01 | B | fast |", text)
            self.assertIn("| R01 | B | fast |", text)
            self.assertIn("| R01 | A | fast |", text)
            self.assertIn("任务完成 4/4", text)
            self.assertIn("路线核对未通过：无", text)
            self.assertIn("模式核对未通过：无", text)
            with open(os.path.join(tmp, "environment.json"), encoding="utf-8") as f:
                env = json.load(f)
            self.assertEqual(env["routes"], ["A", "B"])
            self.assertIsNone(env["modes"])  # 混合 M+R 路线轮不传 --modes
            self.assertEqual([a["arm"] for a in env["armPlan"]],
                             ["A-fast", "B-fast", "B-fast", "A-fast"])
            self.assertEqual([a["runKey"] for a in env["armPlan"]],
                             ["M01-A-fast", "M01-B-fast", "R01-B-fast", "R01-A-fast"])
            self.assertEqual([a["mode"] for a in env["armPlan"]], ["fast"] * 4)
            self.assertEqual([a["route"] for a in env["armPlan"]], ["A", "B", "B", "A"])
            self.assertEqual(env["budget"]["perTask"], 2.0)
            self.assertEqual(env["timeoutS"], 2100)
            self.assertEqual(env["actualModel"], env["modelConfigured"])
            exp = env["shapeExperiment"]
            self.assertTrue(exp["requested"])
            self.assertEqual(exp["source"], "routes")
            self.assertFalse(exp["injected"])  # --skip-run 不启动服务
            self.assertIn("未由本轮启动服务", exp["note"])

    def test_skip_run_m_only_routes_defaults_modes_to_fast(self):
        with tempfile.TemporaryDirectory(prefix="legogod-round-routes-m-") as tmp:
            for cid, arm, route in (("M01", "A-fast", "A"), ("M01", "B-fast", "B"),
                                    ("M02", "B-fast", "B"), ("M02", "A-fast", "A")):
                self._write_record(tmp, cid, arm, route)
            code = e2e_round.main(["--cases", "M01-M02", "--routes", "A,B",
                                   "--out", tmp, "--skip-run", "--label", "unit-m"])
            self.assertEqual(code, 0)
            with open(os.path.join(tmp, "environment.json"), encoding="utf-8") as f:
                env = json.load(f)
            self.assertEqual(env["routes"], ["A", "B"])
            self.assertEqual(env["modes"], ["fast"])  # 主对照默认快速模式
            self.assertEqual([a["arm"] for a in env["armPlan"]],
                             ["A-fast", "B-fast", "B-fast", "A-fast"])
            self.assertEqual([a["runKey"] for a in env["armPlan"]],
                             ["M01-A-fast", "M01-B-fast", "M02-B-fast", "M02-A-fast"])
            self.assertTrue(all(a["modeSelect"] for a in env["armPlan"]))
            with open(os.path.join(tmp, "round-summary.md"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("| M02 | B | fast |", text)
            self.assertIn("任务完成 4/4", text)

    def test_r_only_routes_with_modes_rejected_before_server(self):
        with tempfile.TemporaryDirectory(prefix="legogod-round-routes-r-") as tmp:
            out = os.path.join(tmp, "never-created")
            with self.assertRaises(SystemExit) as ctx:
                e2e_round.main(["--cases", "R01", "--modes", "fast", "--routes", "A",
                                "--out", out, "--skip-run"])
            self.assertIn("--modes 只适用于 M 组", str(ctx.exception))
            self.assertFalse(os.path.exists(out))

    def test_invalid_route_rejected_before_round(self):
        with tempfile.TemporaryDirectory(prefix="legogod-round-routes-bad-") as tmp:
            out = os.path.join(tmp, "never-created")
            with self.assertRaises(SystemExit) as ctx:
                e2e_round.main(["--cases", "M01", "--routes", "Z", "--out", out, "--skip-run"])
            self.assertIn("非法路线", str(ctx.exception))
            self.assertFalse(os.path.exists(out))


class EvidenceCopyTest(unittest.TestCase):
    """路线轮证据复制：run/模型 + routeExperiment 中位于 artifacts 下的路线专属证据。"""

    def test_copy_evidence_copies_route_media_and_refuses_outside_paths(self):
        with tempfile.TemporaryDirectory(prefix="legogod-evidence-copy-") as tmp_root:
            art = os.path.join(tmp_root, "artifacts")
            media_dir = os.path.join(art, "shape-eval", "media", "abc12345")
            probe_dir = os.path.join(art, "shape-eval", "media-probe")
            os.makedirs(media_dir, exist_ok=True)
            os.makedirs(probe_dir, exist_ok=True)
            ref_png = os.path.join(media_dir, "route_d_reference.png")
            with open(ref_png, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\nfake")
            probe_file = os.path.join(probe_dir, "probe_mesh.json")
            with open(probe_file, "w", encoding="utf-8") as f:
                f.write("{}")
            model_file = os.path.join(art, "model_x_r001_abc12345.json")
            with open(model_file, "w", encoding="utf-8") as f:
                f.write("{}")
            outside_file = os.path.join(tmp_root, "outside", "secret.txt")
            os.makedirs(os.path.dirname(outside_file), exist_ok=True)
            with open(outside_file, "w", encoding="utf-8") as f:
                f.write("not evidence")
            run = {"runId": "abc12345", "mode": "fast", "shapeRoute": "D",
                   "artifacts": {"model": "model_x_r001_abc12345.json"},
                   "routeExperiment": {
                       "route": "D",
                       "media": {"referenceImagePath": ref_png, "ok": True},
                       "vision": {"imagePath": ref_png},
                       "evidence": {"probeFile": "artifacts/shape-eval/media-probe/probe_mesh.json"},
                       "outside": outside_file,
                   }}
            with open(os.path.join(art, "run_abc12345.json"), "w", encoding="utf-8") as f:
                json.dump(run, f, ensure_ascii=False)
            out = os.path.join(tmp_root, "out")
            with mock.patch.object(e2e_round, "ROOT", tmp_root):
                copied = e2e_round._copy_evidence(
                    out, "M01", {"runId": "abc12345", "case": "M01"}, "D-fast")
            dest = os.path.join(out, "M01", "D-fast", "evidence")
            self.assertTrue(os.path.isfile(os.path.join(dest, "run_abc12345.json")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "model_x_r001_abc12345.json")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "route_d_reference.png")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "probe_mesh.json")))
            self.assertFalse(os.path.exists(os.path.join(dest, "secret.txt")))
            self.assertIn("route_d_reference.png", copied)
            self.assertIn("probe_mesh.json", copied)
            # 同一参考图被多处引用时只复制一次
            self.assertEqual(copied.count("route_d_reference.png"), 1)

    def test_copy_evidence_without_route_meta_keeps_old_layout(self):
        with tempfile.TemporaryDirectory(prefix="legogod-evidence-old-") as tmp_root:
            art = os.path.join(tmp_root, "artifacts")
            os.makedirs(art, exist_ok=True)
            model_file = os.path.join(art, "model_y_r001_legacy01.json")
            with open(model_file, "w", encoding="utf-8") as f:
                f.write("{}")
            with open(os.path.join(art, "run_legacy01.json"), "w", encoding="utf-8") as f:
                json.dump({"runId": "legacy01", "mode": "fast",
                           "artifacts": {"model": "model_y_r001_legacy01.json"}}, f)
            out = os.path.join(tmp_root, "out")
            with mock.patch.object(e2e_round, "ROOT", tmp_root):
                copied = e2e_round._copy_evidence(
                    out, "R01", {"runId": "legacy01", "case": "R01"}, None)
            dest = os.path.join(out, "R01", "evidence")
            self.assertTrue(os.path.isfile(os.path.join(dest, "run_legacy01.json")))
            self.assertTrue(os.path.isfile(os.path.join(dest, "model_y_r001_legacy01.json")))
            self.assertEqual(sorted(copied), ["model_y_r001_legacy01.json", "run_legacy01.json"])


class RoundInjectionAndForwardingTest(unittest.TestCase):
    """mock 服务/浏览器子进程：验证实验开关注入、默认关闭与 --routes 转发。"""

    def setUp(self):
        patcher = mock.patch.object(e2e_round, "_git", side_effect=_fake_git)
        patcher.start()
        self.addCleanup(patcher.stop)

    class _FakeProc:
        def __init__(self):
            self.terminated = False
            self.killed = False

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.killed = True

    def _run_main(self, argv, parent_env=None):
        """运行 e2e_round.main，只替换服务 Popen 与浏览器 call，其余真实执行。"""
        captured = {"server_env": None, "server_cmd": None, "browser_cmd": None}
        real_popen = subprocess.Popen
        fake_proc_cls = self._FakeProc

        def fake_popen(cmd, *args, **kwargs):
            argv_list = list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)]
            if len(argv_list) >= 3 and argv_list[1:3] == ["-m", "legogod"]:
                captured["server_cmd"] = argv_list
                captured["server_env"] = dict(kwargs.get("env") or {})
                return fake_proc_cls()
            return real_popen(cmd, *args, **kwargs)

        def fake_call(cmd, *args, **kwargs):
            captured["browser_cmd"] = list(cmd)
            return 0

        env_patch = mock.patch.dict(os.environ, parent_env or {}, clear=False)
        with env_patch, \
                mock.patch.object(e2e_round.subprocess, "Popen", side_effect=fake_popen), \
                mock.patch.object(e2e_round.subprocess, "call", side_effect=fake_call), \
                mock.patch.object(e2e_round, "_wait_service", return_value=True):
            code = e2e_round.main(argv)
        return code, captured

    def test_routes_enable_experiment_forward_and_record(self):
        with tempfile.TemporaryDirectory(prefix="legogod-round-inject-") as tmp:
            code, captured = self._run_main([
                "--cases", "M01", "--modes", "fast", "--routes", "A,B",
                "--out", tmp, "--skip-boundaries", "--label", "unit-inject"])
            self.assertEqual(code, 2)  # 未真实跑浏览器，缺单例记录：如实返回 2
            self.assertEqual(captured["server_env"].get("LEGOGOD_SHAPE_EXPERIMENT"), "1")
            self.assertEqual(captured["server_env"].get("PYTHONIOENCODING"), "utf-8")
            browser_cmd = captured["browser_cmd"]
            self.assertIn("--routes", browser_cmd)
            self.assertEqual(browser_cmd[browser_cmd.index("--routes") + 1], "A,B")
            self.assertIn("--modes", browser_cmd)
            self.assertEqual(browser_cmd[browser_cmd.index("--modes") + 1], "fast")
            with open(os.path.join(tmp, "environment.json"), encoding="utf-8") as f:
                env = json.load(f)
            self.assertEqual(env["routes"], ["A", "B"])
            self.assertEqual(env["modes"], ["fast"])
            exp = env["shapeExperiment"]
            self.assertTrue(exp["requested"])
            self.assertEqual(exp["source"], "routes")
            self.assertTrue(exp["injected"])
            self.assertEqual(exp["serverEnvValue"], "1")
            self.assertTrue(exp["effective"])
            self.assertEqual([a["arm"] for a in env["armPlan"]], ["A-fast", "B-fast"])
            self.assertEqual([a["runKey"] for a in env["armPlan"]],
                             ["M01-A-fast", "M01-B-fast"])

    def test_explicit_experiment_without_routes_injects(self):
        with tempfile.TemporaryDirectory(prefix="legogod-round-inject2-") as tmp:
            code, captured = self._run_main([
                "--cases", "M01", "--modes", "fast", "--experiment",
                "--out", tmp, "--skip-boundaries", "--label", "unit-exp"])
            self.assertEqual(code, 2)
            self.assertEqual(captured["server_env"].get("LEGOGOD_SHAPE_EXPERIMENT"), "1")
            self.assertNotIn("--routes", captured["browser_cmd"])
            with open(os.path.join(tmp, "environment.json"), encoding="utf-8") as f:
                env = json.load(f)
            self.assertIsNone(env["routes"])
            self.assertEqual(env["modes"], ["fast"])  # 仍沿用双模式轮的常规臂参数
            self.assertNotIn("armPlan", env)  # 未传 --routes：不新增路线臂计划
            self.assertTrue(env["shapeExperiment"]["requested"])
            self.assertEqual(env["shapeExperiment"]["source"], "--experiment")
            self.assertTrue(env["shapeExperiment"]["injected"])

    def test_default_round_strips_inherited_experiment_switch(self):
        with tempfile.TemporaryDirectory(prefix="legogod-round-inject3-") as tmp:
            code, captured = self._run_main([
                "--cases", "M01", "--modes", "fast",
                "--out", tmp, "--skip-boundaries", "--label", "unit-default"],
                parent_env={"LEGOGOD_SHAPE_EXPERIMENT": "1"})
            self.assertEqual(code, 2)
            self.assertNotIn("LEGOGOD_SHAPE_EXPERIMENT", captured["server_env"])
            self.assertNotIn("--routes", captured["browser_cmd"])
            with open(os.path.join(tmp, "environment.json"), encoding="utf-8") as f:
                env = json.load(f)
            self.assertIsNone(env["routes"])
            exp = env["shapeExperiment"]
            self.assertFalse(exp["requested"])
            self.assertFalse(exp["injected"])
            self.assertFalse(exp["effective"])
            self.assertIsNone(exp["serverEnvValue"])
            self.assertEqual(exp["parentEnvValue"], "1")
            self.assertIn("已移除", exp["note"])
            self.assertEqual(env["experimentEnv"].get("LEGOGOD_SHAPE_EXPERIMENT"), "1")


# ------------------------------------------------------------------ 无 routes 汇总兼容
class NoRoutesCompatibilityTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(e2e_round, "_git", side_effect=_fake_git)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_round_summary_requires_no_route_columns_when_routes_absent(self):
        env = {"label": "old", "startedAt": "t0", "finishedAt": "t1", "codeHead": "abc",
               "worktreeDirty": False, "modelConfigured": "m", "modelEnvVar": None,
               "concurrency": 3, "timeoutS": 2100, "baseUrl": "http://127.0.0.1:8611",
               "cases": "R01"}
        records = {"R01": {"name": "压力", "taskOk": True, "assertOk": True,
                           "assertion": {"metrics": {"voxels": 1, "parts": 2}}}}
        with tempfile.TemporaryDirectory(prefix="legogod-round-old-") as tmp:
            path = e2e_round._summary_markdown(env, ["R01"], records, tmp)
            with open(path, encoding="utf-8") as f:
                text = f.read()
        self.assertIn("| R01 | — | 压力 |", text)
        self.assertNotIn("路线", text)
        self.assertNotIn("实验开关", text)

    def test_environment_snapshot_without_routes_is_default_off(self):
        args = SimpleNamespace(label="old", out="out", cases="R01", concurrency=3,
                               timeout=2100, port=8611, frozen_note="",
                               budget=None, experiment=False)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LEGOGOD_SHAPE_EXPERIMENT", None)
            env = e2e_round.environment_snapshot(args, "t0", routes=None,
                                                 started_service=True)
        self.assertIsNone(env["routes"])
        self.assertIsNotNone(env["shapeExperiment"])
        self.assertFalse(env["shapeExperiment"]["requested"])
        self.assertEqual(env["shapeExperiment"]["source"], "none")
        self.assertFalse(env["shapeExperiment"]["injected"])
        self.assertEqual(env["experimentEnv"].get("LEGOGOD_SHAPE_EXPERIMENT"), None)
        self.assertIn("timeoutS", env)
        self.assertIn("actualModel", env)
        self.assertIn("budget", env)

    def test_browser_parse_without_routes_does_not_require_playwright(self):
        # 纯解析路径不触发 Playwright；旧行为完全保留（由 RouteArmExpansionTest 详细断言）
        cases = e2e_browser_20.parse_cases("M01", modes=("fast",))
        self.assertEqual([c["arm"] for c in cases], ["fast"])
        self.assertEqual(e2e_browser_20.record_path("/out", cases[0]),
                         os.path.join("/out", "M01", "fast", "M01.json"))


# 公开 CI 未安装 Playwright：真实浏览器用例不参与收集（不产生 skip）；本地有 Playwright 时照常运行。
import importlib.util as _importlib_util  # noqa: E402

if _importlib_util.find_spec("playwright") is None:
    globals().pop("PlaywrightShapeRouteTest", None)


if __name__ == "__main__":
    unittest.main()
