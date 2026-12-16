# -*- coding: utf-8 -*-
"""生成质量评价体系单元与历史试算回归测试（方案 02）。

覆盖：
- 块数偏差（实际/目标/abs 误差/门槛与“过线≠接近目标”）、requirement_tier 拆分（仅块数 vs 造型）、
  数字可拼装性五项、盲评缺失标“待盲评/不可判定”、合格判定=前三项、分母口径；
- 兼容新字段：shapeRoute/routeCheck、usage/llmCalls、routeExperiment.builderMeta[*].media、
  高保真→快速保底多尝试、E 路线未验证单列；
- 同题配对比较与方案 05 决策门槛可判定性；
- 历史 40 臂真实数据回归（artifacts 存在时）：数字可拼装 37/40、需求 10/40、快速 6 vs 高保真 4、
  目标规模 25/39、P50 与历史验收报告一致、3 件试算角色与试算文档可复核；
- 盲评输入（--blind）有效/不完整/缺失三种处理，缺盲评不得判合格、不得补 0。

不调用真实模型；历史 artifacts 只读。
"""
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_eval as se  # noqa: E402
from tools.shape_manifest import BLIND_ACCEPTABLE_SUBJECTS  # noqa: E402

PAIRED = os.path.join(ROOT, "artifacts", "e2e-20", "20261114-1332-mode20-paired")
HAS_PAIRED = os.path.isdir(PAIRED)


def mk_task(**over):
    """最小任务结构（供汇总/配对/合格判定单测；真实抽取由历史回归覆盖）。"""
    case = over.pop("case", "M01")
    target = over.pop("target", 100)
    bricks = over.pop("bricks", 100)
    delivered = over.pop("delivered", True)
    digital = over.pop("digital", True)
    req_ok = over.pop("req_ok", True)
    parts_ok = over.pop("parts_ok", True)
    category = over.pop("category", "pass")
    blind_valid = over.pop("blind_valid", False)
    subject_recognized = over.pop("subject_recognized", None)
    qualified = over.pop("qualified", None)
    route = over.pop("route", "A")
    mode = over.pop("mode", "fast")
    arm = over.pop("arm", f"{route}-{mode}")
    elapsed = over.pop("elapsed", 100.0)
    cost_status = over.pop("cost_status", "unknown")
    cost_total = over.pop("cost_total", None)
    unverified = over.pop("unverified", False)
    ratio = bricks / float(target) if delivered and target else None
    abs_error = abs(bricks - target) / float(target) if delivered and target else None
    blind = {
        "valid": blind_valid, "executed": blind_valid, "subjectRecognized": subject_recognized,
        "status": "已盲评" if blind_valid else "待盲评/不可判定",
        "aestheticMedian": 4.0 if blind_valid else None,
        "aestheticScores": [4, 4, 4] if blind_valid else [],
        "acceptableSubjects": ["x"], "validReviews": 3 if blind_valid else 0,
    }
    task = {
        "case": case, "set": case[0], "group": "R-压力复核" if case.startswith("R") else "M-简单",
        "tier": "压力复核" if case.startswith("R") else "简单", "name": case, "target": target,
        "arm": arm, "armKey": f"{route}|{mode}", "route": route, "mode": mode,
        "outcome": "fast_success", "taskOk": delivered, "delivered": delivered,
        "routeUnverified": unverified, "undeliveredReason": None if delivered else "任务失败",
        "failure": {"kind": None, "stage": None, "message": None, "notes": None},
        "digital": {"ok": digital, "evaluated": delivered,
                    "checks": {k: {"ok": digital} for k in ("unified_validation", "final_gate_replay",
                                                            "version_hash", "steps_readable", "model_3d_readable")},
                    "reasons": [] if digital else ["数字可拼装性未通过"]},
        "requirement": {"evaluated": delivered, "requirementTierOk": req_ok,
                        "partsGeometryOk": parts_ok, "category": category,
                        "requirementErrors": [] if req_ok else ["需求未通过"],
                        "featureChecksPassed": 1, "featureChecksTotal": 1,
                        "scaleErrors": [], "partsErrors": []},
        "targetBlock": {"target": target, "actual": bricks if delivered else None, "ratio": ratio,
                        "absError": abs_error,
                        "errorPct": round(abs_error * 100, 2) if abs_error is not None else None,
                        "threshold": 0.5,
                        "thresholdMet": (ratio >= 0.5) if ratio is not None else None,
                        "within10Pct": (abs_error <= 0.10) if abs_error is not None else None,
                        "within20Pct": (abs_error <= 0.20) if abs_error is not None else None},
        "blind": blind,
        "qualified": {"status": "不可判定（缺盲评）" if not blind_valid else ("合格" if qualified else "不合格"),
                      "qualified": (False if not delivered else (qualified if blind_valid else None)),
                      "machinePass": digital and req_ok,
                      "reasons": []},
        "timings": {"endToEndS": elapsed, "attemptCount": 1, "fallbackUsed": False,
                    "stages": {"plan": {"seconds": 5.0, "complete": True}}},
        "requests": {"draw": 1, "review": 0, "revise": 0, "llmTotal": None, "image": None,
                     "mesh": None, "attempts": 1},
        "usage": {"status": "unknown", "calls": None, "requests": None, "promptTokens": None,
                  "completionTokens": None, "totalTokens": None},
        "cost": {"status": cost_status, "total": cost_total, "components": {}, "notes": []},
        "media": {"image": {"requests": 0, "status": "not_applicable"},
                  "mesh": {"requests": 0, "status": "not_applicable"}},
        "assertion": {"evaluated": delivered, "freshAssertionOk": req_ok, "replayMatch": True,
                      "source": "recomputed"},
        "anomalies": [], "diagnostic": {"builtinReviewOverall": None},
        "recordPath": "x.json", "evidence": {}, "runId": None, "jobId": None,
        "_spec": {"tolerance": 0.5, "names": ["x"]},
    }
    task.update(over)
    return task


