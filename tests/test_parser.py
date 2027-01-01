from decimal import Decimal

from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import apply_answer, next_question


async def test_spec_examples(session, directory, admin):
    # «500$ Охун — зарплата»: Охуна ещё нет — будет создан как сотрудник
    d = parse_message("500$ Охун — зарплата", directory)
    assert d.type == "expense" and d.group == "salary"
    assert d.counterparty_kind == "employee" and d.counterparty_name == "Охун" and d.counterparty_id is None
    assert [(a.amount, a.currency) for a in d.amounts] == [(Decimal("500.00"), "USD")]

    d = parse_message("300$ + 450000 сум Aluframe — Селхоз", directory)
    assert d.group == "partner" and d.counterparty_name == "Aluframe" and d.object == "Селхоз"
    assert [(a.amount, a.currency) for a in d.amounts] == [(Decimal("300"), "USD"), (Decimal("450000"), "UZS")]

    d = parse_message("300$ + 450 000 сум Aluframe — Селхоз", directory)
    assert [a.amount for a in d.amounts] == [Decimal("300"), Decimal("450000")]

    d = parse_message("12000000 сум мягкий аванс — Селхоз", directory)
    assert d.counterparty_name == "Цех мягкой мебели" and d.note == "аванс" and d.object == "Селхоз"

    d = parse_message("2400000 сум Бунёд ака (картадан)", directory)
    assert d.unknown_name == "Бунёд ака"
    assert d.amounts[0].account_hint == "card" and d.amounts[0].currency == "UZS"

    d = parse_message("1000$ Blum — заказ 125", directory)
    assert d.counterparty_name == "Blum" and d.object == "заказ 125"
    assert d.amounts[0].amount == Decimal("1000")


async def test_ambiguous_currency_is_asked(directory):
    d = parse_message("2400000 Бунёд ака", directory)
    assert d.amounts[0].currency is None
    qn = next_question(d, directory)
    assert qn.key == "currency:0"
    apply_answer(d, "currency:0", "UZS", directory)
    qn = next_question(d, directory)
    assert qn.key == "who"  # неизвестное имя: кто это (или приход) — спрашиваем, а не угадываем


async def test_unknown_person_is_asked(directory):
    d = parse_message("2400000 сум Бунёд ака", directory)
    qn = next_question(d, directory)
    assert qn.key == "who"
    apply_answer(d, "who", "assembler", directory)
    assert d.group == "assembler" and d.counterparty_name == "Бунёд ака"
    assert next_question(d, directory) is None  # счёт по умолчанию — Наличные UZS


async def test_card_hint_selects_card_account(directory, accounts):
    d = parse_message("2400000 сум Blum (картадан)", directory)
    assert next_question(d, directory) is None
    assert d.amounts[0].account_id == accounts["Банковская карта"].id


async def test_usd_card_hint_without_usd_card_asks(directory):
    d = parse_message("500$ Blum картой", directory)
    qn = next_question(d, directory)
    assert qn.key == "account:0"


async def test_other_expense_and_income(directory):
    d = parse_message("50 000 сум обед", directory)
    assert d.group == "other" and d.category_id is not None
    d = parse_message("+5 000 000 сум пополнение кассы", directory)
    assert d.type == "income" and d.group == "income"
    d = parse_message("возврат от Blum 200$", directory)
    assert d.type == "income" and d.counterparty_name == "Blum"
    d = parse_message("+300$", directory)
    assert d.type == "income" and next_question(d, directory).key == "category"


async def test_multipliers(directory):
    d = parse_message("1,5 млн сум такси", directory)
    assert d.amounts[0].amount == Decimal("1500000")
    d = parse_message("500к сум обед", directory)
    assert d.amounts[0].amount == Decimal("500000")


async def test_no_amount(directory):
    d = parse_message("Охун зарплата", directory)
    assert not d.amounts
    assert next_question(d, directory).key == "amount"


async def test_bare_number_after_order_marker_is_not_amount(directory):
    d = parse_message("1000$ Blum заказ 125", directory)
    assert len(d.amounts) == 1 and d.object == "заказ 125"


async def test_uzbek_words(directory):
    d = parse_message("-800$ Убайга бердим", directory)
    assert d.type == "expense" and d.unknown_name == "Убай"
    d = parse_message("7.445.000 сум Месанга бердим", directory)
    assert d.type == "expense" and d.unknown_name == "Месан" and d.amounts[0].amount == Decimal("7445000")
    d = parse_message("500$ Ольга", directory)  # без узбекского глагола окончание не трогаем
    assert d.unknown_name == "Ольга"
    d = parse_message("2 000 000 сум олдим", directory)
    assert d.type == "income"


def test_split_operations():
    from nigget_finance.bot.handlers.ops import split_operations

    assert split_operations("+100$\n+6000$ (Avaz Pro)\n\n-800$ Убайга бердим") == [
        "+100$", "+6000$ (Avaz Pro)", "-800$ Убайга бердим"]
    assert split_operations("500$ Охун\nаванс за ноябрь") == ["500$ Охун аванс за ноябрь"]
    assert split_operations("500$ Охун") == ["500$ Охун"]


