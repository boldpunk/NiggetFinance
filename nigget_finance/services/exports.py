"""Выгрузки: PNG-графики, Excel, PDF. Все выгрузки работают за выбранный период."""
from __future__ import annotations

import io
from datetime import date, timedelta
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy.ext.asyncio import AsyncSession

from .. import APP_NAME
from ..db.models import GROUP_LABEL, TX_TYPE_LABEL, TxType
from ..money import ZERO, fmt_money
from ..timeutil import fmt_date, fmt_dt, now
from . import advances, analytics, brand, charts, debts, ledger, objects, transactions
from .analytics import Period

CHART_KINDS = [
    ("summary", "Сводка"),
    ("daily", "Расходы по дням"),
    ("weekly", "Расходы по неделям"),
    ("monthly", "Расходы по месяцам"),
    ("categories", "Расходы по категориям"),
    ("partners", "Топ-10 партнёров"),
    ("flow", "Приходы и расходы"),
    ("balance", "Динамика остатка"),
]
CHART_LABEL = dict(CHART_KINDS)


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


async def _category_rows(session: AsyncSession, p: Period) -> list[tuple[str, dict[str, Decimal]]]:
    rows = []
    for g, name, t, _cnt in await analytics.by_category(session, p.start, p.end):
        rows.append((GROUP_LABEL[g] if g != "other" else name, t))
    # объединяем группы зарплата/партнёры/сборщики (у них по одной категории)
    merged: dict[str, dict[str, Decimal]] = {}
    for n, t in rows:
        for c, v in t.items():
            merged.setdefault(n, {}).setdefault(c, ZERO)
            merged[n][c] += v
    return list(merged.items())


async def chart_png(session: AsyncSession, kind: str, p: Period) -> bytes:
    if kind == "summary":
        summary = await ledger.period_summary(session, p.start, p.end)
        daily = await analytics.daily(session, p.start, p.end)
        return charts.summary_card(
            APP_NAME,
            p.title,
            await analytics.totals(session, p.start, p.end),
            {c: cd.closing for c, cd in summary.items()},
            await _category_rows(session, p),
            {d: daily.get(d, {}) for d in _days(p.start, p.end)},
        )
    if kind == "daily":
        data = await analytics.daily(session, p.start, p.end)
        full = {d.strftime("%d.%m"): data.get(d, {}) for d in _days(p.start, p.end)}
        return charts.bars_by_key(full, "Расходы по дням")
    if kind == "weekly":
        return charts.bars_by_key(analytics.bucket(await analytics.daily(session, p.start, p.end), "week"),
                                  "Расходы по неделям (начало недели)")
    if kind == "monthly":
        return charts.bars_by_key(analytics.bucket(await analytics.daily(session, p.start, p.end), "month"),
                                  "Расходы по месяцам")
    if kind == "categories":
        return charts.hbars(await _category_rows(session, p), "Расходы по категориям")
    if kind == "partners":
        rows = await analytics.by_person(session, "partner", p.start, p.end)
        usd_top = sorted(rows, key=lambda r: -r[1].get("USD", ZERO))[:10]
        uzs_top = sorted(rows, key=lambda r: -r[1].get("UZS", ZERO))[:10]
        merged = {n: t for n, t, _ in usd_top + uzs_top}
        # в каждой валютной панели — свои топ-10
        data = [(n, {c: v for c, v in t.items() if (c == "USD" and n in {r[0] for r in usd_top})
                     or (c == "UZS" and n in {r[0] for r in uzs_top})}) for n, t in merged.items()]
        return charts.hbars(data, "Топ-10 партнёров по выплатам")
    if kind == "flow":
        inc = await analytics.daily(session, p.start, p.end, TxType.INCOME)
        exp = await analytics.daily(session, p.start, p.end, TxType.EXPENSE)
        days = _days(p.start, p.end)
        series = {
            cur: {
                "Приход": [(d, inc.get(d, {}).get(cur, ZERO)) for d in days],
                "Расход": [(d, exp.get(d, {}).get(cur, ZERO)) for d in days],
            }
            for cur in ("USD", "UZS")
        }
        return charts.lines(series, "Динамика приходов и расходов")
    if kind == "balance":
        s = await ledger.balance_series(session, p.start, p.end)
        return charts.lines({cur: {"Остаток": pts} for cur, pts in s.items()}, "Динамика остатка денежных средств",
                            end_labels=True)
    raise ValueError(kind)


