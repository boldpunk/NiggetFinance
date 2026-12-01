from datetime import date

import pytest

from nigget_finance.db.models import RecurringPayment
from nigget_finance.services import recurring


def test_parse_schedule():
    assert recurring.parse_schedule("5; 5 000 000 сум аренда цеха") == (5, None, "5 000 000 сум аренда цеха")
    assert recurring.parse_schedule("5-го числа; аренда 100$") == (5, None, "аренда 100$")
    assert recurring.parse_schedule("пт; 500$ Охун — зарплата") == (None, 4, "500$ Охун — зарплата")
    assert recurring.parse_schedule("Juma; 500$ Охун") == (None, 4, "500$ Охун")
    for bad in ("5 000 000 сум аренда", "32; 100$", "завтра; 100$"):
        with pytest.raises(ValueError):
            recurring.parse_schedule(bad)


def test_is_due():
    rent = RecurringPayment(template="x", day_of_month=31, weekday=None, is_active=True)
    assert recurring.is_due(rent, date(2026, 2, 28))       # в феврале — последний день
    assert not recurring.is_due(rent, date(2026, 3, 30))
    assert recurring.is_due(rent, date(2026, 3, 31))
    rent.last_fired_on = date(2026, 3, 31)
    assert not recurring.is_due(rent, date(2026, 3, 31))   # повторно в тот же день — нет
    friday = RecurringPayment(template="x", day_of_month=None, weekday=4, is_active=True)
    assert recurring.is_due(friday, date(2026, 12, 4)) and not recurring.is_due(friday, date(2026, 12, 3))
    friday.is_active = False
    assert not recurring.is_due(friday, date(2026, 12, 4))
