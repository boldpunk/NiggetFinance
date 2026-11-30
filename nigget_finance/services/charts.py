"""PNG-графики (matplotlib). USD и UZS никогда не рисуются на одной оси — отдельные панели."""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.dates as mdates  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402

from ..money import fmt_number  # noqa: E402

# Палитра: категориальные слоты в фиксированном порядке, текст — нейтральные цвета
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
INCOME_COLOR = SERIES[0]
EXPENSE_COLOR = SERIES[1]
SURFACE = "#ffffff"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "font.size": 10,
        "axes.edgecolor": GRID,
        "axes.labelcolor": TEXT_2,
        "axes.titlecolor": TEXT,
        "axes.titlesize": 12,
        "axes.titleweight": "bold",
        "axes.titlelocation": "left",
        "xtick.color": TEXT_2,
        "ytick.color": TEXT_2,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "axes.grid.axis": "y",
        "grid.color": GRID,
        "grid.linewidth": 0.8,
        "figure.facecolor": SURFACE,
        "axes.facecolor": SURFACE,
        "legend.frameon": False,
        "axes.axisbelow": True,
    }
)

CUR_LABEL = {"USD": "USD ($)", "UZS": "UZS (сум)"}


def _fmt_axis(v: float, _pos=None) -> str:
    # для подписей оси float допустим: это только отображение, не расчёт
    a = abs(v)
    if a >= 1_000_000_000:
        return f"{round(v / 1_000_000_000, 2):g} млрд"
    if a >= 1_000_000:
        return f"{round(v / 1_000_000, 2):g} млн"
    if a >= 1000:
        return f"{round(v / 1000, 2):g} тыс"
    return f"{v:g}"


def _to_png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160, bbox_inches="tight", facecolor=SURFACE)
    plt.close(fig)
    return buf.getvalue()


def _empty(title: str) -> bytes:
    fig, ax = plt.subplots(figsize=(8, 3))
    ax.axis("off")
    ax.set_title(title)
    ax.text(0.5, 0.5, "Нет данных за выбранный период", ha="center", va="center", color=TEXT_2, fontsize=12,
            transform=ax.transAxes)
    return _to_png(fig)


def _currencies(data: dict) -> list[str]:
    found = set()
    for v in data.values():
        if isinstance(v, dict):
            found |= {c for c, x in v.items() if x}
    return [c for c in ("USD", "UZS") if c in found]


def bars_by_key(data: dict[str, dict[str, Decimal]], title: str, color: str = EXPENSE_COLOR) -> bytes:
    """Столбцы по ключам (дни / недели / месяцы), по панели на валюту."""
    curs = _currencies(data)
    if not curs:
        return _empty(title)
    keys = list(data.keys())
    fig, axes = plt.subplots(len(curs), 1, figsize=(max(8, min(16, len(keys) * 0.45 + 3)), 3.2 * len(curs)),
                             squeeze=False)
    for ax, cur in zip(axes[:, 0], curs):
        vals = [float(data[k].get(cur, 0)) for k in keys]
        ax.bar(range(len(keys)), vals, color=color, width=0.6)
        ax.set_title(f"{title} — {CUR_LABEL[cur]}")
        ax.yaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        step = max(1, len(keys) // 16)
        ax.set_xticks(range(0, len(keys), step))
        ax.set_xticklabels([keys[i] for i in range(0, len(keys), step)], rotation=45 if len(keys) > 8 else 0,
                           ha="right" if len(keys) > 8 else "center")
        ax.set_axisbelow(True)
        # подпись только максимума — без цифр на каждом столбце
        if vals and max(vals) > 0:
            i = vals.index(max(vals))
            ax.annotate(fmt_number(Decimal(str(round(vals[i], 2)))), (i, vals[i]), textcoords="offset points",
                        xytext=(0, 4), ha="center", color=TEXT, fontsize=9)
    fig.tight_layout()
    return _to_png(fig)


def hbars(rows: list[tuple[str, dict[str, Decimal]]], title: str, color: str = SERIES[0]) -> bytes:
    """Горизонтальные столбцы (категории, топ партнёров), по панели на валюту, с подписями значений и долей."""
    curs = [c for c in ("USD", "UZS") if any(t.get(c) for _, t in rows)]
    if not curs:
        return _empty(title)
    fig, axes = plt.subplots(1, len(curs), figsize=(6.5 * len(curs), max(3, 0.45 * len(rows) + 1.5)), squeeze=False)
    for ax, cur in zip(axes[0], curs):
        items = sorted(((n, t.get(cur, Decimal(0))) for n, t in rows if t.get(cur)), key=lambda x: x[1])
        total = sum((v for _, v in items), Decimal(0))
        names = [n for n, _ in items]
        vals = [float(v) for _, v in items]
        ax.barh(range(len(items)), vals, color=color, height=0.6)
        ax.set_yticks(range(len(items)))
        ax.set_yticklabels(names, color=TEXT)
        ax.grid(axis="x", color=GRID)
        ax.grid(axis="y", visible=False)
        ax.xaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        ax.xaxis.set_major_locator(MaxNLocator(4))
        ax.set_title(f"{title} — {CUR_LABEL[cur]}")
        for i, (_, v) in enumerate(items):
            pct = (v * 100 / total).quantize(Decimal("0.1")) if total else Decimal(0)
            ax.annotate(f" {fmt_number(v)} ({pct}%)", (float(v), i), va="center", color=TEXT, fontsize=8.5)
        ax.set_xlim(0, max(vals) * 1.45 if vals else 1)
    fig.tight_layout()
    return _to_png(fig)


def lines(series: dict[str, dict[str, list[tuple[date, Decimal]]]], title: str, end_labels: bool = False) -> bytes:
    """Линии по датам. series = {валюта: {название линии: [(дата, значение)]}}. По панели на валюту."""
    curs = [c for c in ("USD", "UZS") if c in series and any(any(v for _, v in s) for s in series[c].values())]
    if not curs:
        return _empty(title)
    fig, axes = plt.subplots(len(curs), 1, figsize=(10, 3.4 * len(curs)), squeeze=False)
    for ax, cur in zip(axes[:, 0], curs):
        for idx, (name, pts) in enumerate(series[cur].items()):
            color = {"Приход": INCOME_COLOR, "Расход": EXPENSE_COLOR}.get(name, SERIES[idx % len(SERIES)])
            xs = [d for d, _ in pts]
            ys = [float(v) for _, v in pts]
            ax.plot(xs, ys, color=color, linewidth=2, label=name, marker="o" if len(xs) <= 31 else None,
                    markersize=4)
            if ys and end_labels:
                ax.annotate(f" {fmt_number(Decimal(str(round(ys[-1], 2))))}", (xs[-1], ys[-1]), color=TEXT,
                            fontsize=9, va="center")
        ax.set_title(f"{title} — {CUR_LABEL[cur]}")
        ax.yaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        if len(series[cur]) > 1:
            ax.legend(loc="upper left", fontsize=9)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m"))
        ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=12))
    fig.autofmt_xdate()
    fig.tight_layout()
    return _to_png(fig)


