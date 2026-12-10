"""Объекты (заказы): прибыль по объекту, договор и долг клиента."""
from __future__ import annotations

from decimal import Decimal

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import GROUP_LABEL, Category, Transaction, User, WorkObject
from ...money import ZERO, fmt_money, fmt_signed
from ...services import analytics, objects
from ...services.analytics import Period
from ...services.parser import extract_amounts
from ...timeutil import fmt_date, parse_date, today
from ..flow import expect, on_input, stop_expect
from ..render import h
from ..ui import BTN_OBJECTS, can_write, deny, grid, is_admin, kb, reply

router = Router(name="objects")


def _totals(t: dict[str, Decimal], signed: bool = False) -> str:
    fmt = fmt_signed if signed else fmt_money
    parts = [fmt(t[c], c) for c in ("USD", "UZS") if t.get(c)]
    return " + ".join(parts) if parts else "—"


def _line(f: objects.ObjectFigures) -> str:
    margin = {c: f.margin(c) for c in f.currencies if f.income.get(c) or f.expense.get(c)}
    debt = {c: d for c in ("USD", "UZS") if (d := f.client_debt(c)) and d > 0}
    line = f"<b>{h(f.obj.name)}</b> — маржа {_totals(margin, signed=True)}"
    if debt:
        overdue = f.obj.due_date and f.obj.due_date <= today()
        line += f" · клиент должен {_totals(debt)}" + (" ⚠️" if overdue else "")
    return line


async def list_objects(event, session: AsyncSession, user: User, status: str = "active") -> None:
    rows = await objects.figures(session, status=status)
    title = "<b>Объекты</b>" if status == "active" else "<b>Закрытые объекты</b>"
    lines = [title, "Маржа = получено от клиента − расходы по объекту. Валюты считаются отдельно.", ""]
    lines += [_line(f) for f in rows] or ["Объектов пока нет. Они появляются сами, когда в операции указан объект "
                                          "после тире: <code>300$ Aluframe — Селхоз</code>."]
    buttons = [(f.obj.name[:40], f"obj:{f.obj.id}") for f in rows[:60]]
    extra = [[("👥 Клиенты", "cl:list"), ("💰 Долги клиентов", "objdebts:0")], [("📊 За период", "an:obj")]]
    if can_write(user):
        extra.insert(0, [("➕ Новый объект", "objnew:0")])
    extra.append([("Активные", "objlist:active") if status != "active" else ("Закрытые", "objlist:closed")])
    await reply(event, "\n".join(lines), grid(buttons, 2, extra))


@router.message(F.text == BTN_OBJECTS)
async def menu_objects(message: Message, state: FSMContext, session: AsyncSession, user: User) -> None:
    await stop_expect(state)
    await list_objects(message, session, user)


