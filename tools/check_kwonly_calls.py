# -*- coding: utf-8 -*-
"""静态检查：把**位置实参**传给 **keyword-only 形参**的调用点（会直接抛 TypeError）。

这类错误只在特定分支或开关路径触发时，普通回归与旧行为臂都看不出来，运行期却必然抛
TypeError。本检查扫描 `legogod/` 全包，把位置实参个数超过可接受个数的调用点报出来，
可作为提交前的静态回归（见 test/test_kwonly_call_sites.py）。

用法：
    python -m tools.check_kwonly_calls [-v]
"""
from __future__ import annotations

import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _module_files(pkg_dir):
    for dirpath, _dirs, files in os.walk(pkg_dir):
        if "__pycache__" in dirpath:
            continue
        for name in sorted(files):
            if name.endswith(".py"):
                yield os.path.join(dirpath, name)


def _safe_rel(path):
    """相对仓库根的路径；跨盘符时退回绝对路径（不要在这里抛异常）。"""
    try:
        return os.path.relpath(path, ROOT)
    except ValueError:
        return path


def _funcs_with_kwonly(tree):
    """收集本模块内定义的、含 keyword-only 形参的函数：name -> [(max_positional, kwonly_names, line)]。"""
    out = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args = node.args
        n_pos = len(args.posonlyargs) + len(args.args)
        kwonly = [a.arg for a in args.kwonlyargs]
        # *args accepts extra positional arguments without binding keyword-only parameters.
        if kwonly and args.vararg is None:
            out.setdefault(node.name, []).append((n_pos, set(kwonly), node.lineno))
    return out


def scan(pkg_dir=None, verbose=False):
    pkg_dir = pkg_dir or os.path.join(ROOT, "legogod")
    problems = []
    for path in _module_files(pkg_dir):
        rel = _safe_rel(path)
        try:
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            tree = ast.parse(source, filename=path)
        except (OSError, SyntaxError) as exc:
            problems.append((rel, 0, "parse_error", str(exc)))
            continue

        # 1) 本模块内定义 → 本模块内调用（同名函数）
        local = _funcs_with_kwonly(tree)
        # 2) 跨模块：from .x import y / import x as y 后调用
        aliases = {}
        imported = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    aliases[alias.asname or alias.name] = (node.module or "", alias.name)
                    imported[alias.asname or alias.name] = (node.module or "", alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    aliases[alias.asname or alias.name.split(".")[0]] = ("", alias.name)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Name):
                continue
            for max_pos, kwonly, def_line in local.get(func.id, []):
                if len(node.args) > max_pos:
                    problems.append((rel, node.lineno, "positional_overflow",
                                     "%s() 位置实参 %d > 可接受 %d（keyword-only: %s）"
                                     % (func.id, len(node.args), max_pos,
                                        ", ".join(sorted(kwonly)))))
            # `from .x import f` 之后直接调用 f(...)
            if func.id in imported:
                mod_name, orig_name = imported[func.id]
                target = os.path.join(pkg_dir, (mod_name or "").replace(".", os.sep) + ".py")
                if os.path.isfile(target):
                    try:
                        with open(target, encoding="utf-8") as fh:
                            other = ast.parse(fh.read(), filename=target)
                    except (OSError, SyntaxError):
                        other = None
                    if other is not None:
                        for max_pos, kwonly, def_line in (
                                _funcs_with_kwonly(other).get(orig_name, [])):
                            if len(node.args) > max_pos:
                                problems.append((rel, node.lineno, "positional_overflow",
                                                 "%s() 位置实参 %d > 可接受 %d"
                                                 "（keyword-only: %s）"
                                                 % (func.id, len(node.args), max_pos,
                                                    ", ".join(sorted(kwonly)))))
    if verbose:
        for rel, line, kind, detail in problems:
            print("%s:%s  %s  %s" % (rel, line, kind, detail))
    return problems


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    verbose = "-v" in argv
    problems = scan(verbose=verbose)
    if problems:
        print("发现 %d 处「位置实参传给 keyword-only 形参」的调用点：" % len(problems))
        for rel, line, kind, detail in problems:
            print("  %s:%s  %s  %s" % (rel, line, kind, detail))
        return 1
    print("PASS：legogod/ 全包未发现「位置实参传给 keyword-only 形参」的调用点")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
