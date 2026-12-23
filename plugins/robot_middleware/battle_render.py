"""战斗图渲染：把 battle_repo 的整图 JSON 画成 PNG 字节。

无显示器环境使用 Agg 画布，且只使用面向对象的 ``Figure`` /
``FigureCanvasAgg``（不碰全局 ``pyplot`` 状态），可安全地在
``asyncio.to_thread`` 中被多个群并发调用。

第一期为简单二维坐标图：等比例坐标轴 + 浅色网格 + 圆点 + 名称与标签，
不做遮挡、寻路、阵营配色与自动避让。
"""

import io

import matplotlib

matplotlib.rcParams["font.sans-serif"] = [
    "Microsoft YaHei",
    "SimHei",
    "PingFang SC",
    "Noto Sans CJK SC",
    "Arial Unicode MS",
    "DejaVu Sans",
]
matplotlib.rcParams["axes.unicode_minus"] = False

from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from plugins.robot_middleware.battle_parser import format_num  # noqa: E402

_MAX_FIG_SIDE = 8.0
_MIN_FIG_SIDE = 3.0
_POINT_COLOR = "#4C78A8"
_TAG_COLOR = "#B0413E"
_GRID_COLOR = "#D9D9D9"


def _figure_size(width: float, height: float) -> tuple[float, float]:
    ratio = width / height if height else 1.0
    if ratio >= 1:
        fig_w = _MAX_FIG_SIDE
        fig_h = _MAX_FIG_SIDE / ratio
    else:
        fig_h = _MAX_FIG_SIDE
        fig_w = _MAX_FIG_SIDE * ratio
    return max(fig_w, _MIN_FIG_SIDE), max(fig_h, _MIN_FIG_SIDE)


def render_map_png(view: dict) -> bytes:
    """根据 ``view_map`` 返回的图数据渲染 PNG，返回图片字节。"""
    width = float(view["width"])
    height = float(view["height"])
    tokens = view.get("tokens", [])

    fig = Figure(figsize=_figure_size(width, height), dpi=120, facecolor="white")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot(111)
    ax.set_facecolor("white")

    ax.set_xlim(0, width)
    ax.set_ylim(0, height)
    ax.set_aspect("equal", adjustable="box")
    ax.grid(True, linestyle="--", linewidth=0.7, color=_GRID_COLOR, alpha=0.8)
    ax.tick_params(labelsize=8, colors="#666666")
    for spine in ax.spines.values():
        spine.set_color("#BBBBBB")
        spine.set_linewidth(0.8)

    ax.set_title(
        f"{view['name']}（{format_num(width)}×{format_num(height)}）",
        fontsize=13,
        pad=10,
    )

    for token in tokens:
        x = float(token["x"])
        y = float(token["y"])
        ax.scatter(
            [x], [y], s=150, color=_POINT_COLOR, zorder=3,
            edgecolors="white", linewidths=1.2,
        )
        ax.annotate(
            token["name"], (x, y),
            xytext=(0, 8), textcoords="offset points",
            ha="center", va="bottom", fontsize=9.5, fontweight="bold",
            color="#222222", zorder=4,
        )
        tags = token.get("tags") or []
        if tags:
            tag_text = " ".join(f"#{tag}" for tag in tags)
            ax.annotate(
                tag_text, (x, y),
                xytext=(0, -10), textcoords="offset points",
                ha="center", va="top", fontsize=7.5, color=_TAG_COLOR, zorder=4,
            )

    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", bbox_inches="tight", facecolor="white")
    fig.clear()
    return buffer.getvalue()
