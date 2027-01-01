"""Сквозной тест диалогов бота: апдейты проходят через диспетчер aiogram, Telegram API подменён."""
from __future__ import annotations

import itertools
import re
from datetime import datetime
from decimal import Decimal
from typing import Any

import pytest
from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.base import BaseSession
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, Update
from aiogram.types import User as TgUser
from sqlalchemy import func, select

from nigget_finance.bot.main import build_dispatcher
from nigget_finance.db import session as db_session
from nigget_finance.db.models import CashDay, Employee, Transaction
from nigget_finance.services import ledger
from nigget_finance.timeutil import today

from .conftest import TEST_URL

_ids = itertools.count(1000)
_DP = None


def dispatcher():
    global _DP
    if _DP is None:
        _DP = build_dispatcher()
    return _DP


class FakeSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self.file_bytes = b"OggS"  # что «скачается» при bot.download

    async def make_request(self, bot, method, timeout=None) -> Any:  # noqa: ANN001
        self.calls.append(method)
        name = type(method).__name__
        if name == "GetFile":
            from aiogram.types import File

            return File(file_id=method.file_id, file_unique_id="u", file_size=4, file_path="voice/file.oga")
        if name in ("SendMessage", "EditMessageText", "SendDocument", "SendPhoto", "SendMediaGroup"):
            return Message(message_id=next(_ids), date=datetime.now(), chat=Chat(id=method.chat_id or 1, type="private"),
                           text=getattr(method, "text", None) or getattr(method, "caption", None)).as_(bot)
        return True

    async def stream_content(self, *a, **k):
        yield self.file_bytes

    async def close(self) -> None:
        pass


class Harness:
    def __init__(self, tg_id: int) -> None:
        self.session = FakeSession()
        self.bot = Bot("42:TEST", session=self.session, default=DefaultBotProperties(parse_mode="HTML"))
        self.dp = dispatcher()
        self.user = TgUser(id=tg_id, is_bot=False, first_name="Тест")
        self.chat = Chat(id=tg_id, type="private")

    def texts(self) -> list[str]:
        return [getattr(c, "text", None) or getattr(c, "caption", None) or "" for c in self.session.calls]

    def last_text(self) -> str:
        return [t for t in self.texts() if t][-1]

    def last_markup(self) -> InlineKeyboardMarkup:
        for c in reversed(self.session.calls):
            m = getattr(c, "reply_markup", None)
            if isinstance(m, InlineKeyboardMarkup):
                return m
        raise AssertionError("нет inline-клавиатуры")

    def button(self, startswith: str) -> str:
        for row in self.last_markup().inline_keyboard:
            for b in row:
                if b.text.startswith(startswith):
                    return b.callback_data  # type: ignore[return-value]
        raise AssertionError(f"кнопка «{startswith}» не найдена: {self.last_markup()}")

    def find(self, data_prefix: str, text_prefix: str = "") -> str:
        """Ищет кнопку во всех отправленных клавиатурах (от последней к первой)."""
        for c in reversed(self.session.calls):
            m = getattr(c, "reply_markup", None)
            if isinstance(m, InlineKeyboardMarkup):
                for row in m.inline_keyboard:
                    for b in row:
                        if (b.callback_data or "").startswith(data_prefix) and b.text.startswith(text_prefix):
                            return b.callback_data  # type: ignore[return-value]
        raise AssertionError(f"кнопка {data_prefix!r} {text_prefix!r} не найдена")

    async def send(self, text: str) -> None:
        msg = Message(message_id=next(_ids), date=datetime.now(), chat=self.chat, from_user=self.user, text=text)
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), message=msg))

    async def reply_to(self, bot_text: str, text: str) -> None:
        """Ответ (свайп) на сообщение бота."""
        bot_user = TgUser(id=42, is_bot=True, first_name="Nigget Finance")
        original = Message(message_id=next(_ids), date=datetime.now(), chat=self.chat, from_user=bot_user, text=bot_text)
        msg = Message(message_id=next(_ids), date=datetime.now(), chat=self.chat, from_user=self.user, text=text,
                      reply_to_message=original)
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), message=msg))

    async def send_document(self, name: str, data: bytes, mime: str = "text/csv") -> None:
        from aiogram.types import Document

        self.session.file_bytes = data
        msg = Message(message_id=next(_ids), date=datetime.now(), chat=self.chat, from_user=self.user,
                      document=Document(file_id=f"doc-{name}", file_unique_id=name, file_name=name, mime_type=mime))
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), message=msg))

    async def send_voice(self) -> None:
        from aiogram.types import Voice

        msg = Message(message_id=next(_ids), date=datetime.now(), chat=self.chat, from_user=self.user,
                      voice=Voice(file_id="v1", file_unique_id="v1u", duration=3))
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), message=msg))

    async def send_photo(self, caption: str | None = None, uid: str = "p1", group: str | None = None) -> None:
        from aiogram.types import PhotoSize

        msg = Message(message_id=next(_ids), date=datetime.now(), chat=self.chat, from_user=self.user,
                      photo=[PhotoSize(file_id=f"small-{uid}", file_unique_id=f"s{uid}", width=90, height=90),
                             PhotoSize(file_id=f"big-{uid}", file_unique_id=uid, width=1280, height=960)],
                      caption=caption, media_group_id=group)
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), message=msg))

    async def press(self, data: str) -> None:
        msg = Message(message_id=next(_ids), date=datetime.now(), chat=self.chat, text="…")
        cb = CallbackQuery(id=str(next(_ids)), from_user=self.user, chat_instance="x", data=data, message=msg)
        await self.dp.feed_update(self.bot, Update(update_id=next(_ids), callback_query=cb))

    async def click(self, startswith: str) -> None:
        await self.press(self.button(startswith))


@pytest.fixture
async def bot_env(session):
    db_session.init_engine(TEST_URL)
    yield
    from nigget_finance.bot import alerts

    alerts._bot = None
    await db_session.get_engine().dispose()


