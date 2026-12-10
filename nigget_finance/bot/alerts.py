"""Оповещения владельца о сбоях: ошибка в обработке сообщения, упавшая задача по расписанию,
перезапуск после аварийной остановки. Одинаковые сбои — не чаще раза в 10 минут."""
from __future__ import annotations

import asyncio
import logging
import time
import traceback

from aiogram import Bot

from ..db.session import session_scope
from ..services import settings as cfg
from ..timeutil import fmt_dt, now
from .render import h

log = logging.getLogger(__name__)

THROTTLE_SECONDS = 600
RUNNING_KEY = "bot_running_since"

_bot: Bot | None = None
_last: dict[str, float] = {}
_tasks: set[asyncio.Task] = set()


def init(bot: Bot) -> None:
    global _bot
    _bot = bot
    _last.clear()


def _where(exc: BaseException) -> str:
    """Последний кадр из кода бота — чтобы по сообщению было понятно, где сломалось."""
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if "nigget_finance" in f.filename]
    if not frames:
        return ""
    f = frames[-1]
    return f"{f.filename.split('nigget_finance/')[-1]}:{f.lineno} ({f.name})"


async def _admins() -> list[int]:
    from .notify import admin_ids

    async with session_scope() as s:
        return await admin_ids(s)


async def report(title: str, exc: BaseException | None = None, context: str = "", key: str | None = None) -> bool:
    """Шлёт администраторам сообщение о сбое. Возвращает False, если сработало ограничение частоты."""
    where = _where(exc) if exc else ""
    key = key or f"{title}|{type(exc).__name__ if exc else ''}|{where}"
    t = time.monotonic()
    if t - _last.get(key, -THROTTLE_SECONDS) < THROTTLE_SECONDS:
        return False
    _last[key] = t
    if _bot is None:
        return False
    lines = [f"🚨 <b>Сбой в боте</b> · {fmt_dt(now())}", h(title)]
    if exc is not None:
        lines.append(f"<code>{h(type(exc).__name__)}: {h(str(exc)[:300])}</code>")
    if where:
        lines.append(f"Где: <code>{h(where)}</code>")
    if context:
        lines.append(context)
    lines.append("<i>Подробности — в логах Railway. Повторы этой ошибки 10 минут не присылаю.</i>")
    try:
        chat_ids = await _admins()
    except Exception:  # noqa: BLE001 — база недоступна: хотя бы лог
        log.exception("Не удалось получить список администраторов для оповещения")
        return False
    for cid in chat_ids:
        try:
            await _bot.send_message(cid, "\n".join(lines))
        except Exception as e:  # noqa: BLE001
            log.warning("Не удалось отправить оповещение о сбое %s: %s", cid, e)
    return True


def report_soon(title: str, exc: BaseException | None = None, context: str = "") -> None:
    """Из синхронного кода (слушатель планировщика): отправка в фоне."""
    try:
        task = asyncio.get_running_loop().create_task(report(title, exc, context))
    except RuntimeError:
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def mark_started() -> None:
    """При старте: если прошлый запуск не завершился штатно — сообщаем владельцу."""
    async with session_scope() as s:
        prev = await cfg.get(s, RUNNING_KEY, "")
        await cfg.set_value(s, RUNNING_KEY, now().isoformat())
    if prev:
        await report("Бот перезапустился после аварийной остановки (предыдущий запуск не завершился штатно). "
                     "Сейчас снова работает.", key="restart")


async def mark_stopped() -> None:
    async with session_scope() as s:
        await cfg.set_value(s, RUNNING_KEY, "")
