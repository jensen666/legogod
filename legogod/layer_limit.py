# ============================================================
# 层数上限（纵向单轴空间容量）配置
#
# 背景：2026-12-20 的 14 vs 32 层真实 E2E 对照（M16 铁塔 / M18 摩天轮达到历史
# 未见的表达与交付改善；M17 歌剧院两档只用 10–12 层、不受该上限约束）确认后，
# 缺省层数上限由 14 提升为 32。本模块继续作为单一开关：
#   * 缺省 32 层——新的生产默认；
#   * 显式设置 LEGOGOD_MAX_LAYERS（2..32）可覆盖，如设 14 可回退旧的 14 层基线；
#   * 只放宽层数，MAX_WD=24 / MAX_VOX=5800 保持不变（不联动放大所有上限）。
#
# 环境变量必须在进程启动前设置（prompts.AGENT_SYSTEM、agent/plan_scale/
# workflow_schema 的 MAX_LAYERS 都在导入时取值）；tools.e2e_round 的
# --max-layers 会把它注入服务端子进程并写入环境快照。
# ============================================================
import os

ENV_MAX_LAYERS = "LEGOGOD_MAX_LAYERS"
DEFAULT_MAX_LAYERS = 32
MIN_MAX_LAYERS = 2
MAX_MAX_LAYERS = 32

# 最近一次解析的说明（None=按合法值生效或未设置；字符串=说明为何回退默认值）。
# 仅用于诊断，不参与判定；模块不打印日志以免污染 JSON 标准输出。
_LAST_NOTE = None


def parse_max_layers(raw):
    """解析层数上限文本，返回 (value, note|None)。

    空值/未设置 → 默认 32；不是整数或不在 2..32 → 回退默认 32 并返回说明。
    非法值不得悄悄把运行配置变成另一个上限，调用方应核对 note / 生效值留证。
    """
    global _LAST_NOTE
    if raw is None or not str(raw).strip():
        _LAST_NOTE = None
        return DEFAULT_MAX_LAYERS, None
    text = str(raw).strip()
    try:
        value = int(text)
    except (TypeError, ValueError):
        note = (f"{ENV_MAX_LAYERS}={text!r} 不是整数，回退默认 {DEFAULT_MAX_LAYERS} 层")
        _LAST_NOTE = note
        return DEFAULT_MAX_LAYERS, note
    if not (MIN_MAX_LAYERS <= value <= MAX_MAX_LAYERS):
        note = (f"{ENV_MAX_LAYERS}={value} 超出允许范围 "
                f"{MIN_MAX_LAYERS}..{MAX_MAX_LAYERS}，回退默认 {DEFAULT_MAX_LAYERS} 层")
        _LAST_NOTE = note
        return DEFAULT_MAX_LAYERS, note
    _LAST_NOTE = None
    return value, None


def max_layers():
    """当前进程的层数上限（缺省 32；显式 LEGOGOD_MAX_LAYERS 时取配置值）。"""
    value, _note = parse_max_layers(os.environ.get(ENV_MAX_LAYERS))
    return value


def last_note():
    """最近一次 max_layers()/parse_max_layers() 的解析说明（无异常返回 None）。"""
    return _LAST_NOTE


def is_default():
    """当前层数上限是否仍为默认值（未设置合法 LEGOGOD_MAX_LAYERS）。"""
    return max_layers() == DEFAULT_MAX_LAYERS