@router.callback_query(F.data.startswith("objlist:"))
async def cb_list(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    await list_objects(cb, session, user, cb.data.split(":")[1])  # type: ignore[union-attr]


async def object_card(event, session: AsyncSession, user: User, oid: int, edit: bool = True) -> None:
    f = await objects.one(session, oid)
    if f is None:
        return await reply(event, "Объект не найден.")
    o = f.obj
    lines = [f"<b>Объект · {h(o.name)}</b>" + (" · <i>закрыт</i>" if o.status == "closed" else "")]
    if o.client_name or o.client_phone:
        lines.append(f"Клиент: {h(o.client_name)}" + (f" · {h(o.client_phone)}" if o.client_phone else ""))
    contract = {c: v for c in ("USD", "UZS") if (v := o.contract(c))}
    if contract:
        lines.append(f"Договор: {_totals(contract)}" + (f" · оплатить до {fmt_date(o.due_date)}" if o.due_date else ""))
    for cur in f.currencies:
        rows = [("Получено", analytics.signed(f.income.get(cur, ZERO), cur, "+"))]
        rows += [(GROUP_LABEL.get(g, g), analytics.signed(t[cur], cur, "−")) for g, t in f.by_group.items() if t.get(cur)]
        m = f.margin(cur)
        lines += ["", f"<b>{cur}</b>", analytics.ledger_block(rows, ("Маржа", fmt_signed(m, cur)))]
        if m < 0:
            lines.append("⚠️ Объект в минусе")
        debt = f.client_debt(cur)
        if debt is not None:
            if debt > 0:
                overdue = o.due_date and o.due_date <= today()
                lines.append(f"Клиент должен: <b>{fmt_money(debt, cur)}</b>" + (" ⚠️ срок оплаты прошёл" if overdue else ""))
            elif debt < 0:
                lines.append(f"Клиент переплатил: {fmt_money(-debt, cur)}")
            else:
                lines.append("✅ Договор оплачен полностью")
    lines += ["", f"<i>Операций: {f.ops}</i>"]
    rows = [[("📜 Операции", f"objops:{oid}")] + ([("👤 Карточка клиента", f"cl:{o.client_id}")] if o.client_id else [])]
    if can_write(user):
        rows.insert(0, [("➕ Оплата от клиента", f"objpay:{oid}")])
        rows.append([("👤 Клиент", f"objed:{oid}:client"), ("📄 Договор", f"objed:{oid}:contract"),
                     ("📅 Срок оплаты", f"objed:{oid}:due")])
    if is_admin(user):
        rows.append([("✏️ Переименовать", f"objed:{oid}:name"),
                     ("🔒 Закрыть объект" if o.status == "active" else "🔓 Открыть снова", f"objst:{oid}")])
    rows.append([("⬅️ Все объекты", "objlist:active")])
    await reply(event, "\n".join(lines), kb(rows), edit=edit)


@router.callback_query(F.data.startswith("obj:"))
async def cb_card(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    await object_card(cb, session, user, int(cb.data.split(":")[1]))  # type: ignore[union-attr]


@router.callback_query(F.data.startswith("objops:"))
async def cb_ops(cb: CallbackQuery, session: AsyncSession) -> None:
    oid = int(cb.data.split(":")[1])  # type: ignore[union-attr]
    txs = (await session.scalars(select(Transaction).where(Transaction.object_id == oid)
                                 .order_by(Transaction.op_date.desc(), Transaction.id.desc()).limit(40))).unique().all()
    o = await session.get(WorkObject, oid)
    lines = [f"<b>Операции по объекту · {h(o.name if o else '')}</b>", ""]  # type: ignore[union-attr]
    lines += [analytics.tx_line(t, with_date=True) + f"  /op_{t.id}" for t in txs] or ["Операций нет."]
    await reply(cb, "\n".join(lines), kb([[("⬅️ К объекту", f"obj:{oid}")]]), edit=False)


@router.callback_query(F.data.startswith("objpay:"))
async def cb_pay(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    o = await session.get(WorkObject, int(cb.data.split(":")[1]))  # type: ignore[union-attr]
    cat = await session.scalar(select(Category).where(Category.group == "income", Category.name == "Оплата клиента"))
    await expect(state, "new_op", forced_type="income", forced_category_id=cat.id if cat else None,
                 preset_object=o.name)  # type: ignore[union-attr]
    await reply(cb, f"Оплата от клиента по объекту «{h(o.name)}».\n"  # type: ignore[union-attr]
                    "Введите сумму, например: <code>20 000 000 сум</code> или <code>1000$ (карта)</code>", edit=False)


@router.callback_query(F.data.startswith("objnew:"))
async def cb_new(cb: CallbackQuery, state: FSMContext, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    await expect(state, "object_new")
    await reply(cb, "Название нового объекта (как его будете писать после тире), например: <code>Селхоз</code>",
                edit=False)


@on_input("object_new")
async def input_new(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    await stop_expect(state)
    try:
        o = await objects.create(session, message.text or "", user)
    except ValueError as e:
        return await message.answer(f"⚠️ {e}")
    await session.commit()
    await object_card(message, session, user, o.id, edit=False)


PROMPTS = {
    "client": "Клиент: имя и телефон через запятую, например <code>Ахмад ака, +998 90 123 45 67</code> (или «-» — очистить):",
    "contract": "Сумма договора с клиентом, например <code>3000$ + 20 000 000 сум</code> (или «-» — очистить):",
    "due": "До какой даты клиент должен оплатить остаток? <code>ДД.ММ.ГГГГ</code> (или «-» — без срока):",
    "name": "Новое название объекта:",
}


@router.callback_query(F.data.startswith("objed:"))
async def cb_edit(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    _, oid, field = cb.data.split(":")  # type: ignore[union-attr]
    if not can_write(user) or (field == "name" and not is_admin(user)):
        return await deny(cb)
    await expect(state, "object_edit", oid=int(oid), field=field)
    markup = None
    if field == "client":
        from ...services import clients as clients_srv

        rows = await clients_srv.figures(session)
        markup = grid([(c.client.name[:40], f"objcl:{oid}:{c.client.id}") for c in rows[:30]], 2) if rows else None
        return await reply(cb, "Выберите клиента или напишите нового: <code>Ахмад ака, +998 90 123 45 67</code>",
                           markup, edit=False)
    await reply(cb, PROMPTS[field], markup, edit=False)


@on_input("object_edit")
async def input_edit(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    o = await session.get(WorkObject, aw["oid"])
    if o is None:
        await stop_expect(state)
        return await message.answer("Объект не найден.")
    text = (message.text or "").strip()
    clear = text == "-"
    field = aw["field"]
    if field == "client":
        from ...services import clients as clients_srv

        if clear:
            await clients_srv.link(session, o, None, user)
        else:
            name, _, phone = text.partition(",")
            try:
                c = await clients_srv.get_or_create(session, name, phone, user)
            except ValueError as e:
                return await message.answer(f"⚠️ {e}")
            await clients_srv.link(session, o, c, user)
    elif field == "contract":
        if clear:
            await objects.update(session, o, user, contract_usd=None, contract_uzs=None)
        else:
            amounts, _ = extract_amounts(text)
            if not amounts:
                return await message.answer("Укажите сумму с валютой, например <code>3000$ + 20 000 000 сум</code>")
            vals = {"USD": ZERO, "UZS": ZERO}
            for a in amounts:
                vals[a.currency] += a.amount  # type: ignore[index]
            await objects.update(session, o, user, contract_usd=vals["USD"] or None, contract_uzs=vals["UZS"] or None)
    elif field == "due":
        d = None if clear else parse_date(text)
        if not clear and d is None:
            return await message.answer("Не понял дату. Формат: ДД.ММ.ГГГГ")
        await objects.update(session, o, user, due_date=d)
    elif field == "name":
        new = " ".join(text.split())[:300]
        clash = await session.scalar(select(WorkObject.id).where(WorkObject.name.ilike(new), WorkObject.id != o.id))
        if not new or clash:
            return await message.answer("Такое название уже есть или пустое.")
        await objects.update(session, o, user, name=new)
        await session.execute(update(Transaction).where(Transaction.object_id == o.id).values(object=new))
    await stop_expect(state)
    await session.commit()
    await object_card(message, session, user, o.id, edit=False)


@router.callback_query(F.data.startswith("objst:"))
async def cb_status(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    if not is_admin(user):
        return await deny(cb)
    o = await session.get(WorkObject, int(cb.data.split(":")[1]))  # type: ignore[union-attr]
    await objects.update(session, o, user, status="closed" if o.status == "active" else "active")  # type: ignore[union-attr]
    await session.commit()
    await object_card(cb, session, user, o.id)  # type: ignore[union-attr]


@router.callback_query(F.data.startswith("objdebts:"))
async def cb_debts(cb: CallbackQuery, session: AsyncSession) -> None:
    rows = await objects.client_debts(session)
    lines = ["<b>Долги клиентов</b>", "Договор − получено, по активным объектам. Сначала — с ближайшим сроком.", ""]
    total = {"USD": ZERO, "UZS": ZERO}
    for f in rows:
        debt = {c: d for c in ("USD", "UZS") if (d := f.client_debt(c)) and d > 0}
        for c, v in debt.items():
            total[c] += v
        due = ""
        if f.obj.due_date:
            due = f" · до {fmt_date(f.obj.due_date)}" + (" ⚠️ просрочено" if f.obj.due_date <= today() else "")
        client = f" ({h(f.obj.client_name)})" if f.obj.client_name else ""
        lines.append(f"<b>{h(f.obj.name)}</b>{client} — {_totals(debt)}{due}")
    if not rows:
        lines.append("Клиенты никому не должны — или у объектов не задана сумма договора.")
    else:
        lines += ["", "<b>Итого клиенты должны</b>",
                  analytics.ledger_block([(c, fmt_money(v, c)) for c, v in total.items() if v])]
    await reply(cb, "\n".join(lines), grid([(f.obj.name[:40], f"obj:{f.obj.id}") for f in rows], 2,
                                          [[("⬅️ Объекты", "objlist:active")]]), edit=False)


async def objects_report_text(session: AsyncSession, p: Period) -> str:
    rows = [f for f in await objects.figures(session, start=p.start, end=p.end, status=None) if f.ops]
    lines = ["<b>Объекты за период</b>", f"{h(p.label)} · {fmt_date(p.start)} — {fmt_date(p.end)}", ""]
    for f in sorted(rows, key=lambda x: (-x.margin("USD"), -x.margin("UZS"))):
        lines.append(f"<b>{h(f.obj.name)}</b> — маржа {_totals({c: f.margin(c) for c in f.currencies}, signed=True)}")
        lines.append(f"    получено {_totals(f.income, signed=True)} · расходы {analytics.fmt_out(f.expense)}")
    if not rows:
        lines.append("<i>За период нет операций с объектами</i>")
    return "\n".join(lines)



@router.callback_query(F.data.startswith("objcl:"))
async def cb_pick_client(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    from ...db.models import Client
    from ...services import clients as clients_srv

    _, oid, cid = cb.data.split(":")  # type: ignore[union-attr]
    o = await session.get(WorkObject, int(oid))
    c = await session.get(Client, int(cid))
    if o is None or c is None:
        return await cb.answer("Не найдено.", show_alert=True)
    await clients_srv.link(session, o, c, user)
    await stop_expect(state)
    await session.commit()
    await object_card(cb, session, user, o.id)


# ----------------------------------------------------------------- клиенты


@router.callback_query(F.data == "cl:list")
async def cb_clients(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    from ...services import clients as clients_srv

    rows = await clients_srv.figures(session)
    lines = ["<b>Клиенты</b>", ""]
    for c in rows:
        debt = {cur: v for cur in ("USD", "UZS") if (v := c.total("debt", cur))}
        line = f"<b>{h(c.client.name)}</b>" + (f" · {h(c.client.phone)}" if c.client.phone else "")
        line += f" — объектов {len(c.objects)}" + (f", должен {_totals(debt)}" if debt else "")
        lines.append(line)
    if not rows:
        lines.append("<i>Клиентов пока нет. Укажите клиента в карточке объекта: «👤 Клиент».</i>")
    extra = [[("➕ Новый клиент", "cl:new")]] if can_write(user) else []
    await reply(cb, "\n".join(lines), grid([(c.client.name[:40], f"cl:{c.client.id}") for c in rows[:60]], 2,
                                         extra + [[("⬅️ Объекты", "objlist:active")]]))


async def client_card(event, session: AsyncSession, user: User, cid: int, edit: bool = True) -> None:
    from ...services import clients as clients_srv

    rows = await clients_srv.figures(session, cid)
    if not rows:
        return await reply(event, "Клиент не найден.")
    c = rows[0]
    lines = [f"<b>Клиент · {h(c.client.name)}</b>"]
    if c.client.phone:
        lines.append(f"Телефон: {h(c.client.phone)}")
    for cur in c.currencies:
        block = [("Договоры", fmt_money(c.total("contract", cur), cur)),
                 ("Получено", analytics.signed(c.total("received", cur), cur, "+"))]
        lines += ["", f"<b>{cur}</b>", analytics.ledger_block(block, ("Должен", fmt_money(c.total("debt", cur), cur)))]
    lines += ["", "<b>Объекты</b>"]
    for f in c.objects:
        debt = {cur: d for cur in ("USD", "UZS") if (d := f.client_debt(cur)) and d > 0}
        lines.append(f"{h(f.obj.name)}" + (f" — должен {_totals(debt)}" if debt else "")
                     + (" · <i>закрыт</i>" if f.obj.status == "closed" else ""))
    if not c.objects:
        lines.append("<i>Объектов нет</i>")
    rows_kb = [[(f.obj.name[:40], f"obj:{f.obj.id}")] for f in c.objects[:20]]
    if can_write(user):
        rows_kb.append([("✏️ Имя", f"cled:{cid}:name"), ("📞 Телефон", f"cled:{cid}:phone")])
    rows_kb.append([("⬅️ Клиенты", "cl:list")])
    await reply(event, "\n".join(lines), kb(rows_kb), edit=edit)


@router.callback_query(F.data.regexp(r"^cl:\d+$"))
async def cb_client(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    await client_card(cb, session, user, int(cb.data.split(":")[1]))  # type: ignore[union-attr]


@router.callback_query(F.data == "cl:new")
async def cb_client_new(cb: CallbackQuery, state: FSMContext, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    await expect(state, "client_new")
    await reply(cb, "Новый клиент: имя и телефон через запятую, например <code>Ахмад ака, +998 90 123 45 67</code>",
                edit=False)


@on_input("client_new")
async def input_client_new(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    from ...services import clients as clients_srv

    name, _, phone = (message.text or "").partition(",")
    try:
        c = await clients_srv.get_or_create(session, name, phone, user)
    except ValueError as e:
        return await message.answer(f"⚠️ {e}")
    await stop_expect(state)
    await session.commit()
    await client_card(message, session, user, c.id, edit=False)


@router.callback_query(F.data.startswith("cled:"))
async def cb_client_edit(cb: CallbackQuery, state: FSMContext, user: User) -> None:
    if not can_write(user):
        return await deny(cb)
    _, cid, field = cb.data.split(":")  # type: ignore[union-attr]
    await expect(state, "client_edit", cid=int(cid), field=field)
    await reply(cb, "Новое имя клиента:" if field == "name" else "Телефон клиента (или «-» — удалить):", edit=False)


@on_input("client_edit")
async def input_client_edit(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    from sqlalchemy import func as sa_func

    from ...db.models import Client
    from ...services import clients as clients_srv

    c = await session.get(Client, aw["cid"])
    text = " ".join((message.text or "").split())
    if c is None:
        await stop_expect(state)
        return await message.answer("Клиент не найден.")
    if aw["field"] == "name":
        clash = await session.scalar(select(Client.id).where(sa_func.lower(Client.name) == text.lower(), Client.id != c.id))
        if not text or clash:
            return await message.answer("Такое имя уже есть или пустое.")
        await clients_srv.update_client(session, c, user, name=text[:200])
    else:
        await clients_srv.update_client(session, c, user, phone="" if text == "-" else text[:50])
    await stop_expect(state)
    await session.commit()
    await client_card(message, session, user, c.id, edit=False)
