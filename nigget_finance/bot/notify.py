"""Уведомления администраторам (владельцу): крупные расходы, правки и отмены, закрытие дня, недельный PDF.
Автор действия уведомление о своём действии не получает."""
from __future__ import annotations

import logging
from decimal import Decimal

from aiogram import Bot
from aiogram.types import BufferedInputFile, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Role, Transaction, TxType, User
from ..money import fmt_money
from ..services import settings as cfg
from ..services.analytics import tx_line
from .render import h
from .ui import chunks, kb

log = logging.getLogger(__name__)

DEFAULT_ALERT = {"USD": Decimal("1000"), "UZS": Decimal("10000000")}


async def admin_ids(session: AsyncSession, exclude_user_id: int | None = None) -> list[int]:
    rows = (await session.scalars(select(User).where(User.is_active.is_(True), User.notify.is_(True),
                                                     User.role == Role.ADMIN))).all()
    return [u.telegram_id for u in rows if u.id != exclude_user_id]


async def send(bot: Bot, chat_ids: list[int], text: str, markup: InlineKeyboardMarkup | None = None,
               document: tuple[bytes, str] | None = None) -> None:
    for cid in chat_ids:
        try:
            if document:
                await bot.send_document(cid, BufferedInputFile(document[0], document[1]), caption=text[:1000])
                continue
            parts = chunks(text)
            for i, part in enumerate(parts):
                await bot.send_message(cid, part, reply_markup=markup if i == len(parts) - 1 else None)
        except Exception as e:  # noqa: BLE001 — пользователь мог заблокировать бота
            log.warning("Не удалось отправить уведомление %s: %s", cid, e)


async def thresholds(session: AsyncSession) -> dict[str, Decimal]:
    out = {}
    for cur, default in DEFAULT_ALERT.items():
        try:
            out[cur] = Decimal(await cfg.get(session, f"alert_{cur.lower()}", str(default)))
        except Exception:  # noqa: BLE001
            out[cur] = default
    return out


def _who(user: User) -> str:
    return h(user.display)


async def on_saved(bot: Bot, session: AsyncSession, tx: Transaction, author: User) -> None:
    """Новый крупный расход: сумма в любой валюте не меньше порога."""
    if tx.type != TxType.EXPENSE:
        return
    limits = await thresholds(session)
    big = [i for i in tx.items if limits.get(i.currency) and i.amount >= limits[i.currency]]
    if not big:
        return
    ids = await admin_ids(session, exclude_user_id=author.id)
    if ids:
        await send(bot, ids, f"🔔 <b>Крупный расход</b> — записал {_who(author)}\n{tx_line(tx)}",
                   kb([[("Открыть операцию", f"tx:show:{tx.id}")]]))


async def on_changed(bot: Bot, session: AsyncSession, tx: Transaction, author: User, action: str,
                     reason: str = "") -> None:
    """Изменение или отмена операции — владелец видит любую правку, сделанную другим человеком."""
    ids = await admin_ids(session, exclude_user_id=author.id)
    if not ids:
        return
    title = "✏️ <b>Операция изменена</b>" if action == "update" else "❌ <b>Операция отменена</b>"
    text = f"{title} — {_who(author)}\n{tx_line(tx)}" + (f"\nПричина: {h(reason)}" if reason else "")
    await send(bot, ids, text, kb([[("История изменений", f"tx:hist:{tx.id}")]]))


async def on_day_closed(bot: Bot, session: AsyncSession, author: User, report_text: str) -> None:
    ids = await admin_ids(session, exclude_user_id=author.id)
    if ids:
        await send(bot, ids, f"🔒 <b>День закрыт</b> — {_who(author)}\n\n{report_text}")


def fmt_threshold(limits: dict[str, Decimal]) -> str:
    return " или ".join(fmt_money(v, c) for c, v in limits.items())
