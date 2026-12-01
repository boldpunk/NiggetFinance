"""Хранилище FSM aiogram в PostgreSQL.

Черновики операций и ожидаемые ответы раньше жили в памяти и пропадали при каждом перезапуске
(деплой, сбой хостинга). Теперь они в таблице fsm_states.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from sqlalchemy.dialects.postgresql import insert

from ..db.models import FsmState
from ..db.session import session_scope


def _key(k: StorageKey) -> str:
    parts = [str(k.bot_id), str(k.chat_id), str(k.user_id)]
    if k.thread_id:
        parts.append(f"t{k.thread_id}")
    if k.business_connection_id:
        parts.append(f"b{k.business_connection_id}")
    parts.append(k.destiny)
    return ":".join(parts)


class PostgresStorage(BaseStorage):
    async def set_state(self, key: StorageKey, state: str | State | None = None) -> None:
        value = state.state if isinstance(state, State) else state
        async with session_scope() as s:
            stmt = insert(FsmState).values(key=_key(key), state=value, data={})
            await s.execute(stmt.on_conflict_do_update(index_elements=[FsmState.key], set_={"state": value}))

    async def get_state(self, key: StorageKey) -> str | None:
        async with session_scope() as s:
            row = await s.get(FsmState, _key(key))
            return row.state if row else None

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        value = dict(data)
        async with session_scope() as s:
            stmt = insert(FsmState).values(key=_key(key), state=None, data=value)
            await s.execute(stmt.on_conflict_do_update(index_elements=[FsmState.key], set_={"data": value}))

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        async with session_scope() as s:
            row = await s.get(FsmState, _key(key))
            return dict(row.data or {}) if row else {}

    async def close(self) -> None:
        pass