async def test_full_day(bot_env, session, accounts):
    admin = Harness(1)
    await admin.send("/start")
    assert "Здравствуйте" in admin.last_text()

    # открытие кассы с вводом остатков
    await admin.send("🔓 Открыть кассу")
    await admin.click("✍️ Ввести остатки")
    await admin.send("5 000")          # Наличные USD
    await admin.send("30 000 000")     # Наличные UZS
    await admin.click("= Как расчётный")  # карта
    await admin.click("Пропустить")       # банк
    assert "Касса открыта" in admin.last_text()

    # операция с двумя валютами
    await admin.send("300$ + 450 000 сум Aluframe — Селхоз")
    assert "Aluframe" in admin.last_text() and "Селхоз" in admin.last_text()
    await admin.click("✅ Подтвердить")
    assert "Сохранено" in admin.last_text()

    # неизвестный человек и неуказанная валюта → уточнения
    await admin.send("2400000 Бунёд ака")
    assert "В какой валюте" in admin.last_text()
    await admin.click("UZS")
    assert "Кто или что такое" in admin.last_text()
    await admin.click("🔧 Сборщик")
    await admin.click("✏️ Изменить")
    await admin.click("🏗 Объект")
    await admin.send("Чиланзар")
    assert "Чиланзар" in admin.last_text()
    await admin.click("✅ Подтвердить")
    assert "Сохранено" in admin.last_text()

    # зарплата, новый сотрудник запоминается
    await admin.send("500$ Охун — зарплата")
    await admin.click("✅ Подтвердить")
    async with db_session.session_scope() as s:
        assert await s.scalar(select(Employee).where(Employee.name == "Охун")) is not None
    # во второй раз — уже известен, сразу зарплата
    await admin.send("100$ Охуну")
    assert "Сотрудник: <b>Охун</b>" in admin.last_text() and "новый" not in admin.last_text()
    await admin.click("❌ Отмена")

    # повторное нажатие «Подтвердить» не создаёт дубль
    await admin.send("50 000 сум обед")
    ok = admin.button("✅ Подтвердить")
    await admin.press(ok)
    await admin.press(ok)

    # перевод между счетами
    await admin.send("💰 Остаток кассы")
    await admin.click("🔁 Перевод")
    await admin.click("Наличные USD")
    await admin.click("Наличные UZS")
    await admin.send("100")
    await admin.send("12 800")  # курс
    await admin.click("✅ Верно")
    await admin.click("✅ Подтвердить")
    assert "Сохранено" in admin.last_text()

    async with db_session.session_scope() as s:
        txs = (await s.scalars(select(Transaction))).unique().all()
        assert len(txs) == 5  # Aluframe, Бунёд, Охун, обед, перевод
        bal = await ledger.current_balances(s, today())
        usd = accounts["Наличные USD"].id
        uzs = accounts["Наличные UZS"].id
        assert bal[usd] == Decimal("5000") - 300 - 500 - 100
        assert bal[uzs] == Decimal("30000000") - 450000 - 2400000 - 50000 + 1280000

    # отчёты и выгрузки
    await admin.send("📑 Отчёты")
    await admin.press("rep:today")
    assert any("Ежедневный отчёт" in t for t in admin.texts())
    await admin.click("📊 Excel")
    await admin.press(admin.button("📄 PDF"))
    await admin.press(admin.button("🖼 PNG"))
    names = [type(c).__name__ for c in admin.session.calls]
    assert names.count("SendDocument") >= 2 and "SendPhoto" in names

    # аналитика и история
    await admin.send("📈 Аналитика")
    await admin.press("anp:par:month")
    assert "Aluframe" in admin.last_text()
    await admin.send("📜 История операций")
    await admin.press("his:today")
    assert "/op_1" in admin.last_text()
    await admin.send("/find Aluframe")
    assert "Найдено: 1" in admin.last_text()

    # изменение и отмена операции с причиной
    await admin.send("/op_1")
    await admin.click("✏️ Изменить")
    await admin.click("📝 Примечание")
    await admin.send("исправлено")
    await admin.click("✅ Подтвердить")
    assert "изменена" in admin.last_text()
    await admin.send("/op_1")
    await admin.click("❌ Отменить")
    await admin.send("ошибочная запись")
    assert "отменена" in admin.last_text()

    # закрытие дня со сверкой
    await admin.send("🔒 Закрыть день")
    await admin.click("✍️ Ввести фактический")
    await admin.send("4 400")
    await admin.click("= Как расчётный")
    await admin.click("Пропустить")
    await admin.click("Пропустить")
    await admin.click("✅ Закрыть день")
    assert "День закрыт" in "\n".join(admin.texts()[-3:])
    async with db_session.session_scope() as s:
        cd = await s.scalar(select(CashDay).where(CashDay.day == today()))
        assert cd.status == "closed"

    # после закрытия обычная запись запрещена
    await admin.send("10$ Blum")
    assert "закрыт" in admin.last_text() and "/backdate" in admin.last_text()


async def test_viewer_cannot_write(bot_env, session):
    viewer = Harness(3)
    await viewer.send("500$ Охун")
    assert "только для просмотра" in viewer.last_text()
    await viewer.send("💰 Остаток кассы")
    assert "Остаток кассы" in viewer.last_text()


async def test_unknown_user_denied(bot_env, session):
    stranger = Harness(999)
    await stranger.send("/start")
    assert "Доступ запрещён" in stranger.last_text() and "999" in stranger.last_text()


async def test_debt_payment_flow(bot_env, session):
    admin = Harness(1)
    await admin.send("🤝 Партнёры")
    await admin.press("debt:new:0")
    await admin.click("Blum")
    await admin.send("2000$ — Селхоз, фурнитура")
    await admin.click("✅ Подтвердить")
    assert "Начисление #1 создано" in admin.last_text()
    await admin.press("debt:p:6")
    await admin.click("💸 Оплатить")
    assert "Укажите сумму" in admin.last_text()
    await admin.send("1500$")
    assert "Зачёт в долг" in admin.last_text()
    # касса пуста — бот предупреждает об отрицательном остатке и требует явного подтверждения
    assert "станет отрицательным" in admin.last_text()
    await admin.click("⚠️ Подтвердить всё равно")
    await admin.press("debt:list")
    assert "долг <b>500 $</b>" in admin.last_text()