# ----------------------------------------------------------------- Excel

# Цвета дизайн-системы (assets/brand/tokens.json): шапка — surface-sunken, линейки — rule, итог — двойная черта
HEADER_FILL = PatternFill("solid", fgColor="E8ECE6")
HEADER_FONT = Font(bold=True, color="142019")
TOTAL_FONT = Font(bold=True, color="142019")
TOTAL_FILL = PatternFill("solid", fgColor="E8ECE6")
TOTAL_BORDER = Border(top=Side(style="double", color="7F8D84"))
THIN = Side(style="thin", color="CBD4CC")
STRONG = Side(style="medium", color="7F8D84")
MONEY_FMT = '#,##0.00;[Red]-#,##0.00'  # минус — «красными чернилами»
INT_FMT = "0"


def _sheet(wb: Workbook, title: str, headers: list[str], widths: list[int] | None = None,
           caption: str = "") -> Worksheet:
    ws = wb.create_sheet(title)
    row = 1
    if caption:
        ws.cell(row=1, column=1, value=caption).font = Font(bold=True, size=14, color="0E5C45")
        row = 3
    for i, h in enumerate(headers, 1):
        c = ws.cell(row=row, column=i, value=h)
        c.fill, c.font = HEADER_FILL, HEADER_FONT
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = Border(bottom=STRONG)
        ws.column_dimensions[get_column_letter(i)].width = (widths[i - 1] if widths else max(12, len(h) + 2))
    ws.row_dimensions[row].height = 30
    ws.freeze_panes = ws.cell(row=row + 1, column=1)
    ws.sheet_properties.tabColor = "0E5C45"
    return ws


def _header_row(ws: Worksheet) -> int:
    return 3 if ws.cell(row=1, column=1).value and ws.cell(row=3, column=1).value else 1


def _finish(ws: Worksheet, money_cols: list[int], total_label_col: int = 1, totals: bool = True) -> None:
    h = _header_row(ws)
    last = ws.max_row
    ncols = ws.max_column
    for r in range(h + 1, last + 1):
        for c in money_cols:
            ws.cell(row=r, column=c).number_format = MONEY_FMT
    if last > h:
        ws.auto_filter.ref = f"A{h}:{get_column_letter(ncols)}{last}"
    if totals and last > h:
        t = last + 1
        ws.cell(row=t, column=total_label_col, value="ИТОГО (с учётом фильтра)")
        for c in money_cols:
            col = get_column_letter(c)
            cell = ws.cell(row=t, column=c, value=f"=SUBTOTAL(9,{col}{h + 1}:{col}{last})")
            cell.number_format = MONEY_FMT
        for c in range(1, ncols + 1):
            ws.cell(row=t, column=c).font = TOTAL_FONT
            ws.cell(row=t, column=c).fill = TOTAL_FILL
            ws.cell(row=t, column=c).border = TOTAL_BORDER


def _n(v: Decimal | None) -> Decimal | None:
    return v if v else None


