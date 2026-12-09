"""Доступ по белому списку Telegram ID и сессия БД на каждое обновление."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject
from sqlalchemy import select

from ..db.models import User
from ..db.session import session_scope
from ..services.transactions import TxError

log = logging.getLogger(__name__)


class AuthSessionMiddleware(BaseMiddleware):
    @staticmethod
    async def _refresh_menu(event: TelegramObject, data: dict[str, Any]) -> None:
        """Telegram не обновляет клавиатуру сам: после изменения меню один раз присылаем новую."""
        from .ui import MENU_VERSION, main_menu

        state = data.get("state")
        if not isinstance(event, Message) or state is None or (event.text or "").startswith("/start"):
            return
        fsm = await state.get_data()
        if fsm.get("menu_v") == MENU_VERSION:
            return
        await state.update_data(menu_v=MENU_VERSION)
        await event.answer("🔄 Меню обновлено — внизу новые кнопки.", reply_markup=main_menu())

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_user = data.get("event_from_user")
        if tg_user is None:
            return None
        async with session_scope() as session:
            user = await session.scalar(select(User).where(User.telegram_id == tg_user.id))
            if user is None or not user.is_active:
                text = (
                    "⛔ Доступ запрещён.\n"
                    f"Ваш Telegram ID: <code>{tg_user.id}</code>\n"
                    "Передайте его администратору для добавления в белый список."
                )
                if isinstance(event, Message):
                    await event.answer(text)
                elif isinstance(event, CallbackQuery):
                    await event.answer("Доступ запрещён", show_alert=True)
                return None
            # подтягиваем имя из Telegram, если не задано
            if not user.full_name or user.full_name == "Администратор":
                user.full_name = tg_user.full_name
            if tg_user.username and user.username != tg_user.username:
                user.username = tg_user.username
            data["session"] = session
            data["user"] = user
            try:
                await self._refresh_menu(event, data)
                return await handler(event, data)
            except TxError as e:
                await session.rollback()
                msg = f"⚠️ {e}"
                if isinstance(event, CallbackQuery):
                    await event.answer(str(e)[:190], show_alert=True)
                elif isinstance(event, Message):
                    await event.answer(msg)
                return None
