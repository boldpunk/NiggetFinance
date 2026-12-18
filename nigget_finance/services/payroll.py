"""Зарплатная ведомость за месяц: оклад сотрудника, сколько уже выплачено (операции группы «Зарплата»,
включая авансы), сколько осталось. Деньги под отчёт — не зарплата и сюда не входят."""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from html import escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Employee, User
from ..money import ZERO, fmt_money
from ..timeutil import today
from . import analytics, audit
from .analytics import ledger_block, signed

CURS = ("USD", "UZS")
MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь",
          "декабрь"]


def month_bounds(ref: date, shift: int = 0) -> tuple[date, date]:
    y, m = ref.year, ref.month + shift
    while m < 1:
        y, m = y - 1, m + 12
    while m > 12:
        y, m = y + 1, m - 12
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def month_label(d: date) -> str:
    return f"{MONTHS[d.month - 1]} {d.year}"


@dataclass
class Row:
    employee: Employee
    salary: dict[str, Decimal] = field(default_factory=dict)
    paid: dict[str, Decimal] = field(default_factory=dict)

    def left(self, cur: str) -> Decimal:
        return self.salary.get(cur, ZERO) - self.paid.get(cur, ZERO)

    @property
    def currencies(self) -> list[str]:
        return [c for c in CURS if c in self.salary or c in self.paid]


@dataclass
class Sheet:
    start: date
    end: date
    rows: list[Row] = field(default_factory=list)

    def total(self, what: str, cur: str) -> Decimal:
        if what == "left":
            return sum((max(r.left(cur), ZERO) for r in self.rows), ZERO)
        return sum((getattr(r, what).get(cur, ZERO) for r in self.rows), ZERO)

    @property
    def currencies(self) -> list[str]:
        return [c for c in CURS if any(c in r.currencies for r in self.rows)]


async def sheet(session: AsyncSession, start: date, end: date) -> Sheet:
    emps = (await session.scalars(select(Employee).order_by(Employee.name))).all()
    paid = {name: t for name, t, _ in await analytics.by_person(session, "employee", start, end)}
    out = Sheet(start, end)
    for e in emps:
        salary = {c: v for c in CURS if (v := e.salary(c))}
        p = paid.get(e.name, {})
        if (e.is_active and salary) or p:
            out.rows.append(Row(e, salary, dict(p)))
    return out


async def set_salary(session: AsyncSession, e: Employee, user: User, usd: Decimal | None, uzs: Decimal | None) -> None:
    before = {"salary_usd": e.salary_usd, "salary_uzs": e.salary_uzs}
    e.salary_usd, e.salary_uzs = usd, uzs
    await session.flush()
    await audit.log(session, user.id, "update", "employee", e.id, before=before,
                    after={"salary_usd": usd, "salary_uzs": uzs})


async def sheet_text(session: AsyncSession, shift: int) -> tuple[str, Sheet]:
    start, end = month_bounds(today(), shift)
    sh = await sheet(session, start, end)
    lines = [f"<b>Зарплатная ведомость · {month_label(start)}</b>",
             "Выплачено — все операции «Зарплата» за месяц, включая авансы.", ""]
    for r in sh.rows:
        parts = []
        for cur in r.currencies:
            sal, paid, left = r.salary.get(cur), r.paid.get(cur, ZERO), r.left(cur)
            if sal:
                tail = (f"осталось <b>{fmt_money(left, cur)}</b>" if left > 0
                        else "✅ выплачено" if left == 0 else f"переплата {fmt_money(-left, cur)}")
                parts.append(f"оклад {fmt_money(sal, cur)} · выдано {fmt_money(paid, cur)} · {tail}")
            else:
                parts.append(f"выдано {fmt_money(paid, cur)} (оклад не задан)")
        lines.append(f"<b>{escape(r.employee.name)}</b>: " + "; ".join(parts))
    if not sh.rows:
        lines.append("<i>Нет ни окладов, ни выплат. Оклад задаётся в карточке сотрудника: 👷 Сотрудники → имя → «💵 Оклад».</i>")
    for cur in sh.currencies:
        rows = [("Оклады", fmt_money(sh.total("salary", cur), cur)), ("Выплачено", signed(sh.total("paid", cur), cur, "−"))]
        lines += ["", f"<b>{cur}</b>", ledger_block(rows, ("Осталось выплатить", fmt_money(sh.total("left", cur), cur)))]
    return "\n".join(lines), sh
