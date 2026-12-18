"""Вопросы боту обычным языком (текстом или голосом) и команда /ask."""
from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ...services import ask, llm
from ..render import h
from ..ui import chunks

router = Router(name="ask")


async def answer_question(message: Message, session: AsyncSession, text: str) -> None:
    status = await message.answer("🔎 Считаю…")
    try:
        q = await ask.parse_question(session, text)
        result = await ask.answer(session, q)
    except llm.LLMNotConfigured:
        return await status.edit_text("⚠️ Вопросы боту не настроены: нужен API-ключ OpenAI (OPENAI_API_KEY).")
    except llm.LLMError as e:
        return await status.edit_text(f"⚠️ Не получилось разобрать вопрос: {h(str(e))[:300]}\n"
                                      "Посмотрите в «📑 Отчёты» или «📈 Аналитика».")
    parts = chunks(result)
    await status.edit_text(parts[0])
    for part in parts[1:]:
        await message.answer(part)


@router.message(Command("ask"))
async def cmd_ask(message: Message, command: CommandObject, session: AsyncSession) -> None:
    if not command.args:
        return await message.answer("Спросите что угодно о деньгах, например:\n"
                                    "<code>/ask сколько потратили на BYD в этом месяце</code>\n"
                                    "Можно и без /ask — просто напишите или скажите вопрос со знаком «?».")
    await answer_question(message, session, command.args)
