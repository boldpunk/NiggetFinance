"""Сверка с банковской выпиской (CSV или Excel из любого банка).

Столбцы ищутся по заголовкам на русском, английском и узбекском: дата, сумма (или отдельно приход и расход),
описание. Строка выписки совпадает с операцией бота по тому же счёту, если совпадают сумма и направление,
а даты отличаются не больше чем на 2 дня.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Transaction, TransactionItem, TxStatus
from ..money import q, to_decimal


class StatementError(Exception):
    pass


@dataclass
class StatementRow:
    day: date
    amount: Decimal  # приход > 0, расход < 0
    description: str = ""

    def to_dict(self) -> dict:
        return {"day": self.day.isoformat(), "amount": str(self.amount), "description": self.description}

    @classmethod
    def from_dict(cls, d: dict) -> StatementRow:
        return cls(date.fromisoformat(d["day"]), Decimal(d["amount"]), d.get("description", ""))


HEADERS = {
    "date": ("дата", "date", "sana", "сана", "время", "vaqt"),
    "amount": ("сумма", "amount", "summa", "сумма операции", "miqdor"),
    "debit": ("расход", "дебет", "debit", "списание", "chiqim", "чиқим", "чиким", "outflow", "withdrawal"),
    "credit": ("приход", "кредит", "credit", "зачисление", "поступление", "kirim", "кирим", "inflow", "deposit"),
    "desc": ("описание", "назначение", "комментарий", "детали", "details", "description", "izoh", "изоҳ", "изох",
             "мерчант", "merchant", "получатель", "контрагент", "наименование", "место", "operation", "операция"),
}

DATE_FORMATS = ("%d.%m.%Y", "%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S",
                "%d/%m/%Y", "%d.%m.%y", "%d-%m-%Y", "%Y-%m-%dT%H:%M:%S")


def _cell_date(v) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for candidate in (s, s.split(" ")[0], s.split("T")[0]):
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    m = re.match(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})", s)
    if m:
        d, mo, y = (int(x) for x in m.groups())
        try:
            return date(y + 2000 if y < 100 else y, mo, d)
        except ValueError:
            return None
    return None


def _cell_amount(v) -> Decimal | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return q(Decimal(str(v)))
    s = str(v).strip().replace(" ", " ")
    neg = s.startswith(("-", "−", "(")) or s.endswith("-")
    s = re.sub(r"[^\d.,\s]", "", s).strip()
    d = to_decimal(s) if s else None
    if d is None:
        return None
    return q(-d if neg else d)


def _rows_from_bytes(data: bytes, filename: str) -> list[list]:
    name = filename.lower()
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook

        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    if name.endswith(".xls"):
        raise StatementError("Старый формат .xls не поддерживается — сохраните выписку как .xlsx или .csv.")
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise StatementError("Не удалось прочитать файл: неизвестная кодировка.")
    sample = text[:8000]
    # «;» и табуляцию банки используют как разделитель; запятая бывает десятичной («450 000,00»), поэтому — последней
    delimiter = ";" if ";" in sample else ("\t" if "\t" in sample else ",")
    return [row for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _find_columns(rows: list[list]) -> tuple[int, dict[str, int]]:
    for i, row in enumerate(rows[:40]):
        cells = [str(c or "").strip().lower() for c in row]
        cols: dict[str, int] = {}
        for role, words in HEADERS.items():
            for j, c in enumerate(cells):
                if j in cols.values() or not c:
                    continue
                if any(c == w or c.startswith(w) or f" {w}" in f" {c}" for w in words):
                    cols.setdefault(role, j)
                    break
        if "date" in cols and ("amount" in cols or "debit" in cols or "credit" in cols):
            return i, cols
    raise StatementError("Не нашёл в файле столбцы «Дата» и «Сумма» (или «Приход»/«Расход»).")


def parse_statement(data: bytes, filename: str) -> list[StatementRow]:
    rows = _rows_from_bytes(data, filename)
    head, cols = _find_columns(rows)
    out: list[StatementRow] = []
    for row in rows[head + 1:]:
        def cell(role):
            j = cols.get(role)
            return row[j] if j is not None and j < len(row) else None

        day = _cell_date(cell("date"))
        if day is None:
            continue
        if "debit" in cols or "credit" in cols:  # отдельные столбцы прихода и расхода
            amount = (abs(_cell_amount(cell("credit")) or Decimal(0))) - abs(_cell_amount(cell("debit")) or Decimal(0))
            if not amount and "amount" in cols:
                amount = _cell_amount(cell("amount"))
        else:  # одна сумма со знаком
            amount = _cell_amount(cell("amount"))
        if not amount:
            continue
        desc = " ".join(str(cell("desc") or "").split())[:120]
        out.append(StatementRow(day, amount, desc))
    if not out:
        raise StatementError("В выписке не нашлось ни одной операции с датой и суммой.")
    return out


@dataclass
class Reconciliation:
    rows: list[StatementRow]
    matched: list[tuple[int, int]] = field(default_factory=list)  # (номер строки выписки, id операции)
    missing_in_bot: list[int] = field(default_factory=list)       # номера строк выписки
    missing_in_statement: list[Transaction] = field(default_factory=list)

    @property
    def start(self) -> date:
        return min(r.day for r in self.rows)

    @property
    def end(self) -> date:
        return max(r.day for r in self.rows)


async def reconcile(session: AsyncSession, account_id: int, rows: list[StatementRow], tolerance_days: int = 2
                    ) -> Reconciliation:
    res = Reconciliation(rows)
    start, end = res.start, res.end
    items = (await session.execute(
        select(TransactionItem, Transaction)
        .join(Transaction, Transaction.id == TransactionItem.transaction_id)
        .where(TransactionItem.account_id == account_id, Transaction.status == TxStatus.ACTIVE,
               Transaction.op_date >= start - timedelta(days=tolerance_days),
               Transaction.op_date <= end + timedelta(days=tolerance_days))
    )).unique().all()
    pool = [(item, tx) for item, tx in items]
    used: set[int] = set()
    for idx, r in sorted(enumerate(rows), key=lambda x: x[1].day):
        direction = "in" if r.amount > 0 else "out"
        best = None
        for item, tx in pool:
            if item.id in used or item.direction != direction or q(item.amount) != q(abs(r.amount)):
                continue
            gap = abs((tx.op_date - r.day).days)
            if gap <= tolerance_days and (best is None or gap < best[0]):
                best = (gap, item, tx)
        if best:
            used.add(best[1].id)
            res.matched.append((idx, best[2].id))
        else:
            res.missing_in_bot.append(idx)
    seen = set()
    for item, tx in pool:
        if item.id not in used and start <= tx.op_date <= end and tx.id not in seen:
            seen.add(tx.id)
            res.missing_in_statement.append(tx)
    return res


def draft_text(r: StatementRow, currency: str) -> str:
    """Текст операции для «Записать»: сумма с валютой и описание без цифр (номера карт, терминалов)."""
    from ..money import fmt_number

    desc = re.sub(r"[\d$№#*]+", " ", r.description)
    desc = re.sub(r"\b(uzs|usd|сум|sum)\b", " ", desc, flags=re.I)
    desc = " ".join(desc.split())[:60]
    sign = "+" if r.amount > 0 else ""
    cur = "$" if currency == "USD" else " сум"
    return f"{sign}{fmt_number(abs(r.amount))}{cur} {desc}".strip()
