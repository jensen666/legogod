"""Draw retries remain independent of the fixed revision budgets."""
import os
import unittest
from unittest import mock

from legogod import draw_budget, fallback, workflow


class DynamicDrawEnvTest(unittest.TestCase):
    """LEGOGOD_DYNAMIC_DRAW_BUDGET 开关：默认开，off/0/false/no 关闭。"""

    def _enabled(self, value):
        if value is None:
            with mock.patch.dict(os.environ):
                os.environ.pop(draw_budget.ENV_DYNAMIC_DRAW, None)
                return draw_budget.dynamic_draw_enabled()
        with mock.patch.dict(os.environ, {draw_budget.ENV_DYNAMIC_DRAW: value}):
            return draw_budget.dynamic_draw_enabled()

    def test_default_enabled(self):
        self.assertTrue(self._enabled(None))

    def test_disabled_values(self):
        for value in ("off", "0", "false", "no", "OFF", "False"):
            self.assertFalse(self._enabled(value), value)

    def test_other_values_keep_enabled(self):
        for value in ("on", "1", "true", "yes"):
            self.assertTrue(self._enabled(value), value)

    def test_fixed_limits_and_request_history(self):
        chain = workflow._Chain("test")
        chain.counts.update(revise_class1=1, revise_class2=2)
        chain.quota_requests.update(class1=2, class2=5)
        state, mode = fallback.quota_fields(chain)
        self.assertEqual(mode, "fixed")
        self.assertEqual(state["class1"], {"limit": 2, "accepted": 1, "requests": 2})
        self.assertEqual(state["class2"], {"limit": 2, "accepted": 2, "requests": 5})
        self.assertEqual(fallback.quota_fields(chain), (state, mode))


if __name__ == "__main__":
    unittest.main()
