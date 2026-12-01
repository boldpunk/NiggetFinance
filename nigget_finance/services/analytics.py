"""Периоды, агрегаты и тексты отчётов."""
from __future__ import annotations

import calendar
from html import escape
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import APP_NAME
from ..db.models import (
    GROUP_LABEL,
    Assembler,
    Category,
    Employee,
    Partner,
    Transaction,
    TransactionItem,
    TxStatus,
    TxType,
)
from ..money import ZERO, fmt_money, fmt_number
from ..timeutil import fmt_date, today
from . import ledger

# ----------------------------------------------------------------- периоды

PERIODS = [
    ("today", "Сегодня"),
    ("yesterday", "Вчера"),
    ("last7", "Последние 7 дней"),
    ("week", "Текущая неделя"),
    ("prev_week", "Прошлая неделя"),
    ("month", "Текущий месяц"),
    ("prev_month", "Прошлый месяц"),
    ("quarter", "Квартал"),
    ("year", "Год"),
    ("custom", "Произвольный период"),
]
PERIOD_LABEL = dict(PERIODS)


@dataclass
class Period:
    start: date
    end: date
    label: str

    @property
    def title(self) -> str:
        if self.start == self.end:
            return f"{self.label} ({fmt_date(self.start)})"
        return f"{self.label} ({fmt_date(self.start)} — {fmt_date(self.end)})"

    def encode(self) -> str:
        return f"{self.start.isoformat()}_{self.end.isoformat()}"

    @classmethod
    def decode(cls, s: str) -> Period:
        a, b = s.split("_")
        return cls(date.fromisoformat(a), date.fromisoformat(b), "Период")


def period_for(code: str, ref: date | None = None) -> Period:
    t = ref or today()
    if code == "today":
        return Period(t, t, "Сегодня")
    if code == "yesterday":
        y = t - timedelta(days=1)
        return Period(y, y, "Вчера")
    if code == "last7":
        return Period(t - timedelta(days=6), t, "Последние 7 дней")
    if code == "week":
        s = t - timedelta(days=t.weekday())
        return Period(s, s + timedelta(days=6), "Текущая неделя")
    if code == "prev_week":
        s = t - timedelta(days=t.weekday() + 7)
        return Period(s, s + timedelta(days=6), "Прошлая неделя")
    if code == "month":
        return Period(t.replace(day=1), t.replace(day=calendar.monthrange(t.year, t.month)[1]), "Текущий месяц")
    if code == "prev_month":
        last = t.replace(day=1) - timedelta(days=1)
        return Period(last.replace(day=1), last, "Прошлый месяц")
    if code == "quarter":
        qs = (t.month - 1) // 3 * 3 + 1
        start = date(t.year, qs, 1)
        end_m = qs + 2
        return Period(start, date(t.year, end_m, calendar.monthrange(t.year, end_m)[1]), "Текущий квартал")
    if code == "year":
        return Period(date(t.year, 1, 1), date(t.year, 12, 31), f"{t.year} год")
    raise ValueError(code)


# ----------------------------------------------------------------- агрегаты

CurTotals = dict[str, Decimal]


def _add(d: dict, key, cur: str, amount: Decimal) -> None:
    d.setdefault(key, {}).setdefault(cur, ZERO)
    d[key][cur] += amount


def _base(start: date, end: date, type_: str = TxType.EXPENSE):
    direction = "out" if type_ == TxType.EXPENSE else "in"
    return (
        select()
        .select_from(Transaction)
        .join(TransactionItem, TransactionItem.transaction_id == Transaction.id)
        .where(
            Transaction.status == TxStatus.ACTIVE,
            Transaction.type == type_,
            TransactionItem.direction == direction,
            Transaction.op_date >= start,
            Transaction.op_date <= end,
        )
    )


async def totals(session: AsyncSession, start: date, end: date, type_: str = TxType.EXPENSE) -> CurTotals:
    stmt = _base(start, end, type_).add_columns(TransactionItem.currency, func.sum(TransactionItem.amount)).group_by(
        TransactionItem.currency
    )
    return {cur: Decimal(v) for cur, v in (await session.execute(stmt)).all()}