async def excel_report(session: AsyncSession, p: Period) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    cap = f"{APP_NAME} — {p.title}"

    # 1. Все операции
    ws = _sheet(
        wb, "Все операции",
        ["№", "Дата", "Тип", "Категория", "Группа", "Получатель / плательщик", "Объект", "Примечание",
         "USD +", "USD −", "UZS +", "UZS −", "Счёт", "Курс", "Задним числом", "Автор", "Создано", "Версия"],
        [7, 11, 10, 22, 14, 24, 18, 26, 12, 12, 15, 15, 26, 10, 10, 16, 16, 8], cap,
    )
    txs = await transactions.list_transactions(session, p.start, p.end)
    for tx in sorted(txs, key=lambda t: (t.op_date, t.id)):
        ws.append([
            tx.id, tx.op_date, TX_TYPE_LABEL.get(tx.type, tx.type), tx.category.name if tx.category else "",
            GROUP_LABEL.get(tx.category.group, "") if tx.category else "", tx.counterparty, tx.object, tx.note,
            _n(tx.total("USD", "in")), _n(tx.total("USD", "out")), _n(tx.total("UZS", "in")),
            _n(tx.total("UZS", "out")),
            ", ".join(sorted({i.account.name for i in tx.items})), tx.exchange_rate,
            "да" if tx.is_backdated else "", tx.author.display if tx.author else "",
            fmt_dt(tx.created_at) if tx.created_at else "", tx.version,
        ])
        ws.cell(row=ws.max_row, column=2).number_format = "DD.MM.YYYY"
    _finish(ws, [9, 10, 11, 12], total_label_col=6)

    # 2. Ежедневный отчёт
    ws = _sheet(
        wb, "Ежедневный отчёт",
        ["Дата", "USD нач.", "USD приход", "USD расход", "USD переводы/корр.", "USD кон.",
         "UZS нач.", "UZS приход", "UZS расход", "UZS переводы/корр.", "UZS кон.", "Операций"],
        [11, 13, 13, 13, 14, 13, 16, 16, 16, 16, 16, 10], cap,
    )
    series = await ledger.balance_series(session, p.start, p.end)
    opening = await ledger.period_summary(session, p.start, p.start)
    inc = await analytics.daily(session, p.start, p.end, TxType.INCOME)
    exp = await analytics.daily(session, p.start, p.end, TxType.EXPENSE)
    counts: dict[date, int] = {}
    for tx in txs:
        counts[tx.op_date] = counts.get(tx.op_date, 0) + 1
    prev = {c: (opening[c].opening if c in opening else ZERO) for c in ("USD", "UZS")}
    for idx, d in enumerate(_days(p.start, p.end)):
        row: list = [d]
        for cur in ("USD", "UZS"):
            close = series[cur][idx][1]
            i_ = inc.get(d, {}).get(cur, ZERO)
            e_ = exp.get(d, {}).get(cur, ZERO)
            other = close - prev[cur] - i_ + e_
            row += [prev[cur], i_, e_, other, close]
            prev[cur] = close
        row.append(counts.get(d, 0))
        ws.append(row)
        ws.cell(row=ws.max_row, column=1).number_format = "DD.MM.YYYY"
    _finish(ws, [2, 3, 4, 5, 6, 7, 8, 9, 10, 11], totals=False)
    # итоги только по приходу/расходу (остатки суммировать нельзя)
    h, last = _header_row(ws), ws.max_row
    t = last + 1
    ws.cell(row=t, column=1, value="ИТОГО")
    for c in (3, 4, 8, 9, 12):
        col = get_column_letter(c)
        ws.cell(row=t, column=c, value=f"=SUBTOTAL(9,{col}{h + 1}:{col}{last})").number_format = (
            MONEY_FMT if c != 12 else INT_FMT)
    for c in range(1, 13):
        ws.cell(row=t, column=c).font, ws.cell(row=t, column=c).fill = TOTAL_FONT, TOTAL_FILL
        ws.cell(row=t, column=c).border = TOTAL_BORDER

    # 3. Расходы по категориям
    ws = _sheet(wb, "Расходы по категориям",
                ["Группа", "Категория", "Операций", "USD", "Доля USD", "UZS", "Доля UZS"],
                [16, 26, 10, 14, 10, 18, 10], cap)
    cats = await analytics.by_category(session, p.start, p.end)
    tot = await analytics.totals(session, p.start, p.end)
    for g, name, tt, cnt in cats:
        usd, uzs = tt.get("USD", ZERO), tt.get("UZS", ZERO)
        ws.append([GROUP_LABEL.get(g, g), name, cnt, _n(usd),
                   float(usd / tot["USD"]) if tot.get("USD") and usd else None, _n(uzs),
                   float(uzs / tot["UZS"]) if tot.get("UZS") and uzs else None])
        for c in (5, 7):
            ws.cell(row=ws.max_row, column=c).number_format = "0.0%"
    _finish(ws, [4, 6], total_label_col=2)

    # 4-6. Партнёры, сотрудники, сборщики
    for kind, title in (("partner", "Партнёры"), ("employee", "Сотрудники"), ("assembler", "Сборщики")):
        ws = _sheet(wb, title, ["Имя", "Операций", "USD", "UZS"], [30, 10, 15, 18], cap)
        for name, tt, cnt in await analytics.by_person(session, kind, p.start, p.end):
            ws.append([name, cnt, _n(tt.get("USD", ZERO)), _n(tt.get("UZS", ZERO))])
        _finish(ws, [3, 4])
        if kind == "partner":
            rows = await debts.summary(session)
            if rows:
                r0 = ws.max_row + 3
                ws.cell(row=r0, column=1, value="Задолженности партнёрам (на текущую дату)").font = Font(bold=True)
                for i, h in enumerate(["Партнёр", "Валюта", "Начислено", "Оплачено", "Остаток долга"], 1):
                    c = ws.cell(row=r0 + 1, column=i, value=h)
                    c.fill, c.font = HEADER_FILL, HEADER_FONT
                for j, r in enumerate(rows, 2):
                    vals = [r.partner.name, r.currency, r.accrued, r.paid, r.remaining]
                    for i, v in enumerate(vals, 1):
                        cell = ws.cell(row=r0 + j, column=i, value=v)
                        if i >= 3:
                            cell.number_format = MONEY_FMT
                ws.column_dimensions["E"].width = 16

    # 7. Остатки
    ws = _sheet(wb, "Остатки",
                ["Счёт", "Валюта", "Остаток на начало", "Приход", "Расход", "Переводы +", "Переводы −",
                 "Корректировки", "Остаток на конец", "Факт на конец", "Расхождение"],
                [24, 8, 16, 14, 14, 14, 14, 14, 16, 14, 14], cap)
    summary = await ledger.period_summary(session, p.start, p.end)
    for cur, cd in summary.items():
        for r in cd.accounts:
            ws.append([r.account_name, cur, r.opening, r.income, r.expense, r.transfer_in, r.transfer_out,
                       r.adjustment, r.closing, r.closing_actual, r.discrepancy])
    _finish(ws, list(range(3, 12)), totals=False)
    ws.append([])
    for cur, cd in summary.items():
        ws.append([f"ИТОГО {cur}", cur, cd.opening, cd.income, cd.expense, cd.transfer_in, cd.transfer_out,
                   cd.adjustment, cd.closing])
        for c in range(1, 10):
            cell = ws.cell(row=ws.max_row, column=c)
            cell.font, cell.fill, cell.border = TOTAL_FONT, TOTAL_FILL, TOTAL_BORDER
            if c >= 3:
                cell.number_format = MONEY_FMT

    # 8. Аналитика: по месяцам и по группам
    ws = _sheet(wb, "Аналитика", ["Месяц", "Расход USD", "Расход UZS", "Приход USD", "Приход UZS"],
                [12, 15, 18, 15, 18], cap)
    m_exp = analytics.bucket(exp, "month")
    m_inc = analytics.bucket(inc, "month")
    for m in sorted(set(m_exp) | set(m_inc)):
        ws.append([m, _n(m_exp.get(m, {}).get("USD", ZERO)), _n(m_exp.get(m, {}).get("UZS", ZERO)),
                   _n(m_inc.get(m, {}).get("USD", ZERO)), _n(m_inc.get(m, {}).get("UZS", ZERO))])
    _finish(ws, [2, 3, 4, 5])
    r0 = ws.max_row + 3
    ws.cell(row=r0, column=1, value="Структура расходов по группам").font = Font(bold=True)
    for i, h in enumerate(["Группа", "USD", "Доля USD", "UZS", "Доля UZS"], 1):
        c = ws.cell(row=r0 + 1, column=i, value=h)
        c.fill, c.font = HEADER_FILL, HEADER_FONT
    groups = await analytics.by_group(session, p.start, p.end)
    for j, (g, tt) in enumerate(groups.items(), 2):
        usd, uzs = tt.get("USD", ZERO), tt.get("UZS", ZERO)
        vals = [GROUP_LABEL[g], _n(usd), float(usd / tot["USD"]) if tot.get("USD") and usd else None, _n(uzs),
                float(uzs / tot["UZS"]) if tot.get("UZS") and uzs else None]
        for i, v in enumerate(vals, 1):
            cell = ws.cell(row=r0 + j, column=i, value=v)
            cell.number_format = MONEY_FMT if i in (2, 4) else ("0.0%" if i in (3, 5) else "General")
    rate = await ledger.current_rate(session)
    if rate:
        ws.cell(row=r0 + len(groups) + 4, column=1,
                value=f"Курс для справки: 1 USD = {rate.rate} UZS (от {fmt_date(rate.effective_date)}). "
                      "Суммы в разных валютах не объединяются.")

    # 9. Объекты: получено, расходы, маржа за период; договор и долг клиента на сегодня
    ws = _sheet(wb, "Объекты",
                ["Объект", "Клиент", "Получено USD", "Расходы USD", "Маржа USD", "Получено UZS", "Расходы UZS",
                 "Маржа UZS", "Договор USD", "Договор UZS", "Клиент должен USD", "Клиент должен UZS", "Срок оплаты",
                 "Статус"],
                [24, 18, 13, 13, 13, 16, 16, 16, 13, 16, 15, 17, 12, 10], cap)
    period_rows = {f.obj.id: f for f in await objects.figures(session, start=p.start, end=p.end, status=None)}
    for f in await objects.figures(session, status=None):
        fp = period_rows.get(f.obj.id)
        if not fp or not fp.ops:
            if not (f.has_debt and f.obj.status == "active"):
                continue
            fp = objects.ObjectFigures(f.obj)
        o = f.obj
        ws.append([o.name, o.client_name, _n(fp.income.get("USD", ZERO)), _n(fp.expense.get("USD", ZERO)),
                   _n(fp.margin("USD")), _n(fp.income.get("UZS", ZERO)), _n(fp.expense.get("UZS", ZERO)),
                   _n(fp.margin("UZS")), o.contract_usd, o.contract_uzs, f.client_debt("USD"), f.client_debt("UZS"),
                   o.due_date, "активен" if o.status == "active" else "закрыт"])
        ws.cell(row=ws.max_row, column=13).number_format = "DD.MM.YYYY"
    _finish(ws, [3, 4, 5, 6, 7, 8, 9, 10, 11, 12])

    # 10. Подотчёт: деньги на руках на сегодня
    ws = _sheet(wb, "Подотчёт", ["Кто", "На руках USD", "На руках UZS"], [30, 15, 18], cap + " · на сегодня")
    for hl in await advances.holders(session, only_with_money=True):
        ws.append([hl.name, _n(hl.balance.get("USD", ZERO)), _n(hl.balance.get("UZS", ZERO))])
    _finish(ws, [2, 3])

    for sheet in wb.worksheets:
        sheet.sheet_view.zoomScale = 110
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToWidth = 1
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------- PDF


