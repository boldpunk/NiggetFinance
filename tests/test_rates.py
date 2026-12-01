from datetime import date
from decimal import Decimal

import pytest

from nigget_finance.services import rates
from nigget_finance.services.ledger import current_rate

SAMPLE = [{"id": 69, "Code": "840", "Ccy": "USD", "CcyNm_RU": "Доллар США", "Nominal": "1",
           "Rate": "12845.37", "Diff": "-3.21", "Date": "01.12.2026"}]


def test_parse_cbu():
    assert rates.parse_cbu(SAMPLE) == (Decimal("12845.3700"), date(2026, 12, 1))
    with pytest.raises(rates.RateError):
        rates.parse_cbu([{"Ccy": "EUR", "Rate": "1", "Date": "01.12.2026"}])


async def test_update_from_cbu(session, monkeypatch):
    async def fake():
        return rates.parse_cbu(SAMPLE)

    monkeypatch.setattr(rates, "fetch_cbu", fake)
    r = await rates.update_from_cbu(session)
    assert r is not None and r.rate == Decimal("12845.37") and r.author_id is None
    assert await rates.update_from_cbu(session) is None  # повторно на ту же дату не пишет
    assert (await current_rate(session)).rate == Decimal("12845.37")
    from nigget_finance.services import settings as cfg

    await cfg.set_value(session, "auto_rate", "0")
    SAMPLE[0]["Rate"] = "12900"
    assert await rates.update_from_cbu(session) is None  # автокурс выключен
    assert await rates.update_from_cbu(session, force=True) is not None  # кнопка «загрузить сейчас»
