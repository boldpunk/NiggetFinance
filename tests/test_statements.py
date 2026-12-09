from datetime import date
from decimal import Decimal

from openpyxl import Workbook

from nigget_finance.services import statements
from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import next_question
from nigget_finance.services.transactions import save_draft

CSV_SIGNED = """Выписка по карте 8600 **** 1234
Дата операции;Описание;Сумма, UZS
01.12.2026 10:15;OOO ALUFRAME TASHKENT;-450 000,00
02.12.2026 12:00;Пополнение с карты;1 000 000,00
03.12.2026 09:00;YANDEX GO 77;-35 000,00
""".encode("cp1251")


def test_parse_csv_signed_cp1251():
    rows = statements.parse_statement(CSV_SIGNED, "vypiska.csv")
    assert [(r.day, r.amount) for r in rows] == [
        (date(2026, 12, 1), Decimal("-450000.00")), (date(2026, 12, 2), Decimal("1000000.00")),
        (date(2026, 12, 3), Decimal("-35000.00"))]
    assert rows[0].description == "OOO ALUFRAME TASHKENT"


def test_parse_xlsx_debit_credit_uzbek(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Kapitalbank"])
    ws.append(["Sana", "Izoh", "Kirim", "Chiqim"])
    ws.append([date(2026, 12, 1), "Blum", None, 300])
    ws.append([date(2026, 12, 4), "Mijoz to'lovi", 5000000, None])
    p = tmp_path / "s.xlsx"
    wb.save(p)
    rows = statements.parse_statement(p.read_bytes(), "s.xlsx")
    assert [(r.day, r.amount, r.description) for r in rows] == [
        (date(2026, 12, 1), Decimal("-300.00"), "Blum"), (date(2026, 12, 4), Decimal("5000000.00"), "Mijoz to'lovi")]


def test_draft_text_strips_digits():
    r = statements.StatementRow(date(2026, 12, 3), Decimal("-35000"), "YANDEX GO 77 UZS 8600***1234")
    assert statements.draft_text(r, "UZS") == "35 000 сум YANDEX GO"


async def test_reconcile(session, admin, accounts, directory):
    card = accounts["Банковская карта"]
    for text, day in (("450 000 сум Aluframe (карта)", date(2026, 12, 2)), ("80 000 сум обед (карта)", date(2026, 12, 3))):
        d = parse_message(text, directory)
        next_question(d, directory)
        d.op_date = day
        await save_draft(session, d, admin)
    await session.commit()
    rows = statements.parse_statement(CSV_SIGNED, "v.csv")
    res = await statements.reconcile(session, card.id, rows)
    assert [rows[i].description for i, _ in res.matched] == ["OOO ALUFRAME TASHKENT"]  # дата отличается на 1 день
    assert [rows[i].description for i in res.missing_in_bot] == ["Пополнение с карты", "YANDEX GO 77"]
    assert [tx.items[0].amount for tx in res.missing_in_statement] == [Decimal("80000.00")]
