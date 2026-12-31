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
from ...timeutil import fmt_date, today
from ..flow import INPUT_HANDLERS, Input, stop_expect
from ..render import h
from ..ui import MENU_BUTTONS, app_kb, can_write, main_menu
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
    "• Можно отправить голосовое на узбекском или русском: «Аброр акага 500$ ойлик бердим». "
    "Несколько операций в одном голосовом — через «яна» / «и ещё».\n"
    "• Несколько строк в одном сообщении — несколько операций.\n"
    "• Фото чека с подписью — операция с прикреплённым фото.\n"
    "• «Выдал Охуну 2 млн сум под отчёт» — выдача под отчёт (💼 Подотчёт).\n\n"
    "<b>Разделы</b>\n"
    "🏗 Объекты — прибыль по каждому заказу, договор и долг клиента\n"
    "💼 Подотчёт — деньги на руках у сотрудников, их отчёты и возвраты\n"
    "⚙️ Настройки → Регулярные платежи — напоминания об аренде и зарплатах по графику\n\n"
    "<b>Команды</b>\n"
    "/app — приложение: касса, запись, объекты, отчёты\n"
    "/backdate — запись задним числом\n"
    "/op_123 — открыть операцию №123\n"
    "/find текст — поиск операций\n"
    "Вопрос обычным языком: «Сколько потратили на BYD в этом месяце?» — текстом или голосом\n"
    "/cancel — прервать текущий ввод\n"
    "/id — ваш Telegram ID"
)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, user: User) -> None:
    await stop_expect(state)
    from ..ui import MENU_VERSION

    await state.update_data(menu_v=MENU_VERSION)
    await message.answer(
        f"Здравствуйте, {h(user.display)}! Роль: {ROLE_LABEL[Role(user.role)]}.\n\n" + HELP,
        reply_markup=main_menu(),
    )
    if markup := app_kb():
        await message.answer(APP_TEXT, reply_markup=markup)


APP_TEXT = "📱 <b>Приложение</b>: касса, запись операций, объекты и отчёты на одном экране."


@router.message(Command("app"))
async def cmd_app(message: Message, state: FSMContext) -> None:
    await stop_expect(state)
    markup = app_kb()
    await message.answer(APP_TEXT if markup else "Приложение ещё не подключено: у бота не задан адрес (WEBAPP_URL).",
                         reply_markup=markup)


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


async def take_pending_files(state: FSMContext) -> list[dict] | None:
    """Фото без подписи, присланные до текста операции, — прикрепятся к ней."""
    data = await state.get_data()
    files = data.get("pending_files") or None
    if files:
        await state.update_data(pending_files=[])
    return files


