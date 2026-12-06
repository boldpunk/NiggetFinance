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


def ledger_block(rows: list[tuple[str, str]], total: tuple[str, str] | None = None, width: int = 31) -> str:
    """Блок «как в кассовой книге» для Telegram: моноширинный, суммы столбиком справа,
    итог под чертой и двойная черта — мотив знака дизайн-системы."""
    all_rows = rows + ([total] if total else [])
    amt_w = max((len(a) for _, a in all_rows), default=0)
    lab_w = max(6, min(width - amt_w - 1, max((len(lbl) for lbl, _ in all_rows), default=0)))

    def line(label: str, amount: str) -> str:
        if len(label) > lab_w:
            label = label[: lab_w - 1] + "…"
        return f"{label:<{lab_w}} {amount:>{amt_w}}"

    out = [line(*r) for r in rows]
    if total:
        out += ["─" * (lab_w + 1 + amt_w), line(*total), "═" * (lab_w + 1 + amt_w)]
    return "<pre>" + escape("\n".join(out)) + "</pre>"


def signed(value: Decimal, currency: str, sign: str) -> str:
    """Сумма движения со знаком: «−1 800 $», «+2 000 000 сум»; ноль — без знака."""
    if not value:
        return fmt_money(ZERO, currency)
    return f"{sign}{fmt_money(abs(value), currency)}"


def fmt_out(t: CurTotals, empty: str = "—") -> str:
    """Расходы по валютам со знаком минус: «−300 $ · −450 000 сум»."""
    parts = [signed(t[c], c, "−") for c in ("USD", "UZS") if t.get(c)]
    return " · ".join(parts) if parts else empty


def tx_line(tx: Transaction, with_date: bool = False) -> str:
    """Строка операции: «30.11 · #14 · Aluframe — −300 $, −450 000 сум · Селхоз»."""
    if tx.type == TxType.TRANSFER:
        out = next((i for i in tx.items if i.direction == "out"), None)
        inn = next((i for i in tx.items if i.direction == "in"), None)
        who = "Перевод"
        amounts = (f"{fmt_money(out.amount, out.currency)} {escape(out.account.name)} → "
                   f"{fmt_money(inn.amount, inn.currency)} {escape(inn.account.name)}") if out and inn else ""
    else:
        sign = "−" if tx.type == TxType.EXPENSE else "+"
        who = tx.counterparty or (tx.category.name if tx.category else "")
        amounts = ", ".join(f"{sign}{fmt_money(i.amount, i.currency)}" for i in tx.items)
    extra = " · ".join(x for x in (tx.object, tx.note) if x)
    d = f"{tx.op_date.strftime('%d.%m')} · " if with_date else ""
    text = f"{d}#{tx.id} · {escape(who)} — {amounts}" + (f" · {escape(extra)}" if extra else "")
    if tx.status == TxStatus.CANCELLED:
        return f"<s>{text}</s> — <i>отменена</i>"
    return text


async def daily_report_text(session: AsyncSession, day: date) -> str:
    return await period_report_text(session, day, day, daily=True)


