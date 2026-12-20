# -*- coding: utf-8 -*-
"""部位命名可识别性归一化。

解决的问题（真实 E2E 证据）：
  需求原文写「两层四壁」时，模型可能把主体部位命名为「两层四壁主体」，
  下游按「墙 / 墙体 / wall」定位墙体的义务检查与验收断言就找不到这个部位，
  于是「几何其实合格」也被判失败（实测：M01 快速，部位名不含墙类词 →
  断言报「部位清单缺少墙体」，而门洞几何是达标的）。

口径（通用规则，不按题号/主题词/模型名特判）：
  * 依据只有两条：部位自己的 name 与 source（source 必须逐字出现在需求原文里）；
  * 部位已经含墙类词（墙/墙体/wall）→ 不动；
  * name 里有墙体类同义词（四壁/围墙/城墙/壁垒/墙身）→ 把该同义词换成规范词「墙体」；
  * 同义词只在 source 里 → name 追加「（墙体）」；
  * 只改 name，不改 id、不改几何、不改 role、不改 source；
  * 每次改名都写进运行记录，便于审计。
"""
from __future__ import annotations

# 规范词：部位名里出现任一即可被「墙/墙体/wall」类检查定位。
WALL_TOKENS = ("墙", "墙体", "wall")
# 墙体类同义词（来自需求原文的常见说法）。
WALL_SYNONYMS = ("四壁", "围墙", "城墙", "壁垒", "墙身", "墙壁")
CANONICAL = "墙体"


def _has_wall(text):
    low = str(text or "").lower()
    return any(tok in low for tok in WALL_TOKENS)


def normalize_parts(parts):
    """归一化部位名；返回 (新部位列表, 改名记录列表)。

    只做 name 的可识别性补全，不改变任何几何与 id。
    """
    out, records = [], []
    for part in parts or []:
        if not isinstance(part, dict):
            continue
        item = dict(part)
        name = str(item.get("name") or "")
        pid = str(item.get("id") or "")
        source = str(item.get("source") or "")
        if not name or _has_wall(name) or _has_wall(pid):
            out.append(item)
            continue
        new_name = None
        for word in WALL_SYNONYMS:
            if word in name:
                new_name = name.replace(word, CANONICAL)
                break
        if new_name is None:
            hit = next((w for w in WALL_SYNONYMS if w in source), None)
            if hit:
                new_name = "%s（%s）" % (name, CANONICAL)
        if new_name and new_name != name:
            records.append({"id": pid, "from": name, "to": new_name, "source": source})
            item["name"] = new_name
        out.append(item)
    return out, records
