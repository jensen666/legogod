"""Component attachments in parent-local coordinates, independent of the planner."""
from dataclasses import dataclass

from . import agent, gate_replay, part_binding, voxel_ops
from .component_catalog import CATALOG, validate_plan
from .prompts import MAX_LAYERS, MAX_VOX, MAX_WD


@dataclass(frozen=True)
class Mount:
    x: int = 0
    y: int = 0
    z: int = 0
    w: int = 0
    d: int = 0


class Graph:
    def __init__(self, nodes, custom=None):
        self.nodes, self.custom = validate_plan(nodes, custom)
        self.ops = []
        self.mounts = {"ground": Mount()}
        self.moves = []
        self.occupied = {}

    def box(self, key, x, y, z, w, d, h, color):
        self.ops.append(dict(op="box", part=key, x=x, y=y, z=z, w=w, d=d, h=h,
                             color=color or self.nodes[key][3]))

    def foot_positions(self, parent, pairs, depth):
        # A two-stud foot needs a free interval on the same rail as the wheels.
        occupied = set()
        wheels = self.nodes.get("wheel")
        if wheels and wheels[0] == parent:
            for dz in self.wheel_positions(wheels[2]):
                occupied.update(range(dz-1, dz+2))
        free = [dz for dz in range(1-depth//2, depth//2)
                if occupied.isdisjoint((dz-1, dz))]
        if pairs == 1 and free:
            return [min(free, key=abs)]
        if pairs == 2:
            for dz in free:
                # Reflect both occupied cells (dz-1, dz) about the wheel centerline.
                if dz < 0 and 1-dz in free:
                    return [dz, 1-dz]
        raise ValueError("no free mounts for support feet")

    @staticmethod
    def wheel_positions(n):
        if n not in (4, 6, 8):
            raise ValueError("invalid wheel count")
        return [-7 + round(14*i/(n//2-1)) for i in range(n//2)]

    def attach(self, key, path=()):
        if key in self.mounts:
            return self.mounts[key]
        if key in path or key not in self.nodes:
            raise ValueError(f"cycle or missing parent: {key}")
        parent, slot, n, _ = self.nodes[key]
        p = self.attach(parent, path+(key,))
        start = len(self.ops)
        x, y, z = p.x, p.y, p.z
        if slot in ("front", "rear"):
            z += (1 if slot == "rear" else -1) * max(0, p.d//2 - 4)

        # Child positions refer to the parent's contact surface, not the global grid.
        def block(dx, dy, dz, w, d, h=1, color=None):
            self.box(key, x+dx-w//2, y+dy, z+dz-d//2, w, d, h, color)

        if key in self.custom or CATALOG[key].boxes:
            spec = self.custom.get(key) or CATALOG[key]
            for dx, dy, dz, w, d, h, color in spec.boxes:
                block(dx, dy, dz, w, d, h, color)
            top = max(op["y"] + op["h"] for op in self.ops[start:])
            cap = max((op for op in self.ops[start:] if op["y"] + op["h"] == top),
                      key=lambda op: op["w"]*op["d"])
            surface = Mount(cap["x"]+cap["w"]//2, top, cap["z"]+cap["d"]//2, cap["w"], cap["d"])
        elif key == "body":
            if slot == "slim":
                block(0, 0, 0, 4, 18)
                block(0, 1, 0, 6, 20, 3)
                block(0, 4, 0, 4, 18)
                block(0, 2, -10, 4, 4, 2)
                block(0, 4, -6, 4, 4, color="藏蓝")
                surface = Mount(x, y+5, z, 6, 20)
            else:
                block(0, 0, 0, 10, 20, color="深灰")
                block(0, 1, 0, 8, 20, 3)
                block(0, 2, 0, 8, 20, color="白色")
                surface = Mount(x, y+4, z, 10, 20)
        elif key == "base":
            block(0, 0, 0, 12, 12, 2)
            surface = Mount(x, y+2, z, 12, 12)
        elif key == "tower":
            block(0, 0, 0, 10, 10, 3)
            block(0, 3, 0, 8, 8, 5)
            block(0, 8, 0, 6, 6, 6)
            block(0, 0, -5, 2, 1, 3, "棕色")
            surface = Mount(x, y+14, z, 6, 6)
        elif key == "roof":
            for i, width in enumerate((8, 6, 4, 2)):
                block(0, i, 0, width, width)
            surface = Mount(x, y+4, z, 2, 2)
        elif key == "cab":
            block(0, 0, 0, 8, 6, 4)
            block(0, 1, -1, 8, 4, 2, "藏蓝")
            surface = Mount(x, y+4, z, 8, 6)
        elif key in ("wheel", "outrigger"):
            bottom = min(op["y"] for op in self.ops if op["part"] == parent)
            y = bottom
            if key == "wheel":
                for dz in self.wheel_positions(n):
                    for side in (-1, 1):
                        dx = side * (p.w//2-1)
                        block(dx, -3, dz, 2, 3, 3)
                        block(dx, -2, dz, 2, 1, color="浅灰")
            else:
                for dz in self.foot_positions(parent, n//2, p.d):
                    for side in (-1, 1):
                        block(side*p.w//2, -3, dz, 2, 2, 3)
            surface = Mount(x, y, z)
        elif key == "boom":
            block(0, 0, 0, 6, 6, 2, "深灰")
            for i in range(9):
                block(i, i+2, 0, 4, 2)
            block(9, 11, 0, 6, 2)
            surface = Mount(x+11, y+11, z, 2, 2)
        elif key == "hook":
            block(0, -5, 0, 2, 2, 5)
            # The preassembled hook must clear the inclined arm when lowered from above.
            block(1, -6, 0, 4, 2)
            block(2, -5, 0, 1, 2)
            surface = Mount(x, y, z)
        elif key == "axle":
            block(0, -4, -p.d//2-1, 6, 6)
            surface = Mount(x, y-4, z-p.d//2-3, 6, 2)
        elif key == "blade":
            for side in (-1, 1):
                for direction in (-1, 1):
                    for i in range(6):
                        block(side*(2+i), direction*(1+i), 0, 3, 2)
            surface = Mount(x, y, z)
        elif key == "wing":
            block(0, 0, 0, 22, 6)
            block(0, 1, 0, 20, 4)
            surface = Mount(x, y, z, 22, 6)
        elif key == "engine":
            for side in (-1, 1):
                block(side*7, -5, 0, 4, 6, 5)
                block(side*7, -4, -3, 2, 2, 3, "黑色")
            surface = Mount(x, y, z)
        elif key == "tail":
            block(0, 0, 1, 12, 4)
            block(0, 1, 1, 2, 4, 3)
            block(0, 4, 2, 2, 2)
            surface = Mount(x, y+5, z+2, 2, 2)
        elif key == "antenna":
            block(0, 0, 0, 2, 2, 4)
            block(0, 4, 0, 1, 1, 2, "红色")
            surface = Mount(x, y+6, z, 1, 1)
        if key in ("roof", "gable"):
            ridge = self.ops.pop()
            for side, direction in enumerate(("-x", "+x")):
                self.ops.append(dict(ridge, op="wedge", w=1, x=ridge["x"]+side, dir=direction))
        surface = self.place(key, parent, slot, start, surface)
        self.mounts[key] = surface
        return surface

    def place(self, key, parent, slot, start, surface):
        # Search near the requested mount before descendants inherit its position.
        boxes = self.ops[start:]
        if len(self.ops) > 384:
            raise ValueError("too many expanded operations")
        cells = {(x, y, z) for b in boxes
                 for x in range(b["x"], b["x"] + b["w"])
                 for y in range(b["y"], b["y"] + b["h"])
                 for z in range(b["z"], b["z"] + b["d"])}
        if len(cells) + len(self.occupied) > MAX_VOX + 36:
            raise ValueError("component volume limit")
        shifts = [(0, 0)]
        if parent != "ground" and slot in ("center", "front", "rear"):
            shifts.extend((dx, dz) for r in range(1, 7)
                          for dx, dz in ((0, -r), (0, r), (-r, 0), (r, 0))
                          if not (slot == "front" and dz > 2 or slot == "rear" and dz < -2))
        for dx, dz in shifts:
            placed = {(x+dx, y, z+dz) for x, y, z in cells}
            # The spindle is intentionally mortised through its parent.
            if any(c in self.occupied and not (key == "axle" and self.occupied[c] == parent)
                   for c in placed):
                continue
            if parent != "ground" and not any(
                self.occupied.get((x, y+dy, z)) == parent and (x, y+dy, z) not in placed
                for x, y, z in placed for dy in (-1, 1)
            ):
                continue
            if dx or dz:
                self.moves.append(dict(part=key, dx=dx, dz=dz))
                for b in boxes:
                    b["x"] += dx
                    b["z"] += dz
            self.occupied.update(dict.fromkeys(placed, key))
            return Mount(surface.x+dx, surface.y, surface.z+dz, surface.w, surface.d)
        raise ValueError(f"collision or missing stud contact: {parent} -> {key}")

    def layout(self):
        if "ground" in self.nodes or sum(v[0] == "ground" for v in self.nodes.values()) != 1:
            raise ValueError("expected one root")
        for key in sorted(self.nodes):
            self.attach(key)
        for axis in "xyz":
            start = min(op[axis] for op in self.ops)
            for op in self.ops:
                op[axis] -= start
        return self.ops

    def compile(self, title, extra=()):
        ops = self.ops + list(extra)
        w, d, h = (max(op[a]+op[b] for op in ops) for a, b in (("x", "w"), ("z", "d"), ("y", "h")))
        if max(w, d) > MAX_WD or h > MAX_LAYERS:
            raise ValueError("component layout exceeds grid")
        errors, bundle = voxel_ops.compile_ops(ops, w, d, h, part_ids=list(self.nodes),
                                               required_ids=list(self.nodes), name=title, slug="components")
        if errors:
            raise ValueError(errors[0])
        # A subsequent mortise must not erase another child's last attachment.
        owners = bundle["assign"]
        edges = {(key, owners.get((x, y+dy, z))) for (x, y, z), key in owners.items() for dy in (-1, 1)}
        for key, (parent, *_) in self.nodes.items():
            if parent != "ground" and (key, parent) not in edges:
                raise ValueError(f"lost attachment: {key}")
        model = bundle["model"]
        declared = [dict(id=k, name=(self.custom.get(k) or CATALOG[k]).name,
                         required=True, source=title, role="solid") for k in self.nodes]
        errors, bound = part_binding.rebuild_parts(declared, bundle["assign"], model)
        if errors:
            raise ValueError(errors[0])
        model["ops"] = ops
        return model, bound, gate_replay.replay_final_gate(model, bound["parts"]), agent.precheck_details(model)

    def compose(self, title):
        self.layout()
        model, bound, gate, pre = self.compile(title)
        model["parts"] = part_binding.model_parts(bound["parts"])
        return model, gate, pre
