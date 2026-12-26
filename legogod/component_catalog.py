"""Shared catalog and bounded, data-only local geometry protocol."""
import re
from dataclasses import dataclass

from .parts_library import COLORS


@dataclass(frozen=True)
class Spec:
    name: str
    slots: str = "center front rear"
    counts: tuple = (1,)
    parent: str = ""
    boxes: tuple = ()
    root: bool = False


def recipe(name, *boxes, root=False, slots="center front rear"):
    # dx, bottom, dz, width, depth, height, optional trim color
    return Spec(name, slots, boxes=tuple((*b, None) if len(b) == 6 else b for b in boxes), root=root)


CATALOG = {
    "body": Spec("车身或机身", "wide slim", parent="ground", root=True),
    "base": Spec("平底座", "flat", parent="ground", root=True),
    "tower": Spec("塔身", "center rear", root=True),
    "cab": Spec("驾驶室", "front"),
    "wheel": Spec("车轮", "below", (4, 6, 8)),
    "outrigger": Spec("支腿", "sides", (2, 4)),
    "boom": Spec("斜吊臂", "center rear"),
    "hook": Spec("吊钩", "tip", parent="boom"),
    "roof": Spec("尖屋顶", "center"),
    "axle": Spec("转轴", "face"),
    "blade": Spec("叶片", "radial", (4,), "axle"),
    "wing": Spec("主翼", "center", (2,)),
    "engine": Spec("下挂发动机", "below", (2,), "wing"),
    "tail": Spec("尾翼", "rear"),
    "antenna": Spec("天线", "center rear"),
    "platform": recipe("平台", (0, 0, 0, 14, 10, 2), root=True),
    "column": recipe("立柱", (0, 0, 0, 6, 6, 1), (0, 1, 0, 4, 4, 8),
                     (0, 9, 0, 6, 6, 1), root=True),
    "beam": recipe("横梁", (0, 0, 0, 14, 4, 2)),
    "arch": recipe("拱门", (-5, 0, 0, 3, 4, 6), (5, 0, 0, 3, 4, 6),
                   (-4, 6, 0, 5, 4, 1), (4, 6, 0, 5, 4, 1), (0, 7, 0, 13, 4, 2), root=True),
    "stairs": recipe("台阶", *((0, i, i, 8, 10-2*i, 1) for i in range(5)), root=True),
    "wall": recipe("城墙", (0, 0, 0, 16, 4, 6), *((x, 6, 0, 2, 4, 2) for x in range(-7, 8, 4)),
                   root=True),
    "pier": recipe("桥墩", (0, 0, 0, 6, 8, 1), (0, 1, 0, 4, 6, 5), (0, 6, 0, 6, 8, 1), root=True),
    "deck": recipe("桥面", (0, 0, 0, 8, 18, 2), root=True),
    "rail": recipe("护栏", *((x, 0, 0, 1, 16, 1) for x in (-3, 3)),
                   *((x, 1, z, 1, 2, 1) for x in (-3, 3) for z in (-7, -2, 2, 7)),
                   *((x, 2, 0, 1, 16, 1) for x in (-3, 3))),
    "room": recipe("房间", (0, 0, 0, 12, 10, 1), (0, 1, 0, 10, 8, 6),
                   (0, 2, -4, 2, 1, 4, "棕色"),
                   *((x, 3, -4, 2, 1, 2, "蓝色") for x in (-3, 3)), root=True),
    "gable": recipe("双坡屋顶", *((0, i, 0, 12-2*i, 10, 1) for i in range(6))),
    "dome": recipe("圆顶", *((0, i, 0, size, size, 1) for i, size in enumerate((10, 10, 8, 6, 4)))),
    "chimney": recipe("烟囱", (0, 0, 0, 2, 2, 4), (0, 4, 0, 4, 3, 1, "深灰")),
    "mast": recipe("桅杆", (0, 0, 0, 4, 4, 2), (0, 2, 0, 2, 2, 10)),
    "flag": recipe("旗帜", (0, 0, 0, 1, 1, 2, "深灰"), (2, 2, 0, 6, 1, 3)),
    "sail": recipe("船帆", *((0, i, 0, 10-i, 2, 1) for i in range(8))),
    "hull": recipe("船体", (0, 0, 0, 6, 14, 1), (0, 1, 0, 8, 16, 2),
                   (0, 3, 0, 10, 18, 2), (0, 3, -9, 6, 4, 2), root=True),
    "cabin": recipe("船舱", (0, 0, 0, 8, 6, 4), (0, 2, -2, 6, 2, 1, "藏蓝"),
                    (0, 4, 0, 10, 8, 1)),
    "cargo": recipe("货箱", (0, 0, 0, 8, 8, 5), (0, 1, 0, 8, 8, 1, "深灰"),
                    (0, 5, 0, 8, 8, 1, "深灰")),
    "tank": recipe("储罐", (0, 0, 0, 4, 10, 1), (0, 1, 0, 6, 10, 4),
                   (0, 5, 0, 4, 10, 1), (0, 6, 0, 2, 2, 1, "黑色")),
    "ladder": recipe("长梯", *((x, 0, 0, 1, 14, 1) for x in (-2, 2)),
                     *((0, 1, z, 5, 1, 1) for z in range(-6, 7, 2))),
    "beacon": recipe("警灯", (0, 0, 0, 6, 2, 1, "深灰"), (-2, 1, 0, 2, 2, 1),
                     (2, 1, 0, 2, 2, 1, "蓝色")),
    "radar": recipe("雷达", (0, 0, 0, 2, 2, 3), (0, 3, 0, 8, 2, 2),
                    *((x, 5, 0, 2, 2, 1) for x in (-3, 3))),
    "panel": recipe("太阳能板", (0, 0, 0, 4, 4, 1, "深灰"), (0, 1, 0, 12, 6, 1),
                    (0, 1, 0, 2, 6, 1, "浅灰")),
    "rotor": recipe("水平旋翼", (0, 0, 0, 2, 2, 2), (0, 2, 0, 16, 2, 1),
                    (0, 3, 0, 2, 16, 1)),
    "thruster": recipe("推进器", (0, 0, 0, 6, 6, 1), (0, 1, 0, 4, 4, 3),
                       (0, 4, 0, 6, 6, 1, "深灰"), root=True),
    "nose": recipe("锥形头", *((0, 2*i, 0, w, w, 2) for i, w in enumerate((6, 4, 2)))),
    "bench": recipe("长凳", (-4, 0, 0, 2, 4, 3), (4, 0, 0, 2, 4, 3),
                    (0, 3, 0, 12, 4, 1), (0, 4, 1, 12, 2, 3), root=True),
    "table": recipe("桌子", *((x, 0, z, 2, 2, 5) for x in (-4, 4) for z in (-3, 3)),
                    (0, 5, 0, 12, 10, 2), root=True),
    "lamp": recipe("台灯", (0, 0, 0, 4, 4, 1), (0, 1, 0, 2, 2, 4, "深灰"),
                   (0, 5, 0, 6, 6, 1), (0, 6, 0, 4, 4, 2)),
    "pot": recipe("花盆", (0, 0, 0, 6, 6, 2), (0, 2, 0, 8, 8, 3),
                  (0, 5, 0, 10, 10, 1), (0, 6, 0, 6, 6, 1, "深棕"), root=True),
    "trunk": recipe("树干", (0, 0, 0, 4, 4, 3), (0, 3, 0, 2, 2, 5), root=True),
    "crown": recipe("树冠", (0, 0, 0, 6, 6, 2), (0, 2, 0, 10, 10, 3),
                    (0, 5, 0, 8, 8, 2), (0, 7, 0, 4, 4, 1)),
    "flower": recipe("花朵", (0, 0, 0, 2, 2, 5, "绿色"), (0, 5, 0, 6, 2, 1),
                     (0, 5, 0, 2, 6, 1), (0, 6, 0, 2, 2, 1, "黄色")),
    "pedestal": recipe("展台", (0, 0, 0, 10, 10, 1), (0, 1, 0, 8, 8, 3),
                       (0, 4, 0, 10, 10, 1), root=True),
    "sign": recipe("标牌", (0, 0, 0, 2, 2, 3, "深灰"), (0, 3, 0, 10, 2, 4)),
    "lantern": recipe("灯笼", (0, 0, 0, 4, 4, 1, "黑色"), (0, 1, 0, 6, 6, 4),
                      (0, 5, 0, 4, 4, 1, "黑色")),
    "head": recipe("机器人头", (0, 0, 0, 6, 6, 5),
                   *((x, 2, -3, 1, 1, 1, "黑色") for x in (-2, 1))),
    "torso": recipe("躯干", (0, 0, 0, 6, 4, 2), (0, 2, 0, 8, 6, 6),
                    (0, 4, -3, 4, 1, 2, "黑色"), root=True),
    "legs": recipe("双腿", *((x, 0, -1, 3, 6, 2) for x in (-3, 3)),
                   *((x, 2, 0, 3, 4, 5) for x in (-3, 3)), (0, 7, 0, 10, 4, 1), root=True),
    "hat": recipe("礼帽", (0, 0, 0, 8, 8, 1), (0, 1, 0, 6, 6, 3),
                  (0, 1, 0, 6, 6, 1, "红色")),
}


