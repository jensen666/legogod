# ============================================================
# 需求→几何义务：从中文需求原文编译可检查的几何义务与规划/造型引导文本
#
# 通用语义规则（不按题号/关键词返回预制几何）；检查谓词见 requirement_predicates，
# 检查入口见 requirement_shape（生产主链通过 shape_improve 接入）。
# ============================================================
import re


_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_COLORS = [
    ("红色", ["R"]), ("白色", ["W", "M"]), ("灰色", ["L", "D"]), ("黑色", ["K"]),
    ("棕色", ["T", "U"]), ("绿色", ["G", "A", "E", "N"]), ("蓝色", ["B", "I"]),
    ("黄色", ["Y"]), ("橙色", ["O"]), ("浅灰", ["L"]), ("深灰", ["D"]),
    ("米白", ["M"]), ("深绿", ["N"]), ("亮绿", ["G"]), ("草绿", ["A"]),
    ("藏蓝", ["I"]), ("深棕", ["U"]),
]
_COLOR_SINGLE = {"红": ["R"], "白": ["W", "M"], "灰": ["L", "D"], "黑": ["K"],
                 "棕": ["T", "U"], "绿": ["G", "A", "E", "N"], "蓝": ["B", "I"],
                 "黄": ["Y"], "橙": ["O"]}
# 部位名关键词 → 部位 id/名称匹配 hints（按最长关键词优先）
_HINT_TABLE = [
    ("角楼", ["角楼", "塔楼", "角塔", "corner", "tower"]),
    ("塔楼", ["塔楼", "塔身", "tower"]), ("塔腿", ["塔腿", "腿", "leg"]),
    ("塔身", ["塔身", "塔体", "tower"]),
    ("平台", ["平台", "观景台", "platform"]), ("观景台", ["平台", "观景台", "platform"]),
    ("城墙", ["城墙", "墙", "wall"]), ("城门", ["大门", "城门", "门", "gate", "wall"]),
    ("大门", ["大门", "城门", "门", "gate"]), ("屋顶", ["屋顶", "房顶", "roof"]),
    ("桅杆", ["桅杆", "桅", "mast"]), ("船帆", ["船帆", "帆", "sail"]),
    ("白帆", ["船帆", "帆", "sail"]), ("吊舱", ["吊舱", "舱", "gondola", "cabin"]),
    ("车轮", ["车轮", "轮", "wheel"]), ("桥墩", ["桥墩", "桥台", "pier", "abutment"]),
    ("桥面", ["桥面", "deck"]), ("护栏", ["护栏", "栏杆", "rail"]),
    ("引桥", ["引桥", "坡道", "ramp", "approach"]), ("象牙", ["象牙", "牙", "tusk"]),
    ("耳朵", ["耳朵", "耳", "ear"]), ("垂耳", ["耳朵", "耳", "ear"]),
    ("长鼻", ["长鼻", "鼻", "trunk", "nose"]), ("鼻子", ["鼻子", "nose"]),
    ("尾巴", ["尾巴", "尾", "tail"]), ("爪子", ["爪", "paw"]),
    ("引擎", ["引擎", "发动机", "engine"]), ("前灯", ["前灯", "车灯", "headlight", "lamp"]),
    ("车窗", ["车窗", "窗", "window"]), ("徽章", ["徽章", "胸章", "badge"]),
    ("云梯", ["云梯", "梯", "ladder"]), ("驾驶室", ["驾驶室", "驾驶舱", "cab"]),
    ("支撑脚", ["支撑脚", "支腿", "支撑", "outrigger"]),
    ("螺旋桨", ["螺旋桨", "桨", "propeller", "prop"]),
    ("潜望镜", ["潜望镜", "periscope"]), ("围壳", ["围壳", "指挥塔", "conning"]),
    ("艇身", ["艇身", "艇体", "船身", "hull"]), ("船身", ["船身", "船体", "hull"]),
    ("船体", ["船身", "船体", "hull"]), ("主翼", ["主翼", "机翼", "翼", "wing"]),
    ("垂尾", ["垂尾", "垂直尾翼", "尾翼", "fin", "tail"]),
    ("尾翼", ["尾翼", "垂尾", "tail", "fin"]), ("储箱", ["储箱", "外储箱", "燃料箱", "tank"]),
    ("助推器", ["助推器", "固体助推", "booster"]), ("基座", ["基座", "底座", "base", "podium"]),
    ("幕墙", ["幕墙", "玻璃", "curtain", "glass", "facade"]),
    ("轮缘", ["轮缘", "轮圈", "圆环", "环", "rim", "ring"]),
    ("轮轴", ["轮轴", "轴", "axle"]), ("辐条", ["辐条", "轮辐", "spoke"]),
    ("支架", ["支架", "支撑", "support", "frame"]), ("底座", ["底座", "基座", "base"]),
    ("身体", ["身体", "躯干", "body", "torso"]), ("躯干", ["躯干", "身体", "torso", "body"]),
    ("车身", ["车身", "车体", "body"]), ("树干", ["树干", "trunk"]),
    ("船帆", ["船帆", "帆", "sail"]), ("帆", ["船帆", "帆", "sail"]),
    ("手臂", ["手臂", "臂", "arm"]), ("臂", ["手臂", "臂", "arm"]),
    ("树冠", ["树冠", "冠", "canopy", "crown", "leaf"]),
    ("树根", ["树根", "根", "root"]), ("眼睛", ["眼睛", "眼", "eye"]),
    ("耳", ["耳", "ear"]), ("头部", ["头部", "头", "head"]), ("舵", ["舵", "rudder"]),
    ("腿", ["腿", "leg"]), ("窗", ["窗", "window"]), ("门", ["门", "door", "gate"]),
]
_HINT_TABLE.sort(key=lambda kv: len(kv[0]), reverse=True)
_PUNCT = "，。；、：:,.!?！？\n"
_COUNT_RE = re.compile(r"([一二两三四五六七八九十\d]+)\s*(座|根|只|个|枚|组|扇|条|片|层|道|颗|辆|对|双|孔)\s*([^，。；、：:,.!?！？\s]{1,10})")
_SLOPE_CHARS = set("\\/^vbdpq")
_KIND_TITLES = {
    "opening_through": "门洞贯通", "passages": "贯通拱洞", "window_evidence": "窗可辨",
    "crenellated_top": "顶部垛口", "sloped_roof": "坡屋顶", "shell_roof": "层叠曲面屋顶",
    "interior_void": "围合中空/内院", "separate_count": "独立部件数量",
    "paired_sides": "成对/两侧部件", "below_ref": "下垂/低于参照", "raised_above": "顶部高于参照",
    "extends_beyond": "外伸/突出", "span_min": "部位跨度", "splay": "外张",
    "levels": "分层/层数", "tiered": "逐层收分", "taper": "收尖/收窄", "thin_plate": "薄面",
    "grounded": "落地支撑", "color_region": "指定颜色外露",
}