async def test_spoken_uzbek_and_russian(directory):
    d = parse_message("Аброр акага беш юз доллар ойлик бердим", directory)
    assert d.type == "expense" and d.group == "salary" and d.counterparty_name == "Аброр ака"
    assert [(a.amount, a.currency) for a in d.amounts] == [(Decimal("500"), "USD")]
    d = parse_message("етти миллион тўрт юз қирқ беш минг сум Месанга бердим", directory)
    assert d.amounts[0].amount == Decimal("7445000") and d.amounts[0].currency == "UZS"
    d = parse_message("семь миллионов четыреста сорок пять тысяч сум мягкий аванс", directory)
    assert d.amounts[0].amount == Decimal("7445000") and d.counterparty_name == "Цех мягкой мебели"
    d = parse_message("доставкага икки юз эллик минг сум бердим", directory)
    assert d.group == "other" and d.amounts[0].amount == Decimal("250000")


def test_words_to_numbers():
    from nigget_finance.services.numwords import words_to_numbers as w

    assert w("беш юз доллар") == "500 доллар"
    assert w("7 миллион 445 минг сум") == "7445000 сум"
    assert w("полтора миллиона сум") == "1500000 сум"
    assert w("икки ярим миллион сум") == "2500000 сум"
    assert w("он сказал") == "он сказал"  # «он» без числа рядом — не число
    assert w("заказ 125") == "заказ 125"


async def test_transcribed_phrases(session, directory):
    """Фразы в том виде, в каком их вернул OpenAI при распознавании тестовых голосовых."""
    d = parse_message("Аброр акага 500$ ойлик бердим.", directory)
    assert d.group == "salary" and d.counterparty_name == "Аброр ака" and d.amounts[0].amount == Decimal("500")
    d = parse_message("7 445 000 сум месяну за мягкую мебель объект Селхоз", directory)
    assert d.counterparty_name == "Цех мягкой мебели" and d.object == "Селхоз"
    assert d.amounts[0].amount == Decimal("7445000") and d.amounts[0].currency == "UZS"


def test_split_spoken():
    from nigget_finance.services.parser import split_spoken

    assert split_spoken("Охунга 500 доллар бердим, яна Aluframe га 300 доллар") == [
        "Охунга 500 доллар бердим", "Aluframe га 300 доллар"]
    assert split_spoken("Пятьсот долларов Охуну зарплата. Потом двести долларов Blum заказ 125. "
                        "И ещё обед пятьдесят тысяч сум") == [
        "500 долларов Охуну зарплата", "200 долларов Blum заказ 125", "обед 50000 сум"]
    # одна операция с двумя валютами и «аванс» без суммы не делятся
    assert split_spoken("300$ плюс 450 000 сум Aluframe Селхоз") == ["300$ плюс 450 000 сум Aluframe Селхоз"]
    assert split_spoken("Охуну 200 долларов на зарплату, еще такси 80 000 сум.") == [
        "Охуну 200 долларов на зарплату", "такси 80 000 сум"]
    assert split_spoken("500$ Охун, ещё аванс") == ["500$ Охун аванс"]
    assert split_spoken("500$ Охун ещё аванс") == ["500$ Охун ещё аванс"]
    assert split_spoken("1.5 млн сум такси") == ["1500000 сум такси"]


async def test_apply_correction(directory):
    from nigget_finance.services.corrections import apply_correction, tx_id_from

    d = parse_message("300$ Aluframe — Селхоз", directory)
    assert apply_correction(d, "Blum", directory) == ["получатель → Blum"] and d.counterparty_name == "Blum"
    assert apply_correction(d, "Жасур ака", directory) and d.unknown_name == "Жасур ака"
    assert apply_correction(d, "как-то не так", directory) == []
    assert apply_correction(d, "примечание аванс", directory) and d.note == "аванс"
    assert apply_correction(d, "1 200 000 сум", directory) and d.amounts[0].currency == "UZS"
    assert tx_id_from("✅ Сохранено. Операция #14.") == 14
    assert tx_id_from("#3 · Blum\n#4 · Охун") is None  # несколько операций — не угадываем


async def test_known_object_without_dash(directory):
    """«Расход 2 000 000 сум BYD.» — BYD есть среди объектов: это объект, а не неизвестный человек."""
    directory.objects = ["BYD", "Селхоз"]
    d = parse_message("Расход 2 000 000 сум BYD.", directory)
    assert d.object == "BYD" and d.unknown_name is None
    qn = next_question(d, directory)
    assert qn.key == "group" and "BYD" in qn.text


async def test_unknown_word_can_be_object(directory):
    """Нового объекта ещё нет в базе — в вопросе «Кто такой» есть кнопка «Объект»."""
    d = parse_message("Расход 2 000 000 сум Нексия", directory)
    qn = next_question(d, directory)
    assert qn.key == "who" and ("object", "🏗 Объект") in qn.options
    apply_answer(d, "who", "object", directory)
    assert d.object == "Нексия" and d.unknown_name is None and d.type == "expense"
    assert next_question(d, directory).key == "group"
    # если объект уже указан через тире — кнопки «Объект» нет
    d = parse_message("500$ Нексия — Селхоз", directory)
    assert "object" not in dict(next_question(d, directory).options)


async def test_known_object_on_income(directory):
    """Приход с названием известного объекта: объект подставляется, тип поступления спрашиваем."""
    directory.objects = ["Нексия"]
    d = parse_message("приход 1000$ нексия", directory)
    assert d.object == "Нексия" and d.type == "income"
    assert next_question(d, directory).key == "category"
