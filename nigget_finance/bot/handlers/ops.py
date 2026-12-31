"""Ввод операций: текст → распознавание → уточнения → подтверждение → сохранение.
Также карточка операции: изменение, отмена, история, привязка к долгу."""
from __future__ import annotations

import re
from datetime import timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import Transaction, TxStatus, User
from ...money import fmt_money
from ...services import debts, ledger
from ...services.analytics import tx_line
from ...services.draft import TxDraft
from ...services.parser import Directory, parse_message
from ...services.resolver import apply_answer, next_question
from ...services.transactions import (
    TxError,
    can_edit,
    cancel_transaction,
    check_negative,
    draft_from_tx,
    find_duplicates,
    get_cash_day,
    is_day_closed,
    load_directory,
    save_draft,
    update_from_draft,
)
from ...timeutil import fmt_date, now, parse_date, today
from ..flow import drop_draft, expect, get_draft, on_input, put_draft, stop_expect
from ..render import draft_card, h, tx_card, tx_history
from ..ui import BTN_EXPENSE, BTN_INCOME, can_write, deny, grid, kb, reply

router = Router(name="ops")

EXAMPLES = (
    "<code>500$ Охун — зарплата</code>\n"
    "<code>300$ + 450 000 сум Aluframe — Селхоз</code>\n"
    "<code>12000000 сум мягкий аванс — Селхоз</code>\n"
    "<code>2400000 сум Бунёд ака (картадан)</code>\n"
    "<code>+5 000 000 сум пополнение кассы</code>"
)


# ----------------------------------------------------------------- показ черновика


async def show_draft(
    event: Message | CallbackQuery, state: FSMContext, session: AsyncSession, did: str, d: TxDraft,
    directory: Directory | None = None,
) -> None:
    directory = directory or await load_directory(session)
    q = next_question(d, directory)
    await put_draft(state, did, d)
    cancel_row = [("❌ Отмена", f"dx:{did}")]
    if q is not None:
        buttons = [(label, f"q:{did}:{q.key}:{value}") for value, label in q.options]
        if q.free_text:
            await expect(state, "draft_answer", did=did, key=q.key)
        text = q.text
        if d.amounts or d.counterparty_name or d.object:
            text = draft_card(d, directory) + "\n\n❓ " + q.text
        await reply(event, text, grid(buttons, q.columns, [cancel_row]))
        return

    aw = (await state.get_data()).get("awaiting") or {}
    if aw.get("did") == did:
        await stop_expect(state)
    negative = await check_negative(session, d)
    dups = await find_duplicates(session, d)
    closed = await is_day_closed(session, d.op_date or today())
    if closed and not d.is_backdated and not d.edit_tx_id:
        await drop_draft(state, did)
        await reply(event, f"🔒 День {fmt_date(d.op_date or today())} закрыт. Для записи задним числом используйте "
                           "/backdate (остатки будут пересчитаны), либо попросите администратора открыть день заново.")
        return
    accrual_text = ""
    if d.accrual_id:
        rows = [r for r in await debts.list_debts(session, d.counterparty_id, only_open=False) if r.accrual.id == d.accrual_id]
        if rows:
            r = rows[0]
            accrual_text = (f"#{r.accrual.id} от {fmt_date(r.accrual.accrual_date)}, остаток долга "
                            f"{fmt_money(r.remaining, r.accrual.currency)}")
    text = draft_card(d, directory, negative=negative, duplicates=dups, day_closed=closed, accrual_text=accrual_text)
    ok_label = "⚠️ Подтвердить всё равно" if (negative or dups) else "✅ Подтвердить"
    rows = [[(ok_label, f"dok:{did}")], [("✏️ Изменить", f"ded:{did}"), ("❌ Отмена", f"dx:{did}")]]
    if d.type == "expense" and d.counterparty_kind == "partner" and d.counterparty_id and not d.accrual_id:
        if await debts.list_debts(session, d.counterparty_id):
            rows.insert(1, [("🔗 Зачесть в долг партнёру", f"dacc:{did}")])
    await reply(event, text, kb(rows))


# ----------------------------------------------------------------- ввод текста