async def test_multiline_message_with_uzbek(bot_env, session, accounts):
    """Сообщение со скриншота пользователя: 4 строки — 4 отдельные операции."""
    admin = Harness(1)
    await admin.send("🔓 Открыть кассу")
    await admin.click("✍️ Ввести остатки")
    await admin.send("1 000")
    await admin.send("10 000 000")
    await admin.click("Пропустить")
    await admin.click("Пропустить")

    before = len(admin.session.calls)
    await admin.send("+100$\n+6000$ (Avaz Pro)\n-800$ Убайга бердим\n-7.445.000 Месан оплата")
    texts = admin.texts()[before:]
    assert any("распознано операций: <b>4</b>" in t for t in texts)
    mid = admin.find("dall:").split(":")[1]
    # 1–2: приходы, спрашиваем тип поступления
    await admin.press(admin.find(f"q:{mid}_0:category", "Пополнение"))
    await admin.press(admin.find(f"q:{mid}_1:category", "Прочие"))
    # 3: расход 800$, «Убайга» → «Убай»
    assert any("Кто или что такое «<b>Убай</b>»" in t for t in texts)
    await admin.press(admin.find(f"q:{mid}_2:who", "👷"))
    # 4: валюта не указана — спрашиваем, а не угадываем
    assert any("В какой валюте сумма <b>7 445 000</b>" in t for t in texts)
    await admin.press(admin.find(f"q:{mid}_3:currency", "UZS"))
    await admin.press(admin.find(f"q:{mid}_3:who", "🤝"))
    await admin.press(f"dall:{mid}")
    assert "Сохранено операций: <b>4</b>" in admin.last_text()

    async with db_session.session_scope() as s:
        txs = (await s.scalars(select(Transaction).order_by(Transaction.id))).unique().all()
        got = [(t.type, t.counterparty, [(i.currency, i.amount) for i in t.items]) for t in txs]
        assert got == [
            ("income", "", [("USD", Decimal("100.00"))]),
            ("income", "", [("USD", Decimal("6000.00"))]),
            ("expense", "Убай", [("USD", Decimal("800.00"))]),
            ("expense", "Месан", [("UZS", Decimal("7445000.00"))]),
        ]
        assert txs[1].note == "Avaz Pro" and txs[3].note == "оплата"
        bal = await ledger.current_balances(s, today())
        assert bal[accounts["Наличные USD"].id] == Decimal("1000") + 100 + 6000 - 800
        assert bal[accounts["Наличные UZS"].id] == Decimal("10000000") - 7445000
    # повторное нажатие не создаёт дублей
    await admin.press(f"dall:{mid}")
    async with db_session.session_scope() as s:
        assert len((await s.scalars(select(Transaction))).unique().all()) == 4


async def test_voice_message(bot_env, session, accounts, monkeypatch):
    from nigget_finance.services import stt

    heard = {}

    async def fake_transcribe(audio, filename="voice.ogg", prompt=""):
        heard["audio"], heard["prompt"] = audio, prompt
        return "Аброр акага беш юз доллар ойлик бердим"

    monkeypatch.setattr(stt, "transcribe", fake_transcribe)
    admin = Harness(1)
    await admin.send_voice()
    assert heard["audio"] == b"OggS" and "цифрами" in heard["prompt"]
    texts = admin.texts()
    assert any("Распознано" in t and "ойлик бердим" in t for t in texts)
    card = admin.last_text()
    assert "Зарплата" in card and "Аброр ака" in card and "500 $" in card
    await admin.click("⚠️ Подтвердить")  # касса пуста — предупреждение о минусе
    async with db_session.session_scope() as s:
        tx = await s.scalar(select(Transaction))
        assert tx.employee.name == "Аброр ака" and tx.items[0].amount == Decimal("500.00")

    # без ключа — понятное сообщение
    async def no_key(*a, **k):
        raise stt.STTNotConfigured("нет ключа")

    monkeypatch.setattr(stt, "transcribe", no_key)
    await admin.send_voice()
    assert "OPENAI_API_KEY" in admin.last_text()


async def test_drafts_survive_restart(bot_env, session):
    """Черновик хранится в PostgreSQL: новый экземпляр хранилища (перезапуск бота) видит его."""
    from aiogram.fsm.storage.base import StorageKey

    from nigget_finance.bot.storage import PostgresStorage

    admin = Harness(1)
    await admin.send("300$ + 450 000 сум Aluframe — Селхоз")
    ok = admin.button("⚠️ Подтвердить")  # касса пуста — с предупреждением о минусе
    key = StorageKey(bot_id=42, chat_id=1, user_id=1)
    fresh = PostgresStorage()  # как после перезапуска: памяти нет, только база
    drafts = (await fresh.get_data(key)).get("drafts") or {}
    did = ok.split(":", 1)[1]
    assert did in drafts and drafts[did]["counterparty_name"] == "Aluframe"
    await fresh.set_state(key, None)
    assert await fresh.get_state(key) is None
    # подтверждение после «перезапуска» сохраняет операцию
    await admin.press(ok)
    assert "Сохранено" in admin.last_text()


async def test_objects_flow(bot_env, session, accounts):
    admin = Harness(1)
    await admin.send("300$ + 450 000 сум Aluframe — Селхоз")
    await admin.click("⚠️ Подтвердить")
    await admin.send("🏗 Объекты")
    assert "Селхоз" in admin.last_text() and "маржа" in admin.last_text()
    oid = admin.find("obj:", "Селхоз").split(":")[1]
    await admin.press(f"obj:{oid}")
    assert "Партнёры" in admin.last_text() and "<pre>" in admin.last_text()
    # договор, клиент и срок
    await admin.press(f"objed:{oid}:contract")
    await admin.send("1000$ + 5 000 000 сум")
    await admin.press(f"objed:{oid}:client")
    await admin.send("Ахмад ака, +998 90 123 45 67")
    await admin.press(f"objed:{oid}:due")
    await admin.send("01.01.2020")
    card = admin.last_text()
    assert "Ахмад ака" in card and "Клиент должен: <b>1 000 $</b>" in card and "срок оплаты прошёл" in card
    # оплата от клиента из карточки — объект подставляется сам
    await admin.press(f"objpay:{oid}")
    await admin.send("400$")
    assert "Оплата клиента" in admin.last_text() and "Объект: Селхоз" in admin.last_text()
    await admin.click("✅ Подтвердить")
    await admin.press(f"obj:{oid}")
    card = admin.last_text()
    assert "Клиент должен: <b>600 $</b>" in card and re.search(r"Маржа +\+100 \$", card)
    await admin.press("objdebts:0")
    assert "Селхоз" in admin.last_text() and "просрочено" in admin.last_text()
    await admin.press("anp:obj:month")
    assert "Объекты за период" in admin.last_text()
    # утреннее напоминание о просроченной оплате
    from nigget_finance.bot import scheduler

    scheduler._bot = admin.bot
    before = len(admin.session.calls)
    await scheduler.remind_client_debts()
    assert any("Пора забрать оплату" in (getattr(c, "text", "") or "") for c in admin.session.calls[before:])