@fallback.message(F.text, ~F.text.startswith("/"))
async def on_text(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    from ...services.ask import is_question
    from .ask import answer_question

    if is_question(message.text or "") and message.reply_to_message is None:
        return await answer_question(message, session, message.text or "")
    if not can_write(user):
        await message.answer("У вас доступ только для просмотра отчётов и остатков.")
        return
    rt = message.reply_to_message
    if rt is not None and rt.from_user is not None and rt.from_user.is_bot:
        from ...services.corrections import tx_id_from
        from .ops import correct_by_reply

        tx_id = tx_id_from(rt.text or rt.caption)
        if tx_id is not None:
            return await correct_by_reply(message, state, session, user, tx_id)
    await start_from_text(message, state, session, user, message.text or "",
                          attachments=await take_pending_files(state))


def _file_of(message: Message) -> dict | None:
    if message.photo:
        p = message.photo[-1]  # самый крупный размер
        return {"file_id": p.file_id, "file_unique_id": p.file_unique_id, "kind": "photo"}
    doc = message.document
    if doc and ((doc.mime_type or "").startswith("image/") or doc.mime_type == "application/pdf"):
        return {"file_id": doc.file_id, "file_unique_id": doc.file_unique_id, "kind": "document"}
    return None


async def _from_receipt(message: Message, state: FSMContext, session: AsyncSession, user: User, bot: Bot,
                        f: dict) -> bool:
    """Фото чека без подписи: читаем сумму и продавца и готовим операцию с этим фото.
    False — не чек или прочитать не удалось (тогда фото ждёт текст операции, как раньше)."""
    from ...services import llm, receipts

    mime = "image/jpeg" if f["kind"] == "photo" else (message.document.mime_type or "")  # type: ignore[union-attr]
    if not mime.startswith("image/"):
        return False
    status = await message.answer("🧾 Читаю чек…")
    try:
        buf = await bot.download(f["file_id"])
        r = await receipts.read(buf.read(), mime)  # type: ignore[union-attr]
    except llm.LLMError:
        await status.delete()
        return False
    if r is None:
        await status.edit_text("🧾 На фото не нашёл итоговую сумму.")
        return False
    note = ""
    if r.day and r.day != today():
        note = f"\nДата на чеке: {fmt_date(r.day)} — если операция не сегодняшняя, запишите её через /backdate."
    await status.edit_text(f"🧾 С чека: «<i>{h(r.as_text())}</i>»{note}")
    await start_from_text(message, state, session, user, r.as_text(), attachments=[f])
    return True


@fallback.message(F.photo | F.document)
async def on_photo(message: Message, state: FSMContext, session: AsyncSession, user: User, bot: Bot) -> None:
    """Фото чека: с подписью — операция по подписи с прикреплённым фото; без подписи — ждём текст операции.
    Файл .xlsx / .csv — банковская выписка для сверки."""
    from .statements import handle_statement_file, is_statement_file

    if is_statement_file(message):
        return await handle_statement_file(message, state, session, user, bot)
    f = _file_of(message)
    if f is None:
        return await message.answer("Принимаю фото и PDF чеков, а также выписки банка (.xlsx, .csv).")
    if not can_write(user):
        return await message.answer("У вас доступ только для просмотра отчётов и остатков.")
    data = await state.get_data()
    aw = data.get("awaiting") or {}
    if aw.get("kind") == "attach_file":  # прикрепить к уже сохранённой операции
        from ...db.models import Transaction, TransactionFile
        from ...services import audit

        tx = await session.get(Transaction, aw["tx_id"])
        if tx is None:
            await stop_expect(state)
            return await message.answer("Операция не найдена.")
        tx.files.append(TransactionFile(file_id=f["file_id"], file_unique_id=f["file_unique_id"], kind=f["kind"],
                                        author_id=user.id))
        await session.flush()
        await audit.log(session, user.id, "attach_file", "transaction", tx.id, after={"kind": f["kind"]})
        await stop_expect(state)
        return await message.answer(f"📎 Фото прикреплено к операции #{tx.id} (всего {len(tx.files)}).")
    groups = dict(data.get("media_groups") or {})
    if message.caption:
        await start_from_text(message, state, session, user, message.caption, attachments=[f])
        if message.media_group_id:
            groups[message.media_group_id] = str(message.message_id)
            await state.update_data(media_groups=dict(list(groups.items())[-10:]))
        return
    if message.media_group_id and message.media_group_id in groups:  # остальные фото альбома — к той же операции
        from ..flow import get_draft, put_draft

        did = groups[message.media_group_id]
        d = await get_draft(state, did)
        if d is not None:
            d.attachments.append(f)
            await put_draft(state, did, d)
            return
    if not message.media_group_id and await _from_receipt(message, state, session, user, bot, f):
        return
    pending = list(data.get("pending_files") or []) + [f]
    await state.update_data(pending_files=pending[-10:])
    if len(pending) == 1:
        await message.answer("📎 Фото получено. Напишите операцию (например <code>450 000 сум Aluframe — Селхоз</code>) "
                             "— фото прикрепится к ней. Чтобы прикрепить к уже записанной операции, откройте её "
                             "(<code>/op_123</code>) и нажмите «📎 Прикрепить фото».")


@fallback.message(F.voice | F.audio | F.video_note)
async def on_voice(message: Message, state: FSMContext, session: AsyncSession, user: User, bot: Bot) -> None:
    """Голосовое → OpenAI Speech-to-Text → тот же разбор, что и для текста (с подтверждением).
    Вопрос голосом («Сколько потратили на BYD?») — ответ по базе."""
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
    from ...services.ask import is_question
    from .ask import answer_question

    aw = (await state.get_data()).get("awaiting") or {}
    if not aw and is_question(text):
        return await answer_question(message, session, text)
    if not can_write(user):
        await message.answer("У вас доступ только для просмотра отчётов и остатков.")
        return
    from ...services.parser import split_spoken
    as_text = message.model_copy(update={"text": text}).as_(bot)
    aw = (await state.get_data()).get("awaiting") or {}
    handler = INPUT_HANDLERS.get(aw.get("kind", ""))
    if handler is not None:
        await handler(as_text, state, session, user, aw)
    else:
        # несколько операций в одном голосовом — каждая отдельной строкой
        await start_from_text(as_text, state, session, user, "\n".join(split_spoken(text)),
                              attachments=await take_pending_files(state))


@fallback.message()
async def on_other(message: Message) -> None:
    await message.answer("Не понял. Отправьте операцию текстом или воспользуйтесь меню. /help")
