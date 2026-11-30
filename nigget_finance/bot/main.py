"""Точка входа: python -m nigget_finance.bot.main"""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from ..config import get_settings
from ..db.seed import seed
from ..db.session import init_engine, session_scope
from . import scheduler
from .handlers import cash, common, directories, ops, reports, settings
from .middlewares import AuthSessionMiddleware

COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="backdate", description="Операция задним числом"),
    BotCommand(command="find", description="Поиск операций"),
    BotCommand(command="cancel", description="Прервать ввод"),
    BotCommand(command="help", description="Помощь"),
    BotCommand(command="id", description="Мой Telegram ID"),
]


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    mw = AuthSessionMiddleware()
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    dp.include_routers(common.router, ops.router, cash.router, reports.router, directories.router, settings.router,
                       common.fallback)
    return dp


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = get_settings()
    if not cfg.bot_token:
        raise SystemExit("Не задан BOT_TOKEN (см. .env.example)")
    init_engine()
    async with session_scope() as s:
        await seed(s, cfg.admin_ids)
    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.set_my_commands(COMMANDS)
    dp = build_dispatcher()
    await scheduler.start(bot)
    logging.info("Nigget Finance запущен")
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