class BlockAndRequirementTest(unittest.TestCase):
    def test_target_block_deviation_math(self):
        spec = {"target": 100, "_spec": {"tolerance": 0.5}}
        low = se._target_block(dict(spec), {"bricks": 47}, None)
        self.assertEqual(low["actual"], 47)
        self.assertEqual(low["ratio"], 0.47)
        self.assertEqual(low["absError"], 0.53)
        self.assertEqual(low["errorPct"], 53.0)
        self.assertFalse(low["thresholdMet"])
        self.assertFalse(low["within10Pct"])
        self.assertFalse(low["within20Pct"])
        high = se._target_block(dict(spec), {"bricks": 122}, None)
        self.assertAlmostEqual(high["absError"], 0.22)
        self.assertTrue(high["thresholdMet"])         # 过线
        self.assertFalse(high["within20Pct"])         # 过线不等于接近目标
        exact = se._target_block(dict(spec), {"bricks": 100}, None)
        self.assertEqual(exact["absError"], 0.0)
        self.assertTrue(exact["within10Pct"])
        none = se._target_block(dict(spec), {}, None)
        self.assertIsNone(none["actual"])
        self.assertIsNone(none["absError"])
        self.assertIsNone(none["thresholdMet"])
        self.assertIn("不按 0", none["note"])

    def test_parse_requirement_m_scale_only_vs_shape(self):
        spec = {"set": "M", "target": 100, "_spec": {"tolerance": 0.5}}
        scale_only = {
            "bricks": 47,
            "feature_checks": [{"name": "a", "ok": True, "errors": []}],
            "requirement_tier": {
                "ok": False, "errors": ["需求达标档：实际零件 47 / 目标 100 = 47.0% < 50%（目标块数未达标）"],
                "require_parts": {"ok": True, "errors": []},
                "feature_checks": [{"name": "a", "ok": True, "errors": []}],
                "target_blocks_ok": False},
        }
        r = se._parse_requirement(scale_only, spec)
        self.assertFalse(r["requirementTierOk"])
        self.assertTrue(r["partsGeometryOk"])
        self.assertEqual(r["category"], "scale_only_fail")
        self.assertTrue(r["scaleErrors"])
        shape_fail = json.loads(json.dumps(scale_only))
        shape_fail["requirement_tier"]["feature_checks"] = [
            {"name": "a", "ok": False, "errors": ["几何未成型"]}]
        shape_fail["requirement_tier"]["errors"] = ["几何未成型"]
        shape_fail["requirement_tier"]["target_blocks_ok"] = True
        r2 = se._parse_requirement(shape_fail, spec)
        self.assertFalse(r2["partsGeometryOk"])
        self.assertEqual(r2["category"], "shape_fail")
        passed = json.loads(json.dumps(scale_only))
        passed["requirement_tier"].update({"ok": True, "errors": [], "target_blocks_ok": True})
        passed["bricks"] = 100
        self.assertEqual(se._parse_requirement(passed, spec)["category"], "pass")
        self.assertEqual(se._parse_requirement({}, spec)["category"], "not_evaluated")

    def test_parse_requirement_r_list(self):
        spec = {"set": "R", "target": 320, "_spec": {"tolerance": 0.5}}
        scale = {"bricks": 128, "feature_checks": [{"name": "f", "ok": True, "errors": []}],
                 "requirement_tier": ["目标块数未达标：实际零件 128/320 = 40.00% < 50%（方案 12.4 统一容差）"]}
        r = se._parse_requirement(scale, spec)
        self.assertTrue(r["partsGeometryOk"])
        self.assertEqual(r["category"], "scale_only_fail")
        shape = {"bricks": 300, "feature_checks": [{"name": "f", "ok": False, "errors": ["缺部位"]}],
                 "requirement_tier": ["R01：部位清单缺少头部"]}
        r2 = se._parse_requirement(shape, spec)
        self.assertFalse(r2["partsGeometryOk"])
        self.assertEqual(r2["category"], "shape_fail")
        other = {"bricks": 300, "feature_checks": [{"name": "f", "ok": True, "errors": []}],
                 "requirement_tier": ["运行记录需求原文与 R 组冻结原文不一致：冻结口径被破坏"]}
        self.assertEqual(se._parse_requirement(other, spec)["category"], "other")

    def test_phase_timings_closed_and_unclosed(self):
        rec = {"timeline": [
            {"phase": "init", "ended": 0.0},
            {"phase": "plan", "started": 0.0}, {"phase": "plan", "ended": 7.4},
            {"phase": "draw", "started": 7.4}, {"phase": "draw", "ended": 20.0},
            {"phase": "solve", "started": 20.0}]}
        stages, complete = se._phase_timings(rec)
        self.assertFalse(complete)
        self.assertEqual(stages["init"]["seconds"], 0.0)
        self.assertTrue(stages["init"]["complete"])
        self.assertEqual(stages["plan"]["seconds"], 7.4)
        self.assertEqual(stages["draw"]["seconds"], 12.6)
        self.assertIsNone(stages["solve"]["seconds"])
        self.assertFalse(stages["solve"]["complete"])
        self.assertEqual((se._phase_timings({}))[0], {})


