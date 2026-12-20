# -*- coding: utf-8 -*-
"""径向辐条几何度量（第四轮，M18 摩天轮）。

外部独立断言 `radial_spokes_min` 要求辐条从轮轴真实伸向轮缘：在轮盘平面 8 个
45° 角向区段中，至少 `min_count` 个区段内辐条格的最大半径 ≥ `min_reach_ratio`
× 轮缘半径。旧产品义务只查「辐条存在」，M18 快速稿把辐条缩在轮毂附近（半径
1.6–2.1 对轮缘 4.7）仍被放行；本模块把这条几何要求变成可检查、可反馈的度量。
"""
import math


def centroid(cells):
    """体素集合质心；空集返回 (0,0,0)。"""
    if not cells:
        return (0.0, 0.0, 0.0)
    n = float(len(cells))
    return (sum(c[0] for c in cells) / n, sum(c[1] for c in cells) / n,
            sum(c[2] for c in cells) / n)


def ring_plane(cells):
    """轮盘平面取轮缘张成的两个最大跨度轴（支持竖直 x-y 轮面与水平 x-z 轮面）。"""
    if not cells:
        return 0, 1
    spans = [max(c[i] for c in cells) - min(c[i] for c in cells) + 1 for i in range(3)]
    order = sorted((0, 1, 2), key=lambda i: spans[i], reverse=True)
    return order[0], order[1]


def spokes_status(spoke_cells, rim_cells, min_count=4, min_reach_ratio=0.5):
    """辐条辐射方向度量，返回 (ok, errors, metrics)；只读几何，不修改模型。"""
    spokes, rim = set(spoke_cells or ()), set(rim_cells or ())
    if not spokes:
        return False, ["缺少辐条实体（无法验证辐射到轮缘）"], {}
    if not rim:
        return False, ["缺少轮缘实体（无法验证辐条辐射到轮缘）"], {}
    spoke_only = spokes - rim
    if not spoke_only:
        return False, ["辐条体素全部与轮缘重合（没有从轮毂到轮缘的细梁）"], {}
    a1, a2 = ring_plane(rim)
    center = centroid(rim)
    radius = max(math.hypot(c[a1] - center[a1], c[a2] - center[a2]) for c in rim)
    if radius <= 0:
        return False, ["轮缘张成半径为 0（无法验证辐条辐射）"], {}
    reach = {}
    for c in spoke_only:
        angle = math.degrees(math.atan2(c[a2] - center[a2], c[a1] - center[a1])) % 360.0
        bin_i = int(angle // 45.0) % 8
        dist = math.hypot(c[a1] - center[a1], c[a2] - center[a2])
        if dist > reach.get(bin_i, 0.0):
            reach[bin_i] = dist
    need = float(min_reach_ratio) * radius
    directions = [i for i, value in reach.items() if value >= need]
    metrics = {"directions": len(directions), "reach": [round(reach.get(i, 0.0), 2) for i in range(8)],
               "rimRadius": round(radius, 2), "needRadius": round(need, 2)}
    if len(directions) < int(min_count):
        return False, [
            f"辐条辐射方向 {len(directions)} < {int(min_count)}（各方向最大半径 "
            f"{metrics['reach']}，轮缘半径 {radius:.1f}；辐条只停在轮毂附近，未真实伸到轮缘）"
        ], metrics
    return True, [], metrics
