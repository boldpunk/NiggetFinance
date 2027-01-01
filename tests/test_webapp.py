"""Mini App: вход по подписи Telegram, права ролей, запись операций через API."""
from __future__ import annotations

import io
import itertools
import json
import time
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import func, select

from nigget_finance.config import get_settings
from nigget_finance.db import session as db_session
from nigget_finance.db.models import AuditLog, Employee, Partner, Transaction, User, WorkObject
from nigget_finance.services import cash, debts, ledger
from nigget_finance.services.parser import parse_message
from nigget_finance.services.transactions import load_directory
from nigget_finance.timeutil import today
from nigget_finance.webapp import auth
from nigget_finance.webapp.server import build_app

from .conftest import TEST_URL

TOKEN = "42:TEST"
_keys = itertools.count(1)


def init_data(uid: int, token: str = TOKEN, at: float | None = None, **extra: str) -> str:
    fields = {"auth_date": str(int(at or time.time())), "query_id": "q",
              "user": json.dumps({"id": uid, "first_name": "Тест"}, ensure_ascii=False), **extra}
    return urlencode(fields | {"hash": auth.sign(fields, token)})


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[str, int, str]] = []
        self.stored: dict[str, bytes] = {}

    async def send_message(self, chat_id, text, **_):
        self.sent.append(("message", chat_id, text))

    async def send_document(self, chat_id, document, caption="", **_):
        self.sent.append(("document", chat_id, caption))

    async def send_photo(self, chat_id, photo, caption="", **_):
        self.sent.append(("photo", chat_id, caption))
        if isinstance(photo, str):
            return None
        fid = f"file{len(self.stored)}"
        self.stored[fid] = photo.data
        return SimpleNamespace(photo=[SimpleNamespace(file_id="small", file_unique_id="s"),
                                      SimpleNamespace(file_id=fid, file_unique_id="u" + fid)])

    async def download(self, file_id):
        return io.BytesIO(self.stored[file_id])


@pytest_asyncio.fixture
async def web(session, monkeypatch):
    monkeypatch.setattr(get_settings(), "bot_token", TOKEN)
    db_session.init_engine(TEST_URL)
    bot = FakeBot()
    app = build_app(bot)  # type: ignore[arg-type]
    client = TestClient(TestServer(app))
    await client.start_server()

    async def call(path: str, body: dict | None = None, uid: int = 1, status: int = 200) -> dict:
        r = await client.request("POST" if body is not None else "GET", "/api/" + path, json=body,
                                 headers={"Authorization": "tma " + init_data(uid)})
        data = await r.json()
        assert r.status == status, data
        return data

    async def settle() -> None:
        """Дождаться фоновых сообщений в Telegram."""
        from nigget_finance.webapp.keys import TASKS

        for t in list(app[TASKS]):
            await t

    async def upload(path: str, data: bytes, mime: str, uid: int = 1, status: int = 200) -> dict:
        r = await client.post("/api/" + path, data=data,
                              headers={"Authorization": "tma " + init_data(uid), "Content-Type": mime})
        out = await r.json()
        assert r.status == status, out
        return out

    yield SimpleNamespace(client=client, call=call, bot=bot, settle=settle, upload=upload)
    await client.close()
    await db_session.get_engine().dispose()


@pytest_asyncio.fixture
async def form(session, accounts):
    """Заготовка формы расхода: 500 $ новому сотруднику из кассы."""
    usd = next(a for a in accounts.values() if a.currency == "USD" and a.is_default)

    def make(**patch) -> dict:
        return {"key": next(_keys), "type": "expense", "date": today().isoformat(), "object": "", "note": "",
                "items": [{"amount": "500", "currency": "USD", "account_id": usd.id}],
                "person": {"kind": "employee", "name": "Охун"}, "category_id": None, "confirm": True} | patch

    return make


async def count(session) -> int:
    return await session.scalar(select(func.count(Transaction.id)))


# ----------------------------------------------------------------- вход


