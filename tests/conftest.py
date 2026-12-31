"""Тесты работают с реальным PostgreSQL (переменная TEST_DATABASE_URL)."""
from __future__ import annotations

import os
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from nigget_finance.db.models import Account, Base, Role, User
from nigget_finance.db.seed import seed
from nigget_finance.services.transactions import load_directory

TEST_URL = os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://postgres@localhost:5432/nigget_test")


@pytest_asyncio.fixture(scope="session")
async def engine():
    eng = create_async_engine(TEST_URL)
    try:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
    except OSError as e:  # pragma: no cover
        pytest.skip(f"PostgreSQL недоступен: {e}")
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session(engine):
    async with engine.begin() as conn:
        tables = ", ".join(t.name for t in reversed(Base.metadata.sorted_tables))
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        await seed(s, admin_ids=[1])
        s.add(User(telegram_id=2, role=Role.OPERATOR, full_name="Оператор"))
        s.add(User(telegram_id=3, role=Role.VIEWER, full_name="Наблюдатель"))
        await s.commit()
        yield s


@pytest_asyncio.fixture
async def admin(session):
    return await session.scalar(select(User).where(User.telegram_id == 1))


@pytest_asyncio.fixture
async def operator(session):
    return await session.scalar(select(User).where(User.telegram_id == 2))


@pytest_asyncio.fixture
async def accounts(session) -> dict[str, Account]:
    rows = (await session.scalars(select(Account))).all()
    return {a.name: a for a in rows}


@pytest_asyncio.fixture
async def directory(session):
    return await load_directory(session)


def D(x) -> Decimal:
    return Decimal(str(x))


@pytest.fixture(autouse=True)
def no_real_llm(monkeypatch):
    """В тестах никаких обращений к OpenAI: тест, которому нужна модель, подменяет chat_json сам."""
    from nigget_finance.services import llm

    async def offline(*a, **k):
        raise llm.LLMNotConfigured("нет сети в тестах")

    monkeypatch.setattr(llm, "chat_json", offline)
