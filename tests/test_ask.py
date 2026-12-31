"""Вопросы боту обычным языком: модель только разбирает вопрос, цифры — из базы."""
from datetime import date

from nigget_finance.services import ask
from nigget_finance.services.ask import Query, is_question
from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import next_question
from nigget_finance.services.transactions import save_draft


def test_is_question():
    assert is_question("Сколько потратили на BYD в этом месяце?")
    assert is_question("сколько должны партнёрам")
    assert is_question("BYD га канча харажат кетди")
    assert is_question("у кого деньги под отчётом?")
    assert not is_question("500$ Аброр ака зарплата")
    assert not is_question("Расход 2 000 000 сум BYD")
    assert not is_question("сколько 500$ BYD?")  # есть сумма с валютой — это операция
    assert not is_question("+100$\n-200$ Blum")


async def _save(session, admin, directory, text):
    d = parse_message(text, directory)
    next_question(d, directory)
    tx = await save_draft(session, d, admin)
    await session.commit()
    return tx


async def test_answer_expense_by_object(session, admin, directory):
    await _save(session, admin, directory, "300$ + 450 000 сум Aluframe — BYD")
    await _save(session, admin, directory, "200$ Blum — BYD")
    await _save(session, admin, directory, "999$ Blum — Селхоз")
    q = Query("expense", date(2000, 1, 1), date(2100, 1, 1), "всё время", object="BYD",
              understood="Расходы по объекту BYD")
    text = await ask.answer(session, q)
    assert "Расходы по объекту BYD" in text and "−500 $" in text and "−450 000 сум" in text
    assert "Операций: 2" in text and "999" not in text
    # по партнёру и периоду без операций
    q = Query("expense", date(2000, 1, 1), date(2100, 1, 1), person="Blum", understood="Blum")
    assert "−1 199 $" in await ask.answer(session, q)
    q = Query("expense", date(2001, 1, 1), date(2001, 1, 2), object="BYD", understood="x")
    assert "таких операций нет" in await ask.answer(session, q)


async def test_answer_other_intents(session, admin, directory):
    await _save(session, admin, directory, "300$ Aluframe — BYD")
    assert "<b>Остаток</b>" in await ask.answer(session, Query("balance", understood="Остаток"))
    assert "Долгов перед партнёрами нет" in await ask.answer(session, Query("partner_debt", understood="Долги"))
    assert "Маржа" in await ask.answer(session, Query("object", object="byd", understood="BYD"))
    assert "Не понял" in await ask.answer(session, Query("unknown"))


def test_query_from_json_is_defensive():
    q = Query.from_json({"intent": "hack", "start": "не дата", "group": "drop table"})
    assert q.intent == "unknown" and q.start is None and q.group is None