def test_signature():
    now = time.time()
    assert auth.telegram_id(init_data(7), TOKEN) == 7
    assert auth.telegram_id(init_data(7, signature="abc"), TOKEN) == 7  # новые клиенты добавляют signature
    good = init_data(7)
    for bad in ("", "hash=1", good.replace("%22id%22%3A+7", "%22id%22%3A+8"), good + "&user=%7B%22id%22%3A8%7D",
                init_data(7, token="42:OTHER"), init_data(7, at=now - auth.MAX_AGE - 5), init_data(7, at=now + 3600),
                good.replace("hash=", "hash=%D1%8F")):
        with pytest.raises(auth.AuthError):
            auth.telegram_id(bad, TOKEN)
    with pytest.raises(auth.AuthError):
        auth.telegram_id(init_data(7, token=""), "")  # без токена бота вход закрыт


async def test_access(web, session):
    r = await web.client.get("/api/start")
    assert r.status == 401 and "чата с ботом" in (await r.json())["error"]
    assert "999" in (await web.call("start", uid=999, status=403))["error"]
    viewer = await session.scalar(select(User).where(User.telegram_id == 3))
    assert (await web.call("start", uid=3))["me"]["write"] is False
    viewer.is_active = False
    await session.commit()
    await web.call("start", uid=3, status=403)  # выключили — доступ пропал сразу


async def test_page_and_health(web):
    r = await web.client.get("/")
    assert r.status == 200 and "frame-ancestors https://web.telegram.org" in r.headers["Content-Security-Policy"]
    for f in ("app.js", "core.js", "form.js", "screens.js", "app.css", "fonts/GolosText-Regular.woff2"):
        assert (await web.client.get("/static/" + f)).status == 200, f
    assert (await web.client.get("/static/../server.py")).status == 404
    assert await (await web.client.get("/health")).json() == {"status": "ok"}
    assert (await web.call("nothing", status=404))["error"]


async def test_viewer_cannot_write(web, session, form):
    for path, body in (("tx", form()), ("day/open", {}), ("day/close", {}), ("parse", {"text": "500$ Охун"}), ("tx/1/cancel", {})):
        assert "просмотра" in (await web.call(path, body, uid=3, status=400))["error"], path
    assert await count(session) == 0


# ----------------------------------------------------------------- запись


async def test_create_is_idempotent_and_audited(web, session, form):
    body = form(object="BYD")
    first = await web.call("tx", body)
    assert first["created"] is True
    again = await web.call("tx", body)  # ответ потерялся, телефон отправил форму ещё раз
    assert again == {"id": first["id"], "created": False}
    assert await count(session) == 1
    tx = await web.call(f"tx/{first['id']}")
    assert (tx["who"], tx["object"], tx["items"][0]["amount"], tx["undo"]) == ("Охун", "BYD", "500.00", True)
    assert [x["action"] for x in tx["history"]] == ["Записал"]
    assert await session.scalar(select(func.count(Employee.id)).where(Employee.name == "Охун")) == 1
    assert (await web.call("home"))["balances"][0]["total"] == "-500.00"


async def test_warnings_save_nothing(web, session, form):
    r = await web.call("tx", form(confirm=False))
    assert len(r["warnings"]) == 1 and "в минус" in r["warnings"][0]
    assert await count(session) == 0
    await web.call("tx", form())
    r = await web.call("tx", form(person={"kind": "employee", "name": "Охун", "id": (await session.scalar(select(Employee.id).where(Employee.name == "Охун")))}, confirm=False))
    assert any("Похожая операция" in w for w in r["warnings"])


async def test_bad_input(web, session, form, accounts):
    uzs = next(a for a in accounts.values() if a.currency == "UZS")
    usd = form()["items"][0]

    def items(**p):
        return {"items": [usd | p]}

    start = await web.call("start")
    income = next(c["id"] for c in start["categories"] if c["group"] == "income")
    bad = [items(amount="0"), items(amount="-5"), items(amount="1e9"), items(amount=500), items(amount="5.555"), items(amount="NaN"),
           items(currency="EUR"), items(account_id=uzs.id), items(account_id=None), items(account_id=9999), items(account_id=2**40),
           {"items": []}, {"items": "x"}, {"type": "transfer"}, {"person": None}, {"person": {"kind": "admin", "name": "x"}},
           {"person": {"kind": "employee", "id": 9999}}, {"person": {"kind": "employee", "name": " "}}, {"category_id": income},
           {"date": (today() + timedelta(days=1)).isoformat()}, {"date": "вчера"}, {"key": None}, {"key": -4}]
    for patch in bad:
        r = await web.call("tx", form(**patch), status=400)
        assert r["error"], patch
    r = await web.client.post("/api/tx", data="[]", headers={"Authorization": "tma " + init_data(1)})
    assert r.status == 400
    assert await count(session) == 0
    assert await session.scalar(select(func.count(Employee.id)).where(Employee.name == "Охун")) == 0  # откат вместе с операцией


