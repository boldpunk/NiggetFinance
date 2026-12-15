"""Создание, изменение и отмена финансовых операций."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import (
    Account,
    Assembler,
    CashDay,
    Category,
    DailyBalance,
    Employee,
    Partner,
    PartnerAccrual,
    Role,
    Transaction,
    TransactionItem,
    TxStatus,
    TxType,
    TransactionFile,
    User,
    WorkObject,
)
from ..money import ZERO, q
from ..timeutil import now, today
from . import audit, ledger
from .draft import DraftAmount, TxDraft
from .parser import AccountEntry, CategoryEntry, Directory, DirEntry

PERSON_MODEL = {"employee": Employee, "assembler": Assembler, "partner": Partner}
PERSON_FIELD = {"employee": "employee_id", "assembler": "assembler_id", "partner": "partner_id"}


class TxError(Exception):
    """Ошибка бизнес-правила; текст показывается пользователю."""


async def load_directory(session: AsyncSession) -> Directory:
    def entries(rows) -> list[DirEntry]:
        return [DirEntry(r.id, r.name, r.alias_list) for r in rows]

    emp = (await session.scalars(select(Employee).where(Employee.is_active.is_(True)).order_by(Employee.name))).all()
    asm = (await session.scalars(select(Assembler).where(Assembler.is_active.is_(True)).order_by(Assembler.name))).all()
    par = (await session.scalars(select(Partner).where(Partner.is_active.is_(True)).order_by(Partner.name))).all()
    cats = (
        await session.scalars(select(Category).where(Category.is_active.is_(True)).order_by(Category.sort, Category.id))
    ).all()
    accs = (
        await session.scalars(
            select(Account).where(Account.is_active.is_(True), Account.kind != "advance").order_by(Account.sort, Account.id)
        )
    ).all()
    return Directory(
        employees=entries(emp),
        assemblers=entries(asm),
        partners=entries(par),
        categories=[CategoryEntry(c.id, c.group, c.name, c.keyword_list) for c in cats],
        accounts=[AccountEntry(a.id, a.name, a.currency, a.kind, a.is_default) for a in accs],
        hidden_accounts=[AccountEntry(a.id, a.name, a.currency, a.kind, False) for a in (
            await session.scalars(select(Account).where(Account.kind == "advance"))).all()],
        objects=list((await session.scalars(select(WorkObject.name).where(WorkObject.status == "active"))).all()),
    )


async def category_for_group(session: AsyncSession, group: str) -> Category | None:
    return await session.scalar(
        select(Category).where(Category.group == group, Category.is_active.is_(True)).order_by(Category.sort).limit(1)
    )


# ----------------------------------------------------------------- кассовый день


async def get_cash_day(session: AsyncSession, day: date) -> CashDay | None:
    return await session.scalar(select(CashDay).where(CashDay.day == day))


async def is_day_closed(session: AsyncSession, day: date) -> bool:
    cd = await get_cash_day(session, day)
    return cd is not None and cd.status == "closed"


# ----------------------------------------------------------------- проверки


@dataclass
class NegativeWarning:
    account: Account
    balance_after: Decimal


async def check_negative(session: AsyncSession, d: TxDraft) -> list[NegativeWarning]:
    """Проверяет, не уйдёт ли остаток какого-либо счёта в минус после операции."""
    outs: dict[int, Decimal] = {}
    if d.type == TxType.EXPENSE:
        for a in d.amounts:
            if a.account_id:
                outs[a.account_id] = outs.get(a.account_id, ZERO) + a.amount
    elif d.type == TxType.TRANSFER and d.from_account_id and d.amounts:
        outs[d.from_account_id] = d.amounts[0].amount
    if not outs:
        return []
    op_day = d.op_date or today()
    at_day = await ledger.current_balances(session, op_day)
    latest = await ledger.latest_balances(session, max(op_day, today()))
    # при редактировании — вернуть старые суммы операции
    old: dict[int, Decimal] = {}
    if d.edit_tx_id:
        tx = await session.get(Transaction, d.edit_tx_id)
        if tx is not None and tx.status == TxStatus.ACTIVE:
            for i in tx.items:
                sign = Decimal(1) if i.direction == "out" else Decimal(-1)
                old[i.account_id] = old.get(i.account_id, ZERO) + sign * i.amount
    warnings = []
    for aid, amount in outs.items():
        after = min(at_day.get(aid, ZERO), latest.get(aid, ZERO)) + old.get(aid, ZERO) - amount
        if after < 0:
            acc = await session.get(Account, aid)
            if acc is not None:
                warnings.append(NegativeWarning(acc, after))
    return warnings


async def find_duplicates(session: AsyncSession, d: TxDraft) -> list[Transaction]:
    """Похожие операции в тот же день: тот же получатель/категория и те же суммы."""
    if d.type == TxType.TRANSFER or not d.amounts:
        return []
    op_day = d.op_date or today()
    stmt = select(Transaction).where(
        Transaction.status == TxStatus.ACTIVE, Transaction.op_date == op_day, Transaction.type == d.type
    )
    if d.edit_tx_id:
        stmt = stmt.where(Transaction.id != d.edit_tx_id)
    if d.counterparty_id and d.counterparty_kind:
        stmt = stmt.where(getattr(Transaction, PERSON_FIELD[d.counterparty_kind]) == d.counterparty_id)
    elif d.category_id:
        stmt = stmt.where(Transaction.category_id == d.category_id)
    else:
        return []
    want = sorted((a.currency or "", q(a.amount)) for a in d.amounts)
    out = []
    for tx in (await session.scalars(stmt)).unique().all():
        have = sorted((i.currency, q(i.amount)) for i in tx.items)
        if have == want:
            out.append(tx)
    return out


def validate(d: TxDraft) -> None:
    if d.type not in (TxType.EXPENSE, TxType.INCOME, TxType.TRANSFER):
        raise TxError("Не указан тип операции.")
    if not d.amounts:
        raise TxError("Не указана сумма.")
    for a in d.amounts:
        if a.currency not in ("USD", "UZS"):
            raise TxError("Не указана валюта.")
        if a.amount <= 0:
            raise TxError("Сумма должна быть больше нуля.")
    if d.type == TxType.TRANSFER:
        if not d.from_account_id or not d.to_account_id:
            raise TxError("Укажите счёт списания и счёт зачисления.")
        if d.from_account_id == d.to_account_id:
            raise TxError("Счета списания и зачисления совпадают.")
        if d.to_amount is None or d.to_amount <= 0:
            raise TxError("Не указана сумма зачисления.")
    else:
        for a in d.amounts:
            if not a.account_id:
                raise TxError("Не указан счёт.")
        if d.type == TxType.EXPENSE and d.group in ("salary", "partner", "assembler"):
            if not d.counterparty_id and not d.counterparty_name:
                raise TxError("Не указан получатель.")
        if not d.category_id and d.group not in ("salary", "partner", "assembler"):
            raise TxError("Не указана категория.")


async def _ensure_counterparty(session: AsyncSession, d: TxDraft, user: User) -> int | None:
    if not d.counterparty_kind:
        return None
    model = PERSON_MODEL[d.counterparty_kind]
    if d.counterparty_id:
        return d.counterparty_id
    if not d.counterparty_name:
        return None
    existing = await session.scalar(select(model).where(func.lower(model.name) == d.counterparty_name.lower()))
    if existing is not None:
        if not existing.is_active:
            existing.is_active = True
        d.counterparty_id = existing.id
        return existing.id
    person = model(name=d.counterparty_name.strip())
    session.add(person)
    await session.flush()
    await audit.log(session, user.id, "create", d.counterparty_kind, person.id, after={"name": person.name},
                    reason="Добавлен автоматически при записи операции")
    d.counterparty_id = person.id
    return person.id


async def _resolve_category(session: AsyncSession, d: TxDraft) -> int | None:
    if d.category_id:
        return d.category_id
    if d.type == TxType.EXPENSE and d.group in ("salary", "partner", "assembler"):
        c = await category_for_group(session, d.group)
        return c.id if c else None
    return None


async def ensure_object(session: AsyncSession, name: str, user: User | None) -> WorkObject | None:
    """Находит объект по названию (без учёта регистра) или создаёт новый."""
    name = " ".join((name or "").split())[:300]
    if not name:
        return None
    obj = await session.scalar(select(WorkObject).where(func.lower(WorkObject.name) == name.lower()))
    if obj is None:
        obj = WorkObject(name=name, author_id=user.id if user else None)
        session.add(obj)
        await session.flush()
        await audit.log(session, user.id if user else None, "create", "object", obj.id, after={"name": name},
                        reason="Добавлен автоматически при записи операции")
    return obj


async def _accounts_by_id(session: AsyncSession, ids: set[int]) -> dict[int, Account]:
    rows = (await session.scalars(select(Account).where(Account.id.in_(ids)))).all() if ids else []
    return {a.id: a for a in rows}


async def _build_items(session: AsyncSession, d: TxDraft) -> list[TransactionItem]:
    items: list[TransactionItem] = []
    if d.type == TxType.TRANSFER:
        accs = await _accounts_by_id(session, {d.from_account_id, d.to_account_id})  # type: ignore[arg-type]
        src, dst = accs.get(d.from_account_id), accs.get(d.to_account_id)  # type: ignore[arg-type]
        if src is None or dst is None:
            raise TxError("Счёт не найден.")
        amount_out = q(d.amounts[0].amount)
        if d.amounts[0].currency != src.currency:
            raise TxError("Валюта суммы списания не совпадает с валютой счёта.")
        amount_in = q(d.to_amount or ZERO)
        if src.currency != dst.currency and not d.exchange_rate:
            raise TxError("Для перевода между разными валютами укажите курс.")
        if src.currency == dst.currency and amount_in != amount_out:
            raise TxError("При переводе в одной валюте суммы списания и зачисления должны совпадать.")
        items.append(TransactionItem(account_id=src.id, currency=src.currency, amount=amount_out, direction="out"))
        items.append(TransactionItem(account_id=dst.id, currency=dst.currency, amount=amount_in, direction="in"))
        return items

    accs = await _accounts_by_id(session, {a.account_id for a in d.amounts if a.account_id})
    direction = "out" if d.type == TxType.EXPENSE else "in"
    for a in d.amounts:
        acc = accs.get(a.account_id)  # type: ignore[arg-type]
        if acc is None:
            raise TxError("Счёт не найден.")
        if acc.currency != a.currency:
            raise TxError(f"Счёт «{acc.name}» ведётся в {acc.currency}, а сумма указана в {a.currency}.")
        items.append(TransactionItem(account_id=acc.id, currency=a.currency, amount=q(a.amount), direction=direction))
    return items


async def _needs_recalc(session: AsyncSession, day: date) -> bool:
    later = await session.scalar(select(func.count(DailyBalance.id)).where(DailyBalance.day >= day))
    return bool(later)


async def _check_accrual(session: AsyncSession, d: TxDraft) -> None:
    if not d.accrual_id:
        return
    acc = await session.get(PartnerAccrual, d.accrual_id)
    if acc is None or acc.status != "active":
        raise TxError("Начисление не найдено или отменено.")
    if d.type != TxType.EXPENSE or d.counterparty_kind != "partner" or d.counterparty_id != acc.partner_id:
        raise TxError("Оплата долга должна быть расходом тому же партнёру.")


async def save_draft(session: AsyncSession, d: TxDraft, user: User) -> tuple[Transaction, bool]:
    """Сохраняет новую операцию. Возвращает (операция, создана_ли). Повторная обработка
    того же сообщения возвращает уже сохранённую операцию (защита от дублей)."""
    if d.source_chat_id is not None and d.source_message_id is not None:
        existing = await session.scalar(
            select(Transaction).where(
                Transaction.source_chat_id == d.source_chat_id,
                Transaction.source_message_id == d.source_message_id,
                Transaction.source_line == d.source_line,
            )
        )
        if existing is not None:
            return existing, False

    validate(d)
    op_day = d.op_date or today()
    if await is_day_closed(session, op_day) and not d.is_backdated:
        raise TxError("День уже закрыт. Используйте команду /backdate для записи задним числом.")
    if d.counterparty_kind:
        await _ensure_counterparty(session, d, user)
    await _check_accrual(session, d)

    tx = Transaction(
        type=d.type,
        status=TxStatus.ACTIVE,
        op_date=op_day,
        category_id=await _resolve_category(session, d) if d.type != TxType.TRANSFER else None,
        object=(d.object or "")[:300],
        object_id=(obj.id if (obj := await ensure_object(session, d.object, user)) else None),
        note=d.note or "",
        exchange_rate=d.exchange_rate,
        is_backdated=d.is_backdated or op_day < today(),
        raw_text=d.raw_text or "",
        source_chat_id=d.source_chat_id,
        source_message_id=d.source_message_id,
        source_line=d.source_line,
        author_id=user.id,
        accrual_id=d.accrual_id,
    )
    if d.counterparty_kind and d.counterparty_id:
        setattr(tx, PERSON_FIELD[d.counterparty_kind], d.counterparty_id)
    tx.items = await _build_items(session, d)
    for f in d.attachments or []:
        tx.files.append(TransactionFile(file_id=f["file_id"], file_unique_id=f.get("file_unique_id", ""),
                                        kind=f.get("kind", "photo"), author_id=user.id))
    session.add(tx)
    await session.flush()
    await session.refresh(tx)
    await audit.log(
        session, user.id, "create_backdated" if tx.is_backdated else "create", "transaction", tx.id,
        after=audit.tx_snapshot(tx),
    )
    if await _needs_recalc(session, op_day):
        await ledger.recalculate_from(session, op_day)
    return tx, True


def draft_from_tx(tx: Transaction) -> TxDraft:
    d = TxDraft(
        type=tx.type,
        group=tx.category.group if tx.category else None,
        category_id=tx.category_id,
        object=tx.object or "",
        note=tx.note or "",
        op_date=tx.op_date,
        accrual_id=tx.accrual_id,
        raw_text=tx.raw_text,
        edit_tx_id=tx.id,
        exchange_rate=tx.exchange_rate,
    )
    for kind, fld in PERSON_FIELD.items():
        pid = getattr(tx, fld)
        if pid:
            person = {"employee": tx.employee, "assembler": tx.assembler, "partner": tx.partner}[kind]
            d.counterparty_kind, d.counterparty_id = kind, pid
            d.counterparty_name = person.name if person else None
    if tx.type == TxType.TRANSFER:
        out = next(i for i in tx.items if i.direction == "out")
        inn = next(i for i in tx.items if i.direction == "in")
        d.from_account_id, d.to_account_id = out.account_id, inn.account_id
        d.amounts = [DraftAmount(out.amount, out.currency, out.account_id)]
        d.to_amount = inn.amount
    else:
        d.amounts = [DraftAmount(i.amount, i.currency, i.account_id) for i in tx.items]
    return d


async def can_edit(session: AsyncSession, user: User, tx: Transaction) -> tuple[bool, str]:
    if user.role == Role.ADMIN:
        return True, ""
    if user.role != Role.OPERATOR:
        return False, "Недостаточно прав."
    if tx.author_id != user.id:
        return False, "Оператор может изменять только свои операции."
    from .settings import get_int

    hours = await get_int(session, "operator_edit_hours", 24)
    created = tx.created_at
    if created is not None and now() - created > timedelta(hours=hours):
        return False, f"Операцию можно изменить в течение {hours} ч после создания. Обратитесь к администратору."
    if await is_day_closed(session, tx.op_date):
        return False, "День операции закрыт. Изменение возможно только администратором."
    return True, ""


async def update_from_draft(session: AsyncSession, tx: Transaction, d: TxDraft, user: User, reason: str = "") -> Transaction:
    if tx.status != TxStatus.ACTIVE:
        raise TxError("Отменённую операцию изменить нельзя.")
    validate(d)
    before = audit.tx_snapshot(tx)
    old_day = tx.op_date
    if d.counterparty_kind:
        await _ensure_counterparty(session, d, user)
    await _check_accrual(session, d)
    tx.type = d.type
    tx.op_date = d.op_date or tx.op_date
    tx.category_id = await _resolve_category(session, d) if d.type != TxType.TRANSFER else None
    tx.employee_id = tx.assembler_id = tx.partner_id = None
    if d.counterparty_kind and d.counterparty_id:
        setattr(tx, PERSON_FIELD[d.counterparty_kind], d.counterparty_id)
    tx.object = (d.object or "")[:300]
    obj = await ensure_object(session, d.object, user)
    tx.object_id = obj.id if obj else None
    tx.note = d.note or ""
    tx.exchange_rate = d.exchange_rate
    tx.accrual_id = d.accrual_id
    new_items = await _build_items(session, d)
    tx.items.clear()
    await session.flush()
    tx.items.extend(new_items)
    tx.version += 1
    tx.updated_at = now()
    tx.updated_by_id = user.id
    if tx.op_date < today():
        tx.is_backdated = tx.is_backdated or tx.op_date != old_day
    await session.flush()
    tx_id = tx.id
    session.expire(tx)
    tx = await session.get(Transaction, tx_id)  # type: ignore[assignment]
    assert tx is not None
    await audit.log(session, user.id, "update", "transaction", tx.id, before=before, after=audit.tx_snapshot(tx),
                    reason=reason or None)
    await ledger.recalculate_from(session, min(old_day, tx.op_date))
    return tx


async def cancel_transaction(session: AsyncSession, tx: Transaction, user: User, reason: str) -> Transaction:
    if tx.status == TxStatus.CANCELLED:
        raise TxError("Операция уже отменена.")
    if not reason.strip():
        raise TxError("Укажите причину отмены.")
    before = audit.tx_snapshot(tx)
    tx.status = TxStatus.CANCELLED
    tx.cancelled_at = now()
    tx.cancelled_by_id = user.id
    tx.cancel_reason = reason.strip()
    await session.flush()
    await audit.log(session, user.id, "cancel", "transaction", tx.id, before=before, after=audit.tx_snapshot(tx),
                    reason=reason.strip())
    await ledger.recalculate_from(session, tx.op_date)
    return tx


# ----------------------------------------------------------------- поиск и выборки


async def list_transactions(
    session: AsyncSession,
    start: date,
    end: date,
    *,
    include_cancelled: bool = False,
    type_: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Transaction]:
    stmt = (
        select(Transaction)
        .where(Transaction.op_date >= start, Transaction.op_date <= end)
        .order_by(Transaction.op_date.desc(), Transaction.id.desc())
    )
    if not include_cancelled:
        stmt = stmt.where(Transaction.status == TxStatus.ACTIVE)
    if type_:
        stmt = stmt.where(Transaction.type == type_)
    if limit:
        stmt = stmt.limit(limit).offset(offset)
    return list((await session.scalars(stmt)).unique().all())


async def count_transactions(session: AsyncSession, start: date, end: date, include_cancelled: bool = False) -> int:
    stmt = select(func.count(Transaction.id)).where(Transaction.op_date >= start, Transaction.op_date <= end)
    if not include_cancelled:
        stmt = stmt.where(Transaction.status == TxStatus.ACTIVE)
    return int(await session.scalar(stmt) or 0)


async def search_transactions(session: AsyncSession, query: str, limit: int = 30) -> list[Transaction]:
    """Поиск по имени сотрудника/сборщика/партнёра, объекту, примечанию, сумме, дате или номеру операции."""
    from ..money import to_decimal
    from ..timeutil import parse_date

    qtext = query.strip()
    conds = []
    d = parse_date(qtext)
    if d is not None:
        conds.append(Transaction.op_date == d)
    num = to_decimal(qtext.replace("$", "").replace("сум", ""))
    if num is not None and d is None:
        sub = select(TransactionItem.transaction_id).where(TransactionItem.amount == q(num))
        conds.append(Transaction.id.in_(sub))
        if num == num.to_integral_value() and num < 10_000_000:
            conds.append(Transaction.id == int(num))
    if d is None:
        like = f"%{qtext.lower()}%"
        conds += [
            func.lower(Transaction.object).like(like),
            func.lower(Transaction.note).like(like),
            func.lower(Transaction.raw_text).like(like),
            Transaction.employee_id.in_(select(Employee.id).where(func.lower(Employee.name).like(like))),
            Transaction.assembler_id.in_(select(Assembler.id).where(func.lower(Assembler.name).like(like))),
            Transaction.partner_id.in_(select(Partner.id).where(func.lower(Partner.name).like(like))),
            Transaction.category_id.in_(select(Category.id).where(func.lower(Category.name).like(like))),
        ]
    stmt = select(Transaction).where(or_(*conds)).order_by(Transaction.op_date.desc(), Transaction.id.desc()).limit(limit)
    return list((await session.scalars(stmt)).unique().all())


__all__ = [
    "TxError",
    "load_directory",
    "save_draft",
    "update_from_draft",
    "cancel_transaction",
    "check_negative",
    "find_duplicates",
    "draft_from_tx",
    "can_edit",
    "list_transactions",
    "search_transactions",
]
