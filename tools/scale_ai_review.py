# -*- coding: utf-8 -*-
"""AI 盲评（§4.3 视觉对照的 AI 代评）：逐对判定左胜/右胜/持平并给出可见理由。

设计要点（对应需求 §4.3「评审时先隐藏版本、目标块数、实际块数和机器评分」）：
  * 本工具**只读匿名评审表**（review-sheet.json），不读 views/manifest.json，
    因此模型与工具都拿不到左右↔版本映射；映射只在最后的揭晓环节由汇总工具使用；
  * 输入图：左侧成品四视图、右侧成品四视图、可选的等尺寸轮廓对照图；
  * 判据只看原文点名的形态要素与画面真实可见内容，不看块数/评分/版本；
  * 每对结果写入缓存文件，重跑不重复花费（--cache）。

用法：
    python -m tools.scale_ai_review \
        --review-sheet artifacts/e2e-20/20261219-scale-accept-version/views/review/review-sheet.json \
        --out artifacts/e2e-20/20261219-scale-accept-version/ai-review.json \
        --cache artifacts/e2e-20/20261219-scale-accept-version/ai-review-cache.json

注意：AI 代评只作参考基线，与真人评审分开记录，不得与真人胜率混成同一基线。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SCHEMA = "scale-ai-review/1"

RUBRIC = (
    "逐对只依据需求原文点名的形态要素（主体轮廓、点名部件、比例、负空间/层次）与成品观感判定"
    "左胜/右胜/持平；不看实际块数、目标块数、机器评分与版本。"
)

PROMPT = """你是乐高模型成品对照评审员。下面给出同一件需求的两个候选作品。

图 1：候选 L 的成品四视图拼图（从左到右：正视图、侧视图、俯视图、等轴测图），按最终方案的
      实际零件位置、方向与颜色渲染。
图 2：候选 R 的成品四视图拼图。
图 3（若提供）：两者的**等尺寸轮廓对照**——两侧按同一 px/体素 比例、同一画布、底部对齐渲染，
      并带比例尺；画面里左半是 L、右半是 R。

需求原文（用户原话）：
{desc}

判定要求：
1. 只依据原文点名的形态要素（主体轮廓、点名部件、比例、负空间/层次）与画面里真实可见的内容判断；
2. 不要猜测实际用了多少块、目标块数是多少，也不要依据画面占比大小判断精细度；
3. 判断精细度时以等尺寸轮廓对照为准：轮廓更完整、收分更多、层次更分明才算更精细；
4. 只有当两侧形态要素都等价成立时才判持平。

