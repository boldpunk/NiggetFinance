"""Касса: открытие и закрытие дня, остатки, переводы между счетами, корректировка остатка."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import Account, User
from ...money import ZERO, fmt_money, fmt_number, q, to_decimal
from ...services import analytics, cash, ledger
from ...services.draft import DraftAmount, TxDraft
from ...services.transactions import TxError, get_cash_day, load_directory
from ...timeutil import fmt_date, today
from ..flow import expect, on_input, stop_expect
from ..render import h
from ..ui import BTN_BALANCE, BTN_CLOSE, BTN_OPEN, can_write, chunks, deny, grid, is_admin, kb, reply
from .ops import show_draft

router = Router(name="cash")


def _parse_amount(text: str) -> Decimal | None:
    t = text.lower().replace("$", "").replace("сум", "").replace("usd", "").replace("uzs", "").strip()
    v = to_decimal(t)
    return q(v) if v is not None else None


# ----------------------------------------------------------------- открытие кассы


async def open_prompt(event: Message | CallbackQuery, session: AsyncSession, day: date) -> None:
    cd = await get_cash_day(session, day)
    if cd is not None:
        status = "открыта" if cd.status == "open" else "закрыта"
        await reply(event, f"Касса на {fmt_date(day)} уже {status}.\n\n" + await analytics.balances_text(session, day))
        return
    expected = await ledger.opening_balances_expected(session, day)
    accounts = await ledger.cash_accounts(session)
    lines = [f"🔓 <b>Открытие кассы на {fmt_date(day)}</b>", "", "Расчётный остаток (перенос с предыдущего дня):"]
    for a in accounts:
        lines.append(f"• {h(a.name)}: {fmt_money(expected.get(a.id, ZERO), a.currency)}")
    lines += ["", "Перенести остаток предыдущего дня или ввести фактический?"]
    await reply(event, "\n".join(lines), kb([
        [("↪️ Перенести остатки", f"cash:carry:{day.isoformat()}")],
        [("✍️ Ввести остатки", f"cash:enter:{day.isoformat()}")],
    ]))


@router.message(F.text == BTN_OPEN)
async def menu_open(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(message)
    await stop_expect(state)
    await open_prompt(message, session, today())


async def _ask_next_account(event, state: FSMContext, session: AsyncSession, user: User, mode: str, day: date,
                            values: dict[str, str]) -> None:
    accounts = await ledger.cash_accounts(session)
    pending = [a for a in accounts if str(a.id) not in values]
    if not pending:
        await stop_expect(state)
        if mode == "open":
            return await _finish_open(event, state, session, user, day, values)
        return await _close_confirm(event, state, session, day, values)
    acc = pending[0]
    if mode == "open":
        ref = (await ledger.opening_balances_expected(session, day)).get(acc.id, ZERO)
        prompt = f"Остаток на начало дня «<b>{h(acc.name)}</b>» ({acc.currency}).\nРасчётный: {fmt_money(ref, acc.currency)}"
    else:
        ref = (await ledger.current_balances(session, day)).get(acc.id, ZERO)
        prompt = f"Фактический остаток «<b>{h(acc.name)}</b>» на конец дня.\nРасчётный: {fmt_money(ref, acc.currency)}"
    await expect(state, "balance_input", mode=mode, day=day.isoformat(), values=values, account_id=acc.id)
    await reply(event, prompt + "\n\nВведите сумму:", kb([
        [("= Как расчётный", f"bal:same:{acc.id}"), ("Пропустить", f"bal:skip:{acc.id}")],
        [("❌ Отмена", "bal:cancel:0")],
    ]), edit=False)


@router.callback_query(F.data.startswith("cash:"))
async def cb_cash(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    _, action, arg = cb.data.split(":", 2)  # type: ignore[union-attr]
    if action == "open":
        return await open_prompt(cb, session, today())
    day = date.fromisoformat(arg) if arg and arg != "0" else today()
    if action == "carry":
        await cash.open_day(session, day, user, None)
        await session.commit()
        await reply(cb, "✅ Касса открыта, остатки перенесены.\n\n" + await analytics.balances_text(session, day))
    elif action == "enter":
        await _ask_next_account(cb, state, session, user, "open", day, {})
    elif action == "actual":
        await _ask_next_account(cb, state, session, user, "close", day, {})
    elif action == "close":
        await _close_confirm(cb, state, session, day, {})
    elif action == "doclose":
        data = await state.get_data()
        actual = {int(k): Decimal(v) for k, v in (data.get("close_actual") or {}).get(arg, {}).items()}
        await cash.close_day(session, day, user, actual)
        await session.commit()
        text = await analytics.daily_report_text(session, day)
        parts = chunks("🔒 <b>День закрыт.</b>\n\n" + text)
        await reply(cb, parts[0])
        for p in parts[1:]:
            await cb.message.answer(p)  # type: ignore[union-attr]
        from .. import notify

        await notify.on_day_closed(cb.bot, session, user, text)  # type: ignore[arg-type]
    elif action == "reopen":
        if not is_admin(user):
            return await deny(cb)
        await expect(state, "reopen_reason", day=day.isoformat())
        await reply(cb, f"Причина повторного открытия дня {fmt_date(day)}:", edit=False)


@router.callback_query(F.data.startswith("bal:"))
async def cb_balance_input(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    data = await state.get_data()
    aw = data.get("awaiting") or {}
    _, action, acc_id = cb.data.split(":", 2)  # type: ignore[union-attr]
    if action == "cancel" or aw.get("kind") != "balance_input":
        await stop_expect(state)
        return await reply(cb, "Отменено.")
    day = date.fromisoformat(aw["day"])
    values = dict(aw.get("values") or {})
    if action == "same":
        ref_map = (await ledger.opening_balances_expected(session, day) if aw["mode"] == "open"
                   else await ledger.current_balances(session, day))
        values[acc_id] = str(ref_map.get(int(acc_id), ZERO))
    else:
        values[acc_id] = "skip"
    await cb.answer()
    await _ask_next_account(cb, state, session, user, aw["mode"], day, values)


@on_input("balance_input")
async def input_balance(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    value = _parse_amount(message.text or "")
    if value is None:
        return await message.answer("Введите число, например: <code>5 000</code> или <code>12 500 000</code>")
    values = dict(aw.get("values") or {})
    values[str(aw["account_id"])] = str(value)
    await _ask_next_account(message, state, session, user, aw["mode"], date.fromisoformat(aw["day"]), values)


async def _finish_open(event, state: FSMContext, session: AsyncSession, user: User, day: date,
                       values: dict[str, str]) -> None:
    entered = {int(k): Decimal(v) for k, v in values.items() if v != "skip"}
    diffs = await cash.opening_diffs(session, day, entered)
    if diffs:
        lines = ["⚠️ <b>Введённые остатки отличаются от расчётных:</b>"]
        for d in diffs:
            lines.append(f"• {h(d.account.name)}: расчёт {fmt_money(d.expected, d.account.currency)}, "
                         f"введено {fmt_money(d.entered, d.account.currency)} (разница {fmt_money(d.diff, d.account.currency)})")
        lines.append("\nУкажите причину корректировки (обязательно):")
        await expect(state, "open_reason", day=day.isoformat(), values={str(k): str(v) for k, v in entered.items()})
        await reply(event, "\n".join(lines), edit=False)
        return
    await cash.open_day(session, day, user, entered)
    await session.commit()
    await reply(event, "✅ Касса открыта.\n\n" + await analytics.balances_text(session, day), edit=False)


@on_input("open_reason")
async def input_open_reason(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    reason = (message.text or "").strip()
    if len(reason) < 3:
        return await message.answer("Причина слишком короткая. Опишите, почему остаток отличается.")
    await stop_expect(state)
    day = date.fromisoformat(aw["day"])
    entered = {int(k): Decimal(v) for k, v in aw["values"].items()}
    await cash.open_day(session, day, user, entered, reason)
    await session.commit()
    await message.answer("✅ Касса открыта, корректировка зафиксирована в журнале.\n\n"
                         + await analytics.balances_text(session, day))


@on_input("reopen_reason")
async def input_reopen_reason(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    await stop_expect(state)
    day = date.fromisoformat(aw["day"])
    await cash.reopen_day(session, day, user, message.text or "")
    await message.answer(f"🔓 День {fmt_date(day)} снова открыт.")


# ----------------------------------------------------------------- закрытие дня


@router.message(F.text == BTN_CLOSE)
async def menu_close(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(message)
    await stop_expect(state)
    await close_prompt(message, session, user, today())


async def close_prompt(event, session: AsyncSession, user: User, day: date) -> None:
    cd = await get_cash_day(session, day)
    if cd is not None and cd.status == "closed":
        rows = [[("🔓 Открыть день заново", f"cash:reopen:{day.isoformat()}")]] if is_admin(user) else []
        await reply(event, f"День {fmt_date(day)} уже закрыт.\nДля записи задним числом используйте /backdate.",
                    kb(rows) if rows else None)
        return
    text = await analytics.daily_report_text(session, day)
    parts = chunks(text)
    for p in parts[:-1]:
        await reply(event, p, edit=False)
    await reply(event, parts[-1] + "\n\n<b>Закрыть день?</b> Можно сначала ввести фактические остатки для сверки.", kb([
        [("✍️ Ввести фактический остаток", f"cash:actual:{day.isoformat()}")],
        [("🔒 Закрыть без сверки", f"cash:close:{day.isoformat()}")],
    ]), edit=False)


async def _close_confirm(event, state: FSMContext, session: AsyncSession, day: date, values: dict[str, str]) -> None:
    actual = {k: v for k, v in values.items() if v != "skip"}
    await state.update_data(close_actual={day.isoformat(): actual})
    calc = await ledger.current_balances(session, day)
    lines = [f"🔒 <b>Закрытие дня {fmt_date(day)}</b>", ""]
    accounts = {a.id: a for a in await ledger.cash_accounts(session)}
    for aid, a in accounts.items():
        c = calc.get(aid, ZERO)
        if str(aid) in actual:
            f = Decimal(actual[str(aid)])
            diff = f - c
            mark = "✅" if diff == 0 else "⚠️"
            lines.append(f"{mark} {h(a.name)}: расчёт {fmt_money(c, a.currency)}, факт {fmt_money(f, a.currency)}"
                         + (f", расхождение {fmt_money(diff, a.currency)}" if diff else ""))
        else:
            lines.append(f"• {h(a.name)}: {fmt_money(c, a.currency)}")
    lines.append("\nПодтвердите закрытие дня.")
    await reply(event, "\n".join(lines), kb([[("✅ Закрыть день", f"cash:doclose:{day.isoformat()}")],
                                             [("❌ Отмена", "bal:cancel:0")]]), edit=False)


# ----------------------------------------------------------------- остаток


@router.message(F.text == BTN_BALANCE)
async def menu_balance(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    await stop_expect(state)
    rows = [[("📈 Прогноз на 4 недели", "fc:28")]]
    if can_write(user):
        rows.append([("🔁 Перевод между счетами", "trf:start")])
        rows.append([("🏦 Сверить с выпиской банка", "stmt:start:0")])
    if is_admin(user):
        rows.append([("🛠 Корректировка остатка", "corr:start")])
    rows.append([("📋 История открытий кассы", "cashhist:0")])
    text = await analytics.balances_text(session, today())
    if not await get_cash_day(session, today()):
        text += "\n\n⚠️ Касса на сегодня не открыта."
        if can_write(user):
            rows.insert(0, [("🔓 Открыть кассу", "cash:open:0")])
    await message.answer(text, reply_markup=kb(rows))


@router.callback_query(F.data.startswith("fc:"))
async def cb_forecast(cb: CallbackQuery, session: AsyncSession) -> None:
    from ...services import forecast

    days = int(cb.data.split(":")[1])  # type: ignore[union-attr]
    days = days if days in (14, 28, 56) else 28
    fc = await forecast.build(session, today(), days)
    other = [(f"{d // 7} нед.", f"fc:{d}") for d in (14, 28, 56) if d != days]
    await reply(cb, forecast.text(fc), kb([other]), edit=False)


@router.callback_query(F.data.startswith("cashhist:"))
async def cb_cash_history(cb: CallbackQuery, session: AsyncSession) -> None:
    days = await cash.open_history(session, 20)
    from sqlalchemy import select

    from ...db.models import DailyBalance

    lines = ["<b>История открытий кассы</b>"]
    for cd in days:
        status = "🔒 закрыт" if cd.status == "closed" else "🔓 открыт"
        how = "перенос" if cd.carried_over else "ввод вручную"
        lines.append(f"• {fmt_date(cd.day)} — {status}, {how}")
        rows = (await session.scalars(select(DailyBalance).where(DailyBalance.day == cd.day, DailyBalance.is_manual.is_(True)))).unique().all()
        for r in rows:
            lines.append(f"   ◦ {h(r.account.name)}: {fmt_money(r.opening_balance, r.account.currency)}"
                         + (f" (расчёт {fmt_money(r.expected_opening, r.account.currency)})" if r.expected_opening is not None else "")
                         + (f" — {h(r.reason)}" if r.reason else ""))
    if not days:
        lines.append("Касса ещё ни разу не открывалась.")
    await reply(cb, "\n".join(lines), edit=False)


# ----------------------------------------------------------------- корректировка остатка (админ)


@router.callback_query(F.data.startswith("corr:"))
async def cb_correction(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not is_admin(user):
        return await deny(cb)
    parts = cb.data.split(":")  # type: ignore[union-attr]
    if parts[1] == "start":
        accounts = await ledger.cash_accounts(session)
        return await reply(cb, "Корректировка начального остатка сегодняшнего дня.\nВыберите счёт:",
                           grid([(a.name, f"corr:acc:{a.id}") for a in accounts], 1), edit=False)
    acc = await session.get(Account, int(parts[2]))
    if acc is None:
        return await cb.answer("Счёт не найден", show_alert=True)
    opening = (await ledger.opening_balances(session, today())).get(acc.id, (ZERO, False))[0]
    await expect(state, "corr_value", account_id=acc.id)
    await reply(cb, f"«{h(acc.name)}»: начальный остаток сегодня {fmt_money(opening, acc.currency)}.\n"
                    "Введите правильный начальный остаток:")


@on_input("corr_value")
async def input_corr_value(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    v = _parse_amount(message.text or "")
    if v is None:
        return await message.answer("Введите число.")
    await expect(state, "corr_reason", account_id=aw["account_id"], value=str(v))
    await message.answer("Укажите причину корректировки (обязательно):")


@on_input("corr_reason")
async def input_corr_reason(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    reason = (message.text or "").strip()
    if len(reason) < 3:
        return await message.answer("Причина слишком короткая.")
    await stop_expect(state)
    await cash.correct_opening(session, today(), aw["account_id"], Decimal(aw["value"]), user, reason)
    await session.commit()
    await message.answer("✅ Начальный остаток скорректирован, последующие остатки пересчитаны.\n\n"
                         + await analytics.balances_text(session, today()))


# ----------------------------------------------------------------- перевод между счетами


@router.callback_query(F.data.startswith("trf:"))
async def cb_transfer(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    parts = cb.data.split(":")  # type: ignore[union-attr]
    accounts = await ledger.cash_accounts(session)
    balances = await ledger.latest_balances(session, today())
    if parts[1] == "start":
        return await reply(cb, "🔁 <b>Перевод между счетами</b>\nПеревод не является доходом или расходом.\n\nСо счёта:",
                           grid([(f"{a.name} ({fmt_number(balances.get(a.id, ZERO))})", f"trf:from:{a.id}")
                                 for a in accounts], 1), edit=False)
    if parts[1] == "from":
        src = int(parts[2])
        return await reply(cb, "На счёт:", grid([(a.name, f"trf:to:{src}:{a.id}") for a in accounts if a.id != src], 1))
    if parts[1] == "to":
        src, dst = int(parts[2]), int(parts[3])
        a = await session.get(Account, src)
        await expect(state, "trf_amount", src=src, dst=dst)
        return await reply(cb, f"Сумма списания со счёта «{h(a.name)}» ({a.currency}):")  # type: ignore[union-attr]
    if parts[1] == "rate":  # использовать текущий курс
        data = await state.get_data()
        aw = data.get("awaiting") or {}
        rate = await ledger.current_rate(session)
        if rate is None or aw.get("kind") != "trf_rate":
            return await cb.answer("Курс не задан.", show_alert=True)
        await _transfer_with_rate(cb, state, session, aw, rate.rate)


@on_input("trf_amount")
async def input_trf_amount(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    v = _parse_amount(message.text or "")
    if v is None or v <= 0:
        return await message.answer("Введите сумму числом.")
    src = await session.get(Account, aw["src"])
    dst = await session.get(Account, aw["dst"])
    if src is None or dst is None:
        raise TxError("Счёт не найден.")
    if src.currency == dst.currency:
        await stop_expect(state)
        return await _transfer_draft(message, state, session, src, dst, v, v, None)
    rate = await ledger.current_rate(session)
    await expect(state, "trf_rate", src=src.id, dst=dst.id, amount=str(v))
    rows = [[(f"Текущий: {fmt_number(rate.rate)}", "trf:rate")]] if rate else []
    await message.answer("Валюты разные — укажите курс (сколько сум за 1 $):", reply_markup=kb(rows) if rows else None)


@on_input("trf_rate")
async def input_trf_rate(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    v = _parse_amount(message.text or "")
    if v is None or v <= 0:
        return await message.answer("Введите курс числом, например: 12 800")
    await _transfer_with_rate(message, state, session, aw, v)


async def _transfer_with_rate(event, state: FSMContext, session: AsyncSession, aw: dict, rate: Decimal) -> None:
    src = await session.get(Account, aw["src"])
    dst = await session.get(Account, aw["dst"])
    amount = Decimal(aw["amount"])
    to_amount = q(amount * rate) if src.currency == "USD" else q(amount / rate)  # type: ignore[union-attr]
    await expect(state, "trf_to_amount", src=aw["src"], dst=aw["dst"], amount=aw["amount"], rate=str(rate),
                 to_amount=str(to_amount))
    await reply(event, f"Сумма зачисления по курсу: <b>{fmt_money(to_amount, dst.currency)}</b>.\n"  # type: ignore[union-attr]
                       "Если фактически зачислено другое — введите сумму, иначе нажмите «Верно».",
                kb([[("✅ Верно", "trfok:0")]]), edit=False)


@router.callback_query(F.data == "trfok:0")
async def cb_trf_ok(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    aw = (await state.get_data()).get("awaiting") or {}
    if aw.get("kind") != "trf_to_amount":
        return await cb.answer("Устарело", show_alert=True)
    await stop_expect(state)
    src = await session.get(Account, aw["src"])
    dst = await session.get(Account, aw["dst"])
    await _transfer_draft(cb, state, session, src, dst, Decimal(aw["amount"]), Decimal(aw["to_amount"]),
                          Decimal(aw["rate"]))


@on_input("trf_to_amount")
async def input_trf_to_amount(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    v = _parse_amount(message.text or "")
    if v is None or v <= 0:
        return await message.answer("Введите сумму числом.")
    await stop_expect(state)
    src = await session.get(Account, aw["src"])
    dst = await session.get(Account, aw["dst"])
    await _transfer_draft(message, state, session, src, dst, Decimal(aw["amount"]), v, Decimal(aw["rate"]))


async def _transfer_draft(event, state, session, src: Account, dst: Account, amount: Decimal, to_amount: Decimal,
                          rate: Decimal | None) -> None:
    d = TxDraft(type="transfer", op_date=today(), from_account_id=src.id, to_account_id=dst.id,
                amounts=[DraftAmount(amount, src.currency, src.id)], to_amount=to_amount, exchange_rate=rate,
                raw_text=f"Перевод {src.name} → {dst.name}")
    msg = event.message if isinstance(event, CallbackQuery) else event
    did = f"t{msg.message_id}"
    await show_draft(event, state, session, did, d, await load_directory(session))