def summary_card(
    title: str,
    period: str,
    expenses: dict[str, Decimal],
    balances: dict[str, Decimal],
    categories: list[tuple[str, dict[str, Decimal]]],
    daily: dict[date, dict[str, Decimal]],
) -> bytes:
    """Сводная картинка для Telegram: общие расходы, остаток, категории, динамика."""
    curs = ["USD", "UZS"]
    fig = plt.figure(figsize=(10, 11))
    gs = fig.add_gridspec(4, 2, height_ratios=[0.9, 1.6, 1.3, 1.3], hspace=0.6, wspace=0.35)

    head = fig.add_subplot(gs[0, :])
    head.axis("off")
    head.text(0, 1.0, title, fontsize=17, fontweight="bold", color=TEXT, va="top", transform=head.transAxes)
    head.text(0, 0.72, period, fontsize=11, color=TEXT_2, va="top", transform=head.transAxes)
    for i, cur in enumerate(curs):
        x = 0.0 + i * 0.5
        head.text(x, 0.42, f"Расходы, {cur}", fontsize=10, color=TEXT_2, transform=head.transAxes)
        head.text(x, 0.12, f"{fmt_number(expenses.get(cur, Decimal(0)))}", fontsize=18, fontweight="bold",
                  color=TEXT, transform=head.transAxes)
        head.text(x + 0.25, 0.42, f"Остаток, {cur}", fontsize=10, color=TEXT_2, transform=head.transAxes)
        bal = balances.get(cur, Decimal(0))
        head.text(x + 0.25, 0.12, f"{fmt_number(bal)}", fontsize=18, fontweight="bold",
                  color="#d03b3b" if bal < 0 else TEXT, transform=head.transAxes)

    for i, cur in enumerate(curs):
        ax = fig.add_subplot(gs[1, i])
        items = sorted(((n, t.get(cur, Decimal(0))) for n, t in categories if t.get(cur)), key=lambda x: x[1])
        ax.set_title(f"По категориям — {cur}", fontsize=11)
        if not items:
            ax.axis("off")
            ax.text(0.5, 0.5, "нет расходов", ha="center", color=TEXT_2, transform=ax.transAxes)
            continue
        total = sum((v for _, v in items), Decimal(0))
        ax.barh(range(len(items)), [float(v) for _, v in items], color=SERIES[0], height=0.6)
        ax.set_yticks(range(len(items)))
        ax.set_yticklabels([n for n, _ in items], fontsize=8.5, color=TEXT)
        ax.grid(axis="y", visible=False)
        ax.grid(axis="x", color=GRID)
        ax.xaxis.set_major_formatter(FuncFormatter(_fmt_axis))
        ax.xaxis.set_major_locator(MaxNLocator(4))
        for j, (_, v) in enumerate(items):
            pct = (v * 100 / total).quantize(Decimal("1"))
            ax.annotate(f" {pct}%" if pct >= 1 else " <1%", (float(v), j), va="center", fontsize=8, color=TEXT)
        ax.set_xlim(0, float(items[-1][1]) * 1.3)

    days = sorted(daily)
    for i, cur in enumerate(curs):
        ax = fig.add_subplot(gs[2 + i, :])
        ax.set_title(f"Расходы по дням — {cur}", fontsize=11)
        vals = [float(daily[d].get(cur, 0)) for d in days]
        if not any(vals):
            ax.axis("off")
            ax.text(0.5, 0.5, "нет расходов", ha="center", color=TEXT_2, transform=ax.transAxes)
            continue
        ax.bar(range(len(days)), vals, color=EXPENSE_COLOR, width=0.6)
        step = max(1, len(days) // 14)
        ax.set_xticks(range(0, len(days), step))
        ax.set_xticklabels([days[k].strftime("%d.%m") for k in range(0, len(days), step)], fontsize=8)
        ax.yaxis.set_major_formatter(FuncFormatter(_fmt_axis))
    return _to_png(fig)
