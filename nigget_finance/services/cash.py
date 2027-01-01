"""Открытие и закрытие кассового дня, корректировка остатков."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Account, CashDay, DailyBalance, Transaction, User
from ..money import ZERO, q
from ..timeutil import now
from . import audit, ledger
from .transactions import TxError, get_cash_day


@dataclass
class OpeningDiff:
    account: Account
    expected: Decimal
    entered: Decimal

    @property
    def diff(self) -> Decimal:
        return self.entered - self.expected


async def has_history(session: AsyncSession, day: date) -> bool:
    tx = await session.scalar(select(func.count(Transaction.id)).where(Transaction.op_date < day))
    db = await session.scalar(select(func.count(DailyBalance.id)).where(DailyBalance.day < day))
    return bool(tx) or bool(db)


async def opening_diffs(session: AsyncSession, day: date, entered: dict[int, Decimal]) -> list[OpeningDiff]:
    """Расхождения введённых остатков с расчётным переносом предыдущего дня."""
    if not await has_history(session, day):
        return []
    expected = await ledger.opening_balances_expected(session, day)
    out = []
    for aid, value in entered.items():
        exp = expected.get(aid, ZERO)
        if q(value) != q(exp):
            acc = await session.get(Account, aid)
            if acc is not None:
                out.append(OpeningDiff(acc, exp, q(value)))
    return out


async def open_day(
    session: AsyncSession,
    day: date,
    user: User | None,
    entered: dict[int, Decimal] | None = None,
    reason: str | None = None,
) -> CashDay:
    """Открывает кассу. entered=None — перенос остатков предыдущего дня. user=None — открыл сам бот."""
    user_id = user.id if user else None
    cd = await get_cash_day(session, day)
    if cd is not None:
        raise TxError("Касса на этот день уже открыта." if cd.status == "open" else "Этот день уже закрыт.")
    entered = {k: q(v) for k, v in (entered or {}).items()}
    diffs = await opening_diffs(session, day, entered)
    if diffs and not (reason and reason.strip()):
        raise TxError("Введённый остаток отличается от расчётного — укажите причину корректировки.")
    first_time = not await has_history(session, day)
    expected = await ledger.opening_balances_expected(session, day)
    accounts = await ledger.cash_accounts(session)
    rows = []
    for acc in accounts:
        exp = expected.get(acc.id, ZERO)
        value = entered.get(acc.id, exp)
        manual = acc.id in entered and (q(value) != q(exp) or first_time)
        row = await session.scalar(select(DailyBalance).where(DailyBalance.day == day, DailyBalance.account_id == acc.id))
        if row is None:
            row = DailyBalance(day=day, account_id=acc.id)
            session.add(row)
        row.opening_balance = value
        row.expected_opening = exp
        row.is_manual = manual
        row.reason = (reason or ("Начальный остаток" if first_time and manual else None))
        row.author_id = user_id
        rows.append(row)
    cd = CashDay(day=day, status="open", carried_over=not entered, opened_at=now(), opened_by_id=user_id)
    session.add(cd)
    await session.flush()
    await audit.log(
        session, user_id, "open_day", "cash_day", cd.id,
        after={"day": day, "carried_over": not entered,
               "balances": {r.account_id: {"opening": r.opening_balance, "expected": r.expected_opening} for r in rows}},
        reason=reason,
    )
    await ledger.recalculate_from(session, day)
    return cd


AUTO_OPEN = "auto_open_cash"  # настройка: «1» — касса открывается сама утром (по умолчанию), «0» — вручную


async def auto_open(session: AsyncSession, day: date) -> CashDay | None:
    """Открывает день переносом остатков. None — открывать нечего: день уже открыт или закрыт, автооткрытие
    выключено, либо это первый день учёта (начальные остатки человек вводит сам)."""
    from . import settings

    if await settings.get(session, AUTO_OPEN, "1") != "1" or await get_cash_day(session, day) is not None:
        return None
    if not await has_history(session, day):
        return None
    return await open_day(session, day, None, None, reason="Касса открыта автоматически")


async def ensure_open(session: AsyncSession, day: date, user: User) -> CashDay:
    cd = await get_cash_day(session, day)
    if cd is None:
        cd = await open_day(session, day, user, None)
    return cd


async def correct_opening(
    session: AsyncSession, day: date, account_id: int, value: Decimal, user: User, reason: str
) -> DailyBalance:
    """Ручная корректировка начального остатка (с обязательной причиной)."""
    if not reason or not reason.strip():
        raise TxError("Укажите причину корректировки.")
    row = await session.scalar(select(DailyBalance).where(DailyBalance.day == day, DailyBalance.account_id == account_id))
    expected = (await ledger.opening_balances_expected(session, day)).get(account_id, ZERO)
    before = None
    if row is None:
        row = DailyBalance(day=day, account_id=account_id, expected_opening=expected)
        session.add(row)
    else:
        before = {"opening": row.opening_balance, "is_manual": row.is_manual, "reason": row.reason}
    row.opening_balance = q(value)
    row.expected_opening = expected
    row.is_manual = True
    row.reason = reason.strip()
    row.author_id = user.id
    row.updated_at = now()
    await session.flush()
    await audit.log(session, user.id, "correct_opening", "daily_balance", row.id, before=before,
                    after={"day": day, "account_id": account_id, "opening": row.opening_balance}, reason=reason)
    await ledger.recalculate_from(session, day)
    return row


async def close_day(
    session: AsyncSession, day: date, user: User, actual: dict[int, Decimal] | None = None
) -> CashDay:
    cd = await get_cash_day(session, day)
    if cd is not None and cd.status == "closed":
        raise TxError("День уже закрыт.")
    if cd is None:
        cd = await open_day(session, day, user, None)
    closing = await ledger.current_balances(session, day)
    for acc in await ledger.cash_accounts(session):
        row = await session.scalar(select(DailyBalance).where(DailyBalance.day == day, DailyBalance.account_id == acc.id))
        if row is None:
            expected = (await ledger.opening_balances_expected(session, day)).get(acc.id, ZERO)
            row = DailyBalance(day=day, account_id=acc.id, opening_balance=expected, expected_opening=expected,
                               is_manual=False, author_id=user.id)
            session.add(row)
        row.closing_calculated = closing.get(acc.id, ZERO)
        if actual and acc.id in actual:
            row.closing_actual = q(actual[acc.id])
        row.updated_at = now()
    cd.status = "closed"
    cd.closed_at = now()
    cd.closed_by_id = user.id
    await session.flush()
    await audit.log(session, user.id, "close_day", "cash_day", cd.id,
                    after={"day": day, "closing": closing, "actual": actual or {}})
    return cd


async def reopen_day(session: AsyncSession, day: date, user: User, reason: str) -> CashDay:
    cd = await get_cash_day(session, day)
    if cd is None or cd.status != "closed":
        raise TxError("День не закрыт.")
    if not reason.strip():
        raise TxError("Укажите причину.")
    cd.status = "open"
    cd.closed_at = None
    cd.closed_by_id = None
    await session.flush()
    await audit.log(session, user.id, "reopen_day", "cash_day", cd.id, after={"day": day}, reason=reason)
    return cd


async def open_history(session: AsyncSession, limit: int = 15) -> list[CashDay]:
    return list((await session.scalars(select(CashDay).order_by(CashDay.day.desc()).limit(limit))).all())
