"""Объекты (заказы): прибыль по объекту и долги клиентов.

По каждому объекту и каждой валюте отдельно (USD и UZS не смешиваются):
  Получено от клиента = все приходы с этим объектом;
  Расходы = расходы с этим объектом по группам (партнёры, сборщики, зарплата, прочие);
  Маржа = Получено − Расходы;
  Долг клиента = Сумма договора − Получено (если договор задан).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Category, Transaction, TransactionItem, TxStatus, TxType, User, WorkObject
from ..money import ZERO
from . import audit


@dataclass
class ObjectFigures:
    obj: WorkObject
    income: dict[str, Decimal] = field(default_factory=dict)
    expense: dict[str, Decimal] = field(default_factory=dict)
    by_group: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    ops: int = 0

    def margin(self, cur: str) -> Decimal:
        return self.income.get(cur, ZERO) - self.expense.get(cur, ZERO)

    def client_debt(self, cur: str) -> Decimal | None:
        contract = self.obj.contract(cur)
        if not contract:
            return None
        return contract - self.income.get(cur, ZERO)

    @property
    def currencies(self) -> list[str]:
        curs = set(self.income) | set(self.expense)
        if self.obj.contract_usd:
            curs.add("USD")
        if self.obj.contract_uzs:
            curs.add("UZS")
        return [c for c in ("USD", "UZS") if c in curs]

    @property
    def has_debt(self) -> bool:
        return any((self.client_debt(c) or ZERO) > 0 for c in ("USD", "UZS"))


async def figures(
    session: AsyncSession, object_ids: list[int] | None = None, start: date | None = None, end: date | None = None,
    status: str | None = "active",
) -> list[ObjectFigures]:
    stmt = select(WorkObject).order_by(WorkObject.name)
    if object_ids is not None:
        stmt = stmt.where(WorkObject.id.in_(object_ids))
    elif status:
        stmt = stmt.where(WorkObject.status == status)
    objs = list((await session.scalars(stmt)).all())
    res = {o.id: ObjectFigures(o) for o in objs}
    if not objs:
        return []
    q = (
        select(Transaction.object_id, Transaction.type, Category.group, TransactionItem.currency,
               func.sum(TransactionItem.amount), func.count(func.distinct(Transaction.id)))
        .join(TransactionItem, TransactionItem.transaction_id == Transaction.id)
        .outerjoin(Category, Category.id == Transaction.category_id)
        .where(Transaction.status == TxStatus.ACTIVE, Transaction.object_id.in_(list(res)),
               Transaction.type.in_([TxType.EXPENSE, TxType.INCOME]))
        .group_by(Transaction.object_id, Transaction.type, Category.group, TransactionItem.currency)
    )
    if start:
        q = q.where(Transaction.op_date >= start)
    if end:
        q = q.where(Transaction.op_date <= end)
    for oid, type_, group, cur, total, cnt in (await session.execute(q)).all():
        f = res[oid]
        total = Decimal(total)
        f.ops += cnt
        if type_ == TxType.INCOME:
            f.income[cur] = f.income.get(cur, ZERO) + total
        else:
            f.expense[cur] = f.expense.get(cur, ZERO) + total
            g = f.by_group.setdefault(group or "other", {})
            g[cur] = g.get(cur, ZERO) + total
    return list(res.values())


async def one(session: AsyncSession, object_id: int) -> ObjectFigures | None:
    rows = await figures(session, [object_id])
    return rows[0] if rows else None


async def client_debts(session: AsyncSession) -> list[ObjectFigures]:
    """Активные объекты, по которым клиент ещё должен; сначала с ближайшим сроком оплаты."""
    rows = [f for f in await figures(session) if f.has_debt]
    rows.sort(key=lambda f: (f.obj.due_date or date.max, f.obj.name.lower()))
    return rows


async def overdue(session: AsyncSession, today: date) -> list[ObjectFigures]:
    return [f for f in await client_debts(session) if f.obj.due_date and f.obj.due_date <= today]


async def create(session: AsyncSession, name: str, user: User) -> WorkObject:
    name = " ".join(name.split())[:300]
    if not name:
        raise ValueError("Пустое название объекта.")
    existing = await session.scalar(select(WorkObject).where(func.lower(WorkObject.name) == name.lower()))
    if existing is not None:
        return existing
    obj = WorkObject(name=name, author_id=user.id)
    session.add(obj)
    await session.flush()
    await audit.log(session, user.id, "create", "object", obj.id, after={"name": name})
    return obj


async def update(session: AsyncSession, obj: WorkObject, user: User, **fields) -> WorkObject:
    before = {k: getattr(obj, k) for k in fields}
    for k, v in fields.items():
        setattr(obj, k, v)
    await session.flush()
    await audit.log(session, user.id, "update", "object", obj.id, before=before, after=fields)
    return obj