ADVANCE_RX = re.compile(r"под\s*отч[её]т|подотч[её]т|hisobot\s*uchun|ҳисобот\s*учун|хисобот\s*учун", re.IGNORECASE)


async def _issue_from_text(message: Message, state: FSMContext, session: AsyncSession, user: User, text: str,
                           directory) -> bool:
    """«Выдал Охуну 2 млн сум под отчёт» → черновик выдачи под отчёт. False — не похоже, обработать как обычно."""
    from ...services import advances

    d = parse_message(ADVANCE_RX.sub(" ", text), directory)
    if len(d.amounts) != 1 or not d.amounts[0].currency:
        return False
    if d.counterparty_kind in ("employee", "assembler") and d.counterparty_id:
        a = d.amounts[0]
        try:
            draft = await advances.issue_draft(session, d.counterparty_kind, d.counterparty_id, a.amount, a.currency,
                                               user, a.account_hint)
        except ValueError as e:
            await message.answer(f"⚠️ {e}")
            return True
        await session.commit()
        await show_draft(message, state, session, f"a{message.message_id}", draft, await load_directory(session))
        return True
    await message.answer("💼 Похоже на выдачу под отчёт, но я не понял, кому. Выберите человека:",
                         reply_markup=kb([[("➕ Выдать под отчёт", "advgive:0")]]))
    return True


