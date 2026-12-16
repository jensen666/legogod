# ============================================================
# 造型路线实验入口的环境变量与路线解析（轻量模块：不导入 llm/工作流，
# 供 Web/API 传输层与任务服务在导入时安全使用，保持 Web-only 导入隔离）。
# ============================================================
import os

ENV_EXPERIMENT = "LEGOGOD_SHAPE_EXPERIMENT"
ENV_ROUTE = "LEGOGOD_SHAPE_ROUTE"
ENV_VISION_MODEL = "LEGOGOD_VISION_MODEL"
ENV_IMAGE_MODEL = "LEGOGOD_IMAGE_MODEL"
ROUTE_HEADER = "X-Legogod-Shape-Route"
VALID_ROUTES = ("A", "B", "C", "D", "E")
DEFAULT_ROUTE = "A"
_TRUE_VALUES = ("1", "on", "true", "yes", "y")


def experiment_enabled():
    """造型路线实验入口是否开启（仅显式设置环境变量时开启）。"""
    raw = (os.environ.get(ENV_EXPERIMENT) or "").strip().lower()
    return raw in _TRUE_VALUES


def resolve_route(raw):
    """把请求头/环境变量里的路线值规范化；空值返回 None，非法值抛 ValueError。"""
    route = str(raw or "").strip().upper()
    if not route:
        return None
    if route not in VALID_ROUTES:
        raise ValueError(f"shapeRoute 只能是 {'/'.join(VALID_ROUTES)}，实际 {raw!r}")
    return route


def default_route():
    """服务端默认路线：实验开关关闭时恒为 A；开启时读 env，缺省 A。"""
    if not experiment_enabled():
        return DEFAULT_ROUTE
    try:
        return resolve_route(os.environ.get(ENV_ROUTE)) or DEFAULT_ROUTE
    except ValueError:
        return DEFAULT_ROUTE