async def by_group(session: AsyncSession, start: date, end: date) -> dict[str, CurTotals]:
    stmt = (
        _base(start, end)
        .join(Category, Category.id == Transaction.category_id)
        .add_columns(Category.group, TransactionItem.currency, func.sum(TransactionItem.amount))
        .group_by(Category.group, TransactionItem.currency)
    )
    out: dict[str, CurTotals] = {}
    for g, cur, v in (await session.execute(stmt)).all():
        _add(out, g, cur, Decimal(v))
    order = ["salary", "partner", "assembler", "other"]
    return {g: out[g] for g in order if g in out}


async def by_category(session: AsyncSession, start: date, end: date, type_: str = TxType.EXPENSE) -> list[tuple[str, str, CurTotals, int]]:
    """[(группа, категория, суммы по валютам, кол-во операций)]"""
    stmt = (
        _base(start, end, type_)
        .join(Category, Category.id == Transaction.category_id)
        .add_columns(
            Category.group,
            Category.name,
            TransactionItem.currency,
            func.sum(TransactionItem.amount),
            func.count(func.distinct(Transaction.id)),
        )
        .group_by(Category.group, Category.name, Category.sort, TransactionItem.currency)
        .order_by(Category.sort)
    )
    rows: dict[tuple[str, str], tuple[CurTotals, int]] = {}
    for g, name, cur, v, cnt in (await session.execute(stmt)).all():
        t, c = rows.get((g, name), ({}, 0))
        t[cur] = Decimal(v)
        rows[(g, name)] = (t, max(c, cnt))
    return [(g, n, t, c) for (g, n), (t, c) in rows.items()]


PERSON = {"employee": (Employee, Transaction.employee_id), "assembler": (Assembler, Transaction.assembler_id),
          "partner": (Partner, Transaction.partner_id)}


async def by_person(session: AsyncSession, kind: str, start: date, end: date) -> list[tuple[str, CurTotals, int]]:
    """Выплаты по людям/партнёрам: [(имя, суммы по валютам, кол-во операций)], по убыванию."""
    model, fk = PERSON[kind]
    stmt = (
        _base(start, end)
        .join(model, model.id == fk)
        .add_columns(model.name, Transaction.id, TransactionItem.currency, TransactionItem.amount)
    )
    group = {"employee": "salary", "assembler": "assembler"}.get(kind)
    if group:
        stmt = stmt.join(Category, Category.id == Transaction.category_id).where(Category.group == group)
    agg: dict[str, CurTotals] = {}
    ids: dict[str, set[int]] = defaultdict(set)
    for name, tx_id, cur, amount in (await session.execute(stmt)).all():
        _add(agg, name, cur, Decimal(amount))
        ids[name].add(tx_id)
    rows = [(n, t, len(ids[n])) for n, t in agg.items()]
    rows.sort(key=lambda r: (-r[1].get("USD", ZERO), -r[1].get("UZS", ZERO)))
    return rows


async def by_person_monthly(session: AsyncSession, kind: str, start: date, end: date) -> dict[str, dict[str, CurTotals]]:
    """{имя: {ГГГГ-ММ: {валюта: сумма}}}"""
    model, fk = PERSON[kind]
    month = func.to_char(Transaction.op_date, "YYYY-MM")
    stmt = (
        _base(start, end)
        .join(model, model.id == fk)
        .add_columns(model.name, month, TransactionItem.currency, func.sum(TransactionItem.amount))
        .group_by(model.name, month, TransactionItem.currency)
    )
    out: dict[str, dict[str, CurTotals]] = defaultdict(dict)
    for name, m, cur, v in (await session.execute(stmt)).all():
        _add(out[name], m, cur, Decimal(v))
    return dict(out)


async def daily(session: AsyncSession, start: date, end: date, type_: str = TxType.EXPENSE) -> dict[date, CurTotals]:
    stmt = (
        _base(start, end, type_)
        .add_columns(Transaction.op_date, TransactionItem.currency, func.sum(TransactionItem.amount))
        .group_by(Transaction.op_date, TransactionItem.currency)
    )
    out: dict[date, CurTotals] = {}
    for d, cur, v in (await session.execute(stmt)).all():
        _add(out, d, cur, Decimal(v))
    return out


def bucket(data: dict[date, CurTotals], mode: str) -> dict[str, CurTotals]:
    """Группировка дневных сумм по неделям ('week') или месяцам ('month')."""
    out: dict[str, CurTotals] = {}
    for d, t in sorted(data.items()):
        if mode == "week":
            s = d - timedelta(days=d.weekday())
            key = s.strftime("%d.%m.%y")
        else:
            key = d.strftime("%Y-%m")
        for cur, v in t.items():
            _add(out, key, cur, v)
    return out