def _num(token):
    token = str(token)
    return int(token) if token.isdigit() else int(_CN_NUM.get(token, 0))


def _hints_for(text):
    """从中文文本提取部位名 hints（最长关键词优先）。"""
    text = str(text or "")
    for key, hints in _HINT_TABLE:
        if key in text:
            return list(hints)
    return []


def _colors_for(text):
    """从文本提取颜色字符集合（先长词后单字），返回 (chars, 词)。"""
    for word, chars in _COLORS:
        if word in text:
            return list(chars), word
    for word, chars in _COLOR_SINGLE.items():
        if word in text and (word + "色") not in text:
            return list(chars), word
    return [], ""


def _local_hints(text, keyword, span=8):
    """取关键词附近上下文的部位 hints（用于“城墙带垛口”“顶部天线”等局部指代）。"""
    idx = text.find(keyword)
    if idx < 0:
        return []
    local = text[max(0, idx - span):idx + len(keyword) + span]
    return _hints_for(local.replace(keyword, ""))


def _obligation(oid, kind, label, hints, params, hard, phrase, instruction):
    return {"id": oid, "kind": kind, "label": label, "part_hints": list(hints or []),
            "params": dict(params or {}), "hard": bool(hard), "source_phrase": phrase,
            "instruction": instruction}


