"""Настройки компании (таблица settings)."""
from __future__ import annotations

from datetime import time

from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Setting
from ..timeutil import now


async def get(session: AsyncSession, key: str, default: str = "") -> str:
    s = await session.get(Setting, key)
    return s.value if s is not None else default


async def get_int(session: AsyncSession, key: str, default: int) -> int:
    try:
        return int(await get(session, key, str(default)))
    except ValueError:
        return default


async def get_time(session: AsyncSession, key: str, default: str) -> time:
    value = await get(session, key, default)
    return parse_time(value) or parse_time(default)  # type: ignore[return-value]


def parse_time(value: str) -> time | None:
    value = value.strip().replace(".", ":").replace("-", ":")
    try:
        hh, mm = value.split(":")
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        return None


async def set_value(session: AsyncSession, key: str, value: str) -> None:
    s = await session.get(Setting, key)
    if s is None:
        session.add(Setting(key=key, value=value, updated_at=now()))
    else:
        s.value = value
        s.updated_at = now()
    await session.flush()
