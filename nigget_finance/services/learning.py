"""Обучение на исправлениях: бот запоминает написания имён и слова для категорий,
которые человек уточнил вручную, и в следующий раз не спрашивает."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import Category, User
from . import audit
from .draft import TxDraft
from .parser import norm
from .transactions import PERSON_MODEL


async def apply(session: AsyncSession, d: TxDraft, user: User) -> list[str]:
    """Сохраняет выученное из черновика. Возвращает список «что запомнил» для сообщения."""
    learned: list[str] = []
    if d.learn_alias:
        a = d.learn_alias
        model = PERSON_MODEL.get(a["kind"])
        person = await session.get(model, a["id"]) if model else None
        alias = norm(a.get("alias") or "")
        if person is not None and alias and alias != norm(person.name) and alias not in person.alias_list:
            before = person.aliases
            person.aliases = ",".join([*person.alias_list, alias])
            await audit.log(session, user.id, "learn_alias", a["kind"], person.id, before={"aliases": before},
                            after={"aliases": person.aliases})
            learned.append(f"«{alias}» — это {person.name}")
    if d.learn_keyword:
        k = d.learn_keyword
        cat = await session.get(Category, k["category_id"])
        word = norm(k.get("word") or "")
        taken = {norm(x) for c in (await session.scalars(select(Category))).all() for x in c.keyword_list}
        if cat is not None and word and word not in taken:
            before = cat.keywords
            cat.keywords = ",".join([*cat.keyword_list, word])
            await audit.log(session, user.id, "learn_keyword", "category", cat.id, before={"keywords": before},
                            after={"keywords": cat.keywords})
            learned.append(f"«{word}» — это {cat.name}")
    if learned:
        await session.flush()
    return learned