def split_operations(text: str) -> list[str]:
    """Многострочное сообщение: каждая строка с суммой — отдельная операция.
    Строки без цифр приклеиваются к предыдущей (как продолжение/примечание)."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return [text.strip()]
    ops: list[str] = []
    for ln in lines:
        if re.search(r"\d", ln) or not ops:
            ops.append(ln)
        else:
            ops[-1] += " " + ln
    return ops


async def start_from_text(
    message: Message, state: FSMContext, session: AsyncSession, user: User, text: str,
    *, forced_type: str | None = None, forced_group: str | None = None, forced_category_id: int | None = None,
    op_date=None, backdated: bool = False, preset_object: str | None = None,
    advance_accounts: dict[str, int] | None = None, attachments: list[dict] | None = None,
    source_line_base: int = 0,
) -> None:
    """preset_object — объект по умолчанию (оплата из карточки объекта); advance_accounts — {валюта: счёт}
    подотчёта (сотрудник отчитывается); attachments — фото чеков, которые прикрепятся к операции."""
    directory = await load_directory(session)
    if not advance_accounts and ADVANCE_RX.search(text) and await _issue_from_text(message, state, session, user,
                                                                                   text, directory):
        return
    parts = split_operations(text)
    shown = 0
    for i, part in enumerate(parts):
        d = parse_message(part, directory, forced_type=forced_type, forced_group=forced_group,
                          forced_category_id=forced_category_id)
        if d.type == "transfer":
            await message.answer(f"🔁 «{h(part)}» — для перевода между счетами воспользуйтесь мастером перевода:",
                                 reply_markup=kb([[("🔁 Перевод между счетами", "trf:start")]]))
            continue
        if not d.amounts and not (forced_type or forced_group):
            if len(parts) == 1:
                await message.answer("🤔 Не нашёл сумму в сообщении. Примеры:\n" + EXAMPLES)
            else:
                await message.answer(f"🤔 Строка «{h(part)}»: не нашёл сумму, пропускаю.")
            continue
        if preset_object and not d.object:
            d.object = preset_object
        if advance_accounts:
            missing = [a.currency for a in d.amounts if a.currency and a.currency not in advance_accounts]
            if missing:
                await message.answer(f"⚠️ «{h(part)}»: под отчёт не выдавали {', '.join(sorted(set(missing)))}. "
                                     "Укажите сумму в валюте подотчёта.")
                continue
            for a in d.amounts:
                if a.currency in advance_accounts:
                    a.account_id = advance_accounts[a.currency]
                    a.account_hint = None
        if attachments and i == 0:
            d.attachments = list(attachments)
        d.source_chat_id = message.chat.id
        d.source_message_id = message.message_id
        d.source_line = source_line_base + i
        d.op_date = op_date or today()
        d.is_backdated = backdated
        did = str(message.message_id) if len(parts) == 1 else f"{message.message_id}_{i}"
        await show_draft(message, state, session, did, d, directory)
        shown += 1
    if shown > 1:
        await message.answer(
            f"📋 Из сообщения распознано операций: <b>{shown}</b>. Ответьте на вопросы в карточках выше "
            "или подтвердите сразу все готовые.",
            reply_markup=kb([[("✅ Подтвердить все готовые", f"dall:{message.message_id}")]]),
        )


@router.message(F.text == BTN_EXPENSE)
async def menu_expense(message: Message, state: FSMContext, user: User) -> None:
    if not can_write(user):
        return await deny(message)
    await stop_expect(state)
    await message.answer(
        "Отправьте расход одним сообщением, например:\n" + EXAMPLES.split("\n<code>+")[0]
        + "\n\nили выберите категорию:",
        reply_markup=grid([("👷 Зарплата", "new:expense:salary"), ("🤝 Партнёры", "new:expense:partner"),
                           ("🔧 Сборщики", "new:expense:assembler"), ("📦 Прочие расходы", "new:expense:other")], 2),
    )


@router.message(F.text == BTN_INCOME)
async def menu_income(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(message)
    await stop_expect(state)
    directory = await load_directory(session)
    cats = directory.categories_of("income")
    await message.answer(
        "Отправьте приход, например: <code>+5 000 000 сум пополнение кассы</code>\nили выберите тип поступления:",
        reply_markup=grid([(c.name, f"new:income:{c.id}") for c in cats], 1),
    )


@router.callback_query(F.data.startswith("new:"))
async def cb_new(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    _, type_, arg = cb.data.split(":", 2)  # type: ignore[union-attr]
    params: dict = {"forced_type": type_}
    if type_ == "expense":
        params["forced_group"] = arg
        hint = {"salary": "Сумма и имя сотрудника, например: <code>500$ Охун</code>",
                "partner": "Сумма, партнёр и объект: <code>300$ + 450 000 сум Aluframe — Селхоз</code>",
                "assembler": "Сумма, сборщик и объект: <code>200$ Алишер — Чиланзар</code>",
                "other": "Сумма и описание: <code>50 000 сум обед</code>"}[arg]
    else:
        params["forced_category_id"] = int(arg)
        hint = "Сумма и комментарий, например: <code>5 000 000 сум</code>"
    await expect(state, "new_op", **params)
    await reply(cb, f"Введите операцию.\n{hint}")


@on_input("new_op")
async def input_new_op(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    await stop_expect(state)
    from datetime import date

    op_date = date.fromisoformat(aw["op_date"]) if aw.get("op_date") else None
    await start_from_text(message, state, session, user, message.text or "",
                          forced_type=aw.get("forced_type"), forced_group=aw.get("forced_group"),
                          forced_category_id=aw.get("forced_category_id"), op_date=op_date,
                          backdated=bool(aw.get("backdated")), preset_object=aw.get("preset_object"),
                          advance_accounts=aw.get("advance_accounts"),
                          attachments=aw.get("attachments") or await _pending_files(state))


async def _pending_files(state: FSMContext) -> list[dict] | None:
    data = await state.get_data()
    files = data.get("pending_files") or None
    if files:
        await state.update_data(pending_files=[])
    return files


# ----------------------------------------------------------------- задним числом


@router.message(Command("backdate"))
async def cmd_backdate(message: Message, state: FSMContext, user: User) -> None:
    if not can_write(user):
        return await deny(message)
    await expect(state, "backdate_date")
    await message.answer("📅 Запись задним числом.\nУкажите дату операции (ДД.ММ.ГГГГ или «вчера»):")


@on_input("backdate_date")
async def input_backdate_date(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    d = parse_date(message.text or "")
    if d is None:
        await message.answer("Не понял дату. Формат: ДД.ММ.ГГГГ")
        return
    if d > today():
        await message.answer("Дата в будущем недопустима.")
        return
    closed = await is_day_closed(session, d)
    await expect(state, "new_op", op_date=d.isoformat(), backdated=True)
    await message.answer(
        f"Дата: <b>{fmt_date(d)}</b>{' (день закрыт — остатки будут пересчитаны)' if closed else ''}.\n"
        "Теперь отправьте операцию текстом, например: <code>500$ Охун — зарплата</code>"
    )


# ----------------------------------------------------------------- ответы на вопросы


@router.callback_query(F.data.startswith("q:"))
async def cb_answer(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    _, did, rest = cb.data.split(":", 2)  # type: ignore[union-attr]
    d = await get_draft(state, did)
    if d is None:
        return await cb.answer("Черновик устарел. Отправьте операцию ещё раз.", show_alert=True)
    # key может содержать ':' (currency:0), значение — тоже (employee:5)
    if rest.startswith(("currency:", "account:")):
        k1, k2, value = rest.split(":", 2)
        key = f"{k1}:{k2}"
    else:
        key, value = rest.split(":", 1)
    directory = await load_directory(session)
    try:
        apply_answer(d, key, value, directory)
    except (ValueError, StopIteration) as e:
        return await cb.answer(str(e) or "Ошибка", show_alert=True)
    await show_draft(cb, state, session, did, d, directory)


@on_input("draft_answer")
async def input_draft_answer(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    did, key = aw["did"], aw["key"]
    d = await get_draft(state, did)
    if d is None:
        await stop_expect(state)
        return await start_from_text(message, state, session, user, message.text or "")
    directory = await load_directory(session)
    try:
        apply_answer(d, key, (message.text or "").strip(), directory)
    except ValueError as e:
        await message.answer(f"⚠️ {e}")
        return
    await stop_expect(state)
    await show_draft(message, state, session, did, d, directory)


# ----------------------------------------------------------------- подтверждение / отмена


@router.callback_query(F.data.startswith("dx:"))
async def cb_draft_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    did = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    await drop_draft(state, did)
    await reply(cb, "❌ Операция отменена, ничего не сохранено.")


@router.callback_query(F.data.startswith("dsh:"))
async def cb_draft_show(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    did = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    d = await get_draft(state, did)
    if d is None:
        return await cb.answer("Черновик устарел.", show_alert=True)
    await show_draft(cb, state, session, did, d)


async def _commit_draft(session: AsyncSession, user: User, d: TxDraft) -> tuple[Transaction, str, str]:
    """Сохраняет черновик. Возвращает (операция, текст, что произошло: created / updated / existing)."""
    if d.edit_tx_id:
        tx = await session.get(Transaction, d.edit_tx_id)
        if tx is None:
            raise TxError("Операция не найдена.")
        ok, why = await can_edit(session, user, tx)
        if not ok:
            raise TxError(why)
        tx = await update_from_draft(session, tx, d, user)
        return tx, f"✅ Операция #{tx.id} изменена (версия {tx.version})." + await _learn(session, d, user), "updated"
    tx, created = await save_draft(session, d, user)
    if created:
        return tx, f"✅ Сохранено. Операция #{tx.id}." + await _learn(session, d, user), "created"
    return tx, f"ℹ️ Эта операция уже сохранена ранее: #{tx.id}.", "existing"


async def _learn(session: AsyncSession, d: TxDraft, user: User) -> str:
    """Запоминает уточнения человека; возвращает строку для сообщения («Запомнил: …»)."""
    from ...services import learning

    learned = await learning.apply(session, d, user)
    return ("\nЗапомнил: " + "; ".join(h(x) for x in learned) + " — в следующий раз спрашивать не буду.") if learned else ""


async def _notify(cb: CallbackQuery, session: AsyncSession, user: User, tx: Transaction, what: str) -> None:
    from .. import notify

    if what == "created":
        await notify.on_saved(cb.bot, session, tx, user)  # type: ignore[arg-type]
    elif what == "updated":
        await notify.on_changed(cb.bot, session, tx, user, "update")  # type: ignore[arg-type]


@router.callback_query(F.data.startswith("dok:"))
async def cb_draft_confirm(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    did = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    d = await get_draft(state, did)
    if d is None:
        return await cb.answer("Операция уже сохранена или черновик устарел.", show_alert=True)
    directory = await load_directory(session)
    if next_question(d, directory) is not None:
        return await show_draft(cb, state, session, did, d, directory)
    tx, head, what = await _commit_draft(session, user, d)
    await session.commit()
    await drop_draft(state, did)
    await _notify(cb, session, user, tx, what)
    balances = await ledger.latest_balances(session, today())
    lines = [head, "", tx_line(tx)]
    lines.append("")
    lines.append("<b>Остаток:</b> " + ", ".join(
        f"{h(i.account.name)} {fmt_money(balances.get(i.account_id, 0), i.currency)}" for i in tx.items))
    if not await get_cash_day(session, today()):
        lines.append("\n⚠️ Касса на сегодня не открыта — нажмите «🔓 Открыть кассу».")
    undo = ("↩️ Отменить", f"undo:{tx.id}") if what == "created" else ("❌ Отменить", f"tx:cx:{tx.id}")
    await reply(cb, "\n".join(lines), kb([[("✏️ Изменить", f"tx:ed:{tx.id}"), undo]]))


UNDO_MINUTES = 5


@router.callback_query(F.data.startswith("undo:"))
async def cb_undo(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    """«↩️ Отменить» сразу после записи: автор отменяет без причины в течение 5 минут.
    Позже или чужую операцию — обычная отмена с причиной."""
    if not can_write(user):
        return await deny(cb)
    tx = await session.get(Transaction, int(cb.data.split(":")[1]))  # type: ignore[union-attr]
    if tx is None:
        return await cb.answer("Операция не найдена.", show_alert=True)
    if tx.status == TxStatus.CANCELLED:
        return await cb.answer("Операция уже отменена.", show_alert=True)
    ok, why = await can_edit(session, user, tx)
    if not ok:
        return await cb.answer(why[:190], show_alert=True)
    fresh = tx.author_id == user.id and tx.created_at and now() - tx.created_at <= timedelta(minutes=UNDO_MINUTES)
    if not fresh:
        await expect(state, "cancel_reason", tx_id=tx.id)
        return await reply(cb, f"Прошло больше {UNDO_MINUTES} минут — отмена операции #{tx.id} с причиной.\n"
                               "Укажите причину отмены (обязательно):", edit=False)
    reason = "Отменено автором сразу после записи"
    await cancel_transaction(session, tx, user, reason)
    await session.commit()
    await reply(cb, f"↩️ Операция #{tx.id} отменена — как будто её и не было. Остатки пересчитаны.\n"
                    + tx_line(tx))
    from .. import notify

    await notify.on_changed(cb.bot, session, tx, user, "cancel", reason)  # type: ignore[arg-type]


@router.callback_query(F.data.startswith("dall:"))
async def cb_draft_confirm_all(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    """Подтвердить все готовые операции из многострочного сообщения.
    Операции с вопросами или предупреждениями (минус, дубль) остаются на ручное подтверждение."""
    if not can_write(user):
        return await deny(cb)
    mid = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    drafts = (await state.get_data()).get("drafts") or {}
    dids = sorted((k for k in drafts if k.startswith(f"{mid}_")), key=lambda k: int(k.split("_")[1]))
    if not dids:
        return await cb.answer("Все операции из этого сообщения уже обработаны.", show_alert=True)
    directory = await load_directory(session)
    saved, pending = [], []
    for did in dids:
        d = await get_draft(state, did)
        if d is None:
            continue
        if (next_question(d, directory) is not None or await check_negative(session, d)
                or await find_duplicates(session, d) or await is_day_closed(session, d.op_date or today())):
            pending.append(d)
            continue
        tx, _, what = await _commit_draft(session, user, d)
        await session.commit()
        await drop_draft(state, did)
        await _notify(cb, session, user, tx, what)
        saved.append(tx)
    lines = [f"✅ Сохранено операций: <b>{len(saved)}</b>"] + [tx_line(tx) for tx in saved]
    if pending:
        lines += ["", f"⏳ Ждут ответа или ручного подтверждения: <b>{len(pending)}</b> — см. карточки выше:"]
        lines += [f"• {h(d.raw_text)}" for d in pending]
    await reply(cb, "\n".join(lines), edit=False)


# ----------------------------------------------------------------- изменение черновика

EDIT_FIELDS = [
    ("amount", "💵 Сумма/валюта"),
    ("type", "↕️ Расход/приход"),
    ("group", "🗂 Категория"),
    ("person", "👤 Получатель"),
    ("account", "🏦 Счёт"),
    ("object", "🏗 Объект"),
    ("note", "📝 Примечание"),
    ("date", "📅 Дата"),
]


@router.callback_query(F.data.startswith("ded:"))
async def cb_draft_edit(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    did = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    d = await get_draft(state, did)
    if d is None:
        return await cb.answer("Черновик устарел.", show_alert=True)
    fields = [f for f in EDIT_FIELDS if not (d.type == "transfer" and f[0] in ("type", "group", "person"))]
    directory = await load_directory(session)
    await reply(cb, draft_card(d, directory) + "\n\nЧто изменить?",
                grid([(label, f"def:{did}:{key}") for key, label in fields], 2, [[("⬅️ Назад", f"dsh:{did}")]]))


FIELD_PROMPT = {
    "amount": "Введите сумму с валютой, например: <code>300$ + 450 000 сум</code>",
    "object": "Введите объект/заказ (или «-», чтобы очистить):",
    "note": "Введите примечание (или «-», чтобы очистить):",
    "date": "Введите дату операции (ДД.ММ.ГГГГ):",
}


@router.callback_query(F.data.startswith("def:"))
async def cb_draft_edit_field(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    _, did, field = cb.data.split(":", 2)  # type: ignore[union-attr]
    d = await get_draft(state, did)
    if d is None:
        return await cb.answer("Черновик устарел.", show_alert=True)
    if field in FIELD_PROMPT:
        await expect(state, "draft_field", did=did, field=field)
        return await reply(cb, FIELD_PROMPT[field], kb([[("⬅️ Назад", f"dsh:{did}")]]))
    if field == "type":
        d.type = "income" if d.type == "expense" else "expense"
        d.group = None
        d.category_id = None
        d.accrual_id = None
        if d.counterparty_name and not d.counterparty_id:
            d.unknown_name, d.counterparty_kind, d.counterparty_name = d.counterparty_name, None, None
    elif field == "group":
        if d.counterparty_name and not d.counterparty_id:
            d.unknown_name, d.counterparty_kind, d.counterparty_name = d.counterparty_name, None, None
        d.group = None
        d.category_id = None
        if d.type == "income":
            d.category_id = None
    elif field == "person":
        d.counterparty_id = None
        d.counterparty_name = None
        d.accrual_id = None
        if d.group not in ("salary", "partner", "assembler"):
            d.counterparty_kind = None
            return await cb.answer("Для этой категории получатель не нужен. Измените категорию.", show_alert=True)
    elif field == "account":
        if d.type == "transfer":
            return await cb.answer("Для перевода создайте операцию заново.", show_alert=True)
        for a in d.amounts:
            a.account_id = None
            a.account_hint = None
        d.ask_accounts = True
    await show_draft(cb, state, session, did, d)


@on_input("draft_field")
async def input_draft_field(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    did, field = aw["did"], aw["field"]
    d = await get_draft(state, did)
    if d is None:
        await stop_expect(state)
        return await message.answer("Черновик устарел.")
    text = (message.text or "").strip()
    directory = await load_directory(session)
    if field == "amount":
        try:
            apply_answer(d, "amount", text, directory)
        except ValueError as e:
            return await message.answer(f"⚠️ {e}")
        if d.type == "transfer":
            d.to_amount = None
    elif field in ("object", "note"):
        setattr(d, field, "" if text == "-" else text)
    elif field == "date":
        day = parse_date(text)
        if day is None:
            return await message.answer("Не понял дату. Формат: ДД.ММ.ГГГГ")
        if day > today():
            return await message.answer("Дата в будущем недопустима.")
        d.op_date = day
        d.is_backdated = day < today()
    await stop_expect(state)
    await show_draft(message, state, session, did, d, directory)


@router.callback_query(F.data.startswith("dacc:"))
async def cb_draft_accrual(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    did = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    d = await get_draft(state, did)
    if d is None or not d.counterparty_id:
        return await cb.answer("Черновик устарел.", show_alert=True)
    curs = {a.currency for a in d.amounts}
    rows = [r for r in await debts.list_debts(session, d.counterparty_id) if r.accrual.currency in curs]
    if not rows:
        return await cb.answer("Нет открытых долгов в валюте операции.", show_alert=True)
    buttons = [(f"#{r.accrual.id} {fmt_date(r.accrual.accrual_date)} {r.accrual.object or ''} — остаток "
                f"{fmt_money(r.remaining, r.accrual.currency)}", f"dacs:{did}:{r.accrual.id}") for r in rows]
    await reply(cb, "Выберите начисление, в счёт которого идёт оплата:", grid(buttons, 1, [[("⬅️ Назад", f"dsh:{did}")]]))


@router.callback_query(F.data.startswith("dacs:"))
async def cb_draft_accrual_set(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    _, did, aid = cb.data.split(":", 2)  # type: ignore[union-attr]
    d = await get_draft(state, did)
    if d is None:
        return await cb.answer("Черновик устарел.", show_alert=True)
    d.accrual_id = int(aid)
    await show_draft(cb, state, session, did, d)


# ----------------------------------------------------------------- карточка операции


def tx_buttons(tx: Transaction, user: User):
    rows = [[("📜 История изменений", f"tx:hist:{tx.id}")]]
    files_row = []
    if tx.files:
        files_row.append((f"📎 Фото ({len(tx.files)})", f"tx:files:{tx.id}"))
    if tx.status == TxStatus.ACTIVE and can_write(user):
        files_row.append(("📎 Прикрепить фото", f"tx:attach:{tx.id}"))
    if files_row:
        rows.append(files_row)
    if tx.status == TxStatus.ACTIVE and can_write(user):
        rows.insert(0, [("✏️ Изменить", f"tx:ed:{tx.id}"), ("❌ Отменить", f"tx:cx:{tx.id}")])
        if tx.type == "expense" and tx.partner_id and not tx.accrual_id:
            rows.append([("🔗 Привязать к долгу", f"tx:link:{tx.id}")])
    return kb(rows)


async def show_tx(event: Message | CallbackQuery, session: AsyncSession, user: User, tx_id: int, edit: bool = False) -> None:
    tx = await session.get(Transaction, tx_id)
    if tx is None:
        await reply(event, "Операция не найдена.")
        return
    await reply(event, tx_card(tx), tx_buttons(tx, user), edit=edit)


@router.message(F.text.regexp(r"^/op_?(\d+)"))
async def cmd_op(message: Message, session: AsyncSession, user: User) -> None:
    m = re.match(r"^/op_?(\d+)", message.text or "")
    await show_tx(message, session, user, int(m.group(1)))  # type: ignore[union-attr]


@router.callback_query(F.data.startswith("tx:"))
async def cb_tx(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    parts = cb.data.split(":")  # type: ignore[union-attr]
    action, tx_id = parts[1], int(parts[2])
    tx = await session.get(Transaction, tx_id)
    if tx is None:
        return await cb.answer("Операция не найдена.", show_alert=True)
    if action == "show":
        return await show_tx(cb, session, user, tx_id, edit=True)
    if action == "hist":
        return await reply(cb, await tx_history(session, tx_id), kb([[("⬅️ К операции", f"tx:show:{tx_id}")]]))
    if action == "files":
        await cb.answer()
        for f in tx.files:
            caption = f"📎 Операция #{tx.id}"
            if f.kind == "photo":
                await cb.message.answer_photo(f.file_id, caption=caption)  # type: ignore[union-attr]
            else:
                await cb.message.answer_document(f.file_id, caption=caption)  # type: ignore[union-attr]
        return
    if action == "attach":
        if not can_write(user):
            return await deny(cb)
        await expect(state, "attach_file", tx_id=tx.id)
        return await reply(cb, f"Отправьте фото чека или накладной для операции #{tx.id}.", edit=False)
    if not can_write(user):
        return await deny(cb)
    if action in ("ed", "cx", "link"):
        ok, why = await can_edit(session, user, tx)
        if not ok:
            return await deny(cb, why)
        if tx.status != TxStatus.ACTIVE:
            return await cb.answer("Операция отменена.", show_alert=True)
    if action == "ed":
        d = draft_from_tx(tx)
        did = f"e{tx.id}"
        await put_draft(state, did, d)
        directory = await load_directory(session)
        await reply(cb, draft_card(d, directory) + "\n\nЧто изменить?",
                    grid([(label, f"def:{did}:{key}") for key, label in EDIT_FIELDS
                          if not (d.type == "transfer" and key in ("type", "group", "person", "account"))], 2,
                         [[("✅ Сохранить", f"dok:{did}"), ("❌ Отмена", f"dx:{did}")]]), edit=False)
    elif action == "cx":
        await expect(state, "cancel_reason", tx_id=tx.id)
        await reply(cb, f"Отмена операции #{tx.id}.\nУкажите причину отмены (обязательно):", edit=False)
    elif action == "link":
        rows = [r for r in await debts.list_debts(session, tx.partner_id)
                if any(i.currency == r.accrual.currency for i in tx.items)]
        if not rows:
            return await cb.answer("У партнёра нет открытых долгов в валюте операции.", show_alert=True)
        await reply(cb, "Выберите начисление:", grid(
            [(f"#{r.accrual.id} {fmt_date(r.accrual.accrual_date)} — остаток {fmt_money(r.remaining, r.accrual.currency)}",
              f"tx:lk:{tx.id}:{r.accrual.id}") for r in rows], 1), edit=False)
    elif action == "lk":
        from ...db.models import PartnerAccrual

        acc = await session.get(PartnerAccrual, int(parts[3]))
        if acc is None:
            return await cb.answer("Начисление не найдено.", show_alert=True)
        await debts.link_payment(session, tx, acc, user)
        await reply(cb, f"🔗 Операция #{tx.id} привязана к начислению #{acc.id}. Новый расход не создавался.")


@on_input("cancel_reason")
async def input_cancel_reason(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    tx = await session.get(Transaction, aw["tx_id"])
    await stop_expect(state)
    if tx is None:
        return await message.answer("Операция не найдена.")
    ok, why = await can_edit(session, user, tx)
    if not ok:
        return await message.answer(f"⛔ {why}")
    await cancel_transaction(session, tx, user, message.text or "")
    await session.commit()
    await message.answer(f"❌ Операция #{tx.id} отменена. Остатки пересчитаны, история сохранена.")
    from .. import notify

    await notify.on_changed(message.bot, session, tx, user, "cancel", message.text or "")  # type: ignore[arg-type]


# ----------------------------------------------------------------- исправление ответом на сообщение


async def correct_by_reply(message: Message, state: FSMContext, session: AsyncSession, user: User, tx_id: int) -> None:
    """Ответ на сообщение с операцией: «350$», «это Селхоз», «вчера», «Aluframe», «отмена»."""
    from ...services import corrections

    tx = await session.get(Transaction, tx_id)
    if tx is None:
        return await message.answer("Операция не найдена.")
    if tx.status != TxStatus.ACTIVE:
        return await message.answer(f"Операция #{tx.id} уже отменена.")
    ok, why = await can_edit(session, user, tx)
    if not ok:
        return await message.answer(f"⛔ {why}")
    text = message.text or ""
    if corrections.is_cancel(text):
        await expect(state, "cancel_reason", tx_id=tx.id)
        return await message.answer(f"Отмена операции #{tx.id}. Укажите причину (обязательно):")
    if tx.type == "transfer":
        return await message.answer(f"Перевод исправьте через карточку: /op_{tx.id} → «✏️ Изменить».")
    directory = await load_directory(session)
    d = draft_from_tx(tx)
    changes = corrections.apply_correction(d, text, directory)
    if not changes:
        return await message.answer(
            "Не понял исправление. Ответьте на операцию, например: <code>350$</code>, <code>это Селхоз</code>, "
            "<code>вчера</code>, <code>Aluframe</code>, <code>примечание аванс</code> или <code>отмена</code>.")
    await message.answer(f"✏️ Исправляю операцию #{tx.id}: " + "; ".join(h(c) for c in changes))
    await show_draft(message, state, session, f"e{tx.id}", d, directory)