def _entry(key, spec):
    parent = f"父={spec.parent}" if spec.parent else ("可根" if spec.root else "")
    return f"{key} {spec.name} {spec.slots} {'/'.join(map(str, spec.counts))} {parent}".strip()


GUIDE = """你是积木设计师。仅输出一个 JSON 对象：
{"parts":{"英文部件键":["父部件键","安装位置",实体件数,"中文颜色"]},"custom":{}}
连接成树，只有一个根，根的父键为 ground，其他父件也须在 parts 中。按需求选择部件，
不遗漏、不凑数。目录每行是键、名称、可选位置、允许的件数、父件要求，件数不是耗砖数。
车身根必须用 ["ground","wide",1,"颜色"]，机身根用 ["ground","slim",1,"颜色"]，
底座根用 ["ground","flat",1,"颜色"]。其他根用 center。center/front/rear 是上表面中/前/后。
所有点名的部位必须分别有自己的键、中文名称和实体。不要把不同部位合成一个自定义部件。
件数只能用目录标出的值，不允许用耗砖数，未注明件数一律用1。
""" + "\n".join(_entry(k, s) for k, s in CATALOG.items()) + """
没有合适部件时可自定义新英文键，同时写入 parts 和 custom，不要套用不相干的部件。
custom 格式 {"新键":{"name":"需求中的中文部件名","ops":[["box",0,0,0,6,4,2]]}}。
局部算子为 ["box",中心X,底Y,中心Z,宽,深,高] 或 ["cylinder",中心X,底Y,中心Z,半径,高]，
可在末尾另加颜色。整数格，局部原点是底面中心，底层从0开始，各层上下咬合，最多12个算子。
自定义部件件数1，位置 center/front/rear，可作根。总网格24×24，高不超过32。
确实不能表达时返回 {"unsupported":true}。颜色限：""" + "、".join(COLORS) + "。\n需求："


