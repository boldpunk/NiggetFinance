from datetime import date, timedelta
from decimal import Decimal

import pytest

from nigget_finance.services import analytics, cash, ledger
from nigget_finance.services.draft import DraftAmount, TxDraft
from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import next_question
from nigget_finance.services.transactions import (
    TxError,
    cancel_transaction,
    check_negative,
    draft_from_tx,
    save_draft,
    update_from_draft,
)

D1 = date(2026, 1, 10)
D2 = date(2026, 1, 11)
D3 = date(2026, 1, 12)


async def add(session, directory, user, text, day, msg_id=None):
    d = parse_message(text, directory)
    assert next_question(d, directory) is None, text
    d.op_date = day
    d.source_chat_id = 100 if msg_id else None
    d.source_message_id = msg_id
    tx, _ = await save_draft(session, d, user)
    await session.commit()
    return tx


async def bal(session, accounts, name, day):
    return (await ledger.current_balances(session, day))[accounts[name].id]


async def test_open_day_and_balances(session, admin, accounts, directory):
    usd, uzs = accounts["Наличные USD"], accounts["Наличные UZS"]
    await cash.open_day(session, D1, admin, {usd.id: Decimal("5000"), uzs.id: Decimal("20000000")})
    await add(session, directory, admin, "500$ Охун — зарплата", D1)
    await add(session, directory, admin, "300$ + 450 000 сум Aluframe — Селхоз", D1)
    await add(session, directory, admin, "+1 000 000 сум пополнение", D1)
    assert await bal(session, accounts, "Наличные USD", D1) == Decimal("4200")
    assert await bal(session, accounts, "Наличные UZS", D1) == Decimal("20550000")

    s = await ledger.period_summary(session, D1, D1)
    assert s["USD"].opening == Decimal("5000") and s["USD"].expense == Decimal("800") and s["USD"].closing == Decimal("4200")
    assert s["UZS"].income == Decimal("1000000") and s["UZS"].expense == Decimal("450000")

    # следующий день — перенос остатка
    await cash.open_day(session, D2, admin, None)
    assert await bal(session, accounts, "Наличные USD", D2) == Decimal("4200")


async def test_manual_opening_requires_reason(session, admin, accounts, directory):
    usd = accounts["Наличные USD"]
    await cash.open_day(session, D1, admin, {usd.id: Decimal("1000")})
    await add(session, directory, admin, "100$ Охун зарплата", D1)
    with pytest.raises(TxError):
        await cash.open_day(session, D2, admin, {usd.id: Decimal("850")})
    await cash.open_day(session, D2, admin, {usd.id: Decimal("850")}, reason="Недостача 50$")
    await session.commit()
    s = await ledger.period_summary(session, D2, D2)
    assert s["USD"].opening == Decimal("850")
    # за два дня корректировка видна отдельно, а не как расход
    s = await ledger.period_summary(session, D1, D2)
    assert s["USD"].expense == Decimal("100") and s["USD"].adjustment == Decimal("-50")
    assert s["USD"].closing == Decimal("850")


async def test_backdated_operation_recalculates(session, admin, accounts, directory):
    usd = accounts["Наличные USD"]
    await cash.open_day(session, D1, admin, {usd.id: Decimal("1000")})
    await cash.close_day(session, D1, admin)
    await cash.open_day(session, D2, admin, None)
    await cash.close_day(session, D2, admin)
    await cash.open_day(session, D3, admin, None)
    await session.commit()
    assert await bal(session, accounts, "Наличные USD", D3) == Decimal("1000")

    # день закрыт — обычная запись запрещена
    d = parse_message("200$ Blum", directory)
    next_question(d, directory)
    d.op_date = D1
    with pytest.raises(TxError):
        await save_draft(session, d, admin)
    d.is_backdated = True
    tx, created = await save_draft(session, d, admin)
    await session.commit()
    assert created and tx.is_backdated
    assert await bal(session, accounts, "Наличные USD", D1) == Decimal("800")
    assert await bal(session, accounts, "Наличные USD", D3) == Decimal("800")
    # сохранённые остатки тоже пересчитаны
    from sqlalchemy import select

    from nigget_finance.db.models import AuditLog, DailyBalance

    rows = (await session.scalars(select(DailyBalance).where(DailyBalance.account_id == usd.id).order_by(DailyBalance.day))).all()
    assert [r.opening_balance for r in rows] == [Decimal("1000"), Decimal("800"), Decimal("800")]
    assert rows[0].closing_calculated == Decimal("800")
    log = (await session.scalars(select(AuditLog).where(AuditLog.action == "create_backdated"))).all()
    assert len(log) == 1


