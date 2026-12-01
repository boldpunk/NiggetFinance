"""Официальный курс доллара ЦБ Узбекистана (cbu.uz) — загружается автоматически каждое утро."""
from __future__ import annotations

import logging
import os
import ssl
from datetime import date, datetime
from decimal import Decimal

import aiohttp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import ExchangeRate
from ..money import to_decimal
from . import audit
from . import settings as cfg

log = logging.getLogger(__name__)

CBU_URL = "https://cbu.uz/ru/arkhiv-kursov-valyut/json/USD/"


class RateError(Exception):
    pass


def _ssl() -> ssl.SSLContext | bool:
    cafile = os.environ.get("SSL_CERT_FILE")
    return ssl.create_default_context(cafile=cafile) if cafile and os.path.exists(cafile) else True


def parse_cbu(payload) -> tuple[Decimal, date]:
    """Ответ cbu.uz: список с одним объектом {"Ccy": "USD", "Rate": "12 345.67", "Date": "01.12.2026", ...}."""
    items = payload if isinstance(payload, list) else [payload]
    for it in items:
        if str(it.get("Ccy", "")).upper() == "USD":
            rate = to_decimal(str(it.get("Rate", "")))
            nominal = to_decimal(str(it.get("Nominal", "1"))) or Decimal(1)
            try:
                day = datetime.strptime(str(it.get("Date", "")), "%d.%m.%Y").date()
            except ValueError as e:
                raise RateError(f"Непонятная дата в ответе ЦБ: {it.get('Date')}") from e
            if rate is None or rate <= 0:
                raise RateError(f"Непонятный курс в ответе ЦБ: {it.get('Rate')}")
            return (rate / nominal).quantize(Decimal("0.0001")), day
    raise RateError("В ответе ЦБ нет курса USD.")


async def fetch_cbu() -> tuple[Decimal, date]:
    async with aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=30)) as s:
        async with s.get(CBU_URL, ssl=_ssl()) as r:
            if r.status != 200:
                raise RateError(f"cbu.uz ответил {r.status}")
            return parse_cbu(await r.json(content_type=None))


async def auto_enabled(session: AsyncSession) -> bool:
    return (await cfg.get(session, "auto_rate", "1")) == "1"


async def update_from_cbu(session: AsyncSession, force: bool = False) -> ExchangeRate | None:
    """Загружает курс ЦБ и сохраняет, если на эту дату курса ещё нет. Возвращает новую запись или None."""
    if not force and not await auto_enabled(session):
        return None
    rate, day = await fetch_cbu()
    exists = await session.scalar(select(ExchangeRate).where(ExchangeRate.effective_date == day,
                                                             ExchangeRate.rate == rate))
    if exists is not None:
        return None
    r = ExchangeRate(rate=rate, effective_date=day, author_id=None)
    session.add(r)
    await session.flush()
    await audit.log(session, None, "create", "exchange_rate", r.id, after={"rate": rate, "date": day},
                    reason="Курс ЦБ Узбекистана (cbu.uz)")
    log.info("Курс ЦБ: 1 USD = %s UZS на %s", rate, day)
    return r
