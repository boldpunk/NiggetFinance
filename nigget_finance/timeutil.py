from __future__ import annotations

from datetime import date, datetime

from .config import get_settings


def now() -> datetime:
    return datetime.now(get_settings().zone)


def today() -> date:
    return now().date()


def fmt_date(d: date) -> str:
    return d.strftime("%d.%m.%Y")


def fmt_dt(dt: datetime) -> str:
    return dt.astimezone(get_settings().zone).strftime("%d.%m.%Y %H:%M")


def parse_date(text: str, default_year: int | None = None) -> date | None:
    """Разбирает ДД.ММ.ГГГГ, ДД.ММ.ГГ, ДД.ММ, ГГГГ-ММ-ДД, а также «сегодня»/«вчера»."""
    from datetime import timedelta

    t = text.strip().lower()
    if t in {"сегодня", "today"}:
        return today()
    if t in {"вчера", "yesterday"}:
        return today() - timedelta(days=1)
    if t in {"позавчера"}:
        return today() - timedelta(days=2)
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(t, fmt).date()
        except ValueError:
            pass
    try:
        d = datetime.strptime(t, "%d.%m")
        return d.replace(year=default_year or today().year).date()
    except ValueError:
        return None
