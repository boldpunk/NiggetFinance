from decimal import Decimal

from nigget_finance.money import fmt_money, fmt_number, q, to_decimal


def test_to_decimal_variants():
    assert to_decimal("450 000") == Decimal("450000")
    assert to_decimal("450000") == Decimal("450000")
    assert to_decimal("1 500 000,50") == Decimal("1500000.50")
    assert to_decimal("1.500.000") == Decimal("1500000")
    assert to_decimal("1,500,000") == Decimal("1500000")
    assert to_decimal("1200.5") == Decimal("1200.5")
    assert to_decimal("1,5") == Decimal("1.5")
    assert to_decimal("abc") is None


def test_format():
    assert fmt_number(Decimal("450000")) == "450 000"
    assert fmt_number(Decimal("1234.5")) == "1 234.50"
    assert fmt_number(Decimal("-2500")) == "−2 500"  # типографский минус
    assert fmt_money(Decimal("300"), "USD") == "300 $"
    assert fmt_money(Decimal("450000"), "UZS") == "450 000 сум"


def test_no_float_rounding():
    assert q(Decimal("0.1") + Decimal("0.2")) == Decimal("0.30")
