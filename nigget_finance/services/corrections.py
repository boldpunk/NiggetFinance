"""Исправление операции ответом на её сообщение: «350$», «это Селхоз», «вчера», «Aluframe», «отмена»."""
from __future__ import annotations

import re

from ..money import fmt_money
from ..timeutil import fmt_date, parse_date, today
from .draft import DraftAmount, TxDraft
from .parser import GROUP_TO_KIND, KIND_TO_GROUP, Directory, norm, parse_message

TX_ID = re.compile(r"#(\d+)")
CANCEL_WORDS = {"отмена", "отмени", "отменить", "отменяю", "удали", "удалить", "бекор", "бекор қил", "bekor"}
OBJECT_RX = re.compile(r"^(?:это|объект|обьект|на\s+объект|для\s+объекта|по\s+объекту|[-–—])\s*:?\s*(.+)$", re.I)
NOTE_RX = re.compile(r"^(?:примечание|комментарий|коммент|изоҳ|izoh)\s*:?\s*(.+)$", re.I)


def _looks_like_name(text: str) -> bool:
    """«Бобур», «Жасур ака» — похоже на имя; «ну как-то так» — нет."""
    words = text.split()
    return 1 <= len(words) <= 3 and words[0][:1].isupper() and all(
        w[:1].isupper() or norm(w) in ("ака", "опа", "aka", "opa") for w in words)


def tx_id_from(text: str | None) -> int | None:
    """Номер операции из сообщения бота; None, если номеров нет или их несколько."""
    ids = set(TX_ID.findall(text or ""))
    return int(ids.pop()) if len(ids) == 1 else None


def is_cancel(text: str) -> bool:
    return norm(text).strip(" .!") in CANCEL_WORDS


def apply_correction(d: TxDraft, text: str, directory: Directory) -> list[str]:
    """Меняет черновик операции по тексту исправления. Возвращает описание изменений (пусто — не понял)."""
    text = text.strip()
    changes: list[str] = []

    day = parse_date(text)
    if day is not None:
        if day > today():
            return []
        d.op_date = day
        d.is_backdated = day < today()
        return [f"дата → {fmt_date(day)}"]

    m = NOTE_RX.match(text)
    if m:
        d.note = m.group(1).strip()
        return [f"примечание → {d.note}"]

    m = OBJECT_RX.match(text)
    if m and not re.search(r"\d+\s*(\$|сум|usd|uzs)", text, re.I):
        d.object = m.group(1).strip(" .")
        return [f"объект → {d.object}"]

    p = parse_message(text, directory)

    if p.amounts:
        if len(p.amounts) == 1 and p.amounts[0].currency is None and len(d.amounts) == 1:
            p.amounts[0].currency = d.amounts[0].currency  # «350» — в той же валюте
        old_acc = {a.currency: a.account_id for a in d.amounts}
        d.amounts = [DraftAmount(a.amount, a.currency, old_acc.get(a.currency), a.account_hint) for a in p.amounts]
        changes.append("сумма → " + ", ".join(fmt_money(a.amount, a.currency) if a.currency else str(a.amount)
                                             for a in d.amounts))

    if p.counterparty_id and p.counterparty_kind:
        d.counterparty_kind, d.counterparty_id, d.counterparty_name = p.counterparty_kind, p.counterparty_id, p.counterparty_name
        d.unknown_name = None
        if d.type == "expense" and (d.group is None or d.group in GROUP_TO_KIND):
            d.group = KIND_TO_GROUP[p.counterparty_kind]
            d.category_id = None
        changes.append(f"получатель → {p.counterparty_name}")
    elif p.unknown_name and not p.amounts and _looks_like_name(text):
        d.counterparty_kind = d.counterparty_id = d.counterparty_name = None
        d.unknown_name, d.typed_name, d.similar_checked = p.unknown_name, p.unknown_name, False
        d.group = None if d.type == "expense" else d.group
        changes.append(f"получатель → {p.unknown_name}")

    if p.group and p.group != d.group and not p.counterparty_id:
        d.group = p.group
        d.category_id = p.category_id
        if p.group in GROUP_TO_KIND and d.counterparty_kind and d.counterparty_kind != GROUP_TO_KIND[p.group]:
            d.counterparty_kind, d.counterparty_id = GROUP_TO_KIND[p.group], None
        cat = directory.category(p.category_id)
        changes.append("категория → " + (cat.name if cat else p.group))
    elif p.category_id and p.category_id != d.category_id:
        d.category_id = p.category_id
        cat = directory.category(p.category_id)
        changes.append(f"категория → {cat.name if cat else ''}")

    if p.object:
        d.object = p.object
        changes.append(f"объект → {p.object}")
    return changes
