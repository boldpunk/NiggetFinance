"""Черновик операции — то, что бот распознал и уточняет у пользователя перед сохранением."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any


@dataclass
class DraftAmount:
    amount: Decimal
    currency: str | None = None  # None — валюта не указана, нужно уточнить
    account_id: int | None = None
    account_hint: str | None = None  # cash / card / bank — подсказка из текста

    def to_dict(self) -> dict[str, Any]:
        return {
            "amount": str(self.amount),
            "currency": self.currency,
            "account_id": self.account_id,
            "account_hint": self.account_hint,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> DraftAmount:
        return cls(
            amount=Decimal(d["amount"]),
            currency=d.get("currency"),
            account_id=d.get("account_id"),
            account_hint=d.get("account_hint"),
        )


@dataclass
class CounterpartyMatch:
    kind: str  # employee / assembler / partner
    id: int
    name: str


@dataclass
class TxDraft:
    type: str | None = None  # expense / income / transfer
    group: str | None = None  # salary / partner / assembler / other / income
    category_id: int | None = None
    counterparty_kind: str | None = None
    counterparty_id: int | None = None
    counterparty_name: str | None = None  # имя (для нового — будет создан при подтверждении)
    amounts: list[DraftAmount] = field(default_factory=list)
    object: str = ""
    note: str = ""
    op_date: date | None = None
    is_backdated: bool = False
    accrual_id: int | None = None
    raw_text: str = ""
    source_chat_id: int | None = None
    source_message_id: int | None = None
    source_line: int = 0
    # кандидаты, если имя совпало с несколькими справочниками
    ambiguous: list[CounterpartyMatch] = field(default_factory=list)
    # имя, которого нет в справочниках, и неизвестно, кто это
    unknown_name: str | None = None
    # перевод между счетами
    from_account_id: int | None = None
    to_account_id: int | None = None
    to_amount: Decimal | None = None
    exchange_rate: Decimal | None = None
    # редактирование существующей операции
    edit_tx_id: int | None = None
    # подтверждения пользователя
    ask_accounts: bool = False  # пользователь хочет выбрать счёт вручную
    negative_ok: bool = False
    duplicate_ok: bool = False
    # подсказки для клиента
    hint_text: str = ""
    # фото чеков: [{"file_id", "file_unique_id", "kind"}]
    attachments: list = field(default_factory=list)
    # обучение на исправлениях
    typed_name: str | None = None       # имя, как его написал человек (если в справочнике не нашлось)
    similar_checked: bool = False       # вопрос «это кто-то из знакомых?» уже задан
    learn_alias: dict | None = None     # {"kind", "id", "alias"} — запомнить написание имени
    learn_keyword: dict | None = None   # {"category_id", "word"} — запомнить слово для категории

    # --- сериализация для хранилища FSM ---
    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["amounts"] = [a.to_dict() for a in self.amounts]
        d["op_date"] = self.op_date.isoformat() if self.op_date else None
        d["to_amount"] = str(self.to_amount) if self.to_amount is not None else None
        d["exchange_rate"] = str(self.exchange_rate) if self.exchange_rate is not None else None
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TxDraft:
        d = dict(d)
        d["amounts"] = [DraftAmount.from_dict(a) for a in d.get("amounts", [])]
        d["ambiguous"] = [CounterpartyMatch(**m) for m in d.get("ambiguous", [])]
        d["op_date"] = date.fromisoformat(d["op_date"]) if d.get("op_date") else None
        d["to_amount"] = Decimal(d["to_amount"]) if d.get("to_amount") is not None else None
        d["exchange_rate"] = Decimal(d["exchange_rate"]) if d.get("exchange_rate") is not None else None
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})

    def totals(self) -> dict[str, Decimal]:
        out: dict[str, Decimal] = {}
        for a in self.amounts:
            if a.currency:
                out[a.currency] = out.get(a.currency, Decimal("0")) + a.amount
        return out