async def test_transfer_does_not_affect_income_expense(session, admin, accounts):
    usd, uzs = accounts["Наличные USD"], accounts["Наличные UZS"]
    await cash.open_day(session, D1, admin, {usd.id: Decimal("1000"), uzs.id: Decimal("0")})
    d = TxDraft(type="transfer", op_date=D1, from_account_id=usd.id, to_account_id=uzs.id,
                amounts=[DraftAmount(Decimal("100"), "USD", usd.id)], to_amount=Decimal("1280000"),
                exchange_rate=Decimal("12800"))
    await save_draft(session, d, admin)
    await session.commit()
    s = await ledger.period_summary(session, D1, D1)
    assert s["USD"].expense == 0 and s["USD"].income == 0
    assert s["UZS"].expense == 0 and s["UZS"].income == 0
    assert s["USD"].closing == Decimal("900") and s["UZS"].closing == Decimal("1280000")
    assert await analytics.totals(session, D1, D1) == {}

    # перевод между валютами без курса запрещён
    bad = TxDraft(type="transfer", op_date=D1, from_account_id=usd.id, to_account_id=uzs.id,
                  amounts=[DraftAmount(Decimal("10"), "USD", usd.id)], to_amount=Decimal("128000"))
    with pytest.raises(TxError):
        await save_draft(session, bad, admin)


async def test_duplicate_message_not_saved_twice(session, admin, directory):
    tx1 = await add(session, directory, admin, "100$ Blum", D1, msg_id=555)
    d = parse_message("100$ Blum", directory)
    next_question(d, directory)
    d.op_date, d.source_chat_id, d.source_message_id = D1, 100, 555
    tx2, created = await save_draft(session, d, admin)
    assert not created and tx2.id == tx1.id


async def test_cancel_and_edit_keep_history(session, admin, accounts, directory):
    usd = accounts["Наличные USD"]
    await cash.open_day(session, D1, admin, {usd.id: Decimal("1000")})
    tx = await add(session, directory, admin, "100$ Blum", D1)
    d = draft_from_tx(tx)
    d.amounts[0].amount = Decimal("150")
    tx = await update_from_draft(session, tx, d, admin, "Опечатка")
    await session.commit()
    assert tx.version == 2
    assert await bal(session, accounts, "Наличные USD", D1) == Decimal("850")
    await cancel_transaction(session, tx, admin, "Ошибочная запись")
    await session.commit()
    assert await bal(session, accounts, "Наличные USD", D1) == Decimal("1000")
    from sqlalchemy import select

    from nigget_finance.db.models import AuditLog, Transaction

    assert (await session.get(Transaction, tx.id)) is not None  # не удалена физически
    actions = [a.action for a in (await session.scalars(select(AuditLog).where(AuditLog.entity == "transaction").order_by(AuditLog.id))).all()]
    assert actions == ["create_backdated", "update", "cancel"]  # дата операции в прошлом


async def test_negative_balance_warning(session, admin, accounts, directory):
    usd = accounts["Наличные USD"]
    await cash.open_day(session, D1, admin, {usd.id: Decimal("100")})
    d = parse_message("150$ Blum", directory)
    next_question(d, directory)
    d.op_date = D1
    w = await check_negative(session, d)
    assert len(w) == 1 and w[0].balance_after == Decimal("-50")


async def test_operator_permissions(session, admin, operator, directory):
    from nigget_finance.services.transactions import can_edit

    tx = await add(session, directory, admin, "100$ Blum", date.today())
    ok, _ = await can_edit(session, operator, tx)
    assert not ok
    tx2 = await add(session, directory, operator, "50$ EMAN", date.today())
    ok, _ = await can_edit(session, operator, tx2)
    assert ok


async def test_reports_render(session, admin, accounts, directory):
    usd = accounts["Наличные USD"]
    await cash.open_day(session, D1, admin, {usd.id: Decimal("5000")})
    await add(session, directory, admin, "500$ Охун — зарплата", D1)
    await add(session, directory, admin, "300$ + 450 000 сум Aluframe — Селхоз", D1)
    await add(session, directory, admin, "50 000 сум обед", D1)
    text = await analytics.daily_report_text(session, D1)
    assert "Ежедневный отчёт" in text and "Aluframe" in text and "Охун" in text
    assert "<pre>" in text and "−800 $" in text and "═" in text  # блок кассовой книги, суммы со знаком
    groups = await analytics.by_group(session, D1, D1)
    assert groups["salary"] == {"USD": Decimal("500.00")}
    assert groups["partner"] == {"USD": Decimal("300.00"), "UZS": Decimal("450000.00")}
    rows = await analytics.by_person(session, "partner", D1, D1)
    assert rows[0][0] == "Aluframe" and rows[0][2] == 1
    series = await ledger.balance_series(session, D1, D1 + timedelta(days=2))
    assert series["USD"][-1][1] == Decimal("4200")
