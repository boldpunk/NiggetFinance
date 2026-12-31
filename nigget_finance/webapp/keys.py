"""Ключи, под которыми сервер передаёт обработчикам бота, сессию базы и пользователя."""
from __future__ import annotations

import asyncio

from aiogram import Bot
from aiohttp import web

BOT: web.AppKey[Bot | None] = web.AppKey("bot")
TASKS: web.AppKey[set[asyncio.Task]] = web.AppKey("tasks")
SESSION = "db_session"
USER = "user"