async def test_clients_directory(bot_env, session, accounts):
    """Один клиент — два объекта: карточка клиента суммирует договоры, оплаты и долг."""
    from nigget_finance.db.models import Client, WorkObject

    admin = Harness(1)
    for obj in ("Селхоз", "Юнусабад"):
        await admin.send(f"100$ Aluframe — {obj}")
        await admin.click("⚠️ Подтвердить")
    ids = {o.name: o.id for o in (await session.scalars(select(WorkObject))).all()}
    a, b = ids["Селхоз"], ids["Юнусабад"]
    await admin.press(f"objed:{a}:contract")
    await admin.send("1000$")
    await admin.press(f"objed:{a}:client")
    await admin.send("Ахмад ака, +998 90 123 45 67")
    # второй объект: клиент выбирается из списка, не вводится заново
    await admin.press(f"objed:{b}:contract")
    await admin.send("500$")
    await admin.press(f"objed:{b}:client")
    pick = admin.find(f"objcl:{b}:", "Ахмад ака")
    await admin.press(pick)
    assert "Ахмад ака" in admin.last_text()
    await admin.press(f"objpay:{a}")
    await admin.send("300$")
    await admin.click("✅ Подтвердить")
    cid = await session.scalar(select(Client.id))
    assert await session.scalar(select(func.count()).select_from(Client)) == 1
    await admin.press("cl:list")
    assert "Ахмад ака" in admin.last_text() and "объектов 2" in admin.last_text() and "1 200 $" in admin.last_text()
    await admin.press(f"cl:{cid}")
    card = admin.last_text()
    assert "1 500 $" in card and "+300 $" in card and "1 200 $" in card and "Юнусабад" in card
    # новый телефон — обновляется и в объектах
    await admin.press(f"cled:{cid}:phone")
    await admin.send("+998 99 000 00 00")
    session.expire_all()
    assert (await session.get(WorkObject, a)).client_phone == "+998 99 000 00 00"
    # оператор видит, наблюдатель не может править
    viewer = Harness(3)
    await viewer.press(f"cl:{cid}")
    assert "Ахмад ака" in viewer.last_text()
    await viewer.press(f"cled:{cid}:name")
    assert not any("Новое имя" in t for t in viewer.texts())


async def test_unknown_word_is_object(bot_env, session, accounts):
    """Голосом: «Расход 2 000 000 сум BYD» — BYD можно отметить объектом прямо в вопросе,
    а в следующий раз бот узнаёт его сам."""
    admin = Harness(1)
    await admin.send("Расход 2 000 000 сум BYD")
    assert "Кто или что такое «<b>BYD</b>»" in admin.last_text()
    await admin.click("🏗 Объект")
    assert "Расход по объекту «<b>BYD</b>». На что?" in admin.last_text()
    await admin.click("📦 Прочие")
    await admin.click(admin.last_markup().inline_keyboard[0][0].text)
    assert "Объект: BYD" in admin.last_text()
    await admin.click("⚠️ Подтвердить")
    assert "Сохранено" in admin.last_text()
    await admin.send("Расход 500 000 сум byd")
    assert "Расход по объекту «<b>BYD</b>»" in admin.last_text()


async def test_reports_prev_periods(bot_env, session, accounts):
    admin = Harness(1)
    for code in ("prev_week", "prev_month"):
        await admin.press(f"rep:{code}")
        assert "Прош" in admin.last_text(), admin.last_text()


async def test_retry_on_network_error():
    from aiogram.exceptions import TelegramNetworkError
    from aiogram.methods import GetUpdates, SendMessage

    from nigget_finance.bot.main import RetryOnNetworkError

    calls = []

    async def flaky(bot, method):
        calls.append(method)
        if len(calls) < 2:
            raise TelegramNetworkError(method, "Connection reset by peer")
        return "ok"

    mw = RetryOnNetworkError(delay=0)
    assert await mw(flaky, None, SendMessage(chat_id=1, text="x")) == "ok" and len(calls) == 2
    calls.clear()
    with pytest.raises(TelegramNetworkError):  # GetUpdates повторяет сам dispatcher
        await mw(flaky, None, GetUpdates())


async def test_question_in_plain_words(bot_env, session, accounts, monkeypatch):
    """«Сколько потратили на BYD?» — модель разбирает вопрос (здесь подменена), сумму считает бот."""
    from nigget_finance.services import llm

    seen = {}

    async def fake_llm(system, user, schema, name="answer", timeout=60):
        seen["system"], seen["user"] = system, user
        return {"intent": "expense", "start": "2000-01-01", "end": "2100-01-01", "period_label": "всё время",
                "person": None, "object": "BYD", "client": None, "group": None, "category": None, "search": None,
                "understood": "Расходы по объекту BYD"}

    monkeypatch.setattr(llm, "chat_json", fake_llm)
    admin = Harness(1)
    await admin.send("700$ Aluframe — BYD")
    await admin.click("⚠️ Подтвердить")
    viewer = Harness(3)  # наблюдатель тоже может спрашивать
    await viewer.send("Сколько потратили на BYD?")
    assert "Расходы по объекту BYD" in viewer.last_text() and "−700 $" in viewer.last_text()
    assert "BYD" in seen["system"] and seen["user"] == "Сколько потратили на BYD?"
    # голосом
    from nigget_finance.services import stt

    async def fake_stt(audio, filename="voice.ogg", prompt=""):
        return "BYD га канча харажат кетди?"

    monkeypatch.setattr(stt, "transcribe", fake_stt)
    await admin.send_voice()
    assert "−700 $" in admin.last_text()


async def test_forecast_button(bot_env, session, accounts):
    admin = Harness(1)
    await admin.send("💰 Остаток кассы")
    await admin.press(admin.find("fc:28"))
    assert "Прогноз остатка · 4 нед." in admin.last_text()
    await admin.press("fc:56")
    assert "Прогноз остатка · 8 нед." in admin.last_text()


async def test_quick_undo(bot_env, session, accounts):
    """«↩️ Отменить» сразу после записи — без причины, только автор и только 5 минут."""
    from datetime import timedelta

    from nigget_finance.db.models import Transaction, TxStatus

    admin = Harness(1)
    await admin.send("300$ Blum — Селхоз")
    await admin.click("⚠️ Подтвердить")
    undo = admin.button("↩️ Отменить")
    await admin.press(undo)
    assert "отменена — как будто её и не было" in admin.last_text()
    tx = await session.scalar(select(Transaction).order_by(Transaction.id.desc()))
    assert tx.status == TxStatus.CANCELLED and tx.cancel_reason == "Отменено автором сразу после записи"
    await admin.press(undo)
    assert any("уже отменена" in (getattr(c, "text", "") or "") for c in admin.session.calls)
    # через 5 минут — обычная отмена с причиной
    await admin.send("100$ Blum — Селхоз")
    await admin.click("⚠️ Подтвердить")
    undo = admin.button("↩️ Отменить")
    tx2 = await session.scalar(select(Transaction).where(Transaction.status == TxStatus.ACTIVE))
    tx2.created_at = tx2.created_at - timedelta(minutes=6)
    tx2_id = tx2.id
    await session.commit()
    await admin.press(undo)
    assert "Укажите причину" in admin.last_text()
    await admin.send("ошибся")
    session.expire_all()
    assert (await session.get(Transaction, tx2_id)).cancel_reason == "ошибся"


