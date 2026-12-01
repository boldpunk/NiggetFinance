from datetime import date
from decimal import Decimal

from nigget_finance.services import objects
from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import apply_answer, next_question
from nigget_finance.services.transactions import load_directory, save_draft

DAY = date(2026, 4, 1)


async def _add(session, directory, admin, text, answers=()):
    d = parse_message(text, directory)
    for key, value in answers:
        apply_answer(d, key, value, directory)
    assert next_question(d, directory) is None, (text, next_question(d, directory))
    d.op_date = DAY
    tx, _ = await save_draft(session, d, admin)
    return tx


async def test_object_profit_and_client_debt(session, admin):
    directory = await load_directory(session)
    client_cat = next(c for c in directory.categories if c.name == "Оплата клиента")
    # приходы от клиента и расходы по объекту
    await _add(session, directory, admin, "+20 000 000 сум предоплата — Селхоз", [("category", str(client_cat.id))])
    await _add(session, directory, admin, "+1000$ от клиента — Селхоз")
    await _add(session, directory, admin, "300$ + 450 000 сум Aluframe — Селхоз")
    await _add(session, directory, admin, "12000000 сум мягкий аванс — селхоз")   # другой регистр — тот же объект
    await _add(session, directory, admin, "200$ сборка Алишер — Селхоз")
    await _add(session, directory, admin, "500$ Blum — заказ 125")
    await session.commit()

    rows = {f.obj.name: f for f in await objects.figures(session)}
    assert set(rows) == {"Селхоз", "заказ 125"}
    s = rows["Селхоз"]
    assert s.income == {"UZS": Decimal("20000000.00"), "USD": Decimal("1000.00")}
    assert s.expense == {"USD": Decimal("500.00"), "UZS": Decimal("12450000.00")}
    assert s.margin("USD") == Decimal("500") and s.margin("UZS") == Decimal("7550000")
    assert s.by_group["partner"]["UZS"] == Decimal("12450000") and s.by_group["assembler"]["USD"] == Decimal("200")
    assert s.client_debt("USD") is None  # договор не задан

    await objects.update(session, s.obj, admin, contract_usd=Decimal("3000"), contract_uzs=Decimal("20000000"),
                         due_date=date(2026, 4, 10), client_name="Ахмад ака")
    s = await objects.one(session, s.obj.id)
    assert s.client_debt("USD") == Decimal("2000") and s.client_debt("UZS") == Decimal("0")
    debts = await objects.client_debts(session)
    assert [f.obj.name for f in debts] == ["Селхоз"]
    assert [f.obj.name for f in await objects.overdue(session, date(2026, 4, 11))] == ["Селхоз"]
    assert await objects.overdue(session, date(2026, 4, 9)) == []
