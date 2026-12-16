# -*- coding: utf-8 -*-
"""标准测试集清单与审计工具单元测试（方案 01，不调用真实模型、不依赖历史 artifacts）。

覆盖：
- 30 个唯一题号、分组 M-简单10/M-复杂10/R-压力复核10、原文哈希/目标块数冻结一致；
- 盲评可接受主体名称 2–4 个、题内唯一、含规范主体名、覆盖全部 30 题；
- 断言版本 = 断言链路源码逐文件/聚合 SHA-256，文件变化必变、同内容稳定；
- 两项 --audit 的命令/范围/退出码/异常记录（注入假 CLI，避免真实跑 30s 语料审计）；
- 清单写出/复核（--check 等价逻辑）：核心漂移、MD 缺题号、缺审计记录均失败；
- 历史使用记录：R 组已用于历史轮次（有 artifacts 时核对），descHash 不一致会暴露。
"""
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import shape_manifest as sm  # noqa: E402


def fake_runner(module, env_extra=None):
    """假 CLI 审计输出（结构与真实 --audit 输出一致，不触发 30s 语料扫描）。"""
    if module == "tools.e2e_cases_mode20":
        matched = env_extra is not None
        doc = "需求文档表格逐字一致" if matched else "未核对需求文档（文档不可用）"
        cmd = "python -m tools.e2e_cases_mode20 --audit" + ("（LEGO_REQUIREMENT_DOC=…）" if matched else "")
        return {"command": cmd, "module": module, "exitCode": 0,
                "stdout": f"案例 20 例；档位 {{'简单': 10, '复杂': 10}}；{doc}\n"
                          "ID 连续、desc 非空、冻结哈希稳定、目标块数与原文一致；审计通过",
                "stderr": "", "stdoutLines": 2, "docMatches": matched}
    return {"command": "python -m tools.e2e_cases_r --audit", "module": module, "exitCode": 0,
            "stdout": "基准语料：历史需求 541 条、模型名称/特征 25762 条、既有案例池 64 例\n\n"
                      "[OK] R01 螺旋壳蜗牛（含约）：主题与历史语料/案例池无冲突\n"
                      "共 10 例，冲突 0 例；冻结哈希与目标块数自检通过",
            "stderr": "", "stdoutLines": 4, "docMatches": None,
            "scope": {"historyDescs": 541, "historyNames": 25762, "casePool": 64},
            "conflicts": 0, "conflictIds": [], "cleanBaseline": False}


class ManifestCasesTest(unittest.TestCase):
    def setUp(self):
        self.manifest = sm.build_manifest(include_audit=False)
        self.cases = self.manifest["cases"]

    def test_30_unique_ids_and_groups(self):
        ids = [c["id"] for c in self.cases]
        self.assertEqual(len(ids), 30)
        self.assertEqual(len(set(ids)), 30)
        self.assertEqual(ids, [f"M{i:02d}" for i in range(1, 21)] + [f"R{i:02d}" for i in range(1, 11)])
        groups = {}
        for c in self.cases:
            groups[c["group"]] = groups.get(c["group"], 0) + 1
        self.assertEqual(groups, {"M-简单": 10, "M-复杂": 10, "R-压力复核": 10})
        self.assertEqual(self.manifest["summary"]["total"], 30)
        self.assertEqual(self.manifest["caseSetId"], "shape-bench-30-v1")
        self.assertEqual(self.manifest["frozenOn"], "2026-12-15")

    def test_desc_hash_and_target_frozen(self):
        for c in self.cases:
            self.assertTrue(c["descFrozenMatch"], c["id"])
            self.assertTrue(c["targetFrozenMatch"], c["id"])
            self.assertEqual(len(c["descSha256"]), 64)
            self.assertGreaterEqual(c["targetBlocks"], 60, c["id"])
            self.assertEqual(c["targetTolerance"], 0.5)
        manual = [c for c in self.cases if c["id"] == "M01"][0]
        import hashlib
        self.assertEqual(manual["descSha256"],
                         hashlib.sha256(manual["desc"].encode("utf-8")).hexdigest())

    def test_blind_subject_names_2_to_4(self):
        self.assertEqual(set(sm.BLIND_ACCEPTABLE_SUBJECTS), {c["id"] for c in self.cases})
        for c in self.cases:
            names = c["blindAcceptableSubjects"]
            self.assertTrue(2 <= len(names) <= 4, c["id"])
            self.assertEqual(len(set(names)), len(names), c["id"])
            self.assertIn(c["subject"], names, c["id"])
            self.assertTrue(all(len(n) >= 2 for n in names), c["id"])
            self.assertNotIn("未执行", "".join(names))
        self.assertFalse(self.manifest["blindReview"]["executed"])
        self.assertIn("本轮未执行", self.manifest["blindReview"]["status"])

    def test_checks_all_resolvable(self):
        versions = self.manifest["assertionVersions"]
        self.assertEqual(sm._check_manifest_structure(self.cases, versions), [])
        for c in self.cases:
            self.assertTrue(c["requireParts"], c["id"])
            self.assertTrue(c["checks"], c["id"])
            self.assertEqual(c["assertionVersion"], versions[c["set"]]["id"])
        self.assertEqual(versions["M"]["id"], versions["M"]["id"])
        self.assertNotEqual(versions["M"]["id"], versions["R"]["id"])

    def test_core_fields_reference_assertion_version(self):
        m_ids = {c["assertionVersion"] for c in self.cases if c["set"] == "M"}
        r_ids = {c["assertionVersion"] for c in self.cases if c["set"] == "R"}
        self.assertEqual(m_ids, {self.manifest["assertionVersions"]["M"]["id"]})
        self.assertEqual(r_ids, {self.manifest["assertionVersions"]["R"]["id"]})
        for kind in ("M", "R"):
            meta = self.manifest["assertionVersions"][kind]
            self.assertEqual(meta["algorithm"], "sha256")
            self.assertEqual(len(meta["aggregateSha256"]), 64)
            self.assertEqual(meta["fileCount"], len(meta["files"]))
            self.assertIn("tools/e2e_assert_mode20.py" if kind == "M" else "tools/e2e_assert_r.py",
                          meta["files"])
            self.assertTrue(meta["id"].startswith(kind.lower() + "-assert-v1-"))

    def test_manifest_is_deterministic(self):
        again = sm.build_manifest(include_audit=False)
        self.assertEqual(json.dumps(self.manifest, ensure_ascii=False, sort_keys=True),
                         json.dumps(again, ensure_ascii=False, sort_keys=True))


