# -*- coding: utf-8 -*-
"""匿名对照材料的**布局契约**回归测试。

真实缺陷（2026-12-19 自检发现）：`tools/run_round3_analysis.py` 读 manifest / 匿名评审表
时用的路径少了一层 `views/`，而写盘方 `tools/scale_outline.py` / `tools/scale_mode_views.py`
写在 `<out>/views/` 之下。结果是一键分析链里的「AI 代评（§4.3）」「揭晓与分栏统计（§4.3）」
「双模式揭晓（§4.4）」「规模效应（§4.1）」四步会因「未找到文件」**被静默跳过**，
门槛判定随之缺证据，却不会报错——是最难发现的一类失败。

修复方式：读写共用 `tools.scale_outline.material_layout` 这一份真源。
本测试锁定该契约：写盘方**实际落盘位置** ≡ 读盘方**期望位置**。

注：测试用「空轮次」跑 `build()`（0 对、不触发渲染），因此既不依赖大体积产物，也不耗时。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import run_round3_analysis as r3a  # noqa: E402
from tools import scale_mode_views as smv  # noqa: E402
from tools import scale_outline as so  # noqa: E402


class MaterialLayoutContractTest(unittest.TestCase):
    """写盘方与读盘方必须落在同一套路径上。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcode-layout-test-")
        self.empty_round = os.path.join(self.tmp, "empty-round")
        os.makedirs(self.empty_round, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_layout_lives_under_views_subdir(self):
        layout = so.material_layout(os.path.join(self.tmp, "out"))
        views = os.path.join(os.path.abspath(self.tmp), "out", "views")
        self.assertEqual(layout["viewsDir"], views)
        self.assertEqual(layout["manifest"], os.path.join(views, "manifest.json"))
        self.assertEqual(layout["reviewSheet"],
                         os.path.join(views, "review", "review-sheet.json"))
        self.assertEqual(layout["anonDir"], os.path.join(views, "_anon"))
        self.assertEqual(layout["outlineDir"], os.path.join(views, "_anon", "outline"))

    def test_outline_writes_exactly_at_layout_paths(self):
        out_dir = os.path.join(self.tmp, "out")
        layout = so.material_layout(out_dir)
        manifest = so.build("version", out_dir, cases=["M01"], modes=["fast"],
                            old_round=self.empty_round, new_round=self.empty_round)
        self.assertTrue(os.path.isfile(layout["manifest"]), "manifest 必须落在布局约定处")
        self.assertTrue(os.path.isfile(layout["reviewSheet"]), "评审表必须落在布局约定处")
        # manifest 内部登记的路径也要与布局一致（评审工具按它核对口径）。
        # manifest["paths"] 存的是相对仓库根的路径（跨盘符时回退绝对路径），比较前按同一口径还原；
        # 不能直接拿相对路径和绝对路径比（Linux 同盘符下 relpath 会成功，CI 上曾因此失败）。
        self.assertEqual(os.path.normpath(os.path.join(ROOT, manifest["paths"]["manifest"])),
                         os.path.normpath(layout["manifest"]))
        self.assertEqual(os.path.normpath(os.path.join(ROOT, manifest["paths"]["reviewSheet"])),
                         os.path.normpath(layout["reviewSheet"]))

    def test_mode_views_writes_exactly_at_layout_paths(self):
        out_dir = os.path.join(self.tmp, "out")
        layout = so.material_layout(out_dir)
        smv.build(self.empty_round, out_dir, cases=["M01"])
        self.assertTrue(os.path.isfile(layout["manifest"]),
                        "§4.4 双模式 manifest 必须落在布局约定处")
        self.assertTrue(os.path.isfile(layout["reviewSheet"]),
                        "§4.4 双模式评审表必须落在布局约定处")

    def test_analysis_reads_where_writers_write(self):
        """读盘方期望路径 ≡ 写盘方实际落盘路径（本次修复的核心断言）。"""
        out_dir = os.path.join(self.tmp, "analysis")
        # 写盘方按一键分析链的目录约定落盘
        so.build("version", os.path.join(out_dir, "views-version"),
                 cases=["M01"], modes=["fast"],
                 old_round=self.empty_round, new_round=self.empty_round)
        so.build("size", os.path.join(out_dir, "views-size"),
                 full_round=self.empty_round, half_round=self.empty_round)
        so.build("mode", os.path.join(out_dir, "views-mode"),
                 cases=["M01"], modes=["fast"], round_dir=self.empty_round)
        smv.build(self.empty_round, os.path.join(out_dir, "mode-accept"),
                  cases=["M01"])

        mats = r3a.expected_materials(out_dir)
        for key in ("versionManifest", "versionSheet", "sizeManifest",
                    "modeOutlineManifest", "modeManifest", "modeSheet"):
            self.assertTrue(os.path.isfile(mats[key]),
                            "%s 指向的文件不存在：一键分析链会静默跳过该步骤（%s）"
                            % (key, mats[key]))
        # 读盘期望值必须与写盘布局逐字相符（不只是「文件碰巧存在」）
        self.assertEqual(mats["versionManifest"],
                         so.material_layout(os.path.join(out_dir, "views-version"))["manifest"])
        self.assertEqual(mats["modeManifest"],
                         so.material_layout(os.path.join(out_dir, "mode-accept"))["manifest"])
        self.assertEqual(mats["sizeManifest"],
                         so.material_layout(os.path.join(out_dir, "views-size"))["manifest"])

    def test_expected_materials_keys_are_stable(self):
        """读盘方需要的材料清单不得少项（少一项 = 对应门槛缺证据）。"""
        mats = r3a.expected_materials(os.path.join(self.tmp, "analysis"))
        self.assertEqual(sorted(mats.keys()),
                         sorted(["versionManifest", "versionSheet", "sizeManifest",
                                 "modeOutlineManifest", "modeManifest", "modeSheet"]))
        for key, value in mats.items():
            self.assertTrue(value.endswith(".json"), "%s 应指向 JSON 文件" % key)


if __name__ == "__main__":
    unittest.main()