class RouteModeAndBlindTest(unittest.TestCase):
    def test_route_resolution_priority_and_conflict(self):
        rec = {"shapeRoute": "B", "routeCheck": {"seen": {"run": "B", "job": "B"}},
               "route": "B", "runRecord": {"shapeRoute": "B"}}
        route, src, conflict = se._route_of(rec, {}, rec["runRecord"], "B-fast", None)
        self.assertEqual((route, src, conflict), ("B", "record.shapeRoute", []))
        # 无字段 → 臂名；无臂名 → --default-route；否则未知
        self.assertEqual(se._route_of({}, {}, {}, "A-fast", None)[:2], ("A", "arm"))
        self.assertEqual(se._route_of({}, {}, {}, "fast", "A")[:2], ("A", "round_override"))
        self.assertEqual(se._route_of({}, {}, {}, "fast", None), ("未知", None, []))
        # 冲突要暴露且取最高优先级（shapeRoute 核对值）
        conflict_rec = {"shapeRoute": "B", "runRecord": {"shapeRoute": "C"}}
        route, src, conflict = se._route_of(conflict_rec, {}, conflict_rec["runRecord"], "C-fast", None)
        self.assertEqual(route, "B")
        self.assertEqual(sorted(conflict), ["B", "C"])
        # routeExperiment.route 兜底
        rec2 = {"runRecord": {"routeExperiment": {"route": "D"}}}
        self.assertEqual(se._route_of(rec2, {}, rec2["runRecord"], "D-fast", None)[:2], ("D", "routeExperiment.route"))

    def test_mode_outcome_fallback(self):
        mode, outcome, ok, delivery, run_mode = se._mode_outcome(
            {}, {"mode": "fidelity", "ok": True, "outcome": "fast_fallback"}, {"mode": "fast"}, "fidelity", None)
        self.assertEqual((mode, delivery, run_mode), ("fidelity", "fast", "fast"))
        self.assertEqual(outcome, "fast_fallback")
        self.assertTrue(ok)
        mode2, outcome2, ok2, delivery2, run_mode2 = se._mode_outcome(
            {"mode": "fast", "taskOk": True, "outcome": "fast_success"}, {}, {}, "fast", None)
        self.assertEqual((mode2, outcome2, delivery2, ok2), ("fast", "fast_success", "fast", True))
        mode3, outcome3, ok3, delivery3, _ = se._mode_outcome({"taskOk": False}, {}, {}, None, None)
        self.assertEqual((mode3, outcome3, ok3, delivery3), ("未知", "failed", False, None))

    def test_subject_match_normalization(self):
        self.assertTrue(se._subject_match("歌剧院", "悉尼歌剧院"))
        self.assertTrue(se._subject_match(" 悉尼歌剧院 ", "悉尼歌剧院"))
        self.assertTrue(se._subject_match("悉尼贝壳歌剧院", "贝壳歌剧院"))
        self.assertFalse(se._subject_match("猫", "小猫"))       # 过短不匹配
        self.assertFalse(se._subject_match("", "歌剧院"))
        self.assertFalse(se._subject_match("埃菲尔铁塔", "悉尼歌剧院"))

    def test_blind_missing_valid_incomplete_and_undelivered(self):
        task = mk_task(case="M17", blind_valid=False)
        task["_spec"]["names"] = list(BLIND_ACCEPTABLE_SUBJECTS["M17"])
        b = se._blind_block(task, None)
        self.assertEqual(b["status"], "待盲评/不可判定")
        self.assertFalse(b["valid"])
        self.assertIsNone(b["aestheticMedian"])
        self.assertIsNone(b["subjectRecognized"])
        # 3 人盲评 ≥2 命中
        blind = {"tasks": [{"runId": "r1", "reviews": [
            {"reviewer": "P1", "subject": "歌剧院", "aesthetic": 4},
            {"reviewer": "P2", "subject": "悉尼歌剧院", "aesthetic": 5},
            {"reviewer": "P3", "subject": "贝壳歌剧院", "aesthetic": 4}]}]}
        task["runId"] = "r1"
        b2 = se._blind_block(task, blind)
        self.assertTrue(b2["valid"])
        self.assertEqual(b2["subjectHits"], 3)
        self.assertTrue(b2["subjectRecognized"])
        self.assertEqual(b2["aestheticMedian"], 4.0)
        # 仅 1 人命中 → 主体不可辨
        blind1 = {"tasks": [{"case": "M17", "reviews": [
            {"reviewer": "P1", "subject": "歌剧院", "aesthetic": 4},
            {"reviewer": "P2", "subject": "城堡", "aesthetic": 5},
            {"reviewer": "P3", "subject": "房子", "aesthetic": 4}]}]}
        b3 = se._blind_block({**task, "runId": "other"}, blind1)
        self.assertEqual(b3["subjectHits"], 1)
        self.assertFalse(b3["subjectRecognized"])
        # 盲评不完整（2 人）→ 不可判定，不补分
        blind2 = {"tasks": [{"runId": "r1", "reviews": [
            {"reviewer": "P1", "subject": "歌剧院", "aesthetic": 4},
            {"reviewer": "P2", "subject": "歌剧院", "aesthetic": 5}]}]}
        b4 = se._blind_block(task, blind2)
        self.assertEqual(b4["status"], "不可判定（盲评不完整）")
        self.assertFalse(b4["valid"])
        self.assertIsNone(b4["aestheticMedian"])
        # 无成品不盲评、不编造
        undelivered = mk_task(case="M11", delivered=False)
        b5 = se._blind_block(undelivered, blind)
        self.assertEqual(b5["status"], "不可判定（无成品）")
        self.assertEqual(b5["validReviews"], 0)

    def test_qualified_requires_all_three(self):
        task = mk_task(case="M17", blind_valid=False, digital=True, req_ok=True)
        q = se._qualified_block(task)
        self.assertEqual(q["status"], "不可判定（缺盲评）")
        self.assertIsNone(q["qualified"])
        self.assertTrue(q["machinePass"])
        task["blind"] = se._blind_block({**task, "runId": "r1", "_spec": {"names": BLIND_ACCEPTABLE_SUBJECTS["M17"]}},
                                        {"tasks": [{"runId": "r1", "reviews": [
                                            {"reviewer": "P1", "subject": "歌剧院", "aesthetic": 4},
                                            {"reviewer": "P2", "subject": "悉尼歌剧院", "aesthetic": 4},
                                            {"reviewer": "P3", "subject": "悉尼歌剧院", "aesthetic": 4}]}]})
        q2 = se._qualified_block(task)
        self.assertEqual((q2["qualified"], q2["status"]), (True, "合格"))
        task["requirement"]["requirementTierOk"] = False
        self.assertEqual(se._qualified_block(task)["status"], "不合格")
        task["requirement"]["requirementTierOk"] = True
        task["digital"]["ok"] = False
        self.assertEqual(se._qualified_block(task)["status"], "不合格")
        undelivered = mk_task(case="M11", delivered=False)
        self.assertEqual(se._qualified_block(undelivered)["status"], "不合格（未交付）")
        unverified = mk_task(case="R01", unverified=True)
        self.assertEqual(se._qualified_block(unverified)["status"], "不适用（路线未验证）")


