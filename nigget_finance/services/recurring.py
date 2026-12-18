"""Регулярные платежи: аренда, зарплаты по графику. Бот напоминает в нужный день и готовит операцию."""
from __future__ import annotations

import calendar
import re
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import RecurringPayment, User
from . import audit

WEEKDAYS = {
    0: ("пн", "понедельник", "du", "dushanba", "душанба"),
    1: ("вт", "вторник", "se", "seshanba", "сешанба"),
    2: ("ср", "среда", "chor", "chorshanba", "чоршанба"),
    3: ("чт", "четверг", "pay", "payshanba", "пайшанба"),
    4: ("пт", "пятница", "ju", "juma", "жума"),
    5: ("сб", "суббота", "sh", "shanba", "шанба"),
    6: ("вс", "воскресенье", "ya", "yakshanba", "якшанба"),
}
WEEKDAY_NAME = {0: "по понедельникам", 1: "по вторникам", 2: "по средам", 3: "по четвергам", 4: "по пятницам",
                5: "по субботам", 6: "по воскресеньям"}


def parse_schedule(text: str) -> tuple[int | None, int | None, str]:
    """«5; 5 000 000 сум аренда цеха» → (5, None, текст); «пт; 500$ Охун — зарплата» → (None, 4, текст)."""
    head, sep, template = text.partition(";")
    if not sep or not template.strip():
        raise ValueError("Формат: <code>день; операция</code>, например <code>5; 5 000 000 сум аренда цеха</code> "
                         "или <code>пт; 500$ Охун — зарплата</code>")
    head = head.strip().lower().rstrip(".-го ")
    m = re.fullmatch(r"(\d{1,2})(?:-?е|-?го)?(?:\s*числа)?", head)
    if m:
        dom = int(m.group(1))
        if not 1 <= dom <= 31:
            raise ValueError("День месяца — от 1 до 31.")
        return dom, None, template.strip()
    for wd, names in WEEKDAYS.items():
        if head in names:
            return None, wd, template.strip()
    raise ValueError("Не понял день. Число месяца (1–31) или день недели: пн, вт, ср, чт, пт, сб, вс.")


def schedule_label(rp: RecurringPayment) -> str:
    if rp.day_of_month:
        return f"{rp.day_of_month}-го числа" + (" (или последний день месяца)" if rp.day_of_month > 28 else "")
    return WEEKDAY_NAME.get(rp.weekday or 0, "")


def is_due(rp: RecurringPayment, day: date) -> bool:
    if not rp.is_active or rp.last_fired_on == day:
        return False
    return falls_on(rp, day)


def falls_on(rp: RecurringPayment, day: date) -> bool:
    """Приходится ли платёж по графику на этот день (без учёта того, записан ли он уже)."""
    if rp.day_of_month:
        last = calendar.monthrange(day.year, day.month)[1]
        return day.day == min(rp.day_of_month, last)
    return rp.weekday is not None and day.weekday() == rp.weekday


async def due(session: AsyncSession, day: date) -> list[RecurringPayment]:
    rows = (await session.scalars(select(RecurringPayment).where(RecurringPayment.is_active.is_(True))
                                  .order_by(RecurringPayment.id))).all()
    return [r for r in rows if is_due(r, day)]


async def create(session: AsyncSession, text: str, user: User) -> RecurringPayment:
    dom, wd, template = parse_schedule(text)
    rp = RecurringPayment(title=template[:200], template=template, day_of_month=dom, weekday=wd, author_id=user.id)
    session.add(rp)
    await session.flush()
    await audit.log(session, user.id, "create", "recurring_payment", rp.id,
                    after={"template": template, "day_of_month": dom, "weekday": wd})
    return rp


async def all_payments(session: AsyncSession) -> list[RecurringPayment]:
    return list((await session.scalars(select(RecurringPayment).order_by(RecurringPayment.id))).all())
