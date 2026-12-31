"""Вопросы боту обычным языком: «Сколько потратили на BYD в этом месяце?», «Сколько должны Ахмаду?».

Языковая модель только разбирает вопрос в структуру (что считать, за какой период, по кому).
Цифры бот считает сам по базе — модель их не видит и не может выдумать. В ответе бот
повторяет, как понял вопрос, чтобы ошибку разбора было видно сразу."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from html import escape

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Assembler, Category, Client, Employee, Partner, Transaction, TransactionItem, TxStatus, TxType, WorkObject
from ..money import ZERO, fmt_money
from ..timeutil import fmt_date, today
from . import analytics, llm
from .analytics import ledger_block, signed, tx_line
from .parser import extract_amounts

QUESTION_WORDS = {
    "сколько", "скока", "сколка", "какой", "какая", "какие", "каких", "какую", "кто", "кому", "покажи", "скажи",
    "посчитай", "сравни", "почему", "хватит", "прогноз", "ведомость", "qancha", "канча", "қанча", "nechta", "нечта", "kim", "ким", "кимга",
}


def is_question(text: str) -> bool:
    """Вопрос, а не операция: «?» в конце или вопросительное слово в начале — и нет суммы с валютой."""
    t = (text or "").strip()
    if not t or "\n" in t.strip():
        return False
    if extract_amounts(t)[0]:
        return False
    words = set(re.findall(r"[\w'ʻ]+", t.lower()))
    return t.endswith("?") or bool(words & QUESTION_WORDS)


INTENTS = ["expense", "income", "balance", "forecast", "partner_debt", "client_debt", "advance", "object", "payroll", "unknown"]
GROUPS = ["salary", "partner", "assembler", "other"]

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "intent": {"type": "string", "enum": INTENTS},
        "start": llm.nullable(),
        "end": llm.nullable(),
        "period_label": {"type": "string"},
        "person": llm.nullable(),
        "object": llm.nullable(),
        "client": llm.nullable(),
        "group": {"type": ["string", "null"], "enum": [*GROUPS, None]},
        "category": llm.nullable(),
        "search": llm.nullable(),
        "understood": {"type": "string"},
    },
    "required": ["intent", "start", "end", "period_label", "person", "object", "client", "group", "category",
                 "search", "understood"],
}

WEEKDAYS = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


async def _names(session: AsyncSession) -> dict[str, list[str]]:
    async def names(model, *where) -> list[str]:
        return list((await session.scalars(select(model.name).where(*where).order_by(model.name))).all())

    return {
        "Сотрудники": await names(Employee, Employee.is_active.is_(True)),
        "Сборщики": await names(Assembler, Assembler.is_active.is_(True)),
        "Партнёры": await names(Partner, Partner.is_active.is_(True)),
        "Объекты": await names(WorkObject),
        "Клиенты": await names(Client),
        "Категории расходов": await names(Category, Category.group != "income", Category.is_active.is_(True)),
        "Категории поступлений": await names(Category, Category.group == "income", Category.is_active.is_(True)),
    }


def _periods(day: date) -> str:
    """Готовые даты периодов — модели не нужно считать календарь самой."""
    from datetime import timedelta

    rows = []
    for code in ("today", "yesterday", "week", "prev_week", "month", "prev_month", "quarter", "year"):
        p = analytics.period_for(code, day)
        end = min(p.end, day) if code in ("week", "month", "quarter", "year") else p.end
        rows.append(f"- {p.label}: {p.start.isoformat()} — {end.isoformat()}")
    rows.append(f"- последние 7 дней: {(day - timedelta(days=6)).isoformat()} — {day.isoformat()}")
    return "\n".join(rows)


def system_prompt(names: dict[str, list[str]], day: date) -> str:
    lists = "\n".join(f"{k}: {', '.join(v[:150]) or '—'}" for k, v in names.items())
    return f"""Ты разбираешь вопрос владельца небольшой мебельной компании в Ташкенте о её деньгах.