async def test_payroll(bot_env, session, accounts):
    """Оклад → ведомость: выплачено (включая аванс) и остаток; выплата остатка в одно нажатие."""
    from nigget_finance.db.models import Employee

    e = Employee(name="Аброр ака")
    session.add(e)
    await session.commit()
    eid = e.id
    admin = Harness(1)
    await admin.press(f"pp:employee:{eid}")
    assert "Оклад: не задан" in admin.last_text()
    await admin.press(f"sal:{eid}")
    await admin.send("500$ + 2 000 000 сум")
    assert "Оклад «Аброр ака»: 500 $ + 2 000 000 сум" in admin.last_text()
    await admin.send("200$ Аброр ака аванс")
    await admin.click("⚠️ Подтвердить")
    await admin.press("pay:0")
    text = admin.last_text()
    assert "выдано 200 $ · осталось <b>300 $</b>" in text and "осталось <b>2 000 000 сум</b>" in text
    assert "Осталось выплатить" in text
    # выплата остатка: готовая операция на 300 $
    await admin.press(f"payout:{eid}:USD")
    card = admin.last_text()
    assert "300 $" in card and "Аброр ака" in card
    await admin.click("⚠️ Подтвердить")
    await admin.press("pay:0")
    assert "✅ выплачено" in admin.last_text()
    await admin.press(f"payout:{eid}:USD")
    assert any("уже всё выплачено" in (getattr(c, "text", "") or "") for c in admin.session.calls)
    # прошлый месяц — пусто
    await admin.press("pay:-1")
    assert "Аброр ака</b>: оклад 500 $ · выдано 0 $" in admin.last_text()
    # оператор не меняет оклад
    op = Harness(2)
    await op.press(f"sal:{eid}")
    assert not any("Оклад «" in t for t in op.texts())


async def test_owner_notifications(bot_env, session, accounts):
    """Брат (второй администратор) записывает крупный расход и отменяет операцию — владелец получает уведомления."""
    from nigget_finance.db.models import Role, User as DbUser

    session.add(DbUser(telegram_id=4, role=Role.ADMIN, full_name="Брат"))
    await session.commit()
    brother = Harness(4)
    owner_chat = 1
    await brother.send("1500$ Blum — Селхоз")
    await brother.click("⚠️ Подтвердить")
    sent = [c for c in brother.session.calls if type(c).__name__ == "SendMessage" and c.chat_id == owner_chat]
    assert any("Крупный расход" in c.text and "Брат" in c.text for c in sent)
    # мелкий расход — без уведомления
    await brother.send("50 000 сум обед")
    await brother.click("⚠️ Подтвердить")
    sent2 = [c for c in brother.session.calls if type(c).__name__ == "SendMessage" and c.chat_id == owner_chat]
    assert len(sent2) == len(sent)
    # отмена — уведомление с причиной
    tx_id = await session.scalar(select(Transaction.id).order_by(Transaction.id))
    await brother.press(f"tx:cx:{tx_id}")
    await brother.send("ошибся суммой")
    sent3 = [c for c in brother.session.calls if type(c).__name__ == "SendMessage" and c.chat_id == owner_chat]
    assert any("Операция отменена" in c.text and "ошибся суммой" in c.text for c in sent3)
    # своё действие владелец не получает
    owner = Harness(1)
    await owner.send("2000$ EMAN")
    await owner.click("⚠️ Подтвердить")
    assert not any(type(c).__name__ == "SendMessage" and c.chat_id == owner_chat and "Крупный расход" in (c.text or "")
                   for c in owner.session.calls)
    assert any(type(c).__name__ == "SendMessage" and c.chat_id == 4 and "Крупный расход" in (c.text or "")
               for c in owner.session.calls)  # а брат получает уведомление о расходе владельца
    # недельный PDF администраторам
    from nigget_finance.bot import scheduler

    scheduler._bot = owner.bot
    before = len(owner.session.calls)
    await scheduler.weekly_report()
    docs = [c for c in owner.session.calls[before:] if type(c).__name__ == "SendDocument"]
    assert {c.chat_id for c in docs} == {1, 4} and "Отчёт за неделю" in docs[0].caption


async def test_advance_flow(bot_env, session, accounts):
    """Выдали Охуну 2 млн под отчёт → он отчитался о 1,5 млн расходов → вернул остаток."""
    admin = Harness(1)
    await admin.send("🔓 Открыть кассу")
    await admin.click("✍️ Ввести остатки")
    await admin.send("1 000")
    await admin.send("10 000 000")
    await admin.click("Пропустить")
    await admin.click("Пропустить")
    await admin.send("500$ Охун — зарплата")           # Охун появляется в справочнике
    await admin.click("✅ Подтвердить")
    # выдача текстом
    await admin.send("Охуну 2 000 000 сум под отчёт")
    assert "Выдача под отчёт" in admin.last_text()
    await admin.click("✅ Подтвердить")
    await admin.send("💼 Подотчёт")
    assert "Охун" in admin.last_text() and "2 000 000 сум" in admin.last_text()
    key = admin.find("adv:", "Охун").split(":", 1)[1]
    # отчёт о расходах — две строки, списание с подотчёта
    await admin.press(f"advrep:{key}")
    await admin.send("1 200 000 сум Aluframe — Селхоз\n300 000 сум такси")
    assert any("из подотчёта" in t for t in admin.texts()[-4:])
    await admin.press(admin.find("dall:"))
    assert "Сохранено операций: <b>2</b>" in admin.last_text()
    # возврат остатка
    await admin.press(f"advret:{key}")
    await admin.click("Весь остаток")
    assert "Возврат из подотчёта" in admin.last_text()
    await admin.click("✅ Подтвердить")

    async with db_session.session_scope() as s:
        from nigget_finance.services import advances, analytics

        hl = (await advances.holders(s))[0]
        assert hl.balance == {"UZS": Decimal("0")}
        bal = await ledger.current_balances(s, today())
        assert bal[accounts["Наличные UZS"].id] == Decimal("10000000") - 2000000 + 500000
        # выдача и возврат — не расходы; расходы — только то, о чём отчитался
        assert (await analytics.totals(s, today(), today()))["UZS"] == Decimal("1500000")
    await admin.send("💰 Остаток кассы")
    assert "На руках" not in admin.last_text()  # на руках ничего не осталось — отдельной строки нет
    # выдача кнопкой, в другой валюте — отдельный подотчётный счёт
    await admin.press(f"advgp:{key}")
    await admin.send("100$")
    assert "Выдача под отчёт" in admin.last_text() and "Подотчёт · Охун (USD)" in admin.last_text()
    await admin.click("✅ Подтвердить")
    await admin.send("💰 Остаток кассы")
    assert "На руках: Охун 100 $" in admin.last_text()