def _count_matches(text):
    """计数短语匹配；主语量词（一座/一艘…）后若还含嵌套计数短语，一并展开。"""
    for m in _COUNT_RE.finditer(text):
        yield m
        if _num(m.group(1)) == 1 and m.group(2) in ("座", "艘", "辆", "头", "架", "棵", "间", "栋", "台", "部"):
            for inner in _COUNT_RE.finditer(m.group(3)):
                yield inner


def compile_obligations(desc, plan=None, parts=None):
    """从需求原文编译几何义务列表（通用语义规则；无匹配时返回空列表）。"""
    text = str(desc or "")
    if not text.strip():
        return []
    out, seen = [], set()

    def add(kind, label, hints, params, hard, phrase, instruction):
        key = (kind, tuple(hints or []), tuple(sorted((k, str(v)) for k, v in params.items())))
        if key in seen:
            return
        seen.add(key)
        out.append(_obligation(f"ob{len(out) + 1}", kind, label, hints, params, hard,
                               phrase, instruction))

    # 1) 计数类义务（层/孔/窗/门/独立部件）
    for m in _count_matches(text):
        n = _num(m.group(1))
        unit, phrase = m.group(2), m.group(3)
        noun = re.sub(r"^(红色|白色|灰色|黑色|棕色|绿色|蓝色|黄色|橙色|的|大|小|粗|细|长|短|尖)+", "", phrase)
        if unit == "层":
            hints = _hints_for(phrase)
            if hints and any(k in phrase for k in ("平台", "观景台")):
                add("levels", f"{n}层{hints[0]}", hints, {"min_levels": n, "min_span": 2}, True,
                    m.group(0), f"在至少 {n} 个互不连续的高度层带形成可辨结构（每层水平跨度≥2）")
            else:
                add("levels", f"{n}层体量", [], {"min_levels": n, "storeys": True}, True,
                    m.group(0), f"主体至少 {n} 个完整结构层（每层实体≥4格），两层体量要有明显分层")
            continue
        if n < 2:
            continue
        if unit == "孔" or "拱洞" in phrase or "桥洞" in phrase:
            add("passages", f"{n}个贯通拱洞", ["桥墩", "桥台", "桥面", "桥", "pier", "deck", "arch"],
                {"count": n, "min_height": 2, "min_lintel": 1}, True, m.group(0),
                f"建成 {n} 个彼此独立、竖向≥2层、上方有桥面/门楣的真实贯通孔洞")
            continue
        if "窗" in phrase:
            add("window_evidence", f"{n}扇窗可辨", ["窗", "window"],
                {"count": n, "host_hints": ["城墙", "墙", "屋", "房", "车身", "塔", "wall", "body"]},
                False, m.group(0),
                f"至少 {n} 处窗以真实开洞或与宿主明显异色的外露块表现；"
                "平面窗色块用 role=surface 或 paint，不要声明成 solid 贴面（会被门禁拦截）")
            continue
        if noun.endswith("门") or "大门" in phrase or "城门" in phrase:
            add("opening_through", f"{n}个门洞贯通", [], {"count": n, "min_height": 2}, True,
                m.group(0), f"在墙体底部真实开 {n} 个门洞（高≥2层、能从外进入/贯通），不能用贴面色块")
            continue
        hints = _hints_for(phrase)
        if not hints:
            continue
        base_aware = any(k in phrase for k in ("腿", "桥墩", "支撑脚", "支腿", "脚"))
        pair = (any(k in noun for k in ("耳", "象牙", "助推器", "翅膀"))
                and bool(re.search(r"两只|两枚|两根|两条|左右|两侧|成对", text))) or (
            bool(re.search(r"左右|两侧|成对|首尾", text))
            and any(k in noun for k in ("支撑脚", "支架", "手臂", "腿", "舵")))
        detail_item = any(k in noun for k in ("眼", "前灯", "灯", "窗", "鼻", "徽章"))
        add("separate_count", f"{n}个独立{hints[0]}", hints,
            {"count": n, "base_aware": base_aware, "sides": pair},
            not detail_item, m.group(0),
            f"建成 {n} 个彼此分离、可分别计数的{hints[0]}实体块（不要合并成一整块）；"
            f"每个都要与主体连接/落地")
        if "吊舱" in phrase:
            add("separate_count", f"{n}个吊舱沿轮周分布", hints,
                {"count": n, "base_aware": False, "sides": True, "perimeter": True},
                True, m.group(0), f"{n} 个吊舱沿轮缘均匀分布（覆盖全部角向区段）并各自连接轮缘")

    # 1b) 径向辐条：不能只在轮毂附近做短柱/方块，必须从中心真实伸到轮缘。
    if re.search(r"辐条|轮辐|spoke", text, re.I):
        add("radial_spokes", "辐条从轮毂辐射到轮缘", ["辐条", "轮辐", "spoke"],
            {"min_count": 4, "min_reach_ratio": 0.5,
             "ring_hints": ["轮缘", "轮圈", "圆环", "环", "rim", "ring"]},
            True, "辐条",
            "辐条必须从中心轮毂真实伸到轮缘：至少在 4 个相隔 45° 的方向上，辐条格的"
            "半径 ≥ 0.5×轮缘半径（只在轮毂附近做短柱或整块轮盘不算；保留辐条间镂空）")

    # 2) 门洞/拱洞（无计数词）
    if re.search(r"门洞|城门|拱门|大门|门", text) and "门洞贯通" not in "".join(
            o["label"] for o in out):
        if re.search(r"门洞|城门|大门", text):
            add("opening_through", "门洞贯通", [], {"count": 1, "min_height": 2}, True,
                "门洞/大门", "在墙体底部开高≥2层的真实门洞，能从外部进入（不能被门板/色块堵住）")
    if re.search(r"拱洞|桥洞", text) and not any(o["kind"] == "passages" for o in out):
        add("passages", "贯通拱洞", ["桥墩", "桥台", "桥面", "桥", "pier", "deck", "arch"],
            {"count": 1, "min_height": 2, "min_lintel": 1}, True, "拱洞",
            "拱洞要真实贯通（沿进深方向全空、竖向≥2层、上方有桥面）")
    if "前后" in text and "窗" in text and not any(o["kind"] == "window_evidence" for o in out):
        add("window_evidence", "前后车窗可辨", ["窗", "window"],
            {"count": 2, "host_hints": ["车身", "车体", "body"]}, False, "前后车窗",
            "前后车窗分别用真实开洞或外露异色块表现，共≥2处")

    # 3) 垛口
    if re.search(r"垛口|城垛|女墙", text):
        kw = re.search(r"垛口|城垛|女墙", text).group(0)
        idx = text.find(kw)
        local = _hints_for(text[max(0, idx - 5):idx])
        wall_like = [h for h in local if any(k in h for k in ("墙", "塔", "楼", "城", "wall", "tower"))]
        host_hints = wall_like or _hints_for(re.sub(r"垛口|城垛|女墙", "", text))
        add("crenellated_top", "顶部垛口", host_hints or [],
            {"min_notches": 2, "min_depth": 1}, True, "垛口",
            "墙顶/塔顶真实凹凸城齿：至少 2 组高出顶面的垛且彼此留空（可与墙体分立部位，但须真实相接）")

    # 4) 坡屋顶 / 层叠贝壳屋顶
    roof_hints = ["屋顶", "房顶", "roof"]
    if re.search(r"坡屋顶|斜屋顶|斜坡屋顶|尖屋顶|坡顶", text):
        add("sloped_roof", "坡屋顶真实斜面", roof_hints, {"min_slope": 2}, True,
            "坡屋顶", "屋顶用 wedge/loft 真实斜面（有坡度、有屋檐厚度），不能用平板色块")
    if re.search(r"贝壳|层叠.*(屋顶|壳)|曲面屋顶|层叠屋顶", text):
        add("shell_roof", "层叠贝壳形屋顶", roof_hints,
            {"min_slope": 6, "min_top_levels": 2}, True, "贝壳/层叠屋顶",
            "用多片错落斜面/壳体组成屋顶：至少 2 个不同高度层、斜面体素≥6，不能全用方盒阶梯")

    # 5) 中空/内院
    if re.search(r"内院|围合|中空|天井|留空|镂空|空腔", text):
        add("interior_void", "围合内院中空", [], {"min_enclosed": 2, "min_top_open": 2}, True,
            "内院/中空", "内院/中空区必须留空：四周有墙围合、上方敞开、内部不填实（至少 2 层高）")

    # 6) 收尖/收分/薄面
    if re.search(r"尖艏|尖艉|收窄|两端收|(?<!逐层)收尖", text):
        hints = ["船身", "船体", "hull", "艏", "艉", "bow", "stern"] if re.search(r"艏|艉|船|艇", text) \
            else _hints_for(text)
        strong = bool(re.search(r"尖艏|尖艉", text))
        add("taper", "船艏艉收尖" if strong else "两端收尖/收窄", hints,
            {"min_length": 8 if strong else 5, "min_elongation": 1.8 if strong else 1.5,
             "max_end_ratio": 0.75 if strong else 0.85}, True, "尖艏尖艉/收窄",
            "两端明显收窄：可把尖艏/尖艉做独立部位，但合并后长轴端面应≤最大截面×0.75")
    if re.search(r"逐层收尖|收分", text) and re.search(r"塔|顶|逐层", text):
        add("tiered", "逐层收尖", _hints_for(text), {"min_levels": 3}, True, "逐层收尖的塔身",
            "塔身自上而下截面尺寸至少 3 档变化（逐层收分），不能是等宽直柱")
    if "帆" in text:
        add("thin_plate", "薄帆/薄面", ["船帆", "帆", "sail"], {"min_span": 2, "max_thickness": 2},
            True, "船帆", "每片帆 1~2 格厚薄面（最大跨度≥2）并连接桅杆/船身，不能是厚实心块")

    # 7) 外张/分层/周向分布
    if re.search(r"向外张开|外张|张开", text):
        hints = _hints_for(re.sub(r"向外张开|外张|张开", "", text)) or ["塔腿", "腿", "leg"]
        add("splay", "塔腿外张", hints, {"min_drift": 0.5}, True, "向外张开",
            "各腿底部比顶部更向外的同时落地：每腿独立，底部质心离中轴距离比顶部平均大≥0.5格")
    if "吊舱" in text and re.search(r"轮缘|圆环|轮圈|环", text):
        add("separate_count", "吊舱沿轮周分布", ["吊舱", "舱", "gondola", "cabin"],
            {"count": 8, "base_aware": False, "sides": True, "perimeter": True}, True,
            "八个吊舱沿轮周", "吊舱沿轮缘均匀分布覆盖 8 个角向区段并连接轮缘")

    # 8) 下垂/高出/外伸/跨度/成对
    if re.search(r"长鼻[^，。；、]*垂|向下垂|下垂", text):
        hints = ["长鼻", "鼻", "trunk", "nose"]
        add("below_ref", "长鼻向下垂低于头部", hints,
            {"ref_hints": ["头部", "头", "head"], "min_gap": 1.0}, True, "向下垂",
            "长鼻顺着头部向下垂：最低层比头部低≥2层（或质心低于头部≥1层），并与头部相接")
    if re.search(r"垂耳|耳[^，。；、]*垂|垂[^，。；、]*耳", text):
        add("below_ref", "垂耳低于头部", ["耳朵", "耳", "ear"],
            {"ref_hints": ["头部", "头", "head"], "min_gap": 0.5}, True, "垂耳",
            "耳朵向下垂：质心低于头部（耳根高于耳尖）")
    if "主翼" in text:
        add("paired_sides", "左右主翼成对", ["主翼", "机翼", "翼", "wing"],
            {"sides": True, "grounded": False}, True, "主翼", "左右主翼分居机身两侧并展开")
        add("span_min", "主翼展开跨度", ["主翼", "机翼", "翼", "wing"], {"axis": "xz", "min": 3},
            True, "主翼", "主翼水平展开跨度≥3格")
    if re.search(r"尾翼|垂尾", text):
        add("span_min", "尾翼/垂尾竖起", ["尾翼", "垂尾", "fin", "tail"], {"axis": "y", "min": 2},
            True, "尾翼/垂尾", "尾翼/垂尾竖向跨度≥2格，明显竖起可辨")
    if "天线" in text and re.search(r"顶部|塔顶|顶端|高于", text):
        add("raised_above", "顶部天线高于平台", ["天线", "antenna"],
            {"ref_hints": ["平台", "观景台", "platform"], "min_gap": 1}, True, "顶部天线",
            "天线/尖顶最低层高于平台最高层≥1格，真实高举")
    if "潜望镜" in text:
        add("raised_above", "潜望镜高于围壳", ["潜望镜", "periscope"],
            {"ref_hints": ["围壳", "指挥塔", "conning"], "min_gap": 1}, True, "潜望镜",
            "潜望镜从围壳顶部竖起并高于围壳最高层≥1格")
    if "云梯" in text:
        add("extends_beyond", "云梯外伸出车身", ["云梯", "梯", "ladder"],
            {"ref_hints": ["车身", "车体", "body"], "axis": "xz", "min_overhang": 1}, True,
            "云梯外伸", "云梯在车身外真实外伸≥1格，长度≥4格，不能贴在车身内部")
        add("span_min", "云梯长度", ["云梯", "梯", "ladder"], {"axis": "xz", "min": 4}, True,
            "顶部伸缩云梯", "云梯水平跨度≥4格")
    if "螺旋桨" in text:
        add("extends_beyond", "螺旋桨尾部外伸", ["螺旋桨", "桨", "propeller", "prop"],
            {"ref_hints": ["艇身", "艇体", "船身", "hull"], "axis": "xz", "min_overhang": 1},
            True, "尾部螺旋桨", "螺旋桨位于艇尾并真实伸出艇身轮廓≥1格，且与艇身/舵连接")
    if "舵" in text and re.search(r"艇身|艇体|船身|艇|船", text):
        add("paired_sides", "首尾/两侧舵成对", ["舵", "rudder"],
            {"ref_hints": ["艇身", "艇体", "船身", "hull"], "sides": True}, True, "首尾水平舵",
            "舵成对分布在艇身两侧/首尾（至少 2 个独立块），并伸出艇身轮廓")
        add("extends_beyond", "舵外伸", ["舵", "rudder"],
            {"ref_hints": ["艇身", "艇体", "船身", "hull"], "axis": "xz", "min_overhang": 1},
            True, "首尾水平舵", "舵在水平方向伸出艇身≥1格")
    if "桅杆" in text or "三桅" in text:
        add("span_min", "桅杆高度", ["桅杆", "桅", "mast"], {"axis": "y", "min": 3}, True,
            "桅杆", "桅杆竖向跨度≥3格，明显高于船身")
        add("extends_beyond", "桅杆高出船身", ["桅杆", "桅", "mast"],
            {"ref_hints": ["船身", "船体", "hull"], "axis": "y", "min_overhang": 1}, True,
            "桅杆", "桅杆顶部高出船身≥1格")
    if re.search(r"左右|两侧|两端|成对|首尾", text):
        for phrase in re.findall(
                r"(?:左右|两侧|两端|首尾|成对)\s*([\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z\s]{0,7})", text):
            hints = _hints_for(phrase)
            if not hints or any(k in phrase for k in ("窗", "灯", "门")):
                continue
            is_support = any(k in phrase for k in ("支撑脚", "支腿", "腿", "脚", "桥墩"))
            ref_hints = []
            if any(k in phrase for k in ("舵", "螺旋桨", "围壳")) and "艇身" in text:
                ref_hints = ["艇身", "艇体", "船身", "hull"]
            add("paired_sides", f"成对{phrase.strip()}", hints,
                {"ref_hints": ref_hints, "sides": True, "grounded": is_support}, True, phrase.strip(),
                f"{phrase.strip()}分居两侧/两端成对可辨（≥2个独立块）"
                + ("并落地" if is_support else ""))
    if "桥面" in text:
        add("span_min", "桥面连续", ["桥面", "deck"], {"axis": "xz", "min": 5}, True, "桥面",
            "桥面水平跨度≥5格并跨过桥洞")
    if "护栏" in text:
        add("paired_sides", "桥面两侧护栏", ["护栏", "栏杆", "rail"],
            {"sides": True, "grounded": False}, True, "桥面护栏", "护栏成对分布在桥面两侧（≥2个独立块）")
    if "引桥" in text or "坡道" in text:
        add("paired_sides", "两端引桥", ["引桥", "坡道", "ramp", "approach"],
            {"sides": True, "grounded": False}, True, "两端引桥", "两端引桥分居桥面两端并与桥面连接")
    if re.search(r"落地|站姿|站着|站立", text):
        if re.search(r"站姿|站着|站立", text):
            hints = ["腿", "脚", "爪", "leg", "paw", "根", "root"]
        else:
            idx = text.find("落地")
            hints = _hints_for(text[max(0, idx - 6):idx]) or ["根", "root", "腿", "leg", "脚"]
        if "树" in text or "根" in text:
            hints = ["树根", "根", "root", "树干", "trunk"]
        add("grounded", "落地支撑", hints, {}, True, "落地/站姿",
            "腿/根/支撑脚必须落到 y=0 地面，不能悬空")

    # 9) 颜色义务
    color_pat = re.compile("(" + "|".join(w for w, _ in _COLORS + list(_COLOR_SINGLE.items())) + ")"
                           r"(?:色)?([\u4e00-\u9fff]{1,8})")
    for m in color_pat.finditer(text):
        chars, word = _colors_for(m.group(0))
        if not chars:
            continue
        tail = m.group(2)
        hints = _hints_for(tail)
        if not hints:
            continue
        phrase = m.group(0)
        main = any(k in tail for k in ("屋顶", "车身", "船身", "船帆", "帆", "树干", "树冠",
                                       "塔身", "城墙", "主翼", "储箱", "轮缘", "艇身"))
        ratio = 0.45 if any(k in tail for k in ("帆", "树干", "树冠")) else \
            0.30 if any(k in tail for k in ("车轮",)) else \
            0.50 if "塔身" in tail else 0.35
        add("color_region", f"{word}{tail}配色", hints,
            {"color_chars": chars, "min_ratio": ratio}, main, phrase,
            f"{tail}的外露表面以{word}为主（占比≥{ratio:.0%}），颜色涂在正确部位的真实外表面")
        if any(k in tail for k in ("鼻", "眼", "前灯", "灯", "徽章")):
            add("color_region", f"{word}{tail}可辨", hints,
                {"color_chars": chars, "min_ratio": 0.3, "visible": True}, False, phrase,
                f"{tail}用与宿主异色的外露小块表现（{word}），不能内埋；"
                "平面小色点请声明 role=surface 或用 paint，不要做成 solid 贴面")
    # 前灯/徽章/眼睛等未点名颜色：要求与宿主异色外露可辨
    for key, hints in (("前灯", ["前灯", "车灯", "headlight", "lamp"]),
                       ("徽章", ["徽章", "胸章", "badge"]), ("眼睛", ["眼睛", "眼", "eye"])):
        if key in text and not any(o["kind"] == "color_region" and set(hints) & set(o["part_hints"])
                                   for o in out):
            add("color_region", f"{key}异色可辨", hints,
                {"color_chars": [], "min_ratio": 0.5, "visible": True}, False, key,
                f"{key}须以与宿主不同的颜色外露可辨，不能与宿主同色或内埋；"
                "平面小色点请声明 role=surface 或用 paint，不要做成 solid 贴面")

    # 10) 连接语义补充说明（写进指令，不单独硬拦截）
    for ob in out:
        if ob["kind"] == "thin_plate":
            ob["instruction"] += "；帆与桅杆、桅杆与船身须真实相接"
        if ob["kind"] == "separate_count" and "吊舱" in ob["label"]:
            ob["instruction"] += "；吊舱与轮缘相接，不能脱离"
    return out