class UsageCostMediaTest(unittest.TestCase):
    def _run(self, rid="r1"):
        return {"runId": rid, "mode": "fast", "drawAttempts": [{"request": 1}],
                "timeline": [{"phase": "init", "ended": 0.0},
                             {"phase": "plan", "started": 0.0}, {"phase": "plan", "ended": 3.0}],
                "usage": {"calls": 3, "requests": 4, "known": True,
                          "promptTokens": 1000, "completionTokens": 2000, "reasoningTokens": 500,
                          "cachedTokens": 0, "totalTokens": 3000,
                          "listCost": 0.02, "costKnown": True, "costSource": "usage.billing.list_cost",
                          "costCurrency": None}}

    def test_route_a_no_media_cost_known_from_usage(self):
        runs = {"r1": {"record": self._run(), "path": None}}
        attempts = [{"runId": "r1", "mode": "fast", "elapsedS": 100.0}]
        media = se._media_of(runs, attempts, "A", {})
        self.assertEqual(media["image"]["status"], "not_applicable")
        self.assertEqual(media["mesh"]["status"], "not_applicable")
        usage, cost = se._usage_cost_of(attempts, runs, media, "A", {})
        self.assertEqual(usage["status"], "known")
        self.assertEqual((usage["totalTokens"], usage["listCost"]), (3000, 0.02))
        self.assertEqual(cost["status"], "known")
        self.assertEqual(cost["total"], 0.02)
        self.assertEqual(cost["components"]["image"]["status"], "not_applicable")

    def test_route_d_builder_meta_media_and_unknown_image_cost(self):
        meta = {"route": "D", "builderMeta": [
            {"media": {"requestCount": 1, "elapsedS": 113.0, "cost": None, "costKnown": False,
                       "costSource": None, "referenceImagePath": "artifacts/media/ref.png",
                       "usage": {"prompt_tokens": 38, "completion_tokens": 343, "total_tokens": 381}}},
            {"media": {"requestCount": 0, "elapsedS": 0.0, "cost": None, "costKnown": False,
                       "reused": True, "referenceImagePath": None, "usage": None}}],
                "attempts": [{"outcome": "accepted"}]}
        run = self._run()
        run["routeExperiment"] = meta
        runs = {"r1": {"record": run, "path": None}}
        attempts = [{"runId": "r1", "mode": "fast", "elapsedS": 200.0}]
        media = se._media_of(runs, attempts, "D", meta)
        self.assertEqual(media["image"]["requests"], 1)            # 第二次复用图不重复计数
        self.assertEqual(media["image"]["elapsedS"], 113.0)
        self.assertFalse(media["image"]["costKnown"])
        self.assertIsNone(media["image"]["cost"])
        self.assertEqual(media["image"]["referenceImages"], ["artifacts/media/ref.png"])
        self.assertEqual(media["image"]["usage"]["total_tokens"], 381)
        usage, cost = se._usage_cost_of(attempts, runs, media, "D", meta)
        self.assertEqual(usage["status"], "known")
        self.assertEqual(cost["status"], "partial")               # LLM 已知、图像未知 → 总额未知
        self.assertIsNone(cost["total"])
        self.assertEqual(cost["components"]["llm"]["status"], "known")
        self.assertEqual(cost["components"]["image"]["status"], "unknown")
        self.assertTrue(any("不按 0" in n for n in cost["notes"]))
        self.assertTrue(any("未知" in n or "不完整" in n for n in cost["notes"]))

    def test_route_d_known_image_cost_sums_total(self):
        meta = {"route": "D", "builderMeta": [
            {"media": {"requestCount": 1, "elapsedS": 10.0, "cost": 0.05, "costKnown": True,
                       "costSource": "usage.billing.list_cost", "referenceImagePath": "ref.png"}}]}
        run = self._run()
        run["routeExperiment"] = meta
        runs = {"r1": {"record": run, "path": None}}
        attempts = [{"runId": "r1", "mode": "fast", "elapsedS": 10.0}]
        media = se._media_of(runs, attempts, "D", meta)
        _usage, cost = se._usage_cost_of(attempts, runs, media, "D", meta)
        self.assertEqual(cost["status"], "known")
        self.assertEqual(cost["total"], 0.07)

    def test_route_e_unverified_not_counted_as_failure(self):
        meta = {"route": "E", "status": "unverified", "verified": False,
                "media": {"requestCount": 0, "elapsedS": 0.0, "cost": None, "costKnown": False},
                "notes": "无文本→3D Mesh 服务"}
        run = self._run()
        run["routeExperiment"] = meta
        runs = {"r1": {"record": run, "path": None}}
        attempts = [{"runId": "r1", "mode": "fast", "elapsedS": 1.0}]
        media = se._media_of(runs, attempts, "E", meta)
        self.assertEqual(media["routeStatus"], "unverified")
        self.assertEqual(media["mesh"]["status"], "unverified")
        self.assertEqual(media["mesh"]["requests"], 0)
        _usage, cost = se._usage_cost_of(attempts, runs, media, "E", meta)
        self.assertEqual(cost["components"]["image"]["status"], "unverified")
        self.assertEqual(cost["components"]["mesh"]["status"], "unverified")
        self.assertIsNone(cost["total"])

    def test_llm_calls_fallback_and_fallback_attempts_sum(self):
        # 仅 llmCalls（无 usage 摘要）→ 自行汇总 tokens/cost
        calls = [{"model": "m", "outcome": "ok", "requests": 1,
                  "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30,
                            "billing": {"list_cost": 0.01}}},
                 {"model": "m", "outcome": "ok", "requests": 2,
                  "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10,
                            "billing": {"list_cost": 0.02}}}]
        run = {"runId": "r1", "mode": "fidelity", "drawAttempts": [{"request": 1}],
               "timeline": [{"phase": "plan", "started": 0.0}, {"phase": "plan", "ended": 2.0}],
               "llmCalls": calls}
        runs = {"r1": {"record": run, "path": None}}
        attempts = [{"runId": "r1", "mode": "fidelity", "elapsedS": 50.0}]
        media = se._media_of(runs, attempts, "A", {})
        usage, cost = se._usage_cost_of(attempts, runs, media, "A", {})
        self.assertEqual(usage["status"], "known")
        self.assertEqual(usage["totalTokens"], 40)
        self.assertEqual(usage["requests"], 3)
        self.assertEqual(usage["listCost"], 0.03)
        self.assertEqual(cost["status"], "known")
        # 保底：两次尝试各自 usage 相加；draw 请求按各尝试最大值相加
        r1 = self._run("r1")
        r2 = self._run("r2")
        r2["mode"] = "fast"
        r2["drawAttempts"] = [{"request": 1}, {"request": 2}]
        runs2 = {"r1": {"record": r1, "path": None}, "r2": {"record": r2, "path": None}}
        attempts2 = [{"runId": "r1", "mode": "fidelity", "elapsedS": 100.0},
                     {"runId": "r2", "mode": "fast", "elapsedS": 40.0}]
        reqs = se._requests_of(attempts2, runs2, ["r1", "r2"], "fidelity", "A", {})
        self.assertEqual(reqs["draw"], 3)
        media2 = se._media_of(runs2, attempts2, "A", {})
        usage2, cost2 = se._usage_cost_of(attempts2, runs2, media2, "A", {})
        self.assertEqual(usage2["totalTokens"], 6000)
        self.assertEqual(cost2["total"], 0.04)
        # 某次尝试缺 run 记录 → 请求/用量不完整，不冒充总量
        attempts3 = attempts2 + [{"runId": "r3", "mode": "fast", "elapsedS": 1.0}]
        reqs3 = se._requests_of(attempts3, runs2, ["r1", "r2", "r3"], "fidelity", "A", {})
        self.assertIsNone(reqs3["draw"])
        usage3, cost3 = se._usage_cost_of(attempts3, runs2, media2, "A", {})
        self.assertEqual(usage3["status"], "partial")
        self.assertIsNone(cost3["total"])