Вопросы бывают на русском, узбекском (кириллица/латиница) и вперемешку. Ничего не считай — только разбери вопрос в JSON.

Сегодня {day.isoformat()} ({WEEKDAYS[day.weekday()]}). Неделя начинается с понедельника.

intent:
- expense — сколько потратили/выплатили/отдали (зарплаты, партнёрам, сборщикам, прочие расходы);
- income — сколько получили/пришло денег (в т.ч. оплаты клиентов);
- balance — сколько денег сейчас в кассе/на счетах, остаток;
- forecast — хватит ли денег, сколько будет через неделю/месяц, прогноз остатка (end — до какой даты);
- partner_debt — сколько мы должны партнёрам (поставщикам);
- client_debt — сколько клиенты должны нам по договорам;
- advance — у кого сколько денег под отчётом (подотчёт);
- object — прибыль/маржа/итоги по объекту (заказу) целиком;
- payroll — кому сколько осталось выплатить зарплату, зарплатная ведомость (start — месяц ведомости, по умолчанию текущий);
- unknown — вопрос не о деньгах компании или непонятен.

start/end — даты ГГГГ-ММ-ДД включительно. Готовые периоды (бери отсюда, не считай сам):
{_periods(day)}
Названный месяц («в ноябре») — с 1-го по последнее число (текущий — по сегодня). «За неделю» без уточнения — текущая неделя.
Если период не назван: для expense/income — текущий месяц; для forecast — 4 недели вперёд; для balance/partner_debt/client_debt/advance/object — null.
period_label — период по-русски коротко: «декабрь 2026», «15.12–18.12», «вчера».

person — сотрудник, сборщик или партнёр (для partner_debt и advance — тоже: «сколько должны Aluframe» → person=Aluframe).
person, object, client, category — ТОЛЬКО точное написание из списков ниже (учитывай падежи, суффиксы -га/-ни/-дан, «ака», латиницу и опечатки). Если не уверен, что слово из списка, — null, а слово положи в search.
group — salary (зарплаты сотрудникам), partner (партнёры), assembler (сборщики), other (прочие расходы); null, если не сказано.
category — только если назван конкретный вид расхода/поступления из списка («доставка», «аренда»); для «зарплаты» достаточно group=salary, category=null.
search — слово для поиска в примечаниях («доставка», «бензин»), если его нет в списках; иначе null.
understood — как ты понял вопрос, одной короткой фразой по-русски: «Расходы по объекту BYD за декабрь 2026».

