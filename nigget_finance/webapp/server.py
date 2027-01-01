"""HTTP-сервер Mini App: статические файлы, /health для внешнего мониторинга и JSON API."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from aiogram import Bot
from aiohttp import web
from sqlalchemy import select, text

from ..config import get_settings
from ..db.models import User
from ..db.session import session_scope
from ..services.transactions import TxError
from . import api, media
from .auth import AuthError, telegram_id
from .keys import BOT, SESSION, TASKS, USER

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"

# скрипт Telegram — единственный внешний ресурс; встраивать страницу может только Telegram
CSP = ("default-src 'none'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
       "font-src 'self'; img-src 'self' data: blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors https://web.telegram.org https://*.telegram.org")

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


@web.middleware
async def headers(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        resp = await handler(request)
    except web.HTTPException as e:
        if not request.path.startswith("/api/"):
            raise
        resp = _error(e.status, "Не найдено." if e.status == 404 else "Запрос не принят.")
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    # после обновления бота телефон не должен показывать старую версию приложения
    resp.headers["Cache-Control"] = ("no-store" if request.path.startswith("/api/")
                                     else "public, max-age=604800" if request.path.endswith(".woff2")
                                     else "no-cache")
    return resp


@web.middleware
async def access(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Для /api/: подпись Telegram, белый список, сессия базы; ошибки — понятным текстом."""
    if not request.path.startswith("/api/"):
        return await handler(request)
    scheme, _, init_data = request.headers.get("Authorization", "").partition(" ")
    try:
        uid = telegram_id(init_data if scheme == "tma" else "", get_settings().bot_token)
    except AuthError as e:
        return _error(401, str(e))
    try:
        async with session_scope() as session:
            user = await session.scalar(select(User).where(User.telegram_id == uid))
            if user is None or not user.is_active:
                return _error(403, f"Доступ закрыт. Передайте администратору ваш Telegram ID: {uid}")
            request[SESSION], request[USER] = session, user
            return await handler(request)
    except (TxError, api.BadRequest) as e:
        return _error(400, str(e))
    except (web.HTTPException, asyncio.CancelledError):
        raise
    except Exception as e:  # noqa: BLE001
        from ..bot import alerts
        from ..bot.render import h

        log.exception("Ошибка в Mini App: %s %s", request.method, request.path)
        alerts.report_soon("Ошибка в приложении (Mini App).", e, f"Запрос: <code>{request.method} {h(request.path)}</code>")
        return _error(500, "Что-то пошло не так, действие не выполнено. Попробуйте ещё раз.")


async def index(_: web.Request) -> web.StreamResponse:
    return web.FileResponse(STATIC / "index.html")


async def health(_: web.Request) -> web.Response:
    """Для внешнего мониторинга: 200 — процесс жив и база отвечает."""
    try:
        async with session_scope() as s:
            await asyncio.wait_for(s.execute(text("select 1")), 5)
    except Exception:  # noqa: BLE001
        log.exception("/health: база не отвечает")
        return web.json_response({"status": "db_error"}, status=503)
    return web.json_response({"status": "ok"})


def build_app(bot: Bot | None) -> web.Application:
    app = web.Application(middlewares=[headers, access], client_max_size=64 * 1024)
    app[BOT] = bot
    app[TASKS] = set()
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.add_routes(api.routes)
    app.add_routes(media.routes)
    app.router.add_static("/static/", STATIC, append_version=False)

    async def finish(a: web.Application) -> None:
        if a[TASKS]:
            await asyncio.wait(a[TASKS], timeout=5)

    app.on_cleanup.append(finish)
    return app


async def start(bot: Bot) -> web.AppRunner | None:
    """Запускает сервер. Если порт занят, бот продолжает работать без приложения."""
    from ..bot import alerts

    runner = web.AppRunner(build_app(bot), access_log=None, shutdown_timeout=3)
    await runner.setup()
    port = get_settings().port
    try:
        await web.TCPSite(runner, "0.0.0.0", port).start()
    except OSError as e:
        log.exception("Mini App: порт %s недоступен", port)
        await runner.cleanup()
        await alerts.report("Приложение (Mini App) не запустилось, бот работает без него.", e)
        return None
    log.info("Mini App слушает порт %s, адрес: %s", port, get_settings().app_url or "не задан")
    return runner