class SummaryAndComparisonTest(unittest.TestCase):
    def test_summary_denominators_qualified_and_cost_unknown(self):
        tasks = [
            mk_task(case="M17", bricks=300, req_ok=True, category="pass", machine_pass=True),
            mk_task(case="M09", bricks=47, req_ok=False, parts_ok=True, category="scale_only_fail",
                    machine_pass=False),
            mk_task(case="M11", delivered=False, digital=False, req_ok=False, parts_ok=False,
                    category="undelivered", machine_pass=False),
        ]
        s = se._summarize_tasks(tasks)
        self.assertEqual((s["total"], s["delivered"], s["scored"]), (3, 2, 3))
        self.assertEqual(s["digitalAssemblable"]["count"], 2)
        self.assertEqual(s["requirementRestored"]["count"], 1)
        self.assertEqual(s["partsGeometryPass"]["count"], 2)
        self.assertEqual(s["requirementBreakdown"]["scale_only_fail"], 1)
        self.assertEqual(s["requirementBreakdown"]["undelivered"], 1)
        self.assertEqual(s["qualified"]["status"], "不可判定（缺盲评）")
        self.assertIsNone(s["qualified"]["count"])
        self.assertEqual(s["qualified"]["knownFailures"], 1)
        self.assertEqual(s["qualified"]["undetermined"], 2)  # M17 与 M09 均已交付但缺盲评
        self.assertEqual(s["blind"]["status"], "待盲评/不可判定")
        self.assertEqual(s["blind"]["aestheticValidN"], 0)
        self.assertIsNone(s["blind"]["aestheticMedian"])
        self.assertEqual(s["cost"]["status"], "unknown")
        self.assertIsNone(s["cost"]["total"])
        self.assertEqual(s["machinePass"]["count"], 1)
        # 盲评齐全后才判合格数
        for t in tasks[:2]:
            t["blind"].update({"valid": True, "executed": True, "status": "已盲评",
                               "subjectRecognized": True, "aestheticMedian": 4.0, "aestheticScores": [4, 4, 4]})
            t["qualified"].update({"qualified": t["qualified"]["machinePass"], "status": "合格" if t["qualified"]["machinePass"] else "不合格"})
        s2 = se._summarize_tasks(tasks)
        self.assertEqual(s2["qualified"]["status"], "可判定")
        self.assertEqual(s2["qualified"]["count"], 1)
        self.assertEqual(s2["blind"]["validTasks"], 2)
        self.assertEqual(s2["blind"]["subjectRecognized"], 2)

    def test_route_unverified_excluded_from_scoring(self):
        tasks = [mk_task(case="M01", route="A"),
                 mk_task(case="M01", route="E", unverified=True, delivered=False, digital=False,
                         req_ok=False, parts_ok=False, category="undelivered", machine_pass=False)]
        env = {"routes": ["A", "E"]}
        s = se.build_summary(tasks, env, expected_routes=["A", "E"])
        self.assertEqual(s["overall"]["total"], 2)
        self.assertEqual(s["overall"]["scored"], 1)
        self.assertEqual(s["overall"]["unverifiedExcluded"], 1)
        self.assertEqual(s["routes"]["E"]["status"], "未验证")
        self.assertEqual(s["routes"]["E"]["unverifiedTasks"], 1)
        self.assertEqual(s["routes"]["A"]["status"], "已运行")
        # 计划了但未产生任务的路线记为未运行/未验证
        s2 = se.build_summary([mk_task(case="M01", route="A")], {"routes": ["A", "D"]})
        self.assertEqual(s2["routes"]["D"]["status"], "未运行/未验证")

    def test_comparison_and_decision_preconditions_without_blind(self):
        base = [mk_task(case="M01", route="A", bricks=100, req_ok=True, qualified=None),
                mk_task(case="M02", route="A", bricks=80, req_ok=True, qualified=None),
                mk_task(case="M03", route="A", bricks=50, req_ok=False, parts_ok=True,
                        category="scale_only_fail", machine_pass=False, qualified=None),
                mk_task(case="R01", route="A", bricks=160, req_ok=True, qualified=None),
                mk_task(case="R02", route="A", bricks=140, req_ok=True, qualified=None)]
        cand = [mk_task(case="M01", route="B", bricks=100, req_ok=True, qualified=None, elapsed=90.0),
                mk_task(case="M02", route="B", bricks=80, req_ok=True, qualified=None, elapsed=90.0),
                mk_task(case="M03", route="B", bricks=100, req_ok=True, qualified=None, elapsed=90.0),
                mk_task(case="R01", route="B", bricks=320, req_ok=True, qualified=None, elapsed=90.0),
                mk_task(case="R02", route="B", bricks=280, req_ok=True, qualified=None, elapsed=90.0)]
        tasks = base + cand
        env = {"routes": ["A", "B"]}
        s = se.build_summary(tasks, env, expected_routes=["A", "B"])
        self.assertEqual([c["scope"] for c in s["comparisons"]], ["M", "R", "all"])
        comp = s["comparisons"][0]
        self.assertEqual(comp["delta"]["digital"], 0)
        self.assertEqual(comp["delta"]["requirement"], 1)
        self.assertEqual(comp["delta"]["machinePass"], 1)
        pre = comp["decisionPreconditions"]
        self.assertTrue(pre["applicable"])
        cond = pre["conditions"]
        self.assertEqual(cond["qualifiedGainAtLeast3"]["status"], "不可判定（缺盲评或盲评不完整）")
        self.assertIsNone(cond["qualifiedGainAtLeast3"]["pass"])
        self.assertTrue(cond["digitalNonDecrease"]["pass"])
        self.assertTrue(cond["noNewIntegrityFailures"]["pass"])
        self.assertEqual(cond["costWithin120Pct"]["status"], "不可判定（成本未知/不完整）")
        self.assertEqual(pre["overall"], "不可判定（缺盲评）")
        r_comp = s["comparisons"][1]
        self.assertEqual(r_comp["left"]["route"], "A")
        self.assertEqual(r_comp["pairs"], 2)
        # 基线 fast vs fidelity（同路线）不套用路线决策门槛
        same_route = se._build_comparisons(
            [mk_task(case="M01", route="A", mode="fast"), mk_task(case="M01", route="A", mode="fidelity")],
            {"A|fast": {"M01": mk_task(case="M01", route="A", mode="fast")},
             "A|fidelity": {"M01": mk_task(case="M01", route="A", mode="fidelity")}})
        self.assertFalse(same_route[0]["decisionPreconditions"]["applicable"])

    def test_decision_preconditions_with_blind_and_known_cost(self):
        cases = ["M01", "M02", "M03", "M04"]
        base, cand = [], []
        for i, case in enumerate(cases):
            base.append(mk_task(case=case, route="A", bricks=100, req_ok=True, digital=True,
                                blind_valid=True, subject_recognized=True, qualified=(i < 2),
                                cost_status="known", cost_total=0.1, elapsed=100.0))
            cand.append(mk_task(case=case, route="B", bricks=100, req_ok=True, digital=True,
                                blind_valid=True, subject_recognized=True, qualified=True,
                                cost_status="known", cost_total=0.1, elapsed=110.0))
        tasks = base + cand
        s = se.build_summary(tasks, {"routes": ["A", "B"]})
        comp = [c for c in s["comparisons"] if c["scope"] == "M"][0]
        pre = comp["decisionPreconditions"]
        cond = pre["conditions"]
        self.assertEqual(cond["qualifiedGainAtLeast3"]["status"], "可判定")
        self.assertEqual(cond["qualifiedGainAtLeast3"]["gain"], 2)
        self.assertEqual(cond["qualifiedGainAtLeast3"]["verdict"], "差 1 件（需复核）")
        self.assertEqual(cond["costWithin120Pct"]["status"], "可判定")
        self.assertTrue(cond["costWithin120Pct"]["pass"])
        self.assertTrue(cond["p50Within120Pct"]["pass"])
        self.assertEqual(pre["overall"], "存在未满足或不可判定条件")
        # 路线初筛（6 题）门槛是“合格数高于同期 A”：传 --min-qualified-gain 1 即 gain=2 达标
        s2 = se.build_summary(tasks, {"routes": ["A", "B"]}, min_gain=1)
        cond2 = [c for c in s2["comparisons"] if c["scope"] == "M"][0]["decisionPreconditions"]["conditions"]
        self.assertTrue(cond2["qualifiedGainAtLeast3"]["pass"])
        self.assertEqual(cond2["qualifiedGainAtLeast3"]["threshold"], 1)


