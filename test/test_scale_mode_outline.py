# -*- coding: utf-8 -*-
"""回归测试：§4.4 双模式材料必须附「等尺寸轮廓对照」（需求 §4.3 明确要求、§4.4 按 §4.3 评审）。

真实缺口（2026-12-19 自检发现）：`tools/scale_mode_views.py` 只产出成品图与左右映射，
**不出等尺寸轮廓对照图**，其 `review-sheet.json` 也没有 `outlineEqualImage` 字段；
而 `tools/scale_ai_review.py` 是靠 `pair["outlineEqualImage"]` 附轮廓图的
→ §4.4 的 AI 代评与真人评审**都拿不到轮廓对照**，
评审者无法按「同一 px/体素 比例」判断精细度（§4.3 正是为此要求轮廓对照）。

本测试锁三条：
  1. 评审表条目在有轮廓图时必须带上 `outlineEqualImage` / `outlineOverlayImage`；
  2. 没有轮廓图时不得凭空造字段；
  3. `build()` 必须调用 `_emit_outline` 出图（AST 断言，锁住接线）。
"""
import ast
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import scale_mode_views as smv  # noqa: E402

SRC = os.path.join(ROOT, "tools", "scale_mode_views.py")


def _pair(with_outline=True):
    pair = {
        "pairId": "pair-001", "requirement": "一座小型两层房",
        "left": {"image": "_anon/pair-001-L.png", "mode": "fast"},
        "right": {"image": "_anon/pair-001-R.png", "mode": "fidelity"},
    }
    if with_outline:
        pair["outlineEqual"] = "_anon/outline/pair-001-equal.png"
        pair["outlineOverlay"] = "_anon/outline/pair-001-overlay.png"
    return pair


class ModeOutlineTest(unittest.TestCase):
    """§4.4 材料的等尺寸轮廓对照。"""

    def test_review_items_include_outline_images(self):
        items = smv._review_pair_items([_pair(True)])
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["outlineEqualImage"],
                         "../_anon/outline/pair-001-equal.png")
        self.assertEqual(item["outlineOverlayImage"],
                         "../_anon/outline/pair-001-overlay.png")

    def test_review_items_omit_outline_when_absent(self):
        items = smv._review_pair_items([_pair(False)])
        self.assertNotIn("outlineEqualImage", items[0])
        self.assertNotIn("outlineOverlayImage", items[0])
        self.assertIn("leftImage", items[0])

    def test_build_emits_outline(self):
        with open(SRC, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=SRC)
        build_fn = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "build":
                build_fn = node
                break
        self.assertIsNotNone(build_fn, "未找到 scale_mode_views.build")
        calls = []
        for node in ast.walk(build_fn):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "_emit_outline":
                calls.append(func.attr)
        self.assertTrue(calls,
                        "build() 必须调用 _emit_outline 出等尺寸轮廓对照图"
                        "（否则 §4.4 材料缺 §4.3 要求的轮廓对照）")


if __name__ == "__main__":
    unittest.main()
