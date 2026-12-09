from datetime import date
from decimal import Decimal

from openpyxl import load_workbook

from nigget_finance.services import cash, exports
from nigget_finance.services.analytics import Period
from nigget_finance.services.parser import parse_message
from nigget_finance.services.resolver import next_question
from nigget_finance.services.transactions import save_draft

D1 = date(2026, 3, 2)


async def _fill(session, admin, accounts, directory):
    await cash.open_day(session, D1, admin, {accounts["Наличные USD"].id: Decimal("5000"),
                                            accounts["Наличные UZS"].id: Decimal("30000000")})
    for t in ["500$ Охун — зарплата", "300$ + 450 000 сум Aluframe — Селхоз", "12000000 сум мягкий аванс — Селхоз",
              "1000$ Blum — заказ 125", "50 000 сум обед", "+2 000 000 сум пополнение"]:
        d = parse_message(t, directory)
        assert next_question(d, directory) is None, t
        d.op_date = D1
        await save_draft(session, d, admin)
    await session.commit()


async def test_excel_pdf_png(session, admin, accounts, directory, tmp_path):
    await _fill(session, admin, accounts, directory)
    p = Period(date(2026, 3, 1), date(2026, 3, 31), "Март")
    xlsx = await exports.excel_report(session, p)
    path = tmp_path / "r.xlsx"
    path.write_bytes(xlsx)
    wb = load_workbook(path)
    assert wb.sheetnames == ["Все операции", "Ежедневный отчёт", "Расходы по категориям", "Партнёры",
                             "Сотрудники", "Сборщики", "Остатки", "Аналитика", "Объекты", "Подотчёт"]
    objects_sheet = wb["Объекты"]
    names = [objects_sheet.cell(r, 1).value for r in range(4, objects_sheet.max_row)]
    assert "Селхоз" in names and "заказ 125" in names
    ws = wb["Все операции"]
    assert ws.auto_filter.ref and ws.max_row >= 3 + 6
    pdf = await exports.pdf_report(session, p)
    assert pdf.startswith(b"%PDF") and len(pdf) > 10_000
    for kind, _ in exports.CHART_KINDS:
        png = await exports.chart_png(session, kind, p)
        assert png.startswith(b"\x89PNG"), kind