class AssertionVersionTest(unittest.TestCase):
    def test_version_changes_when_assertion_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for rel in sm.ASSERT_M_FILES:
                src = os.path.join(ROOT, rel)
                dst = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(src, dst)
            v1 = sm.compute_assertion_version("M", root=tmp)
            v2 = sm.compute_assertion_version("M", root=tmp)
            self.assertEqual(v1["id"], v2["id"])
            self.assertEqual(v1["aggregateSha256"], v2["aggregateSha256"])
            target = os.path.join(tmp, "tools/e2e_assert_mode20.py")
            with open(target, "a", encoding="utf-8") as f:
                f.write("\n# 断言变更模拟\n")
            v3 = sm.compute_assertion_version("M", root=tmp)
            self.assertNotEqual(v1["id"], v3["id"])
            self.assertNotEqual(v1["aggregateSha256"], v3["aggregateSha256"])
            self.assertNotEqual(v1["files"]["tools/e2e_assert_mode20.py"],
                                v3["files"]["tools/e2e_assert_mode20.py"])
            self.assertEqual(v1["files"]["tools/e2e_assert.py"], v3["files"]["tools/e2e_assert.py"])

    def test_unknown_kind_and_missing_file(self):
        with self.assertRaises(ValueError):
            sm.compute_assertion_version("X")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                sm.compute_assertion_version("M", root=tmp)