async def test_receipt_photos(bot_env, session, accounts):
    from nigget_finance.db.models import TransactionFile

    admin = Harness(1)
    # фото с подписью — операция с прикреплённым фото
    await admin.send_photo("450 000 сум Aluframe — Селхоз", uid="a")
    assert "📎 Прикреплено фото: 1" in admin.last_text()
    await admin.click("⚠️ Подтвердить")
    # альбом: второе фото без подписи — к той же операции (до подтверждения)
    await admin.send_photo("300$ Blum", uid="b", group="g1")
    await admin.send_photo(None, uid="c", group="g1")
    await admin.press(admin.find("dok:"))
    # фото без подписи, потом текст
    await admin.send_photo(None, uid="d")
    assert "Фото получено" in admin.last_text()
    await admin.send("50 000 сум обед")
    assert "📎 Прикреплено фото: 1" in admin.last_text()
    await admin.click("⚠️ Подтвердить")
    async with db_session.session_scope() as s:
        files = (await s.scalars(select(TransactionFile).order_by(TransactionFile.id))).all()
        assert [f.file_id for f in files] == ["big-a", "big-b", "big-c", "big-d"]
        tx_id = files[0].transaction_id
    # открыть фото из карточки и прикрепить ещё одно к сохранённой операции
    await admin.send(f"/op_{tx_id}")
    assert "📎 Фото чеков: 1" in admin.last_text()
    await admin.press(f"tx:files:{tx_id}")
    assert any(type(c).__name__ == "SendPhoto" and c.photo == "big-a" for c in admin.session.calls)
    await admin.press(f"tx:attach:{tx_id}")
    await admin.send_photo(None, uid="e")
    assert "прикреплено к операции" in admin.last_text()
    async with db_session.session_scope() as s:
        assert len((await s.scalars(select(TransactionFile).where(TransactionFile.transaction_id == tx_id))).all()) == 2


async def test_receipt_is_read_from_photo(bot_env, session, accounts, monkeypatch):
    """Фото чека без подписи: бот читает сумму и продавца и готовит операцию с этим фото."""
    from nigget_finance.db.models import TransactionFile
    from nigget_finance.services import llm

    async def fake_vision(system, user, schema, name="answer", timeout=60):
        assert name == "receipt" and user[1]["type"] == "image_url"
        return {"is_receipt": True, "total": "450000.00", "currency": "UZS", "vendor": "Korzinka (ООО)",
                "what": "саморезы и петли", "date": "2020-01-05"}

    monkeypatch.setattr(llm, "chat_json", fake_vision)
    admin = Harness(1)
    admin.session.file_bytes = b"\xff\xd8jpeg"
    await admin.send_photo(None, uid="r1")
    texts = admin.texts()
    assert any("С чека: «<i>450 000 сум саморезы и петли Korzinka ООО</i>»" in t for t in texts)
    assert any("Дата на чеке: 05.01.2020" in t for t in texts)
    card = admin.last_text()
    assert "450 000 сум" in card and "📎 Прикреплено фото: 1" in card
    await admin.click("📦 Прочий расход")
    await admin.click(admin.last_markup().inline_keyboard[0][0].text)
    await admin.click("⚠️ Подтвердить")
    async with db_session.session_scope() as s:
        assert [f.file_id for f in (await s.scalars(select(TransactionFile))).all()] == ["big-r1"]

    # не чек — фото ждёт текст операции, как раньше
    async def not_receipt(*a, **k):
        return {"is_receipt": False, "total": None, "currency": None, "vendor": None, "what": None, "date": None}

    monkeypatch.setattr(llm, "chat_json", not_receipt)
    await admin.send_photo(None, uid="r2")
    assert "Фото получено" in admin.last_text()


async def test_voice_with_two_operations(bot_env, session, accounts, monkeypatch):
    from nigget_finance.services import stt

    async def fake_transcribe(audio, filename="voice.ogg", prompt=""):
        return "Охунга беш юз доллар ойлик бердим, яна Aluframe га уч юз доллар Селхоз учун"

    monkeypatch.setattr(stt, "transcribe", fake_transcribe)
    admin = Harness(1)
    await admin.send_voice()
    assert any("распознано операций: <b>2</b>" in t for t in admin.texts())


async def test_recurring_payments(bot_env, session, accounts):
    from nigget_finance.bot import scheduler
    from nigget_finance.timeutil import today as _today

    admin = Harness(1)
    await admin.send("⚙️ Настройки")
    await admin.press("rec:list:0")
    await admin.press("rec:add:0")
    await admin.send(f"{_today().day}; 5 000 000 сум аренда цеха")
    assert "Добавлено" in "\n".join(admin.texts()[-2:])
    scheduler._bot = admin.bot
    before = len(admin.session.calls)
    await scheduler.remind_recurring()
    sent = [c for c in admin.session.calls[before:] if type(c).__name__ == "SendMessage"]
    assert any("По графику сегодня" in c.text and "аренда цеха" in c.text for c in sent)
    # второй раз в тот же день не напоминает
    before = len(admin.session.calls)
    await scheduler.remind_recurring()
    assert not [c for c in admin.session.calls[before:] if "По графику" in (getattr(c, "text", "") or "")]
    # «Записать» — готовая карточка операции
    await admin.press(admin.find("rec:go:"))
    card = admin.last_text()
    assert "Прочие расходы → Аренда" in card and "5 000 000 сум" in card


async def test_people_add_and_rename(bot_env, session):
    """Баг из прода: «Переименовать» и «Добавить» в справочниках падали молча."""
    from nigget_finance.db.models import Employee

    admin = Harness(1)
    await admin.send("300$ Сотруднику Бобур лабо")
    card = admin.last_text()
    assert "Сотрудник: <b>Бобур лабо</b>" in card and "Сотруднику" not in card.split("Сотрудник:")[1]
    await admin.click("⚠️ Подтвердить")
    async with db_session.session_scope() as s:
        emp = await s.scalar(select(Employee).where(Employee.name == "Бобур лабо"))
    await admin.press(f"pe:employee:{emp.id}:name")
    assert "новое имя" in admin.last_text()
    await admin.send("Бобур")
    assert "Сохранено" in "\n".join(admin.texts()[-2:])
    await admin.press("pa:assembler")
    await admin.send("Алишер")
    assert "Добавлено" in admin.last_text()
    async with db_session.session_scope() as s:
        assert (await s.get(Employee, emp.id)).name == "Бобур"