async def test_edit_checks_version_and_rights(web, session, form):
    tx_id = (await web.call("tx", form()))["id"]
    emp = (await web.call(f"tx/{tx_id}"))["person"]
    edit = form(id=tx_id, version=1, person=emp, object="Селхоз")
    edit["items"][0]["amount"] = "350.50"
    assert "только свои" in (await web.call("tx", edit, uid=2, status=400))["error"]
    await web.call("tx", edit)
    tx = await web.call(f"tx/{tx_id}")
    assert (tx["version"], tx["items"][0]["amount"], tx["object"]) == (2, "350.50", "Селхоз")
    assert "кто-то другой" in (await web.call("tx", edit, status=400))["error"]  # форма открыта по старой версии


async def test_cancel(web, session, form):
    tx_id = (await web.call("tx", form(), uid=2))["id"]
    assert (await web.call(f"tx/{tx_id}"))["undo"] is False  # чужая операция: администратору нужна причина
    assert "причину" in (await web.call(f"tx/{tx_id}/cancel", {}, status=400))["error"]
    await web.call(f"tx/{tx_id}/cancel", {}, uid=2)  # автор сразу после записи
    await web.settle()
    assert "Операция отменена" in web.bot.sent[-1][2] and web.bot.sent[-1][1] == 1  # владелец узнаёт и о быстрой отмене
    second = (await web.call("tx", form(), uid=2))["id"]
    await web.call(f"tx/{second}/cancel", {"reason": "ошибка"})
    assert (await web.call(f"tx/{second}"))["history"][-1]["reason"] == "ошибка"
    assert await count(session) == 2  # операции не удаляются
    assert await session.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "cancel")) == 2
    assert (await web.call("home"))["last"] == []


async def test_owner_is_notified_about_others(web, form):
    big = form()
    big["items"][0]["amount"] = "1500"
    await web.call("tx", big, uid=2)
    await web.call("tx", form() | {"items": big["items"], "person": {"kind": "assembler", "name": "Шерзод"}}, uid=1)
    await web.settle()
    assert [(k, c) for k, c, _ in web.bot.sent] == [("message", 1)]
    assert "Крупный расход" in web.bot.sent[0][2]


async def test_partner_debt(web, session, admin, form, accounts):
    p = Partner(name="Партнёр Тест")
    session.add(p)
    await session.flush()
    acc = await debts.create_accrual(session, p.id, Decimal(1400), "USD", today(), admin, "BYD")
    await session.commit()
    assert (await web.call(f"partner/{p.id}/debts"))["items"][0]["left"] == "1400.00"
    person = {"kind": "partner", "id": p.id, "name": p.name}
    uzs = next(a for a in accounts.values() if a.currency == "UZS" and a.is_default)
    r = await web.call("tx", form(person=person, accrual_id=acc.id, items=[{"amount": "100000", "currency": "UZS", "account_id": uzs.id}]), status=400)
    assert "другой валюте" in r["error"]
    await web.call("tx", form(person=person, accrual_id=acc.id))
    assert (await web.call(f"partner/{p.id}/debts"))["items"][0]["left"] == "900.00"
    assert (await web.call("debts"))["partners"][0]["left"] == "900.00"


# ----------------------------------------------------------------- день, разбор строки, отчёты


