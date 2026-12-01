"""PNG-графики (matplotlib) в стиле дизайн-системы Nigget Finance.

USD и UZS никогда не рисуются на одной оси — у каждой валюты своя панель и свой цвет
(USD — синий, UZS — янтарный). Приход — зелёный, расход — «красные чернила». Структура — линейками.
"""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402

from ..money import fmt_number  # noqa: E402
from . import brand  # noqa: E402

FONTS = brand.matplotlib_fonts()
HEAD = brand.mpl_font("head")
HEAD_SEMI = brand.mpl_font("head-semi")
MONO = brand.mpl_font("mono-med")
BODY_BOLD = brand.mpl_font("body-bold")

plt.rcParams.update(
    {
        "font.family": FONTS["body"],
        "font.size": 9.5,
        "axes.edgecolor": brand.RULE,
        "axes.labelcolor": brand.MUTED,
        "axes.titlelocation": "left",
        "axes.titlepad": 10,
        "xtick.color": brand.MUTED,
        "ytick.color": brand.MUTED,
        "xtick.major.size": 0,
        "ytick.major.size": 0,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.spines.left": False,
        "axes.grid": True,
        "axes.grid.axis": "y",
        "grid.color": brand.RULE,
        "grid.linewidth": 0.7,
        "figure.facecolor": brand.SURFACE,
        "axes.facecolor": brand.SURFACE,
        "legend.frameon": False,
        "axes.axisbelow": True,
    }
)

CUR_LABEL = {"USD": "USD, $", "UZS": "UZS, сум"}


def _fmt_axis(v: float, _pos=None) -> str:
    # float здесь только для подписей оси, не для расчётов
    a = abs(v)
    if a >= 1_000_000_000:
        return f"{round(v / 1_000_000_000, 2):g} млрд"
    if a >= 1_000_000:
        return f"{round(v / 1_000_000, 2):g} млн"
    if a >= 1000:
        return f"{round(v / 1000, 2):g} тыс"
    return f"{v:g}"


def _title(ax, text: str, cur: str | None = None) -> None:
    ax.set_title(text, loc="left", fontproperties=HEAD_SEMI, fontsize=13, color=brand.INK)
    if cur:
        ax.text(1.0, 1.02, CUR_LABEL[cur], transform=ax.transAxes, ha="right", va="bottom",
                color=brand.CURRENCY_COLOR[cur], fontsize=9, fontproperties=BODY_BOLD)


def _signature(fig) -> None:
    """Подпись бренда в правом нижнем углу: знак и название — одного размера на любой фигуре."""
    w, h = fig.get_size_inches()
    size = 0.24 / h            # высота знака ≈ 0.24 дюйма
    x = 1 - 1.55 / w
    y = -0.42 / h              # под областью графиков: bbox_inches="tight" расширит картинку
    fig.text(x + 0.27 / w, y, "Nigget Finance", fontsize=9, color=brand.MUTED, fontproperties=HEAD_SEMI,
             va="bottom")
    brand.mpl_mark(fig, x, y + size, size)


def _to_png(fig, signature: bool = True) -> bytes:
    if signature:
        _signature(fig)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160, bbox_inches="tight", pad_inches=0.25, facecolor=brand.SURFACE)
    plt.close(fig)
    return buf.getvalue()


def _empty(title: str) -> bytes:
    fig, ax = plt.subplots(figsize=(8, 3))
    ax.axis("off")
    _title(ax, title)
    ax.text(0.5, 0.45, "Нет данных за выбранный период", ha="center", va="center", color=brand.MUTED, fontsize=12,
            transform=ax.transAxes)
    return _to_png(fig)


def _currencies(data: dict) -> list[str]:
    found = set()
    for v in data.values():
        if isinstance(v, dict):
            found |= {c for c, x in v.items() if x}
    return [c for c in ("USD", "UZS") if c in found]


