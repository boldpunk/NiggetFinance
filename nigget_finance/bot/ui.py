"""Клавиатуры, права доступа и общие помощники интерфейса."""
from __future__ import annotations

import hashlib
from collections.abc import Iterable

from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    WebAppInfo,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from ..config import get_settings
from ..db.models import Role, User
from ..services.analytics import PERIODS

# ----------------------------------------------------------------- главное меню

BTN_OPEN = "🔓 Открыть кассу"
BTN_EXPENSE = "➖ Добавить расход"
BTN_INCOME = "➕ Добавить приход"
BTN_BALANCE = "💰 Остаток кассы"
BTN_CLOSE = "🔒 Закрыть день"
BTN_REPORTS = "📑 Отчёты"
BTN_ANALYTICS = "📈 Аналитика"
BTN_HISTORY = "📜 История операций"
BTN_EMPLOYEES = "👷 Сотрудники"
BTN_PARTNERS = "🤝 Партнёры"
BTN_ASSEMBLERS = "🔧 Сборщики"
BTN_SETTINGS = "⚙️ Настройки"
BTN_OBJECTS = "🏗 Объекты"
BTN_ADVANCE = "💼 Подотчёт"

MENU_ROWS = [
    [BTN_OPEN, BTN_EXPENSE, BTN_INCOME],
    [BTN_BALANCE, BTN_CLOSE, BTN_REPORTS],
    [BTN_ANALYTICS, BTN_HISTORY, BTN_OBJECTS],
    [BTN_EMPLOYEES, BTN_PARTNERS, BTN_ASSEMBLERS],
    [BTN_ADVANCE, BTN_SETTINGS],
]
MENU_BUTTONS = {b for row in MENU_ROWS for b in row}
# версия меню: меняется сама при изменении кнопок — у старых клиентов клавиатура обновится
MENU_VERSION = hashlib.sha1(("persistent|" + "|".join("·".join(r) for r in MENU_ROWS)).encode()).hexdigest()[:10]


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=b) for b in row] for row in MENU_ROWS],
        resize_keyboard=True,
        is_persistent=True,  # меню всегда на экране, когда закрыта клавиатура набора: не нужно искать значок
        input_field_placeholder="Например: 500$ Охун — зарплата",
    )


# ----------------------------------------------------------------- inline


def kb(rows: Iterable[Iterable[tuple[str, str]]]) -> InlineKeyboardMarkup:
    """kb([[("Текст", "callback"), ...], ...])"""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=c) for t, c in row] for row in rows]
    )


def app_kb(text: str = "📱 Открыть приложение", to: str = "") -> InlineKeyboardMarkup | None:
    """Кнопка Mini App; None, если адрес приложения не настроен. to — сразу нужный экран: «tx/123», «new»."""
    url = get_settings().app_url
    if not url:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text=text, web_app=WebAppInfo(url=f"{url}/?to={to}" if to else url))]])


def grid(buttons: list[tuple[str, str]], columns: int = 2, extra: list[list[tuple[str, str]]] | None = None) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for text, data in buttons:
        b.button(text=text[:60], callback_data=data)
    b.adjust(columns)
    for row in extra or []:
        b.row(*[InlineKeyboardButton(text=t, callback_data=c) for t, c in row])
    return b.as_markup()


def periods_kb(prefix: str, extra: list[list[tuple[str, str]]] | None = None) -> InlineKeyboardMarkup:
    return grid([(label, f"{prefix}:{code}") for code, label in PERIODS], 2, extra)


# ----------------------------------------------------------------- права

CAN_WRITE = {Role.ADMIN, Role.OPERATOR}


def is_admin(user: User) -> bool:
    return user.role == Role.ADMIN


def can_write(user: User) -> bool:
    return user.role in CAN_WRITE


async def deny(event: Message | CallbackQuery, text: str = "⛔ Недостаточно прав для этого действия.") -> None:
    if isinstance(event, CallbackQuery):
        await event.answer(text, show_alert=True)
    else:
        await event.answer(text)


async def reply(event: Message | CallbackQuery, text: str, markup=None, edit: bool = True) -> Message:
    """Ответ на сообщение или нажатие кнопки (по возможности — редактированием)."""
    if isinstance(event, CallbackQuery):
        await event.answer()
        if edit and event.message is not None:
            try:
                return await event.message.edit_text(text, reply_markup=markup)  # type: ignore[return-value]
            except Exception:  # noqa: BLE001 — сообщение не изменилось или слишком старое
                pass
        return await event.message.answer(text, reply_markup=markup)  # type: ignore[union-attr]
    return await event.answer(text, reply_markup=markup)


def chunks(text: str, limit: int = 3900) -> list[str]:
    """Делит длинный текст на части для Telegram (лимит 4096 символов)."""
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return out