async def test_day(web, session, admin, accounts, form):
    assert (await web.call("home"))["day"] == {"date": today().isoformat(), "status": "none", "first": True}
    assert "первый день" in (await web.call("day/open", {}, status=400))["error"]
    usd = next(a for a in accounts.values() if a.currency == "USD" and a.is_default)
    await cash.open_day(session, today() - timedelta(days=1), admin, {usd.id: Decimal(1000)})
    await session.commit()
    await web.call("day/open", {}, uid=2)
    assert "уже открыта" in (await web.call("day/open", {}, status=400))["error"]
    await web.call("day/close", {"actual": {str(usd.id): "990"}}, uid=2)
    await web.settle()
    assert "День закрыт" in web.bot.sent[0][2]
    summary = await ledger.period_summary(session, today(), today())
    assert summary["USD"].accounts[0].discrepancy == Decimal(-10)
    assert "закрыт" in (await web.call("tx", form(), status=400))["error"]
    assert "Счёт не найден" in (await web.call("day/close", {"actual": {"9999": "1"}}, status=400))["error"]


async def test_backdating_into_closed_day_warns(web, session, admin, form):
    y = today() - timedelta(days=1)
    await cash.open_day(session, y, admin, None)
    await cash.close_day(session, y, admin)
    await session.commit()
    r = await web.call("tx", form(date=y.isoformat(), confirm=False))
    assert any("закрыт" in w for w in r["warnings"])
    tx_id = (await web.call("tx", form(date=y.isoformat())))["id"]
    assert (await session.get(Transaction, tx_id)).is_backdated


async def test_parse_line(web, session, admin):
    session.add_all([Employee(name="Охун"), WorkObject(name="BYD")])
    await session.commit()
    r = await web.call("parse", {"text": "500$ Охун — BYD"})
    assert (r["type"], r["person"]["name"], r["object"], r["note"]) == ("expense", "Охун", "BYD", "")
    assert r["items"][0]["amount"] == "500.00" and r["items"][0]["account_id"]
    r = await web.call("parse", {"text": "7000000 Неизвестный"})
    assert r["items"][0]["currency"] is None and r["person"] is None and r["unknown"]  # не угадывает
    assert "сумму" in (await web.call("parse", {"text": "привет"}, status=400))["error"]
    assert await count(session) == 0


async def test_known_object_after_dash_in_salary(session, directory):
    session.add_all([Employee(name="Охун"), WorkObject(name="BYD")])
    await session.commit()
    d = parse_message("500$ Охун — byd", await load_directory(session))
    assert (d.group, d.object.lower(), d.note) == ("salary", "byd", "")
    d = parse_message("500$ Охун — аванс за май", await load_directory(session))
    assert d.object == ""  # обычный хвост у зарплаты остаётся примечанием


async def test_reports_and_lists(web, session, form):
    start = await web.call("start")
    income = next(c["id"] for c in start["categories"] if c["group"] == "income")
    await web.call("tx", form(object="BYD"))
    inc = form(type="income", person=None, category_id=income, object="BYD")
    inc["items"][0]["amount"] = "2000"
    await web.call("tx", inc)
    rep = await web.call("report?period=month")
    usd = rep["summary"][0]
    assert (usd["income"], usd["expense"], usd["closing"]) == ("2000.00", "500.00", "1500.00")
    assert sum(Decimal(b["USD"]) for b in rep["bars"]) == 500
    for p in ("year", "quarter", "prev_month", "today", f"custom&from=2024-01-01&to={today()}"):
        await web.call("report?period=" + p)
    for q in ("period=nope", "period=custom&from=x&to=y", "period=custom&from=1990-01-01&to=2026-01-01"):
        await web.call("report?" + q, status=400)
    obj = (await web.call("objects"))["items"][0]
    assert obj["money"]["USD"]["margin"] == "1500.00"
    assert len((await web.call(f"objects/{obj['id']}"))["tx"]) == 2
    assert len((await web.call("tx?period=month&type=expense"))["items"]) == 1
    assert len((await web.call("tx?q=BYD"))["items"]) == 2
    for path in ("payroll?month=now", "payroll?month=prev", "debts", "forecast"):
        await web.call(path, uid=3)
    await web.call("report/send?format=xlsx&period=month", {}, uid=3)
    await web.settle()
    assert [(k, c) for k, c, _ in web.bot.sent if k == "document"] == [("document", 3)]


