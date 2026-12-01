"""Подотчёт: выдать деньги сотруднику на закупки, принять отчёт о расходах, вернуть остаток."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import Assembler, Employee, Transaction, TransactionItem, User
from ...money import fmt_money
from ...services import advances, audit
from ...services.analytics import tx_line
from ...services.parser import ACCOUNT_HINTS, extract_amounts, norm
from ...services.transactions import load_directory
from ..flow import expect, on_input, stop_expect
from ..render import h
from ..ui import BTN_ADVANCE, can_write, deny, grid, kb, reply
from .ops import show_draft

router = Router(name="advances")


def _bal(holder: advances.Holder) -> str:
    parts = [fmt_money(v, c) for c, v in holder.balance.items() if v]
    return " + ".join(parts) if parts else "0"


async def list_holders(event, session: AsyncSession, user: User) -> None:
    rows = await advances.holders(session, only_with_money=True)
    lines = ["💼 <b>Подотчёт — деньги на руках</b>",
             "Выдача под отчёт — не расход. Расходом станет то, о чём человек отчитается.", ""]
    lines += [f"• <b>{h(r.name)}</b>: {_bal(r)}" + (" ⚠️ перерасход" if any(v < 0 for v in r.balance.values()) else "")
              for r in rows] or ["Сейчас ни у кого нет денег под отчёт."]
    buttons = [(r.name, f"adv:{r.kind}:{r.id}") for r in rows]
    extra = [[("➕ Выдать под отчёт", "advgive:0")]] if can_write(user) else []
    await reply(event, "\n".join(lines), grid(buttons, 2, extra))


@router.message(F.text == BTN_ADVANCE)
async def menu_advance(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    await stop_expect(state)
    await list_holders(message, session, user)


@router.callback_query(F.data == "advlist:0")
async def cb_list(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    await list_holders(cb, session, user)


async def holder_card(event, session: AsyncSession, user: User, kind: str, pid: int, edit: bool = True) -> None:
    hl = await advances.holder(session, kind, pid)
    lines = [f"💼 <b>{h(hl.name)}</b> — подотчёт", f"На руках: <b>{_bal(hl)}</b>"]
    acc_ids = [a.id for a in hl.accounts.values()]
    if acc_ids:
        txs = (await session.scalars(
            select(Transaction).where(Transaction.id.in_(
                select(TransactionItem.transaction_id).where(TransactionItem.account_id.in_(acc_ids))))
            .order_by(Transaction.op_date.desc(), Transaction.id.desc()).limit(15))).unique().all()
        if txs:
            lines += ["", "<b>Последние движения</b>"] + [tx_line(t, with_date=True) + f"  /op_{t.id}" for t in txs]
    rows = []
    if can_write(user):
        rows = [[("🧾 Отчитаться о расходе", f"advrep:{kind}:{pid}")],
                [("↩️ Вернуть остаток", f"advret:{kind}:{pid}"), ("➕ Выдать ещё", f"advgp:{kind}:{pid}")]]
    rows.append([("⬅️ Подотчёт", "advlist:0")])
    await reply(event, "\n".join(lines), kb(rows), edit=edit)


@router.callback_query(F.data.startswith("adv:"))
async def cb_holder(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    _, kind, pid = cb.data.split(":")  # type: ignore[union-attr]
    await holder_card(cb, session, user, kind, int(pid))


@router.callback_query(F.data == "advgive:0")
async def cb_give(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    emps = (await session.scalars(select(Employee).where(Employee.is_active.is_(True)).order_by(Employee.name))).all()
    asms = (await session.scalars(select(Assembler).where(Assembler.is_active.is_(True)).order_by(Assembler.name))).all()
    buttons = [(f"👷 {e.name}", f"advgp:employee:{e.id}") for e in emps] + \
              [(f"🔧 {a.name}", f"advgp:assembler:{a.id}") for a in asms]
    await expect(state, "adv_new_person")
    await reply(cb, "Кому выдать деньги под отчёт? Выберите или напишите имя нового сотрудника:",
                grid(buttons[:40], 2, [[("⬅️", "advlist:0")]]), edit=False)


@on_input("adv_new_person")
async def input_new_person(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    name = " ".join((message.text or "").split())[:200]
    if not name:
        return await message.answer("Напишите имя.")
    emp = await session.scalar(select(Employee).where(func.lower(Employee.name) == name.lower()))
    if emp is None:
        emp = Employee(name=name[:1].upper() + name[1:])
        session.add(emp)
        await session.flush()
        await audit.log(session, user.id, "create", "employee", emp.id, after={"name": emp.name})
    await _ask_amount(message, state, "employee", emp.id, emp.name)


async def _ask_amount(event, state: FSMContext, kind: str, pid: int, name: str) -> None:
    await expect(state, "adv_issue", pkind=kind, pid=pid)
    await reply(event, f"Сколько выдать <b>{h(name)}</b> под отчёт? Например <code>2 000 000 сум</code> или "
                       "<code>300$ (карта)</code>", edit=False)


@router.callback_query(F.data.startswith("advgp:"))
async def cb_give_person(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    _, kind, pid = cb.data.split(":")  # type: ignore[union-attr]
    await _ask_amount(cb, state, kind, int(pid), await advances.person_name(session, kind, int(pid)))


def _hint(text: str) -> str | None:
    words = {norm(w) for w in text.replace("(", " ").replace(")", " ").split()}
    return next((kind for kind, ws in ACCOUNT_HINTS.items() if words & ws), None)


@on_input("adv_issue")
async def input_issue(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    text = message.text or ""
    amounts, _ = extract_amounts(text)
    if len(amounts) != 1:
        return await message.answer("Укажите одну сумму с валютой: <code>2 000 000 сум</code> или <code>300$</code>")
    a = amounts[0]
    try:
        d = await advances.issue_draft(session, aw["pkind"], aw["pid"], a.amount, a.currency, user, _hint(text))  # type: ignore[arg-type]
    except ValueError as e:
        return await message.answer(f"⚠️ {e}")
    await stop_expect(state)
    await session.commit()
    await show_draft(message, state, session, f"a{message.message_id}", d, await load_directory(session))


@router.callback_query(F.data.startswith("advrep:"))
async def cb_report(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    _, kind, pid = cb.data.split(":")  # type: ignore[union-attr]
    hl = await advances.holder(session, kind, int(pid))
    if not hl.accounts:
        return await cb.answer("У этого человека нет денег под отчёт.", show_alert=True)
    await expect(state, "new_op", forced_type="expense",
                 advance_accounts={cur: acc.id for cur, acc in hl.accounts.items()})
    await reply(cb, f"🧾 Отчёт <b>{h(hl.name)}</b> (на руках {_bal(hl)}).\n"
                    "Что купил и кому заплатил — как обычную операцию, можно несколькими строками:\n"
                    "<code>450 000 сум Aluframe — Селхоз</code>\n<code>80 000 сум такси</code>\n"
                    "Расход спишется с его подотчёта, а не из кассы.", edit=False)


@router.callback_query(F.data.startswith("advret:"))
async def cb_return(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    parts = cb.data.split(":")  # type: ignore[union-attr]
    kind, pid = parts[1], int(parts[2])
    hl = await advances.holder(session, kind, pid)
    left = {c: v for c, v in hl.balance.items() if v > 0}
    if not left:
        return await cb.answer("Остатка на руках нет.", show_alert=True)
    if len(parts) > 3:  # вернуть весь остаток в выбранной валюте
        cur = parts[3]
        d = await advances.return_draft(session, kind, pid, left[cur], cur)
        return await show_draft(cb, state, session, f"r{cb.message.message_id}", d, await load_directory(session))  # type: ignore[union-attr]
    await expect(state, "adv_return", pkind=kind, pid=pid)
    buttons = [(f"Весь остаток: {fmt_money(v, c)}", f"advret:{kind}:{pid}:{c}") for c, v in left.items()]
    await reply(cb, f"Сколько <b>{h(hl.name)}</b> вернул в кассу? Нажмите кнопку или введите сумму:",
                grid(buttons, 1), edit=False)


@on_input("adv_return")
async def input_return(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    amounts, _ = extract_amounts(message.text or "")
    if len(amounts) != 1:
        return await message.answer("Укажите одну сумму с валютой: <code>500 000 сум</code> или <code>50$</code>")
    a = amounts[0]
    try:
        d = await advances.return_draft(session, aw["pkind"], aw["pid"], a.amount, a.currency)  # type: ignore[arg-type]
    except ValueError as e:
        return await message.answer(f"⚠️ {e}")
    await stop_expect(state)
    await show_draft(message, state, session, f"r{message.message_id}", d, await load_directory(session))