async def top_payments(session: AsyncSession, start: date, end: date, n: int = 5) -> list[Transaction]:
    txs = (
        await session.scalars(
            select(Transaction).where(
                Transaction.status == TxStatus.ACTIVE, Transaction.type == TxType.EXPENSE,
                Transaction.op_date >= start, Transaction.op_date <= end,
            )
        )
    ).unique().all()
    rate = await ledger.current_rate(session, end)
    r = rate.rate if rate else None

    def weight(tx: Transaction) -> Decimal:
        usd = tx.total("USD", "out")
        uzs = tx.total("UZS", "out")
        return usd + (uzs / r if r else uzs / Decimal(1_000_000_000))

    return sorted(txs, key=weight, reverse=True)[:n]


async def op_count(session: AsyncSession, start: date, end: date) -> dict[str, int]:
    stmt = (
        select(Transaction.type, func.count(Transaction.id))
        .where(Transaction.status == TxStatus.ACTIVE, Transaction.op_date >= start, Transaction.op_date <= end)
        .group_by(Transaction.type)
    )
    return dict((await session.execute(stmt)).all())


# ----------------------------------------------------------------- форматирование


def fmt_totals(t: CurTotals, empty: str = "0") -> str:
    parts = [fmt_money(t[c], c) for c in ("USD", "UZS") if t.get(c)]
    return " + ".join(parts) if parts else empty


def share(part: Decimal, whole: Decimal) -> str:
    if not whole:
        return "—"
    return f"{(part * 100 / whole).quantize(Decimal('0.1'))}%"


def tx_line(tx: Transaction, with_date: bool = False) -> str:
    sign = {"expense": "➖", "income": "➕", "transfer": "🔁"}.get(tx.type, "")
    amounts = []
    if tx.type == TxType.TRANSFER:
        out = next((i for i in tx.items if i.direction == "out"), None)
        inn = next((i for i in tx.items if i.direction == "in"), None)
        if out and inn:
            amounts.append(f"{fmt_money(out.amount, out.currency)} {escape(out.account.name)} → "
                           f"{fmt_money(inn.amount, inn.currency)} {escape(inn.account.name)}")
    else:
        amounts = [fmt_money(i.amount, i.currency) for i in tx.items]
    who = escape(tx.counterparty or (tx.category.name if tx.category else ""))
    extra = escape(" · ".join(x for x in (tx.object, tx.note) if x))
    cancelled = " ❌<i>отменена</i>" if tx.status == TxStatus.CANCELLED else ""
    d = f"{tx.op_date.strftime('%d.%m')} " if with_date else ""
    return f"{d}#{tx.id} {sign} {' + '.join(amounts)} — {who}{(' · ' + extra) if extra else ''}{cancelled}"


async def daily_report_text(session: AsyncSession, day: date) -> str:
    return await period_report_text(session, day, day, daily=True)


