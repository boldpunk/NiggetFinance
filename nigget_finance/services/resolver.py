"""Определение, чего не хватает в черновике, и применение ответов пользователя."""
from __future__ import annotations

from dataclasses import dataclass, field

from .draft import TxDraft
from .parser import GROUP_TO_KIND, KIND_TO_GROUP, Directory

KIND_LABEL = {"employee": "Сотрудник", "assembler": "Сборщик", "partner": "Партнёр"}
KIND_LABEL_GEN = {"employee": "сотрудника", "assembler": "сборщика", "partner": "партнёра"}


@dataclass
class Question:
    key: str  # идентификатор вопроса
    text: str
    options: list[tuple[str, str]] = field(default_factory=list)  # (значение, подпись)
    free_text: bool = False  # можно ответить текстом
    columns: int = 2


def _who_text(d: TxDraft) -> str:
    return (f"Кто или что такое «<b>{d.unknown_name}</b>»? В справочниках его нет."
            if not d.object else f"Кто такой «<b>{d.unknown_name}</b>»? Его нет в справочниках.")


def _object_option(d: TxDraft, label: str = "🏗 Объект") -> list[tuple[str, str]]:
    """«BYD» может оказаться не человеком, а объектом — если объект в операции ещё не указан."""
    return [] if d.object else [("object", label)]


def next_question(d: TxDraft, directory: Directory) -> Question | None:
    """Возвращает первый нерешённый вопрос или None, если черновик готов к подтверждению."""
    if not d.amounts:
        return Question("amount", "Укажите сумму с валютой, например: <code>500$</code> или <code>450 000 сум</code>",
                        free_text=True)

    for i, a in enumerate(d.amounts):
        if a.currency is None:
            from ..money import fmt_number

            return Question(
                f"currency:{i}",
                f"В какой валюте сумма <b>{fmt_number(a.amount)}</b>?",
                [("USD", "USD ($)"), ("UZS", "UZS (сум)")],
            )

    typed = d.unknown_name or (d.counterparty_name if d.counterparty_kind and not d.counterparty_id else None)
    if typed and not d.similar_checked:
        from .parser import similar_people

        cands = similar_people(typed, directory, None if d.unknown_name else d.counterparty_kind)
        if cands:
            opts = [(f"{m.kind}:{m.id}", f"{KIND_LABEL[m.kind]}: {m.name}") for m in cands]
            opts.append(("new", "Нет, это другой человек"))
            return Question("similar", f"«<b>{typed}</b>» — это кто-то из знакомых?", opts, columns=1)

    if d.unknown_name and d.type is None:
        opts = [("employee", "👷 Сотрудник (зарплата)"), ("assembler", "🔧 Сборщик"), ("partner", "🤝 Партнёр"),
                *_object_option(d), ("other", "📦 Прочий расход"), ("income", "➕ Это приход")]
        return Question("who", _who_text(d), opts)

    if d.type is None:
        return Question("type", "Это расход или приход?", [("expense", "➖ Расход"), ("income", "➕ Приход")])

    if d.ambiguous:
        opts = [(f"{m.kind}:{m.id}", f"{KIND_LABEL[m.kind]}: {m.name}") for m in d.ambiguous]
        return Question("ambiguous", "Кого вы имели в виду?", opts, columns=1)

    if d.unknown_name and d.counterparty_id is None and d.counterparty_name is None:
        if d.type == "income":
            opts = [("other_income", "Прочее поступление"), ("partner", "🤝 Партнёр"), ("employee", "👷 Сотрудник"),
                    *_object_option(d, "🏗 Объект (оплата клиента)")]
        else:
            opts = [("employee", "👷 Сотрудник (зарплата)"), ("assembler", "🔧 Сборщик"), ("partner", "🤝 Партнёр"),
                    *_object_option(d), ("other", "📦 Прочий расход")]
        return Question("who", _who_text(d), opts)

    if d.type == "expense" and d.group is None:
        return Question(
            "group",
            f"Расход по объекту «<b>{d.object}</b>». На что?" if d.object else "Выберите категорию расхода:",
            [("salary", "👷 Зарплата"), ("partner", "🤝 Партнёры"), ("assembler", "🔧 Сборщики"), ("other", "📦 Прочие")],
        )

    if d.type == "expense" and d.group in GROUP_TO_KIND and d.counterparty_id is None and not d.counterparty_name:
        kind = GROUP_TO_KIND[d.group]
        people = directory.people(kind)
        opts = [(f"{kind}:{p.id}", p.name) for p in people[:30]]
        return Question(
            "person",
            f"Выберите {KIND_LABEL_GEN[kind]} или напишите имя нового:",
            opts,
            free_text=True,
            columns=2,
        )

    if d.type == "expense" and d.group == "other" and d.category_id is None:
        cats = directory.categories_of("other")
        return Question("category", "Выберите подкатегорию прочих расходов:", [(str(c.id), c.name) for c in cats])

    if d.type == "income" and d.category_id is None:
        cats = directory.categories_of("income")
        return Question("category", "Выберите тип поступления:", [(str(c.id), c.name) for c in cats], columns=1)

    if d.type == "income":
        d.group = "income"

    for i, a in enumerate(d.amounts):
        if a.account_id is None:
            candidates = [acc for acc in directory.accounts if acc.currency == a.currency]
            if d.ask_accounts:
                pass
            elif a.account_hint:
                hinted = [acc for acc in candidates if acc.kind == a.account_hint]
                if len(hinted) == 1:
                    a.account_id = hinted[0].id
                    continue
                if len(hinted) > 1:
                    defaults = [acc for acc in hinted if acc.is_default]
                    if len(defaults) == 1:
                        a.account_id = defaults[0].id
                        continue
                    candidates = hinted
            else:
                defaults = [acc for acc in candidates if acc.is_default]
                if len(defaults) == 1:
                    a.account_id = defaults[0].id
                    continue
            if len(candidates) == 1 and not a.account_hint and not d.ask_accounts:
                a.account_id = candidates[0].id
                continue
            if not candidates:
                return Question(
                    f"account:{i}",
                    f"Нет счетов в валюте {a.currency}. Добавьте счёт в «Настройки → Счета».",
                    [],
                )
            from ..money import fmt_money

            return Question(
                f"account:{i}",
                f"С какого счёта {'получено' if d.type == 'income' else 'оплачено'} {fmt_money(a.amount, a.currency)}?",
                [(str(acc.id), acc.name) for acc in candidates],
                columns=1,
            )
    return None


