"""Распознавание финансовых операций из обычного текста.

Принцип: ничего не додумывать. Всё, в чём парсер не уверен, остаётся пустым,
а бот задаёт уточняющий вопрос (см. services/resolver.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from ..money import q, to_decimal
from .draft import CounterpartyMatch, DraftAmount, TxDraft
from .numwords import words_to_numbers

# ----------------------------------------------------------------- справочник


@dataclass
class DirEntry:
    id: int
    name: str
    aliases: list[str] = field(default_factory=list)


@dataclass
class CategoryEntry:
    id: int
    group: str
    name: str
    keywords: list[str] = field(default_factory=list)


@dataclass
class AccountEntry:
    id: int
    name: str
    currency: str
    kind: str
    is_default: bool = False


@dataclass
class Directory:
    employees: list[DirEntry] = field(default_factory=list)
    assemblers: list[DirEntry] = field(default_factory=list)
    partners: list[DirEntry] = field(default_factory=list)
    categories: list[CategoryEntry] = field(default_factory=list)
    accounts: list[AccountEntry] = field(default_factory=list)
    # подотчётные счета: только для отображения, в выбор счёта не попадают
    hidden_accounts: list[AccountEntry] = field(default_factory=list)
    # названия действующих объектов: «2 млн сум BYD» без тире тоже узнаётся как объект
    objects: list[str] = field(default_factory=list)

    def people(self, kind: str) -> list[DirEntry]:
        return {"employee": self.employees, "assembler": self.assemblers, "partner": self.partners}[kind]

    def category(self, cid: int | None) -> CategoryEntry | None:
        return next((c for c in self.categories if c.id == cid), None)

    def account(self, aid: int | None) -> AccountEntry | None:
        return next((a for a in [*self.accounts, *self.hidden_accounts] if a.id == aid), None)

    def categories_of(self, group: str) -> list[CategoryEntry]:
        return [c for c in self.categories if c.group == group]


KIND_TO_GROUP = {"employee": "salary", "assembler": "assembler", "partner": "partner"}
GROUP_TO_KIND = {v: k for k, v in KIND_TO_GROUP.items()}

# ----------------------------------------------------------------- словари

_USD = r"\$|usd|долл(?:ар(?:а|ов|ы)?)?|у\.?\s?е\.?|бакс(?:а|ов)?"
_UZS = r"сум(?:ов|а|ы)?|сўм|so['ʻ’`]?m|uzs|сом|sum"
_CUR = rf"(?:(?P<usd>{_USD})|(?P<uzs>{_UZS}))"
_NUM = r"(?P<num>\d{1,3}(?:[   ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d+)*)"
_MULT = r"(?:\s?(?P<mult>млн|миллион(?:а|ов)?|mln|млрд|тыс(?:\.|яч[аи]?)?|минг|ming)|(?P<multk>[kк])(?![\w]))?"

# число + (множитель) + валюта
MONEY_AFTER = re.compile(rf"(?<![\w.,]){_NUM}{_MULT}\s?{_CUR}(?![\w])", re.IGNORECASE)
# валюта перед числом: $500, USD 500
MONEY_BEFORE = re.compile(
    rf"(?<![\w])(?:(?P<usd>\$|usd)|(?P<uzs>uzs))\s?{_NUM}{_MULT}(?![\w])", re.IGNORECASE
)
# число без валюты
BARE_NUMBER = re.compile(rf"(?<![\w.,№#]){_NUM}{_MULT}(?![\w])", re.IGNORECASE)

MULTIPLIERS = {
    "млн": Decimal(1_000_000),
    "миллион": Decimal(1_000_000),
    "миллиона": Decimal(1_000_000),
    "миллионов": Decimal(1_000_000),
    "mln": Decimal(1_000_000),
    "млрд": Decimal(1_000_000_000),
    "минг": Decimal(1000),
    "ming": Decimal(1000),
    "k": Decimal(1000),
    "к": Decimal(1000),
}

INCOME_WORDS = {
    "приход", "прихода", "поступление", "поступило", "поступили", "получили", "получил", "получила",
    "получено", "кирим", "доход", "пополнение", "пополнил", "пополнила", "пополнили", "внесли", "внесение",
    "вернул", "вернула", "вернули",
    # узбекский: олдим/олдик — получил(и), келди — пришло, тушди — поступило
    "олдим", "олдик", "олинди", "келди", "тушди", "oldim", "oldik", "olindi", "keldi", "tushdi",
}
EXPENSE_WORDS = {
    "расход", "расходы", "чиқим", "чиким", "оплатили", "оплатил", "выдали", "выдал", "выдано", "дали", "дал",
    # узбекский: бердим/бердик — отдал(и), тўладим — оплатил
    "бердим", "бердик", "берилди", "бердй", "тўладим", "туладим", "тўладик", "туладик", "тўланди", "туланди",
    "berdim", "berdik", "berildi", "to'ladim", "toladim", "to'landi", "tolandi",
}
TRANSFER_WORDS = {"перевод", "перевели", "перевел", "перевёл", "обмен", "обменяли", "конвертация", "переброс"}
RETURN_WORDS = {"возврат", "вернул", "вернула", "вернули"}

ACCOUNT_HINTS: dict[str, set[str]] = {
    "card": {
        "карта", "карты", "карте", "карту", "картой", "картадан", "картага", "карт", "card", "пластик", "пластиком",
        "терминал", "click", "клик", "payme", "пейми", "humo", "хумо", "uzcard", "узкард",
    },
    "bank": {"банк", "банка", "банком", "перечисление", "перечислением", "перечислили", "безнал", "безналом",
             "безналичные", "р/с", "счет", "счёт", "счета", "счёта", "хисоб", "hisob"},
    "cash": {"нал", "налом", "наличка", "наличкой", "наличные", "наличными", "нахт", "naqd", "накд", "кэш", "cash"},
}

NOTE_WORDS = {
    "аванс", "аванса", "авансом", "предоплата", "предоплату", "доплата", "доплату", "остаток", "долг", "долга",
    "бонус", "премия", "премию", "часть", "расчет", "расчёт", "полный", "полностью", "окончательный",
    "окончательно", "оплата", "оплату", "штраф", "кредит", "займ", "заем", "заём", "аванс-",
    "тўлов", "тулов", "tolov", "to'lov", "пули", "пулы",
}
STOP_WORDS = {
    "на", "от", "для", "по", "в", "во", "и", "с", "со", "к", "ко", "из", "у", "о", "об", "это", "то", "+", "-",
    "=", "за", "ака", "опа", "брат", "акага", "касса", "кассы", "кассу", "кассе", "в кассу",
}
# «ака», «опа» — уважительные обращения; входят в имя, если стоят после имени
# Встроенные ключевые слова групп (дополняют keywords из справочника категорий)
BUILTIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "salary": ("зарплата", "зарплату", "зп", "ойлик", "ойлиги", "ойлигини", "oylik", "oyligi", "маош", "maosh",
               "иш хаки", "иш ҳақи", "ish haqi",
               # «сотруднику Бобуру» — роль, а не часть имени
               "сотрудник", "сотруднику", "сотрудника", "ходим", "ходимга", "xodim", "xodimga", "ишчи", "ишчига", "ishchi"),
    "assembler": ("сборщик", "сборщику", "сборка", "йиғувчи", "йигувчи", "yig'uvchi", "монтаж", "установка"),
}
HONORIFIC_DATIVE = {"акага": "ака", "опага": "опа", "akaga": "aka", "opaga": "opa", "акамга": "ака", "опамга": "опа"}
NAME_SUFFIXES = {"ака", "aka", "опа", "opa", "акa", "aka'", "брат"}
OBJECT_DROP = {"объект", "обьект", "объекта", "обьекта", "объекте", "obyekt", "обект"}
OBJECT_MARKERS = {"заказ", "заказа", "заказу", "объект", "обьект", "объекта", "обьекта", "№", "#", "дом", "квартира"}

DASH_SPLIT = re.compile(r"\s+[-–—]+\s+|\s*[–—]+\s*")
PARENS = re.compile(r"\(([^)]*)\)")
WORD = re.compile(r"[\w'ʻ’`/№#]+", re.UNICODE)


def norm(s: str) -> str:
    return s.lower().replace("ё", "е").replace("ʻ", "'").replace("’", "'").strip()


@dataclass
class Token:
    text: str
    norm: str
    segment: str  # main / object / paren
    used: bool = False


def _known_object(tokens: list[Token], objects: list[str]) -> tuple[str, int, int] | None:
    """Ищет в словах название действующего объекта целиком: (название, начало, длина)."""
    norms = [t.norm for t in tokens]
    for name in sorted(objects, key=lambda o: -len(o)):
        words = [norm(m.group(0)) for m in WORD.finditer(name)]
        n = len(words)
        if not n:
            continue
        for i in range(len(norms) - n + 1):
            if norms[i:i + n] == words:
                return name, i, n
    return None


def _tokens(text: str, segment: str) -> list[Token]:
    return [Token(m.group(0), norm(m.group(0)), segment) for m in WORD.finditer(text)]


def _phrase_regex(phrase: str, allow_suffix: bool) -> re.Pattern[str]:
    words = [re.escape(w) for w in norm(phrase).split()]
    body = r"\s+".join(words)
    suffix = r"\w{0,3}" if allow_suffix and len(norm(phrase).split()[-1]) >= 3 else ""
    return re.compile(rf"(?<![\w]){body}{suffix}(?![\w])")


def _match_phrase(tokens: list[Token], phrase: str, allow_suffix: bool = False) -> list[tuple[int, int]]:
    """Находит фразу в последовательности токенов. Возвращает список (start, end) индексов токенов."""
    words = norm(phrase).split()
    if not words:
        return []
    n = len(words)
    out = []
    for i in range(len(tokens) - n + 1):
        ok = True
        for j, w in enumerate(words):
            t = tokens[i + j].norm
            if t == w:
                continue
            if allow_suffix and j == n - 1 and len(w) >= 3 and t.startswith(w) and len(t) - len(w) <= 3:
                continue
            ok = False
            break
        if ok:
            out.append((i, i + n))
    return out


def _apply_multiplier(value: Decimal, mult: str | None, multk: str | None) -> Decimal:
    if multk:
        return value * Decimal(1000)
    if not mult:
        return value
    m = norm(mult).rstrip(".")
    if m.startswith("тыс"):
        return value * Decimal(1000)
    return value * MULTIPLIERS.get(m, Decimal(1))


def extract_amounts(text: str) -> tuple[list[DraftAmount], str]:
    """Достаёт суммы с явно указанной валютой. Возвращает суммы и текст без них."""
    found: list[tuple[int, DraftAmount]] = []
    spans: list[tuple[int, int]] = []

    def overlaps(s: int, e: int) -> bool:
        return any(not (e <= a or s >= b) for a, b in spans)

    for rx in (MONEY_AFTER, MONEY_BEFORE):
        for m in rx.finditer(text):
            if overlaps(m.start(), m.end()):
                continue
            value = to_decimal(m.group("num"))
            if value is None or value <= 0:
                continue
            value = _apply_multiplier(value, m.group("mult"), m.group("multk"))
            cur = "USD" if m.group("usd") else "UZS"
            spans.append((m.start(), m.end()))
            found.append((m.start(), DraftAmount(amount=q(value), currency=cur)))
    found.sort(key=lambda x: x[0])
    rest = text
    for s, e in sorted(spans, reverse=True):
        rest = rest[:s] + " " + rest[e:]
    return [a for _, a in found], rest


def extract_bare_amounts(text: str) -> tuple[list[DraftAmount], str]:
    """Числа без валюты (валюту придётся уточнить)."""
    found: list[DraftAmount] = []
    spans = []
    for m in BARE_NUMBER.finditer(text):
        before = text[: m.start()].rstrip().split()
        if before and norm(before[-1]) in OBJECT_MARKERS:
            continue
        value = to_decimal(m.group("num"))
        if value is None or value <= 0:
            continue
        found.append(DraftAmount(amount=q(_apply_multiplier(value, m.group("mult"), m.group("multk"))), currency=None))
        spans.append((m.start(), m.end()))
    rest = text
    for s, e in sorted(spans, reverse=True):
        rest = rest[:s] + " " + rest[e:]
    return found, rest


UZ_DATIVE = re.compile(r"(?<=\w{3})(?:га|ка|қа|ga|ka|qa)$", re.IGNORECASE)
UZ_MARKERS = (EXPENSE_WORDS | INCOME_WORDS) - {"расход", "расходы", "приход", "прихода", "доход", "оплатили", "оплатил",
                                               "выдали", "выдал", "выдано", "дали", "дал", "получили", "получил",
                                               "получила", "получено", "вернул", "вернула", "вернули", "поступление",
                                               "поступило", "поступили", "пополнение", "пополнил", "пополнила",
                                               "пополнили", "внесли", "внесение"}


def _strip_uz_dative(words: list[str]) -> list[str]:
    """«Убайга бердим» → «Убай»: дательный падеж в узбекском (-га/-ка/-қа)."""
    if not words:
        return words
    return [UZ_DATIVE.sub("", words[0])] + words[1:]


def _cap(s: str) -> str:
    return " ".join(w[:1].upper() + w[1:] if i == 0 else w for i, w in enumerate(s.split()))


# ----------------------------------------------------------------- основной разбор


def parse_message(
    text: str,
    directory: Directory,
    *,
    forced_type: str | None = None,
    forced_group: str | None = None,
    forced_category_id: int | None = None,
) -> TxDraft:
    draft = TxDraft(raw_text=text.strip())
    if forced_type:
        draft.type = forced_type
    if forced_group:
        draft.group = forced_group
    if forced_category_id:
        draft.category_id = forced_category_id

    stripped = words_to_numbers(text.strip())
    if stripped.startswith("+") and not forced_type:
        draft.type = "income"
        stripped = stripped[1:]
    elif stripped.startswith("-") and not forced_type:
        draft.type = "expense"
        stripped = stripped[1:]

    # 1. Скобки — подсказки счёта и примечания
    paren_parts = PARENS.findall(stripped)
    body = PARENS.sub(" ", stripped)

    # 2. Суммы с валютой (по всему тексту), затем деление на «основную часть — объект»
    amounts, body = extract_amounts(body)
    parts = DASH_SPLIT.split(body, maxsplit=1)
    main = parts[0]
    obj = parts[1] if len(parts) > 1 else ""
    if not amounts:
        amounts, main = extract_bare_amounts(main)
    draft.amounts = amounts

    tokens = _tokens(main, "main") + _tokens(obj, "object")
    for p in paren_parts:
        tokens += _tokens(p, "paren")

    def mark(span: tuple[int, int]) -> None:
        for k in range(*span):
            tokens[k].used = True

    # 3. Тип операции
    norms = {t.norm for t in tokens}
    is_transfer = bool(norms & TRANSFER_WORDS)
    if is_transfer and not forced_type:
        draft.type = "transfer"
        return draft
    has_return = bool(norms & RETURN_WORDS)
    for t in tokens:
        if t.norm in INCOME_WORDS:
            if t.norm in RETURN_WORDS:
                continue  # «возврат» сам по себе неоднозначен
            if not forced_type and draft.type is None:
                draft.type = "income"
            t.used = True
        elif t.norm in EXPENSE_WORDS:
            if not forced_type and draft.type is None:
                draft.type = "expense"
            t.used = True
    # «возврат от …» — поступление
    for i, t in enumerate(tokens[:-1]):
        if t.norm in RETURN_WORDS and tokens[i + 1].norm == "от" and draft.type is None:
            draft.type = "income"
            t.used = tokens[i + 1].used = True

    # 4. Счёт: сначала точные названия счетов, затем подсказки
    account_id: int | None = None
    hint: str | None = None
    for acc in sorted(directory.accounts, key=lambda a: -len(a.name)):
        spans = _match_phrase(tokens, acc.name)
        if spans:
            account_id = acc.id
            for s in spans:
                mark(s)
            break
    if account_id is None:
        for kind, words in ACCOUNT_HINTS.items():
            for t in tokens:
                if t.norm in words and not t.used:
                    # «счёт» в значении «за счёт» — не подсказка
                    hint = hint or kind
                    t.used = True
    for a in draft.amounts:
        acc = directory.account(account_id)
        if acc and (a.currency is None or a.currency == acc.currency):
            a.account_id = acc.id
            a.currency = a.currency or acc.currency
        else:
            a.account_hint = hint

    # 5. Получатель (сотрудник / сборщик / партнёр)
    matches: list[tuple[tuple[int, int], CounterpartyMatch]] = []
    for kind in ("employee", "assembler", "partner"):
        for e in directory.people(kind):
            for phrase in [e.name, *e.aliases]:
                for span in _match_phrase(tokens, phrase, allow_suffix=True):
                    matches.append((span, CounterpartyMatch(kind, e.id, e.name)))
    # убираем вложенные совпадения: оставляем самые длинные
    matches.sort(key=lambda m: -(m[0][1] - m[0][0]))
    chosen: list[tuple[tuple[int, int], CounterpartyMatch]] = []
    for span, m in matches:
        # одинаковый фрагмент в разных справочниках — неоднозначность, оставляем оба;
        # частичное перекрытие с более длинным совпадением — отбрасываем
        if any(s != span and not (span[1] <= s[0] or span[0] >= s[1]) for s, _ in chosen):
            continue
        chosen.append((span, m))
    unique: dict[tuple[str, int], CounterpartyMatch] = {}
    for span, m in chosen:
        unique[(m.kind, m.id)] = m
        mark(span)

    # 6. Категория по ключевым словам
    cat_hits: list[CategoryEntry] = []
    for c in directory.categories:
        if draft.type == "income" and c.group != "income":
            continue
        if draft.type == "expense" and c.group == "income":
            continue
        for kw in [*c.keywords, *BUILTIN_KEYWORDS.get(c.group, ())]:
            spans = _match_phrase(tokens, kw, allow_suffix=len(norm(kw)) >= 5)
            if spans:
                cat_hits.append(c)
                for s in spans:
                    mark(s)
                break
    # «возврат» без «от» — по контексту
    if has_return and draft.type is None and not unique:
        ret = [c for c in directory.categories if c.group == "other" and norm(c.name) == "возвраты"]
        if ret and not forced_group:
            cat_hits.append(ret[0])
            for t in tokens:
                if t.norm in RETURN_WORDS:
                    t.used = True

    if not forced_group and not forced_category_id:
        groups = {c.group for c in cat_hits}
        if len(cat_hits) == 1:
            c = cat_hits[0]
            draft.group = c.group
            if c.group in ("other", "income"):
                draft.category_id = c.id
        elif len(groups) == 1 and cat_hits:
            draft.group = cat_hits[0].group
        # если групп несколько — не угадываем, оставляем пустым
    if draft.group and draft.group != "income" and draft.type is None:
        draft.type = "expense"
    if draft.group == "income" and draft.type is None:
        draft.type = "income"
    if forced_category_id:
        c = directory.category(forced_category_id)
        if c:
            draft.group = c.group

    # 7. Сопоставление получателя с группой
    cands = list(unique.values())
    if draft.group in GROUP_TO_KIND:
        same = [m for m in cands if m.kind == GROUP_TO_KIND[draft.group]]
        if same:
            cands = same
    if len(cands) == 1:
        m = cands[0]
        draft.counterparty_kind, draft.counterparty_id, draft.counterparty_name = m.kind, m.id, m.name
        if draft.type == "income":
            if draft.category_id is None:
                target = "возврат от партнёра" if m.kind == "partner" else "возврат от сотрудника"
                for c in directory.categories_of("income"):
                    if norm(c.name) == norm(target):
                        draft.category_id = c.id
                        draft.group = "income"
        elif draft.group is None:
            draft.group = KIND_TO_GROUP[m.kind]
            draft.type = draft.type or "expense"
        elif draft.group in GROUP_TO_KIND and GROUP_TO_KIND[draft.group] != m.kind:
            # Явно указана другая категория: человек будет добавлен в нужный справочник
            # (в подтверждении это видно как «новый»).
            draft.counterparty_kind = GROUP_TO_KIND[draft.group]
            draft.counterparty_id = None
    elif len(cands) > 1:
        draft.ambiguous = cands

    # 8. Объект, примечание, неизвестное имя
    obj_words = [t.text for t in tokens if t.segment == "object" and not t.used]
    main_left = [t for t in tokens if t.segment == "main" and not t.used]
    paren_left = [t.text for t in tokens if t.segment == "paren" and not t.used]

    # «заказ 125» без тире → объект
    for i, t in enumerate(main_left):
        if t.norm in OBJECT_MARKERS:
            obj_words = [x.text for x in main_left[i:]] + obj_words
            main_left = main_left[:i]
            break
    # «объект Селхоз» → «Селхоз» (а «заказ 125» оставляем как есть)
    while obj_words and norm(obj_words[0]) in OBJECT_DROP:
        obj_words = obj_words[1:]
    # известный объект без тире: «Расход 2 000 000 сум BYD»
    known = None if obj_words else _known_object(main_left, directory.objects)
    if known:
        name, i, n = known
        obj_words = [name]
        main_left = main_left[:i] + main_left[i + n:]

    note_words: list[str] = []
    name_words: list[str] = []
    for t in main_left:
        if t.norm in NOTE_WORDS:
            note_words.append(t.text)
        elif t.norm in HONORIFIC_DATIVE and name_words:
            name_words.append(HONORIFIC_DATIVE[t.norm])  # «Аброр акага» → «Аброр ака»
        elif t.norm in STOP_WORDS and not (name_words and t.norm in NAME_SUFFIXES):
            continue
        elif re.fullmatch(r"\d+([.,]\d+)?", t.norm):
            note_words.append(t.text)
        else:
            name_words.append(t.text)
    draft.object = " ".join(obj_words).strip(" ,.;:")
    note_parts = [" ".join(note_words)] + [" ".join(paren_left)]

    needs_person = draft.group in GROUP_TO_KIND or (draft.group is None and draft.type != "income")
    if name_words and draft.counterparty_id is None and not draft.ambiguous and needs_person:
        if norms & UZ_MARKERS:
            name_words = _strip_uz_dative(name_words)
        name = _cap(" ".join(name_words))
        if draft.group in GROUP_TO_KIND:
            draft.counterparty_kind = GROUP_TO_KIND[draft.group]
            draft.counterparty_name = name
        else:
            draft.unknown_name = name
        draft.typed_name = name
    elif name_words:
        note_parts.insert(0, " ".join(name_words))

    draft.note = " ".join(p for p in note_parts if p).strip()
    is_object = any(norm(o) == norm(draft.object) for o in directory.objects)
    if draft.group in ("salary",) and draft.object and not draft.note and not known and not is_object:
        draft.note, draft.object = draft.object, ""
    return draft


# ----------------------------------------------------------------- устная речь

SPOKEN_SPLIT = re.compile(
    r"(?:(?<=[.!?;])\s+)"
    r"|(?:,\s*ещ[её]\s+)"  # «…на зарплату, ещё такси 80 000 сум»
    r"|(?:,?\s+(?:ва\s+|va\s+)?(?:яна|yana|и\s+ещ[её]|а\s+ещ[её]|ещ[её]\s+(?=\d)|потом|затем|кейин|keyin"
    r"|после\s+этого|шунингдек|также)\s+)",
    re.IGNORECASE,
)


# связка в начале фразы («Потом 200$ Blum», «Кейин …») — не часть операции
LEADING_LINK = re.compile(
    r"^(?:ва\s+|va\s+)?(?:яна|yana|и\s+ещ[её]|а\s+ещ[её]|ещ[её]|потом|затем|кейин|keyin|после\s+этого|шунингдек|также)"
    r"[\s,]+", re.IGNORECASE)


def split_spoken(text: str) -> list[str]:
    """Голосовое с несколькими операциями → список операций.
    «Охунга 500 доллар бердим, яна Aluframe га 300 доллар» → две строки.
    Части без суммы приклеиваются к соседней операции."""
    text = words_to_numbers(text.strip())
    parts = [LEADING_LINK.sub("", p.strip(" ,.;")) for p in SPOKEN_SPLIT.split(text) if p and p.strip(" ,.;")]
    parts = [p for p in parts if p]
    ops: list[str] = []
    for p in parts:
        if re.search(r"\d", p) or not ops:
            ops.append(p)
        else:
            ops[-1] += " " + p
    if len(ops) > 1 and not re.search(r"\d", ops[0]):  # первая часть без суммы — к следующей
        ops[1] = ops[0] + " " + ops[1]
        ops = ops[1:]
    return ops or [text]


# ----------------------------------------------------------------- похожие имена (обучение)

def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def similar_people(typed: str, directory: Directory, kind: str | None = None) -> list[CounterpartyMatch]:
    """Знакомые люди и партнёры, чьё имя похоже на написанное: «Бобуру», «Бобурга» → «Бобур лабо».
    Похожими считаются слова с общим началом от 4 букв, отличающиеся только окончанием (до 3 букв)."""
    words = [w for w in norm(typed).split() if len(w) >= 3]
    if not words:
        return []
    first = words[0]
    out: list[CounterpartyMatch] = []
    for k in ("employee", "assembler", "partner"):
        if kind and k != kind:
            continue
        for e in directory.people(k):
            variants = [norm(e.name), *(norm(a) for a in e.aliases)]
            if any(v == norm(typed) for v in variants):
                continue
            for v in variants:
                for w in v.split():
                    cp = _common_prefix(first, w)
                    if cp >= 4 and cp >= min(len(first), len(w)) - 3:
                        out.append(CounterpartyMatch(k, e.id, e.name))
                        break
                else:
                    continue
                break
    return out[:6]


MONTHS = {"январь", "января", "февраль", "февраля", "март", "марта", "апрель", "апреля", "май", "мая", "июнь",
          "июня", "июль", "июля", "август", "августа", "сентябрь", "сентября", "октябрь", "октября", "ноябрь",
          "ноября", "декабрь", "декабря", "сегодня", "вчера", "неделя", "неделю", "месяц", "месяца"}
LEARN_SKIP = NOTE_WORDS | STOP_WORDS | INCOME_WORDS | EXPENSE_WORDS | RETURN_WORDS | OBJECT_MARKERS | MONTHS


def learnable_word(text: str, directory: Directory) -> str | None:
    """Первое содержательное слово из текста, которое можно запомнить как ключевое для категории."""
    known = {norm(k) for c in directory.categories for k in c.keywords}
    words = [norm(w) for w in WORD.findall(text or "")]
    if any(w in known for w in words):  # слово уже что-то значит — не учим поверх
        return None
    for raw in WORD.findall(text or ""):
        w = norm(raw)
        if len(w) < 4 or not w.isalpha() or w in LEARN_SKIP or w in known:
            continue
        if any(ws & {w} for ws in ACCOUNT_HINTS.values()):
            continue
        return w
    return None
