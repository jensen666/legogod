# -*- coding: utf-8 -*-
"""环境原因（模型端点 429）同条件复跑的留证与口径回归测试。

背景：真实 E2E 跑批时模型端点会按速率限流，命中限流的任务立刻失败。这是**环境原因**
而非产品缺陷，按验收纪律可同条件复跑并披露；但**绝不能把失败样本悄悄排除**：
分母必须是发起任务数，复跑过程必须逐条留痕。

本测试覆盖三条链路：
  1. `tools.e2e_env_retry` 能识别 429 失败记录、把它归档留证并清出原位（这样
     `--resume` 才会重跑它），且归档文件不被当成案例记录；
  2. `tools.e2e_round._summary_markdown` 把「复跑过的任务」单独披露出来，
     并且分母仍按发起任务数计（复跑任务算 1 次，不是 2 次）；
  3. `tools.e2e_browser_20.is_rate_limited` 只认端点限流，不把产品类失败误判为环境类。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import e2e_browser_20 as eb  # noqa: E402
from tools import e2e_env_retry as er  # noqa: E402
from tools import e2e_round as erd  # noqa: E402

_RATE_LIMITED = {
    "case": "M01", "runKey": "M01-fast", "name": "示例", "status": "error",
    "outcome": "failed", "taskOk": False, "assertOk": False,
    "result": {"error": "内部异常: HTTP Error 429: Too Many Requests"},
}
_PRODUCT_FAILED = {
    "case": "M02", "runKey": "M02-fast", "name": "示例", "status": "error",
    "outcome": "failed", "taskOk": False, "assertOk": False,
    "result": {"error": "内部异常: 铺砖失败：y=3 层无法铺满（24 体素）"},
}


def _write_record(round_dir, case, arm, rec):
    d = os.path.join(round_dir, case, arm)
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "%s.json" % case)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rec, fh, ensure_ascii=False, indent=1)
    return path


class EnvRetryArchiveTest(unittest.TestCase):
    """429 失败记录：识别 → 归档留证 → 清出原位（复跑才会重跑）。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="env-retry-")
        self.round_dir = os.path.join(self.tmp, "round")
        os.makedirs(self.round_dir, exist_ok=True)
        self.limited_path = _write_record(self.round_dir, "M01", "fast", _RATE_LIMITED)
        self.product_path = _write_record(self.round_dir, "M02", "fast", _PRODUCT_FAILED)
        # 同目录下的其他 json（studio-checks）不得被当成案例记录
        with open(os.path.join(self.round_dir, "M01", "fast", "studio-checks.json"),
                  "w", encoding="utf-8") as fh:
            json.dump({"checks": []}, fh)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_finds_only_rate_limited_records(self):
        hits = er.find_rate_limited(self.round_dir)
        self.assertEqual([h[2] for h in hits], ["M01"], hits)
        self.assertEqual([h[3] for h in hits], ["fast"], hits)

    def test_archive_keeps_evidence_and_clears_original(self):
        hits = er.find_rate_limited(self.round_dir)
        log = er.archive_and_clear(self.round_dir, hits, "20260101-000000")
        self.assertEqual(len(log), 1)
        self.assertFalse(os.path.isfile(self.limited_path),
                         "原记录必须清出，否则 --resume 会跳过它、不会重跑")
        backup = os.path.join(self.round_dir, "M01", "fast", "env-failed-20260101-000000.json")
        self.assertTrue(os.path.isfile(backup), "原失败记录必须归档留证")
        with open(backup, encoding="utf-8") as fh:
            archived = json.load(fh)
        self.assertIn("429", json.dumps(archived, ensure_ascii=False))
        # 产品类失败不动
        self.assertTrue(os.path.isfile(self.product_path), "产品类失败不得被归档/清出")

    def test_archived_file_is_not_treated_as_case_record(self):
        hits = er.find_rate_limited(self.round_dir)
        er.archive_and_clear(self.round_dir, hits, "20260101-000000")
        again = er.find_rate_limited(self.round_dir)
        self.assertEqual([h[2] for h in again], [],
                         "归档文件不得再被识别为待复跑任务")