class AuditAndCheckTest(unittest.TestCase):
    def test_audit_records_two_cli_and_anomalies(self):
        audit = sm.build_audit(cli_runner=fake_runner)
        self.assertTrue(audit["ok"])
        self.assertEqual(audit["m"]["cli"]["exitCode"], 0)
        if sm.REQUIREMENT_DOC:  # 私有部署配置了需求文档时才补跑逐字核对；公开检出无内部文档
            self.assertEqual(audit["m"]["cliWithRequirementDoc"]["exitCode"], 0)
        else:
            self.assertIsNone(audit["m"]["cliWithRequirementDoc"])
        self.assertEqual(audit["r"]["cli"]["exitCode"], 0)
        self.assertEqual(audit["r"]["parsed"]["corpus"]["descs"], 541)
        self.assertEqual(audit["r"]["parsed"]["conflicts"], [])
        self.assertEqual(audit["scope"]["M"]["cases"], 20)
        self.assertEqual(audit["scope"]["R"]["cases"], 10)
        # 默认 M --audit 未核对需求文档 → 必须如实记为异常并说明补跑
        self.assertTrue(any("LEGO_REQUIREMENT_DOC" in a for a in audit["anomalies"]))
        self.assertEqual(audit["m"]["moduleAudit"]["docMatches"], None)
        # 有历史 R 产物时必须声明 R 组已用于历史实验
        if audit["historicalUsage"]["R"]["rounds"]:
            self.assertTrue(any("R01–R10 已用于历史实验轮次" in a for a in audit["anomalies"]))
            self.assertTrue(any("20261114-ab" in r for r in audit["historicalUsage"]["R"]["rounds"]))

    def test_audit_fails_when_r_conflict_or_cli_error(self):
        def bad_r(module, env_extra=None):
            out = fake_runner(module, env_extra)
            if "e2e_cases_r" in module:
                out = dict(out, exitCode=1, conflicts=1, conflictIds=["R02"],
                           stdout=out["stdout"].replace("[OK] R01", "[冲突] R02 伞盖水母（含约）：\n   - 与历史需求撞题\n[OK] R01"))
            return out
        audit = sm.build_audit(cli_runner=bad_r)
        self.assertFalse(audit["ok"])
        self.assertTrue(any("R 审计冲突" in a for a in audit["anomalies"]))

    def test_write_and_check_roundtrip_and_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            jp, mp = os.path.join(tmp, "m.json"), os.path.join(tmp, "m.md")
            manifest = sm.build_manifest(include_audit=True, cli_runner=fake_runner)
            sm.write_manifest(manifest, jp, mp)
            audio = sm.check_manifest(jp, mp, run_audits=True, cli_runner=fake_runner)
            self.assertTrue(audio["ok"], audio["problems"])
            self.assertEqual(audio["caseCount"], 30)
            # 清单确定性：同输入两次写出字节一致
            jp2, mp2 = os.path.join(tmp, "m2.json"), os.path.join(tmp, "m2.md")
            sm.write_manifest(sm.build_manifest(include_audit=True, cli_runner=fake_runner), jp2, mp2)
            self.assertEqual(open(jp, "rb").read(), open(jp2, "rb").read())
            self.assertEqual(open(mp, "rb").read(), open(mp2, "rb").read())
            # 篡改目标块数 → 失败
            bad = copy.deepcopy(manifest)
            bad["cases"][0]["targetBlocks"] = 999
            with open(jp, "w", encoding="utf-8") as f:
                json.dump(bad, f, ensure_ascii=False)
            res = sm.check_manifest(jp, mp, run_audits=False)
            self.assertFalse(res["ok"])
            self.assertTrue(any("targetBlocks" in p for p in res["problems"]))
            # 缺 audit 段 → 失败
            bad2 = sm.core_view(manifest)
            with open(jp, "w", encoding="utf-8") as f:
                json.dump(bad2, f, ensure_ascii=False)
            self.assertFalse(sm.check_manifest(jp, mp, run_audits=False)["ok"])
            # MD 缺题号 → 失败
            sm.write_manifest(manifest, jp, mp)
            text = open(mp, encoding="utf-8").read().replace("M17", "X17")
            open(mp, "w", encoding="utf-8").write(text)
            res = sm.check_manifest(jp, mp, run_audits=False)
            self.assertFalse(res["ok"])
            self.assertTrue(any("缺少题号" in p for p in res["problems"]))
            # R 审计冲突时 --check 失败
            def bad_r(module, env_extra=None):
                out = fake_runner(module, env_extra)
                return dict(out, exitCode=1, conflicts=1, conflictIds=["R02"]) if "e2e_cases_r" in module else out
            sm.write_manifest(manifest, jp, mp)
            res = sm.check_manifest(jp, mp, run_audits=True, cli_runner=bad_r)
            self.assertFalse(res["ok"])
            self.assertTrue(any("R 组 --audit 未通过" in p for p in res["problems"]))

    def test_markdown_contains_freeze_facts(self):
        manifest = sm.build_manifest(include_audit=True, cli_runner=fake_runner)
        md = sm.render_markdown(manifest)
        for c in manifest["cases"]:
            self.assertIn(c["id"], md)
            self.assertIn(c["descSha256"], md)
            self.assertIn(c["assertionVersion"], md)
            for name in c["blindAcceptableSubjects"]:
                self.assertIn(name, md)
        self.assertIn("盲评：**本轮未执行**", md)
        self.assertIn("R01–R10 已用于历史实验轮次" if manifest["audit"]["historicalUsage"]["R"]["rounds"]
                      else "R 组历史运行轮次", md)
        self.assertIn("LEGO_REQUIREMENT_DOC", md)
        self.assertIn("--check", md)


if __name__ == "__main__":
    unittest.main()