async def pdf_report(session: AsyncSession, p: Period) -> bytes:
    """PDF-отчёт в стиле дизайн-системы: шапка со знаком, линейки вместо сетки, суммы моноширинным
    справа, итоги под двойной чертой."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    F = brand.reportlab_fonts()
    C = {k: colors.HexColor(v) for k, v in {
        "ink": brand.INK, "muted": brand.MUTED, "rule": brand.RULE, "strong": brand.RULE_STRONG,
        "sunken": brand.SUNKEN, "brand": brand.BRAND, "debit": brand.DEBIT, "credit": brand.CREDIT}.items()}
    h1 = ParagraphStyle("h1", fontName=F["head"], fontSize=22, leading=26, textColor=C["ink"], spaceAfter=2)
    h2 = ParagraphStyle("h2", fontName=F["head-semi"], fontSize=13.5, leading=17, textColor=C["ink"],
                        spaceBefore=12, spaceAfter=5, keepWithNext=1)
    body = ParagraphStyle("b", fontName=F["body"], fontSize=8.6, leading=11.5, textColor=C["ink"])
    small = ParagraphStyle("s", fontName=F["body"], fontSize=8.5, leading=11, textColor=C["muted"])
    W = A4[0] - 30 * mm

    def table(data: list[list], widths: list[float], money_from: int = 1, total: bool = False,
              mono_size: float = 8.2) -> Table:
        t = Table(data, colWidths=[w * W / sum(widths) for w in widths], repeatRows=1)
        st = [
            ("FONT", (0, 0), (-1, -1), F["body"], 8.4),
            ("FONT", (money_from, 1), (-1, -1), F["mono"], mono_size),
            ("FONT", (0, 0), (-1, 0), F["body-bold"], 7.2),
            ("TEXTCOLOR", (0, 0), (-1, -1), C["ink"]),
            ("TEXTCOLOR", (0, 0), (-1, 0), C["muted"]),
            ("BACKGROUND", (0, 0), (-1, 0), C["sunken"]),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, C["strong"]),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, C["rule"]),
            ("ALIGN", (money_from, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 3.2), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.6),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]
        if total:  # строка итога: фон и двойная черта сверху
            st += [("BACKGROUND", (0, -1), (-1, -1), C["sunken"]),
                   ("LINEABOVE", (0, -1), (-1, -1), 0.6, C["strong"], None, None, None, 2, 1.4),
                   ("FONT", (0, -1), (money_from - 1, -1), F["body-bold"], 8.4),
                   ("FONT", (money_from, -1), (-1, -1), F["mono-med"], mono_size)]
        t.setStyle(TableStyle(st))
        return t

    def head(row: list[str]) -> list[str]:
        return [x.upper() for x in row]

    def m(v: Decimal | None, cur: str) -> str:
        return fmt_money(v, cur) if v else "—"

    story: list = [
        Paragraph("Финансовый отчёт", h1),
        Paragraph(f"{p.title} · сформирован {fmt_dt(now())}", small),
        Spacer(1, 4),
    ]
    summary = await ledger.period_summary(session, p.start, p.end)
    story.append(Paragraph("Движение денежных средств", h2))
    data = [head(["Валюта", "Нач. остаток", "Приход", "Расход", "Переводы ±", "Корректировки", "Кон. остаток"])]
    for cur, cd in summary.items():
        data.append([cur, fmt_money(cd.opening, cur), fmt_money(cd.income, cur), fmt_money(cd.expense, cur),
                     fmt_money(cd.transfer_in - cd.transfer_out, cur), fmt_money(cd.adjustment, cur),
                     fmt_money(cd.closing, cur)])
    t = table(data, [12, 26, 26, 26, 24, 27, 27], mono_size=7.3)
    for i, (cur, cd) in enumerate(summary.items(), 1):
        t.setStyle(TableStyle([("TEXTCOLOR", (2, i), (2, i), C["credit"]), ("TEXTCOLOR", (3, i), (3, i), C["debit"]),
                               ("FONT", (6, i), (6, i), F["mono-med"], 7.3),
                               ("TEXTCOLOR", (0, i), (0, i), colors.HexColor(brand.CURRENCY_COLOR[cur])),
                               ("FONT", (0, i), (0, i), F["body-bold"], 8.4)]))
    story.append(t)

    story.append(Paragraph("Остатки по счетам", h2))
    data = [head(["Счёт", "Нач. остаток", "Приход", "Расход", "Кон. остаток", "Факт", "Расхождение"])]
    for cur, cd in summary.items():
        for r in cd.accounts:
            data.append([r.account_name, fmt_money(r.opening, cur), fmt_money(r.income, cur),
                         fmt_money(r.expense, cur), fmt_money(r.closing, cur),
                         m(r.closing_actual, cur), m(r.discrepancy, cur)])
    story.append(table(data, [30, 26, 26, 26, 26, 22, 22], mono_size=7.3))

    story.append(Paragraph("Расходы по категориям", h2))
    tot = await analytics.totals(session, p.start, p.end)
    data = [head(["Категория", "Операций", "USD", "Доля", "UZS", "Доля"])]
    for g, name, tt, cnt in await analytics.by_category(session, p.start, p.end):
        label = GROUP_LABEL.get(g, g) if g != "other" else f"Прочие: {name}"
        data.append([label, str(cnt), m(tt.get("USD"), "USD"), analytics.share(tt.get("USD", ZERO), tot.get("USD", ZERO)),
                     m(tt.get("UZS"), "UZS"), analytics.share(tt.get("UZS", ZERO), tot.get("UZS", ZERO))])
    data.append(["Итого", "", m(tot.get("USD"), "USD"), "", m(tot.get("UZS"), "UZS"), ""])
    story.append(table(data, [55, 16, 28, 14, 34, 14], total=True))

    for kind, title in (("partner", "Выплаты партнёрам"), ("employee", "Выплаты сотрудникам"),
                        ("assembler", "Выплаты сборщикам")):
        rows = await analytics.by_person(session, kind, p.start, p.end)
        story.append(Paragraph(title, h2))
        if not rows:
            story.append(Paragraph("Нет выплат за период.", small))
            continue
        data = [head(["Имя", "Операций", "USD", "UZS"])] + [
            [n, str(c), m(t.get("USD"), "USD"), m(t.get("UZS"), "UZS")] for n, t, c in rows
        ]
        sums = {cur: sum((t.get(cur, ZERO) for _, t, _ in rows), ZERO) for cur in ("USD", "UZS")}
        data.append(["Итого", str(sum(c for _, _, c in rows)), m(sums["USD"], "USD"), m(sums["UZS"], "UZS")])
        story.append(table(data, [70, 18, 36, 42], total=True))

    drows = await debts.summary(session)
    if drows:
        story.append(Paragraph("Задолженности партнёрам на текущую дату", h2))
        data = [head(["Партнёр", "Начислено", "Оплачено", "Остаток долга"])] + [
            [r.partner.name, fmt_money(r.accrued, r.currency), fmt_money(r.paid, r.currency),
             fmt_money(r.remaining, r.currency)] for r in drows
        ]
        story.append(table(data, [60, 35, 35, 40]))

    obj_rows = [f for f in await objects.figures(session, start=p.start, end=p.end, status=None) if f.ops]
    if obj_rows:
        story.append(Paragraph("Объекты: прибыль за период", h2))
        data = [head(["Объект", "Валюта", "Получено", "Расходы", "Маржа"])]
        colored = []
        for f in sorted(obj_rows, key=lambda x: (-x.margin("USD"), -x.margin("UZS"))):
            for i, cur in enumerate(f.currencies):
                margin = f.margin(cur)
                data.append([f.obj.name if i == 0 else "", cur, m(f.income.get(cur), cur),
                             m(-f.expense.get(cur, ZERO) or None, cur), fmt_money(margin, cur)])
                if margin:
                    colored.append(("TEXTCOLOR", (4, len(data) - 1), (4, len(data) - 1),
                                    C["debit"] if margin < 0 else C["credit"]))
        t = table(data, [54, 16, 36, 38, 38], money_from=2)
        t.setStyle(TableStyle([("FONT", (4, 1), (4, -1), F["mono-med"], 8.2), ("ALIGN", (1, 0), (1, -1), "LEFT"),
                               ("FONT", (1, 1), (1, -1), F["body"], 8.4), *colored]))
        story.append(t)

    debt_rows = await objects.client_debts(session)
    if debt_rows:
        story.append(Paragraph("Долги клиентов на текущую дату", h2))
        data = [head(["Объект", "Клиент", "Договор", "Клиент должен", "Срок оплаты"])]
        overdue_rows = []
        for f in debt_rows:
            for cur in ("USD", "UZS"):
                debt = f.client_debt(cur)
                if debt and debt > 0:
                    data.append([f.obj.name, f.obj.client_name, fmt_money(f.obj.contract(cur), cur),  # type: ignore[arg-type]
                                 fmt_money(debt, cur), fmt_date(f.obj.due_date) if f.obj.due_date else "—"])
                    if f.obj.due_date and f.obj.due_date <= now().date():
                        overdue_rows.append(("TEXTCOLOR", (3, len(data) - 1), (4, len(data) - 1), C["debit"]))
        t = table(data, [36, 32, 34, 34, 24], money_from=2)
        t.setStyle(TableStyle([("FONT", (4, 1), (4, -1), F["body"], 8.4), *overdue_rows]))
        story.append(t)
        if overdue_rows:
            story.append(Spacer(1, 3))
            story.append(Paragraph("Красным — срок оплаты прошёл.", small))


    holders = await advances.holders(session, only_with_money=True)
    if holders:
        story.append(Paragraph("Подотчёт: деньги на руках на текущую дату", h2))
        data = [head(["Кто", "USD", "UZS"])] + [
            [hl.name, m(hl.balance.get("USD"), "USD"), m(hl.balance.get("UZS"), "UZS")] for hl in holders]
        story.append(table(data, [70, 45, 50]))

    top = await analytics.top_payments(session, p.start, p.end, 10)
    if top:
        story.append(Paragraph("Крупнейшие платежи", h2))
        data = [head(["№", "Дата", "Получатель", "Сумма", "Объект / примечание"])]
        for tx in top:
            data.append([str(tx.id), fmt_date(tx.op_date), tx.counterparty or (tx.category.name if tx.category else ""),
                         " + ".join(fmt_money(i.amount, i.currency) for i in tx.items),
                         Paragraph(" · ".join(x for x in (tx.object, tx.note) if x), body)])
        t = table(data, [12, 20, 40, 45, 53], money_from=3)
        t.setStyle(TableStyle([("ALIGN", (4, 0), (4, -1), "LEFT"), ("FONT", (4, 0), (4, 0), F["body-bold"], 7.2)]))
        story.append(t)

    story.append(PageBreak())
    story.append(Paragraph("Графики", h2))
    for kind in ("summary", "flow", "balance", "partners"):
        png = await chart_png(session, kind, p)
        img = Image(io.BytesIO(png))
        ratio = img.imageHeight / img.imageWidth
        img.drawWidth, img.drawHeight = W, min(W * ratio, 230 * mm)
        if W * ratio > 230 * mm:
            img.drawWidth = 230 * mm / ratio
        story.append(img)
        story.append(Spacer(1, 8))

    txs = await transactions.list_transactions(session, p.start, p.end)
    story.append(PageBreak())
    story.append(Paragraph(f"Все операции ({len(txs)})", h2))
    data = [head(["№", "Дата", "Тип", "Категория / получатель", "USD", "UZS", "Объект / примечание"])]
    colors_rows = []
    for row_i, tx in enumerate(sorted(txs, key=lambda t: (t.op_date, t.id)), 1):
        sign = "−" if tx.type == TxType.EXPENSE else ("+" if tx.type == TxType.INCOME else "⇄ ")
        usd = tx.total("USD") if tx.type != TxType.TRANSFER else tx.total("USD", "out") - tx.total("USD", "in")
        uzs = tx.total("UZS") if tx.type != TxType.TRANSFER else tx.total("UZS", "out") - tx.total("UZS", "in")
        who = " / ".join(x for x in ((tx.category.name if tx.category else "Перевод"), tx.counterparty) if x)
        data.append([str(tx.id), tx.op_date.strftime("%d.%m.%y"), TX_TYPE_LABEL.get(tx.type, ""),
                     Paragraph(who, body), f"{sign}{fmt_money(abs(usd), 'USD')}" if usd else "",
                     f"{sign}{fmt_money(abs(uzs), 'UZS')}" if uzs else "",
                     Paragraph(" · ".join(x for x in (tx.object, tx.note) if x), body)])
        if tx.type in (TxType.EXPENSE, TxType.INCOME):
            colors_rows.append(("TEXTCOLOR", (4, row_i), (5, row_i),
                                C["debit"] if tx.type == TxType.EXPENSE else C["credit"]))
    t = table(data, [11, 15, 15, 45, 24, 30, 38], money_from=4)
    t.setStyle(TableStyle([("ALIGN", (6, 0), (6, -1), "LEFT"), ("FONT", (6, 0), (6, 0), F["body-bold"], 7.2),
                           *colors_rows]))
    story.append(t)

    def page(canvas, doc):
        canvas.saveState()
        top = A4[1] - 11 * mm
        brand.draw_mark(canvas, 15 * mm - 12 * 0.36, top, 0.36)
        canvas.setFont(F["head-semi"], 13)
        canvas.setFillColor(C["ink"])
        canvas.drawString(15 * mm + 18, top - 13.5, "Nigget Finance")
        canvas.setFont(F["body"], 8)
        canvas.setFillColor(C["muted"])
        canvas.drawRightString(A4[0] - 15 * mm, top - 13, p.title)
        canvas.setStrokeColor(C["strong"])
        canvas.setLineWidth(0.5)
        for dy in (23, 25):  # двойная черта — мотив знака
            canvas.line(15 * mm, top - dy, A4[0] - 15 * mm, top - dy)
        canvas.setFont(F["body"], 7.5)
        canvas.drawString(15 * mm, 9 * mm, "Nigget Finance · финансовый отчёт")
        canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"стр. {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=24 * mm,
                            bottomMargin=16 * mm, title=f"{APP_NAME} — отчёт", author=APP_NAME)
    doc.build(story, onFirstPage=page, onLaterPages=page)
    return buf.getvalue()


def export_filename(prefix: str, p: Period, ext: str) -> str:
    return f"nigget_{prefix}_{p.start:%Y%m%d}-{p.end:%Y%m%d}.{ext}"


__all__ = ["chart_png", "excel_report", "pdf_report", "export_filename", "CHART_KINDS"]
