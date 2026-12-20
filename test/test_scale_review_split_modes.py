# -*- coding: utf-8 -*-
"""§4.4 双模式揭晓的回归测试：模式配对必须还原出「胜方模式」。

真实缺陷（2026-12-19 自检发现）：`tools/scale_review_split.py` 原来只认 manifest 的
`leftSide` / `rightSide`（版本语义），而 §4.4 的模式配对用的是 `leftMode` /
`rightMode`。于是模式配对的「胜方版本」恒为 None，所有非平局对被**误记为负场**——
§4.4 的门槛判定会完全失真（实测第 1 轮数据：20 组里 17 组被误记为负，焦点侧胜场恒为 0）。

本测试锁定三条：
  1. 模式配对：winner=left/right 能还原成正确的模式侧；
  2. 版本配对：原有 leftSide/rightSide 语义不受影响；
  3. 左右归属取不到时必须判「未答」，**不得**当成负场（那会把胜负记反）。
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import scale_review_split as srs  # noqa: E402


class ModePairingRevealTest(unittest.TestCase):
    """模式配对的左右归属与胜方还原。"""

    def test_mode_pairing_reveals_winner_mode(self):
        pair = {"pairId": "pair-001", "case": "M01", "mode": "fidelity",
                "leftMode": "fidelity", "rightMode": "fast"}
        status, winner, side, _reason, _detail = srs._judge({"winner": "left"}, pair)
        self.assertEqual(status, "已评审")
        self.assertEqual(winner, "left")
        self.assertEqual(side, "fidelity", "左侧是 fidelity，胜方版本必须是 fidelity")

        status, _winner, side, _r, _d = srs._judge({"winner": "right"}, pair)
        self.assertEqual(status, "已评审")
        self.assertEqual(side, "fast")

        status, _winner, side, _r, _d = srs._judge({"winner": "tie"}, pair)
        self.assertEqual(status, "已评审")
        self.assertEqual(side, "tie")

    def test_mode_pairing_from_nested_left_right_mode(self):
        """manifest 只在 left.mode / right.mode 里给模式时同样要能还原。"""
        pair = {"pairId": "pair-002", "case": "M02",
                "left": {"mode": "fast"}, "right": {"mode": "fidelity"}}
        _status, _winner, side, _r, _d = srs._judge({"winner": "right"}, pair)
        self.assertEqual(side, "fidelity")

    def test_version_pairing_unchanged(self):
        """版本配对（leftSide/rightSide）语义不受影响。"""
        pair = {"pairId": "P01", "case": "M01", "mode": "fast",
                "leftSide": "new", "rightSide": "old"}
        _status, _winner, side, _r, _d = srs._judge({"winner": "left"}, pair)
        self.assertEqual(side, "new")
        _status, _winner, side, _r, _d = srs._judge({"winner": "right"}, pair)
        self.assertEqual(side, "old")

    def test_missing_sides_is_unanswered_not_loss(self):
        """左右归属取不到时判「未答」，不得当成负场（否则胜负记反）。"""
        pair = {"pairId": "pair-003", "case": "M03", "mode": "fast"}
        status, winner, side, _r, _d = srs._judge({"winner": "left"}, pair)
        self.assertEqual(status, "未答")
        self.assertIsNone(side)
        self.assertEqual(winner, "left", "原始判定仍要保留，便于披露")

    def test_sides_of_helper(self):
        self.assertEqual(srs._sides_of({"leftSide": "new", "rightSide": "old"}),
                         ("new", "old"))
        self.assertEqual(srs._sides_of({"leftMode": "fast", "rightMode": "fidelity"}),
                         ("fast", "fidelity"))
        self.assertEqual(srs._sides_of({"left": {"mode": "fast"},
                                        "right": {"mode": "fidelity"}}),
                         ("fast", "fidelity"))


if __name__ == "__main__":
    unittest.main()
