"""Бренд Nigget Finance для отчётов: цвета (токены дизайн-системы, светлая тема), шрифты и знак.

Дизайн-система: https://claude.ai/artifact/JX4BJtMW4vQ9VWwio12xyC, токены — assets/brand/tokens.json.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"

# Цвета (светлая тема) — совпадают с tokens.json
PAPER = "#F4F6F2"
SURFACE = "#FFFFFF"
SUNKEN = "#E8ECE6"
RULE = "#CBD4CC"
RULE_STRONG = "#7F8D84"
INK = "#142019"
MUTED = "#4D5B52"
BRAND = "#0E5C45"
TINT = "#D5E7DE"
CREDIT = "#156B3C"   # приход
DEBIT = "#AE2318"    # расход, минус
USD = "#265F92"
UZS = "#8C5F06"
WARN_BG = "#FBEFD2"
WARN = "#6B4700"

CURRENCY_COLOR = {"USD": USD, "UZS": UZS}

# Файлы шрифтов: роль → (файл, запасной вариант DejaVu)
FONT_FILES = {
    "head": "FiraSansCondensed-Bold.ttf",
    "head-semi": "FiraSansCondensed-SemiBold.ttf",
    "body": "GolosText-Regular.ttf",
    "body-bold": "GolosText-SemiBold.ttf",
    "mono": "IBMPlexMono-Regular.ttf",
    "mono-med": "IBMPlexMono-Medium.ttf",
}

# Знак: две графы, перенос между ними и двойная черта итога (сетка 64×64, y — вниз)
MARK_RECTS = [(12, 6, 9, 38), (43, 6, 9, 38), (12, 50, 40, 3.5), (12, 56.5, 40, 3.5)]
MARK_POLY = [(23.5, 6), (31.5, 6), (40.5, 44), (32.5, 44)]


def font_path(role: str) -> Path | None:
    p = FONT_DIR / FONT_FILES[role]
    return p if p.exists() else None


# ----------------------------------------------------------------- ReportLab


@lru_cache
def reportlab_fonts() -> dict[str, str]:
    """Регистрирует шрифты в ReportLab. Возвращает роль → имя шрифта (с запасным DejaVu)."""
    import matplotlib
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    dejavu = Path(matplotlib.get_data_path()) / "fonts" / "ttf"
    fallback = {"head": "DejaVuSans-Bold.ttf", "head-semi": "DejaVuSans-Bold.ttf", "body": "DejaVuSans.ttf",
                "body-bold": "DejaVuSans-Bold.ttf", "mono": "DejaVuSansMono.ttf", "mono-med": "DejaVuSansMono.ttf"}
    names = {}
    for role in FONT_FILES:
        name = "NF-" + role
        path = font_path(role) or dejavu / fallback[role]
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(path)))
        names[role] = name
    pdfmetrics.registerFontFamily("NF-body", normal=names["body"], bold=names["body-bold"],
                                  italic=names["body"], boldItalic=names["body-bold"])
    return names


def draw_mark(canvas, x: float, y_top: float, scale: float, color: str = BRAND) -> None:
    """Рисует знак на холсте ReportLab: (x, y_top) — левый верхний угол сетки 64×64."""
    from reportlab.lib import colors

    canvas.saveState()
    canvas.setFillColor(colors.HexColor(color))
    for px, py, w, h in MARK_RECTS:
        canvas.rect(x + px * scale, y_top - (py + h) * scale, w * scale, h * scale, stroke=0, fill=1)
    path = canvas.beginPath()
    for i, (a, b) in enumerate(MARK_POLY):
        (path.moveTo if i == 0 else path.lineTo)(x + a * scale, y_top - b * scale)
    path.close()
    canvas.drawPath(path, stroke=0, fill=1)
    canvas.restoreState()


# ----------------------------------------------------------------- Matplotlib


@lru_cache
def matplotlib_fonts() -> dict[str, str]:
    """Добавляет шрифты в Matplotlib. Возвращает роль → имя семейства."""
    from matplotlib import font_manager

    families = {}
    for role in FONT_FILES:
        path = font_path(role)
        if path is None:
            families[role] = "DejaVu Sans Mono" if role.startswith("mono") else "DejaVu Sans"
            continue
        font_manager.fontManager.addfont(str(path))
        families[role] = font_manager.FontProperties(fname=str(path)).get_name()
    return families


@lru_cache
def mpl_font(role: str):
    """FontProperties по файлу шрифта — точное начертание без подбора по имени семейства."""
    from matplotlib.font_manager import FontProperties

    matplotlib_fonts()
    path = font_path(role)
    if path is None:
        return FontProperties(family="DejaVu Sans Mono" if role.startswith("mono") else "DejaVu Sans",
                              weight="bold" if role in ("head", "head-semi", "body-bold") else "normal")
    return FontProperties(fname=str(path))


def mpl_mark(fig, x: float, y: float, size: float, color: str = BRAND) -> None:
    """Рисует знак на фигуре Matplotlib. (x, y) — левый верхний угол в долях фигуры, size — сторона в долях высоты."""
    from matplotlib.patches import Polygon, Rectangle

    w_in, h_in = fig.get_size_inches()
    sx = size * h_in / w_in / 64  # единица сетки по x в долях ширины
    sy = size / 64

    def X(a):
        return x + a * sx

    def Y(b):
        return y - b * sy

    for px, py, w, h in MARK_RECTS:
        fig.patches.append(Rectangle((X(px), Y(py + h)), w * sx, h * sy, transform=fig.transFigure,
                                     facecolor=color, edgecolor="none"))
    fig.patches.append(Polygon([(X(a), Y(b)) for a, b in MARK_POLY], closed=True, transform=fig.transFigure,
                               facecolor=color, edgecolor="none"))
