"""JSON API Mini App. Правила те же, что в чате: все проверки и запись идут через services/,
суммы передаются строками (Decimal), валюты не складываются, операции не удаляются."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from aiogram import Bot
from aiogram.types import BufferedInputFile
from aiohttp import web
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..bot import notify
from ..bot.ui import can_write, is_admin
from ..db.models import (
    GROUP_LABEL,
    ROLE_LABEL,
    AuditLog,
    Category,
    PartnerAccrual,
    Role,
    Transaction,
    TxStatus,
    TxType,
    User,
    WorkObject,
)
from ..db.session import session_scope
from ..money import ZERO, fmt_money, fmt_number, q
from ..services import advances, analytics, cash, debts, exports, forecast, ledger, objects, payroll
from ..services.analytics import Period
from ..services.draft import DraftAmount, TxDraft
from ..services.parser import KIND_TO_GROUP, Directory, parse_message
from ..services.resolver import KIND_LABEL, next_question
from ..services.transactions import (
    PERSON_FIELD,
    PERSON_MODEL,
    can_edit,
    cancel_transaction,
    check_negative,
    draft_from_tx,
    find_duplicates,
    get_cash_day,
    is_day_closed,
    load_directory,
    save_draft,
    search_transactions,
    update_from_draft,
)
from ..timeutil import fmt_date, fmt_dt, now, today
from .keys import BOT, SESSION, TASKS, USER

log = logging.getLogger(__name__)
routes = web.RouteTableDef()

CURS = ("USD", "UZS")
AMOUNT = re.compile(r"\d{1,15}(?:\.\d{1,2})?")
PAGE = 40
UNDO_MINUTES = 5
MAX_CLIENT_KEY = 2**53


class BadRequest(Exception):
    """Неверный запрос; текст показывается пользователю."""


# ----------------------------------------------------------------- разбор запроса


async def _body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        raise BadRequest("Запрос не понят. Обновите приложение.")
    return data


def _int(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise BadRequest(f"Не указано: {what}.")
    try:
        n = int(value)
    except ValueError:
        raise BadRequest(f"Не указано: {what}.") from None
    if not 0 < n < 2**31:
        raise BadRequest(f"Не найдено: {what}.")
    return n


def _str(value: Any, limit: int = 300) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _amount(value: Any) -> Decimal:
    if not isinstance(value, str) or not AMOUNT.fullmatch(value):
        raise BadRequest("Проверьте сумму: только число, не больше двух знаков после точки.")
    return Decimal(value)


def _date(value: Any) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise BadRequest("Проверьте дату.") from None


def _period(request: web.Request) -> Period:
    code = request.query.get("period", "month")
    if code == "custom":
        a, b = _date(request.query.get("from")), _date(request.query.get("to"))
        a, b = min(a, b), max(a, b)
        if (b - a).days > 366 * 3:
            raise BadRequest("Период не больше трёх лет.")
        return Period(a, b, "Период")
    if code not in analytics.PERIOD_LABEL:
        raise BadRequest("Неизвестный период.")
    return analytics.period_for(code)


def _need_write(user: User) -> None:
    if not can_write(user):
        raise BadRequest("У вас доступ только для просмотра.")


def _ctx(request: web.Request) -> tuple[AsyncSession, User]:
    return request[SESSION], request[USER]


# ----------------------------------------------------------------- представление


def _money(t: dict[str, Decimal]) -> dict[str, str]:
    return {c: str(t[c]) for c in CURS if t.get(c)}


def _tx(tx: Transaction) -> dict[str, Any]:
    who = tx.counterparty or (tx.category.name if tx.category else "")
    if tx.type == TxType.TRANSFER:
        out = next((i for i in tx.items if i.direction == "out"), None)
        inn = next((i for i in tx.items if i.direction == "in"), None)
        who = f"{out.account.name} → {inn.account.name}" if out and inn else "Перевод"
    return {
        "id": tx.id, "type": tx.type, "status": tx.status, "date": tx.op_date.isoformat(), "who": who,
        "category": tx.category.name if tx.category else "",
        "object": tx.object or "", "note": tx.note or "", "files": len(tx.files),
        "items": [{"account_id": i.account_id, "account": i.account.name, "currency": i.currency,
                   "amount": str(i.amount), "dir": i.direction} for i in tx.items],
    }


def _figures(f: objects.ObjectFigures) -> dict[str, Any]:
    o = f.obj
    return {
        "id": o.id, "name": o.name, "status": o.status, "client": o.client_name or "", "phone": o.client_phone or "",
        "due": o.due_date.isoformat() if o.due_date else None,
        "overdue": bool(f.has_debt and o.due_date and o.due_date < today()), "ops": f.ops, "note": o.note or "",
        "money": {c: {"income": str(f.income.get(c, ZERO)), "expense": str(f.expense.get(c, ZERO)),
                      "margin": str(f.margin(c)), "contract": str(o.contract(c) or ZERO),
                      "debt": str(f.client_debt(c)) if f.client_debt(c) is not None else None}
                  for c in f.currencies},
        "groups": [{"name": GROUP_LABEL.get(g, g), "money": _money(t)} for g, t in f.by_group.items()],
    }


# ----------------------------------------------------------------- фоновые задачи (после commit)


def _later(request: web.Request, job: Callable[[Bot, AsyncSession], Awaitable[None]]) -> None:
    """Сообщения в Telegram отправляются после ответа приложению. Вызывать только после commit."""
    bot = request.app[BOT]
    if bot is None:
        return

    async def run() -> None:
        try:
            async with session_scope() as s:
                await job(bot, s)
        except Exception as e:  # noqa: BLE001
            from ..bot import alerts

            log.exception("Mini App: не удалось отправить сообщение")
            await alerts.report("Приложение не смогло отправить сообщение в Telegram.", e)

    task = asyncio.get_running_loop().create_task(run())
    request.app[TASKS].add(task)
    task.add_done_callback(request.app[TASKS].discard)


def _notify_tx(request: web.Request, tx_id: int, user_id: int, what: str, reason: str = "") -> None:
    async def job(bot: Bot, s: AsyncSession) -> None:
        tx, author = await s.get(Transaction, tx_id), await s.get(User, user_id)
        if tx is None or author is None:
            return
        if what == "created":
            await notify.on_saved(bot, s, tx, author)
        else:
            await notify.on_changed(bot, s, tx, author, what, reason)

    _later(request, job)


# ----------------------------------------------------------------- старт и главный экран


async def _frequent(session: AsyncSession, limit: int = 8) -> list[dict[str, Any]]:
    """Кому и на что платили чаще всего за 90 дней — кнопки в форме расхода."""
    out: list[tuple[int, dict[str, Any]]] = []
    base = select(func.count(Transaction.id)).where(
        Transaction.status == TxStatus.ACTIVE, Transaction.type == TxType.EXPENSE,
        Transaction.op_date >= today() - timedelta(days=90))
    for kind, model in PERSON_MODEL.items():
        fk = getattr(Transaction, PERSON_FIELD[kind])
        q = (base.join(model, model.id == fk).where(model.is_active.is_(True))
             .add_columns(model.id, model.name).group_by(model.id, model.name))
        out += [(n, {"kind": kind, "id": i, "name": name}) for n, i, name in (await session.execute(q)).all()]
    q = (base.join(Category, Category.id == Transaction.category_id)
         .where(Category.group == "other", Category.is_active.is_(True),
                *(getattr(Transaction, f).is_(None) for f in PERSON_FIELD.values()))
         .add_columns(Category.id, Category.name).group_by(Category.id, Category.name))
    out += [(n, {"kind": "category", "id": i, "name": name}) for n, i, name in (await session.execute(q)).all()]
    out.sort(key=lambda r: (-r[0], r[1]["name"]))
    return [r for _, r in out[:limit]]


@routes.get("/api/start")
async def get_start(request: web.Request) -> web.Response:
    session, user = _ctx(request)
    d = await load_directory(session)
    balances = await ledger.latest_balances(session, today())
    rate = await ledger.current_rate(session)
    recent_objects = (await session.scalars(
        select(WorkObject.name).join(Transaction, Transaction.object_id == WorkObject.id)
        .where(WorkObject.status == "active", Transaction.status == TxStatus.ACTIVE)
        .group_by(WorkObject.name).order_by(func.max(Transaction.id).desc()).limit(6))).all()
    return web.json_response({
        "me": {"name": user.display, "role": ROLE_LABEL[Role(user.role)], "write": can_write(user), "admin": is_admin(user)},
        "today": today().isoformat(),
        "people": [{"kind": k, "id": p.id, "name": p.name} for k in KIND_LABEL for p in d.people(k)],
        "categories": [{"id": c.id, "group": c.group, "name": c.name} for c in d.categories
                       if c.group in ("other", "income")],
        "accounts": [{"id": a.id, "name": a.name, "currency": a.currency, "default": a.is_default,
                      "balance": str(balances.get(a.id, ZERO))} for a in d.accounts],
        "rate": str(rate.rate) if rate else None,
        "objects": sorted(d.objects, key=str.lower), "recent_objects": list(recent_objects),
        "frequent": await _frequent(session),
        "periods": [{"code": c, "name": n} for c, n in analytics.PERIODS],
    })


@routes.get("/api/home")
async def get_home(request: web.Request) -> web.Response:
    session, user = _ctx(request)
    day = today()
    cd = await get_cash_day(session, day)
    summary = await ledger.period_summary(session, day, day)
    accounts = {a.id for a in await ledger.cash_accounts(session)}
    latest = await ledger.latest_balances(session, day)
    balances = []
    for cur, s in summary.items():
        rows = [r for r in s.accounts if r.account_id in accounts]
        balances.append({
            "currency": cur, "total": str(sum((latest.get(r.account_id, ZERO) for r in rows), ZERO)),
            "income": str(s.income), "expense": str(s.expense),
            "accounts": [{"id": r.account_id, "name": r.account_name, "amount": str(latest.get(r.account_id, ZERO))}
                         for r in rows],
        })
    notes: list[dict[str, str]] = []
    fc = await forecast.build(session, day)
    for cur in fc.currencies:
        low, low_day = fc.minimum(cur)
        if low < 0:
            notes.append({"kind": "warn", "to": "forecast",
                          "text": f"{fmt_date(low_day)} не хватит {fmt_money(-low, cur)}"})
    late = await objects.overdue(session, day)
    for f in late[:3]:
        debt = " и ".join(fmt_money(v, c) for c in CURS if (v := f.client_debt(c)) and v > 0)
        notes.append({"kind": "debt", "to": f"object/{f.obj.id}",
                      "text": f"{f.obj.name}: клиент должен {debt}, срок {fmt_date(f.obj.due_date)}"})  # type: ignore[arg-type]
    if len(late) > 3:
        notes.append({"kind": "debt", "to": "debts", "text": f"Ещё просрочено объектов: {len(late) - 3}"})
    last = (await session.scalars(select(Transaction).where(Transaction.status == TxStatus.ACTIVE)
                                  .order_by(Transaction.op_date.desc(), Transaction.id.desc()).limit(8))).unique().all()
    return web.json_response({
        "day": {"date": day.isoformat(), "status": cd.status if cd else "none",
                "first": cd is None and not await cash.has_history(session, day)},
        "balances": balances, "notes": notes, "last": [_tx(t) for t in last],
    })


# ----------------------------------------------------------------- кассовый день


@routes.post("/api/day/open")
async def post_open(request: web.Request) -> web.Response:
    session, user = _ctx(request)
    _need_write(user)
    if not await cash.has_history(session, today()):
        raise BadRequest("Это первый день учёта: начальные остатки введите в чате с ботом, кнопка «Открыть кассу».")
    await cash.open_day(session, today(), user, None)
    return web.json_response({"ok": True})


@routes.post("/api/day/close")
async def post_close(request: web.Request) -> web.Response:
    session, user = _ctx(request)
    _need_write(user)
    raw = (await _body(request)).get("actual") or {}
    if not isinstance(raw, dict):
        raise BadRequest("Проверьте остатки.")
    allowed = {a.id for a in await ledger.cash_accounts(session)}
    actual = {_int(k, "счёт"): _amount(v) for k, v in raw.items()}
    if not set(actual) <= allowed:
        raise BadRequest("Счёт не найден.")
    day, uid = today(), user.id
    await cash.close_day(session, day, user, actual)
    await session.commit()

    async def job(bot: Bot, s: AsyncSession) -> None:
        author = await s.get(User, uid)
        if author is not None:
            await notify.on_day_closed(bot, s, author, await analytics.daily_report_text(s, day))

    _later(request, job)
    return web.json_response({"ok": True})


# ----------------------------------------------------------------- операции: просмотр


@routes.get("/api/tx")
async def get_list(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    q = _str(request.query.get("q", ""), 100)
    if q:
        rows = await search_transactions(session, q, limit=PAGE)
        return web.json_response({"items": [_tx(t) for t in rows], "more": False})
    p = _period(request)
    offset = request.query.get("offset", "0")
    offset_n = int(offset) if offset.isdecimal() and len(offset) < 8 else 0
    stmt = (select(Transaction).where(Transaction.op_date >= p.start, Transaction.op_date <= p.end,
                                      Transaction.status == TxStatus.ACTIVE)
            .order_by(Transaction.op_date.desc(), Transaction.id.desc()).limit(PAGE + 1).offset(offset_n))
    if (type_ := request.query.get("type")) in (TxType.EXPENSE, TxType.INCOME, TxType.TRANSFER):
        stmt = stmt.where(Transaction.type == type_)
    rows = list((await session.scalars(stmt)).unique().all())
    return web.json_response({"items": [_tx(t) for t in rows[:PAGE]], "more": len(rows) > PAGE})


ACTION = {"create": "Записал", "create_backdated": "Записал задним числом", "update": "Изменил", "cancel": "Отменил",
          "link_accrual": "Зачёл в долг", "attach_file": "Приложил фото"}


async def _get_tx(session: AsyncSession, request: web.Request) -> Transaction:
    tx = await session.get(Transaction, _int(request.match_info["id"], "операция"))
    if tx is None:
        raise BadRequest("Операция не найдена.")
    return tx


def _can_undo(tx: Transaction, user: User) -> bool:
    return bool(tx.author_id == user.id and tx.created_at and now() - tx.created_at <= timedelta(minutes=UNDO_MINUTES))


@routes.get(r"/api/tx/{id:\d+}")
async def get_one(request: web.Request) -> web.Response:
    session, user = _ctx(request)
    tx = await _get_tx(session, request)
    ok, why = await can_edit(session, user, tx)
    active = tx.status == TxStatus.ACTIVE
    kind = next((k for k, f in PERSON_FIELD.items() if getattr(tx, f)), None)
    history = (await session.scalars(select(AuditLog).where(
        AuditLog.entity == "transaction", AuditLog.entity_id == tx.id).order_by(AuditLog.id))).unique().all()
    return web.json_response(_tx(tx) | {
        "can_edit": ok and active, "why": "" if ok else why, "undo": ok and active and _can_undo(tx, user),
        "version": tx.version, "raw": tx.raw_text or "", "category_id": tx.category_id,
        "person": {"kind": kind, "id": getattr(tx, PERSON_FIELD[kind]), "name": tx.counterparty} if kind else None,
        "photos": [f.id for f in tx.files if f.kind == "photo"],
        "accrual_id": tx.accrual_id, "rate": str(tx.exchange_rate) if tx.exchange_rate else None,
        "history": [{"action": ACTION.get(a.action, a.action), "who": a.user.display if a.user else "—",
                     "at": fmt_dt(a.created_at), "reason": a.reason or ""} for a in history],
    })


@routes.post(r"/api/tx/{id:\d+}/files")
async def post_files(request: web.Request) -> web.Response:
    """Фото чека хранится в Telegram: присылаем его в чат."""
    session, user = _ctx(request)
    tx = await _get_tx(session, request)
    files, chat, caption = [(f.kind, f.file_id) for f in tx.files], user.telegram_id, f"Операция #{tx.id}"
    if not files:
        raise BadRequest("К операции не приложены фото.")

    async def job(bot: Bot, _: AsyncSession) -> None:
        for kind, fid in files:
            await (bot.send_photo if kind == "photo" else bot.send_document)(chat, fid, caption=caption)

    _later(request, job)
    return web.json_response({"ok": True})


# ----------------------------------------------------------------- операции: запись


async def _draft(session: AsyncSession, user: User, body: dict[str, Any]) -> tuple[TxDraft, Transaction | None]:
    """Черновик из формы. Всё, что пришло с телефона, проверяется заново по базе."""
    tx: Transaction | None = None
    if body.get("id") is not None:
        tx = await session.get(Transaction, _int(body["id"], "операция"))
        if tx is None:
            raise BadRequest("Операция не найдена.")
        ok, why = await can_edit(session, user, tx)
        if not ok:
            raise BadRequest(why)
        if tx.version != body.get("version"):
            raise BadRequest("Операцию уже изменил кто-то другой. Откройте её заново.")
        d = draft_from_tx(tx)
    else:
        d = TxDraft(raw_text=_str(body.get("raw"), 1000))

    d.type = body.get("type")
    if d.type not in (TxType.EXPENSE, TxType.INCOME, TxType.TRANSFER):
        raise BadRequest("Выберите: расход, приход или перевод.")
    if tx is not None and (tx.type == TxType.TRANSFER) != (d.type == TxType.TRANSFER):
        raise BadRequest("Перевод нельзя превратить в расход или приход. Отмените операцию и запишите новую.")

    d.op_date = _date(body.get("date"))
    if d.op_date > today():
        raise BadRequest("Дата ещё не наступила.")
    if d.op_date.year < 2000:
        raise BadRequest("Проверьте дату.")
    d.is_backdated = d.op_date < today()

    if d.type == TxType.TRANSFER:
        await _set_transfer(session, d, tx, body)
        return d, tx

    # суммы и счета
    raw_items = body.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise BadRequest("Укажите сумму.")
    if len(raw_items) > 6:
        raise BadRequest("Слишком много сумм в одной операции.")
    directory = await load_directory(session)
    allowed = {a.id: a for a in directory.accounts}
    kept = {i.account_id: i.currency for i in tx.items} if tx else {}  # счёт операции мог быть подотчётным
    d.amounts = []
    for it in raw_items:
        if not isinstance(it, dict):
            raise BadRequest("Укажите сумму.")
        amount, cur, acc = _amount(it.get("amount")), it.get("currency"), _int(it.get("account_id"), "счёт")
        if amount <= 0:
            raise BadRequest("Сумма должна быть больше нуля.")
        if cur not in CURS:
            raise BadRequest("Выберите валюту: доллары или сумы.")
        if acc not in allowed and acc not in kept:
            raise BadRequest("Счёт не найден или закрыт.")
        d.amounts.append(DraftAmount(amount, cur, acc))

    # кому / категория
    await _set_who(session, d, tx, body)
    d.object = _str(body.get("object"))
    d.note = _str(body.get("note"), 1000)

    # зачёт в долг партнёру
    d.accrual_id = _int(body["accrual_id"], "долг") if body.get("accrual_id") else None
    if d.accrual_id:
        accrual = await session.get(PartnerAccrual, d.accrual_id)
        if accrual is not None and all(a.currency != accrual.currency for a in d.amounts):
            raise BadRequest("Долг в другой валюте: зачесть эту оплату нельзя.")
    return d, tx


def _by_rate(amount: Decimal, src_currency: str, rate: Decimal) -> Decimal:
    return q(amount * rate) if src_currency == "USD" else q(amount / rate)


async def _set_transfer(session: AsyncSession, d: TxDraft, tx: Transaction | None, body: dict[str, Any]) -> None:
    """Перевод между счетами или обмен валюты: сколько отдали, сколько получили и по какому курсу."""
    directory = await load_directory(session)
    allowed = {a.id: a for a in directory.accounts}
    if tx is not None:  # выдача под отчёт тоже перевод: её счёт не в общем списке
        allowed |= {i.account_id: i.account for i in tx.items}
    src = allowed.get(_int(body.get("from_id"), "счёт списания"))
    dst = allowed.get(_int(body.get("to_id"), "счёт зачисления"))
    if src is None or dst is None:
        raise BadRequest("Счёт не найден или закрыт.")
    if src.id == dst.id:
        raise BadRequest("Выберите два разных счёта.")
    amount = _amount(body.get("amount"))
    if src.currency == dst.currency:
        d.to_amount, d.exchange_rate = amount, None
    else:
        d.to_amount, d.exchange_rate = _amount(body.get("to_amount")), _amount(body.get("rate"))
        if not 0 < d.exchange_rate < 10**7:
            raise BadRequest("Проверьте курс: сколько сум за 1 $.")
    if amount <= 0 or d.to_amount <= 0:
        raise BadRequest("Сумма должна быть больше нуля.")
    d.from_account_id, d.to_account_id = src.id, dst.id
    d.amounts = [DraftAmount(amount, src.currency, src.id)]
    d.note = _str(body.get("note"), 1000)
    if tx is None:
        d.raw_text = f"Перевод {src.name} → {dst.name}"


async def _rate_warnings(session: AsyncSession, d: TxDraft) -> list[str]:
    """Опечатки в обмене: сумма не сходится с курсом, курс далёк от текущего."""
    if d.type != TxType.TRANSFER or not d.exchange_rate or d.to_amount is None:
        return []
    out, a = [], d.amounts[0]
    other = "UZS" if a.currency == "USD" else "USD"
    expected = _by_rate(a.amount, a.currency or "USD", d.exchange_rate)
    if abs(expected - d.to_amount) > max(expected / 100, Decimal("0.01")):
        out.append(f"По курсу {fmt_number(d.exchange_rate)} должно получиться {fmt_money(expected, other)}, "
                   f"а указано {fmt_money(d.to_amount, other)}.")
    now_rate = await ledger.current_rate(session, d.op_date)
    if now_rate and abs(d.exchange_rate - now_rate.rate) > now_rate.rate / 10:
        out.append(f"Курс {fmt_number(d.exchange_rate)} сильно отличается от текущего: {fmt_number(now_rate.rate)}.")
    return out


async def _set_who(session: AsyncSession, d: TxDraft, tx: Transaction | None, body: dict[str, Any]) -> None:
    person, cat_id = body.get("person"), body.get("category_id")
    d.group = d.category_id = d.counterparty_kind = d.counterparty_id = d.counterparty_name = None
    if isinstance(person, dict):
        kind = person.get("kind")
        if kind not in PERSON_MODEL:
            raise BadRequest("Выберите, кто это: сотрудник, сборщик или партнёр.")
        d.counterparty_kind = kind
        if person.get("id") is not None:
            p = await session.get(PERSON_MODEL[kind], _int(person["id"], "получатель"))
            if p is None:
                raise BadRequest("Получатель не найден.")
            d.counterparty_id, d.counterparty_name = p.id, p.name
        else:
            d.counterparty_name = _str(person.get("name"), 200)
            if not d.counterparty_name:
                raise BadRequest("Укажите имя получателя.")
    if cat_id is not None:
        c = await session.get(Category, _int(cat_id, "категория"))
        if c is None or (not c.is_active and not (tx and tx.category_id == c.id)):
            raise BadRequest("Категория не найдена.")
        if (c.group == "income") != (d.type == TxType.INCOME):
            raise BadRequest("Выберите категорию прихода." if d.type == TxType.INCOME else "Выберите категорию расхода.")
        if d.counterparty_kind and c.group in KIND_TO_GROUP.values() and c.group != KIND_TO_GROUP[d.counterparty_kind]:
            raise BadRequest("Категория не подходит получателю.")
        d.category_id, d.group = c.id, c.group
    elif d.type == TxType.EXPENSE and d.counterparty_kind:
        d.group = KIND_TO_GROUP[d.counterparty_kind]
    else:
        raise BadRequest("Выберите, откуда пришли деньги." if d.type == TxType.INCOME
                         else "Выберите, кому или на что.")


async def _warnings(session: AsyncSession, d: TxDraft) -> list[str]:
    out = [f"Остаток «{w.account.name}» уйдёт в минус: {fmt_money(w.balance_after, w.account.currency)}."
           for w in await check_negative(session, d)]
    out += await _rate_warnings(session, d)
    for t in (await find_duplicates(session, d))[:3]:
        out.append(f"Похожая операция за этот день уже есть: #{t.id}.")
    day = d.op_date or today()
    if day < today() and await is_day_closed(session, day):
        out.append(f"День {fmt_date(day)} закрыт. Остатки после него будут пересчитаны.")
    return out


@routes.post("/api/tx")
async def post_tx(request: web.Request) -> web.Response:
    """Запись или изменение. Если есть предупреждения, ничего не сохраняется: приложение показывает их
    и повторяет запрос с confirm=true."""
    session, user = _ctx(request)
    _need_write(user)
    body = await _body(request)
    d, tx = await _draft(session, user, body)
    if tx is None:
        # ключ формы: повторная отправка при плохой связи не создаст вторую операцию.
        # Номера сообщений Telegram положительные, поэтому с ними ключ не пересекается.
        key = body.get("key")
        if isinstance(key, bool) or not isinstance(key, int) or not 0 < key < MAX_CLIENT_KEY:
            raise BadRequest("Запрос не понят. Обновите приложение.")
        d.source_chat_id, d.source_message_id = user.telegram_id, -key
        saved = await session.scalar(select(Transaction).where(
            Transaction.source_chat_id == d.source_chat_id, Transaction.source_message_id == -key))
        if saved is not None:
            return web.json_response({"id": saved.id, "created": False})
    if body.get("confirm") is not True and (warnings := await _warnings(session, d)):
        return web.json_response({"warnings": warnings})
    if tx is None:
        tx, created = await save_draft(session, d, user)
        what = "created"
    else:
        tx = await update_from_draft(session, tx, d, user)
        created, what = True, "update"
    tx_id = tx.id
    await session.commit()
    if created:
        _notify_tx(request, tx_id, user.id, what)
    return web.json_response({"id": tx_id, "created": what == "created"})


@routes.post(r"/api/tx/{id:\d+}/cancel")
async def post_cancel(request: web.Request) -> web.Response:
    session, user = _ctx(request)
    _need_write(user)
    tx = await _get_tx(session, request)
    ok, why = await can_edit(session, user, tx)
    if not ok:
        raise BadRequest(why)
    reason = _str((await _body(request)).get("reason"), 500)
    if not reason and _can_undo(tx, user):
        reason = "Отменено автором сразу после записи"
    await cancel_transaction(session, tx, user, reason)
    await session.commit()
    _notify_tx(request, tx.id, user.id, "cancel", reason)
    return web.json_response({"ok": True})


def _prefill(d: TxDraft, directory: Directory) -> dict[str, Any]:
    """Что удалось понять из строки. Чего бот не понял, остаётся пустым: человек выбирает сам."""
    next_question(d, directory)  # подставляет счета по умолчанию там, где это однозначно
    person = None
    if d.counterparty_kind and d.counterparty_name and not d.ambiguous:
        person = {"kind": d.counterparty_kind, "id": d.counterparty_id, "name": d.counterparty_name}
    return {
        "type": d.type, "person": person,
        "category_id": d.category_id if d.group in ("other", "income") else None,
        "unknown": d.unknown_name or "",
        "items": [{"amount": str(a.amount), "currency": a.currency, "account_id": a.account_id} for a in d.amounts],
        "object": d.object, "note": d.note, "raw": d.raw_text,
    }


@routes.post("/api/parse")
async def post_parse(request: web.Request) -> web.Response:
    """«500$ Охун — BYD» → заполненная форма. Ничего не сохраняет."""
    session, user = _ctx(request)
    _need_write(user)
    text = _str((await _body(request)).get("text"), 500)
    if not text:
        raise BadRequest("Напишите операцию, например: 500$ Охун — BYD")
    directory = await load_directory(session)
    d = parse_message(text, directory)
    if not d.amounts:
        raise BadRequest("Не нашёл сумму. Пример: 500$ Охун — BYD")
    return web.json_response(_prefill(d, directory))


@routes.get(r"/api/partner/{id:\d+}/debts")
async def get_partner_debts(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    rows = await debts.list_debts(session, _int(request.match_info["id"], "партнёр"))
    return web.json_response({"items": [
        {"id": r.accrual.id, "date": r.accrual.accrual_date.isoformat(), "object": r.accrual.object or "",
         "currency": r.accrual.currency, "left": str(r.remaining)} for r in rows]})


# ----------------------------------------------------------------- объекты


@routes.get("/api/objects")
async def get_objects(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    status = "closed" if request.query.get("status") == "closed" else "active"
    rows = await objects.figures(session, status=status)
    rows.sort(key=lambda f: (not (f.has_debt and f.obj.due_date and f.obj.due_date < today()), f.obj.name.lower()))
    return web.json_response({"items": [_figures(f) for f in rows]})


@routes.get(r"/api/objects/{id:\d+}")
async def get_object(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    f = await objects.one(session, _int(request.match_info["id"], "объект"))
    if f is None:
        raise BadRequest("Объект не найден.")
    txs = (await session.scalars(select(Transaction).where(
        Transaction.object_id == f.obj.id, Transaction.status == TxStatus.ACTIVE)
        .order_by(Transaction.op_date.desc(), Transaction.id.desc()).limit(50))).unique().all()
    return web.json_response(_figures(f) | {"tx": [_tx(t) for t in txs]})


# ----------------------------------------------------------------- отчёты


@routes.get("/api/report")
async def get_report(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    p = _period(request)
    summary = await ledger.period_summary(session, p.start, p.end)
    daily = await analytics.daily(session, p.start, min(p.end, today()))
    days = (min(p.end, today()) - p.start).days + 1
    mode = "day" if days <= 31 else "week" if days <= 120 else "month"
    bars: list[dict[str, Any]] = []
    if days > 0:
        d = p.start
        while d <= min(p.end, today()):
            key = d if mode == "day" else max(p.start, d - timedelta(days=d.weekday()) if mode == "week"
                                                 else d.replace(day=1))
            if not bars or bars[-1]["date"] != key.isoformat():
                bars.append({"date": key.isoformat(), "USD": ZERO, "UZS": ZERO})
            for c, v in daily.get(d, {}).items():
                bars[-1][c] += v
            d += timedelta(days=1)
    people = []
    for kind, label in KIND_LABEL.items():
        for name, t, n in await analytics.by_person(session, kind, p.start, p.end):
            people.append({"name": name, "kind": label, "money": _money(t), "count": n})
    return web.json_response({
        "from": p.start.isoformat(), "to": p.end.isoformat(), "label": p.label, "mode": mode,
        "summary": [{"currency": c, "opening": str(s.opening), "income": str(s.income), "expense": str(s.expense),
                     "transfer": str(s.transfer_in - s.transfer_out), "adjustment": str(s.adjustment),
                     "closing": str(s.closing)} for c, s in summary.items()],
        "categories": [{"name": n, "group": GROUP_LABEL.get(g, g), "money": _money(t), "count": c}
                       for g, n, t, c in await analytics.by_category(session, p.start, p.end)],
        "income": [{"name": n, "group": "", "money": _money(t), "count": c}
                   for _, n, t, c in await analytics.by_category(session, p.start, p.end, TxType.INCOME)],
        "people": people,
        "bars": [{**b, "USD": str(b["USD"]), "UZS": str(b["UZS"])} for b in bars],
    })


@routes.post("/api/report/send")
async def post_report_send(request: web.Request) -> web.Response:
    """PDF или Excel приходит в чат: оттуда его удобно переслать."""
    _, user = _ctx(request)
    p, fmt, chat = _period(request), request.query.get("format"), user.telegram_id
    if fmt not in ("pdf", "xlsx"):
        raise BadRequest("Выберите PDF или Excel.")
    p.label = "Период"

    async def job(bot: Bot, s: AsyncSession) -> None:
        data = await (exports.pdf_report if fmt == "pdf" else exports.excel_report)(s, p)
        await bot.send_document(chat, BufferedInputFile(data, exports.export_filename("report", p, fmt)),
                                caption=f"{'PDF' if fmt == 'pdf' else 'Excel'}: {p.title}")

    _later(request, job)
    return web.json_response({"ok": True})


@routes.get("/api/payroll")
async def get_payroll(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    shift = -1 if request.query.get("month") == "prev" else 0
    start, end = payroll.month_bounds(today(), shift)
    sh = await payroll.sheet(session, start, end)
    return web.json_response({
        "month": payroll.month_label(start), "current": shift == 0,
        "rows": [{"id": r.employee.id, "name": r.employee.name, "active": r.employee.is_active,
                  "money": {c: {"salary": str(r.salary[c]) if c in r.salary else None, "paid": str(r.paid.get(c, ZERO)),
                                "left": str(r.left(c))} for c in r.currencies}} for r in sh.rows],
        "total": {c: {w: str(sh.total(w, c)) for w in ("salary", "paid", "left")} for c in sh.currencies},
    })


@routes.get("/api/debts")
async def get_debts(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    return web.json_response({
        "clients": [_figures(f) for f in await objects.client_debts(session)],
        "partners": [{"id": x.partner.id, "name": x.partner.name, "currency": x.currency, "left": str(x.remaining)}
                     for x in await debts.summary(session) if x.remaining > 0],
        "holders": [{"name": x.name, "money": {c: str(v) for c, v in x.balance.items() if v}}
                    for x in await advances.holders(session, only_with_money=True)],
    })


@routes.get("/api/forecast")
async def get_forecast(request: web.Request) -> web.Response:
    session, _ = _ctx(request)
    fc = await forecast.build(session, today())
    curs = []
    for c in fc.currencies:
        low, low_day = fc.minimum(c)
        curs.append({"currency": c, "now": str(fc.now.get(c, ZERO)), "out": str(-fc.total(c, -1)),
                     "in": str(fc.total(c, 1)), "end": str(fc.end_balance(c)), "low": str(low),
                     "low_date": low_day.isoformat()})
    return web.json_response({
        "from": fc.start.isoformat(), "to": fc.end.isoformat(), "currencies": curs,
        "events": [{"date": e.day.isoformat(), "title": e.title, "currency": e.currency, "amount": str(e.amount)}
                   for e in fc.events],
        "outside": [{"name": n, "money": _money(m)} for n, m in (
            ("Просрочено клиентами", {c: sum((v for _, cur, v in fc.overdue if cur == c), ZERO) for c in CURS}),
            ("Долги клиентов без срока", fc.undated), ("Осталось зарплат за месяц", fc.salaries_left),
            ("Мы должны партнёрам", fc.partner_debt)) if any(m.values())],
    })