async def test_open_app_button(monkeypatch):
    from nigget_finance.bot.ui import app_kb

    cfg = get_settings()
    assert app_kb() is None
    monkeypatch.setattr(cfg, "railway_public_domain", "bot.up.railway.app")
    assert app_kb(to="tx/5").inline_keyboard[0][0].web_app.url == "https://bot.up.railway.app/?to=tx/5"
    monkeypatch.setattr(cfg, "webapp_url", "http://localhost")  # Telegram принимает только https
    assert cfg.app_url == ""


# ----------------------------------------------------------------- голос, чеки, переводы

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 2000


async def test_voice_fills_form(web, session, monkeypatch):
    """Голос заполняет форму и ничего не записывает; несколько операций — несколько форм."""
    from nigget_finance.services import stt

    session.add(Employee(name="Аброр ака"))
    await session.commit()
    heard = {"text": "Аброр акага 500$ ойлик бердим"}
    got = {}

    async def fake(audio, filename="", prompt="", content_type=""):
        got.update(size=len(audio), name=filename, type=content_type, prompt=prompt)
        if isinstance(heard["text"], Exception):
            raise heard["text"]
        return heard["text"]

    monkeypatch.setattr(stt, "transcribe", fake)
    wav = b"RIFF" + b"0" * 100_000  # больше общего предела для JSON
    r = await web.upload("voice", wav, "audio/wav")
    assert got["size"] == len(wav) and got["name"] == "voice.wav" and "Аброр ака" in got["prompt"]
    assert r["text"] == heard["text"] and len(r["forms"]) == 1
    f = r["forms"][0]
    assert f["person"]["name"] == "Аброр ака" and Decimal(f["items"][0]["amount"]) == 500 and f["items"][0]["currency"] == "USD"
    assert await count(session) == 0

    heard["text"] = "Охунга 500 доллар бердим, яна Aluframe га 300 доллар"
    r = await web.upload("voice", wav, "audio/webm;codecs=opus")
    assert got["type"] == "audio/webm" and [Decimal(f["items"][0]["amount"]) for f in r["forms"]] == [500, 300]

    heard["text"] = stt.STTError("внутренние подробности")
    err = (await web.upload("voice", wav, "audio/mp4", status=400))["error"]
    assert "вручную" in err and "подробности" not in err
    heard["text"] = stt.STTNotConfigured("x")
    assert "не настроено" in (await web.upload("voice", wav, "audio/mp4", status=400))["error"]
    assert "формате" in (await web.upload("voice", wav, "text/plain", status=400))["error"]
    assert "пустая" in (await web.upload("voice", b"1", "audio/wav", status=400))["error"]
    assert "длинная" in (await web.upload("voice", b"0" * (6 * 1024 * 1024 + 1), "audio/wav", status=400))["error"]
    assert "просмотра" in (await web.upload("voice", wav, "audio/wav", uid=3, status=400))["error"]


async def test_receipt_and_photos(web, session, form, monkeypatch):
    """Чек заполняет форму; фото уходит автору в чат, а в приложении открывается через сервер."""
    from nigget_finance.services import receipts

    result = {"r": receipts.Receipt(Decimal(450000), "UZS", "Korzinka", "продукты", today() - timedelta(days=2))}

    async def fake(image, mime="image/jpeg"):
        assert mime == "image/jpeg"
        return result["r"]

    monkeypatch.setattr(receipts, "read", fake)
    r = await web.upload("receipt", JPEG, "image/jpeg")
    item = r["form"]["items"][0]
    assert Decimal(item["amount"]) == 450000 and item["currency"] == "UZS"
    assert r["form"]["note"] == "продукты, Korzinka"
    assert r["date"] == (today() - timedelta(days=2)).isoformat()
    result["r"] = None
    assert (await web.upload("receipt", JPEG, "image/jpeg"))["form"] is None
    assert "не фото" in (await web.upload("receipt", b"<html>", "image/jpeg", status=400))["error"]
    assert await count(session) == 0

    tx = (await web.call("tx", form()))["id"]
    assert (await web.upload(f"tx/{tx}/photo", JPEG, "image/jpeg"))["files"] == 1
    kind, chat, caption = web.bot.sent[-1]
    assert (kind, chat) == ("photo", 1) and f"/op_{tx}" in caption
    card = await web.call(f"tx/{tx}")
    assert card["files"] == 1 and card["history"][-1]["action"] == "Приложил фото"
    resp = await web.client.get(f"/api/tx/{tx}/photo/{card['photos'][0]}", headers={"Authorization": "tma " + init_data(3)})
    assert resp.status == 200 and resp.content_type == "image/jpeg" and await resp.read() == JPEG
    assert (await web.client.get(f"/api/tx/{tx}/photo/{card['photos'][0]}")).status == 401  # без подписи фото не отдаём
    await web.call(f"tx/{tx}/photo/999", status=400)
    # чужая операция по этому номеру фото не открывается
    other = (await web.call("tx", form(person={"kind": "employee", "name": "Жасур"})))["id"]
    await web.call(f"tx/{other}/photo/{card['photos'][0]}", status=400)
    assert "просмотра" in (await web.upload(f"tx/{tx}/photo", JPEG, "image/jpeg", uid=3, status=400))["error"]
    await web.call(f"tx/{tx}/cancel", {"reason": "тест"})
    assert "отменена" in (await web.upload(f"tx/{tx}/photo", JPEG, "image/jpeg", status=400))["error"]


