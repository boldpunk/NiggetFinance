"""Прогноз остатка: регулярные платежи по графику и оплаты клиентов по срокам договоров."""
from datetime import date, timedelta
from decimal import Decimal

from nigget_finance.services import forecast, objects, recurring
from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import apply_answer, next_question
from nigget_finance.services.transactions import save_draft


async def test_forecast(session, admin, directory, accounts):
    start = date(2026, 12, 18)
    # в кассе 3 000 000 сум (пополнение)
    d = parse_message("приход 3 000 000 сум пополнение кассы", directory)
    d.op_date = start
    q = next_question(d, directory)
    if q is not None and q.key == "category":
        apply_answer(d, "category", q.options[0][0], directory)
    await save_draft(session, d, admin)
    # аренда 20-го и 20-го следующего месяца: 2 × 5 000 000 сум
    await recurring.create(session, "20; 5 000 000 сум аренда цеха", admin)
    # клиент должен 4 000 000 сум к 25.12, другой — просрочил
    o = await objects.create(session, "Селхоз", admin)
    await objects.update(session, o, admin, contract_uzs=Decimal("4000000"), due_date=date(2026, 12, 25),
                         client_name="Ахмад ака")
    late = await objects.create(session, "Сайрам", admin)
    await objects.update(session, late, admin, contract_usd=Decimal("700"), due_date=start - timedelta(days=3))
    await session.commit()

    fc = await forecast.build(session, start, 35)
    assert fc.now["UZS"] == Decimal("3000000")
    assert [(e.day, e.amount) for e in fc.events] == [
        (date(2026, 12, 20), Decimal("-5000000")), (date(2026, 12, 25), Decimal("4000000")),
        (date(2027, 1, 20), Decimal("-5000000"))]
    assert fc.end_balance("UZS") == Decimal("-3000000")
    assert fc.minimum("UZS") == (Decimal("-3000000"), date(2027, 1, 20))
    text = forecast.text(fc)
    assert "20.01.2027</b> не хватит 3 000 000 сум" in text
    assert "Оплата: Селхоз (Ахмад ака) +4 000 000 сум" in text
    assert "просрочено клиентами: Сайрам 700 $" in text
