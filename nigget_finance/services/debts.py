"""Задолженности партнёрам.

Начисление (partner_accruals) — это обязательство, а не расход кассы.
Расходом является только фактическая оплата (transactions с accrual_id).
Задолженность = Начислено − Оплачено. Двойного учёта нет: начисление в расходы не попадает,
а привязка уже существующей оплаты к начислению не создаёт новую операцию.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Partner, PartnerAccrual, Transaction, TransactionItem, TxStatus, TxType, User
from ..money import ZERO, q
from ..timeutil import now
from . import audit
from .transactions import TxError


@dataclass
class DebtRow:
    accrual: PartnerAccrual
    paid: Decimal

    @property
    def remaining(self) -> Decimal:
        return self.accrual.amount - self.paid


async def create_accrual(
    session: AsyncSession,
    partner_id: int,
    amount: Decimal,
    currency: str,
    day: date,
    user: User,
    object_: str = "",
    note: str = "",
) -> PartnerAccrual:
    if amount <= 0:
        raise TxError("Сумма начисления должна быть больше нуля.")
    if currency not in ("USD", "UZS"):
        raise TxError("Укажите валюту.")
    acc = PartnerAccrual(partner_id=partner_id, amount=q(amount), currency=currency, accrual_date=day,
                         object=object_[:300], note=note, author_id=user.id)
    session.add(acc)
    await session.flush()
    await audit.log(session, user.id, "create", "partner_accrual", acc.id,
                    after={"partner_id": partner_id, "amount": acc.amount, "currency": currency, "day": day,
                           "object": object_, "note": note})
    return acc


async def paid_amounts(session: AsyncSession, accrual_ids: list[int]) -> dict[int, Decimal]:
    if not accrual_ids:
        return {}
    stmt = (
        select(Transaction.accrual_id, TransactionItem.currency, func.sum(TransactionItem.amount))
        .join(TransactionItem)
        .where(
            Transaction.accrual_id.in_(accrual_ids),
            Transaction.status == TxStatus.ACTIVE,
            Transaction.type == TxType.EXPENSE,
            TransactionItem.direction == "out",
        )
        .group_by(Transaction.accrual_id, TransactionItem.currency)
    )
    accruals = {
        a.id: a for a in (await session.scalars(select(PartnerAccrual).where(PartnerAccrual.id.in_(accrual_ids)))).all()
    }
    out: dict[int, Decimal] = {aid: ZERO for aid in accrual_ids}
    for aid, cur, total in (await session.execute(stmt)).all():
        # учитываем только оплату в валюте начисления — валюты не смешиваются
        if aid in accruals and accruals[aid].currency == cur:
            out[aid] += Decimal(total)
    return out


async def list_debts(
    session: AsyncSession, partner_id: int | None = None, only_open: bool = True
) -> list[DebtRow]:
    stmt = select(PartnerAccrual).where(PartnerAccrual.status == "active").order_by(
        PartnerAccrual.accrual_date, PartnerAccrual.id
    )
    if partner_id:
        stmt = stmt.where(PartnerAccrual.partner_id == partner_id)
    accruals = list((await session.scalars(stmt)).unique().all())
    paid = await paid_amounts(session, [a.id for a in accruals])
    rows = [DebtRow(a, paid.get(a.id, ZERO)) for a in accruals]
    if only_open:
        rows = [r for r in rows if r.remaining > 0]
    return rows


@dataclass
class PartnerDebt:
    partner: Partner
    currency: str
    accrued: Decimal = ZERO
    paid: Decimal = ZERO

    @property
    def remaining(self) -> Decimal:
        return self.accrued - self.paid


async def summary(session: AsyncSession) -> list[PartnerDebt]:
    rows = await list_debts(session, only_open=False)
    agg: dict[tuple[int, str], PartnerDebt] = {}
    for r in rows:
        key = (r.accrual.partner_id, r.accrual.currency)
        pd = agg.setdefault(key, PartnerDebt(r.accrual.partner, r.accrual.currency))
        pd.accrued += r.accrual.amount
        pd.paid += r.paid
    return sorted(agg.values(), key=lambda x: (x.partner.name.lower(), x.currency))


async def link_payment(session: AsyncSession, tx: Transaction, accrual: PartnerAccrual, user: User) -> None:
    """Привязать уже учтённую оплату к начислению — без создания нового расхода."""
    if tx.status != TxStatus.ACTIVE or tx.type != TxType.EXPENSE:
        raise TxError("Можно привязать только действующий расход.")
    if tx.partner_id != accrual.partner_id:
        raise TxError("Оплата относится к другому партнёру.")
    if not any(i.currency == accrual.currency for i in tx.items):
        raise TxError(f"В операции нет суммы в валюте начисления ({accrual.currency}).")
    before = {"accrual_id": tx.accrual_id}
    tx.accrual_id = accrual.id
    tx.updated_at = now()
    tx.updated_by_id = user.id
    await session.flush()
    await audit.log(session, user.id, "link_accrual", "transaction", tx.id, before=before,
                    after={"accrual_id": accrual.id})


async def cancel_accrual(session: AsyncSession, accrual: PartnerAccrual, user: User, reason: str) -> None:
    if accrual.status != "active":
        raise TxError("Начисление уже отменено.")
    if not reason.strip():
        raise TxError("Укажите причину.")
    accrual.status = "cancelled"
    accrual.cancelled_at = now()
    accrual.cancel_reason = reason
    await session.flush()
    await audit.log(session, user.id, "cancel", "partner_accrual", accrual.id, reason=reason)
