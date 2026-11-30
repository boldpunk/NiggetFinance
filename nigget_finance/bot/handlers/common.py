"""Старт, помощь, отмена, диспетчер текстового ввода и распознавание операций из обычного текста."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ... import APP_NAME
from ...db.models import ROLE_LABEL, Role, User
from ..flow import INPUT_HANDLERS, Input, stop_expect
from ..render import h
from ..ui import MENU_BUTTONS, can_write, main_menu
from .ops import EXAMPLES, start_from_text

# Роутер с командами — подключается первым
router = Router(name="common")
# Роутер ожидаемого ввода и свободного текста — подключается последним
fallback = Router(name="fallback")

HELP = (
    f"<b>{APP_NAME}</b> — учёт денег компании.\n\n"
    "<b>Как записать операцию</b> — просто напишите сообщение:\n" + EXAMPLES + "\n\n"
    "• <b>$</b>, USD — доллары; <b>сум</b>, UZS — сумы. Без валюты бот уточнит.\n"
    "• После тире — объект/заказ. В скобках — счёт: (карта), (нал), (банк).\n"
    "• «+» в начале или слова «приход», «пополнение» — поступление.\n"
    "• Перед сохранением бот покажет карточку: Подтвердить / Изменить / Отмена.\n\n"
    "<b>Команды</b>\n"
    "/backdate — запись задним числом\n"
    "/op_123 — открыть операцию №123\n"
    "/find текст — поиск операций\n"
    "/cancel — прервать текущий ввод\n"
    "/id — ваш Telegram ID"
)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, user: User) -> None:
    await stop_expect(state)
    await message.answer(
        f"Здравствуйте, {h(user.display)}! Роль: {ROLE_LABEL[Role(user.role)]}.\n\n" + HELP,
        reply_markup=main_menu(),
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP, reply_markup=main_menu())


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>")  # type: ignore[union-attr]


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await stop_expect(state)
    await message.answer("Ввод прерван.", reply_markup=main_menu())


@fallback.message(Input.waiting, F.text, ~F.text.in_(MENU_BUTTONS), ~F.text.startswith("/"))
async def on_waiting_text(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    aw = (await state.get_data()).get("awaiting") or {}
    handler = INPUT_HANDLERS.get(aw.get("kind", ""))
    if handler is None:
        await stop_expect(state)
        return await on_text(message, state, session, user)
    await handler(message, state, session, user, aw)


@fallback.message(F.text, ~F.text.startswith("/"))
async def on_text(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        await message.answer("У вас доступ только для просмотра отчётов и остатков.")
        return
    await start_from_text(message, state, session, user, message.text or "")


@fallback.message()
async def on_other(message: Message) -> None:
    await message.answer("Не понял. Отправьте операцию текстом или воспользуйтесь меню. /help")