# ---------------------------------------------------------------- 引导与反馈
def brief_lines(obligations):
    """义务清单的简短标题行（供规划/造型提示词）。"""
    lines = []
    for ob in obligations or []:
        tag = "硬" if ob.get("hard", True) else "软"
        lines.append(f"- [{tag}] {ob.get('label')}（{ob.get('source_phrase')}）：{ob.get('instruction')}")
    return lines


def plan_guidance(desc, obligations):
    """规划阶段引导文本：要求把每条义务落实为部位/数量/尺寸/形状/颜色。"""
    if not obligations:
        return ""
    lines = ["## 需求几何义务（规划时必须逐条落实到具体部位与尺寸；造型阶段会逐条检查）"]
    lines += brief_lines(obligations)
    lines.append("规划要求：parts 必须覆盖上述部位；features/structure 里写清每个部位的数量、"
                 "尺寸比例、位置、开口/中空/斜坡/薄面/收分等形状；可另在 args 中附 "
                 "\"geometryPlan\": [\"部位id: 形状/尺寸/位置/孔洞/留白/数量/颜色\"]（会带入造型提示）。")
    lines.append("禁止把有开口/中空/分离/薄面/曲线/外伸需求的对象简化成实心方盒加表面色块。")
    return "\n".join(lines)


