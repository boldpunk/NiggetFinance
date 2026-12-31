"""Справочники: сотрудники, сборщики, партнёры. Задолженности партнёрам."""
from __future__ import annotations

from datetime import date

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import PartnerAccrual, User
from ...money import fmt_money
from ...services import analytics, audit, debts
from ...services.analytics import fmt_totals, period_for
from ...services.draft import TxDraft
from ...services.parser import DASH_SPLIT, extract_amounts
from ...services.transactions import PERSON_MODEL, TxError
from ...timeutil import fmt_date, today
from ..flow import expect, on_input, stop_expect
from ..render import h
from ..ui import BTN_ASSEMBLERS, BTN_EMPLOYEES, BTN_PARTNERS, can_write, deny, grid, is_admin, kb, reply
from .ops import show_draft

router = Router(name="directories")

TITLE = {"employee": "👷 Сотрудники", "assembler": "🔧 Сборщики", "partner": "🤝 Партнёры"}
ONE = {"employee": "сотрудника", "assembler": "сборщика", "partner": "партнёра"}
BTN_KIND = {BTN_EMPLOYEES: "employee", BTN_ASSEMBLERS: "assembler", BTN_PARTNERS: "partner"}


async def list_people(event, session: AsyncSession, user: User, kind: str, show_all: bool = False) -> None:
    model = PERSON_MODEL[kind]
    stmt = select(model).order_by(model.name)
    if not show_all:
        stmt = stmt.where(model.is_active.is_(True))
    people = (await session.scalars(stmt)).all()
    p = period_for("month")
    paid = {n: (t, c) for n, t, c in await analytics.by_person(session, kind, p.start, p.end)}
    lines = [f"<b>{TITLE[kind]}</b> ({len(people)})", "Выплаты за текущий месяц:", ""]
    for person in people:
        t, c = paid.get(person.name, ({}, 0))
        off = " 🚫" if not person.is_active else ""
        lines.append(f"• {h(person.name)}{off}: {fmt_totals(t, '—')}")
    if not people:
        lines.append("Список пуст. Записи добавляются автоматически при первой выплате.")
    buttons = [(x.name + (" 🚫" if not x.is_active else ""), f"pp:{kind}:{x.id}") for x in people[:60]]
    extra = []
    if can_write(user) and (kind != "partner" or is_admin(user)):
        extra.append([("➕ Добавить", f"pa:{kind}")])
    if kind == "partner":
        extra.append([("💳 Задолженности", "debt:list")])
    if kind == "employee":
        extra.append([("📋 Зарплатная ведомость", "pay:0")])
    if not show_all:
        extra.append([("Показать отключённых", f"pl:{kind}")])
    await reply(event, "\n".join(lines), grid(buttons, 2, extra))