async def test_exchange(web, session, accounts, admin):
    """Обмен валюты: остатки в обеих валютах сходятся, опечатка в курсе не проходит молча."""
    usd, uzs = (next(a for a in accounts.values() if a.currency == c and a.is_default) for c in ("USD", "UZS"))
    usd_id, uzs_id = usd.id, uzs.id
    await cash.open_day(session, today(), admin, {usd_id: Decimal(1000), uzs_id: Decimal(0)})
    from nigget_finance.db.models import ExchangeRate

    session.add(ExchangeRate(rate=Decimal("12800"), effective_date=today()))
    await session.commit()
    start = await web.call("start")
    assert Decimal(start["rate"]) == 12800
    assert Decimal(next(a for a in start["accounts"] if a["id"] == usd_id)["balance"]) == 1000

    def body(**patch):
        return {"key": next(_keys), "type": "transfer", "date": today().isoformat(), "from_id": usd_id, "to_id": uzs_id,
                "amount": "500", "to_amount": "6400000", "rate": "12800", "note": ""} | patch

    async def balances():
        return {a["id"]: Decimal(a["balance"]) for a in (await web.call("start"))["accounts"]}

    w = (await web.call("tx", body(rate="1280")))["warnings"]
    assert len(w) == 2 and "640 000" in w[0].replace("\u00a0", " ") and "отличается от текущего" in w[1]
    assert any("минус" in x for x in (await web.call("tx", body(amount="2000", to_amount="25600000")))["warnings"])
    assert await count(session) == 0
    tx = (await web.call("tx", body()))["id"]
    b = await balances()
    assert b[usd_id] == 500 and b[uzs_id] == 6_400_000
    home = await web.call("home")  # обмен — не доход и не расход
    assert all(Decimal(x["income"]) == 0 and Decimal(x["expense"]) == 0 for x in home["balances"])

    # правка: получили меньше, чем по курсу, но в пределах процента
    card = await web.call(f"tx/{tx}")
    await web.call("tx", body(id=tx, version=card["version"], to_amount="6380000", note="обменник"))
    assert (await balances())[uzs_id] == 6_380_000
    card = await web.call(f"tx/{tx}")
    assert card["note"] == "обменник" and card["can_edit"]
    # обратно: сумы в доллары
    await web.call("tx", body(from_id=uzs_id, to_id=usd_id, amount="1280000", to_amount="100"))
    b = await balances()
    assert b[usd_id] == 600 and b[uzs_id] == 5_100_000

    for bad, text in ((dict(to_id=usd_id), "разных"), (dict(rate="0"), "курс"), (dict(to_amount=None), "сумму"),
                      (dict(to_id=9999), "Счёт"), (dict(amount="0"), "больше нуля"), (dict(rate="99999999"), "курс")):
        assert text in (await web.call("tx", body(**bad), status=400))["error"], bad
    assert "нельзя превратить" in (await web.call("tx", body(id=tx, version=card["version"], type="expense"), status=400))["error"]
    assert "просмотра" in (await web.call("tx", body(), uid=3, status=400))["error"]
    assert await count(session) == 2
