"""Числа словами → цифры (русский и узбекский, кириллица и латиница).

«беш юз доллар» → «500 доллар», «етти миллион тўрт юз қирқ беш минг сум» → «7445000 сум»,
«семь миллионов четыреста сорок пять тысяч» → «7445000». Нужен прежде всего для голосовых сообщений.
"""
from __future__ import annotations

import re
from decimal import Decimal

UNITS: dict[str, int] = {}
SCALES: dict[str, int] = {}


def _add(target: dict[str, int], value: int, *words: str) -> None:
    for w in words:
        target[w] = value


# --- русский
_add(UNITS, 0, "ноль")
_add(UNITS, 1, "один", "одна", "одну", "одного")
_add(UNITS, 2, "два", "две", "двух")
_add(UNITS, 3, "три", "трех", "трёх")
_add(UNITS, 4, "четыре", "четырех", "четырёх")
_add(UNITS, 5, "пять", "пяти")
_add(UNITS, 6, "шесть", "шести")
_add(UNITS, 7, "семь", "семи")
_add(UNITS, 8, "восемь", "восьми")
_add(UNITS, 9, "девять", "девяти")
_add(UNITS, 10, "десять", "десяти")
_add(UNITS, 11, "одиннадцать")
_add(UNITS, 12, "двенадцать")
_add(UNITS, 13, "тринадцать")
_add(UNITS, 14, "четырнадцать")
_add(UNITS, 15, "пятнадцать")
_add(UNITS, 16, "шестнадцать")
_add(UNITS, 17, "семнадцать")
_add(UNITS, 18, "восемнадцать")
_add(UNITS, 19, "девятнадцать")
_add(UNITS, 20, "двадцать")
_add(UNITS, 30, "тридцать")
_add(UNITS, 40, "сорок")
_add(UNITS, 50, "пятьдесят")
_add(UNITS, 60, "шестьдесят")
_add(UNITS, 70, "семьдесят")
_add(UNITS, 80, "восемьдесят")
_add(UNITS, 90, "девяносто")
_add(UNITS, 100, "сто")
_add(UNITS, 200, "двести")
_add(UNITS, 300, "триста")
_add(UNITS, 400, "четыреста")
_add(UNITS, 500, "пятьсот")
_add(UNITS, 600, "шестьсот")
_add(UNITS, 700, "семьсот")
_add(UNITS, 800, "восемьсот")
_add(UNITS, 900, "девятьсот")
_add(SCALES, 1000, "тысяча", "тысячи", "тысяч", "тыщ", "тыщи")
_add(SCALES, 1_000_000, "миллион", "миллиона", "миллионов", "млн")
_add(SCALES, 1_000_000_000, "миллиард", "миллиарда", "миллиардов", "млрд")

# --- узбекский (кириллица и латиница, с ў/ғ/қ и без)
_add(UNITS, 1, "бир", "bir")
_add(UNITS, 2, "икки", "ikki")
_add(UNITS, 3, "уч", "uch")
_add(UNITS, 4, "тўрт", "турт", "торт", "to'rt", "tort")
_add(UNITS, 5, "беш", "besh")
_add(UNITS, 6, "олти", "olti")
_add(UNITS, 7, "етти", "yetti", "etti")
_add(UNITS, 8, "саккиз", "sakkiz")
_add(UNITS, 9, "тўққиз", "туккиз", "туққиз", "to'qqiz", "toqqiz")
_add(UNITS, 10, "ўн", "он", "o'n")
_add(UNITS, 20, "йигирма", "yigirma")
_add(UNITS, 30, "ўттиз", "уттиз", "o'ttiz", "ottiz")
_add(UNITS, 40, "қирқ", "кирк", "qirq")
_add(UNITS, 50, "эллик", "ellik")
_add(UNITS, 60, "олтмиш", "oltmish")
_add(UNITS, 70, "етмиш", "yetmish")
_add(UNITS, 80, "саксон", "sakson")
_add(UNITS, 90, "тўқсон", "туксон", "тукқсон", "to'qson", "toqson")
_add(SCALES, 100, "юз", "yuz")
_add(SCALES, 1000, "минг", "ming")
_add(SCALES, 1_000_000, "миллион", "million", "mln")
_add(SCALES, 1_000_000_000, "миллиард", "milliard")

HALF = {"полтора": Decimal("1.5"), "ярим": Decimal("0.5"), "yarim": Decimal("0.5")}

# Слова, которые сами по себе слишком многозначны («он» — местоимение, «бир» — артикль, «уч»…):
# считаем их числом, только если рядом есть другое число или валюта.
WEAK = {"он", "бир", "bir", "уч", "uch", "юз", "yuz", "сто", "три", "два", "одна", "один"}
CURRENCY_HINT = re.compile(r"^(\$|usd|долл\w*|доллар\w*|сум\w*|сўм|so'?m|uzs|sum|бакс\w*)$", re.IGNORECASE)

TOKEN = re.compile(r"\d+(?:[.,]\d+)?|[\w'ʻ’]+|\S", re.UNICODE)


def _norm(w: str) -> str:
    return w.lower().replace("ё", "е").replace("ʻ", "'").replace("’", "'")


def _is_num(tok: str) -> bool:
    n = _norm(tok)
    return n in UNITS or n in SCALES or n in HALF or bool(re.fullmatch(r"\d+(?:[.,]\d+)?", tok))


def _value(tokens: list[str]) -> Decimal:
    total = Decimal(0)
    current = Decimal(0)
    for tok in tokens:
        n = _norm(tok)
        if re.fullmatch(r"\d+(?:[.,]\d+)?", tok):
            current += Decimal(tok.replace(",", "."))
        elif n in HALF:
            current += HALF[n] if n != "полтора" else Decimal("1.5")
        elif n in UNITS:
            current += UNITS[n]
        elif n in SCALES:
            scale = SCALES[n]
            if scale == 100:
                current = (current or Decimal(1)) * 100
            elif total and total < scale:
                total = (total + (current or Decimal(1))) * scale
                current = Decimal(0)
            else:
                total += (current or Decimal(1)) * scale
                current = Decimal(0)
    return total + current


def _fmt(v: Decimal) -> str:
    v = v.normalize()
    s = format(v, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def words_to_numbers(text: str) -> str:
    """Заменяет последовательности числительных (и смешанные «7 миллион 445 минг») на цифры."""
    spans = [(m.start(), m.end(), m.group(0)) for m in TOKEN.finditer(text)]
    out: list[str] = []
    pos = 0
    i = 0
    while i < len(spans):
        j = i
        while j < len(spans) and _is_num(spans[j][2]):
            j += 1
        run = [s[2] for s in spans[i:j]]
        has_word = any(not re.fullmatch(r"\d+(?:[.,]\d+)?", t) for t in run)
        if run and has_word:
            # отрезаем ведущую голую цифру, если сразу за ней не множитель (напр. «заказ 125 беш юз»)
            words_only = [t for t in run if not re.fullmatch(r"\d+(?:[.,]\d+)?", t)]
            weak_alone = len(words_only) == 1 and _norm(words_only[0]) in WEAK and len(run) == 1
            next_tok = spans[j][2] if j < len(spans) else ""
            if weak_alone and not CURRENCY_HINT.match(next_tok):
                out.append(text[pos:spans[j - 1][1]])
                pos = spans[j - 1][1]
                i = j
                continue
            start, end = spans[i][0], spans[j - 1][1]
            out.append(text[pos:start])
            out.append(_fmt(_value(run)))
            pos = end
            i = j
        else:
            i = max(j, i + 1)
    out.append(text[pos:])
    return "".join(out)
