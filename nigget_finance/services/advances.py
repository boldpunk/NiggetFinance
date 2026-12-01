"""Подотчёт: деньги, выданные сотруднику или сборщику на закупки.

Учёт через подотчётные счета (Account.kind = advance), по одному на человека и валюту:
  выдача      — перевод касса → подотчёт (не расход);
  отчёт       — обычный расход с подотчётного счёта (категория, партнёр, объект как обычно);
  возврат     — перевод подотчёт → касса.
Остаток подотчётного счёта = сколько денег у человека на руках.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Account, AccountKind, Assembler, Employee, User
from ..money import ZERO
from ..timeutil import today
from . import audit, ledger
from .draft import DraftAmount, TxDraft

PEOPLE = {"employee": Employee, "assembler": Assembler}


async def person_name(session: AsyncSession, kind: str, pid: int) -> str:
    p = await session.get(PEOPLE[kind], pid)
    return p.name if p else "?"


async def advance_account(session: AsyncSession, kind: str, pid: int, currency: str, user: User | None = None,
                          create: bool = True) -> Account | None:
    acc = await session.scalar(select(Account).where(Account.kind == AccountKind.ADVANCE, Account.holder_kind == kind,
                                                     Account.holder_id == pid, Account.currency == currency))
    if acc is not None or not create:
        if acc is not None and not acc.is_active:
            acc.is_active = True
        return acc
    name = await person_name(session, kind, pid)
    acc = Account(name=f"Подотчёт · {name} ({currency})"[:200], currency=currency, kind=AccountKind.ADVANCE,
                  is_default=False, sort=900, holder_kind=kind, holder_id=pid)
    session.add(acc)
    await session.flush()
    await audit.log(session, user.id if user else None, "create", "account", acc.id,
                    after={"name": acc.name, "kind": "advance"})
    return acc


@dataclass
class Holder:
    kind: str
    id: int
    name: str
    accounts: dict[str, Account] = field(default_factory=dict)
    balance: dict[str, Decimal] = field(default_factory=dict)

    @property
    def has_money(self) -> bool:
        return any(v != 0 for v in self.balance.values())


async def holders(session: AsyncSession, only_with_money: bool = False) -> list[Holder]:
    accs = (await session.scalars(select(Account).where(Account.kind == AccountKind.ADVANCE,
                                                        Account.is_active.is_(True)))).all()
    if not accs:
        return []
    balances = await ledger.latest_balances(session, today())
    out: dict[tuple[str, int], Holder] = {}
    for a in accs:
        key = (a.holder_kind or "employee", a.holder_id or 0)
        if key not in out:
            out[key] = Holder(key[0], key[1], await person_name(session, *key))
        out[key].accounts[a.currency] = a
        out[key].balance[a.currency] = balances.get(a.id, ZERO)
    rows = sorted(out.values(), key=lambda x: x.name.lower())
    return [r for r in rows if r.has_money] if only_with_money else rows


async def holder(session: AsyncSession, kind: str, pid: int) -> Holder:
    for h in await holders(session):
        if h.kind == kind and h.id == pid:
            return h
    return Holder(kind, pid, await person_name(session, kind, pid))


async def _cash_account(session: AsyncSession, currency: str, hint: str | None = None) -> Account | None:
    accs = [a for a in await ledger.cash_accounts(session) if a.currency == currency]
    if hint:
        hinted = [a for a in accs if a.kind == hint]
        if len(hinted) == 1:
            return hinted[0]
    defaults = [a for a in accs if a.is_default]
    return (defaults or accs or [None])[0]


async def issue_draft(session: AsyncSession, kind: str, pid: int, amount: Decimal, currency: str, user: User,
                      hint: str | None = None) -> TxDraft:
    """Выдача под отчёт: перевод из кассы на подотчётный счёт человека."""
    src = await _cash_account(session, currency, hint)
    if src is None:
        raise ValueError(f"Нет счёта в {currency}, с которого можно выдать деньги.")
    dst = await advance_account(session, kind, pid, currency, user)
    name = await person_name(session, kind, pid)
    return TxDraft(type="transfer", op_date=today(), from_account_id=src.id, to_account_id=dst.id,  # type: ignore[union-attr]
                   amounts=[DraftAmount(amount, currency, src.id)], to_amount=amount,
                   note=f"Выдано под отчёт: {name}", raw_text=f"Под отчёт {name}")


async def return_draft(session: AsyncSession, kind: str, pid: int, amount: Decimal, currency: str) -> TxDraft:
    """Возврат неизрасходованного остатка: перевод с подотчётного счёта в кассу."""
    src = await advance_account(session, kind, pid, currency, create=False)
    dst = await _cash_account(session, currency)
    if src is None or dst is None:
        raise ValueError(f"У этого человека нет подотчёта в {currency}.")
    name = await person_name(session, kind, pid)
    return TxDraft(type="transfer", op_date=today(), from_account_id=src.id, to_account_id=dst.id,
                   amounts=[DraftAmount(amount, currency, src.id)], to_amount=amount,
                   note=f"Возврат из подотчёта: {name}", raw_text=f"Возврат подотчёта {name}")