Справочники:
{lists}"""


@dataclass
class Query:
    intent: str
    start: date | None = None
    end: date | None = None
    period_label: str = ""
    person: str | None = None
    object: str | None = None
    client: str | None = None
    group: str | None = None
    category: str | None = None
    search: str | None = None
    understood: str = ""

    @classmethod
    def from_json(cls, d: dict) -> Query:
        def day(v):
            try:
                return date.fromisoformat(v) if v else None
            except ValueError:
                return None

        intent = d.get("intent") if d.get("intent") in INTENTS else "unknown"
        return cls(intent, day(d.get("start")), day(d.get("end")), d.get("period_label") or "",
                   d.get("person") or None, d.get("object") or None, d.get("client") or None,
                   d.get("group") if d.get("group") in GROUPS else None, d.get("category") or None,
                   d.get("search") or None, d.get("understood") or "")


async def parse_question(session: AsyncSession, text: str) -> Query:
    data = await llm.chat_json(system_prompt(await _names(session), today()), text, SCHEMA, "question")
    return Query.from_json(data)


# ----------------------------------------------------------------- расчёт


@dataclass
class OpsResult:
    totals: dict[str, Decimal] = field(default_factory=dict)
    count: int = 0
    last: list[Transaction] = field(default_factory=list)


async def _person_filter(session: AsyncSession, name: str):
    for model, col in ((Employee, Transaction.employee_id), (Assembler, Transaction.assembler_id),
                       (Partner, Transaction.partner_id)):
        pid = await session.scalar(select(model.id).where(func.lower(model.name) == name.lower()))
        if pid is not None:
            return col == pid
    like = f"%{name.lower()}%"
    return or_(func.lower(Transaction.note).like(like), func.lower(Transaction.raw_text).like(like))


async def ops(session: AsyncSession, q: Query) -> OpsResult:
    type_ = TxType.INCOME if q.intent == "income" else TxType.EXPENSE
    direction = "in" if type_ == TxType.INCOME else "out"
    conds = [Transaction.status == TxStatus.ACTIVE, Transaction.type == type_]
    if q.start:
        conds.append(Transaction.op_date >= q.start)
    if q.end:
        conds.append(Transaction.op_date <= q.end)
    if q.person:
        conds.append(await _person_filter(session, q.person))
    if q.object:
        oid = await session.scalar(select(WorkObject.id).where(func.lower(WorkObject.name) == q.object.lower()))
        conds.append(Transaction.object_id == oid if oid else func.lower(Transaction.object).like(f"%{q.object.lower()}%"))
    if q.client:
        oids = select(WorkObject.id).join(Client, Client.id == WorkObject.client_id).where(
            func.lower(Client.name) == q.client.lower())
        conds.append(Transaction.object_id.in_(oids))
    if q.group or q.category:
        cat = select(Category.id)
        if q.group:
            cat = cat.where(Category.group == q.group)
        if q.category:
            cat = cat.where(func.lower(Category.name) == q.category.lower())
        conds.append(Transaction.category_id.in_(cat))
    if q.search:
        like = f"%{q.search.lower()}%"
        conds.append(or_(func.lower(Transaction.note).like(like), func.lower(Transaction.raw_text).like(like),
                         func.lower(Transaction.object).like(like)))
    res = OpsResult()
    stmt = (select(TransactionItem.currency, func.sum(TransactionItem.amount))
            .join(Transaction, Transaction.id == TransactionItem.transaction_id)
            .where(*conds, TransactionItem.direction == direction).group_by(TransactionItem.currency))
    res.totals = {cur: Decimal(v) for cur, v in (await session.execute(stmt)).all()}
    res.count = await session.scalar(select(func.count()).select_from(Transaction).where(*conds)) or 0
    res.last = list((await session.scalars(select(Transaction).where(*conds)
                                           .order_by(Transaction.op_date.desc(), Transaction.id.desc()).limit(8)))
                    .unique().all())
    return res


def _period(q: Query) -> str:
    if q.period_label:
        return q.period_label
    if q.start and q.end:
        return fmt_date(q.start) if q.start == q.end else f"{fmt_date(q.start)} — {fmt_date(q.end)}"
    return ""


async def answer(session: AsyncSession, q: Query) -> str:
    head = f"<b>{escape(q.understood or 'Ответ')}</b>"
    if q.intent in ("expense", "income"):
        r = await ops(session, q)
        sign = "−" if q.intent == "expense" else "+"
        label = "Потрачено" if q.intent == "expense" else "Получено"
        if not r.count:
            return f"{head}\n\nЗа этот период таких операций нет."
        rows = [(f"{label}, {cur}", signed(r.totals[cur], cur, sign)) for cur in ("USD", "UZS") if r.totals.get(cur)]
        lines = [head] + ([_period(q)] if _period(q) else []) + [ledger_block(rows), f"Операций: {r.count}"]
        if r.last:
            lines += ["", "Последние:" if r.count > len(r.last) else "Операции:"]
            lines += [tx_line(tx, with_date=True) for tx in r.last]
        return "\n".join(lines)
    if q.intent == "forecast":
        from . import forecast

        days = max(7, min(90, ((q.end - today()).days + 1) if q.end and q.end > today() else 28))
        return f"{head}\n\n" + forecast.text(await forecast.build(session, today(), days))
    if q.intent == "payroll":
        from .payroll import sheet_text

        shift = 0
        if q.start:
            shift = (q.start.year - today().year) * 12 + q.start.month - today().month
        text, _ = await sheet_text(session, min(0, shift))
        return f"{head}\n\n{text}"
    if q.intent == "balance":
        return f"{head}\n\n" + await analytics.balances_text(session, today())
    if q.intent == "partner_debt":
        from . import debts

        rows = [d for d in await debts.summary(session) if d.remaining > 0
                and (not q.person or d.partner.name.lower() == q.person.lower())]
        if not rows:
            return f"{head}\n\nДолгов перед партнёрами нет."
        block = ledger_block([(d.partner.name, fmt_money(d.remaining, d.currency)) for d in rows])
        totals = {cur: sum((d.remaining for d in rows if d.currency == cur), ZERO) for cur in ("USD", "UZS")}
        total = " · ".join(fmt_money(v, c) for c, v in totals.items() if v)
        return f"{head}\n{block}\nВсего должны: <b>{total}</b>"
    if q.intent == "client_debt":
        from . import objects

        rows = await objects.client_debts(session)
        if q.client:
            rows = [f for f in rows if (f.obj.client_name or "").lower() == q.client.lower()]
        if q.object:
            rows = [f for f in rows if f.obj.name.lower() == q.object.lower()]
        if not rows:
            return f"{head}\n\nКлиенты никому ничего не должны (по договорам в объектах)."
        out = []
        for f in rows:
            for cur in ("USD", "UZS"):
                d = f.client_debt(cur)
                if d and d > 0:
                    who = f"{f.obj.name}" + (f" ({f.obj.client_name})" if f.obj.client_name else "")
                    out.append((who, fmt_money(d, cur)))
        lines = [head, ledger_block(out)]
        overdue = [f.obj.name for f in rows if f.obj.due_date and f.obj.due_date < today()]
        if overdue:
            lines.append("⚠️ Срок оплаты прошёл: " + ", ".join(escape(x) for x in overdue))
        return "\n".join(lines)
    if q.intent == "advance":
        from . import advances

        rows = [hd for hd in await advances.holders(session, only_with_money=True)
                if not q.person or hd.name.lower() == q.person.lower()]
        if not rows:
            return f"{head}\n\nПод отчётом денег ни у кого нет."
        block = ledger_block([(hd.name, " · ".join(fmt_money(v, c) for c, v in hd.balance.items() if v)) for hd in rows])
        return f"{head}\n{block}"
    if q.intent == "object":
        from . import objects

        if not q.object:
            return f"{head}\n\nНазовите объект, например: «Сколько заработали на Селхозе?»"
        oid = await session.scalar(select(WorkObject.id).where(func.lower(WorkObject.name) == q.object.lower()))
        f = await objects.one(session, oid) if oid else None
        if f is None:
            return f"{head}\n\nОбъект «{escape(q.object)}» не найден."
        lines = [head]
        for cur in f.currencies:
            rows = [("Получено", signed(f.income.get(cur, ZERO), cur, "+")),
                    ("Расходы", signed(f.expense.get(cur, ZERO), cur, "−"))]
            lines += [f"<b>{cur}</b>", ledger_block(rows, ("Маржа", signed(f.margin(cur), cur, "+" if f.margin(cur) >= 0 else "−")))]
            debt = f.client_debt(cur)
            if debt and debt > 0:
                lines.append(f"Клиент должен: <b>{fmt_money(debt, cur)}</b>")
        return "\n".join(lines)
    return ("🤔 Не понял вопрос. Спросите, например: «Сколько потратили на BYD в этом месяце?», "
            "«Сколько должны партнёрам?», «Сколько получили за прошлую неделю?»")
