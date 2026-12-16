# -*- coding: utf-8 -*-
"""D/E 造型路线外部服务探测工具（少量真实调用，记录耗时/用量/费用可得性）。

用法（在项目根目录执行，密钥只从 .env / 环境变量读取，不打印）：
  python -m tools.shape_media_probe models
  python -m tools.shape_media_probe image --model <图像模型> --size 1024x1024 --quality low
  python -m tools.shape_media_probe vision --model <视觉模型> --image artifacts/.../ref.png
  python -m tools.shape_media_probe mesh

所有请求带 User-Agent: legogod/1.0（服务端缺此头会 403）。
若配置了 LEGOGOD_ALLOWED_MODELS，模型必须在允许清单内才会发出请求。
探测产物默认落 artifacts/shape-eval/media-probe/；费用优先读服务端 usage 中的计费原值，
没有则显式记 costKnown=false / cost=null，不按 0 计。

另含 E 路线可复用体素化底座（fit_mesh_vertices / voxelize_mesh）：仅作未来接入真实文本→3D Mesh
服务时的纯函数基础，本轮外部 Mesh 服务缺失、E 记为「未验证」，该函数**不作为 E 路线结果**。
"""
import argparse
import base64
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from legogod.llm import config, model_allowed  # noqa: E402
from legogod.run_observability import extract_usage_cost  # noqa: E402

DEFAULT_OUT = os.path.join("artifacts", "shape-eval", "media-probe")
UA = "legogod/1.0"
# 仅作保守关键词线索（不针对特定服务商型号），不代表服务端能力声明。
IMAGE_MODEL_HINTS = ("image", "diffusion", "txt2img", "text-to-image")
MESH_MODEL_HINTS = ("3d", "mesh", "voxel")
VISION_MODEL_HINTS = ("vision", "vl", "vlm", "multimodal", "omni")
MESH_ROUTES = ("/3d", "/3d/generations", "/3d/models", "/mesh", "/meshes",
               "/mesh/generations", "/models/3d", "/3d/tasks")


def _out_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


