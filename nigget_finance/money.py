"""Работа с денежными суммами. Только Decimal — никаких float."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum


class Currency(StrEnum):
    USD = "USD"
    UZS = "UZS"


CURRENCIES = (Currency.USD, Currency.UZS)
CURRENCY_LABEL = {Currency.USD: "USD", Currency.UZS: "UZS"}
CURRENCY_SUFFIX = {Currency.USD: "$", Currency.UZS: "сум"}

CENT = Decimal("0.01")
ZERO = Decimal("0")


def q(value: Decimal | int | str) -> Decimal:
    """Квантование до копеек."""
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def to_decimal(text: str) -> Decimal | None:
    """Строка с числом (с пробелами-разделителями, запятой или точкой) → Decimal."""
    t = text.strip().replace(" ", " ").replace(" ", " ").replace("'", "")
    t = t.replace(" ", "")
    if not t:
        return None
    # 1,500,000 / 1.500.000 — разделители тысяч; 1500,50 — десятичная запятая
    if t.count(",") + t.count(".") > 1:
        last_sep = max(t.rfind(","), t.rfind("."))
        tail = t[last_sep + 1 :]
        head = t[:last_sep].replace(",", "").replace(".", "")
        t = head + ("." + tail if len(tail) != 3 else tail)
    elif "," in t or "." in t:
        sep = "," if "," in t else "."
        head, tail = t.split(sep)
        t = head + tail if len(tail) == 3 else head + "." + tail
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d


def fmt_number(value: Decimal, force_decimals: bool = False) -> str:
    value = q(value)
    sign = "−" if value < 0 else ""  # типографский минус (U+2212), как в дизайн-системе
    value = abs(value)
    integer = int(value)
    frac = value - integer
    s = f"{integer:,}".replace(",", " ")
    if frac or force_decimals:
        s += "." + f"{value:.2f}".split(".")[1]
    return sign + s


def fmt_money(value: Decimal, currency: Currency | str) -> str:
    currency = Currency(currency)
    if currency == Currency.USD:
        return f"{fmt_number(value)} $"
    return f"{fmt_number(value)} сум"


def fmt_signed(value: Decimal, currency: Currency | str) -> str:
    sign = "+" if value > 0 else ""
    return sign + fmt_money(value, currency)
