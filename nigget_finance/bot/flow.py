"""Ожидание текстового ввода и хранение черновиков в FSM."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from ..services.draft import TxDraft


class Input(StatesGroup):
    waiting = State()


InputHandler = Callable[..., Awaitable[Any]]
INPUT_HANDLERS: dict[str, InputHandler] = {}


def on_input(kind: str) -> Callable[[InputHandler], InputHandler]:
    """Регистрирует обработчик текстового ответа для ожидания `kind`."""

    def deco(fn: InputHandler) -> InputHandler:
        INPUT_HANDLERS[kind] = fn
        return fn

    return deco


async def expect(state: FSMContext, kind: str, /, **params: Any) -> None:
    """Ждать текстовый ответ: kind — имя обработчика (@on_input). Параметр с именем «kind» запрещён:
    он затёр бы имя обработчика в сохранённом состоянии."""
    if "kind" in params:
        raise ValueError("expect(): параметр 'kind' зарезервирован — назовите его иначе (например, pkind)")
    await state.set_state(Input.waiting)
    await state.update_data(awaiting={"kind": kind, **params})


async def stop_expect(state: FSMContext) -> None:
    await state.set_state(None)
    await state.update_data(awaiting=None)


async def get_draft(state: FSMContext, did: str) -> TxDraft | None:
    data = await state.get_data()
    raw = (data.get("drafts") or {}).get(did)
    return TxDraft.from_dict(raw) if raw else None


async def put_draft(state: FSMContext, did: str, d: TxDraft) -> None:
    data = await state.get_data()
    drafts = dict(data.get("drafts") or {})
    drafts[did] = d.to_dict()
    if len(drafts) > 30:  # храним только последние черновики
        for k in list(drafts)[: len(drafts) - 30]:
            drafts.pop(k, None)
    await state.update_data(drafts=drafts)


async def drop_draft(state: FSMContext, did: str) -> None:
    data = await state.get_data()
    drafts = dict(data.get("drafts") or {})
    drafts.pop(did, None)
    await state.update_data(drafts=drafts)
    aw = data.get("awaiting") or {}
    if aw.get("did") == did:
        await stop_expect(state)