async def period_report_text(session: AsyncSession, start: date, end: date, daily: bool = False, title: str = "") -> str:
    summary = await ledger.period_summary(session, start, end)
    groups = await by_group(session, start, end)
    cats = await by_category(session, start, end)
    emp = await by_person(session, "employee", start, end)
    par = await by_person(session, "partner", start, end)
    asm = await by_person(session, "assembler", start, end)
    counts = await op_count(session, start, end)
    top = await top_payments(session, start, end, 5)

    lines: list[str] = []
    if daily:
        lines.append(f"<b>{APP_NAME} — Ежедневный финансовый отчёт</b>")
        lines.append(f"<b>Дата:</b> {fmt_date(start)}")
    else:
        lines.append(f"<b>{APP_NAME} — Финансовый отчёт</b>")
        lines.append(f"<b>Период:</b> {title or ''} {fmt_date(start)} — {fmt_date(end)}".replace("  ", " "))
    for cur, cd in summary.items():
        lines.append("")
        lines.append(f"<b>{cur}</b>")
        lines.append(f"Начальный остаток: {fmt_money(cd.opening, cur)}")
        lines.append(f"Приход: {fmt_money(cd.income, cur)}")
        lines.append(f"Расход: {fmt_money(cd.expense, cur)}")
        if cd.transfer_in or cd.transfer_out:
            lines.append(f"Переводы: +{fmt_number(cd.transfer_in)} / −{fmt_number(cd.transfer_out)}")
        if cd.adjustment:
            lines.append(f"Корректировки остатка: {fmt_money(cd.adjustment, cur)}")
        lines.append(f"<b>Конечный расчётный остаток: {fmt_money(cd.closing, cur)}</b>")

    lines.append("")
    lines.append("<b>Расходы по категориям</b>")
    if cats:
        for g, name, t, cnt in cats:
            label = GROUP_LABEL.get(g, g) if g != "other" else f"Прочие: {name}"
            lines.append(f"• {escape(label)}: {fmt_totals(t)} ({cnt})")
    else:
        lines.append("— нет расходов")

    def people(title_: str, rows) -> None:
        lines.append("")
        lines.append(f"<b>{title_}</b>")
        if not rows:
            lines.append("—")
        for name, t, cnt in rows[:15]:
            lines.append(f"• {escape(name)}: {fmt_totals(t)} ({cnt})")
        if len(rows) > 15:
            lines.append(f"… и ещё {len(rows) - 15}")

    people("Выплаты сотрудникам", emp)
    people("Выплаты партнёрам", par)
    people("Выплаты сборщикам", asm)
    lines.append("")
    lines.append(f"<b>Прочие расходы:</b> {fmt_totals(groups.get('other', {}))}")
    lines.append("")
    total_ops = sum(counts.values())
    lines.append(
        f"<b>Количество операций:</b> {total_ops} "
        f"(расходов {counts.get('expense', 0)}, приходов {counts.get('income', 0)}, переводов {counts.get('transfer', 0)})"
    )
    if top:
        lines.append("")
        lines.append("<b>Крупнейшие платежи</b>")
        for tx in top:
            lines.append("• " + tx_line(tx, with_date=not daily))

    # расхождение с фактическим остатком
    disc = []
    for cur, cd in summary.items():
        for row in cd.accounts:
            if row.closing_actual is not None:
                diff = row.closing_actual - row.closing
                mark = "✅" if diff == 0 else "⚠️"
                disc.append(f"{mark} {escape(row.account_name)}: факт {fmt_money(row.closing_actual, cur)}, "
                            f"расчёт {fmt_money(row.closing, cur)}, расхождение {fmt_money(diff, cur)}")
    lines.append("")
    lines.append("<b>Расхождение с фактическим остатком</b>")
    lines.extend(disc or ["— фактический остаток не вводился"])
    return "\n".join(lines)


async def balances_text(session: AsyncSession, day: date) -> str:
    summary = await ledger.period_summary(session, day, day)
    rate = await ledger.current_rate(session)
    lines = [f"<b>💰 Остаток кассы на {fmt_date(day)}</b>"]
    totals_: dict[str, Decimal] = {}
    for cur, cd in summary.items():
        lines.append("")
        lines.append(f"<b>{cur}</b>")
        cash_rows = [r for r in cd.accounts if r.kind != "advance"]
        adv_rows = [r for r in cd.accounts if r.kind == "advance" and r.closing != 0]
        for row in cash_rows:
            warn = " ⚠️" if row.closing < 0 else ""
            lines.append(f"• {escape(row.account_name)}: <b>{fmt_money(row.closing, cur)}</b>{warn}")
        if adv_rows:
            in_cash = sum((r.closing for r in cash_rows), ZERO)
            lines.append(f"В кассе и на счетах: <b>{fmt_money(in_cash, cur)}</b>")
            for row in adv_rows:
                name = row.account_name.replace("Подотчёт · ", "").rsplit(" (", 1)[0]
                warn = " ⚠️ перерасход" if row.closing < 0 else ""
                lines.append(f"💼 на руках у {escape(name)}: {fmt_money(row.closing, cur)}{warn}")
        lines.append(f"Итого {cur}: <b>{fmt_money(cd.closing, cur)}</b>")
        totals_[cur] = cd.closing
    if rate:
        usd = totals_.get("USD", ZERO)
        uzs = totals_.get("UZS", ZERO)
        eq_usd = usd + (uzs / rate.rate)
        eq_uzs = usd * rate.rate + uzs
        lines.append("")
        lines.append(f"Курс: 1 $ = {fmt_number(rate.rate)} сум (от {fmt_date(rate.effective_date)})")
        lines.append(f"Общий эквивалент: ≈ {fmt_money(eq_usd, 'USD')} / ≈ {fmt_money(eq_uzs, 'UZS')}")
    else:
        lines.append("")
        lines.append("<i>Курс не задан — общий эквивалент не рассчитывается (Настройки → Курс валют).</i>")
    return "\n".join(lines)
