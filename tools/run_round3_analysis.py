# -*- coding: utf-8 -*-
"""第 3 轮（修复后）真实 E2E 数据到齐后的一键验收判定。

把 §4.1 / §4.2 / §4.3 / §4.4 需要的分析链按依赖顺序串成一条：
  逐题指标 → 断言离线复核 → 新旧配对门槛 → 体量复算 → 规模对照(§4.1)
  → 匿名对照材料(§4.3/§4.4/§4.1) → 可选 AI 代评 → 揭晓与分栏统计 → 冻结清单核对

单步失败不中断整条链：每一步的退出码与输出摘要都落进日志，最后统一汇总。
AI 代评会消耗模型端点配额，默认**不跑**（--with-ai 才跑）。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
ART = os.path.join(ROOT, "artifacts", "e2e-20")
PY = sys.executable

# 匿名材料的读写布局共用同一份真源（tools.scale_outline.material_layout）：
# 写盘在 tools/scale_outline / tools/scale_mode_views，读盘在这里。
from tools.scale_outline import material_layout  # noqa: E402


def run(step, cmd, log_fh):
    started = time.time()
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          env=dict(os.environ, PYTHONIOENCODING="utf-8",
                                   PYTHONPATH=ROOT))
    tail = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else ""))
    tail = [ln for ln in tail.splitlines() if ln.strip()]
    log_fh.write("=" * 70 + "\n")
    log_fh.write("[%s] exit=%d (%.1fs)\n$ %s\n" % (step, proc.returncode,
                                                     time.time() - started,
                                                     " ".join(cmd)))
    log_fh.write("\n".join(tail[-40:]) + "\n")
    log_fh.flush()
    print("[%s] exit=%d (%.1fs)" % (step, proc.returncode, time.time() - started))
    for ln in tail[-6:]:
        print("    " + ln[:160])
    return proc.returncode


def expected_materials(out_dir):
    """一键分析链**读**匿名材料时用到的路径（与写盘方共用同一份真源）。

    写盘方：tools.scale_outline（version / size / mode 三种配对）
            tools.scale_mode_views（§4.4 双模式）
    读盘方：本模块。两者必须完全一致，否则相关步骤会被「未找到文件」静默跳过。
    """
    out_dir = os.path.abspath(out_dir)
    version_out = os.path.join(out_dir, "views-version")
    size_out = os.path.join(out_dir, "views-size")
    mode_out = os.path.join(out_dir, "views-mode")
    mode_accept_out = os.path.join(out_dir, "mode-accept")
    return {
        "versionManifest": material_layout(version_out)["manifest"],
        "versionSheet": material_layout(version_out)["reviewSheet"],
        "sizeManifest": material_layout(size_out)["manifest"],
        "modeOutlineManifest": material_layout(mode_out)["manifest"],
        "modeManifest": material_layout(mode_accept_out)["manifest"],
        "modeSheet": material_layout(mode_accept_out)["reviewSheet"],
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="第 3 轮数据到齐后的一键验收判定")
    ap.add_argument("--suffix", default="20261219c")
    ap.add_argument("--with-ai", action="store_true", help="额外跑 AI 盲评（消耗端点配额）")
    ap.add_argument("--cases", default="M01-M20")
    args = ap.parse_args(argv)

    old = os.path.join(ART, "%s-scale-old" % args.suffix)
    new = os.path.join(ART, "%s-scale-new" % args.suffix)
    half = os.path.join(ART, "%s-scale-half" % args.suffix)
    out = os.path.join(ART, "%s-analysis" % args.suffix)
    os.makedirs(out, exist_ok=True)
    log_path = os.path.join(out, "analysis.log")
    log_fh = io.open(log_path, "w", encoding="utf-8", newline="\n")

    results = []

    def step(name, cmd):
        results.append((name, run(name, cmd, log_fh)))

    # 1) 逐题指标（三臂）
    for tag, rdir in (("old", old), ("new", new), ("half", half)):
        step("round_report:%s" % tag,
             [PY, "-m", "tools.scale_round_report", "--round", rdir,
              "--json", os.path.join(out, "scale-summary-%s.json" % tag)])

    # 2) 断言离线复核（跑批内联断言 ≡ 离线重算）
    for tag, rdir in (("old", old), ("new", new), ("half", half)):
        step("assert_eval:%s" % tag,
             [PY, "-m", "tools.scale_assert_eval", "--round", rdir, "--check-inline"])

    # 3) 新旧配对与 §4.2 门槛判定
    pair_json = os.path.join(out, "scale-pair-report.json")
    step("pair_report:4.2",
         [PY, "-m", "tools.scale_pair_report", "--old", old, "--new", new,
          "--half", half, "--json", pair_json])

    # 4) 体量复算（体素/块、填充率、1×1 占比）
    for tag, rdir in (("old", old), ("new", new), ("half", half)):
        step("measure:%s" % tag,
             [PY, "-m", "tools.scale_measure", "--round", rdir,
              "--json", os.path.join(out, "scale-measure-%s.json" % tag)])

    # 5) §4.1 规模对照（半目标 vs 全目标）
    step("half_compare:4.1",
         [PY, "-m", "tools.scale_half_compare", "--full", new, "--half", half,
          "--json", os.path.join(out, "scale-half-compare.json")])

    # 6) 匿名对照材料（等尺寸轮廓对照）
    v_out = os.path.join(out, "views-version")
    step("outline:version:4.3",
         [PY, "-m", "tools.scale_outline", "--pairing", "version",
          "--old-round", old, "--new-round", new, "--out", v_out,
          "--cases", args.cases])
    s_out = os.path.join(out, "views-size")
    #    pairing=size 的题对来自冻结清单 tools.e2e_cases_scale.SCALE_PAIRS，
    #    --cases 对该 pairing 不生效（不传，避免造成「只跑了 S16-S18」的错觉）。
    step("outline:size:4.1",
         [PY, "-m", "tools.scale_outline", "--pairing", "size",
          "--full-round", new, "--half-round", half, "--out", s_out])
    m_out = os.path.join(out, "views-mode")
    step("outline:mode:4.4",
         [PY, "-m", "tools.scale_outline", "--pairing", "mode",
          "--round", new, "--out", m_out, "--cases", args.cases])

    # 7) §4.4 双模式配对材料
    step("mode_views:4.4",
         [PY, "-m", "tools.scale_mode_views", "--round", new,
          "--out", os.path.join(out, "mode-accept"), "--cases", args.cases,
          "--pair-report", pair_json])

    # 8) 可选 AI 代评（消耗端点配额，默认不跑）
    #    产物根在 <out>/views/ 下：manifest / review/review-sheet.json / _anon/
    #    （路径写错会让 AI 代评与揭晓步骤被静默跳过——这是本脚本此前的一处真实缺陷）
    mats = expected_materials(out)
    v_manifest = mats["versionManifest"]
    v_sheet = mats["versionSheet"]
    m_manifest = mats["modeManifest"]
    m_sheet = mats["modeSheet"]
    ai_json = os.path.join(out, "ai-review-old-new.json")
    ai_mode_json = os.path.join(out, "ai-review-mode.json")
    if args.with_ai:
        if os.path.isfile(v_sheet):
            step("ai_review:4.3",
                 [PY, "-m", "tools.scale_ai_review", "--review-sheet", v_sheet,
                  "--out", ai_json,
                  "--cache", os.path.join(out, "ai-review-cache.json")])
        else:
            print("[ai_review:4.3] 跳过：未找到匿名评审表 %s" % v_sheet)
        if os.path.isfile(m_sheet):
            step("ai_review:4.4",
                 [PY, "-m", "tools.scale_ai_review", "--review-sheet", m_sheet,
                  "--out", ai_mode_json,
                  "--cache", os.path.join(out, "ai-review-mode-cache.json")])
        else:
            print("[ai_review:4.4] 跳过：未找到双模式匿名评审表 %s" % m_sheet)

    # 9) 揭晓与分栏统计（AI / 真人分开记录）
    if os.path.isfile(v_manifest):
        cmd = [PY, "-m", "tools.scale_review_split", "--manifest", v_manifest,
               "--focus-side", "new", "--gate-min", "0.65",
               "--json", os.path.join(out, "review-split.json"),
               "--md", os.path.join(out, "review-split.md")]
        if os.path.isfile(ai_json):
            cmd += ["--ai-review", ai_json]
        step("review_split:4.3", cmd)
    else:
        print("[review_split:4.3] 跳过：未找到 manifest %s" % v_manifest)

    # 9b) §4.4 双模式揭晓与分栏统计（焦点侧 = 高保真）
    if os.path.isfile(m_manifest):
        cmd = [PY, "-m", "tools.scale_review_split", "--manifest", m_manifest,
               "--focus-side", "fidelity",
               "--json", os.path.join(out, "review-split-mode.json"),
               "--md", os.path.join(out, "review-split-mode.md")]
        if os.path.isfile(ai_mode_json):
            cmd += ["--ai-review", ai_mode_json]
        step("review_split:4.4", cmd)
    else:
        print("[review_split:4.4] 跳过：未找到 manifest %s" % m_manifest)

    size_manifest = mats["sizeManifest"]
    if os.path.isfile(size_manifest):
        step("size_effect:4.1",
             [PY, "-m", "tools.scale_size_effect", "--full-round", new,
              "--half-round", half, "--outline-manifest", size_manifest,
              "--json", os.path.join(out, "size-effect.json"),
              "--md", os.path.join(out, "size-effect.md")])

    # 10) 冻结清单核对
    step("shape_manifest:check", [PY, "-m", "tools.shape_manifest", "--check"])

    log_fh.write("=" * 70 + "\n")
    ok = sum(1 for _, c in results if c == 0)
    log_fh.write("汇总：%d/%d 步成功\n" % (ok, len(results)))
    for name, code in results:
        log_fh.write("  %-24s exit=%d\n" % (name, code))
    log_fh.close()
    print("=" * 60)
    print("分析完成：%d/%d 步成功，日志 %s" % (ok, len(results),
                                             os.path.relpath(log_path, ROOT)))
    for name, code in results:
        if code != 0:
            print("  !! %s exit=%d" % (name, code))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