@unittest.skipUnless(HAS_PAIRED, "缺少历史 40 臂 artifacts（公开/干净检出跳过历史回归）")
class HistoricalRoundRegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report, cls.tasks = se.build_report(PAIRED, default_route="A")
        cls.by_key = {(t["case"], t["arm"]): t for t in cls.tasks}

    def test_round_counts_match_historical_acceptance_report(self):
        """历史 40 臂回归：记录内断言（旧断言）与当前冻结断言复算分开核对。

        2026-12-15 测量修订（M 断言 m-assert-v1-225033b67986）修正了有反例的测量误判，
        历史记录内 requirement 通过仍为 10（旧断言原判），当前冻结断言复算为 14；
        差异 4 例（M05-fast、M05-fidelity、M12-fast、M13-fidelity）属测量修正翻转，
        在 dataQuality.assertionReplayMismatches 中单列，不计产品收益。
        """
        s = self.report["summary"]["overall"]
        self.assertEqual(self.report["label"], "mode20-frozen")
        self.assertEqual(len(self.tasks), 40)
        self.assertEqual((s["total"], s["delivered"]), (40, 39))
        self.assertEqual(s["digitalAssemblable"]["count"], 37)      # M02-fast/M14-fidelity 门禁重放未过 + M11-fast 未交付
        self.assertEqual(s["requirementRestored"]["count"], 14)     # 当前冻结断言复算（含测量修订）；快速 8 + 高保真 6
        self.assertEqual(s["requirementRestored"]["evaluated"], 39)
        self.assertEqual(s["requirementBreakdown"]["pass"], 14)
        self.assertEqual(s["requirementBreakdown"]["scale_only_fail"], 5)
        self.assertEqual(s["requirementBreakdown"]["shape_fail"], 20)
        self.assertEqual(s["requirementBreakdown"]["undelivered"], 1)
        self.assertEqual(s["targetScale"]["met"], 25)               # 快速 14 + 高保真 11
        self.assertEqual(s["targetScale"]["evaluated"], 39)
        self.assertEqual(s["qualified"]["status"], "不可判定（缺盲评）")
        self.assertIsNone(s["qualified"]["count"])
        self.assertEqual(s["blind"]["validTasks"], 0)
        self.assertEqual(s["blind"]["pendingTasks"], 39)
        self.assertEqual(s["blind"]["undeliveredTasks"], 1)
        self.assertEqual(s["cost"]["status"], "unknown")
        self.assertIsNone(s["cost"]["total"])
        self.assertEqual(s["usage"]["knownTasks"], 0)
        groups = {(g["group"], g["mode"]): g for g in self.report["summary"]["groups"]}
        # 当前冻结断言复算（测量修订后）：M05-fast / M05-fidelity / M12-fast / M13-fidelity 翻转
        self.assertEqual(groups[("M-简单", "fast")]["requirementRestored"]["count"], 5)
        self.assertEqual(groups[("M-简单", "fidelity")]["requirementRestored"]["count"], 4)
        self.assertEqual(groups[("M-复杂", "fast")]["requirementRestored"]["count"], 3)
        self.assertEqual(groups[("M-复杂", "fidelity")]["requirementRestored"]["count"], 2)
        for g in groups.values():
            self.assertEqual(g["qualified"]["status"], "不可判定（缺盲评）")
            self.assertEqual(g["route"], "A")
        self.assertEqual({t["routeSource"] for t in self.tasks}, {"round_override"})
        # 记录内断言 vs 当前复算的 4 例差异单列为断言重放不一致（测量修正翻转），不伪装成无异常
        self.assertEqual(self.report["summary"]["dataQuality"]["assertionReplayMismatches"],
                         ["M05:fast", "M05:fidelity", "M12:fast", "M13:fidelity"])
        self.assertEqual(self.report["summary"]["dataQuality"]["anomalies"],
                         ["断言重放结果与记录内断言不一致（以重放结果为准，已标注）"])

    def test_measurement_revision_flips_single_listed(self):
        """测量修订翻转单列：历史记录旧断言通过 10 题，当前冻结断言复算 14 题，翻转 4 例可逐项核对。"""
        recorded_pass = sorted(t["case"] + ":" + t["arm"] for t in self.tasks
                               if t["assertion"].get("recordedAssertionOk") is True)
        fresh_pass = sorted(t["case"] + ":" + t["arm"] for t in self.tasks
                            if t["assertion"].get("freshAssertionOk") is True)
        flips = sorted(t["case"] + ":" + t["arm"] for t in self.tasks
                       if t["assertion"].get("recordedPresent")
                       and t["assertion"].get("recordedAssertionOk") != t["assertion"].get("freshAssertionOk"))
        self.assertEqual(len(recorded_pass), 10)
        self.assertEqual(len(fresh_pass), 14)
        self.assertEqual(flips, ["M05:fast", "M05:fidelity", "M12:fast", "M13:fidelity"])
        # 翻转只影响需求判定，不影响交付/数字可拼装记录
        for key in flips:
            case, arm = key.split(":")
            task = self.by_key[(case, arm)]
            self.assertTrue(task["delivered"])
            self.assertTrue(task["requirement"]["requirementTierOk"])
            self.assertTrue(task["assertion"]["replayMatch"] is False)

    def test_mode_elapsed_and_paired_comparison_match_report(self):
        comparisons = self.report["summary"]["comparisons"]
        self.assertEqual(len(comparisons), 1)  # 只有 M 组时不再重复输出 all 范围
        comp = comparisons[0]
        self.assertEqual((comp["left"]["armKey"], comp["right"]["armKey"]), ("A|fast", "A|fidelity"))
        self.assertEqual(comp["scope"], "M")
        self.assertEqual(comp["pairs"], 20)
        self.assertEqual(comp["elapsed"]["left"]["p50"], 167.4)
        self.assertEqual(comp["elapsed"]["left"]["p90"], 301.77)
        self.assertEqual(comp["elapsed"]["right"]["p50"], 525.3)
        self.assertEqual(comp["elapsed"]["right"]["p90"], 860.87)
        self.assertEqual(comp["elapsed"]["pairedDiffMedian"], 326.2)
        self.assertEqual(comp["delta"]["requirement"], -2)  # 当前断言复算：快速 8 vs 高保真 6
        self.assertFalse(comp["decisionPreconditions"]["applicable"])
        overall = self.report["summary"]["overall"]
        self.assertEqual(overall["timings"]["endToEnd"]["n"], 40)
        self.assertEqual(overall["timings"]["attempts"]["fallbackUsed"], 0)

    def test_trial_three_tasks_and_roles(self):
        m17 = self.by_key[("M17", "fast")]
        m09 = self.by_key[("M09", "fast")]
        m11 = self.by_key[("M11", "fast")]
        # 成功：数字可拼装 + 需求全过；缺盲评 → 合格不可判定，机器两项通过
        self.assertTrue(m17["delivered"] and m17["digital"]["ok"])
        self.assertTrue(m17["requirement"]["requirementTierOk"])
        self.assertEqual(m17["requirement"]["category"], "pass")
        self.assertEqual(m17["targetBlock"]["actual"], 322)
        self.assertEqual(m17["targetBlock"]["ratio"], 1.2385)
        self.assertAlmostEqual(m17["targetBlock"]["absError"], 62 / 260, places=5)
        self.assertTrue(m17["targetBlock"]["thresholdMet"])
        self.assertFalse(m17["targetBlock"]["within20Pct"])
        self.assertEqual(m17["qualified"]["status"], "不可判定（缺盲评）")
        self.assertIsNone(m17["qualified"]["qualified"])
        self.assertTrue(m17["qualified"]["machinePass"])
        self.assertEqual(m17["timings"]["endToEndS"], 148.8)
        self.assertEqual((m17["requests"]["draw"], m17["requests"]["review"], m17["requests"]["revise"]), (2, 0, 0))
        self.assertEqual(m17["cost"]["status"], "unknown")
        # 仅块数不达标：造型/部位/几何通过、门槛未过
        self.assertTrue(m09["delivered"] and m09["digital"]["ok"])
        self.assertFalse(m09["requirement"]["requirementTierOk"])
        self.assertTrue(m09["requirement"]["partsGeometryOk"])
        self.assertEqual(m09["requirement"]["category"], "scale_only_fail")
        self.assertTrue(m09["requirement"]["scaleErrors"][0].startswith("需求达标档：实际零件 47 "))
        self.assertEqual(m09["targetBlock"]["ratio"], 0.47)
        self.assertFalse(m09["targetBlock"]["thresholdMet"])
        self.assertEqual(m09["qualified"]["status"], "不可判定（缺盲评）")
        self.assertFalse(m09["qualified"]["machinePass"])
        # 未交付：判不合格、不编造视觉分与费用
        self.assertFalse(m11["delivered"])
        self.assertEqual(m11["outcome"], "failed")
        self.assertEqual(m11["failure"]["kind"], "disconnected")
        self.assertEqual(m11["qualified"]["status"], "不合格（未交付）")
        self.assertIs(m11["qualified"]["qualified"], False)
        self.assertFalse(m11["digital"]["evaluated"])
        self.assertEqual(m11["blind"]["status"], "不可判定（无成品）")
        self.assertIsNone(m11["targetBlock"]["actual"])
        self.assertEqual(m11["timings"]["endToEndS"], 530.1)
        self.assertEqual(m11["requests"]["draw"], 3)

    def test_gate_replay_failures_are_digital_failures(self):
        for key in (("M02", "fast"), ("M14", "fidelity")):
            task = self.by_key[key]
            self.assertTrue(task["delivered"])
            self.assertFalse(task["digital"]["ok"])
            self.assertFalse(task["digital"]["checks"]["final_gate_replay"]["ok"])
            self.assertTrue(task["digital"]["checks"]["unified_validation"]["ok"])
            self.assertFalse(task["qualified"]["machinePass"])

    def test_trial_markdown_reproducible_and_citable(self):
        md = se.render_trial_markdown(self.report, self.tasks)
        self.assertEqual(md, se.render_trial_markdown(self.report, self.tasks))
        for needle in ("成功：M17 悉尼歌剧院", "仅块数不达标：M09 小飞机", "未交付：M11 中世纪城堡",
                       "不可判定（缺盲评）", "机器两项同时满足（数字+需求）",
                       "实际 322 / 目标 260", "实际 47 / 目标 100", "盲评：**本轮未执行**",
                       "证据定位（文件:行号", "→ L"):
            self.assertIn(needle, md)
        self.assertRegex(md, r"`\"bricks\": 322` → L\d+")
        self.assertRegex(md, r"`\"bricks\": 47` → L\d+")
        self.assertIn("47 / 目标 100 = 0.47", md)
        self.assertIn("已知不合格 1 件（M11）", md)
        self.assertIn("待盲评 2 件（M17、M09）", md)
        self.assertNotIn("合格 1/3\n", md)  # 合格数不得在盲评前给出

    def test_blind_file_partial_marks_incomplete_not_qualified(self):
        blind = {"reviewers": 3, "tasks": [{"runId": "2dbc5283", "reviews": [
            {"reviewer": "P1", "subject": "歌剧院", "aesthetic": 4},
            {"reviewer": "P2", "subject": "悉尼歌剧院", "aesthetic": 5},
            {"reviewer": "P3", "subject": "贝壳歌剧院", "aesthetic": 4}]}]}
        report, tasks = se.build_report(PAIRED, default_route="A", blind=blind)
        m17 = [t for t in tasks if t["case"] == "M17" and t["arm"] == "fast"][0]
        self.assertTrue(m17["blind"]["valid"])
        self.assertTrue(m17["blind"]["subjectRecognized"])
        self.assertEqual(m17["blind"]["aestheticMedian"], 4.0)
        self.assertEqual(m17["qualified"]["status"], "合格")
        self.assertIs(m17["qualified"]["qualified"], True)
        m09 = [t for t in tasks if t["case"] == "M09" and t["arm"] == "fast"][0]
        self.assertEqual(m09["blind"]["status"], "待盲评/不可判定")
        self.assertIsNone(m09["qualified"]["qualified"])
        overall = report["summary"]["overall"]
        self.assertEqual(overall["blind"]["validTasks"], 1)
        self.assertEqual(overall["blind"]["subjectRecognized"], 1)
        self.assertEqual(overall["blind"]["aestheticMedian"], 4.0)
        self.assertEqual(overall["blind"]["aestheticValidN"], 1)
        self.assertEqual(overall["qualified"]["status"], "不可判定（盲评不完整）")
        self.assertIsNone(overall["qualified"]["count"])

    def test_load_blind_invalid_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "bad.json")
            json.dump({"tasks": "oops"}, open(p, "w", encoding="utf-8"))
            with self.assertRaises(SystemExit):
                se.load_blind(p)
            self.assertIsNone(se.load_blind(None))


# 无内部历史 artifacts（公开/干净检出）时不收集历史证据回归类（避免静默跳过；其余用例照常运行）
if not HAS_PAIRED:
    globals().pop("HistoricalRoundRegressionTest", None)


if __name__ == "__main__":
    unittest.main()
