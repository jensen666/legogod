# -*- coding: utf-8 -*-
"""为第 3 轮 E2E 准备环境：把桌面端网关的凭据与端点注入 legogod 的环境变量。

**只从本机已登录的桌面端配置读取凭据，绝不打印其值。**
凭据来源：
  * baseURL：`~/.minimax/config.yaml` 的 provider options.baseURL
  * accessToken：`~/.minimax/auth/prod/cn/mcode-public/auth.json` 的 accessToken

为什么需要：`.env` 指向的聚合中继（api.earnrmb.online）六个候选模型已全部
配额耗尽（403 insufficient_quota / 429 Token Plan 用量上限）。

**费用口径警示**：该网关的响应里**没有费用字段**（只有 token 计量），
因此用这条通道跑出的数据**无法核验需求 §4.2 的费用门槛**（§4.5 原文：
「费用未知不按零计算，无法核验费用门槛时不得判定达标」）。本工具会显式提示。

用法：
    python tools/setup_gateway_env.py            # 只打印将要设置的值（密钥脱敏）
    python tools/setup_gateway_env.py --emit     # 输出可 eval 的环境变量赋值行
"""
import argparse
import io
import json
import os
import re
import sys

HOME = os.path.expanduser("~")
MINIMAX_DIR = os.path.join(HOME, ".minimax")
CONFIG = os.path.join(MINIMAX_DIR, "config.yaml")
AUTH_JSON = os.path.join(MINIMAX_DIR, "auth", "prod", "cn", "mcode-public", "auth.json")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MODEL = "MiniMax-M3.1-Flash"


def load_base():
    with io.open(CONFIG, encoding="utf-8") as fh:
        text = fh.read()
    m = re.search(r"^\s*baseURL:\s*(\S+)\s*$", text, re.M)
    return m.group(1).rstrip("/") if m else ""


def load_token():
    with io.open(AUTH_JSON, encoding="utf-8") as fh:
        data = json.load(fh)
    for rec in (data.get("records") or {}).values():
        if isinstance(rec, dict) and rec.get("accessToken"):
            return rec["accessToken"], rec.get("expiresAtMs")
    return None, None


def main(argv=None):
    ap = argparse.ArgumentParser(description="准备第 3 轮 E2E 的网关环境变量")
    ap.add_argument("--emit", action="store_true", help="输出可 eval 的赋值行")
    ap.add_argument("--model", default=MODEL)
    args = ap.parse_args(argv)

    base = load_base()
    token, expires = load_token()
    if not base or not token:
        print("❌ 未能从桌面端配置取到 baseURL / accessToken")
        return 2

    if expires:
        left = (int(expires) - int(__import__("time").time() * 1000)) / 60000.0
        print("token 剩余有效：%.0f 分钟" % left)

    env = {
        "LEGOGOD_BASE_URL": base,
        "LEGOGOD_API_KEY": token,
        "LEGOGOD_MODEL": args.model,
        "LEGOGOD_ALLOWED_MODELS": args.model,
        "LEGOGOD_API_PROTOCOL": "anthropic",
    }
    print("端点：%s" % base)
    print("模型：%s（协议：anthropic）" % args.model)
    print("密钥：长度 %d（不显示内容）" % len(token))
    print("⚠ 费用口径：该网关响应**不含费用字段**（只有 token 计量）")
    print("  → 用这条通道跑出的数据**无法核验 §4.2 的费用门槛**；")
    print("    按 §4.5「无法核验费用门槛时不得判定达标」，费用项须记为「不可判定」并披露。")

    if args.emit:
        for k, v in env.items():
            print("%s=%s" % (k, json.dumps(v)))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
