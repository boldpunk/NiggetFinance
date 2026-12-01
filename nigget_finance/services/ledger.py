"""Расчёт остатков.

Остаток = Начальный остаток + Приходы − Расходы (по каждому счёту отдельно, валюты не смешиваются).

Начальный остаток дня D для счёта:
  * если на D касса открыта с ручным вводом остатка — введённое значение (факт);
  * иначе — расчётный остаток конца предыдущего дня, который считается от последнего
    ручного остатка («якоря») плюс все движения после него.

Поэтому операции задним числом автоматически пересчитывают все последующие остатки;
recalculate_from() дополнительно обновляет сохранённые в daily_balances значения.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Account, DailyBalance, ExchangeRate, Transaction, TransactionItem, TxStatus
from ..money import ZERO

_signed = case((TransactionItem.direction == "in", TransactionItem.amount), else_=-TransactionItem.amount)


@dataclass
class AccountDay:
    account_id: int
    account_name: str
    currency: str
    opening: Decimal = ZERO
    income: Decimal = ZERO
    expense: Decimal = ZERO
    opening_is_manual: bool = False
    closing_actual: Decimal | None = None
    adjustment: Decimal = ZERO  # корректировки ручным вводом остатка внутри периода
    transfer_in: Decimal = ZERO
    transfer_out: Decimal = ZERO
    kind: str = "cash"

    @property
    def closing(self) -> Decimal:
        return self.opening + self.income - self.expense + self.transfer_in - self.transfer_out + self.adjustment

    @property
    def discrepancy(self) -> Decimal | None:
        if self.closing_actual is None:
            return None
        return self.closing_actual - self.closing


@dataclass
class CurrencyDay:
    currency: str
    opening: Decimal = ZERO
    income: Decimal = ZERO
    expense: Decimal = ZERO
    adjustment: Decimal = ZERO
    transfer_in: Decimal = ZERO
    transfer_out: Decimal = ZERO
    accounts: list[AccountDay] = field(default_factory=list)

    @property
    def closing(self) -> Decimal:
        return self.opening + self.income - self.expense + self.transfer_in - self.transfer_out + self.adjustment


async def active_accounts(
    session: AsyncSession, include_inactive: bool = False, exclude_advance: bool = False
) -> list[Account]:
    stmt = select(Account).order_by(Account.sort, Account.id)
    if not include_inactive:
        stmt = stmt.where(Account.is_active.is_(True))
    if exclude_advance:
        stmt = stmt.where(Account.kind != "advance")
    return list((await session.scalars(stmt)).all())


async def cash_accounts(session: AsyncSession) -> list[Account]:
    """Счета компании, которые пересчитываются в кассе (без подотчёта сотрудников)."""
    return await active_accounts(session, exclude_advance=True)


async def _anchors(session: AsyncSession, day: date) -> dict[int, DailyBalance]:
    """Последний ручной остаток на дату <= day по каждому счёту."""
    sub = (
        select(DailyBalance.account_id, func.max(DailyBalance.day).label("d"))
        .where(DailyBalance.is_manual.is_(True), DailyBalance.day <= day)
        .group_by(DailyBalance.account_id)
        .subquery()
    )
    stmt = select(DailyBalance).join(
        sub, and_(DailyBalance.account_id == sub.c.account_id, DailyBalance.day == sub.c.d)
    )
    return {b.account_id: b for b in (await session.scalars(stmt)).all()}


async def _net_between(session: AsyncSession, start: date | None, end_exclusive: date) -> dict[int, Decimal]:
    stmt = (
        select(TransactionItem.account_id, func.coalesce(func.sum(_signed), 0))
        .join(Transaction)
        .where(Transaction.status == TxStatus.ACTIVE, Transaction.op_date < end_exclusive)
        .group_by(TransactionItem.account_id)
    )
    if start is not None:
        stmt = stmt.where(Transaction.op_date >= start)
    return {aid: Decimal(v) for aid, v in (await session.execute(stmt)).all()}


async def opening_balances(session: AsyncSession, day: date) -> dict[int, tuple[Decimal, bool]]:
    """Начальные остатки всех счетов на день: {account_id: (остаток, введён_вручную)}."""
    anchors = await _anchors(session, day)
    result: dict[int, tuple[Decimal, bool]] = {}
    accounts = await active_accounts(session, include_inactive=True)
    # счета без якоря — сумма всех движений до дня
    no_anchor_net = await _net_between(session, None, day)
    # счета с якорем — движения от дня якоря до day
    per_anchor: dict[date, dict[int, Decimal]] = {}
    for acc in accounts:
        a = anchors.get(acc.id)
        if a is None:
            result[acc.id] = (no_anchor_net.get(acc.id, ZERO), False)
        elif a.day == day:
            result[acc.id] = (a.opening_balance, True)
        else:
            if a.day not in per_anchor:
                per_anchor[a.day] = await _net_between(session, a.day, day)
            result[acc.id] = (a.opening_balance + per_anchor[a.day].get(acc.id, ZERO), False)
    return result


@dataclass
class Moves:
    income: Decimal = ZERO
    expense: Decimal = ZERO
    transfer_in: Decimal = ZERO
    transfer_out: Decimal = ZERO

    @property
    def net(self) -> Decimal:
        return self.income - self.expense + self.transfer_in - self.transfer_out


async def day_movements(session: AsyncSession, start: date, end: date) -> dict[int, Moves]:
    """Движения по счетам за период [start, end]. Переводы учитываются отдельно от приходов/расходов."""
    is_tr = Transaction.type == "transfer"
    is_in = TransactionItem.direction == "in"

    def s_(cond):
        return func.coalesce(func.sum(case((cond, TransactionItem.amount), else_=0)), 0)

    stmt = (
        select(
            TransactionItem.account_id,
            s_(and_(is_in, ~is_tr)),
            s_(and_(~is_in, ~is_tr)),
            s_(and_(is_in, is_tr)),
            s_(and_(~is_in, is_tr)),
        )
        .join(Transaction)
        .where(Transaction.status == TxStatus.ACTIVE, Transaction.op_date >= start, Transaction.op_date <= end)
        .group_by(TransactionItem.account_id)
    )
    return {
        aid: Moves(Decimal(a), Decimal(b), Decimal(c), Decimal(d))
        for aid, a, b, c, d in (await session.execute(stmt)).all()
    }


async def period_summary(session: AsyncSession, start: date, end: date) -> dict[str, CurrencyDay]:
    """Начальный остаток на start, приход/расход за период, конечный остаток на end — по счетам и валютам."""
    openings = await opening_balances(session, start)
    moves = await day_movements(session, start, end)
    # ручные остатки внутри периода (после start) меняют расчёт — учитываем их как корректировку
    anchors_in = (
        await session.scalars(
            select(DailyBalance).where(
                DailyBalance.is_manual.is_(True), DailyBalance.day > start, DailyBalance.day <= end
            )
        )
    ).all()
    actual = {}
    closing_rows = (
        await session.scalars(
            select(DailyBalance).where(DailyBalance.day == end, DailyBalance.closing_actual.is_not(None))
        )
    ).all()
    for r in closing_rows:
        actual[r.account_id] = r.closing_actual

    out: dict[str, CurrencyDay] = {}
    accounts = await active_accounts(session, include_inactive=True)
    for acc in accounts:
        opening, manual = openings.get(acc.id, (ZERO, False))
        mv = moves.get(acc.id, Moves())
        if not acc.is_active and opening == ZERO and mv.net == ZERO and mv.income == ZERO:
            continue
        row = AccountDay(
            acc.id, acc.name, acc.currency, opening, mv.income, mv.expense, manual, actual.get(acc.id),
            transfer_in=mv.transfer_in, transfer_out=mv.transfer_out, kind=acc.kind,
        )
        out.setdefault(acc.currency, CurrencyDay(acc.currency)).accounts.append(row)
    # корректировки ручным вводом остатка внутри периода
    if anchors_in:
        for a in anchors_in:
            expected = (await opening_balances_expected(session, a.day)).get(a.account_id, ZERO)
            diff = a.opening_balance - expected
            for cd in out.values():
                for row in cd.accounts:
                    if row.account_id == a.account_id:
                        row.adjustment += diff
    for cd in out.values():
        cd.opening = sum((r.opening for r in cd.accounts), ZERO)
        cd.income = sum((r.income for r in cd.accounts), ZERO)
        cd.expense = sum((r.expense for r in cd.accounts), ZERO)
        cd.adjustment = sum((r.adjustment for r in cd.accounts), ZERO)
        cd.transfer_in = sum((r.transfer_in for r in cd.accounts), ZERO)
        cd.transfer_out = sum((r.transfer_out for r in cd.accounts), ZERO)
    return dict(sorted(out.items(), key=lambda kv: 0 if kv[0] == "USD" else 1))


async def opening_balances_expected(session: AsyncSession, day: date) -> dict[int, Decimal]:
    """Расчётный остаток на начало дня без учёта ручного ввода в этот же день (перенос с прошлого дня)."""
    prev = day - timedelta(days=1)
    opening_prev = await opening_balances(session, prev)
    moves = await day_movements(session, prev, prev)
    out = {}
    for aid, (val, _) in opening_prev.items():
        out[aid] = val + moves.get(aid, Moves()).net
    return out


async def current_balances(session: AsyncSession, day: date) -> dict[int, Decimal]:
    """Расчётный остаток на конец дня по каждому счёту."""
    openings = await opening_balances(session, day)
    moves = await day_movements(session, day, day)
    return {aid: val + moves.get(aid, Moves()).net for aid, (val, _) in openings.items()}


async def latest_balances(session: AsyncSession, today: date) -> dict[int, Decimal]:
    """Остаток с учётом всех операций, включая будущие даты (если есть)."""
    max_day = await session.scalar(
        select(func.max(Transaction.op_date)).where(Transaction.status == TxStatus.ACTIVE)
    )
    day = max(today, max_day) if max_day else today
    return await current_balances(session, day)


async def balance_series(session: AsyncSession, start: date, end: date) -> dict[str, list[tuple[date, Decimal]]]:
    """Остаток на конец каждого дня по валютам (для графика динамики)."""
    accounts = await active_accounts(session, include_inactive=True)
    cur_of = {a.id: a.currency for a in accounts}
    openings = await opening_balances(session, start)
    bal = {aid: v for aid, (v, _) in openings.items()}

    nets_stmt = (
        select(Transaction.op_date, TransactionItem.account_id, func.sum(_signed))
        .join(Transaction)
        .where(Transaction.status == TxStatus.ACTIVE, Transaction.op_date >= start, Transaction.op_date <= end)
        .group_by(Transaction.op_date, TransactionItem.account_id)
    )
    nets: dict[date, dict[int, Decimal]] = defaultdict(dict)
    for d, aid, v in (await session.execute(nets_stmt)).all():
        nets[d][aid] = Decimal(v)
    manual_stmt = select(DailyBalance).where(
        DailyBalance.is_manual.is_(True), DailyBalance.day > start, DailyBalance.day <= end
    )
    manual: dict[date, dict[int, Decimal]] = defaultdict(dict)
    for b in (await session.scalars(manual_stmt)).all():
        manual[b.day][b.account_id] = b.opening_balance

    series: dict[str, list[tuple[date, Decimal]]] = {"USD": [], "UZS": []}
    d = start
    while d <= end:
        for aid, v in manual.get(d, {}).items():
            bal[aid] = v
        for aid, v in nets.get(d, {}).items():
            bal[aid] = bal.get(aid, ZERO) + v
        for cur in series:
            series[cur].append((d, sum((v for aid, v in bal.items() if cur_of.get(aid) == cur), ZERO)))
        d += timedelta(days=1)
    return series


async def recalculate_from(session: AsyncSession, day: date) -> int:
    """Пересчитывает сохранённые остатки (daily_balances) начиная с дня day. Возвращает число обновлённых строк."""
    rows = (
        await session.scalars(select(DailyBalance).where(DailyBalance.day >= day).order_by(DailyBalance.day))
    ).all()
    updated = 0
    cache_expected: dict[date, dict[int, Decimal]] = {}
    cache_closing: dict[date, dict[int, Decimal]] = {}
    for r in rows:
        if r.day not in cache_expected:
            cache_expected[r.day] = await opening_balances_expected(session, r.day)
        expected = cache_expected[r.day].get(r.account_id, ZERO)
        if r.expected_opening != expected:
            r.expected_opening = expected
            updated += 1
        if not r.is_manual and r.opening_balance != expected:
            r.opening_balance = expected
            updated += 1
        await session.flush()
        if r.day not in cache_closing:
            cache_closing[r.day] = await current_balances(session, r.day)
        closing = cache_closing[r.day].get(r.account_id, ZERO)
        if r.closing_calculated is not None and r.closing_calculated != closing:
            r.closing_calculated = closing
            updated += 1
    await session.flush()
    return updated


# ----------------------------------------------------------------- курсы


async def current_rate(session: AsyncSession, on: date | None = None) -> ExchangeRate | None:
    stmt = select(ExchangeRate).order_by(ExchangeRate.effective_date.desc(), ExchangeRate.id.desc()).limit(1)
    if on is not None:
        stmt = stmt.where(ExchangeRate.effective_date <= on)
    return await session.scalar(stmt)
