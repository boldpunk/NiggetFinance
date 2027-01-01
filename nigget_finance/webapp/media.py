"""Голос и фото чеков в Mini App. Распознанное только заполняет форму: записывает операцию человек.
Фото, как и в чате, хранятся в Telegram: бот присылает снимок автору, в базе остаётся file_id."""
from __future__ import annotations

import asyncio
import logging

import aiohttp
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile
from aiohttp import web

from ..bot.render import h
from ..db.models import TransactionFile, TxStatus
from ..services import audit, receipts, stt
from ..services.parser import parse_message, split_spoken
from ..services.transactions import load_directory
from ..timeutil import today
from .api import BadRequest, _ctx, _get_tx, _need_write, _prefill
from .keys import BOT

log = logging.getLogger(__name__)
routes = web.RouteTableDef()

MAX_AUDIO = 6 * 1024 * 1024  # две минуты WAV 16 кГц — меньше 4 МБ
MAX_IMAGE = 8 * 1024 * 1024
MAX_FILES = 10
AUDIO = {"audio/wav": "voice.wav", "audio/mp4": "voice.mp4", "audio/webm": "voice.webm", "audio/ogg": "voice.ogg"}


async def _read(request: web.Request, limit: int, too_big: str) -> bytes:
    """Тело запроса с собственным пределом: общий предел сервера рассчитан на JSON."""
    data = bytearray()
    async for chunk in request.content.iter_chunked(64 * 1024):
        data += chunk
        if len(data) > limit:
            raise BadRequest(too_big)
    return bytes(data)


def image_type(data: bytes) -> str | None:
    """Тип по содержимому, а не по словам клиента."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def _image(request: web.Request) -> tuple[bytes, str]:
    data = await _read(request, MAX_IMAGE, "Фото слишком большое. Снимите ещё раз или выберите другое.")
    mime = image_type(data)
    if mime is None:
        raise BadRequest("Это не фото. Подойдёт снимок или картинка JPEG, PNG.")
    return data, mime


@routes.post("/api/voice")
async def post_voice(request: web.Request) -> web.Response:
    """Запись с микрофона → распознанный текст и заполненные формы (по одной на каждую операцию)."""
    session, user = _ctx(request)
    _need_write(user)
    name = AUDIO.get(request.content_type)
    if name is None:
        raise BadRequest("Запись в незнакомом формате. Отправьте голосовое в чат с ботом.")
    audio = await _read(request, MAX_AUDIO, "Запись слишком длинная. Уложитесь в две минуты.")
    if len(audio) < 1000:
        raise BadRequest("Запись пустая. Нажмите «Голосом» и говорите.")
    directory = await load_directory(session)
    await session.commit()  # распознавание идёт секунды: соединение с базой на это время не держим
    try:
        text = await stt.transcribe(audio, name, prompt=stt.build_prompt(directory), content_type=request.content_type)
    except stt.STTNotConfigured:
        raise BadRequest("Распознавание голоса не настроено: нужен ключ OpenAI.") from None
    except stt.STTError as e:
        log.warning("Mini App, голос: %s", e)
        raise BadRequest("Не получилось разобрать запись. Повторите или введите операцию вручную.") from None
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        log.warning("Mini App, голос: %r", e)
        raise BadRequest("Сервис распознавания не отвечает. Попробуйте через минуту.") from None
    forms = [_prefill(parse_message(part, directory), directory) for part in split_spoken(text)[:10]]
    return web.json_response({"text": text, "forms": forms})


@routes.post("/api/receipt")
async def post_receipt(request: web.Request) -> web.Response:
    """Фото чека → сумма, валюта, продавец. form=null — итоговую сумму прочитать не удалось."""
    session, user = _ctx(request)
    _need_write(user)
    image, mime = await _image(request)
    directory = await load_directory(session)
    await session.commit()
    try:
        r = await receipts.read(image, mime)
    except (stt.STTError, aiohttp.ClientError, asyncio.TimeoutError) as e:
        log.warning("Mini App, чек: %r", e)
        r = None
    if r is None:
        return web.json_response({"text": "", "form": None, "date": None})
    text = r.as_text()
    form = _prefill(parse_message(text, directory), directory)
    # разбор уносит слова в категорию и имя; с чека в примечание нужен весь список покупок и продавец
    who = (form["person"] or {}).get("name", "").lower()
    form["note"] = ", ".join(x for x in (r.what, r.vendor) if x and x.lower() != who)
    return web.json_response({"text": text, "form": form,
                              "date": r.day.isoformat() if r.day and r.day < today() else None})


@routes.post(r"/api/tx/{id:\d+}/photo")
async def post_photo(request: web.Request) -> web.Response:
    """Прикладывает фото к операции. Снимок приходит автору в чат — там он и хранится."""
    session, user = _ctx(request)
    _need_write(user)
    tx = await _get_tx(session, request)
    if tx.status != TxStatus.ACTIVE:
        raise BadRequest("Операция отменена, фото к ней не приложить.")
    if len(tx.files) >= MAX_FILES:
        raise BadRequest(f"К операции уже приложено {MAX_FILES} фото.")
    image, mime = await _image(request)
    bot = request.app[BOT]
    if bot is None:
        raise BadRequest("Фото сейчас не сохранить. Отправьте его в чат с ботом.")
    who = tx.counterparty or (tx.category.name if tx.category else "")
    try:
        msg = await bot.send_photo(user.telegram_id, BufferedInputFile(image, f"receipt.{mime[6:]}"),
                                   caption=f"📎 Фото к операции /op_{tx.id}" + (f" · {h(who)}" if who else ""),
                                   disable_notification=True)
    except (TelegramAPIError, asyncio.TimeoutError) as e:
        log.warning("Mini App, фото к операции %s: %r", tx.id, e)
        raise BadRequest("Фото не сохранилось. Попробуйте ещё раз.") from None
    p = msg.photo[-1]
    tx.files.append(TransactionFile(file_id=p.file_id, file_unique_id=p.file_unique_id, kind="photo", author_id=user.id))
    await session.flush()
    await audit.log(session, user.id, "attach_file", "transaction", tx.id, after={"kind": "photo"})
    return web.json_response({"files": len(tx.files)})


@routes.get(r"/api/tx/{id:\d+}/photo/{file:\d+}")
async def get_photo(request: web.Request) -> web.Response:
    """Снимок для показа в приложении. Ссылку Telegram не отдаём: в ней токен бота."""
    session, _ = _ctx(request)
    tx = await _get_tx(session, request)
    f = next((f for f in tx.files if str(f.id) == request.match_info["file"] and f.kind == "photo"), None)
    bot = request.app[BOT]
    if f is None or bot is None:
        raise BadRequest("Фото не найдено.")
    file_id = f.file_id
    await session.commit()
    try:
        buf = await bot.download(file_id)
    except (TelegramAPIError, aiohttp.ClientError, asyncio.TimeoutError) as e:
        log.warning("Mini App, показ фото: %r", e)
        raise BadRequest("Фото не загрузилось. Попробуйте ещё раз.") from None
    data = buf.read()  # type: ignore[union-attr]
    return web.Response(body=data, content_type=image_type(data) or "application/octet-stream")
