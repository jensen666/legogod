# -*- coding: utf-8 -*-
"""3D 工作室取证与规模开关生效值取证的离线自检（不调用真实 LLM）。

目的：tools/e2e_browser_20.py 新增的 3D 交互取证与「服务端生效值」判定需要被验证，
但完整真实 E2E 要跑数小时并产生真实 LLM 费用。本脚本用**本地假服务 + 真实前端代码
+ 真实 Chromium** 做离线核对：

  1. 用 artifacts 里既有的真实方案/模型产物当夹具（只读），让前端真的渲染出成品；
  2. 起一个本地假服务：派发真实 web/ 目录的页面与脚本，只把 API 换成假数据
     （/api/job、/api/parts、/files/*），不触发任何 LLM 调用；
  3. 真实打开 /jobs/<id>?tab=studio，跑 tools.e2e_browser_20.studio_interactions，
     核对：拖拽旋转/滚轮缩放真的改变了画布像素、零件清单读到了行、
     点「下一步」后步号真的推进；
  4. 跑 studio_cross_check 的正向用例（与服务端方案一致）与反向用例
     （故意把件数改错，确认能抓到不一致，而不是静默通过）；
  5. 跑 scale_detail_effective 的 on/off 两种服务端记录，确认判定符合预期。

用法：
    python -m tools.e2e_studio_selfcheck
    python -m tools.e2e_studio_selfcheck --keep    # 保留截图目录便于人工复核

退出码：全部核对通过 = 0；有核对不通过 = 1；环境不可用（如 Chromium 缺失）= 2。
"""
import argparse
import glob
import json
import os
import shutil
import sys
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import e2e_browser_20  # noqa: E402

WEB_DIR = os.path.join(ROOT, "web")
JOB_ID = "selfcheck01"
MODEL_NAME = "selfcheck_model.json"
SOLUTION_NAME = "selfcheck_solution.json"


def log(msg):
    line = f"[e2e-studio-selfcheck] {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)