@router.message(F.text.in_(set(BTN_KIND)))
async def menu_people(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    await stop_expect(state)
    await list_people(message, session, user, BTN_KIND[message.text])  # type: ignore[index]


@router.callback_query(F.data.startswith("pl:"))
async def cb_list_all(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    await list_people(cb, session, user, cb.data.split(":")[1], show_all=True)  # type: ignore[union-attr]


async def person_card(event, session: AsyncSession, user: User, kind: str, pid: int) -> None:
    model = PERSON_MODEL[kind]
    person = await session.get(model, pid)
    if person is None:
        return await reply(event, "Не найдено.")
    month = period_for("month")
    year = period_for("year")
    m = {n: (t, c) for n, t, c in await analytics.by_person(session, kind, month.start, month.end)}.get(person.name, ({}, 0))
    y = {n: (t, c) for n, t, c in await analytics.by_person(session, kind, year.start, year.end)}.get(person.name, ({}, 0))
    lines = [f"<b>{h(person.name)}</b> — {ONE[kind]}" + ("" if person.is_active else " (отключён)")]
    if person.alias_list:
        lines.append(f"Синонимы для распознавания: {h(', '.join(person.alias_list))}")
    if kind == "employee":
        from .payroll import salary_text

        lines.append(f"Оклад: {salary_text(person)}")
    lines.append(f"За текущий месяц: {fmt_totals(m[0], '—')} ({m[1]} опер.)")
    lines.append(f"За {year.start.year} год: {fmt_totals(y[0], '—')} ({y[1]} опер.)")
    rows = [[("📜 Операции", f"ps:{kind}:{pid}")]]
    if kind == "partner":
        drows = await debts.list_debts(session, pid)
        if drows:
            by_cur: dict[str, object] = {}
            for r in drows:
                by_cur[r.accrual.currency] = by_cur.get(r.accrual.currency, 0) + r.remaining  # type: ignore[operator]
            lines.append("Долг: " + ", ".join(fmt_money(v, c) for c, v in by_cur.items()))  # type: ignore[arg-type]
        rows.append([("💳 Долги", f"debt:p:{pid}"), ("➕ Начислить", f"debt:new:{pid}")])
    if kind == "employee":
        rows.append([("📋 Ведомость", "pay:0")] + ([("💵 Оклад", f"sal:{pid}")] if is_admin(user) else []))
    if is_admin(user):
        rows.append([("✏️ Переименовать", f"pe:{kind}:{pid}:name"), ("🏷 Синонимы", f"pe:{kind}:{pid}:aliases")])
        rows.append([("🚫 Отключить" if person.is_active else "✅ Включить", f"pt:{kind}:{pid}")])
    await reply(event, "\n".join(lines), kb(rows))


@router.callback_query(F.data.startswith("pp:"))
async def cb_person(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    _, kind, pid = cb.data.split(":")  # type: ignore[union-attr]
    await person_card(cb, session, user, kind, int(pid))


@router.callback_query(F.data.startswith("ps:"))
async def cb_person_ops(cb: CallbackQuery, session: AsyncSession) -> None:
    _, kind, pid = cb.data.split(":")  # type: ignore[union-attr]
    person = await session.get(PERSON_MODEL[kind], int(pid))
    from .reports import do_search

    await cb.answer()
    await do_search(cb.message, session, person.name)  # type: ignore[arg-type, union-attr]


@router.callback_query(F.data.startswith("pa:"))
async def cb_person_add(cb: CallbackQuery, state: FSMContext, user: User) -> None:
    kind = cb.data.split(":")[1]  # type: ignore[union-attr]
    if not can_write(user) or (kind == "partner" and not is_admin(user)):
        return await deny(cb)
    await expect(state, "person_add", pkind=kind)
    await reply(cb, f"Введите имя нового {ONE[kind]}:", edit=False)


@on_input("person_add")
async def input_person_add(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    kind = aw["pkind"]
    name = (message.text or "").strip()
    if not name or len(name) > 200:
        return await message.answer("Некорректное имя.")
    model = PERSON_MODEL[kind]
    if await session.scalar(select(model.id).where(func.lower(model.name) == name.lower())):
        await stop_expect(state)
        return await message.answer("Такая запись уже есть.")
    person = model(name=name)
    session.add(person)
    await session.flush()
    await audit.log(session, user.id, "create", kind, person.id, after={"name": name})
    await stop_expect(state)
    await message.answer(f"✅ Добавлено: {h(name)}")


@router.callback_query(F.data.startswith("pt:"))
async def cb_person_toggle(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    if not is_admin(user):
        return await deny(cb)
    _, kind, pid = cb.data.split(":")  # type: ignore[union-attr]
    person = await session.get(PERSON_MODEL[kind], int(pid))
    person.is_active = not person.is_active  # type: ignore[union-attr]
    await audit.log(session, user.id, "enable" if person.is_active else "disable", kind, person.id)  # type: ignore[union-attr]
    await session.flush()
    await person_card(cb, session, user, kind, int(pid))


@router.callback_query(F.data.startswith("pe:"))
async def cb_person_edit(cb: CallbackQuery, state: FSMContext, user: User) -> None:
    if not is_admin(user):
        return await deny(cb)
    _, kind, pid, field = cb.data.split(":")  # type: ignore[union-attr]
    await expect(state, "person_edit", pkind=kind, pid=int(pid), field=field)
    prompt = ("Введите новое имя:" if field == "name"
              else "Введите синонимы через запятую (как это имя пишут в сообщениях), «-» — очистить:")
    await reply(cb, prompt, edit=False)


@on_input("person_edit")
async def input_person_edit(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    model = PERSON_MODEL[aw["pkind"]]
    person = await session.get(model, aw["pid"])
    text = (message.text or "").strip()
    await stop_expect(state)
    if person is None or not text:
        return await message.answer("Отменено.")
    before = {"name": person.name, "aliases": person.aliases}
    if aw["field"] == "name":
        clash = await session.scalar(select(model.id).where(func.lower(model.name) == text.lower(), model.id != person.id))
        if clash:
            return await message.answer("Такое имя уже есть.")
        person.name = text
    else:
        person.aliases = "" if text == "-" else ",".join(a.strip().lower() for a in text.split(",") if a.strip())
    await session.flush()
    await audit.log(session, user.id, "update", aw["pkind"], person.id, before=before,
                    after={"name": person.name, "aliases": person.aliases})
    await message.answer("✅ Сохранено.")
    await person_card(message, session, user, aw["pkind"], person.id)


# ----------------------------------------------------------------- задолженности


@router.callback_query(F.data.startswith("debt:"))
async def cb_debt(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    parts = cb.data.split(":")  # type: ignore[union-attr]
    action = parts[1]
    if action == "list":
        rows = await debts.summary(session)
        lines = ["<b>Долги партнёрам</b>", "Задолженность = начислено − оплачено", ""]
        for r in rows:
            if r.remaining == 0 and r.accrued == r.paid:
                continue
            lines.append(f"{h(r.partner.name)} — долг <b>{fmt_money(r.remaining, r.currency)}</b>"
                         f" <i>(начислено {fmt_money(r.accrued, r.currency)}, оплачено {fmt_money(r.paid, r.currency)})</i>")
        if len(lines) == 3:
            lines.append("Открытых задолженностей нет.")
        partners = sorted({(r.partner.id, r.partner.name) for r in rows if r.remaining > 0}, key=lambda x: x[1])
        buttons = [(name, f"debt:p:{pid}") for pid, name in partners]
        extra = [[("➕ Начислить", "debt:new:0")]] if can_write(user) else []
        return await reply(cb, "\n".join(lines), grid(buttons, 2, extra))
    if action == "p":
        pid = int(parts[2])
        rows = await debts.list_debts(session, pid, only_open=False)
        lines = ["<b>Начисления партнёру</b>", ""]
        buttons = []
        for r in rows:
            a = r.accrual
            state_ = "✅ погашено" if r.remaining <= 0 else f"долг <b>{fmt_money(r.remaining, a.currency)}</b>"
            lines.append(f"#{a.id} {fmt_date(a.accrual_date)} {h(a.object)} — начислено {fmt_money(a.amount, a.currency)}, "
                         f"оплачено {fmt_money(r.paid, a.currency)}, {state_}" + (f" · {h(a.note)}" if a.note else ""))
            if r.remaining > 0 and can_write(user):
                buttons.append((f"💸 Оплатить #{a.id}", f"debt:pay:{a.id}"))
            if is_admin(user):
                buttons.append((f"❌ Отменить #{a.id}", f"debt:cx:{a.id}"))
        if not rows:
            lines.append("Начислений нет.")
        extra = [[("➕ Начислить", f"debt:new:{pid}")]] if can_write(user) else []
        return await reply(cb, "\n".join(lines), grid(buttons, 2, extra))
    if not can_write(user):
        return await deny(cb)
    if action == "new":
        pid = int(parts[2])
        if pid == 0:
            from ...db.models import Partner

            partners = (await session.scalars(select(Partner).where(Partner.is_active.is_(True)).order_by(Partner.name))).all()
            return await reply(cb, "Выберите партнёра:", grid([(p.name, f"debt:new:{p.id}") for p in partners], 2))
        await expect(state, "accrual_input", pid=pid)
        return await reply(cb, "Введите начисление: сумма с валютой, объект и примечание.\n"
                               "Например: <code>2000$ — Селхоз, фасады</code>", edit=False)
    if action == "ok":
        data = await state.get_data()
        pend = data.get("accrual_pending")
        if not pend:
            return await cb.answer("Устарело", show_alert=True)
        from decimal import Decimal

        acc = await debts.create_accrual(session, pend["pid"], Decimal(pend["amount"]), pend["currency"],
                                         date.fromisoformat(pend["day"]), user, pend["object"], pend["note"])
        await state.update_data(accrual_pending=None)
        return await reply(cb, f"✅ Начисление #{acc.id} создано. Это обязательство, а не расход: "
                               "расход появится при фактической оплате.",
                           kb([[("💳 Долги партнёра", f"debt:p:{pend['pid']}")]]))
    if action == "pay":
        acc = await session.get(PartnerAccrual, int(parts[2]))
        if acc is None:
            return await cb.answer("Не найдено", show_alert=True)
        d = TxDraft(type="expense", group="partner", counterparty_kind="partner", counterparty_id=acc.partner_id,
                    counterparty_name=acc.partner.name, object=acc.object, accrual_id=acc.id, op_date=today(),
                    raw_text=f"Оплата долга #{acc.id}")
        did = f"p{cb.message.message_id}"  # type: ignore[union-attr]
        return await show_draft(cb, state, session, did, d)
    if action == "cx":
        if not is_admin(user):
            return await deny(cb)
        await expect(state, "accrual_cancel", aid=int(parts[2]))
        return await reply(cb, "Причина отмены начисления:", edit=False)


@on_input("accrual_input")
async def input_accrual(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    text = message.text or ""
    amounts, rest = extract_amounts(text)
    if len(amounts) != 1:
        return await message.answer("Укажите одну сумму с валютой, например: <code>2000$ — Селхоз</code>")
    parts = DASH_SPLIT.split(rest, maxsplit=1)
    tail = parts[1] if len(parts) > 1 else parts[0]
    obj, _, note = tail.partition(",")
    from ...db.models import Partner

    partner = await session.get(Partner, aw["pid"])
    a = amounts[0]
    await state.update_data(accrual_pending={"pid": aw["pid"], "amount": str(a.amount), "currency": a.currency,
                                             "day": today().isoformat(), "object": obj.strip(), "note": note.strip()})
    await stop_expect(state)
    await message.answer(
        f"<b>Начисление партнёру</b>\nПартнёр: {h(partner.name)}\nСумма: {fmt_money(a.amount, a.currency)}\n"  # type: ignore[union-attr]
        f"Объект: {h(obj.strip()) or '—'}\nПримечание: {h(note.strip()) or '—'}\nДата: {fmt_date(today())}",
        reply_markup=kb([[("✅ Подтвердить", "debt:ok"), ("❌ Отмена", "dx:none")]]),
    )


@on_input("accrual_cancel")
async def input_accrual_cancel(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    await stop_expect(state)
    acc = await session.get(PartnerAccrual, aw["aid"])
    if acc is None:
        raise TxError("Начисление не найдено.")
    await debts.cancel_accrual(session, acc, user, message.text or "")
    await message.answer(f"❌ Начисление #{acc.id} отменено.")
