"""Прогноз остатка кассы на несколько недель вперёд: остаток сейчас, регулярные платежи по графику
и оплаты клиентов по срокам договоров. Просроченные оплаты и долги партнёрам без срока в расчёт
не входят — их бот перечисляет отдельно, чтобы прогноз не был слишком оптимистичным."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from html import escape

from sqlalchemy.ext.asyncio import AsyncSession

from ..money import ZERO, fmt_money
from ..timeutil import fmt_date
from . import ledger, objects, recurring
from .analytics import ledger_block, signed
from .parser import parse_message
from .transactions import load_directory

CURS = ("USD", "UZS")


@dataclass
class Event:
    day: date
    title: str
    currency: str
    amount: Decimal  # со знаком: расход < 0

    @property
    def line(self) -> str:
        return f"{self.day.strftime('%d.%m')} · {escape(self.title)} {signed(self.amount, self.currency, '+' if self.amount > 0 else '−')}"


@dataclass
class Forecast:
    start: date
    end: date
    now: dict[str, Decimal] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    overdue: list[tuple[str, str, Decimal]] = field(default_factory=list)  # (объект, валюта, сумма)
    undated: dict[str, Decimal] = field(default_factory=dict)  # долги клиентов без срока
    partner_debt: dict[str, Decimal] = field(default_factory=dict)
    salaries_left: dict[str, Decimal] = field(default_factory=dict)  # оклады, ещё не выплаченные в этом месяце

    def total(self, cur: str, sign: int) -> Decimal:
        return sum((e.amount for e in self.events if e.currency == cur and (e.amount > 0) == (sign > 0)), ZERO)

    def end_balance(self, cur: str) -> Decimal:
        return self.now.get(cur, ZERO) + sum((e.amount for e in self.events if e.currency == cur), ZERO)

    def minimum(self, cur: str) -> tuple[Decimal, date]:
        bal, low, low_day = self.now.get(cur, ZERO), self.now.get(cur, ZERO), self.start
        for e in sorted((e for e in self.events if e.currency == cur), key=lambda e: (e.day, e.amount)):
            bal += e.amount
            if bal < low:
                low, low_day = bal, e.day
        return low, low_day

    @property
    def currencies(self) -> list[str]:
        return [c for c in CURS if c in self.now or any(e.currency == c for e in self.events)]


def _days(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


async def build(session: AsyncSession, start: date, days: int = 28) -> Forecast:
    end = start + timedelta(days=days - 1)
    fc = Forecast(start, end)
    accounts = {a.id: a for a in await ledger.cash_accounts(session)}
    for aid, value in (await ledger.latest_balances(session, start)).items():
        if aid in accounts:
            cur = accounts[aid].currency
            fc.now[cur] = fc.now.get(cur, ZERO) + value

    # регулярные платежи по графику
    directory = await load_directory(session)
    for rp in await recurring.all_payments(session):
        if not rp.is_active:
            continue
        d = parse_message(rp.template, directory)
        sign = 1 if d.type == "income" else -1
        for day in _days(start, end):
            if day == start and rp.last_fired_on == start:
                continue  # сегодняшний уже записан — он в остатке
            if recurring.falls_on(rp, day):
                for a in d.amounts:
                    if a.currency:
                        fc.events.append(Event(day, rp.title, a.currency, sign * a.amount))

    # оплаты клиентов по срокам договоров
    for f in await objects.client_debts(session):
        name = f.obj.name + (f" ({f.obj.client_name})" if f.obj.client_name else "")
        for cur in CURS:
            debt = f.client_debt(cur)
            if not debt or debt <= 0:
                continue
            if f.obj.due_date is None:
                fc.undated[cur] = fc.undated.get(cur, ZERO) + debt
            elif f.obj.due_date < start:
                fc.overdue.append((name, cur, debt))
            elif f.obj.due_date <= end:
                fc.events.append(Event(f.obj.due_date, f"Оплата: {name}", cur, debt))

    from . import debts

    for pd in await debts.summary(session):
        if pd.remaining > 0:
            fc.partner_debt[pd.currency] = fc.partner_debt.get(pd.currency, ZERO) + pd.remaining
    from . import payroll

    sheet = await payroll.sheet(session, *payroll.month_bounds(start))
    for cur in CURS:
        if left := sheet.total("left", cur):
            fc.salaries_left[cur] = left
    fc.events.sort(key=lambda e: (e.day, e.amount))
    return fc


def text(fc: Forecast) -> str:
    weeks = (fc.end - fc.start).days // 7 + 1
    lines = [f"<b>Прогноз остатка · {weeks} нед.</b>", f"{fmt_date(fc.start)} — {fmt_date(fc.end)}"]
    warns = []
    for cur in fc.currencies:
        rows = [("Сейчас", fmt_money(fc.now.get(cur, ZERO), cur))]
        if out := fc.total(cur, -1):
            rows.append(("Регулярные платежи", signed(out, cur, "−")))
        if inc := fc.total(cur, 1):
            rows.append(("Оплаты клиентов", signed(inc, cur, "+")))
        lines += ["", f"<b>{cur}</b>", ledger_block(rows, (f"На {fc.end.strftime('%d.%m')}", fmt_money(fc.end_balance(cur), cur)))]
        low, low_day = fc.minimum(cur)
        if low < 0:
            warns.append(f"⚠️ <b>{fmt_date(low_day)}</b> не хватит {fmt_money(-low, cur)} — "
                         "перенесите платёж или заберите оплату у клиента раньше.")
        elif low < fc.now.get(cur, ZERO) and low_day != fc.start:
            lines.append(f"Минимум: {fmt_money(low, cur)} — {fmt_date(low_day)}")
    if warns:
        lines += [""] + warns
    if fc.events:
        lines += ["", "<b>По датам</b>"] + [e.line for e in fc.events[:25]]
    else:
        lines += ["", "<i>Нет ни регулярных платежей, ни сроков оплаты клиентов в эти недели. "
                      "Добавьте их: ⚙️ Настройки → Регулярные платежи, 🏗 Объекты → срок оплаты.</i>"]
    extra = []
    if fc.overdue:
        extra.append("просрочено клиентами: " + ", ".join(
            f"{escape(n)} {fmt_money(v, c)}" for n, c, v in fc.overdue[:5]))
    if fc.undated:
        extra.append("долги клиентов без срока: " + " · ".join(fmt_money(v, c) for c, v in fc.undated.items()))
    if fc.salaries_left:
        extra.append("осталось выплатить зарплат за месяц: " + " · ".join(fmt_money(v, c) for c, v in fc.salaries_left.items()))
    if fc.partner_debt:
        extra.append("мы должны партнёрам: " + " · ".join(fmt_money(v, c) for c, v in fc.partner_debt.items()))
    if extra:
        lines += ["", "<i>Не входит в прогноз:</i>"] + [f"• {x}" for x in extra]
    return "\n".join(lines)
