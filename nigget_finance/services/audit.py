"""Журнал аудита: кто, когда и что изменил."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import AuditLog, Transaction


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def tx_snapshot(tx: Transaction) -> dict[str, Any]:
    return _jsonable(
        {
            "type": tx.type,
            "status": tx.status,
            "op_date": tx.op_date,
            "category_id": tx.category_id,
            "category": tx.category.name if tx.category else None,
            "employee_id": tx.employee_id,
            "assembler_id": tx.assembler_id,
            "partner_id": tx.partner_id,
            "counterparty": tx.counterparty,
            "accrual_id": tx.accrual_id,
            "object": tx.object,
            "note": tx.note,
            "exchange_rate": tx.exchange_rate,
            "version": tx.version,
            "items": [
                {"account_id": i.account_id, "currency": i.currency, "amount": i.amount, "direction": i.direction}
                for i in tx.items
            ],
        }
    )


async def log(
    session: AsyncSession,
    user_id: int | None,
    action: str,
    entity: str,
    entity_id: int | None,
    before: dict | None = None,
    after: dict | None = None,
    reason: str | None = None,
) -> AuditLog:
    entry = AuditLog(
        user_id=user_id,
        action=action,
        entity=entity,
        entity_id=entity_id,
        before=_jsonable(before) if before is not None else None,
        after=_jsonable(after) if after is not None else None,
        reason=reason,
    )
    session.add(entry)
    await session.flush()
    return entry