def apply_answer(d: TxDraft, key: str, value: str, directory: Directory) -> None:
    """Применяет ответ (кнопку или текст) к черновику."""
    if key == "amount":
        from .parser import extract_amounts, extract_bare_amounts

        amounts, rest = extract_amounts(value)
        if not amounts:
            amounts, _ = extract_bare_amounts(rest)
        if not amounts:
            raise ValueError("Не удалось распознать сумму. Пример: 500$ или 450 000 сум")
        d.amounts = amounts
        d.ask_accounts = False
    elif key.startswith("currency:"):
        i = int(key.split(":")[1])
        d.amounts[i].currency = value
    elif key.startswith("account:"):
        i = int(key.split(":")[1])
        d.amounts[i].account_id = int(value)
        if all(a.account_id for a in d.amounts):
            d.ask_accounts = False
    elif key == "type":
        d.type = value
        if value == "income" and d.group in GROUP_TO_KIND and d.counterparty_kind:
            d.group = None
    elif key == "ambiguous":
        kind, pid = value.split(":")
        m = next(x for x in d.ambiguous if x.kind == kind and x.id == int(pid))
        d.counterparty_kind, d.counterparty_id, d.counterparty_name = m.kind, m.id, m.name
        d.ambiguous = []
        if d.type != "income":
            d.group = KIND_TO_GROUP[kind]
    elif key == "similar":
        if value == "new":
            d.similar_checked = True
            return
        kind, pid = value.split(":")
        p = next((x for x in directory.people(kind) if x.id == int(pid)), None)
        typed = d.unknown_name or d.counterparty_name or ""
        d.counterparty_kind, d.counterparty_id = kind, int(pid)
        d.counterparty_name = p.name if p else typed
        d.unknown_name = None
        d.similar_checked = True
        d.learn_alias = {"kind": kind, "id": int(pid), "alias": typed.lower()}
        if d.type is None:
            d.type = "expense"
        if d.type == "expense" and (d.group is None or d.group in GROUP_TO_KIND):
            d.group = KIND_TO_GROUP[kind]
        elif d.type == "income" and d.category_id is None:
            target = "возврат от партнёра" if kind == "partner" else "возврат от сотрудника"
            d.category_id = next((c.id for c in directory.categories_of("income") if c.name.lower() == target), None)
    elif key == "who":
        name = d.unknown_name
        d.unknown_name = None
        if value == "object":
            d.object = name or ""
            d.typed_name = None
            if d.type == "income" and d.category_id is None:
                d.category_id = next((c.id for c in directory.categories_of("income")
                                      if c.name.lower() == "оплата клиента"), None)
            return
        if value == "income":
            d.type = "income"
            d.group = None
            d.note = " ".join(x for x in (name, d.note) if x)
            return
        if d.type is None:
            d.type = "expense"
        if value in ("other", "other_income"):
            d.group = "other" if value == "other" else "income"
            d.note = " ".join(x for x in (name, d.note) if x)
        else:
            d.counterparty_kind = value
            d.counterparty_name = name
            if d.type != "income":
                d.group = KIND_TO_GROUP[value]
            else:
                target = "возврат от партнёра" if value == "partner" else "возврат от сотрудника"
                for c in directory.categories_of("income"):
                    if c.name.lower() == target:
                        d.category_id = c.id
    elif key == "group":
        d.group = value
        if value in GROUP_TO_KIND and d.counterparty_kind and d.counterparty_kind != GROUP_TO_KIND[value]:
            # человек из другого справочника — будет добавлен в выбранный
            d.counterparty_kind = GROUP_TO_KIND[value]
            d.counterparty_id = None
        if value not in GROUP_TO_KIND and value != "other":
            d.category_id = None
    elif key == "person":
        if ":" in value and value.split(":")[0] in KIND_LABEL:
            kind, pid = value.split(":")
            p = next((x for x in directory.people(kind) if x.id == int(pid)), None)
            d.counterparty_kind, d.counterparty_id = kind, int(pid)
            d.counterparty_name = p.name if p else None
            if d.typed_name and p and d.typed_name.lower() != p.name.lower():
                d.learn_alias = {"kind": kind, "id": p.id, "alias": d.typed_name.lower()}
        else:
            name = value.strip()
            kind = GROUP_TO_KIND[d.group or "salary"]
            existing = next((x for x in directory.people(kind) if x.name.lower() == name.lower()), None)
            d.counterparty_kind = kind
            d.counterparty_id = existing.id if existing else None
            d.counterparty_name = existing.name if existing else name[:1].upper() + name[1:]
    elif key == "category":
        d.category_id = int(value)
        c = directory.category(d.category_id)
        if c:
            d.group = c.group
            from .parser import learnable_word

            word = learnable_word(d.note, directory)
            d.learn_keyword = {"category_id": c.id, "word": word} if word else None
