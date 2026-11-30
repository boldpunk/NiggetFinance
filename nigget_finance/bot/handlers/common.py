"""Старт, помощь, отмена, диспетчер текстового ввода и распознавание операций из обычного текста."""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ... import APP_NAME
from ...db.models import ROLE_LABEL, Role, User
from ...services import stt
from ...services.transactions import load_directory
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
    "• Перед сохранением бот покажет карточку: Подтвердить / Изменить / Отмена.\n"
    "• Можно отправить голосовое на узбекском или русском: «Аброр акага 500$ ойлик бердим».\n"
    "• Несколько строк в одном сообщении — несколько операций.\n\n"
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


@fallback.message(F.voice | F.audio | F.video_note)
async def on_voice(message: Message, state: FSMContext, session: AsyncSession, user: User, bot: Bot) -> None:
    """Голосовое → OpenAI Speech-to-Text → тот же разбор, что и для текста (с подтверждением)."""
    if not can_write(user):
        await message.answer("У вас доступ только для просмотра отчётов и остатков.")
        return
    media = message.voice or message.audio or message.video_note
    if media is not None and getattr(media, "duration", 0) and media.duration > 300:
        await message.answer("Голосовое слишком длинное (больше 5 минут). Разбейте на несколько сообщений.")
        return
    status = await message.answer("🎙 Распознаю голосовое…")
    buf = await bot.download(media)  # type: ignore[arg-type]
    directory = await load_directory(session)
    try:
        text = await stt.transcribe(buf.read(), "voice.ogg" if message.voice else "audio.mp4",  # type: ignore[union-attr]
                                    prompt=stt.build_prompt(directory))
    except stt.STTNotConfigured:
        await status.edit_text("⚠️ Распознавание голоса не настроено: нужен API-ключ OpenAI (переменная OPENAI_API_KEY).")
        return
    except Exception as e:  # noqa: BLE001 — сеть, таймаут, ошибка сервиса
        await status.edit_text(f"⚠️ Не удалось распознать голосовое: {h(str(e))[:300]}\nОтправьте операцию текстом.")
        return
    await status.edit_text(f"🎙 Распознано: «<i>{h(text)}</i>»")
    as_text = message.model_copy(update={"text": text}).as_(bot)
    aw = (await state.get_data()).get("awaiting") or {}
    handler = INPUT_HANDLERS.get(aw.get("kind", ""))
    if handler is not None:
        await handler(as_text, state, session, user, aw)
    else:
        await start_from_text(as_text, state, session, user, text)


@fallback.message()
async def on_other(message: Message) -> None:
    await message.answer("Не понял. Отправьте операцию текстом или воспользуйтесь меню. /help")