async def period_report_text(session: AsyncSession, start: date, end: date, daily: bool = False, title: str = "") -> str:
    summary = await ledger.period_summary(session, start, end)
    cats = await by_category(session, start, end)
    emp = await by_person(session, "employee", start, end)
    par = await by_person(session, "partner", start, end)
    asm = await by_person(session, "assembler", start, end)
    counts = await op_count(session, start, end)
    top = await top_payments(session, start, end, 5)

    if daily:
        lines = [f"<b>Ежедневный отчёт · {fmt_date(start)}</b>"]
        begin, finish = "Начало дня", "Конец дня"
    else:
        lines = [f"<b>Отчёт за период · {escape(title or 'Период')}</b>", f"{fmt_date(start)} — {fmt_date(end)}"]
        begin, finish = "Начало периода", "Конец периода"

    for cur, cd in summary.items():
        rows = [(begin, fmt_money(cd.opening, cur)), ("Приход", signed(cd.income, cur, "+")),
                ("Расход", signed(cd.expense, cur, "−"))]
        if cd.transfer_in or cd.transfer_out:
            rows.append(("Переводы", signed(cd.transfer_in - cd.transfer_out, cur,
                                            "+" if cd.transfer_in >= cd.transfer_out else "−")))
        if cd.adjustment:
            rows.append(("Корректировка", signed(cd.adjustment, cur, "+" if cd.adjustment > 0 else "−")))
        lines += ["", f"<b>{cur}</b>", ledger_block(rows, (finish, fmt_money(cd.closing, cur)))]

    lines += ["", "<b>Расходы по категориям</b>"]
    for g, name, t, cnt in cats:
        label = GROUP_LABEL.get(g, g) if g != "other" else f"Прочие: {name}"
        lines.append(f"{escape(label)} — {fmt_out(t)} ({cnt})")
    if not cats:
        lines.append("<i>Расходов нет</i>")

    for title_, rows_ in (("Сотрудникам", emp), ("Партнёрам", par), ("Сборщикам", asm)):
        if not rows_:
            continue
        lines += ["", f"<b>Выплаты {title_.lower()}</b>"]
        lines += [f"{escape(name)} — {fmt_out(t)}" + (f" ({cnt})" if cnt > 1 else "") for name, t, cnt in rows_[:15]]
        if len(rows_) > 15:
            lines.append(f"<i>и ещё {len(rows_) - 15}</i>")

    if top:
        lines += ["", "<b>Крупнейшие платежи</b>"] + [tx_line(tx, with_date=not daily) for tx in top]

    disc = []
    for cur, cd in summary.items():
        for row in cd.accounts:
            if row.closing_actual is not None:
                diff = row.closing_actual - row.closing
                if diff == 0:
                    disc.append(f"✅ {escape(row.account_name)}: факт совпал с расчётом")
                else:
                    disc.append(f"⚠️ {escape(row.account_name)}: факт {fmt_money(row.closing_actual, cur)}, "
                                f"расчёт {fmt_money(row.closing, cur)}, расхождение "
                                f"<b>{signed(diff, cur, '+' if diff > 0 else '−')}</b>")
    lines += ["", "<b>Сверка с фактом</b>"] + (disc or ["<i>Фактический остаток не вводился</i>"])
    total_ops = sum(counts.values())
    lines += ["", f"<i>Операций: {total_ops} — расходов {counts.get('expense', 0)}, приходов {counts.get('income', 0)}, "
                  f"переводов {counts.get('transfer', 0)}</i>"]
    return "\n".join(lines)


async def balances_text(session: AsyncSession, day: date) -> str:
    summary = await ledger.period_summary(session, day, day)
    rate = await ledger.current_rate(session)
    lines = [f"<b>Остаток кассы · {fmt_date(day)}</b>"]
    totals_: dict[str, Decimal] = {}
    warns: list[str] = []
    for cur, cd in summary.items():
        rows = []
        for row in cd.accounts:
            if row.kind == "advance":
                if row.closing == 0:
                    continue
                name = row.account_name.replace("Подотчёт · ", "").rsplit(" (", 1)[0]
                rows.append((f"На руках: {name}", fmt_money(row.closing, cur)))
                if row.closing < 0:
                    warns.append(f"⚠️ Перерасход подотчёта: {escape(name)}, {fmt_money(row.closing, cur)}")
            else:
                rows.append((row.account_name, fmt_money(row.closing, cur)))
                if row.closing < 0:
                    warns.append(f"⚠️ «{escape(row.account_name)}» в минусе: {fmt_money(row.closing, cur)}")
        lines += ["", f"<b>{cur}</b>", ledger_block(rows, ("Итого", fmt_money(cd.closing, cur)))]
        totals_[cur] = cd.closing
    if warns:
        lines += [""] + warns
    lines.append("")
    if rate:
        usd = totals_.get("USD", ZERO)
        uzs = totals_.get("UZS", ZERO)
        lines.append(f"Курс: 1 $ = {fmt_number(rate.rate)} сум, от {fmt_date(rate.effective_date)}")
        lines.append(f"Всего в пересчёте: ≈ {fmt_money(usd + uzs / rate.rate, 'USD')} · "
                     f"≈ {fmt_money(usd * rate.rate + uzs, 'UZS')}")
    else:
        lines.append("<i>Курс не задан — общий эквивалент не считается (Настройки → Курс валют).</i>")
    return "\n".join(lines)