def _request_json(url, body=None, method=None, timeout=180, auth=True):
    """发一次 HTTP 请求并返回 (status, headers, parsed_or_text, elapsed)。"""
    cfg = config()
    if isinstance(body, dict) and "model" in body and not model_allowed(body.get("model")):
        # 探针同样受模型允许清单约束（LEGOGOD_ALLOWED_MODELS），避免误用未授权模型产生费用
        return 403, {}, {"error": f"模型 {body.get('model')!r} 不在允许清单内"
                                  "（LEGOGOD_ALLOWED_MODELS）；探针已拒绝，未发出请求"}, 0.0
    headers = {"User-Agent": UA, "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if auth:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method=method or ("POST" if body is not None else "GET"))
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            status = getattr(r, "status", 200)
            hdrs = dict(r.headers)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        status, hdrs = e.code, dict(e.headers or {})
    except Exception as e:  # noqa: BLE001 - 探测要记录失败原因而不是中断
        return None, {}, {"error": f"{type(e).__name__}: {e}"}, round(time.time() - t0, 2)
    elapsed = round(time.time() - t0, 2)
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = raw[:2000]
    return status, hdrs, parsed, elapsed


def _extract_cost(body):
    """提取可见计费：usage 顶层的 list_cost / cost / total_cost 或子对象中的 list_cost。"""
    usage = (body or {}).get("usage") if isinstance(body, dict) else None
    return extract_usage_cost(usage)


def _usage_summary(body):
    usage = (body or {}).get("usage") if isinstance(body, dict) else None
    cost, cost_src = _extract_cost(body)
    return {
        "usage": usage,
        "cost": cost,
        "costSource": cost_src,
        "costKnown": cost is not None,
    }


def classify_models(ids):
    """按模型名的保守关键词归类（仅作探测线索，不代表服务端能力声明）。"""
    def pick(hints):
        return [m for m in ids if any(h in m.lower() for h in hints)]
    return {"image": pick(IMAGE_MODEL_HINTS), "mesh": pick(MESH_MODEL_HINTS),
            "vision": pick(VISION_MODEL_HINTS)}


def cmd_models(args):
    """GET /models：保存完整列表并汇总图像/视觉/3D 候选。"""
    cfg = config()
    out_dir = _out_dir(args.out)
    status, _hdrs, body, elapsed = _request_json(cfg["base_url"] + "/models", timeout=60)
    ids = sorted(m.get("id", "") for m in (body.get("data") or [])
                 if isinstance(m, dict)) if isinstance(body, dict) else []
    groups = classify_models(ids)
    result = {
        "probe": "models",
        "baseUrl": cfg["base_url"],
        "status": status,
        "elapsedS": elapsed,
        "count": len(ids),
        "ids": ids,
        "groups": groups,
        "cost": None,
        "costKnown": False,
        "costNote": "/models 不返回 usage；单次调用耗时可忽略",
    }
    path = os.path.join(out_dir, "models.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"result": result, "raw": body}, f, ensure_ascii=False, indent=2)
    print(f"[models] status={status} count={len(ids)} elapsed={elapsed}s -> {path}")
    for k, vals in groups.items():
        print(f"  {k}({len(vals)}): {'、'.join(vals) if vals else '(无)'}")
    if args.all:
        print("全部模型：")
        for i in ids:
            print("  " + i)
    return result


def _decode_image(item, out_dir, stem):
    """把 /images/generations 返回项落盘为 PNG；返回文件路径。"""
    if item.get("b64_json"):
        raw = base64.b64decode(item["b64_json"])
        path = os.path.join(out_dir, stem + ".png")
        with open(path, "wb") as f:
            f.write(raw)
        return path, len(raw)
    if item.get("url"):
        req = urllib.request.Request(item["url"], headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=120) as r:
            raw = r.read()
        path = os.path.join(out_dir, stem + ".png")
        with open(path, "wb") as f:
            f.write(raw)
        return path, len(raw)
    return None, 0


def cmd_image(args):
    """POST /images/generations：记录耗时、响应结构、usage 与费用可得性，图片落盘。"""
    cfg = config()
    out_dir = _out_dir(args.out)
    if not args.model:
        raise SystemExit("[image] 请用 --model 指定图像模型（若配置了 LEGOGOD_ALLOWED_MODELS，"
                         "该模型需在允许清单内）")
    body = {
        "model": args.model,
        "prompt": args.prompt,
        "n": args.n,
        "size": args.size,
        "response_format": "b64_json",
    }
    if args.quality:
        body["quality"] = args.quality
    if args.extra:
        body.update(json.loads(args.extra))
    status, _hdrs, resp, elapsed = _request_json(
        cfg["base_url"] + "/images/generations", body=body, timeout=args.timeout)
    result = {
        "probe": "image", "model": args.model, "request": body,
        "status": status, "elapsedS": elapsed, "ok": False,
        "imagePath": None, "imageBytes": 0, "imageSize": None,
        "responseKeys": sorted(resp.keys()) if isinstance(resp, dict) else None,
        "immediateUsage": (resp.get("usage") if isinstance(resp, dict) else None),
        "error": None, **_usage_summary(resp if isinstance(resp, dict) else {}),
    }
    if status == 200 and isinstance(resp, dict) and resp.get("data"):
        item = resp["data"][0]
        try:
            path, nbytes = _decode_image(item, out_dir, args.name)
            result.update({"ok": path is not None, "imagePath": path, "imageBytes": nbytes})
            if path:
                try:
                    from PIL import Image
                    with Image.open(path) as im:
                        result["imageSize"] = list(im.size)
                except Exception as e:  # noqa: BLE001 - 缺 Pillow 不影响探测
                    result["imageSizeError"] = str(e)
        except Exception as e:  # noqa: BLE001 - 落盘失败如实记录
            result["error"] = f"decode_failed: {type(e).__name__}: {e}"
    elif status != 200:
        result["error"] = (json.dumps(resp, ensure_ascii=False)[:800] if not isinstance(resp, str)
                           else resp[:800])
    elif isinstance(resp, dict) and resp.get("data"):
        result["error"] = "empty_image_data"
    path = os.path.join(out_dir, f"probe_image_{args.name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"result": result, "raw": resp if not isinstance(resp, dict)
                   or not resp.get("data") else {k: v for k, v in resp.items() if k != "data"}},
                  f, ensure_ascii=False, indent=2)
    print(f"[image] model={args.model} size={args.size} quality={args.quality} status={status} "
          f"elapsed={elapsed}s ok={result['ok']} image={result['imagePath']} "
          f"costKnown={result['costKnown']} cost={result['cost']}")
    if result["error"]:
        print(f"  error: {result['error'][:500]}")
    return result


def cmd_vision(args):
    """POST /chat/completions（image_url）：验证视觉读取能力并记录 usage/费用。"""
    cfg = config()
    out_dir = _out_dir(args.out)
    model = args.model or (cfg.get("model") or "")
    if not model:
        raise SystemExit("[vision] 请用 --model 指定视觉模型，或配置 LEGOGOD_MODEL")
    with open(args.image, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    mime = "image/png"
    if args.image.lower().endswith((".jpg", ".jpeg")):
        mime = "image/jpeg"
    elif args.image.lower().endswith(".webp"):
        mime = "image/webp"
    messages = [
        {"role": "system", "content": "你是图像理解助手，只根据图片内容回答，不要猜测。"},
        {"role": "user", "content": [
            {"type": "text", "text": args.prompt},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
        ]},
    ]
    body = {"model": model, "messages": messages,
            "max_tokens": args.max_tokens, "temperature": 0}
    if args.reasoning_effort:
        body["reasoning_effort"] = args.reasoning_effort
    status, _hdrs, resp, elapsed = _request_json(
        cfg["base_url"] + "/chat/completions", body=body, timeout=args.timeout)
    content = ""
    finish = None
    if isinstance(resp, dict):
        ch = (resp.get("choices") or [{}])[0]
        content = (ch.get("message") or {}).get("content") or ""
        finish = ch.get("finish_reason")
    result = {
        "probe": "vision", "model": model, "image": args.image,
        "imageBytes": os.path.getsize(args.image), "prompt": args.prompt,
        "status": status, "elapsedS": elapsed, "ok": status == 200 and bool(content.strip()),
        "finish": finish, "content": content,
        "error": None if status == 200 else (
            json.dumps(resp, ensure_ascii=False)[:800] if not isinstance(resp, str) else resp[:800]),
        **_usage_summary(resp if isinstance(resp, dict) else {}),
    }
    path = os.path.join(out_dir, f"probe_vision_{args.name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"result": result, "raw": resp}, f, ensure_ascii=False, indent=2)
    print(f"[vision] model={model} image={args.image} status={status} elapsed={elapsed}s "
          f"ok={result['ok']} finish={finish} costKnown={result['costKnown']} cost={result['cost']}")
    if content:
        print("  content: " + content.replace("\n", " ")[:400])
    if result["error"]:
        print(f"  error: {result['error'][:500]}")
    return result


def cmd_mesh(args):
    """探测常见文本→3D Mesh 端点（只发无效空体，不触发真实生成）。"""
    cfg = config()
    out_dir = _out_dir(args.out)
    base = cfg["base_url"]
    root = base.rsplit("/v1", 1)[0] if base.endswith("/v1") else base
    probes = []
    for route in MESH_ROUTES:
        for origin, url in (("base", base + route), ("root", root + route)):
            status, _h, body, elapsed = _request_json(url, body={}, timeout=30)
            snippet = (json.dumps(body, ensure_ascii=False) if not isinstance(body, str)
                       else body)[:300]
            probes.append({"origin": origin, "route": route, "url": url, "status": status,
                           "elapsedS": elapsed, "bodySnippet": snippet,
                           "looksLikeExistingRoute": status not in (404, 405, 501)
                           if isinstance(status, int) else None})
    result = {
        "probe": "mesh", "baseUrl": base, "routes": list(MESH_ROUTES),
        "note": "只发空 JSON 体探测路由是否存在；不提交真实 3D 生成请求，不触发费用。",
        "endpointHits": [p for p in probes if p["looksLikeExistingRoute"]],
        "probes": probes, "cost": None, "costKnown": False,
    }
    path = os.path.join(out_dir, "probe_mesh.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    hits = result["endpointHits"]
    print(f"[mesh] probed {len(probes)} routes, existing-like hits={len(hits)} -> {path}")
    for p in hits:
        print(f"  HIT {p['origin']}{p['route']} status={p['status']} body={p['bodySnippet'][:160]}")
    if not hits:
        print("  所有常见 3D 路由均 404/405/501：服务端未暴露文本→3D Mesh 端点")
    return result


def build_parser():
    p = argparse.ArgumentParser(description="D/E 路线外部服务探测")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("models")
    m.add_argument("--out", default=DEFAULT_OUT)
    m.add_argument("--all", action="store_true", help="打印全部模型 id")
    m.set_defaults(func=cmd_models)

    i = sub.add_parser("image")
    i.add_argument("--model", default="",
                   help="图像模型（必填；若配置了 LEGOGOD_ALLOWED_MODELS 需在允许清单内）")
    i.add_argument("--prompt", default="一个用乐高积木拼成的红色小汽车，白色纯色背景，正面四分之三视角，棚拍光")
    i.add_argument("--size", default="1024x1024")
    i.add_argument("--quality", default="low")
    i.add_argument("--n", type=int, default=1)
    i.add_argument("--name", default="ref")
    i.add_argument("--timeout", type=int, default=300)
    i.add_argument("--extra", default="", help="JSON 字符串，合并进请求体（测试参数）")
    i.add_argument("--out", default=DEFAULT_OUT)
    i.set_defaults(func=cmd_image)

    v = sub.add_parser("vision")
    v.add_argument("--model", default="",
                   help="视觉模型（缺省用当前配置模型 LEGOGOD_MODEL；若配置了允许清单需在清单内）")
    v.add_argument("--image", required=True)
    v.add_argument("--prompt", default="图里是什么物体？它主要是什么颜色？请用一句话回答。")
    v.add_argument("--max-tokens", type=int, default=200)
    v.add_argument("--reasoning-effort", default="")
    v.add_argument("--timeout", type=int, default=180)
    v.add_argument("--name", default="vision")
    v.add_argument("--out", default=DEFAULT_OUT)
    v.set_defaults(func=cmd_vision)

    s = sub.add_parser("mesh")
    s.add_argument("--out", default=DEFAULT_OUT)
    s.set_defaults(func=cmd_mesh)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


# ---------------- E 路线可复用体素化底座（非本轮 E 路线结果） ----------------
def fit_mesh_vertices(vertices, grid_w, grid_d, n_layers):
    """统一尺度：顶点等比缩放并居中到 grid_w×grid_d×n_layers（模型 y 向上→层）；返回 (verts, scale)。"""
    pts = [(float(p[0]), float(p[1]), float(p[2])) for p in (vertices or [])]
    if not pts:
        raise ValueError("vertices 为空")
    if grid_w < 2 or grid_d < 2 or n_layers < 2:
        raise ValueError("grid 尺寸每轴至少为 2")
    xs, ys, zs = zip(*pts)
    spans = (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))
    if max(spans) <= 0:
        raise ValueError("退化网格：三轴跨度均为 0")
    lims = (grid_w - 1, n_layers - 1, grid_d - 1)
    scale = min(lim / sp for lim, sp in zip(lims, spans) if sp > 0)
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("无法计算统一尺度")
    centers = ((max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0, (max(zs) + min(zs)) / 2.0)
    targets = ((grid_w - 1) / 2.0, (n_layers - 1) / 2.0, (grid_d - 1) / 2.0)
    fitted = [((x - centers[0]) * scale + targets[0], (y - centers[1]) * scale + targets[1],
               (z - centers[2]) * scale + targets[2]) for (x, y, z) in pts]
    return fitted, scale


def voxelize_mesh(vertices, faces, grid_w, grid_d, n_layers, *, solid=True, density=1.0,
                  max_samples=200000):
    """可复用体素化底座：等比统一尺度 → 三角面采样 → 可选外部泛洪填充。

    仅作未来接入真实 Mesh 的底座，不作为本轮 E 路线结果；不做颜色/部位映射，不保证
    非封闭或自交网格的填充正确性。返回 {cells, surfaceCells, filledCells, scale, vertices}。
    """
    fitted, scale = fit_mesh_vertices(vertices, grid_w, grid_d, n_layers)
    if not isinstance(faces, (list, tuple)) or not faces:
        raise ValueError("faces 为空")
    surface, sampled = set(), 0
    for face in faces:
        if not (isinstance(face, (list, tuple)) and len(face) == 3):
            raise ValueError(f"face 必须是三个顶点下标：{face!r}")
        try:
            ia, ib, ic = (int(i) for i in face)
        except (TypeError, ValueError):
            raise ValueError(f"face 下标非法：{face!r}") from None
        if not all(0 <= i < len(fitted) for i in (ia, ib, ic)):
            raise ValueError(f"face 下标越界：{face!r}")
        p0, p1, p2 = fitted[ia], fitted[ib], fitted[ic]
        e = max(math.dist(p0, p1), math.dist(p1, p2), math.dist(p2, p0))
        n = max(1, int(math.ceil(e * max(0.1, float(density)))))
        for i in range(n + 1):
            for j in range(n + 1 - i):
                u, v = i / n, j / n
                w = 1.0 - u - v
                sampled += 1
                if sampled > max_samples:
                    raise ValueError(f"采样点超过上限 {max_samples}（网格过密或 density 过大）")
                px, py, pz = (p0[k] * w + p1[k] * u + p2[k] * v for k in range(3))
                surface.add((min(max(int(round(px)), 0), grid_w - 1),
                             min(max(int(round(py)), 0), n_layers - 1),
                             min(max(int(round(pz)), 0), grid_d - 1)))
    cells = set(surface)
    if solid:
        outside, stack = set(), []
        for x in range(grid_w):
            for y in range(n_layers):
                for z in range(grid_d):
                    if (x, y, z) not in surface and (
                            x in (0, grid_w - 1) or y in (0, n_layers - 1) or z in (0, grid_d - 1)):
                        outside.add((x, y, z)); stack.append((x, y, z))
        while stack:
            x, y, z = stack.pop()
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                nb = (x + dx, y + dy, z + dz)
                if (0 <= nb[0] < grid_w and 0 <= nb[1] < n_layers and 0 <= nb[2] < grid_d
                        and nb not in surface and nb not in outside):
                    outside.add(nb); stack.append(nb)
        cells = {(x, y, z) for x in range(grid_w) for y in range(n_layers)
                 for z in range(grid_d)} - outside
    return {"cells": cells, "surfaceCells": len(surface), "filledCells": len(cells) - len(surface),
            "scale": scale, "vertices": fitted}


if __name__ == "__main__":
    main()
