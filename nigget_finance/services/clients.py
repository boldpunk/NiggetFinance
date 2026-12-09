"""Клиенты: телефон, все объекты, договоры, оплаты и долг по всем заказам."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Client, User, WorkObject
from ..money import ZERO
from . import audit, objects


async def get_or_create(session: AsyncSession, name: str, phone: str, user: User) -> Client:
    name = " ".join(name.split())[:200]
    if not name:
        raise ValueError("Укажите имя клиента.")
    c = await session.scalar(select(Client).where(func.lower(Client.name) == name.lower()))
    if c is None:
        c = Client(name=name, phone=phone.strip()[:50], author_id=user.id)
        session.add(c)
        await session.flush()
        await audit.log(session, user.id, "create", "client", c.id, after={"name": name, "phone": c.phone})
    elif phone.strip() and phone.strip() != c.phone:
        await update_client(session, c, user, phone=phone.strip()[:50])
    return c


async def update_client(session: AsyncSession, c: Client, user: User, **fields) -> Client:
    before = {k: getattr(c, k) for k in fields}
    for k, v in fields.items():
        setattr(c, k, v)
    # копия имени и телефона в объектах — для отчётов и старых экранов
    await session.execute(update(WorkObject).where(WorkObject.client_id == c.id)
                          .values(client_name=c.name, client_phone=c.phone))
    await session.flush()
    await audit.log(session, user.id, "update", "client", c.id, before=before, after=fields)
    return c


async def link(session: AsyncSession, obj: WorkObject, c: Client | None, user: User) -> None:
    await objects.update(session, obj, user, client_id=c.id if c else None,
                         client_name=c.name if c else "", client_phone=c.phone if c else "")


@dataclass
class ClientFigures:
    client: Client
    objects: list[objects.ObjectFigures] = field(default_factory=list)

    def total(self, what: str, cur: str) -> Decimal:
        if what == "contract":
            return sum(((f.obj.contract(cur) or ZERO) for f in self.objects), ZERO)
        if what == "received":
            return sum((f.income.get(cur, ZERO) for f in self.objects), ZERO)
        return sum((max(f.client_debt(cur) or ZERO, ZERO) for f in self.objects), ZERO)  # долг

    @property
    def currencies(self) -> list[str]:
        return [c for c in ("USD", "UZS") if any(c in f.currencies for f in self.objects)]


async def figures(session: AsyncSession, client_id: int | None = None) -> list[ClientFigures]:
    stmt = select(Client).order_by(Client.name)
    if client_id is not None:
        stmt = stmt.where(Client.id == client_id)
    clients = list((await session.scalars(stmt)).all())
    if not clients:
        return []
    objs = (await session.scalars(select(WorkObject.id).where(WorkObject.client_id.in_([c.id for c in clients])))).all()
    figs = await objects.figures(session, list(objs), status=None) if objs else []
    out = {c.id: ClientFigures(c) for c in clients}
    for f in figs:
        out[f.obj.client_id].objects.append(f)  # type: ignore[index]
    return list(out.values())