async def test_errors_are_reported_and_menu_refreshes(bot_env, session, monkeypatch):
    admin = Harness(1)
    await admin.send("/start")
    # старая клавиатура: версия меню в состоянии отличается — бот один раз присылает новую
    from aiogram.fsm.storage.base import StorageKey

    from nigget_finance.bot.storage import PostgresStorage

    await PostgresStorage().set_data(StorageKey(bot_id=42, chat_id=1, user_id=1), {"menu_v": "old"})
    before = len(admin.session.calls)
    await admin.send("💰 Остаток кассы")
    new = [getattr(c, "text", "") or "" for c in admin.session.calls[before:]]
    assert next(c for c in admin.session.calls[before:] if "Меню обновлено" in (getattr(c, "text", "") or "")).reply_markup.is_persistent
    assert "Меню обновлено" in new[0] and "Остаток кассы" in new[-1]  # сначала клавиатура, потом ответ
    before = len(admin.session.calls)
    await admin.send("💰 Остаток кассы")
    assert not any("Меню обновлено" in (getattr(c, "text", "") or "") for c in admin.session.calls[before:])

    # непредвиденная ошибка в кнопке — человек видит сообщение, а не «ничего»
    from nigget_finance.bot.handlers import objects as objects_handlers

    async def boom(*a, **k):
        raise RuntimeError("тест")

    monkeypatch.setattr(objects_handlers.objects, "figures", boom)
    await admin.press("objlist:active")
    from aiogram.methods import AnswerCallbackQuery

    assert any(isinstance(c, AnswerCallbackQuery) and "что-то пошло не так" in (c.text or "").lower()
               for c in admin.session.calls)


async def test_bot_learns_from_corrections(bot_env, session, accounts):
    """Пункт 1: бот спрашивает «Бобуру — это Бобур лабо?», запоминает написание и слово категории."""
    from nigget_finance.db.models import Category, Employee

    admin = Harness(1)
    await admin.send("300$ Бобур лабо — зарплата")
    await admin.click("⚠️ Подтвердить")
    # другое написание — бот спрашивает, а не создаёт нового сотрудника
    await admin.send("100$ Бобурга бердим")
    assert "это кто-то из знакомых" in admin.last_text()
    await admin.click("Сотрудник: Бобур лабо")
    assert "Зарплата" in admin.last_text() and "Бобур лабо" in admin.last_text()
    await admin.click("⚠️ Подтвердить")
    assert "Запомнил: «бобур» — это Бобур лабо" in admin.last_text()  # основа без «-га» — узнаётся в любом падеже
    # в следующий раз — сразу
    await admin.send("50$ Бобурга бердим")
    assert "знакомых" not in admin.last_text() and "Сотрудник: <b>Бобур лабо</b>" in admin.last_text()
    await admin.click("⚠️ Подтвердить")
    async with db_session.session_scope() as s:
        assert len((await s.scalars(select(Employee))).all()) == 1  # дублей нет

    # незнакомое слово → человек выбрал категорию → бот запомнил слово
    await admin.send("80 000 сум канцтовар ручки")
    await admin.click("📦 Прочий расход")
    await admin.click("Хозяйственные")
    await admin.click("⚠️ Подтвердить")
    assert "Запомнил: «канцтовар» — это Хозяйственные расходы" in admin.last_text()
    await admin.send("40 000 сум канцтовар бумага")
    assert "Прочие расходы → Хозяйственные расходы" in admin.last_text()
    async with db_session.session_scope() as s:
        cat = await s.scalar(select(Category).where(Category.name == "Хозяйственные расходы"))
        assert "канцтовар" in cat.keyword_list


async def test_correct_by_reply(bot_env, session, accounts):
    """Пункт 2: ответ на сохранённую операцию исправляет её — после подтверждения."""
    from datetime import timedelta

    admin = Harness(1)
    await admin.send("300$ Aluframe — Селхоз")
    await admin.click("⚠️ Подтвердить")
    saved = admin.last_text()
    tx_id = int(re.search(r"#(\d+)", saved).group(1))
    # сумма
    await admin.reply_to(saved, "350")
    assert "Исправляю операцию" in admin.texts()[-2] and "350 $" in admin.last_text()
    await admin.click("⚠️ Подтвердить")
    # объект и дата
    await admin.reply_to(saved, "это Чиланзар")
    await admin.click("⚠️ Подтвердить")
    await admin.reply_to(saved, "вчера")
    await admin.click("⚠️ Подтвердить")
    async with db_session.session_scope() as s:
        tx = await s.get(Transaction, tx_id)
        assert tx.items[0].amount == Decimal("350.00") and tx.object == "Чиланзар"
        assert tx.op_date == today() - timedelta(days=1) and tx.version == 4
    # непонятное — подсказка, отмена — с причиной
    await admin.reply_to(saved, "ну как-то так")
    assert "Не понял исправление" in admin.last_text()
    await admin.reply_to(saved, "отмена")
    await admin.send("ошибка")
    async with db_session.session_scope() as s:
        assert (await s.get(Transaction, tx_id)).status == "cancelled"
    # ответ на сообщение без номера операции — обычная операция
    await admin.reply_to("Доброе утро!", "50 000 сум обед")
    assert "Обед и питание" in admin.last_text()


