"""Сверка с банковской выпиской: файл → счёт → что не записано в боте и чего нет в выписке."""
from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import Account, User
from ...money import fmt_money
from ...services import ledger, statements
from ...services.analytics import tx_line
from ...timeutil import fmt_date, today
from ..render import h
from ..ui import can_write, deny, grid, reply
from .ops import start_from_text

router = Router(name="statements")

STATEMENT_EXT = (".csv", ".xlsx", ".xlsm", ".xls")


def is_statement_file(message: Message) -> bool:
    doc = message.document
    name = (doc.file_name or "").lower() if doc else ""
    return bool(doc) and (name.endswith(STATEMENT_EXT) or (doc.mime_type or "") in (
        "text/csv", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"))


@router.callback_query(F.data == "stmt:start:0")
async def cb_start(cb: CallbackQuery, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    await reply(cb, "Отправьте файл выписки из банка — Excel (.xlsx) или CSV.\n"
                    "Бот сам найдёт столбцы даты, суммы и описания и сверит с операциями по выбранному счёту.",
                edit=False)


async def handle_statement_file(message: Message, state: FSMContext, session: AsyncSession, user: User, bot: Bot) -> None:
    if not can_write(user):
        return await deny(message)
    doc = message.document
    buf = await bot.download(doc)  # type: ignore[arg-type]
    try:
        rows = statements.parse_statement(buf.read(), doc.file_name or "statement.csv")  # type: ignore[union-attr]
    except statements.StatementError as e:
        return await message.answer(f"⚠️ {e}")
    except Exception:  # noqa: BLE001 — повреждённый или непонятный файл
        return await message.answer("⚠️ Не удалось прочитать файл. Сохраните выписку как .xlsx или .csv и пришлите снова.")
    rows = rows[:500]
    await state.update_data(statement=[r.to_dict() for r in rows])
    accounts = [a for a in await ledger.cash_accounts(session)]
    start, end = min(r.day for r in rows), max(r.day for r in rows)
    await message.answer(
        f"Выписка: <b>{len(rows)}</b> операций, {fmt_date(start)} — {fmt_date(end)}.\nПо какому счёту сверить?",
        reply_markup=grid([(f"{a.name} ({a.currency})", f"stmt:acc:{a.id}") for a in accounts], 1))


async def _rows(state: FSMContext) -> list[statements.StatementRow]:
    data = await state.get_data()
    return [statements.StatementRow.from_dict(x) for x in (data.get("statement") or [])]


@router.callback_query(F.data.startswith("stmt:acc:"))
async def cb_account(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    acc = await session.get(Account, int(cb.data.split(":")[2]))  # type: ignore[union-attr]
    rows = await _rows(state)
    if acc is None or not rows:
        return await cb.answer("Выписка устарела — пришлите файл ещё раз.", show_alert=True)
    res = await statements.reconcile(session, acc.id, rows)
    await state.update_data(statement_acc=acc.id)
    cur = acc.currency
    lines = [f"<b>Сверка с выпиской · {h(acc.name)}</b>", f"{fmt_date(res.start)} — {fmt_date(res.end)}", "",
             f"✅ Совпало: {len(res.matched)} из {len(rows)}"]
    buttons = []
    if res.missing_in_bot:
        lines += ["", f"<b>⚠️ Нет в боте: {len(res.missing_in_bot)}</b>"]
        for n, i in enumerate(res.missing_in_bot[:20], 1):
            r = rows[i]
            sign = "+" if r.amount > 0 else "−"
            lines.append(f"{n}. {r.day.strftime('%d.%m')} · {sign}{fmt_money(abs(r.amount), cur)} · {h(r.description)}")
            if can_write(user):
                buttons.append((f"📝 Записать {n}", f"stmt:add:{i}"))
        if len(res.missing_in_bot) > 20:
            lines.append(f"<i>и ещё {len(res.missing_in_bot) - 20}</i>")
    if res.missing_in_statement:
        lines += ["", f"<b>⚠️ Есть в боте, но нет в выписке: {len(res.missing_in_statement)}</b>"]
        lines += [tx_line(tx, with_date=True) + f"  /op_{tx.id}" for tx in res.missing_in_statement[:20]]
    if not res.missing_in_bot and not res.missing_in_statement:
        lines += ["", "Всё сходится: каждая строка выписки записана в боте."]
    await reply(cb, "\n".join(lines), grid(buttons, 3), edit=False)


@router.callback_query(F.data.startswith("stmt:add:"))
async def cb_add(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    i = int(cb.data.split(":")[2])  # type: ignore[union-attr]
    rows = await _rows(state)
    acc_id = (await state.get_data()).get("statement_acc")
    acc = await session.get(Account, acc_id) if acc_id else None
    if acc is None or i >= len(rows):
        return await cb.answer("Выписка устарела — пришлите файл ещё раз.", show_alert=True)
    r = rows[i]
    await cb.answer()
    # строка выписки → черновик: дата из выписки, счёт — сверяемый; повторное нажатие не создаст дубль
    await start_from_text(cb.message, state, session, user, statements.draft_text(r, acc.currency),  # type: ignore[arg-type]
                          op_date=r.day, backdated=r.day < today(), advance_accounts={acc.currency: acc.id},
                          source_line_base=1000 + i)