def bars_by_key(data: dict[str, dict[str, Decimal]], title: str, color: str | None = None) -> bytes:
    """Столбцы по ключам (дни / недели / месяцы), по панели на валюту в цвете валюты."""
    curs = _currencies(data)
    if not curs:
        return _empty(title)
    keys = list(data.keys())
    fig, axes = plt.subplots(len(curs), 1, figsize=(max(8, min(16, len(keys) * 0.45 + 3)), 3.3 * len(curs)),
                             squeeze=False)
    for ax, cur in zip(axes[:, 0], curs):
        vals = [float(data[k].get(cur, 0)) for k in keys]
        ax.bar(range(len(keys)), vals, color=color or brand.CURRENCY_COLOR[cur], width=0.62)
        _title(ax, title, cur)
        ax.yaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        ax.yaxis.set_major_locator(MaxNLocator(5))
        step = max(1, len(keys) // 16)
        ax.set_xticks(range(0, len(keys), step))
        ax.set_xticklabels([keys[i] for i in range(0, len(keys), step)], rotation=45 if len(keys) > 8 else 0,
                           ha="right" if len(keys) > 8 else "center")
        ax.axhline(0, color=brand.RULE_STRONG, linewidth=0.8)
        # подпись только у максимума — без цифр на каждом столбце
        if vals and max(vals) > 0:
            i = vals.index(max(vals))
            ax.annotate(fmt_number(Decimal(str(round(vals[i], 2)))), (i, vals[i]), textcoords="offset points",
                        xytext=(0, 4), ha="center", color=brand.INK, fontsize=8.5, fontproperties=MONO)
    fig.tight_layout(h_pad=2.2)
    return _to_png(fig)


def hbars(rows: list[tuple[str, dict[str, Decimal]]], title: str, color: str | None = None) -> bytes:
    """Горизонтальные столбцы (категории, топ партнёров): по панели на валюту, с суммой и долей."""
    curs = [c for c in ("USD", "UZS") if any(t.get(c) for _, t in rows)]
    if not curs:
        return _empty(title)
    n = max(len([1 for _, t in rows if t.get(c)]) for c in curs)
    fig, axes = plt.subplots(1, len(curs), figsize=(6.6 * len(curs), max(3, 0.42 * n + 1.6)), squeeze=False)
    for ax, cur in zip(axes[0], curs):
        items = sorted(((name, t.get(cur, Decimal(0))) for name, t in rows if t.get(cur)), key=lambda x: x[1])
        total = sum((v for _, v in items), Decimal(0))
        vals = [float(v) for _, v in items]
        ax.barh(range(len(items)), vals, color=color or brand.CURRENCY_COLOR[cur], height=0.62)
        ax.set_yticks(range(len(items)))
        ax.set_yticklabels([name for name, _ in items], color=brand.INK)
        ax.grid(axis="x", color=brand.RULE)
        ax.grid(axis="y", visible=False)
        ax.spines["left"].set_visible(True)
        ax.spines["left"].set_color(brand.RULE_STRONG)
        ax.spines["bottom"].set_visible(False)
        ax.xaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        ax.xaxis.set_major_locator(MaxNLocator(4))
        _title(ax, title, cur)
        for i, (_, v) in enumerate(items):
            pct = (v * 100 / total).quantize(Decimal("0.1")) if total else Decimal(0)
            ax.annotate(f"  {fmt_number(v)}", (float(v), i), va="center", color=brand.INK, fontsize=8.5,
                        fontproperties=MONO)
            ax.annotate(f"{pct}%", (1.0, i), xycoords=("axes fraction", "data"), va="center", ha="right",
                        color=brand.MUTED, fontsize=8)
        ax.set_xlim(0, max(vals) * 1.55 if vals else 1)
    fig.tight_layout(w_pad=3)
    return _to_png(fig)


def lines(series: dict[str, dict[str, list[tuple[date, Decimal]]]], title: str, end_labels: bool = False) -> bytes:
    """Линии по датам. series = {валюта: {название линии: [(дата, значение)]}}. По панели на валюту."""
    curs = [c for c in ("USD", "UZS") if c in series and any(any(v for _, v in s) for s in series[c].values())]
    if not curs:
        return _empty(title)
    fig, axes = plt.subplots(len(curs), 1, figsize=(10, 3.5 * len(curs)), squeeze=False)
    for ax, cur in zip(axes[:, 0], curs):
        for name, pts in series[cur].items():
            color = {"Приход": brand.CREDIT, "Расход": brand.DEBIT}.get(name, brand.CURRENCY_COLOR[cur])
            xs = [d for d, _ in pts]
            ys = [float(v) for _, v in pts]
            ax.plot(xs, ys, color=color, linewidth=2, label=name, marker="o" if len(xs) <= 31 else None,
                    markersize=3.5)
            if ys and end_labels:
                ax.annotate(f"  {fmt_number(Decimal(str(round(ys[-1], 2))))}", (xs[-1], ys[-1]), color=brand.INK,
                            fontsize=9, va="center", fontproperties=MONO)
        _title(ax, title, cur)
        ax.yaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        ax.yaxis.set_major_locator(MaxNLocator(5))
        ax.axhline(0, color=brand.RULE_STRONG, linewidth=0.8)
        if len(series[cur]) > 1:
            ax.legend(loc="upper left", fontsize=9, handlelength=1.6)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
        ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=12))
    fig.autofmt_xdate()
    fig.tight_layout(h_pad=2.2)
    return _to_png(fig)


