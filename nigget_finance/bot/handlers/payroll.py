"""Зарплатная ведомость: оклад, выплачено, осталось — и выплата остатка в одно нажатие."""
from __future__ import annotations

from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import Employee, User
from ...money import ZERO, fmt_money, fmt_number
from ...services import payroll
from ...services.parser import extract_amounts, parse_message
from ...services.transactions import load_directory
from ...timeutil import today
from ..flow import expect, on_input, stop_expect
from ..render import h
from ..ui import can_write, deny, is_admin, kb, reply

router = Router(name="payroll")


def salary_text(e: Employee) -> str:
    parts = [fmt_money(v, c) for c in ("USD", "UZS") if (v := e.salary(c))]
    return " + ".join(parts) if parts else "не задан"


@router.callback_query(F.data.startswith("pay:"))
async def cb_sheet(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    shift = max(-24, min(0, int(cb.data.split(":")[1])))  # type: ignore[union-attr]
    text, sh = await payroll.sheet_text(session, shift)
    rows = []
    if can_write(user) and shift == 0:
        for r in sh.rows:
            for cur in r.currencies:
                if r.salary.get(cur) and r.left(cur) > 0:
                    rows.append([(f"💸 {r.employee.name[:24]} — {fmt_money(r.left(cur), cur)}",
                                  f"payout:{r.employee.id}:{cur}")])
    nav = [("◀️ Прошлый месяц", f"pay:{shift - 1}")] + ([("Следующий ▶️", f"pay:{shift + 1}")] if shift < 0 else [])
    await reply(cb, text, kb(rows[:20] + [nav]), edit=False)


@router.callback_query(F.data.startswith("payout:"))
async def cb_payout(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    """Готовит операцию «зарплата — остаток за месяц»; сумму можно поправить до подтверждения."""
    if not can_write(user):
        return await deny(cb)
    from .ops import show_draft

    _, eid, cur = cb.data.split(":")  # type: ignore[union-attr]
    e = await session.get(Employee, int(eid))
    if e is None:
        return await cb.answer("Сотрудник не найден.", show_alert=True)
    start, end = payroll.month_bounds(today())
    row = next((r for r in (await payroll.sheet(session, start, end)).rows if r.employee.id == e.id), None)
    left = row.left(cur) if row else ZERO
    if left <= 0:
        return await cb.answer("Этому сотруднику за месяц уже всё выплачено.", show_alert=True)
    amount = f"{fmt_number(left)}$" if cur == "USD" else f"{fmt_number(left)} сум"
    directory = await load_directory(session)
    d = parse_message(f"{amount} {e.name} зарплата", directory, forced_group="salary")
    d.counterparty_kind, d.counterparty_id, d.counterparty_name = "employee", e.id, e.name
    d.op_date = today()
    await cb.answer()
    await show_draft(cb.message, state, session, f"pay{cb.message.message_id}_{e.id}{cur}", d, directory)  # type: ignore[union-attr, arg-type]


@router.callback_query(F.data.startswith("sal:"))
async def cb_salary(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not is_admin(user):
        return await deny(cb)
    e = await session.get(Employee, int(cb.data.split(":")[1]))  # type: ignore[union-attr]
    if e is None:
        return await cb.answer("Не найдено.", show_alert=True)
    await expect(state, "salary", eid=e.id)
    await reply(cb, f"Оклад «{h(e.name)}» в месяц (сейчас: {salary_text(e)}).\n"
                    "Например: <code>500$</code>, <code>6 000 000 сум</code> или <code>300$ + 2 000 000 сум</code>. "
                    "«-» — убрать оклад.", edit=False)


@on_input("salary")
async def input_salary(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    e = await session.get(Employee, aw["eid"])
    if e is None:
        await stop_expect(state)
        return await message.answer("Сотрудник не найден.")
    text = (message.text or "").strip()
    usd = uzs = None
    if text != "-":
        amounts, _ = extract_amounts(text)
        found: dict[str, Decimal] = {}
        for a in amounts:
            if a.currency:
                found[a.currency] = found.get(a.currency, ZERO) + a.amount
        if not found:
            return await message.answer("Не нашёл сумму с валютой. Например: <code>500$</code> или <code>6 000 000 сум</code>.")
        usd, uzs = found.get("USD"), found.get("UZS")
    await payroll.set_salary(session, e, user, usd, uzs)
    await stop_expect(state)
    await session.commit()
    await message.answer(f"✅ Оклад «{h(e.name)}»: {salary_text(e)}.",
                         reply_markup=kb([[("📋 Ведомость за месяц", "pay:0")]]))