class SummaryDisclosureTest(unittest.TestCase):
    """轮次汇总：复跑任务单独披露，分母仍按发起任务数计。"""

    def _env(self):
        return {"label": "t", "startedAt": "2026-01-01T00:00:00",
                "finishedAt": "2026-01-01T01:00:00", "codeHead": "abc",
                "worktreeDirty": True, "modelConfigured": "MiniMax-M3.1-Flash",
                "modelEnvVar": "LEGOGOD_MODEL", "concurrency": 1, "timeoutS": 2100,
                "baseUrl": "http://127.0.0.1:8611", "cases": "M01-M02"}

    def _records(self):
        rec = dict(_RATE_LIMITED)
        rec.update({"envRetried": True, "envRetryPass": 1,
                    "taskOk": True, "assertOk": True, "status": "done"})
        return {("M01", "fast"): rec, ("M02", "fast"): dict(_PRODUCT_FAILED)}

    def test_retried_task_is_disclosed_and_counted_once(self):
        outdir = tempfile.mkdtemp(prefix="sum-")
        env = self._env()
        env["scaleDetail"] = {"requested": "off", "injected": False, "effective": "off",
                              "effectiveNote": "逐题证据"}
        erd._summary_markdown(env, ["M01", "M02"], self._records(), outdir,
                              modes=["fast"])
        with open(os.path.join(outdir, "round-summary.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("同条件复跑", text)
        self.assertIn("M01", text)
        self.assertIn("任务完成 1/2", text)
        self.assertIn("结果断言通过 1/2", text)


class RateLimitDetectionTest(unittest.TestCase):
    """只把端点限流判为环境类，产品类失败不得混入。"""

    def test_detects_429_only(self):
        self.assertTrue(eb.is_rate_limited(_RATE_LIMITED))
        self.assertFalse(eb.is_rate_limited(_PRODUCT_FAILED))
        self.assertFalse(eb.is_rate_limited({}))


class InRunnerRetryTest(unittest.TestCase):
    """浏览器执行器内置的环境复跑：429 → 归档留证 → 同条件复跑 → 留痕。"""

    def _round(self):
        tmp = tempfile.mkdtemp(prefix="inretry-")
        round_dir = os.path.join(tmp, "round")
        case = {"id": "M01", "arm": "fast", "runKey": "M01-fast", "name": "示例"}
        path = _write_record(round_dir, "M01", "fast", _RATE_LIMITED)
        return tmp, round_dir, case, path

    @staticmethod
    def _fake_limited(rec):
        """首跑记录判为限流；复跑后的记录（带 envRetried）不再判为限流。"""
        return bool(rec) and not rec.get("envRetried") and \
            "429" in json.dumps(rec, ensure_ascii=False)

    def test_rate_limited_task_is_archived_then_rerun_in_place(self):
        tmp, round_dir, case, path = self._round()
        self.addCleanup(shutil.rmtree, tmp, True)
        results = {"M01-fast": dict(_RATE_LIMITED)}
        calls = []

        def fake_serial(ctx, base_url, c, outdir, timeout_s, poll_s=5.0):
            calls.append(c["id"])
            return {"case": "M01", "runKey": "M01-fast", "status": "done",
                    "outcome": "fast_success", "taskOk": True, "assertOk": True,
                    "elapsedS": 12.0}

        with mock.patch.object(eb, "run_case_serial", side_effect=fake_serial), \
                mock.patch.object(eb, "is_rate_limited", side_effect=self._fake_limited):
            log = eb.retry_rate_limited(None, "http://x", [case], results, round_dir,
                                        2100, 5.0, rounds=1, cooldown=0.0)

        self.assertEqual(calls, ["M01"], "必须对 429 任务做一次同条件复跑")
        archive = os.path.join(round_dir, "M01", "fast", "env-failed-r1.json")
        self.assertTrue(os.path.isfile(archive), "首跑失败记录必须归档留证")
        with open(archive, encoding="utf-8") as fh:
            self.assertIn("429", json.dumps(json.load(fh), ensure_ascii=False))
        rec = results["M01-fast"]
        self.assertTrue(rec.get("envRetried"), "复跑记录必须带 envRetried 标记")
        self.assertEqual(rec.get("envRetryPass"), 1)
        self.assertEqual(rec.get("envRetryReason"), "model-endpoint-429")
        self.assertTrue(rec.get("taskOk"), "复跑结果应替换为复跑后的真实结果")
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0]["count"], 1)
        self.assertEqual(log[0]["cases"], ["M01"])
        with open(path, encoding="utf-8") as fh:
            on_disk = json.load(fh)
        self.assertTrue(on_disk.get("envRetried"), "复跑结果必须落盘")

    def test_product_failure_is_never_rerolled(self):
        """产品类失败不得被当成环境类复跑（复跑即「择优重跑」）。"""
        tmp, round_dir, case, path = self._round()
        self.addCleanup(shutil.rmtree, tmp, True)
        os.remove(path)
        _write_record(round_dir, "M02", "fast", _PRODUCT_FAILED)
        prod_case = {"id": "M02", "arm": "fast", "runKey": "M02-fast", "name": "示例"}
        results = {"M02-fast": dict(_PRODUCT_FAILED)}
        calls = []

        def fake_serial(ctx, base_url, c, outdir, timeout_s, poll_s=5.0):
            calls.append(c["id"])
            return {"case": "M02", "runKey": "M02-fast", "status": "done", "taskOk": True}

        with mock.patch.object(eb, "run_case_serial", side_effect=fake_serial), \
                mock.patch.object(eb, "is_rate_limited", side_effect=self._fake_limited):
            log = eb.retry_rate_limited(None, "http://x", [prod_case], results, round_dir,
                                        2100, 5.0, rounds=2, cooldown=0.0)
        self.assertEqual(calls, [], "产品类失败不得复跑")
        self.assertEqual(log, [])


if __name__ == "__main__":
    unittest.main()
