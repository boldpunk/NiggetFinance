"""Точка входа: python -m nigget_finance.bot.main"""
from __future__ import annotations

import asyncio
import logging
import os
import ssl

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from aiogram.methods import GetUpdates
from aiogram.types import BotCommand, ErrorEvent, MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from ..config import get_settings
from ..db.seed import seed
from ..db.session import init_engine, session_scope
from ..webapp import server as webapp
from . import alerts, scheduler
from .handlers import advances, ask, cash, payroll, common, directories, objects, ops, recurring, reports, settings, statements
from .middlewares import AuthSessionMiddleware
from .render import h
from .storage import PostgresStorage

COMMANDS = [
    BotCommand(command="start", description="Главное меню"),
    BotCommand(command="app", description="Открыть приложение"),
    BotCommand(command="backdate", description="Операция задним числом"),
    BotCommand(command="find", description="Поиск операций"),
    BotCommand(command="ask", description="Вопрос о деньгах обычным языком"),
    BotCommand(command="cancel", description="Прервать ввод"),
    BotCommand(command="help", description="Помощь"),
    BotCommand(command="id", description="Мой Telegram ID"),
]


class EnvProxySession(AiohttpSession):
    """Сессия, учитывающая HTTPS_PROXY и SSL_CERT_FILE из окружения (серверы за прокси)."""

    def __init__(self) -> None:
        super().__init__()
        cafile = os.environ.get("SSL_CERT_FILE")
        if cafile and os.path.exists(cafile):
            self._connector_init["ssl"] = ssl.create_default_context(cafile=cafile)

    async def create_session(self):  # type: ignore[override]
        from aiohttp import ClientSession

        if self._should_reset_connector:
            await self.close()
        if self._session is None or self._session.closed:
            self._session = ClientSession(connector=self._connector_type(**self._connector_init), trust_env=True)
            self._should_reset_connector = False
        return self._session


class RetryOnNetworkError(BaseRequestMiddleware):
    """Обрыв соединения с Telegram («Connection reset by peer») — повторяем запрос, а не теряем ответ.
    Получение обновлений (GetUpdates) dispatcher повторяет сам."""

    def __init__(self, attempts: int = 3, delay: float = 0.5) -> None:
        self.attempts, self.delay = attempts, delay

    async def __call__(self, make_request, bot, method):  # type: ignore[override]
        if isinstance(method, GetUpdates):
            return await make_request(bot, method)
        for attempt in range(1, self.attempts + 1):
            try:
                return await make_request(bot, method)
            except TelegramNetworkError as e:
                if attempt == self.attempts:
                    raise
                logging.getLogger(__name__).warning("Сбой связи с Telegram (%s), повтор %s: %s",
                                                    type(method).__name__, attempt, e)
                await asyncio.sleep(self.delay * attempt)


def make_session() -> AiohttpSession:
    session = EnvProxySession() if os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") else AiohttpSession()
    session.middleware(RetryOnNetworkError())
    return session


TRANSIENT = (TelegramNetworkError, TelegramRetryAfter, TelegramServerError)


async def on_error(event: ErrorEvent) -> bool:
    """Непредвиденная ошибка: пишем в лог и говорим человеку, а не молчим."""
    logging.getLogger("nigget_finance.errors").error("Ошибка при обработке обновления", exc_info=event.exception)
    upd = event.update
    text = "⚠️ Что-то пошло не так, действие не выполнено. Попробуйте ещё раз или нажмите /cancel."
    try:
        if upd.callback_query:
            await upd.callback_query.answer(text[:190], show_alert=True)
        elif upd.message:
            await upd.message.answer(text)
    except Exception:  # noqa: BLE001
        pass
    who = upd.event.from_user if upd.message or upd.callback_query else None  # type: ignore[union-attr]
    what = (upd.callback_query.data if upd.callback_query else
            (upd.message.text or upd.message.caption or upd.message.content_type) if upd.message else "")
    context = (f"Кто: {h(who.full_name)}\n" if who else "") + (f"Действие: <code>{h(str(what)[:200])}</code>" if what else "")
    if isinstance(event.exception, TRANSIENT):
        return True  # временный сбой связи с Telegram — не ошибка бота, владельца не тревожим
    await alerts.report("Ошибка при обработке сообщения — человек увидел «Что-то пошло не так».",
                        event.exception, context)
    return True


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=PostgresStorage())
    dp.errors.register(on_error)
    mw = AuthSessionMiddleware()
    dp.message.outer_middleware(mw)
    dp.callback_query.outer_middleware(mw)
    dp.include_routers(common.router, ask.router, ops.router, cash.router, reports.router, directories.router, objects.router,
                       advances.router, payroll.router, recurring.router, statements.router, settings.router,
                       common.fallback)
    return dp


async def set_menu_button(bot: Bot, url: str) -> None:
    """Кнопка приложения слева от поля ввода. Нет адреса — обычное меню команд. Сбой не мешает запуску бота."""
    try:
        await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Касса", web_app=WebAppInfo(url=url)) if url
                                       else MenuButtonDefault())
    except Exception as e:  # noqa: BLE001
        logging.getLogger(__name__).warning("Не удалось настроить кнопку приложения: %s", e)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = get_settings()
    if not cfg.bot_token:
        raise SystemExit("Не задан BOT_TOKEN (см. .env.example)")
    init_engine()
    async with session_scope() as s:
        await seed(s, cfg.admin_ids)
    bot = Bot(cfg.bot_token, session=make_session(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    await bot.set_my_commands(COMMANDS)
    dp = build_dispatcher()
    alerts.init(bot)
    await alerts.mark_started()
    await scheduler.start(bot)
    runner = await webapp.start(bot)
    await set_menu_button(bot, cfg.app_url if runner else "")
    if os.environ.get("VERIFY_BACKUP_ON_START") == "1":
        # разовая проверка резервного копирования на сервере (результат — в логе)
        asyncio.get_running_loop().create_task(scheduler.backup_and_verify())
    logging.info("Nigget Finance запущен")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await alerts.mark_stopped()  # первым: на остановку Railway даёт 10 секунд
        if runner:
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