只输出一个 JSON 对象（不要输出其他内容）：
{{"winner": "left|right|tie",
 "reason": "一到两句可见理由，指出具体部位（不要空话）",
 "leftVisible": ["左侧真实可见的形态要素"],
 "rightVisible": ["右侧真实可见的形态要素"],
 "detailDiff": ["两侧在轮廓/收分/层次上的可见差别"],
 "degradedSide": "left|right|none"}}"""


# ================================================================ 基础工具
def _now_iso():
    import datetime
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def _rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return str(path)


def _abs(path):
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


def _image_part(path):
    """读 PNG 并转成 data URL（不落盘、不打印密钥）。"""
    with open(path, "rb") as fh:
        raw = fh.read()
    mime = "image/png" if path.lower().endswith(".png") else "image/jpeg"
    return {"type": "image_url",
            "image_url": {"url": "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))}}


def _resolve(review_sheet_path, rel_path):
    """评审表里的图片路径相对 review/ 目录解析。"""
    base = os.path.dirname(os.path.abspath(_abs(review_sheet_path)))
    return os.path.normpath(os.path.join(base, rel_path))


def _parse_json(text):
    """从模型输出里提取 JSON（复用 llm.parse_json 的括号平衡容错）。"""
    if not text:
        return None
    from legogod import llm
    try:
        obj = llm.parse_json(text)
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


# ================================================================ 评审
def _judge_pair(pair, images_root, model=None, max_requests=2, verbose=True):
    """判定一对：返回 {winner, reason, leftVisible, rightVisible, detailDiff, degradedSide, error}。"""
    from legogod import llm

    desc = str(pair.get("requirement") or "")
    content = [{"type": "text", "text": PROMPT.format(desc=desc)}]
    for label, key in (("图 1：候选 L", "leftImage"), ("图 2：候选 R", "rightImage")):
        rel = pair.get(key)
        if not rel:
            continue
        path = _resolve(images_root, rel)
        if not os.path.isfile(path):
            return {"winner": None, "error": f"图片缺失：{rel}"}
        content.append({"type": "text", "text": label})
        content.append(_image_part(path))
    outline = pair.get("outlineEqualImage")
    if outline:
        path = _resolve(images_root, outline)
        if os.path.isfile(path):
            content.append({"type": "text", "text": "图 3：等尺寸轮廓对照（左半 L、右半 R）"})
            content.append(_image_part(path))
    messages = [
        {"role": "system", "content": "你是严格的乐高模型成品对照评审员，只输出 JSON。"},
        {"role": "user", "content": content},
    ]
    text, finish, requests = "", None, 0
    parsed = {}
    for attempt in range(max(1, max_requests)):
        try:
            resp = llm.chat(messages, max_tokens=12000, temperature=0.2, verbose=verbose,
                            model=model)
        except Exception as exc:  # noqa: BLE001 - 单对失败不影响其它对
            return {"winner": None, "error": f"{type(exc).__name__}: {exc}"}
        requests += max(1, resp.get("requests", 1))
        text = resp.get("content") or ""
        finish = resp.get("finish")
        parsed = _parse_json(text) or {}
        if parsed:
            break
        if verbose:
            print(f"  [ai-review] {pair.get('pairId')} 第 {attempt + 1} 次未获得 JSON，重试")
    if not parsed:
        return {"winner": None, "error": "未获得结构化 JSON", "raw": text[:500]}
    winner = str(parsed.get("winner") or "").strip().lower()
    if winner not in ("left", "right", "tie"):
        return {"winner": None, "error": f"非法 winner：{parsed.get('winner')!r}", "raw": text[:500]}
    return {
        "winner": winner,
        "reason": str(parsed.get("reason") or "").strip(),
        "leftVisible": parsed.get("leftVisible") or [],
        "rightVisible": parsed.get("rightVisible") or [],
        "detailDiff": parsed.get("detailDiff") or [],
        "degradedSide": parsed.get("degradedSide") or "none",
        "requests": requests,
    }


def _load_cache(path):
    if path and os.path.isfile(_abs(path)):
        try:
            with open(_abs(path), encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("reviews"), list):
                return data
        except Exception:  # noqa: BLE001 - 缓存损坏就当没有
            pass
    return {"schemaVersion": SCHEMA, "reviews": []}


def run(review_sheet_path, out_path, cache_path=None, model=None, limit=None,
        use_outline=True, max_requests=2, verbose=True):
    """执行 AI 盲评；返回结果字典（不含左右↔版本映射）。"""
    sheet = json.load(open(_abs(review_sheet_path), encoding="utf-8"))
    pairs = sheet.get("pairs") or []
    if limit is not None:
        pairs = pairs[:limit]
    if not use_outline:
        for pair in pairs:
            pair.pop("outlineEqualImage", None)
            pair.pop("outlineOverlayImage", None)
    cache = _load_cache(cache_path)
    cached = {item.get("pairId"): item for item in cache.get("reviews") or []}
    reviews = []
    for index, pair in enumerate(pairs, 1):
        pair_id = pair.get("pairId")
        if pair_id in cached and cached[pair_id].get("winner"):
            result = dict(cached[pair_id])
            result["cached"] = True
        else:
            if verbose:
                print(f"[ai-review] {index}/{len(pairs)} {pair_id} 评审中…", flush=True)
            result = _judge_pair(pair, review_sheet_path, model=model,
                                 max_requests=max_requests, verbose=verbose)
            result["cached"] = False
        result["pairId"] = pair_id
        reviews.append(result)
        if cache_path:
            cached[pair_id] = result
            cache["reviews"] = [cached[key] for key in sorted(cached)]
            cache["updatedAt"] = _now_iso()
            _write_json(_abs(cache_path), cache)
    answered = [r for r in reviews if r.get("winner")]
    left = len([r for r in answered if r["winner"] == "left"])
    right = len([r for r in answered if r["winner"] == "right"])
    tie = len([r for r in answered if r["winner"] == "tie"])
    summary = {
        "pairs": len(reviews), "answered": len(answered),
        "unanswered": len(reviews) - len(answered),
        "leftWins": left, "rightWins": right, "ties": tie,
        "note": "本表只按左/右计数；左右↔版本映射未参与判定，由揭晓环节单独还原。",
    }
    out = {
        "schemaVersion": SCHEMA,
        "reviewType": "AI 代评（§4.3 匿名成品对照 + 等尺寸轮廓对照）",
        "reviewer": None,  # 填写实际模型名（不含任何密钥）
        "rubric": RUBRIC,
        "anonymity": "评审只读匿名评审表与匿名图；工具不接触左右↔版本映射，"
                     "映射仅在评审全部完成后的揭晓环节使用",
        "imageNote": "同时提供两侧成品四视图与等尺寸轮廓对照（同一 px/体素 比例、同一画布、底部对齐、带比例尺）",
        "generatedAt": _now_iso(),
        "reviews": reviews,
        "summary": summary,
        "reviewSheet": _rel(_abs(review_sheet_path)),
    }
    _write_json(_abs(out_path), out)
    return out


def _allow_model(model):
    """显式指定评审模型时，把它加入本进程的允许清单（.env 清单不含该模型时仍可评审）。"""
    if not model:
        return
    raw = os.environ.get("LEGOGOD_ALLOWED_MODELS") or ""
    items = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
    if model not in items:
        items.append(model)
    os.environ["LEGOGOD_ALLOWED_MODELS"] = ",".join(items)


def main(argv=None):
    ap = argparse.ArgumentParser(description="AI 盲评（§4.3 视觉对照）")
    ap.add_argument("--review-sheet", required=True, help="匿名评审表 review-sheet.json")
    ap.add_argument("--out", required=True, help="AI 代评结果 JSON")
    ap.add_argument("--cache", default=None, help="逐对结果缓存（重跑不重复调用模型）")
    ap.add_argument("--model", default=None, help="覆盖模型名（缺省用 .env 配置）")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--no-outline", action="store_true", help="不附等尺寸轮廓对照图")
    ap.add_argument("--max-requests", type=int, default=2)
    args = ap.parse_args(argv)
    _allow_model(args.model)
    from legogod import llm
    cfg = llm.config()
    out = run(args.review_sheet, args.out, cache_path=args.cache, model=args.model,
              limit=args.limit, use_outline=not args.no_outline,
              max_requests=args.max_requests)
    out["reviewer"] = "AI 代评（模型 %s，非真人评审）" % (args.model or cfg.get("model"))
    _write_json(_abs(args.out), out)
    s = out["summary"]
    print("AI 代评完成：%s 对（已答 %s，未答 %s）左 %s / 右 %s / 平 %s → %s"
          % (s["pairs"], s["answered"], s["unanswered"], s["leftWins"], s["rightWins"],
             s["ties"], _rel(args.out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