def _plan_parts(plan):
    return (plan or {}).get("parts") or []


def _target_ids(plan, hints):
    if not hints:
        return []
    return [str(p.get("id")) for p in _plan_parts(plan)
            if any(k.lower() in (str(p.get("id") or "") + " " + str(p.get("name") or "")).lower()
                   for k in hints)]


def plan_gaps(plan, obligations):
    """规划未显式覆盖的义务（仅温和提示）：关键部位在 plan.parts 中无匹配。"""
    gaps = []
    for ob in obligations or []:
        hints = ob.get("part_hints") or []
        if not hints:
            continue
        if any(k in ("屋顶", "房顶", "roof") for k in hints) and any(
                k in (str(p.get("name") or "") + str(p.get("id") or ""))
                for p in _plan_parts(plan) for k in ("屋顶", "房顶", "roof")):
            continue
        if not _target_ids(plan, hints):
            gaps.append(f"{ob.get('label')}：规划 parts 中没有匹配 {'/'.join(hints[:3])} 的部位")
    return gaps


def draw_guidance(desc, obligations, plan=None, parts=None):
    """造型阶段引导文本：逐条义务 + 对应部位 id + 几何实现要求。"""
    if not obligations:
        return ""
    lines = ["## 首次造型必须落实的需求几何义务（程序逐条检查；未过会打回草稿 r000 局部纠错）"]
    for ob in obligations or []:
        tag = "必须" if ob.get("hard", True) else "尽量"
        ids = _target_ids(plan, ob.get("part_hints") or [])
        id_txt = f" → 部位 id：{'、'.join(ids[:6])}" if ids else ""
        lines.append(f"- [{tag}] {ob.get('label')}{id_txt}：{ob.get('instruction')}")
    geo_plan = (plan or {}).get("geometryPlan") if isinstance(plan, dict) else None
    if isinstance(geo_plan, list) and geo_plan:
        lines.append("规划里的 geometryPlan（尽量照此实现）：")
        lines += [f"  - {str(x)[:200]}" for x in geo_plan[:16]]
    lines.append("通用硬要求：开口/内院用 hollow 真实挖空；斜面用 wedge/loft；分离部件各自建模并连接；"
                 "薄面 1~2 格厚；颜色涂在对应部位外露表面；不得用实心方盒+色块代替几何特征。")
    return "\n".join(lines)