def summary_card(
    title: str,
    period: str,
    expenses: dict[str, Decimal],
    balances: dict[str, Decimal],
    categories: list[tuple[str, dict[str, Decimal]]],
    daily: dict[date, dict[str, Decimal]],
) -> bytes:
    """Сводная картинка для Telegram: расходы и остаток по валютам, категории, расходы по дням."""
    curs = ["USD", "UZS"]
    fig = plt.figure(figsize=(10, 11.2))
    gs = fig.add_gridspec(4, 2, height_ratios=[1.0, 1.6, 1.25, 1.25], hspace=0.62, wspace=0.42,
                          top=0.905, bottom=0.04, left=0.04, right=0.98)

    # шапка: знак, название, период, двойная черта итога
    brand.mpl_mark(fig, 0.02, 0.985, 0.045)
    fig.text(0.085, 0.958, "Nigget Finance", fontsize=20, color=brand.INK, fontproperties=HEAD, va="center")
    fig.text(0.98, 0.958, period, fontsize=10, color=brand.MUTED, ha="right", va="center")
    for y in (0.932, 0.928):
        fig.add_artist(Line2D([0.02, 0.98], [y, y], color=brand.RULE_STRONG, linewidth=0.8, transform=fig.transFigure))

    head = fig.add_subplot(gs[0, :])
    head.axis("off")
    for i, cur in enumerate(curs):
        x = i * 0.5
        head.text(x, 0.62, f"РАСХОДЫ · {cur}", fontsize=8.5, color=brand.MUTED, fontproperties=BODY_BOLD,
                  transform=head.transAxes)
        head.text(x, 0.22, fmt_number(expenses.get(cur, Decimal(0))), fontsize=19, color=brand.DEBIT,
                  fontproperties=MONO, transform=head.transAxes)
        head.text(x + 0.25, 0.62, f"ОСТАТОК · {cur}", fontsize=8.5, color=brand.MUTED, fontproperties=BODY_BOLD,
                  transform=head.transAxes)
        bal = balances.get(cur, Decimal(0))
        head.text(x + 0.25, 0.22, fmt_number(bal), fontsize=19, color=brand.DEBIT if bal < 0 else brand.INK,
                  fontproperties=MONO, transform=head.transAxes)
        head.add_artist(Line2D([x, x + 0.44], [0.08, 0.08], color=brand.CURRENCY_COLOR[cur], linewidth=2.2,
                               transform=head.transAxes))

    for i, cur in enumerate(curs):
        ax = fig.add_subplot(gs[1, i])
        items = sorted(((n, t.get(cur, Decimal(0))) for n, t in categories if t.get(cur)), key=lambda x: x[1])
        _title(ax, "По категориям", cur)
        if not items:
            ax.axis("off")
            ax.text(0.5, 0.5, "нет расходов", ha="center", color=brand.MUTED, transform=ax.transAxes)
            continue
        total = sum((v for _, v in items), Decimal(0))
        ax.barh(range(len(items)), [float(v) for _, v in items], color=brand.CURRENCY_COLOR[cur], height=0.62)
        ax.set_yticks(range(len(items)))
        ax.set_yticklabels([n for n, _ in items], fontsize=8.5, color=brand.INK)
        ax.grid(axis="y", visible=False)
        ax.grid(axis="x", color=brand.RULE)
        ax.spines["bottom"].set_visible(False)
        ax.xaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        ax.xaxis.set_major_locator(MaxNLocator(3))
        for j, (_, v) in enumerate(items):
            pct = (v * 100 / total).quantize(Decimal("1"))
            ax.annotate(f" {pct}%" if pct >= 1 else " <1%", (float(v), j), va="center", fontsize=8, color=brand.MUTED)
        ax.set_xlim(0, float(items[-1][1]) * 1.3)

    days = sorted(daily)
    for i, cur in enumerate(curs):
        ax = fig.add_subplot(gs[2 + i, :])
        _title(ax, "Расходы по дням", cur)
        vals = [float(daily[d].get(cur, 0)) for d in days]
        if not any(vals):
            ax.axis("off")
            ax.text(0.5, 0.5, "нет расходов", ha="center", color=brand.MUTED, transform=ax.transAxes)
            continue
        ax.bar(range(len(days)), vals, color=brand.CURRENCY_COLOR[cur], width=0.62)
        ax.axhline(0, color=brand.RULE_STRONG, linewidth=0.8)
        step = max(1, len(days) // 14)
        ax.set_xticks(range(0, len(days), step))
        ax.set_xticklabels([days[k].strftime("%d.%m") for k in range(0, len(days), step)], fontsize=8)
        ax.yaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        ax.yaxis.set_major_locator(MaxNLocator(4))
    return _to_png(fig, signature=False)
