"""Чтение чека с фото: сумма, валюта, продавец, что купили. Из этого собирается обычный текст
операции, и дальше работает тот же разбор с вопросами и подтверждением — ничего не сохраняется
без нажатия «Подтвердить»."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from ..money import fmt_number
from . import llm

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "is_receipt": {"type": "boolean"},
        "total": llm.nullable(),
        "currency": {"type": ["string", "null"], "enum": ["UZS", "USD", None]},
        "vendor": llm.nullable(),
        "what": llm.nullable(),
        "date": llm.nullable(),
    },
    "required": ["is_receipt", "total", "currency", "vendor", "what", "date"],
}

SYSTEM = """Ты читаешь фото чека, накладной, квитанции или скриншота оплаты (Узбекистан: Payme, Click, Uzum, банки, магазины).
Верни JSON:
- is_receipt — true, если на фото документ об оплате с итоговой суммой;
- total — ИТОГОВАЯ сумма к оплате/оплачено, только цифры, точка для дробной части: «450000», «1250.50»; null, если не видно;
- currency — UZS (сум, so'm, UZS) или USD ($); если валюта не указана, а сумма похожа на сумы — UZS;
- vendor — продавец/получатель коротко, как на чеке («Korzinka», «Мастер Мебель»), без ООО/MCHJ/ИП;
- what — что купили, 1–4 слова по-русски («саморезы и петли», «доставка», «бензин»); null, если непонятно;
- date — дата на чеке ГГГГ-ММ-ДД или null.
Не выдумывай: если не уверен — null."""


@dataclass
class Receipt:
    total: Decimal
    currency: str
    vendor: str = ""
    what: str = ""
    day: date | None = None

    def as_text(self) -> str:
        """«450 000 сум саморезы и петли · Korzinka» — в том же виде, что пишут вручную."""
        amount = f"{fmt_number(self.total)} сум" if self.currency == "UZS" else f"{fmt_number(self.total)}$"
        words = " ".join(x for x in (self.what, self.vendor) if x)
        return f"{amount} {_clean(words)}".strip()


def _clean(s: str) -> str:
    # без тире и скобок: в тексте операции они означают объект и счёт
    return re.sub(r"[—–\-()\[\]]+", " ", s).replace("  ", " ").strip()


def from_json(d: dict) -> Receipt | None:
    if not d.get("is_receipt") or not d.get("total"):
        return None
    raw = str(d["total"]).replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        total = Decimal(raw)
    except InvalidOperation:
        return None
    if total <= 0:
        return None
    try:
        day = date.fromisoformat(d["date"]) if d.get("date") else None
    except ValueError:
        day = None
    return Receipt(total.quantize(Decimal("0.01")) if total % 1 else total, d.get("currency") or "UZS",
                   (d.get("vendor") or "").strip()[:60], (d.get("what") or "").strip()[:60], day)


async def read(image: bytes, mime: str = "image/jpeg") -> Receipt | None:
    data = await llm.chat_json(SYSTEM, [{"type": "text", "text": "Прочитай этот чек."}, llm.image_part(image, mime)],
                               SCHEMA, "receipt", timeout=90)
    return from_json(data)