def feedback_text(result, limit=8):
    """把义务检查失败整理成可 observe 的纠偏反馈（数值证据 + 修正方向）。"""
    if not isinstance(result, dict):
        return ""
    failed = [r for r in (result.get("results") or []) if not r.get("ok")]
    failed.sort(key=lambda r: (0 if r.get("hard", True) else 1))
    lines = []
    for item in failed[:int(limit)]:
        errs = "；".join(str(e) for e in (item.get("errors") or [])[:3])
        lines.append(f"- {item.get('label')}：{errs or '未满足'}。修正方向：{item.get('instruction')}")
    if not lines:
        return ""
    return ("需求几何义务未通过（硬失败 "
            f"{len(result.get('hard_failed_ids') or [])} 项 / 共失败 {len(failed)} 项）：\n"
            + "\n".join(lines))


def retention_violations(before_result, after_result):
    """之前通过、之后失败（或硬失败/错误数恶化）的义务列表。"""
    if not isinstance(before_result, dict) or not isinstance(after_result, dict):
        return []
    before = {r.get("id"): r for r in (before_result.get("results") or [])}
    out = []
    for item in after_result.get("results") or []:
        prev = before.get(item.get("id"))
        if prev and prev.get("ok") and not item.get("ok"):
            out.append(item)
    return out