def _custom_spec(obj):
    if not isinstance(obj, dict) or set(obj) != {"name", "ops"}:
        raise ValueError("custom part requires name and ops")
    name, ops = obj["name"], obj["ops"]
    if not isinstance(name, str) or not re.fullmatch(r"[\w -]{1,32}", name) or not name.strip():
        raise ValueError("invalid part name")
    if not isinstance(ops, list) or not 1 <= len(ops) <= 12:
        raise ValueError("invalid local operation count")
    boxes = []
    for op in ops:
        if not isinstance(op, list) or not op or op[0] not in ("box", "cylinder"):
            raise ValueError("unknown local operation")
        size = 7 if op[0] == "box" else 6
        color = None
        if len(op) == size+1 and isinstance(op[-1], str) and op[-1] in COLORS:
            color = op[-1]
            op = op[:-1]
        if len(op) != size or any(type(v) is not int or abs(v) > 24 for v in op[1:]):
            raise ValueError("invalid local dimensions")
        _, x, y, z, *dims = op
        if y < 0 or min(dims) < 1:
            raise ValueError("invalid local extent")
        if op[0] == "box":
            boxes.append((x, y, z, *dims, color))
        else:
            radius, height = dims
            if radius > 12:
                raise ValueError("oversized cylinder")
            for dz in range(-radius, radius):
                half = int((radius**2 - (dz+0.5)**2)**0.5 + 0.5)
                boxes.append((x, y, z+dz, 2*half, 1, height, color))
    if min(b[1] for b in boxes) or sum(b[3]*b[4]*b[5] for b in boxes) > 5800:
        raise ValueError("floating or oversized custom part")
    return Spec(name, boxes=tuple(boxes), root=True)


def validate_plan(nodes, custom):
    if not isinstance(nodes, dict) or not 1 <= len(nodes) <= 16:
        raise ValueError("invalid component list")
    custom = {} if custom is None else custom
    if (not isinstance(custom, dict) or len(custom) > 6 or not custom.keys() <= nodes.keys()
            or custom.keys() & CATALOG.keys()):
        raise ValueError("invalid custom definitions")
    specs = {k: _custom_spec(obj) for k, obj in custom.items()}
    normalized = {}
    for key, values in nodes.items():
        spec = specs.get(key) or CATALOG.get(key)
        if not spec or key == "ground" or not re.fullmatch(r"[a-z][a-zA-Z0-9_]{0,30}", key):
            raise ValueError("unknown component")
        if not isinstance(values, list) or len(values) != 4:
            raise ValueError(f"invalid component fields: {key}")
        parent, slot, n, color = values
        if parent == "ground" and slot == "center":
            if key == "base":
                slot = "flat"
            elif key == "body":
                slot = "slim" if "wing" in nodes else "wide"
        if not isinstance(parent, str) or (parent != "ground" and parent not in nodes):
            raise ValueError(f"missing parent: {key}")
        if type(n) is not int or n not in spec.counts or slot not in spec.slots.split():
            raise ValueError(f"invalid mount or count: {key}")
        if not isinstance(color, str) or color not in COLORS:
            raise ValueError(f"invalid color: {key}")
        if (parent == "ground" and not spec.root) or (spec.parent and parent != spec.parent):
            raise ValueError(f"incompatible parent: {key}")
        normalized[key] = [parent, slot, n, color]
    return normalized, specs