# ------------------------------------------------------------------ 夹具选择
def _pick_fixture():
    """从 artifacts 里挑一对同 run 的真实方案/模型（只读，不修改任何产物）。"""
    models = {}
    for path in glob.glob(os.path.join(ROOT, "artifacts", "model_*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        run_id = data.get("runId")
        if run_id and data.get("layers") and data.get("grid"):
            models.setdefault(run_id, (path, data))
    for path in sorted(glob.glob(os.path.join(ROOT, "artifacts", "solution_*.json"))):
        try:
            with open(path, encoding="utf-8") as f:
                sol = json.load(f)
        except (OSError, ValueError):
            continue
        steps = sol.get("steps") or []
        usage = sol.get("usage") or {}
        if not steps or not usage:
            continue
        run_id = sol.get("runId")
        if run_id in models:
            mpath, model = models[run_id]
            if len(steps) != sum(int(v) for v in usage.values()):
                continue
            return mpath, model, path, sol
    raise RuntimeError("artifacts 里找不到成套的 model/solution 夹具")


# ------------------------------------------------------------------ 本地假服务
class _FakeServer:
    """派发真实前端页面/脚本 + 假 API 数据（零 LLM 调用）。"""

    def __init__(self, job):
        self.job = job
        self.files = {MODEL_NAME: job["_model"], SOLUTION_NAME: job["_solution"]}
        self.parts = job["_parts"]
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def _reply(self, status, body, ctype="application/json; charset=utf-8"):
                data = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                owner._handle_get(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def _handle_get(self, handler):
        raw = handler.path
        path = raw.split("?", 1)[0]
        if path.startswith("/api/job/"):
            handler._reply(200, json.dumps(self.job["payload"], ensure_ascii=False))
        elif path.startswith("/api/jobs"):
            handler._reply(200, json.dumps({"running": [], "total": 0, "jobs": []}))
        elif path.startswith("/api/parts"):
            handler._reply(200, json.dumps({"parts": self.parts}, ensure_ascii=False))
        elif path.startswith("/api/health"):
            handler._reply(200, json.dumps({"ok": True, "apiVersion": "selfcheck",
                                            "status": "ok", "role": "selfcheck"}))
        elif path.startswith("/files/"):
            name = path[len("/files/"):]
            if name in self.files:
                handler._reply(200, json.dumps(self.files[name], ensure_ascii=False))
            else:
                handler._reply(404, json.dumps({"error": "not found"}))
        elif path.startswith("/web/"):
            rel = path[len("/web/"):]
            target = os.path.normpath(os.path.join(WEB_DIR, rel))
            if target.startswith(WEB_DIR) and os.path.isfile(target):
                ctype = ("text/javascript; charset=utf-8" if target.endswith(".js")
                         else "text/css; charset=utf-8" if target.endswith(".css")
                         else "text/html; charset=utf-8")
                with open(target, "rb") as f:
                    handler._reply(200, f.read(), ctype)
            else:
                handler._reply(404, "not found", "text/plain; charset=utf-8")
        elif path == "/runtime-config.js":
            handler._reply(200, "window.LEGOGOD_CONFIG = window.LEGOGOD_CONFIG || { apiBaseUrl: '' };",
                           "text/javascript; charset=utf-8")
        elif path in ("/", "", "/index.html", "/history", "/parts") or path.startswith("/jobs/"):
            with open(os.path.join(WEB_DIR, "index.html"), "rb") as f:
                handler._reply(200, f.read(), "text/html; charset=utf-8")
        else:
            handler._reply(404, "not found", "text/plain; charset=utf-8")


# ------------------------------------------------------------------ 假任务载荷
def _build_job(model, solution, parts, scale_on):
    """拼一个「成功完成」的假任务：result 字段与真实服务端同构。"""
    steps = solution["steps"]
    usage = solution["usage"]
    metrics = {"targetBlocks": 260, "estimatedVoxels": 2600, "estimatedParts": 260 if scale_on else None,
               "actualVoxels": model.get("totalVoxels"), "actualParts": len(steps),
               "bricks": len(steps), "partRatio": (len(steps) / 260) if scale_on else None,
               "targetBlocksRatio": len(steps) / 260.0}
    record = {"runId": "selfcheck", "ok": True, "mode": "fidelity", "scaleMetrics": metrics,
              "scaleMetricsReason": None}
    result = {
        "ok": True, "error": None, "name": model.get("name") or "自检模型",
        "slug": "selfcheck", "grid": model["grid"], "layers": len(model["layers"]),
        "voxels": model.get("totalVoxels"), "revision": 0,
        "pieces": len(steps), "attempts": 1, "usage": usage,
        "colors": solution.get("colors") or {}, "colorFallbacks": [],
        "model_path": MODEL_NAME, "solution_path": SOLUTION_NAME, "md_path": None,
        "run_record": record, "outcome": "fidelity_success",
    }
    payload = {"id": JOB_ID, "status": "done", "mode": "fidelity", "desc": "自检需求",
               "logs": [{"kind": "info", "text": "自检日志"}], "live": None, "result": result}
    return {"payload": payload, "_model": model, "_solution": solution, "_parts": parts}


# ------------------------------------------------------------------ 核对项
def _run_checks(page, server, outdir):
    """真实浏览器跑一遍取证流程，返回核对结果列表 [(名称, 是否通过, 说明)]。"""
    checks = []
    base = server.base_url
    page.goto(f"{base}/jobs/{JOB_ID}?tab=studio", wait_until="load")
    page.wait_for_selector("[data-pane]", timeout=30000)
    page.wait_for_timeout(2500)

    # 真实交互取证
    studio = e2e_browser_20.studio_interactions(page, JOB_ID, outdir)
    checks.append(("3D 交互整体无错误", bool(studio.get("ok")),
                   "；".join(studio.get("errors") or [])[:300]))
    model = studio.get("model") or {}
    checks.append(("目标模型拖拽旋转改变了画布", bool(model.get("rotated")),
                   f"before={model.get('before')} after={model.get('afterRotate')}"))
    checks.append(("目标模型滚轮缩放改变了画布", bool(model.get("zoomed")),
                   f"after={model.get('afterRotate')} zoom={model.get('afterZoom')}"))
    parts = studio.get("parts") or {}
    table = parts.get("table") or {}
    checks.append(("零件清单读到了行", bool(table.get("dataRows")),
                   f"dataRows={table.get('dataRows')} totalPieces={table.get('totalPieces')} "
                   f"usageSum={table.get('usageSum')}"))
    build = studio.get("build") or {}
    checks.append(("拼装模拟步号推进", bool(build.get("advanced")),
                   f"{build.get('before')} → {build.get('after')}"))
    checks.append(("工作室状态已复位", bool(studio.get("stateReset")), "sessionStorage 已清理"))

    # 与服务端方案的正向交叉核对：拼装步骤页的条目数也要按真实页面读出来
    page.goto(f"{base}/jobs/{JOB_ID}?tab=steps", wait_until="load")
    page.wait_for_selector("[data-pane]", timeout=30000)
    page.wait_for_timeout(1200)
    steps_pieces = page.evaluate(
        "() => document.querySelectorAll('[data-pane] li[data-piece]').length")
    job = server.job["payload"]
    result = job["result"]
    cross = e2e_browser_20.studio_cross_check(studio, result, steps_pieces=steps_pieces)
    checks.append(("与服务端方案一致", bool(cross.get("ok")),
                   f"stepsPieces={steps_pieces} " + "；".join(cross.get("errors") or [])[:300]))

    # 反向用例：故意把服务端件数改错，必须被抓到（不能静默通过）
    broken = dict(result)
    broken["pieces"] = int(result["pieces"]) + 7
    cross_bad = e2e_browser_20.studio_cross_check(studio, broken, steps_pieces=steps_pieces)
    checks.append(("件数对不上能被抓到", not cross_bad.get("ok"),
                   "；".join(cross_bad.get("errors") or [])[:300]))

    # 反向用例：页面没有任何零件/步骤，必须被抓到
    empty = {"parts": {"table": {"present": True, "dataRows": 0, "totalPieces": None,
                                 "usageSum": 0}},
             "build": {"totalSteps": None}}
    cross_empty = e2e_browser_20.studio_cross_check(empty, result, steps_pieces=None)
    checks.append(("页面无零件/步骤能被抓到", not cross_empty.get("ok"),
                   "；".join(cross_empty.get("errors") or [])[:300]))
    return checks, studio


def _run_finalize_check(page, server, outdir, case_dir):
    """整体跑一遍 finalize_case：确认新增证据真的落盘、且接线没有把正常案例判失败。"""
    checks = []
    rec = {"case": "SC01", "name": "自检案例", "desc": "自检需求", "job_id": JOB_ID,
           "baseUrl": server.base_url, "started": 0.0, "status": "done", "taskOk": True,
           "runId": None, "page": page, "ui": {}}
    try:
        final = e2e_browser_20.finalize_case(rec, outdir, case_dir)
    except Exception as exc:  # noqa: BLE001
        log(f"❌ finalize_case 异常：{exc}\n{traceback.format_exc()[:800]}")
        return [("finalize_case 可执行", False, str(exc)[:300])]
    studio_checks = final.get("studioChecks") or {}
    checks.append(("finalize 落盘 studioChecks", bool(studio_checks.get("ok")),
                   "；".join(studio_checks.get("errors") or [])[:300]))
    checks.append(("finalize 落盘 scaleDetailEffective",
                   (final.get("scaleDetailEffective") or {}).get("value") == "on",
                   str((final.get("scaleDetailEffective") or {}).get("reason"))[:200]))
    checks.append(("逐题 JSON 有 studioChecks 字段",
                   "studioChecks" in final, "rec 字段齐全"))
    checks.append(("studio-checks.json 已落盘",
                   os.path.isfile(os.path.join(case_dir, "studio-checks.json")),
                   os.path.join(case_dir, "studio-checks.json")))
    case_json = os.path.join(outdir, "SC01.json")
    checks.append(("<CASE>.json 已落盘且含新字段",
                   os.path.isfile(case_json)
                   and "studioChecks" in json.load(open(case_json, encoding="utf-8")),
                   case_json))
    # 正常案例不应因为 3D 取证被判失败（断言本身因无真实 run 记录会被跳过，这里只看 3D 部分）
    checks.append(("3D 取证未引入失败原因", not studio_checks.get("errors"),
                   "；".join(studio_checks.get("errors") or [])[:300]))
    return checks


def _run_switch_checks(server):
    """规模开关生效值判定：on/off 两种服务端记录都要判对。"""
    checks = []
    on = e2e_browser_20.scale_detail_effective(server.job["payload"])
    checks.append(("开关生效值 on 判定", on.get("value") == "on",
                   f"value={on.get('value')} reason={on.get('reason')}"))
    off_payload = json.loads(json.dumps(server.job["payload"]))
    metrics = off_payload["result"]["run_record"]["scaleMetrics"]
    metrics["estimatedParts"] = None
    metrics["partRatio"] = None
    off = e2e_browser_20.scale_detail_effective(off_payload)
    checks.append(("开关生效值 off 判定", off.get("value") == "off",
                   f"value={off.get('value')} reason={off.get('reason')}"))
    empty_payload = json.loads(json.dumps(server.job["payload"]))
    empty_payload["result"]["run_record"].pop("scaleMetrics")
    unknown = e2e_browser_20.scale_detail_effective(empty_payload)
    checks.append(("缺少规模指标判为 unknown", unknown.get("value") == "unknown",
                   f"value={unknown.get('value')} reason={unknown.get('reason')}"))
    return checks


def main(argv=None):
    ap = argparse.ArgumentParser(description="3D 工作室取证与开关生效值的离线自检")
    ap.add_argument("--keep", action="store_true", help="保留临时目录（截图等）便于人工复核")
    args = ap.parse_args(argv)

    tmp = tempfile.mkdtemp(prefix="legogod-studio-selfcheck-")
    try:
        mpath, model, spath, solution = _pick_fixture()
        from legogod.parts_library import PARTS
        job = _build_job(model, solution, PARTS, scale_on=True)
        server = _FakeServer(job)
        log(f"夹具：{os.path.basename(mpath)} / {os.path.basename(spath)}"
            f"（{len(solution['steps'])} 块零件）")
        log(f"假服务：{server.base_url}")
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # noqa: BLE001
            log(f"❌ Playwright 不可用：{exc}")
            return 2
        pw = None
        browser = None
        try:
            pw = sync_playwright().start()
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            log(f"❌ Chromium 不可用：{exc}")
            if pw is not None:
                try:
                    pw.stop()
                except Exception:  # noqa: BLE001
                    pass
            return 2
        try:
            ctx = browser.new_context(viewport={"width": 1440, "height": 900}, locale="zh-CN")
            page = ctx.new_page()
            page.set_default_timeout(60000)
            console_errors = []
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            try:
                checks, studio = _run_checks(page, server, tmp)
            except Exception as exc:  # noqa: BLE001
                log(f"❌ 取证流程异常：{exc}\n{traceback.format_exc()[:800]}")
                return 1
            checks += _run_switch_checks(server)
            # finalize_case 整体接线：新增证据要真的落盘，且不能把正常案例判失败
            case_dir = os.path.join(tmp, "SC01")
            os.makedirs(case_dir, exist_ok=True)
            checks += _run_finalize_check(page, server, tmp, case_dir)
            # WebGL 不可用时前端会报错：这属于环境降级，如实说明，不当成取证通过
            webgl_errors = [e for e in console_errors if "WebGL" in e or "THREE" in e]
            if webgl_errors:
                log(f"⚠ 前端 WebGL 报错（环境降级）：{webgl_errors[:2]}")
        finally:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                pw.stop()
            except Exception:  # noqa: BLE001
                pass
            server.close()

        failed = 0
        for name, ok, detail in checks:
            log(f"{'✔' if ok else '✘'} {name}" + (f" —— {detail}" if detail else ""))
            if not ok:
                failed += 1
        log(f"核对项 {len(checks)}，不通过 {failed}")
        return 0 if failed == 0 else 1
    finally:
        if args.keep:
            log(f"临时目录保留：{tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
