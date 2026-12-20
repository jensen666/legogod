# -*- coding: utf-8 -*-
"""20 例复杂造型 · 浏览器真实 LLM 端到端运行器（Playwright Chromium）。

真实链路（无 mock、无夹具注入）：
  浏览器打开 Web 工坊 → 逐字填入案例需求 → 点击「开始拼装」→ 浏览器轮询 /api/job/<id>
  → 等待真实 LLM 规划/画图/评审/修订与 tiler 求解 → 工作台结果条 → 任务详情四 Tab
  （总览横幅 / 3D 工作室 canvas / 拼装步骤 / 运行记录）→ 截图取证 →
  用 tools/e2e_assert_20.py 对 run 记录与最终产物做结果正确性硬断言。

用法：
    python -m tools.e2e_browser_20 --base-url http://127.0.0.1:8600 \
        --out artifacts/e2e-20/20261101-0220 --concurrency 3
    python -m tools.e2e_browser_20 --cases C01 --out artifacts/e2e-20/smoke   # 单例冒烟
    python -m tools.e2e_browser_20 --cases C02-C20 --resume --out <同一目录>
    # 路线对照（方案 05）：M 组主对照用快速模式；R 组不传 --modes（实际模式核对为 fast）
    python -m tools.e2e_browser_20 --cases M01-M20 --modes fast --routes A,B \
        --out artifacts/e2e-20/shape-AB-m
    python -m tools.e2e_browser_20 --cases R01-R10 --routes A,B \
        --out artifacts/e2e-20/shape-AB-r

退出码：所有案例任务成功且断言通过 = 0；有失败/断言不通过 = 1（--allow-failures 时仍返回 0，
用于如实记录探索性批量运行）；基础设施错误（服务不可用/浏览器启动失败）= 2。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import e2e_assert_20  # noqa: E402
from tools.e2e_cases_20 import CASES, all_cases, find_case  # noqa: E402
from tools.e2e_cases_g import all_g_cases, find_g_case  # noqa: E402  G 组独立确认集接线

_ENV_CACHE = {}

# 造型路线对照实验（方案 05）：仅实验模式服务识别该请求头；只注入 POST /api/build。
SHAPE_ROUTE_HEADER = "X-Legogod-Shape-Route"
ROUTE_ARMS = ("A", "B", "C", "D", "E")
_BUILD_URL_RE = re.compile(r"^https?://[^/]+/api/build(?:\?[^#]*)?$")


def case_env_snapshot():
    """单例证据环境快照：实际模型名、HEAD/工作区、几何契约开关（每例必存）。

    只读本地配置与 git 状态，绝不记录 API Key；进程内只计算一次（20 例共享同一快照，
    避免每例重复调用 git）。读取失败时字段记 None 并在 note 里写原因，不抛异常。
    """
    if _ENV_CACHE:
        return dict(_ENV_CACHE)
    snap = {"modelName": os.environ.get("LEGOGOD_MODEL"), "modelConfigured": None,
            "codeHead": None, "codeHeadShort": None, "worktreeDirty": None,
            "geometryContract": None,
            # 跑批器进程自己的环境值：与服务端子进程无关，不能当开关生效证据。
            # LEGOGOD_SCALE_DETAIL 只注入服务端子进程（tools/e2e_round.py::_service_env），
            # 这里读到的永远是跑批器自身的值；服务端实际生效值见逐题 scaleDetailEffective。
            "scaleDetailRunnerEnv": None,
            "scaleDetailRunnerEnvNote": "跑批器进程自身的环境值，不代表服务端生效值；"
                                        "服务端生效值见逐题证据 scaleDetailEffective",
            "shapeImprove": None, "python": sys.version.split()[0],
            "note": None}
    notes = []
    try:
        from legogod.llm import config  # 延迟导入：缺 .env 时不让取证失败
        snap["modelConfigured"] = (config() or {}).get("model")
    except Exception as exc:  # noqa: BLE001
        notes.append(f"模型配置读取失败：{type(exc).__name__}: {exc}")
    for key, args in (("codeHead", ["rev-parse", "HEAD"]),
                      ("codeHeadShort", ["rev-parse", "--short", "HEAD"])):
        try:
            out = subprocess.run(["git"] + args, cwd=ROOT, capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=10)
            snap[key] = out.stdout.strip() if out.returncode == 0 else None
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{key} 读取失败：{type(exc).__name__}: {exc}")
    try:
        # 工作区可能含中文文件名：显式 UTF-8，避免 Windows 默认 GBK 解码在 reader 线程报错
        out = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT,
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=15)
        snap["worktreeDirty"] = bool(out.stdout.strip()) if out.returncode == 0 else None
    except Exception as exc:  # noqa: BLE001
        notes.append(f"工作区状态读取失败：{type(exc).__name__}: {exc}")
    try:
        from legogod.geometry_contract import contract_enabled
        snap["geometryContract"] = "on" if contract_enabled() else "off"
    except Exception as exc:  # noqa: BLE001
        notes.append(f"几何契约开关读取失败：{type(exc).__name__}: {exc}")
    try:
        from legogod.scale_detail import enabled as scale_detail_enabled
        snap["scaleDetailRunnerEnv"] = "on" if scale_detail_enabled() else "off"
    except Exception as exc:  # noqa: BLE001
        notes.append(f"目标规模开关读取失败：{type(exc).__name__}: {exc}")
    try:
        from legogod.shape_improve import enabled as shape_improve_enabled
        snap["shapeImprove"] = "on" if shape_improve_enabled() else "off"
    except Exception as exc:  # noqa: BLE001
        notes.append(f"初稿造型改进开关读取失败：{type(exc).__name__}: {exc}")
    snap["note"] = "；".join(notes) or None
    _ENV_CACHE.update(snap)
    return dict(snap)

ERROR_COLLECTOR_JS = """
window.__e2e = { errors: [], rejections: [] };
window.addEventListener('error', e => {
  window.__e2e.errors.push(String((e && e.message) || (e && e.error) || 'error'));
});
window.addEventListener('unhandledrejection', e => {
  window.__e2e.rejections.push(String((e && e.reason && e.reason.message) || (e && e.reason) || 'rejection'));
});
"""


def _now():
    return datetime.now().strftime("%H:%M:%S")


def log(msg):
    """控制台可能是 GBK。打印失败不得把已经提交的任务打成崩溃。"""
    line = f"[{_now()}] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)


def atomic_write_json(path, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _ratio_text(ratio):
    """目标块数比的展示文本（None 记为未知）。"""
    return f"{ratio:.1%}" if isinstance(ratio, (int, float)) else "未知"


def _tier_fields(result):
    """从单例断言 metrics 取两层复杂度字段（需求达标档/能力回归档/最终门禁）。

    C/H 组的 requirement_tier 是 dict；G 组（tools/e2e_assert_g.py）的
    requirement_tier 是失败项列表，规模字段放在 metrics 顶层，这里做形态兼容。
    """
    metrics = (result.get("assertion") or {}).get("metrics") or {}
    requirement = metrics.get("requirement_tier")
    requirement = requirement if isinstance(requirement, dict) else {}
    regression = metrics.get("regression_tier") or {}
    regression = regression if isinstance(regression, dict) else {}

    def pick(key, flat_key):
        value = requirement.get(key)
        return metrics.get(flat_key) if value is None else value

    requirement_ok = requirement.get("ok")
    if requirement_ok is None and metrics.get("assertion_ok") is not None:
        requirement_ok = metrics.get("assertion_ok")
    return {
        "targetBlocks": pick("target_blocks", "target_blocks"),
        "bricks": pick("bricks", "bricks"),
        "bricksRatio": pick("bricks_ratio", "bricks_ratio"),
        "targetBlocksOk": pick("target_blocks_ok", "target_blocks_ok"),
        "requirementOk": requirement_ok,
        "voxelsPerPiece": regression.get("actual_voxels_per_piece")
        if regression else metrics.get("voxels_per_piece"),
        "baselineVoxelsPerPiece": regression.get("baseline_voxels_per_piece_median"),
        "finalGateSource": metrics.get("final_gate_source"),
        "finalGateOk": metrics.get("final_gate_ok"),
        "versionOverwrites": metrics.get("version_overwrites"),
        "reviewStale": metrics.get("review_stale"),
    }


def fetch_job(page, job_id):
    """浏览器内真实 fetch（同源 /api/job），返回任务快照 dict。"""
    return page.evaluate(
        """async (id) => {
            const r = await fetch('/api/job/' + encodeURIComponent(id), {cache: 'no-store'});
            return await r.json();
        }""", job_id)


def ui_snapshot(page):
    """读取工作台可见状态（标签/耗时/日志行数/实时条/结果条）。"""
    return page.evaluate("""() => {
        const q = s => document.querySelector(s);
        const tag = q('.wb-status [data-tag]');
        const elapsed = q('.wb-status [data-elapsed]');
        const name = q('.wb-status .wb-name');
        const logLines = document.querySelectorAll('.wb-log [data-log] > *').length;
        const live = q('.wb-log .livebar, .wb-log [data-live]');
        const strip = q('.wb-result');
        const stripLink = strip ? strip.querySelector('a') : null;
        return {
            name: name ? name.textContent.trim() : '',
            tag: tag ? tag.textContent.trim() : '',
            elapsed: elapsed ? elapsed.textContent.trim() : '',
            logLines,
            live: live ? (live.textContent || '').trim().slice(0, 120) : '',
            resultStrip: strip ? (strip.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 200) : '',
            resultLink: stripLink ? stripLink.getAttribute('href') : null,
        };
    }""")


def page_errors(page):
    try:
        return page.evaluate("window.__e2e ? {errors: window.__e2e.errors, rejections: window.__e2e.rejections} : null")
    except Exception:  # noqa: BLE001 - 页面崩溃时取不到错误采集器
        return None


def shot(page, path):
    try:
        page.screenshot(path=path, full_page=False)
        return path
    except Exception as exc:  # noqa: BLE001 - 截图失败不应中断整例
        return f"screenshot failed: {exc}"


# ---------------------------------------------------------------- 3D 工作室真实交互
# 需求 §四「必做」第 3 条：真实浏览器必须实际操作 3D 视图并核对产物。
# 原实现只统计 canvas 个数并取前 240 字文本：既没点过任何控件，也无法证明画布已渲染
# （三个 canvas 一直挂在 DOM 里，隐藏面板的也计数），更没读过零件清单与拼装步骤内容。
# 这里改为：清掉 sessionStorage 的工作室状态并 reload，再逐个 tab 真实点击、等画布真的有
# 尺寸、拖拽旋转 + 滚轮缩放、读零件清单表、点「下一步」推进拼装步骤，逐步截图留证。
_STUDIO_TAB_MODEL = '[data-el="tab-model"]'
_STUDIO_TAB_PARTS = '[data-el="tab-parts"]'
_STUDIO_TAB_BUILD = '[data-el="tab-build"]'
_STUDIO_CANVAS_MODEL = '[data-el="canvas-model"]'
_STUDIO_CANVAS_PARTS = '[data-el="canvas-parts"]'
_STUDIO_CANVAS_BUILD = '[data-el="canvas-build"]'
_STUDIO_STEP_CLICKS = 3  # 拼装模拟连点「下一步」的次数：足以证明步号会推进


def _canvas_fingerprint(locator):
    """canvas 渲染指纹（元素截图的字节哈希）。

    WebGL canvas 没开 preserveDrawingBuffer，toDataURL 取不到稳定画面，
    因此改用元素截图的字节哈希：画面变了哈希就会变，可证明「真的渲染了并被操作改变」。
    """
    try:
        data = locator.screenshot()
    except Exception as exc:  # noqa: BLE001 - 截图失败只记原因，不中断取证
        return {"error": str(exc)[:200]}
    return {"bytes": len(data), "hash": hashlib.sha256(data).hexdigest()[:16]}


def _wait_canvas_sized(page, selector, timeout_ms=25000):
    """等 canvas 真的有尺寸。

    只数 canvas 个数不能证明已渲染（隐藏面板里的 canvas 也在 DOM 里），
    这里要求 offsetWidth/offsetHeight 都大于 0，即该面板真的可见并已布局。
    """
    page.wait_for_function(
        """(sel) => {
            const c = document.querySelector(sel);
            return !!c && c.offsetWidth > 0 && c.offsetHeight > 0;
        }""", arg=selector, timeout=timeout_ms)


def _step_total(text):
    """从「3 / 120」这类步号里取总步数（取不到记 None）。"""
    if not text:
        return None
    try:
        return int(str(text).split("/")[-1].strip())
    except (TypeError, ValueError):
        return None


def _read_build_state(page):
    """读拼装模拟的步号与步骤信息（步骤信息取前 200 字，便于离线核对）。"""
    return page.evaluate("""() => ({
        stepnum: (document.querySelector('[data-el="stepnum"]') || {}).textContent || '',
        stepinfo: ((document.querySelector('[data-el="stepinfo"]') || {}).textContent || '')
            .replace(/\\s+/g, ' ').trim().slice(0, 200),
        slider: (document.querySelector('[data-el="slider"]') || {}).value || '',
    })""")


def studio_interactions(page, job_id, case_dir):
    """真实操作 3D 工作室并逐项留证（目标模型旋转缩放 / 零件清单 / 拼装步骤推进）。

    返回 {"ok", "errors", "model", "parts", "build", "shots", "stateReset"}；
    errors 非空即表示 3D 证据不完整或不自洽（由 finalize_case 记为失败原因）。
    """
    checks = {"ok": False, "errors": [], "model": {}, "parts": {}, "build": {},
              "shots": [], "stateReset": False}

    # 1) 复位工作室状态：sessionStorage 里存着上次的内部 Tab 与拼装步数
    #    （web/pages/job.js 的 legogod-studio-<jobId>），不清会停在别的面板、无法从头走一遍。
    try:
        page.evaluate("(key) => { try { sessionStorage.removeItem(key); } catch (e) {} }",
                      f"legogod-studio-{job_id}")
        page.reload(wait_until="load")
        page.wait_for_selector("[data-pane]", timeout=30000)
        page.wait_for_timeout(1500)
        checks["stateReset"] = True
    except Exception as exc:  # noqa: BLE001
        checks["errors"].append(f"工作室状态复位失败：{str(exc)[:200]}")

    # 2) 目标模型：真实拖拽旋转 + 滚轮缩放（用画布像素指纹变化证明确实被操作了）
    model = checks["model"]
    try:
        page.click(_STUDIO_TAB_MODEL, timeout=15000)
        _wait_canvas_sized(page, _STUDIO_CANVAS_MODEL)
        canvas = page.locator(_STUDIO_CANVAS_MODEL)
        box = canvas.bounding_box() or {}
        model["canvasSize"] = {"width": box.get("width"), "height": box.get("height")}
        before = _canvas_fingerprint(canvas)
        cx = (box.get("x") or 0) + (box.get("width") or 0) / 2
        cy = (box.get("y") or 0) + (box.get("height") or 0) / 2
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx + 150, cy + 60, steps=12)
        page.mouse.up()
        page.wait_for_timeout(800)  # 等阻尼衰减后画面稳定再取指纹
        after_rotate = _canvas_fingerprint(canvas)
        page.mouse.move(cx, cy)
        page.mouse.wheel(0, -400)
        page.wait_for_timeout(800)
        after_zoom = _canvas_fingerprint(canvas)
        model["before"] = before
        model["afterRotate"] = after_rotate
        model["afterZoom"] = after_zoom
        model["rotated"] = bool(before.get("hash")) and before["hash"] != after_rotate.get("hash")
        model["zoomed"] = bool(after_rotate.get("hash")) and after_rotate["hash"] != after_zoom.get("hash")
        if not model["rotated"]:
            checks["errors"].append("目标模型拖拽后画布像素未变化：3D 视图未真正渲染或控件无效")
        if not model["zoomed"]:
            checks["errors"].append("目标模型滚轮后画布像素未变化：缩放未生效")
        checks["shots"].append(shot(page, os.path.join(case_dir, "03-studio-model.png")))
    except Exception as exc:  # noqa: BLE001
        model["error"] = str(exc)[:300]
        checks["errors"].append(f"目标模型交互失败：{str(exc)[:200]}")

    # 3) 零件库：读零件清单表（行数与每行文本），这是「作品实际用了哪些零件」的唯一页面来源
    parts = checks["parts"]
    try:
        page.click(_STUDIO_TAB_PARTS, timeout=15000)
        _wait_canvas_sized(page, _STUDIO_CANVAS_PARTS)
        parts["canvas"] = _canvas_fingerprint(page.locator(_STUDIO_CANVAS_PARTS))
        parts["table"] = page.evaluate("""() => {
            const tb = document.querySelector('[data-el="parts-tbody"]');
            if (!tb) {
                return {present: false, rows: 0, dataRows: 0, hasTotal: false,
                        totalPieces: null, usageSum: 0, rowTexts: [], meta: ''};
            }
            const rows = [...tb.querySelectorAll('tr')].map(tr =>
                [...tr.querySelectorAll('td')].map(td => (td.textContent || '').trim()));
            // 末行是「合计」：本方案用量列即总块数；其余行是本方案用到的零件
            let totalAt = -1;
            rows.forEach((r, i) => { if (/合计/.test(r[0] || '')) totalAt = i; });
            const data = totalAt >= 0 ? rows.slice(0, totalAt).concat(rows.slice(totalAt + 1)) : rows;
            const num = v => {
                const n = parseInt(String(v == null ? '' : v).replace(/[^0-9-]/g, ''), 10);
                return isNaN(n) ? null : n;
            };
            const usageSum = data.reduce((a, r) => a + (num(r[4]) || 0), 0);
            const totalRow = totalAt >= 0 ? rows[totalAt] : null;
            return {
                present: true,
                rows: rows.length,
                dataRows: data.length,
                hasTotal: totalAt >= 0,
                totalPieces: totalRow ? num(totalRow[totalRow.length - 1]) : null,
                usageSum: usageSum,
                rowTexts: rows.map(r => r.join(' | ')),
                meta: (document.querySelector('[data-el="parts-meta"]') || {}).textContent || '',
            };
        }""")
        checks["shots"].append(shot(page, os.path.join(case_dir, "03-studio-parts.png")))
    except Exception as exc:  # noqa: BLE001
        parts["error"] = str(exc)[:300]
        checks["errors"].append(f"零件库交互失败：{str(exc)[:200]}")

    # 4) 拼装模拟：点「下一步」若干次，读步号与步骤信息的变化（证明拼装步骤真的在推进）
    build = checks["build"]
    try:
        page.click(_STUDIO_TAB_BUILD, timeout=15000)
        _wait_canvas_sized(page, _STUDIO_CANVAS_BUILD)
        build["before"] = _read_build_state(page)
        clicks = 0
        for _ in range(_STUDIO_STEP_CLICKS):
            page.click('[data-el="next"]', timeout=15000)
            page.wait_for_timeout(400)
            clicks += 1
        build["after"] = _read_build_state(page)
        build["clicks"] = clicks
        build["advanced"] = build["before"].get("stepnum") != build["after"].get("stepnum")
        build["totalSteps"] = _step_total(build["after"].get("stepnum"))
        if not build["advanced"]:
            checks["errors"].append("点「下一步」后步号未变化：拼装模拟未响应")
        checks["shots"].append(shot(page, os.path.join(case_dir, "03-studio-build.png")))
    except Exception as exc:  # noqa: BLE001
        build["error"] = str(exc)[:300]
        checks["errors"].append(f"拼装模拟交互失败：{str(exc)[:200]}")

    checks["ok"] = not checks["errors"]
    return checks


def _load_solution_snapshot(result):
    """读取本地方案 JSON（solution.steps / solution.usage）作为交叉核对的第二来源。

    返回 (快照, 说明)；文件缺失或读不到时快照为 None，说明里写清原因（不猜）。
    """
    name = (result or {}).get("solution_path")
    if not name:
        return None, "结果里没有 solution_path"
    path = os.path.join(ROOT, "artifacts", os.path.basename(str(name)))
    if not os.path.isfile(path):
        return None, f"本地方案文件不存在：{path}"
    try:
        with open(path, encoding="utf-8") as f:
            sol = json.load(f)
    except (OSError, ValueError) as exc:
        return None, f"本地方案文件读取失败：{exc}"
    usage = sol.get("usage") or {}
    usage_sum = 0
    for value in usage.values():
        try:
            usage_sum += int(value)
        except (TypeError, ValueError):
            pass
    return {"steps": len(sol.get("steps") or []), "usageKinds": len(usage),
            "usageSum": usage_sum}, "已读取本地方案文件"


def studio_cross_check(studio, result, steps_pieces=None, solution_snap=None):
    """把浏览器读到的零件清单/拼装步骤数与服务端方案交叉核对。

    服务端口径：/api/job 的 result.pieces（= solution.steps 长度）与 result.usage（零件用量表）；
    steps_pieces 是拼装步骤页的条目数（li[data-piece] 计数）；
    solution_snap 是本地方案 JSON 的原始 steps/usage。
    件数对不上、步骤条数对不上、页面没有任何零件/步骤，一律记为失败原因。
    """
    errors = []
    result = result or {}
    pieces = result.get("pieces")
    usage = result.get("usage") or {}
    usage_sum = 0
    for value in usage.values():
        try:
            usage_sum += int(value)
        except (TypeError, ValueError):
            pass
    table = (studio.get("parts") or {}).get("table") or {}
    build = studio.get("build") or {}
    detail = {
        "serverPieces": pieces,
        "serverUsageKinds": len(usage),
        "serverUsageSum": usage_sum,
        "pagePartsRows": table.get("dataRows"),
        "pagePartsUsageSum": table.get("usageSum"),
        "pagePartsTotalPieces": table.get("totalPieces"),
        "pageStepTotal": build.get("totalSteps"),
        "pageStepNumBefore": (build.get("before") or {}).get("stepnum"),
        "pageStepNumAfter": (build.get("after") or {}).get("stepnum"),
        "pageStepsListPieces": steps_pieces,
        "solutionFile": solution_snap,
    }
    if not table.get("present"):
        errors.append("零件清单页没有 parts-tbody：页面没有任何零件")
    elif not table.get("dataRows"):
        errors.append("零件清单页没有任何零件行")
    if build.get("totalSteps") is None:
        errors.append("拼装模拟读不到总步数：拼装步骤可能未加载")
    if steps_pieces is None:
        errors.append("拼装步骤页没有条目：拼装步骤可能未加载")
    if pieces is None:
        errors.append("服务端结果没有 pieces（无法交叉核对件数）")
    else:
        if table.get("totalPieces") is not None and table["totalPieces"] != pieces:
            errors.append(f"零件清单合计 {table['totalPieces']} 块与服务端 pieces={pieces} 不一致")
        if table.get("usageSum") is not None and table["usageSum"] != pieces:
            errors.append(f"零件清单用量合计 {table['usageSum']} 块与服务端 pieces={pieces} 不一致")
        if usage_sum and usage_sum != pieces:
            errors.append(f"服务端 usage 计数合计 {usage_sum} 与 pieces={pieces} 不一致")
        if build.get("totalSteps") is not None and build["totalSteps"] != pieces:
            errors.append(f"拼装模拟总步数 {build['totalSteps']} 与服务端 pieces={pieces} 不一致")
        if steps_pieces is not None and steps_pieces != pieces:
            errors.append(f"拼装步骤列表 {steps_pieces} 条与服务端 pieces={pieces} 不一致")
    if solution_snap:
        if solution_snap.get("steps") is not None and pieces is not None \
                and solution_snap["steps"] != pieces:
            errors.append(f"本地方案 steps={solution_snap['steps']} 与服务端 pieces={pieces} 不一致")
        if solution_snap.get("usageSum") and pieces is not None \
                and solution_snap["usageSum"] != pieces:
            errors.append(f"本地方案 usage 合计 {solution_snap['usageSum']} 与服务端 pieces={pieces} 不一致")
    return {"ok": not errors, "errors": errors, "detail": detail}


def _studio_checks(rec, tabs, case_dir, result):
    """汇总 3D 工作室证据并落盘 <case_dir>/studio-checks.json。

    产物：{"ok", "errors", "interaction", "crossCheck", "solutionFile", "shots"}；
    ok 为 False 表示 3D 证据缺失或与服务端方案不一致（由 finalize_case 记为失败原因）。
    """
    studio = ((tabs.get("studio") or {}).get("interactions")) or None
    if studio is None:
        # 没有交互证据：任务未成功时作品页本来就没有成品（如实记跳过，不算失败）；
        # 任务成功却没有 3D 工作室则是真缺口，记为失败。
        errors = []
        skipped = None
        if rec.get("taskOk"):
            errors.append("任务成功但作品页没有 3D 工作室：无法核对 3D 产物")
        else:
            skipped = "任务未成功（作品页无成品，3D 工作室未挂载）"
        out = {"ok": False if errors else None, "skipped": skipped, "errors": errors,
               "interaction": None, "crossCheck": None, "shots": []}
        atomic_write_json(os.path.join(case_dir, "studio-checks.json"), out)
        return out
    steps_pieces = (tabs.get("steps") or {}).get("pieces")
    solution_snap, solution_note = _load_solution_snapshot(result)
    cross = studio_cross_check(studio, result, steps_pieces, solution_snap)
    errors = list(studio.get("errors") or []) + list(cross.get("errors") or [])
    out = {
        "ok": not errors,
        "errors": errors,
        "interaction": {"stateReset": studio.get("stateReset"), "model": studio.get("model"),
                        "parts": studio.get("parts"), "build": studio.get("build")},
        "crossCheck": cross,
        "solutionFile": solution_snap,
        "solutionNote": solution_note,
        "stepsPieces": steps_pieces,
        "shots": studio.get("shots"),
    }
    atomic_write_json(os.path.join(case_dir, "studio-checks.json"), out)
    return out


def scale_detail_effective(job):
    """判定规模开关在服务端是否实际生效（不是读跑批器自己的进程环境）。

    legogod/ 下没有端点直接暴露开关值，只能从运行记录反推：
    开关开启时规划阶段会下发规模规划引导并要求模型回填 estimatedParts，
    方案里因此出现 estimatedParts；关闭时规划引导为空，estimatedParts 恒为空，
    partRatio（actualParts/estimatedParts）也无从计算。
    因此 estimatedParts 非空 ⇒ 生效；estimatedParts 为空且能取到 actualParts ⇒ 未生效；
    两者都取不到 ⇒ unknown（不猜）。判定依据一并留证。
    """
    result = (job or {}).get("result") or {}
    record = result.get("run_record") if isinstance(result.get("run_record"), dict) else {}
    metrics = record.get("scaleMetrics")
    if not isinstance(metrics, dict):
        metrics = result.get("scaleMetrics") if isinstance(result.get("scaleMetrics"), dict) else None
    reason = record.get("scaleMetricsReason") or result.get("scaleMetricsReason")
    basis = {
        "source": "GET /api/job/<id> → result.run_record.scaleMetrics",
        "scaleMetricsPresent": metrics is not None,
        "estimatedParts": (metrics or {}).get("estimatedParts"),
        "partRatio": (metrics or {}).get("partRatio"),
        "actualParts": (metrics or {}).get("actualParts"),
        "targetBlocks": (metrics or {}).get("targetBlocks"),
        "scaleMetricsReason": reason,
    }
    if metrics is None:
        value = "unknown"
        why = "运行记录没有 scaleMetrics（任务未产出规模指标或记录缺失）"
    elif basis["estimatedParts"] is not None:
        value = "on"
        why = ("规划阶段回填了 estimatedParts（规模规划引导已下发），"
               f"partRatio={basis['partRatio']}")
    elif basis["actualParts"] is not None:
        value = "off"
        why = "estimatedParts 为空且实际零件数存在：规划引导未下发，开关未生效"
    else:
        value = "unknown"
        why = "scaleMetrics 里既无 estimatedParts 也无 actualParts，无法判定"
    return {"value": value, "reason": why, "basis": basis,
            "note": "服务端未提供直接暴露开关的端点，此判定由运行记录反推，"
                    "依据见 basis；requested（注入值）不等于 effective（生效值）"}


def parse_routes(spec):
    """解析 --routes（如 "A,B" / ("A", "C")）：只允许 A-E，去空白、转大写、保序去重。

    spec 为 None 表示不启用路线臂（保持旧行为）；非法路线或空列表直接 SystemExit。
    """
    if spec is None:
        return None
    parts = [str(x) for x in spec] if isinstance(spec, (list, tuple)) else str(spec).split(",")
    routes, invalid = [], []
    for part in parts:
        route = part.strip().upper()
        if not route:
            continue
        if route not in ROUTE_ARMS:
            invalid.append(route)
        elif route not in routes:
            routes.append(route)
    if invalid:
        raise SystemExit(f"--routes 非法路线：{','.join(invalid)}；只允许 {','.join(ROUTE_ARMS)}")
    if not routes:
        raise SystemExit(f"--routes 至少指定一条路线（可选 {','.join(ROUTE_ARMS)}）")
    return tuple(routes)


def parse_cases(spec, modes=None, routes=None):
    """支持 C01,C02 / C01-C05 / C21 / H01-H10 / G01-G10 / N01-N20 / R01-R10 / M01-M20 / all。

    all 仍只含原来的 20 例。区间必须同前缀：`C01-C05` 只挑 C 案例、`H01-H10` 只挑 H 案例，
    否则 C01-C05 的编号会被误配到同数字的 H 案例。G01–G10 是独立确认集
    （tools/e2e_cases_g.py 单源），N01–N20 在 tools/e2e_cases_new20.py，
    R01–R10 是 2026-11-14 几何契约 A/B 的未参与开发新例（tools/e2e_cases_r.py），
    M01–M20 是快速/高保真双模式恢复的同题案例（tools/e2e_cases_mode20.py）。

    modes：M 组双模式臂（如 ("fast","fidelity")）。给出时每个 M 案例展开成两个 arm 条目，
    并按冻结口径做奇偶交换（同一案例两臂相邻提交）。
    routes：路线臂（如 ("A","B") 或 "A,B"）。给出时每个案例按路线展开为 `arm=<route>-<mode>`
    条目（同题各臂相邻、奇偶交换先后）；M 组可叠加 modes（主对照 `--modes fast`），
    非 M 组不传 --modes 时按默认快速模式核对实际 mode=fast。无 routes 时行为与旧版完全一致。
    """
    if not spec or spec.strip().lower() == "all":
        out = list(CASES)
        routes = parse_routes(routes)
        if routes is None:
            return out
        if modes is not None:
            raise SystemExit("--modes 只适用于 M 组双模式案例")
        return _expand_route_arms(out, routes, None)
    # 新 20 例（N01–N20）单源在 tools/e2e_cases_new20.py：导入失败时不影响
    # 既有 C/H/G 案例解析（该模块由本轮验收新增，旧轮次环境可能没有）。
    try:
        from tools.e2e_cases_new20 import all_n_cases, find_n_case
    except ImportError:
        all_n_cases = find_n_case = None
    # R 组（R01–R10）单源在 tools/e2e_cases_r.py，同样容错导入。
    try:
        from tools.e2e_cases_r import all_r_cases, find_r_case
    except ImportError:
        all_r_cases = find_r_case = None
    # M 组（M01–M20）双模式案例单源，容错导入。
    try:
        from tools.e2e_cases_mode20 import all_m_cases, find_m_case
    except ImportError:
        all_m_cases = find_m_case = None
    # S 组（S16/S17/S18）半目标规模对照案例单源，容错导入（不进正式 40 题分母）。
    try:
        from tools.e2e_cases_scale import all_scale_cases, find_scale_case
    except ImportError:
        all_scale_cases = find_scale_case = None
    pool = list(all_cases()) + list(all_g_cases())
    if all_n_cases is not None:
        pool += list(all_n_cases())
    if all_r_cases is not None:
        pool += list(all_r_cases())
    if all_m_cases is not None:
        pool += list(all_m_cases())
    if all_scale_cases is not None:
        pool += list(all_scale_cases())
    picked = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part and not part.startswith("C-"):
            lo, hi = [x.strip() for x in part.split("-", 1)]
            if len(lo) < 2 or len(hi) < 2:
                raise SystemExit(f"区间格式不对：{part}（示例 C01-C05 / H01-H10 / G01-G10 / R01-R10 / M01-M20）")
            prefix = lo[0].upper()
            if hi[0].upper() != prefix:
                raise SystemExit(f"区间前后缀不一致：{part}")
            lo_i, hi_i = int(lo[1:]), int(hi[1:])
            picked.extend(c for c in pool
                          if c["id"][0].upper() == prefix and lo_i <= int(c["id"][1:]) <= hi_i)
        else:
            case = find_case(part) or find_g_case(part)
            if not case and find_n_case is not None:
                case = find_n_case(part)
            if not case and find_r_case is not None:
                case = find_r_case(part)
            if not case and find_m_case is not None:
                case = find_m_case(part)
            if not case and find_scale_case is not None:
                case = find_scale_case(part)
            if not case:
                raise SystemExit(f"未知案例：{part}")
            picked.append(case)
    seen = set()
    out = []
    for c in picked:
        if c["id"] not in seen:
            seen.add(c["id"])
            out.append(c)
    has_m = any(c["id"].upper().startswith("M") for c in out)
    has_dual = any(_is_dual_mode_case(c) for c in out)
    routes = parse_routes(routes)
    if routes is None:
        # 旧行为（无 --routes）：M 组默认双模式，其他案例扁平；保持不变
        if has_m and modes is None:
            # 只给 M 案例时默认跑两臂，避免忘记 --modes 却只跑一半
            modes = ("fast", "fidelity")
        if modes:
            if not has_dual:
                raise SystemExit("--modes 只适用于 M 组（正式双模式）或 S 组（半目标对照）案例")
            out = _expand_mode_arms(out, modes)
        return out
    if not out:
        return []
    # 路线臂：--modes 仍只允许 M 组；M 组未给 --modes 时按主对照默认 fast，
    # R 组/其他组不选模式，只核对实际 mode=fast。
    if modes is not None:
        modes = tuple(modes)
        if any(m not in MODE_ARMS for m in modes):
            raise SystemExit(f"--modes 只能取 {MODE_ARMS} 中的值")
        if not has_m or any(not c["id"].upper().startswith("M") for c in out):
            raise SystemExit("--modes 只适用于 M 组双模式案例")
    return _expand_route_arms(out, routes, modes or None)


MODE_ARMS = ("fast", "fidelity")

# 支持双模式臂的案例组前缀：M = 正式 40 题对照，S = 半目标规模对照（不进正式分母）。
DUAL_MODE_PREFIXES = ("M", "S")


def _is_dual_mode_case(case):
    """该案例是否支持双模式臂（M 组 / S 组）。"""
    cid = str((case or {}).get("id") or "").upper()
    return bool(cid) and cid[0] in DUAL_MODE_PREFIXES


def _expand_mode_arms(cases, modes):
    """把每个双模式案例展开成 arm 条目：同一案例两臂相邻，奇偶案例交换先后。

    双模式组 = M 组（M01–M20 正式对照）与 S 组（S16/S17/S18 半目标对照）。
    """
    arms = [m for m in (modes or ()) if m in MODE_ARMS]
    if not arms:
        raise SystemExit(f"--modes 只能取 {MODE_ARMS} 中的值")
    expanded = []
    for idx, case in enumerate(cases):
        if not _is_dual_mode_case(case):
            raise SystemExit("--modes 只适用于 M 组（正式双模式）或 S 组（半目标对照）案例")
        order = list(arms) if idx % 2 == 0 else list(reversed(arms))
        for arm in order:
            item = dict(case)
            item["arm"] = arm
            item["runKey"] = f"{case['id']}-{arm}"
            expanded.append(item)
    return expanded


def _expand_route_arms(cases, routes, modes=None):
    """把每个案例按路线展开成臂条目（`<route>-<mode>`）：同题相邻，奇偶交换先后。

    - M 组：按 routes × modes 展开；未给 --modes 时按主对照默认 fast，并由 UI 选择该模式；
    - 非 M 组（R 组等）：不传 --modes，每个路线一臂，实际模式应核对为 fast（不点击模式控件）；
    - 臂顺序：偶数案例为 base，奇数案例反转 base；base 按路线分组、组内按模式排列。
    """
    arms_routes = list(routes or ())
    if not arms_routes:
        raise SystemExit("--routes 不能为空")
    expanded = []
    for idx, case in enumerate(cases):
        is_m = case["id"].upper().startswith("M")
        if modes and not is_m:
            raise SystemExit("--modes 只适用于 M 组双模式案例")
        case_modes = list(modes) if modes else ["fast"]
        base = []
        for route in arms_routes:
            for mode in case_modes:
                item = dict(case)
                item["route"] = route
                item["mode"] = mode
                item["modeSelect"] = is_m
                arm = f"{route}-{mode}"
                item["arm"] = arm
                item["runKey"] = f"{case['id']}-{arm}"
                base.append(item)
        expanded.extend(base if idx % 2 == 0 else list(reversed(base)))
    return expanded


def run_key(case):
    """案例的稳定标识：优先 runKey，其次题号（模块级，供复跑逻辑复用）。"""
    return case.get("runKey") or case["id"]


def record_path(outdir, case):
    """单例记录落盘路径：M 组/路线臂按 <out>/<CASE>/<arm>/<CASE>.json，旧案例保持扁平路径。"""
    if case.get("arm"):
        return os.path.join(outdir, case["id"], case["arm"], f"{case['id']}.json")
    return os.path.join(outdir, f"{case['id']}.json")


def case_dir_for(outdir, case):
    """单例证据目录：M 组分模式子目录、路线臂按 <route>-<mode> 子目录，禁止各臂覆盖。"""
    if case.get("arm"):
        return os.path.join(outdir, case["id"], case["arm"])
    return os.path.join(outdir, case["id"])


def run_case_serial(ctx, base_url, case, outdir, timeout_s, poll_s=5.0):
    """串行跑完单个案例（环境原因复跑用）：提交 → 轮询到结束 → 收尾取证。

    复跑走的是与首跑完全相同的链路（同一浏览器上下文、同一服务、同一用例），
    因此属于「同条件复跑」；调用方负责把首跑的失败记录归档留证。
    """
    case_dir = case_dir_for(outdir, case)
    os.makedirs(case_dir, exist_ok=True)
    rec = start_case(ctx, base_url, case, outdir, timeout_s)
    rec["baseUrl"] = base_url
    rec["caseDir"] = case_dir
    rec["runKey"] = case.get("runKey") or case["id"]
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if poll_case(rec, timeout_s):
            break
        time.sleep(poll_s)
    return finalize_case(rec, outdir, case_dir)


def retry_rate_limited(ctx, base_url, cases, results, outdir, timeout_s, poll_s=5.0,
                       rounds=0, cooldown=0.0, log=None):
    """对因模型端点 429 失败的任务做同条件复跑，返回复跑留痕列表。

    纪律：模型端点限流是**环境原因**而非产品缺陷，可同条件复跑并披露；
    但**绝不静默丢弃失败样本**——首跑失败记录先归档留证，复跑记录带
    envRetried/envRetryPass 标记，并汇总进轮次摘要供报告披露。
    """
    log = log or (lambda *a, **k: None)
    env_retry_log = []
    env_rounds = max(0, int(rounds or 0))
    for rnd in range(1, env_rounds + 1):
        limited = [c for c in cases if is_rate_limited(results.get(run_key(c)) or {})]
        if not limited:
            break
        log(f"♻ 环境复跑第 {rnd}/{env_rounds} 轮：{len(limited)} 个 429 限流任务"
            f"（{', '.join(run_key(c) for c in limited)}），冷却 {cooldown:.0f}s")
        for c in limited:
            p = record_path(outdir, c)
            cdir = case_dir_for(outdir, c)
            os.makedirs(cdir, exist_ok=True)
            if os.path.isfile(p):
                shutil.copy2(p, os.path.join(cdir, "env-failed-r%d.json" % rnd))
                os.remove(p)
        time.sleep(max(0.0, cooldown))
        for c in limited:
            key = run_key(c)
            try:
                final_rec = run_case_serial(ctx, base_url, c, outdir, timeout_s, poll_s)
            except Exception as exc:  # noqa: BLE001
                log(f"❌ {key} 环境复跑失败：{exc}")
                final_rec = {"case": c["id"], "runKey": key, "name": c.get("name"),
                             "mode": c.get("arm"), "status": "submit_failed",
                             "error": "%s\n%s" % (exc, traceback.format_exc()[:800]),
                             "elapsedS": 0, "taskOk": False, "assertOk": False}
            final_rec["envRetried"] = True
            final_rec["envRetryPass"] = rnd
            final_rec["envRetryReason"] = "model-endpoint-429"
            results[key] = final_rec
            atomic_write_json(record_path(outdir, c), final_rec)
            log(f"♻ {key} 环境复跑完成 status={final_rec.get('status')} "
                f"taskOk={final_rec.get('taskOk')} assertOk={final_rec.get('assertOk')}")
        env_retry_log.append({"pass": rnd, "count": len(limited),
                              "cases": [c["id"] for c in limited],
                              "arms": [c.get("arm") for c in limited]})
    return env_retry_log


def is_rate_limited(rec):
    """记录是否因模型端点限流（HTTP 429 / Too Many Requests）失败。

    这类是**环境原因**（服务端限流），不是产品缺陷：按验收纪律可同条件复跑并披露，
    不得计入产品失败。产品自身失败（几何不合格、门禁不过等）不走这条路径。
    """
    if not isinstance(rec, dict):
        return False
    blob = json.dumps(rec, ensure_ascii=False)
    return ("HTTP Error 429" in blob) or ("Too Many Requests" in blob) \
        or ("\"status\": 429" in blob) or ("status=429" in blob)


# ---------------------------------------------------------------- 提交与轮询
def _mode_policy_errors(result, arm):
    """任务结果层面的模式事实断言（快速无评审/无保底，高保真保底≤1 次）。

    run 记录层面的模式事实由 tools/e2e_assert_mode20.py 断言；这里补 job result 级检查：
    快速任务不得出现视觉评审结果或自动保底尝试；高保真交付不得混入保底、
    保底成功必须恰好两次尝试且第一次为高保真；高保真成功必须有有效评审分数。
    """
    errors = []
    result = result or {}
    outcome = result.get("outcome")
    attempts = result.get("attempts_detail") or []
    if arm == "fast":
        if attempts:
            errors.append("模式事实：快速任务不得出现自动保底尝试（attempts_detail 必须为空）")
        if outcome not in ("fast_success", "failed", "cancelled"):
            errors.append(f"模式事实：快速任务四态只能是 fast_success/failed/cancelled，"
                          f"实际 {outcome!r}")
        if result.get("review") or result.get("review_flag"):
            errors.append("模式事实：快速任务不得产生视觉评审结果或评审标记")
    elif arm == "fidelity":
        if len(attempts) > 2:
            errors.append(f"模式事实：高保真自动保底最多一次，实际 {len(attempts)} 次尝试")
        if outcome == "fast_fallback":
            if len(attempts) != 2:
                errors.append(f"模式事实：快速保底成功必须保留两次尝试明细，实际 {len(attempts)} 次")
            elif [a.get("mode") for a in attempts] != ["fidelity", "fast"]:
                errors.append("模式事实：保底任务两次尝试顺序必须是高保真→快速，"
                              f"实际 {[a.get('mode') for a in attempts]}")
        elif outcome in ("fidelity_success", "fidelity_degraded") and attempts:
            errors.append("模式事实：高保真成功/降级交付不得包含自动保底尝试")
        if outcome == "fidelity_success":
            scores = (result.get("review") or {}).get("scores") or {}
            if not scores:
                errors.append("模式事实：高保真成功必须具有有效视觉评审分数（不得凭空成功）")
    return errors


def build_url_pattern(base_url=None):
    """构造 /api/build 的 URL 匹配式：给了 base_url 时限定同源，避免误伤其他主机/接口。"""
    if base_url:
        parsed = urlsplit(base_url)
        if parsed.scheme and parsed.netloc:
            origin = re.escape(f"{parsed.scheme}://{parsed.netloc}")
            return re.compile(r"^" + origin + r"/api/build(?:\?[^#]*)?$")
    return _BUILD_URL_RE


def is_build_request_url(url, base_url=None):
    """是否匹配同源 POST /api/build 目标（查询串允许；/api/job、静态资源等一律不匹配）。"""
    return bool(url and build_url_pattern(base_url).match(str(url)))


class ShapeRouteHeaderInjector:
    """只对同源 POST /api/build 注入 X-Legogod-Shape-Route，其他请求/接口不受影响。

    用 Playwright `page.route` 精确匹配 /api/build；回调内仅 POST 加头并保留原始请求头，
    非 POST 原样放行。安装后到 uninstall 前才生效，保证只影响提交请求；注入结果留证。
    """

    def __init__(self, page, route_letter, base_url=None):
        if route_letter not in ROUTE_ARMS:
            raise SystemExit(f"非法路线：{route_letter!r}；只允许 {','.join(ROUTE_ARMS)}")
        self.page = page
        self.route_letter = route_letter
        self.pattern = build_url_pattern(base_url)
        self.injected = []
        self.skipped = []
        self.errors = []
        self._handler = self._handle
        self._installed = False

    def matches(self, url):
        """该 URL 是否会被本注入器拦截（仅同源 /api/build）。"""
        return bool(url and self.pattern.match(str(url)))

    def install(self):
        """注册 Playwright 路由拦截。"""
        if not self._installed:
            self.page.route(self.pattern, self._handler)
            self._installed = True

    def uninstall(self):
        """移除路由拦截；之后请求不再经过本注入器。"""
        if self._installed:
            try:
                self.page.unroute(self.pattern, self._handler)
            except Exception as exc:  # noqa: BLE001 - 取消失败留痕，不掩盖主流程错误
                self.errors.append(f"unroute: {type(exc).__name__}: {exc}")
            finally:
                self._installed = False

    def _handle(self, route_obj, request):
        """Playwright 回调：仅同源 POST /api/build 加路线头并继续；其余原样继续。

        即使路由匹配式被放宽或误调用，也按 URL+方法双重校验，保证不影响静态资源/其他 API。
        """
        try:
            if request.method == "POST" and self.matches(request.url):
                headers = dict(request.headers)
                for key in list(headers):
                    if key.lower() == SHAPE_ROUTE_HEADER.lower():
                        headers.pop(key, None)
                headers[SHAPE_ROUTE_HEADER] = self.route_letter
                route_obj.continue_(headers=headers)
                self.injected.append(request.url)
            else:
                route_obj.continue_()
                self.skipped.append({"method": getattr(request, "method", None),
                                     "url": getattr(request, "url", None)})
        except Exception as exc:  # noqa: BLE001 - 注入失败必须留痕，且不能挂起请求
            self.errors.append(f"{type(exc).__name__}: {exc}")
            try:
                route_obj.continue_()
            except Exception:  # noqa: BLE001
                pass

    def evidence(self):
        """注入证据：头名、路线、成功注入 URL 数、跳过的非 POST 请求与错误。"""
        return {"header": SHAPE_ROUTE_HEADER, "route": self.route_letter,
                "injected": len(self.injected), "urls": list(self.injected),
                "skipped": list(self.skipped), "errors": list(self.errors)}


def _case_arm_expectations(case):
    """解析案例条目的臂语义：路线、期望真实模式、是否由 UI 选模式、runKey。

    - 旧模式臂（无 route）：arm 即模式，需 UI 选择，行为不变；
    - 路线臂：arm=`<route>-<mode>`；M 组由 UI 选模式，R 组等不选模式只核对 fast；
    - 无臂旧案例：不做模式选择/核对。
    """
    route = case.get("route")
    arm = case.get("arm")
    if route:
        expected_mode = case.get("mode") or "fast"
        select_mode = bool(case.get("modeSelect"))
        run_key = case.get("runKey") or f"{case['id']}-{arm}"
    else:
        expected_mode = arm
        select_mode = bool(arm)
        run_key = case.get("runKey") or (f"{case['id']}-{arm}" if arm else case["id"])
    return {"route": route, "arm": arm, "expectedMode": expected_mode,
            "selectMode": select_mode, "runKey": run_key}


def verify_submitted_job(job, expected_mode=None, expected_route=None):
    """核对提交后 /api/job 快照的实际 mode 与 shapeRoute；不一致/缺失即抛 RuntimeError。"""
    job = job if isinstance(job, dict) else {}
    if job.get("error"):
        raise RuntimeError(f"提交后 /api/job 快照读取失败：{job['error']}")
    actual_mode = job.get("mode")
    actual_route = job.get("shapeRoute")
    if expected_mode is not None and actual_mode != expected_mode:
        raise RuntimeError(f"任务实际 mode={actual_mode!r} 与期望 {expected_mode!r} 不一致")
    if expected_route is not None and actual_route != expected_route:
        raise RuntimeError(
            f"任务实际 shapeRoute={actual_route!r} 与请求路线 {expected_route!r} 不一致"
            "（请确认服务以 LEGOGOD_SHAPE_EXPERIMENT=1 启动且实验路由已生效）")
    return {"mode": actual_mode, "shapeRoute": actual_route}


def mode_consistency_check(expected, ui_selected, job, result, run_record,
                           require_present=False):
    """模式路由一致性：UI 选择、API job、result、run 必须同源；require_present 时 API 必须给值。"""
    job = job if isinstance(job, dict) else {}
    result = result if isinstance(result, dict) else {}
    run_record = run_record if isinstance(run_record, dict) else None
    seen = {"ui": ui_selected, "api": job.get("mode"), "result": result.get("mode"),
            "run": run_record.get("mode") if run_record is not None else None}
    mismatches = [f"{k}={seen[k]!r}" for k in ("api", "result", "run")
                  if seen[k] is not None and seen[k] != expected]
    if require_present and seen["api"] is None:
        mismatches.append("api=None（无法核对实际模式）")
    return {"expected": expected, "seen": seen, "ok": not mismatches,
            "mismatches": mismatches}


def route_consistency_check(expected_route, job, result=None, run_record=None):
    """路线路由一致性：job 与最终 run 记录的 shapeRoute 必须等于请求路线。

    result.shapeRoute 非契约必填，仅当其出现时核对；run_record 给出（任务成功）时要求有值。
    """
    job = job if isinstance(job, dict) else {}
    result = result if isinstance(result, dict) else {}
    run_record = run_record if isinstance(run_record, dict) else None
    seen = {"job": job.get("shapeRoute"),
            "result": result.get("shapeRoute") if "shapeRoute" in result else None,
            "run": run_record.get("shapeRoute") if run_record is not None else None}
    mismatches = []
    if seen["job"] != expected_route:
        mismatches.append(f"job={seen['job']!r}")
    if "shapeRoute" in result and seen["result"] != expected_route:
        mismatches.append(f"result={seen['result']!r}")
    if run_record is not None and seen["run"] != expected_route:
        mismatches.append(f"run={seen['run']!r}")
    return {"expected": expected_route, "seen": seen, "ok": not mismatches,
            "mismatches": mismatches}


def start_case(ctx, base_url, case, outdir, timeout_s):
    """打开创作台 → 选择模式（M 组/路线臂）→ 填写需求 → 点击开始拼装 → 记录 job id。

    路线臂仅对提交请求注入 X-Legogod-Shape-Route 头，提交后从 /api/job 核对实际
    mode 与 shapeRoute；无路线时保持原有模式臂/旧案例行为不变（含报错文案）。
    """
    info = _case_arm_expectations(case)
    arm, route = info["arm"], info["route"]
    expected_mode, select_mode = info["expectedMode"], info["selectMode"]
    page = ctx.new_page()
    # 注意：Playwright 的超时单位是毫秒；单例墙钟上限（秒）只用于轮询判定，不在这里设。
    page.set_default_timeout(60000)
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.add_init_script(ERROR_COLLECTOR_JS)
    rec = {"case": case["id"], "name": case["name"], "desc": case["desc"],
           # 需求哈希：逐例冻结证据（每例必存需求哈希）。
           "descHash": hashlib.sha256(case["desc"].encode("utf-8")).hexdigest(),
           "started": time.time(), "startedAt": datetime.now().isoformat(timespec="seconds"),
           "page": page, "console_errors": console_errors,
           "ui": {}, "status": "submitted"}
    injector = None
    if route:
        # 路线臂：arm/证据目录用 <route>-<mode>；rec["mode"] 待 /api/job 核对后写真实模式
        rec["route"] = route
        rec["arm"] = arm
        rec["runKey"] = info["runKey"]
        rec["modeExpected"] = expected_mode
        injector = ShapeRouteHeaderInjector(page, route, base_url=base_url)
        injector.install()
    elif arm:
        rec["arm"] = arm
        rec["runKey"] = info["runKey"]
        rec["mode"] = arm
    page.goto(base_url + "/", wait_until="load")
    page.wait_for_selector("#desc", state="visible")
    # 创作台空态 + 3 个示例 + 主按钮（真实可见性检查）
    rec["ui"]["chips"] = page.locator("#chips .chip").count()
    rec["ui"]["emptyText"] = page.locator(".wb-empty").inner_text() if page.locator(".wb-empty").count() else ""
    if select_mode:
        # 选择指定模式并回读选中态（默认档位也一并留证）：旧模式臂 / M 组路线臂
        rec["ui"]["modeDefault"] = page.eval_on_selector(
            '[data-mode-group] input[name="mode"]:checked', "el => el.value")
        page.click(f'[data-mode-option="{expected_mode}"]')
        selected = page.eval_on_selector(
            '[data-mode-group] input[name="mode"]:checked', "el => el.value")
        rec["ui"]["modeSelected"] = selected
        if selected != expected_mode:
            raise RuntimeError(f"UI 模式回读不一致：期望 {expected_mode}，实际 {selected}")
    elif route:
        # R 组路线臂不传 --modes：不点击模式控件，只记录默认档位；实际模式仍由 /api/job 核对
        try:
            rec["ui"]["modeDefault"] = page.eval_on_selector(
                '[data-mode-group] input[name="mode"]:checked', "el => el.value")
        except Exception:  # noqa: BLE001 - 无模式控件时留空，实际模式以 API 核对为准
            rec["ui"]["modeDefault"] = None
    page.fill("#desc", case["desc"])
    filled = page.input_value("#desc")
    if filled != case["desc"]:
        raise RuntimeError("需求输入框内容与案例原文不一致")
    page.click("#go")
    page.wait_for_url(re.compile(r"/\?job=[0-9a-f]{6,}"), timeout=60000)
    m = re.search(r"job=([0-9a-f]{6,})", page.url)
    if not m:
        raise RuntimeError(f"提交后 URL 未携带任务 ID：{page.url}")
    rec["job_id"] = rec["jobId"] = m.group(1)
    rec["urlAfterSubmit"] = page.url
    page.wait_for_selector(".wb-status", state="visible", timeout=30000)
    rec["ui"]["submitSnapshot"] = ui_snapshot(page)
    if route:
        # 先留注入证据，再核对 /api/job 的实际 shapeRoute 与 mode；失败即中止该臂
        rec["shapeRouteHeader"] = injector.evidence()
        if rec["shapeRouteHeader"]["errors"] or rec["shapeRouteHeader"]["injected"] < 1:
            injector.uninstall()
            raise RuntimeError(
                "X-Legogod-Shape-Route 头未成功注入 /api/build："
                f"injected={rec['shapeRouteHeader']['injected']} "
                f"errors={rec['shapeRouteHeader']['errors'][:2]}")
        try:
            job_now = fetch_job(page, rec["job_id"])
        except Exception as exc:  # noqa: BLE001
            job_now = {"error": f"提交后快照读取失败：{exc}"}
        finally:
            injector.uninstall()
        checked = verify_submitted_job(job_now, expected_mode=expected_mode,
                                       expected_route=route)
        rec["jobModeAtSubmit"] = checked["mode"]
        rec["jobShapeRouteAtSubmit"] = checked["shapeRoute"]
        rec["shapeRoute"] = checked["shapeRoute"]
        # rec["mode"] 保持真实模式（由 /api/job 核对），不得写成臂名 "A-fast"
        rec["mode"] = checked["mode"]
        rec["ui"]["jobModeAtSubmit"] = checked["mode"]
        rec["ui"]["jobShapeRouteAtSubmit"] = checked["shapeRoute"]
    elif arm:
        # 旧模式臂：从 API 核对 job.mode，确认实际路由与 UI 选择一致（行为保持不变）
        try:
            job_now = fetch_job(page, rec["job_id"])
        except Exception as exc:  # noqa: BLE001
            job_now = {"error": f"提交后快照读取失败：{exc}"}
        rec["jobModeAtSubmit"] = job_now.get("mode")
        rec["ui"]["jobModeAtSubmit"] = job_now.get("mode")
        if job_now.get("mode") != arm:
            raise RuntimeError(
                f"任务实际 mode={job_now.get('mode')!r} 与 UI 选择 {arm!r} 不一致")
    return rec


def poll_case(rec, timeout_s, sample_every=3):
    """轮询一次：返回 True 表示任务已结束（需要 finalize）。"""
    page = rec["page"]
    rec["polls"] = rec.get("polls", 0) + 1
    elapsed = time.time() - rec["started"]
    rec["elapsedS"] = round(elapsed, 1)
    if elapsed > timeout_s:
        rec["timeout"] = True
        return True
    try:
        job = fetch_job(page, rec["job_id"])
    except Exception as exc:  # noqa: BLE001 - 页面/服务异常计数后继续
        rec["poll_errors"] = rec.get("poll_errors", 0) + 1
        rec["last_poll_error"] = str(exc)[:200]
        return rec["poll_errors"] >= 5
    rec["lastJob"] = {"status": job.get("status"), "live": job.get("live")}
    if rec["polls"] % sample_every == 0:
        try:
            rec["ui"].setdefault("samples", []).append({"t": round(elapsed, 1), **ui_snapshot(page)})
        except Exception:  # noqa: BLE001 - 采样失败不影响主流程
            pass
    return job.get("status") != "running"


def finalize_case(rec, outdir, case_dir):
    """任务结束后：抓最终状态、四 Tab 浏览、截图、运行硬断言，落盘单例 JSON。"""
    page = rec.pop("page")
    rec["env"] = case_env_snapshot()
    finalize = {"job": rec.get("lastJob")}
    try:
        job = fetch_job(page, rec["job_id"])
    except Exception as exc:  # noqa: BLE001
        job = {"error": f"最终快照读取失败：{exc}"}
    rec["job"] = job
    rec["status"] = job.get("status")
    result = job.get("result") or {}
    rec["result"] = result
    rec["outcome"] = result.get("outcome") or ("fast_success" if result.get("ok") else "failed")
    rec["taskOk"] = bool(result.get("ok"))
    rec["runId"] = result.get("run_id")
    rec["elapsedFinal"] = round(time.time() - rec["started"], 1)
    if rec.get("route"):
        # 路线臂：以最终 /api/job 快照的实际 shapeRoute 为准（提交时值另存 jobShapeRouteAtSubmit）
        rec["shapeRoute"] = job.get("shapeRoute")

    # ---------- 规模开关的服务端生效值 ----------
    # 逐题 env 快照里的开关值读的是跑批器自己的进程环境（LEGOGOD_SCALE_DETAIL 只注入
    # 服务端子进程），恒为 off，不能当开关证据；这里改从服务端运行记录反推生效值。
    rec["scaleDetailEffective"] = scale_detail_effective(job)
    # 同时并入逐题 env 快照（case_env_snapshot 返回的是副本，不会污染 20 例共享缓存）
    rec["env"]["scaleDetailEffective"] = rec["scaleDetailEffective"]

    # ---------- 工作台结果态 ----------
    shots = []
    try:
        page.goto(f"{rec['baseUrl']}/?job={rec['job_id']}", wait_until="load")
        page.wait_for_selector(".wb-status", timeout=30000)
        page.wait_for_selector(".wb-result", timeout=15000)
        rec["ui"]["finalSnapshot"] = ui_snapshot(page)
        rec["ui"]["resultStripPresent"] = True
        shots.append(shot(page, os.path.join(case_dir, "01-workbench-result.png")))
    except Exception as exc:  # noqa: BLE001
        rec["ui"]["resultStripPresent"] = False
        rec["ui"]["workbenchError"] = str(exc)[:300]
        shots.append(shot(page, os.path.join(case_dir, "01-workbench-result.png")))

    # ---------- 任务详情四 Tab ----------
    tabs = {}
    try:
        page.goto(f"{rec['baseUrl']}/jobs/{rec['job_id']}?tab=overview", wait_until="load")
        page.wait_for_selector("[data-pane]", timeout=30000)
        page.wait_for_timeout(600)
        tabs["overview"] = page.evaluate("""() => {
            const pane = document.querySelector('[data-pane]');
            const banners = [...document.querySelectorAll('[data-pane] .banner')].map(e => e.className + '|' + e.textContent.trim());
            const facts = document.querySelector('[data-pane] [data-facts]');
            const files = document.querySelector('[data-pane] [data-files]');
            const review = document.querySelector('[data-pane] [data-review]');
            const title = document.querySelector('[data-title]');
            const tag = document.querySelector('[data-tag]');
            const actions = document.querySelector('[data-actions]');
            return {
                title: title ? title.textContent.trim() : '',
                tag: tag ? tag.textContent.trim() : '',
                banners,
                facts: facts ? (facts.textContent || '').replace(/\\s+/g, ' ').trim() : '',
                files: files ? (files.textContent || '').replace(/\\s+/g, ' ').trim() : '',
                review: review ? (review.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 300) : '',
                actions: actions ? (actions.textContent || '').replace(/\\s+/g, ' ').trim() : '',
                retryButton: !!document.querySelector('[data-pane] [data-retry], [data-actions] [data-retry]'),
            };
        }""")
        shots.append(shot(page, os.path.join(case_dir, "02-overview.png")))
        # 作品 / 拼装步骤仍只在成功时打开；复盘（旧链接 logs）失败时也要能看到原因。
        tab_plan = [("logs", "05-logs.png")]
        if rec["taskOk"]:
            tab_plan = [("studio", "03-studio.png"), ("steps", "04-steps.png"), ("logs", "05-logs.png")]
        for tab, fname in tab_plan:
                try:
                    page.goto(f"{rec['baseUrl']}/jobs/{rec['job_id']}?tab={tab}", wait_until="load")
                    page.wait_for_selector("[data-pane]", timeout=30000)
                    if tab == "studio":
                        page.wait_for_function(
                            "() => document.querySelectorAll('[data-pane] canvas').length > 0 "
                            "|| document.querySelector('[data-pane]').textContent.includes('零件库')",
                            timeout=25000)
                        page.wait_for_timeout(1200)
                        # 需求 §四「必做」第 3 条：真实操作 3D 视图（旋转/缩放/零件清单/拼装步骤），
                        # 光数 canvas 个数证明不了渲染过，也读不到零件与步骤内容。
                        studio = studio_interactions(page, rec["job_id"], case_dir)
                        shots.extend(studio.get("shots") or [])
                        tabs["studio"] = page.evaluate("""() => ({
                            canvases: document.querySelectorAll('[data-pane] canvas').length,
                            tables: document.querySelectorAll('[data-pane] table').length,
                            text: (document.querySelector('[data-pane]').textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 240),
                        })""")
                        tabs["studio"]["interactions"] = studio
                        shots.append(shot(page, os.path.join(case_dir, fname)))
                    elif tab == "steps":
                        page.wait_for_function(
                            "() => document.querySelectorAll('[data-pane] li[data-piece]').length > 0 "
                            "|| document.querySelector('[data-pane]').textContent.includes('拼装步骤.md')",
                            timeout=20000)
                        page.wait_for_timeout(400)
                        tabs["steps"] = page.evaluate("""() => ({
                            pieces: document.querySelectorAll('[data-pane] li[data-piece]').length,
                            download: document.querySelector('[data-pane] a[href*="/files/"]') ?
                                document.querySelector('[data-pane] a[href*="/files/"]').getAttribute('href') : null,
                            text: (document.querySelector('[data-pane]').textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 200),
                        })""")
                        shots.append(shot(page, os.path.join(case_dir, fname)))
                    else:
                        page.wait_for_function(
                            "() => document.querySelectorAll('[data-pane] [data-log] > *').length > 0",
                            timeout=20000)
                        tabs["logs"] = page.evaluate("""() => ({
                            lines: document.querySelectorAll('[data-pane] [data-log] > *').length,
                            logcount: (document.querySelector('[data-pane] [data-logcount]') || {}).textContent || '',
                            milestones: document.querySelectorAll('[data-pane] [data-miles] .rv, [data-pane] [data-review] .rv').length,
                            livebar: !!document.querySelector('[data-pane] .livebar'),
                        })""")
                        shots.append(shot(page, os.path.join(case_dir, fname)))
                except Exception as exc:  # noqa: BLE001 - 单 Tab 失败记录后继续
                    tabs[tab] = {"error": str(exc)[:300]}
    except Exception as exc:  # noqa: BLE001
        rec["ui"]["detailError"] = str(exc)[:300]
    rec["tabs"] = tabs
    rec["screenshots"] = shots

    # ---------- 3D 工作室取证与产物交叉核对 ----------
    # 交互证据（真实点击/拖拽/滚轮/读表）要与服务端方案对齐：
    # 浏览器读到的零件件数、拼装步骤条数必须等于服务端 pieces（= solution.steps 长度），
    # 对不上或页面空空如也一律记为失败原因，不静默通过。
    rec["studioChecks"] = _studio_checks(rec, tabs, case_dir, result)

    # ---------- 页面错误采集器 ----------
    try:
        page.goto(f"{rec['baseUrl']}/?job={rec['job_id']}", wait_until="load")
    except Exception:  # noqa: BLE001
        pass
    rec["pageErrors"] = page_errors(page)

    # ---------- 结果正确性硬断言 ----------
    assertion = {"skipped": None, "metrics": None}
    if rec["taskOk"] and rec["runId"]:
        try:
            # 旧 run 记录没有 review 字段时用任务 result.review 补入；
            # 新记录由主链直接落盘 review.parsed，两者都在 metrics.review_source 留痕。
            assertion["metrics"] = e2e_assert_20.check_run(
                rec["runId"], rec["case"], review_fallback=(result.get("review") or None))
        except SystemExit as exc:
            assertion["skipped"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            assertion["skipped"] = f"断言执行异常：{exc}\n{traceback.format_exc()[:600]}"
    else:
        assertion["skipped"] = "任务未成功（无最终产物）" if not rec["taskOk"] else "缺少 runId"
    rec["assertion"] = assertion
    rec["assertOk"] = bool(assertion["metrics"] and assertion["metrics"].get("assertion_ok"))
    if assertion["skipped"]:
        rec["assertOk"] = False

    # ---------- run 记录快照（本地运行产物；证据只拷 run 记录） ----------
    try:
        src = os.path.join(ROOT, "artifacts", f"run_{rec['runId']}.json")
        if rec["runId"] and os.path.isfile(src):
            with open(src, encoding="utf-8") as f:
                rec["runRecord"] = json.load(f)
    except Exception:  # noqa: BLE001
        pass

    # ---------- 模式路由一致性：UI 选择、API job、result、run 必须同源 ----------
    if rec.get("arm"):
        # 路线臂按真实模式核对（rec["mode"]），旧模式臂 expected 仍为 arm（两者在旧臂相等）
        expected_mode = rec.get("modeExpected") or rec.get("mode") or rec["arm"]
        rec["modeCheck"] = mode_consistency_check(
            expected_mode, rec["ui"].get("modeSelected"), job, result,
            rec.get("runRecord") or {}, require_present=bool(rec.get("route")))
        if not rec["modeCheck"]["ok"]:
            rec["assertOk"] = False
            rec["modeCheckError"] = "模式路由不一致：" + "，".join(rec["modeCheck"]["mismatches"])

    # ---------- 路线路由一致性：请求路线、job、最终 run 的 shapeRoute 必须同源 ----------
    if rec.get("route"):
        # 任务成功（有 runId）时要求 run 记录也带正确 shapeRoute；run 记录未读到按缺失判失败
        run_record = (rec.get("runRecord") or {}) if rec.get("runId") else None
        rec["routeCheck"] = route_consistency_check(rec["route"], job, result, run_record)
        if not rec["routeCheck"]["ok"]:
            rec["assertOk"] = False
            rec["routeCheckError"] = "路线路由不一致：" + "，".join(rec["routeCheck"]["mismatches"])

    # ---------- 任务结果级模式事实断言（快速无评审/无保底，高保真保底≤1 次） ----------
    if rec.get("arm"):
        # 路线臂的臂名是 <route>-<mode>，模式事实必须按真实模式（rec["mode"]）检查
        policy_errors = _mode_policy_errors(result, rec.get("mode") or rec["arm"])
        rec["modePolicy"] = {"ok": not policy_errors, "errors": policy_errors}
        metrics = (rec.get("assertion") or {}).get("metrics")
        if isinstance(metrics, dict):
            metrics.setdefault("assertion_errors", []).extend(policy_errors)
            metrics["assertion_ok"] = not policy_errors and bool(metrics.get("assertion_ok"))
            metrics["mode_policy"] = rec["modePolicy"]
        if policy_errors:
            rec["assertOk"] = False

    # ---------- 3D 工作室证据：交互缺失或与方案不一致都算失败 ----------
    studio_checks = rec.get("studioChecks") or {}
    if studio_checks.get("ok") is False:
        rec["assertOk"] = False
        rec["studioCheckError"] = "；".join(studio_checks.get("errors") or [])[:600]
        metrics = (rec.get("assertion") or {}).get("metrics")
        if isinstance(metrics, dict):
            metrics.setdefault("assertion_errors", []).extend(studio_checks.get("errors") or [])
            metrics["assertion_ok"] = False
            metrics["studio_checks"] = {"ok": False,
                                        "errors": list(studio_checks.get("errors") or [])[:10]}

    # ---------- 实际交付来源（追溯最终产物来自哪次尝试） ----------
    outcome = result.get("outcome")
    if rec.get("arm"):
        if outcome in ("fidelity_success", "fidelity_degraded"):
            rec["delivery"] = "fidelity"
        elif outcome in ("fast_fallback", "fast_success"):
            rec["delivery"] = "fast"
        else:
            rec["delivery"] = None
        rec["attemptsCount"] = len(result.get("attempts_detail") or []) or 1

    try:
        page.close()
    except Exception:  # noqa: BLE001
        pass

    # 逐例落盘（大字段分离：job 只留摘要，避免把整份日志塞进结果文件）。
    # M 组写入自己的臂目录 <CASE>/<arm>/<CASE>.json，禁止两臂覆盖同一案例文件；
    # 旧案例保持 <out>/<CASE>.json 的扁平路径，不破坏既有轮次目录。
    slim = dict(rec)
    job = slim.get("job") or {}
    slim["job"] = {"id": job.get("id"), "status": job.get("status"),
                   "live": job.get("live"), "desc": (job.get("desc") or "")[:120],
                   "logs": len(job.get("logs") or [])}
    if rec.get("route"):
        # 路线轮在 job 摘要中保留实测 shapeRoute，便于离线核对（完整 job 仍在运行时未落盘）
        slim["job"]["shapeRoute"] = job.get("shapeRoute")
    record_dir = case_dir if rec.get("arm") else outdir
    os.makedirs(record_dir, exist_ok=True)
    with open(os.path.join(record_dir, f"{rec['case']}.json"), "w", encoding="utf-8") as f:
        json.dump(slim, f, ensure_ascii=False, indent=2)
    return rec


# ---------------------------------------------------------------- 边界探针（零 LLM）
def run_boundaries(ctx, base_url, outdir):
    """真实浏览器边界探针：空需求/错误 Content-Type/空 desc/非法 mode/未知任务。"""
    out = {}
    page = ctx.new_page()
    try:
        page.goto(base_url + "/", wait_until="load")
        page.wait_for_selector("#desc")
        # 双模式：默认选中快速、切换后高保真、可回读当前档位
        out["mode_default"] = {
            "groupPresent": page.locator("[data-mode-group]").count() == 1,
            "checked": page.eval_on_selector(
                '[data-mode-group] input[name="mode"]:checked', "el => el ? el.value : null"),
        }
        page.click('[data-mode-option="fidelity"]')
        out["mode_switch"] = {
            "checked": page.eval_on_selector(
                '[data-mode-group] input[name="mode"]:checked', "el => el ? el.value : null"),
            "selectedClass": page.eval_on_selector(
                '[data-mode-option="fidelity"]', "el => el.className"),
        }
        page.click('[data-mode-option="fast"]')
        pages_before = page.evaluate("document.body.innerText.length")
        page.click("#go")  # 空需求：前端应直接忽略，不发起任务，不改变视图
        page.wait_for_timeout(800)
        out["empty_desc_submit"] = {
            "url": page.url,
            "noJob": "/?job=" not in page.url,
            "bodyUnchanged": abs(page.evaluate("document.body.innerText.length") - pages_before) < 50,
        }
        out["wrong_content_type"] = page.evaluate("""async () => {
            const r = await fetch('/api/build', {method: 'POST',
                headers: {'Content-Type': 'text/plain'}, body: '{"desc":"x"}'});
            return {status: r.status, body: (await r.text()).slice(0, 120)};
        }""")
        out["empty_desc_api"] = page.evaluate("""async () => {
            const r = await fetch('/api/build', {method: 'POST',
                headers: {'Content-Type': 'application/json'}, body: JSON.stringify({desc: '', mode: 'fidelity'})});
            return {status: r.status, body: (await r.text()).slice(0, 120)};
        }""")
        out["invalid_mode_api"] = page.evaluate("""async () => {
            const r = await fetch('/api/build', {method: 'POST',
                headers: {'Content-Type': 'application/json'}, body: JSON.stringify({desc: 'x', mode: 'nope'})});
            return {status: r.status, body: (await r.text()).slice(0, 120)};
        }""")
        out["unknown_job"] = page.evaluate("""async () => {
            const r = await fetch('/api/job/zzzzzzzz');
            return {status: r.status, body: (await r.text()).slice(0, 120)};
        }""")
        page.goto(base_url + "/jobs/zzzzzzzz?tab=overview", wait_until="load")
        page.wait_for_selector(".empty", timeout=15000)
        out["unknown_job_page"] = page.evaluate("""() => {
            const e = document.querySelector('.empty');
            return {text: (e.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 200),
                    hasHistoryLink: !!e.querySelector('a[href="/history"]')};
        }""")
        out["unknown_job_screenshot"] = shot(page, os.path.join(outdir, "boundary-unknown-job.png"))
        page.goto(base_url + "/", wait_until="load")
        out["page_errors"] = page_errors(page)
    finally:
        page.close()
    return out


# ---------------------------------------------------------------- 主流程
def main(argv=None):
    ap = argparse.ArgumentParser(description="20 例复杂造型浏览器真实 LLM E2E 运行器")
    ap.add_argument("--base-url", default="http://127.0.0.1:8600")
    ap.add_argument("--cases", default="all", help="C01,C02 或 C01-C05 或 M01-M20 或 all")
    ap.add_argument("--modes", default=None,
                    help="M 组双模式臂（如 fast,fidelity）：每个 M 案例按奇偶交换顺序各跑一臂")
    ap.add_argument("--routes", default=None,
                    help="造型路线臂（如 A,B）：每个案例按路线展开为 <route>-<mode> 臂并奇偶交换；"
                         "M 组可配 --modes fast（主对照），R 组不传 --modes 并核对实际 mode=fast；"
                         "仅对 POST /api/build 注入 X-Legogod-Shape-Route 头")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=2100, help="单例墙钟上限（秒）")
    ap.add_argument("--poll", type=float, default=5.0, help="轮询间隔（秒）")
    ap.add_argument("--out", default=None)
    ap.add_argument("--resume", action="store_true", help="跳过 out 目录中已完成的案例")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--skip-boundaries", action="store_true")
    ap.add_argument("--allow-failures", action="store_true")
    ap.add_argument("--browser-path", default=None)
    ap.add_argument("--stagger", type=float, default=0.0,
                    help="相邻任务提交的错峰间隔（秒）：降低模型端点瞬时并发，避免 429 限流")
    ap.add_argument("--env-retry-rounds", type=int, default=0,
                    help="因模型端点限流（HTTP 429）等环境原因失败的任务，同条件复跑的轮数")
    ap.add_argument("--env-retry-cooldown", type=float, default=180.0,
                    help="环境原因复跑前的冷却时间（秒）")
    args = ap.parse_args(argv)

    modes = None
    if args.modes:
        modes = tuple(x.strip() for x in args.modes.split(",") if x.strip())
    routes = parse_routes(args.routes) if args.routes is not None else None
    cases = parse_cases(args.cases, modes, routes)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    outdir = os.path.abspath(args.out or os.path.join(ROOT, "artifacts", "e2e-20", stamp))
    os.makedirs(outdir, exist_ok=True)
    if routes:
        log(f"路线对照：{','.join(routes)}（共 {len(cases)} 臂；同题相邻提交、奇偶交换先后；"
            "证据目录 <CASE>/<route>-<mode>/）")

    # 服务可用性自检（真实 HTTP，不含 LLM）
    import urllib.request

    try:
        with urllib.request.urlopen(args.base_url + "/api/parts", timeout=10) as r:
            if r.status != 200:
                raise RuntimeError(f"/api/parts HTTP {r.status}")
    except Exception as exc:  # noqa: BLE001
        log(f"❌ 服务不可用 {args.base_url}：{exc}")
        return 2

    from playwright.sync_api import sync_playwright

    results = {}
    if args.resume:
        for c in cases:
            p = record_path(outdir, c)
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        prior = json.load(f)
                except (OSError, ValueError):
                    continue
                # 只跳过“已真正跑完”的案例；提交失败/收尾异常没有任务结论，必须重跑。
                if prior.get("status") in ("done", "error", "cancelled", "interrupted"):
                    results[run_key(c)] = prior
                    log(f"↩ 跳过已完成 {run_key(c)}（resume）")
    todo = [c for c in cases if run_key(c) not in results]

    log(f"浏览器 E2E：{len(todo)}/{len(cases)} 例待跑，并发 {args.concurrency}，输出 {outdir}")
    launch_kwargs = {"headless": not args.headed}
    if args.browser_path:
        launch_kwargs["executable_path"] = args.browser_path
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch_kwargs)
        ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN",
                                  timezone_id="Asia/Shanghai")
        active, pending = [], list(todo)
        while pending or active:
            while pending and len(active) < args.concurrency:
                case = pending.pop(0)
                if args.stagger > 0:
                    # 错峰提交：避免多个任务同时打模型端点触发 429 限流
                    time.sleep(args.stagger)
                case_dir = case_dir_for(outdir, case)
                os.makedirs(case_dir, exist_ok=True)
                key = run_key(case)
                try:
                    rec = start_case(ctx, args.base_url, case, outdir, args.timeout)
                    rec["baseUrl"] = args.base_url
                    rec["caseDir"] = case_dir
                    rec["runKey"] = key
                    active.append(rec)
                    if case.get("route"):
                        mode_note = f" route={case['route']} mode={case.get('mode')}"
                    else:
                        mode_note = f" mode={case['arm']}" if case.get("arm") else ""
                    log(f"▶ {key} {case['name']}{mode_note} 已提交 job={rec['job_id']}")
                except Exception as exc:  # noqa: BLE001
                    log(f"❌ {key} 提交失败：{exc}")
                    failure = {
                        "case": case["id"], "runKey": key,
                        "mode": case.get("mode") if case.get("route") else case.get("arm"),
                        "name": case["name"], "status": "submit_failed",
                        "error": f"{exc}\n{traceback.format_exc()[:800]}",
                        "elapsedS": 0, "taskOk": False, "assertOk": False,
                    }
                    if case.get("route"):
                        failure["route"] = case["route"]
                        failure["arm"] = case.get("arm")
                        failure["modeExpected"] = case.get("mode")
                    results[key] = failure
                    atomic_write_json(record_path(outdir, case), results[key])
            for rec in list(active):
                try:
                    finished = poll_case(rec, args.timeout)
                except Exception as exc:  # noqa: BLE001
                    log(f"❌ {rec.get('runKey') or rec['case']} 轮询异常，按失败收尾：{exc}")
                    rec["poll_fatal"] = str(exc)
                    finished = True
                if not finished:
                    continue
                active.remove(rec)
                key = rec.get("runKey") or rec["case"]
                try:
                    final_rec = finalize_case(rec, outdir, rec["caseDir"])
                    results[key] = final_rec
                except Exception as exc:  # noqa: BLE001
                    log(f"❌ {key} 收尾异常：{exc}")
                    fallback_keys = ["case", "name", "job_id", "status", "elapsedS", "timeout",
                                     "taskOk", "runId", "runKey", "mode", "arm"]
                    if rec.get("route"):
                        fallback_keys += ["route", "modeExpected", "shapeRoute",
                                          "routeCheck", "modeCheck"]
                    final_rec = {k: rec.get(k) for k in fallback_keys}
                    final_rec.update({"finalizeError": f"{exc}\n{traceback.format_exc()[:800]}",
                                      "taskOk": False, "assertOk": False})
                    results[key] = final_rec
                    atomic_write_json(os.path.join(rec["caseDir"], f"{rec['case']}.json"), final_rec)
                m = final_rec.get("assertion", {}).get("metrics") or {}
                # 需求达标档形态兼容：C/H 是 dict；G 组 metrics 的 requirement_tier 是失败项列表，
                # 规模字段在 metrics 顶层（target_blocks/bricks/bricks_ratio）。
                tier = m.get("requirement_tier")
                tier = tier if isinstance(tier, dict) else {}
                bricks = m.get("pieces") if m.get("pieces") is not None else m.get("bricks")
                ratio = tier.get("bricks_ratio")
                if ratio is None:
                    ratio = m.get("bricks_ratio")
                log(f"✔ {key} 结束 status={final_rec.get('status')} "
                    f"outcome={final_rec.get('outcome')} taskOk={final_rec.get('taskOk')} "
                    f"assertOk={final_rec.get('assertOk')} "
                    f"部位={m.get('parts')} 体素={m.get('voxels')} "
                    f"零件={bricks} 目标比={_ratio_text(ratio)} "
                    f"耗时={(final_rec.get('elapsedFinal') or final_rec.get('elapsedS'))}s")
            if active:
                time.sleep(args.poll)

        # ---------- 环境原因（模型端点 429）同条件复跑 ----------
        env_retry_log = retry_rate_limited(
            ctx, args.base_url, cases, results, outdir, args.timeout, args.poll,
            getattr(args, "env_retry_rounds", 0),
            getattr(args, "env_retry_cooldown", 0.0), log)

        boundaries = None
        if not args.skip_boundaries:
            try:
                boundaries = run_boundaries(ctx, args.base_url, outdir)
                log(f"边界探针：{json.dumps(boundaries, ensure_ascii=False)[:160]}…")
            except Exception as exc:  # noqa: BLE001
                boundaries = {"error": f"{exc}\n{traceback.format_exc()[:600]}"}
        browser.close()

    # ---------- 汇总 ----------
    all_results = []
    for c in cases:
        key = run_key(c)
        r = results.get(key)
        if r is None:
            p = record_path(outdir, c)
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        r = json.load(f)
                except (OSError, ValueError):
                    r = None
        if r is not None:
            all_results.append(r)

    def _rid(r):
        return r.get("runKey") or r.get("case")

    passed = [r for r in all_results if r.get("taskOk") and r.get("assertOk")]
    task_failed = [r for r in all_results if not r.get("taskOk")]
    assert_failed = [r for r in all_results if r.get("taskOk") and not r.get("assertOk")]
    case_tiers = []
    for r in all_results:
        tier = {"case": r.get("case"), "runKey": _rid(r),
                "mode": r.get("mode") or None, "name": r.get("name")}
        if routes:
            tier["route"] = r.get("route")
            tier["shapeRoute"] = r.get("shapeRoute")
        tier.update(_tier_fields(r))
        case_tiers.append(tier)
    delivered = [t for t in case_tiers if t.get("bricks") is not None]
    target_met = [t for t in delivered if t.get("targetBlocksOk") is True]
    feature_met = [t for t in delivered if t.get("requirementOk")]
    case_entries = []
    for r in all_results:
        # 路线臂的 arm 是 <route>-<mode>，不能误用真实 mode 当证据目录名
        arm_for_path = (r.get("arm") or r.get("mode")) if routes else (r.get("mode") or r.get("arm"))
        entry = {
            "case": r.get("case"), "runKey": _rid(r), "mode": r.get("mode") or None,
            "name": r.get("name"), "jobId": r.get("job_id"),
            "runId": r.get("runId"), "status": r.get("status"), "outcome": r.get("outcome"),
            "taskOk": r.get("taskOk"), "assertOk": r.get("assertOk"),
            "elapsedS": r.get("elapsedFinal") or r.get("elapsedS"),
            "modeCheck": r.get("modeCheck"),
            "requirement": _tier_fields(r),
            "paths": {
                "json": os.path.relpath(record_path(outdir, {
                    "id": r.get("case"), "arm": arm_for_path}), ROOT),
            },
        }
        if routes:
            entry["route"] = r.get("route")
            entry["shapeRoute"] = r.get("shapeRoute")
            entry["routeCheck"] = r.get("routeCheck")
        case_entries.append(entry)
    summary = {
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "baseUrl": args.base_url,
        "outdir": outdir,
        "total": len(cases),
        "recorded": len(all_results),
        "passed": len(passed),
        "taskFailed": len(task_failed),
        "assertFailed": len(assert_failed),
        "failedIds": [_rid(r) for r in task_failed],
        "assertFailedIds": [_rid(r) for r in assert_failed],
        # 环境原因（模型端点限流）失败的任务：单列披露，不与产品失败混为一谈
        "envRateLimited": [_rid(r) for r in all_results if is_rate_limited(r)],
        # 同条件复跑留痕：每一轮复跑了哪些任务（原失败记录在 <CASE>/<arm>/env-failed-r*.json）
        "envRetryPasses": env_retry_log,
        "modes": list(modes) if modes else None,
        # 复杂度分两层展示：需求达标档判失败；能力回归档只记录对比。
        "requirementTier": {
            "delivered": len(delivered),
            "targetBlocksMet": len(target_met),
            "requirementMet": len(feature_met),
            "targetRatioRule": "bricks/targetBlocks >= 0.5（冻结容差）",
            "baselineBricksRatioMedian": 0.29,
            "cases": case_tiers,
        },
        "regressionTier": {
            "note": "当前能力回归档只记录与 2026-11-02 基线（体素中位 650、预估 705、"
                    "体素/零件比 7.98）的对比，不参与失败判定",
            "baselineVoxelsMedian": 650,
            "baselinePlannedVoxelsMedian": 705,
            "baselineVoxelsPerPieceMedian": 7.98,
            "cases": case_tiers,
        },
        "boundaries": boundaries,
        "cases": case_entries,
    }
    if routes:
        summary["routes"] = list(routes)
    atomic_write_json(os.path.join(outdir, "summary.json"), summary)
    with open(os.path.join(outdir, "summary.md"), "w", encoding="utf-8") as f:
        f.write(f"# 浏览器真实 LLM E2E 汇总\n\n生成时间：{summary['generatedAt']}\n\n")
        if routes:
            f.write(f"路线对照：{', '.join(routes)}（同题各臂相邻提交、奇偶交换先后；"
                    "实测 shapeRoute 逐例核对）\n\n")
            f.write("| 案例 | 路线 | 模式 | 名称 | job | run | 状态 | 结果 | 任务成功 | 断言通过 | 目标块数比 | 耗时(s) |\n")
            f.write("|---|---|---|---|---|---|---|---|---|---|---|---|\n")
            for r in all_results:
                tier = _tier_fields(r)
                f.write(f"| {r.get('case')} | {r.get('route') or '—'} | {r.get('mode') or '—'} | "
                        f"{r.get('name')} | `{r.get('job_id')}` | `{r.get('runId')}` | "
                        f"{r.get('status')} | {r.get('outcome')} | {r.get('taskOk')} | {r.get('assertOk')} | "
                        f"{_ratio_text(tier.get('bricksRatio'))} | "
                        f"{r.get('elapsedFinal') or r.get('elapsedS')} |\n")
        else:
            f.write("| 案例 | 模式 | 名称 | job | run | 状态 | 结果 | 任务成功 | 断言通过 | 目标块数比 | 耗时(s) |\n")
            f.write("|---|---|---|---|---|---|---|---|---|---|---|\n")
            for r in all_results:
                tier = _tier_fields(r)
                f.write(f"| {r.get('case')} | {r.get('mode') or '—'} | {r.get('name')} | `{r.get('job_id')}` | `{r.get('runId')}` | "
                        f"{r.get('status')} | {r.get('outcome')} | {r.get('taskOk')} | {r.get('assertOk')} | "
                        f"{_ratio_text(tier.get('bricksRatio'))} | "
                        f"{r.get('elapsedFinal') or r.get('elapsedS')} |\n")
        f.write(f"\n通过 {len(passed)}/{len(cases)}；任务失败 {summary['failedIds']}；"
                f"任务成功但断言未过 {summary['assertFailedIds']}\n")
        if summary.get("envRateLimited"):
            f.write(f"\n环境原因失败（模型端点限流 HTTP 429，可同条件复跑并披露）："
                    f"{summary['envRateLimited']}\n")
        f.write("\n## 需求达标档（判失败）\n\n")
        f.write(f"目标块数比规则：{summary['requirementTier']['targetRatioRule']}；"
                f"有交付 {len(delivered)} 例中目标块数达标 {len(target_met)} 例，"
                f"断言全部达标 {len(feature_met)} 例。\n\n")
        f.write("| 案例 | 目标块数 | 实际零件 | 目标块数比 | 达标 |\n|---|---|---|---|---|\n")
        for t in case_tiers:
            f.write(f"| {t.get('case')} | {t.get('targetBlocks') if t.get('targetBlocks') else '—'} | "
                    f"{t.get('bricks') if t.get('bricks') is not None else '—'} | "
                    f"{_ratio_text(t.get('bricksRatio'))} | {t.get('targetBlocksOk')} |\n")
        f.write("\n## 当前能力回归档（只记录，不判失败）\n\n")
        f.write(f"基线：交付体素中位 650、规划预估中位 705、体素/零件比中位 7.98、"
                f"目标块数比中位 29%。\n\n")
        f.write("| 案例 | 体素/零件 | 基线体素/零件 | 最终门禁来源 | 最终门禁 | 版本覆盖 | 评审过期 |\n"
                "|---|---|---|---|---|---|---|\n")
        for t in case_tiers:
            f.write(f"| {t.get('case')} | {t.get('voxelsPerPiece') if t.get('voxelsPerPiece') is not None else '—'} | "
                    f"{t.get('baselineVoxelsPerPiece')} | {t.get('finalGateSource')} | "
                    f"{t.get('finalGateOk')} | {t.get('versionOverwrites')} | {t.get('reviewStale')} |\n")
    log(f"汇总：通过 {len(passed)}/{len(cases)}，任务失败 {summary['failedIds']}，"
        f"断言未过 {summary['assertFailedIds']}；输出 {outdir}")
    if summary["recorded"] < len(cases):
        log("⚠ 有案例未记录结果（运行中断？），汇总不完整")
        return 2
    ok = len(passed) == len(cases)
    return 0 if (ok or args.allow_failures) else 1


if __name__ == "__main__":
    sys.exit(main())
