# -*- coding: utf-8 -*-
"""回归测试：「位置实参传给 keyword-only 形参」这一类必然抛 TypeError 的调用。

真实缺陷（2026-12-19 第 3 轮真实 E2E 现场抓到，第 3 轮 old/new 臂因此作废重跑）：
`legogod/workflow_ops.py::apply_ops_revision` 里
    scale_detail.feedback_text(chain, scale_violations, base_rev, allow_redraw=True)
把 `base_rev` **位置**传给 `scale_detail.feedback_text` 的 keyword-only 形参
`base_revision` → 运行时
    TypeError: feedback_text() takes 2 positional arguments but 3 positional
    arguments (and 1 keyword-only argument) were given
该路径**只在规模开关打开且触发算子级修订时**才走 → 旧臂（开关关）完全看不出来，
只有真实 E2E 能暴露；而且表现为「内部异常」，极易被误读成模型或端点问题。

本测试锁三条：
  1. `legogod/` 全包不得存在「位置实参 > 可接受个数」的调用点（静态扫描）；
  2. 规模反馈的调用点必须以 **关键字** 传 `base_revision`（AST 断言，定位到具体行）；
  3. 负向对照：同样的位置传法**必须**抛 TypeError（证明前两条不是空断言）。
"""
import ast
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import check_kwonly_calls as kw  # noqa: E402

WORKFLOW_OPS = os.path.join(ROOT, "legogod", "workflow_ops.py")
SCALE_DETAIL = os.path.join(ROOT, "legogod", "scale_detail.py")


class KwOnlyCallSiteTest(unittest.TestCase):
    """位置实参 → keyword-only 形参 的调用点全包清零。"""

    def test_package_has_no_violating_call_sites(self):
        problems = kw.scan()
        self.assertEqual(
            problems, [],
            "以下调用点把位置实参传给 keyword-only 形参（运行期必抛 TypeError）：\n%s"
            % "\n".join("%s:%s %s %s" % p for p in problems))

    def test_variadic_args_do_not_bind_keyword_only_parameters(self):
        tree = ast.parse("def recipe(name, *boxes, root=False): pass\n"
                         "def fixed(name, *, root=False): pass\n")
        self.assertEqual(kw._funcs_with_kwonly(tree), {"fixed": [(1, {"root"}, 2)]})

    def test_scale_feedback_call_site_uses_keyword(self):
        """规模反馈的调用点必须用关键字传 base_revision。"""
        with open(WORKFLOW_OPS, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=WORKFLOW_OPS)
        found = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "feedback_text"):
                continue
            if not (isinstance(func.value, ast.Name)
                    and func.value.id == "scale_detail"):
                continue
            found = True
            kw_names = {kw.arg for kw in node.keywords if kw.arg}
            self.assertIn("base_revision", kw_names,
                          "workflow_ops.py:%d 的 scale_detail.feedback_text 必须用关键字传 "
                          "base_revision（位置传法会抛 TypeError）" % node.lineno)
        self.assertTrue(found, "未找到 scale_detail.feedback_text 的调用点（测试前提失效）")

    def test_scanner_detects_a_synthetic_violation(self):
        """负向对照：扫描器本身必须能发现「位置实参 > 可接受个数」的调用点。

        没有这条，扫描器停用（永远返回空）时测试仍会绿——M3 变异就是这么蒙混过去的。
        """
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp(prefix="mcode-kwonly-")
        try:
            pkg = os.path.join(tmp, "pkg")
            os.makedirs(pkg)
            with open(os.path.join(pkg, "mod_a.py"), "w", encoding="utf-8") as fh:
                fh.write("def f(a, b, *, c=1):\n    return a + b + c\n")
            with open(os.path.join(pkg, "mod_b.py"), "w", encoding="utf-8") as fh:
                fh.write("from .mod_a import f\n\n\ndef g():\n    return f(1, 2, 3)\n")
            problems = kw.scan(pkg_dir=pkg)
            self.assertTrue(problems,
                            "扫描器必须能发现 from-import 后直接调用的违规点：%s" % problems)
            with open(os.path.join(pkg, "mod_c.py"), "w", encoding="utf-8") as fh:
                fh.write("import mod_a\n\n\ndef g():\n    return mod_a.f(1, 2, 3)\n")
            self.assertTrue(kw.scan(pkg_dir=pkg), "扫描器必须能发现模块属性调用的违规点")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_positional_form_really_raises(self):
        """负向对照：位置传法必须抛 TypeError（证明上面两条不是空断言）。"""
        from legogod import scale_detail
        with open(SCALE_DETAIL, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=SCALE_DETAIL)
        sig = None
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "feedback_text":
                sig = node
                break
        self.assertIsNotNone(sig, "scale_detail.feedback_text 不存在")
        kwonly = {a.arg for a in sig.args.kwonlyargs}
        self.assertIn("base_revision", kwonly,
                      "前提失效：base_revision 已不是 keyword-only")
        with self.assertRaises(TypeError):
            scale_detail.feedback_text(None, [], "r001")


if __name__ == "__main__":
    unittest.main()
