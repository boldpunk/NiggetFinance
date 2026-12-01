"""Регулярные платежи: список, добавление, запись по напоминанию."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import RecurringPayment, User
from ...services import audit, recurring
from ...services.parser import parse_message
from ...services.transactions import load_directory
from ..flow import expect, on_input, stop_expect
from ..render import h
from ..ui import can_write, deny, grid, is_admin, kb, reply
from .ops import start_from_text

router = Router(name="recurring")


async def list_payments(event, session: AsyncSession, user: User) -> None:
    rows = await recurring.all_payments(session)
    lines = ["🔁 <b>Регулярные платежи</b>",
             "В нужный день утром бот напомнит и предложит записать операцию одной кнопкой.", ""]
    for r in rows:
        off = "" if r.is_active else " 🚫 выключен"
        lines.append(f"• {recurring.schedule_label(r)}: <code>{h(r.template)}</code>{off}")
    if not rows:
        lines.append("Пока нет. Например: аренда цеха 5-го числа или зарплата Охуну по пятницам.")
    buttons = [(r.template[:40], f"rec:item:{r.id}") for r in rows] if is_admin(user) else []
    extra = [[("➕ Добавить", "rec:add:0")]] if is_admin(user) else []
    await reply(event, "\n".join(lines), grid(buttons, 1, extra + [[("⬅️", "set:home")]]))


@router.callback_query(F.data.startswith("rec:"))
async def cb_rec(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    _, action, arg = cb.data.split(":", 2)  # type: ignore[union-attr]
    if action == "list":
        return await list_payments(cb, session, user)
    if action in ("go", "skip"):
        if not can_write(user):
            return await deny(cb)
        rp = await session.get(RecurringPayment, int(arg))
        if rp is None:
            return await cb.answer("Платёж не найден.", show_alert=True)
        if action == "skip":
            return await reply(cb, f"⏭ Пропущено: <code>{h(rp.template)}</code>")
        await cb.answer()
        # источник — сообщение-напоминание: повторное нажатие не создаст дубль
        return await start_from_text(cb.message, state, session, user, rp.template)  # type: ignore[arg-type]
    if not is_admin(user):
        return await deny(cb)
    if action == "add":
        await expect(state, "rec_add")
        return await reply(cb, "Новый регулярный платёж: <code>день; операция</code>\n"
                               "• <code>5; 5 000 000 сум аренда цеха</code> — каждое 5-е число\n"
                               "• <code>пт; 500$ Охун — зарплата</code> — каждую пятницу\n"
                               "Операция пишется так же, как обычное сообщение боту.", edit=False)
    rp = await session.get(RecurringPayment, int(arg))
    if rp is None:
        return await cb.answer("Платёж не найден.", show_alert=True)
    if action == "item":
        return await reply(cb, f"🔁 {recurring.schedule_label(rp)}\n<code>{h(rp.template)}</code>", kb([
            [("📝 Записать сейчас", f"rec:go:{rp.id}")],
            [("🚫 Выключить" if rp.is_active else "✅ Включить", f"rec:toggle:{rp.id}"),
             ("🗑 Удалить", f"rec:del:{rp.id}")],
            [("⬅️", "rec:list:0")],
        ]))
    if action == "toggle":
        rp.is_active = not rp.is_active
        await audit.log(session, user.id, "update", "recurring_payment", rp.id, after={"is_active": rp.is_active})
    elif action == "del":
        await audit.log(session, user.id, "delete", "recurring_payment", rp.id, before={"template": rp.template})
        await session.delete(rp)
    await session.flush()
    await list_payments(cb, session, user)


@on_input("rec_add")
async def input_add(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    text = message.text or ""
    try:
        _, _, template = recurring.parse_schedule(text)
    except ValueError as e:
        return await message.answer(f"⚠️ {e}")
    if not parse_message(template, await load_directory(session)).amounts:
        return await message.answer("⚠️ В операции нет суммы с валютой. Пример: <code>5; 5 000 000 сум аренда цеха</code>")
    rp = await recurring.create(session, text, user)
    await stop_expect(state)
    await session.commit()
    await message.answer(f"✅ Добавлено: {recurring.schedule_label(rp)} — <code>{h(rp.template)}</code>")
    await list_payments(message, session, user)