async def test_bank_statement_reconciliation(bot_env, session, accounts):
    """Пункт 3: выписка → счёт → «нет в боте» с кнопкой «Записать» (дата и счёт из выписки)."""
    from datetime import timedelta

    admin = Harness(1)
    y = today() - timedelta(days=1)
    await admin.send("450 000 сум Aluframe (карта)")
    await admin.click("⚠️ Подтвердить")
    csv_data = (f"Дата;Описание;Сумма\n{today():%d.%m.%Y};ALUFRAME;-450 000,00\n"
                f"{y:%d.%m.%Y};YANDEX GO 77;-35 000,00\n").encode("utf-8")
    await admin.send_document("vypiska.csv", csv_data)
    assert "Выписка: <b>2</b> операций" in admin.last_text()
    await admin.click("Банковская карта")
    result = admin.last_text()
    assert "Совпало: 1 из 2" in result and "Нет в боте: 1" in result and "YANDEX GO 77" in result
    await admin.click("📝 Записать 1")
    card = admin.last_text()
    assert "35 000 сум" in card and "Банковская карта" in card and f"{y:%d.%m.%Y}" in card
    assert "Транспорт" in card  # «yandex» — ключевое слово транспорта
    await admin.click("⚠️ Подтвердить")
    async with db_session.session_scope() as s:
        tx = await s.scalar(select(Transaction).order_by(Transaction.id.desc()))
        assert tx.op_date == y and tx.items[0].account_id == accounts["Банковская карта"].id
    # повторная сверка — всё сходится
    await admin.send_document("vypiska.csv", csv_data)
    await admin.click("Банковская карта")
    assert "Всё сходится" in admin.last_text()
    # непонятный файл — понятное сообщение
    await admin.send_document("other.csv", "просто текст\nбез таблицы".encode())
    assert "Не нашёл в файле столбцы" in admin.last_text()


# ----------------------------------------------------------- оповещения о сбоях


def _alerts(h: Harness) -> list[str]:
    return [c.text for c in h.session.calls
            if type(c).__name__ == "SendMessage" and "Сбой в боте" in (c.text or "") and c.chat_id == 1]


async def test_handler_error_alerts_owner_once(bot_env, session, accounts, monkeypatch):
    from nigget_finance.bot import alerts
    from nigget_finance.bot.handlers import objects as objects_handlers

    async def boom(*a, **kw):
        raise RuntimeError("тестовый сбой")

    monkeypatch.setattr(objects_handlers.objects, "figures", boom)
    op = Harness(2)  # оператор нажал кнопку — сломалось
    alerts.init(op.bot)
    await op.send("🏗 Объекты")
    assert any("Что-то пошло не так" in t for t in op.texts())
    sent = _alerts(op)
    assert len(sent) == 1
    assert "RuntimeError: тестовый сбой" in sent[0] and "Объекты" in sent[0] and "Где:" in sent[0]
    # повтор той же ошибки — без второго сообщения
    await op.send("🏗 Объекты")
    assert len(_alerts(op)) == 1


async def test_job_error_and_crash_restart(bot_env, session, accounts):
    from nigget_finance.bot import alerts, scheduler

    h = Harness(1)
    alerts.init(h.bot)

    class Ev:
        job_id = "rate"
        exception = ValueError("cbu.uz не ответил")

    scheduler.on_job_error(Ev())  # type: ignore[arg-type]
    for t in list(alerts._tasks):
        await t
    assert any("обновление курса ЦБ" in t and "cbu.uz" in t for t in _alerts(h))

    # штатный запуск и остановка — без оповещения
    await alerts.mark_started()
    await alerts.mark_stopped()
    await alerts.mark_started()
    assert not any("аварийной" in t for t in _alerts(h))
    # процесс убили без mark_stopped — следующий старт сообщает
    await alerts.mark_started()
    assert any("аварийной остановки" in t for t in _alerts(h))


async def test_app_button_and_menu(session, monkeypatch):
    """/app и /start дают кнопку Mini App, когда адрес настроен; кнопка меню ставится при запуске."""
    from nigget_finance.bot.main import set_menu_button
    from nigget_finance.config import get_settings

    db_session.init_engine(TEST_URL)
    t = Harness(1)
    await t.send("/app")
    assert "не подключено" in t.last_text()
    monkeypatch.setattr(get_settings(), "webapp_url", "https://example.org")
    for cmd in ("/app", "/start"):
        await t.send(cmd)
        assert t.last_markup().inline_keyboard[0][0].web_app.url == "https://example.org"
    await set_menu_button(t.bot, "https://example.org")
    assert t.session.calls[-1].menu_button.web_app.url == "https://example.org"
    await set_menu_button(t.bot, "")
    assert t.session.calls[-1].menu_button.type == "default"


async def test_cash_opens_itself(bot_env, session, accounts, monkeypatch):
    """Утром бот сам переносит остатки и шлёт одно сообщение; выключается в настройках."""
    from datetime import datetime, time, timedelta

    from nigget_finance.bot import scheduler
    from nigget_finance.db.models import CashDay, User
    from nigget_finance.services import cash
    from nigget_finance.timeutil import today as _today

    at = {"t": time(9, 0)}
    monkeypatch.setattr(scheduler, "now", lambda: datetime.combine(_today(), at["t"]))
    admin, operator = Harness(1), Harness(2)
    scheduler._bot = admin.bot

    def sent(before):
        return [c for c in admin.session.calls[before:] if type(c).__name__ == "SendMessage"]

    async def day_row():
        return await session.scalar(select(CashDay).where(CashDay.day == _today()))

    # учёт ещё не начат: начальные остатки вводит человек — приходит обычное напоминание
    await scheduler.remind_open()
    assert await day_row() is None
    assert "Откройте кассу" in sent(0)[0].text

    me = await session.scalar(select(User).where(User.telegram_id == 1))
    usd = accounts["Наличные USD"]
    await cash.open_day(session, _today() - timedelta(days=1), me, {usd.id: Decimal("1500")})
    await session.commit()

    # выключено — только напоминание; кнопка в настройках включает обратно
    await admin.send("⚙️ Настройки")
    await admin.press("set:notify")
    assert "бот открывает сам" in admin.last_text()
    await admin.press("set:auto_open")
    assert "вручную" in admin.last_text()
    before = len(admin.session.calls)
    await scheduler.remind_open()
    assert await day_row() is None and "Откройте кассу" in sent(before)[0].text
    await operator.press("set:auto_open")  # не администратор — не меняет
    await admin.press("set:auto_open")
    assert "бот открывает сам" in admin.last_text()

    # ночью после перезапуска не открывает
    at["t"] = time(3, 0)
    assert await scheduler.auto_open_cash() is False
    at["t"] = time(9, 0)
    before = len(admin.session.calls)
    await scheduler.remind_open()
    cd = await day_row()
    assert cd.status == "open" and cd.carried_over and cd.opened_by_id is None
    msgs = sent(before)
    assert sorted(m.chat_id for m in msgs) == [1, 2]
    mine = next(m for m in msgs if m.chat_id == 1)
    assert "остатки перенесены" in mine.text and "1 500 $" in mine.text
    assert mine.reply_markup.inline_keyboard[0][0].callback_data == "corr:start"
    assert next(m for m in msgs if m.chat_id == 2).reply_markup is None  # исправляет только администратор

    # повтор через час молчит
    before = len(admin.session.calls)
    await scheduler.remind_open(repeat=True)
    assert not sent(before)
