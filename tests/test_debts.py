from datetime import date
from decimal import Decimal

from sqlalchemy import select

from nigget_finance.db.models import Partner
from nigget_finance.services import analytics, debts
from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import next_question
from nigget_finance.services.transactions import save_draft

DAY = date(2026, 2, 1)


async def test_debt_flow_without_double_counting(session, admin, directory):
    blum = await session.scalar(select(Partner).where(Partner.name == "Blum"))
    acc = await debts.create_accrual(session, blum.id, Decimal("2000"), "USD", DAY, admin, "Селхоз")
    # начисление не является расходом
    assert await analytics.totals(session, DAY, DAY) == {}

    # оплата по долгу
    d = parse_message("1500$ Blum", directory)
    next_question(d, directory)
    d.op_date, d.accrual_id = DAY, acc.id
    await save_draft(session, d, admin)
    # оплата, записанная раньше без привязки, привязывается без создания нового расхода
    d2 = parse_message("300$ Blum", directory)
    next_question(d2, directory)
    d2.op_date = DAY
    tx2, _ = await save_draft(session, d2, admin)
    await debts.link_payment(session, tx2, acc, admin)
    await session.commit()

    rows = await debts.list_debts(session)
    assert len(rows) == 1 and rows[0].paid == Decimal("1800") and rows[0].remaining == Decimal("200")
    # расход = только фактические оплаты, ровно один раз
    assert await analytics.totals(session, DAY, DAY) == {"USD": Decimal("1800.00")}
    s = await debts.summary(session)
    assert s[0].accrued == Decimal("2000") and s[0].remaining == Decimal("200")
