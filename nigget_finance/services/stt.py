"""Распознавание голосовых сообщений (OpenAI Speech-to-Text)."""
from __future__ import annotations

import os
import ssl

import aiohttp

from ..config import get_settings
from .parser import Directory


class STTError(Exception):
    pass


class STTNotConfigured(STTError):
    pass


OPENAI_URL = "https://api.openai.com/v1/audio/transcriptions"


def build_prompt(directory: Directory | None) -> str:
    """Подсказка для модели: контекст, формат сумм и имена из справочников (улучшает точность)."""
    names: list[str] = []
    if directory is not None:
        for group in (directory.employees, directory.assemblers, directory.partners):
            names += [e.name for e in group]
    names_part = ", ".join(names[:80])
    return (
        "Финансовые записи компании на узбекском и русском языке, часто вперемешку. "
        "Суммы записывай цифрами: 500$, 7 445 000 сум, 1 200 долларов. "
        "Примеры: «Аброр акага 500$ ойлик бердим», «12 000 000 сум мягкий аванс Селхоз», "
        "«доставкага 250 000 сум бердим», «пополнение кассы 5 000 000 сум»."
        + (f" Имена и партнёры: {names_part}." if names_part else "")
    )


def _ssl_context() -> ssl.SSLContext | bool:
    cafile = os.environ.get("SSL_CERT_FILE")
    if cafile and os.path.exists(cafile):
        return ssl.create_default_context(cafile=cafile)
    return True


async def transcribe(audio: bytes, filename: str = "voice.ogg", prompt: str = "",
                     content_type: str = "audio/ogg") -> str:
    cfg = get_settings()
    # Ключ может подставлять прокси окружения (секрет не хранится в коде) — тогда здесь заглушка.
    key = cfg.openai_api_key or "sk-injected-by-proxy"
    form = aiohttp.FormData()
    form.add_field("file", audio, filename=filename, content_type=content_type)
    form.add_field("model", cfg.stt_model)
    form.add_field("response_format", "json")
    if prompt:
        form.add_field("prompt", prompt[:1500])
    timeout = aiohttp.ClientTimeout(total=90)
    async with aiohttp.ClientSession(trust_env=True, timeout=timeout) as s:
        async with s.post(OPENAI_URL, data=form, headers={"Authorization": f"Bearer {key}"}, ssl=_ssl_context()) as r:
            if r.status in (401, 403):
                raise STTNotConfigured("Нет доступа к OpenAI: не задан или неверный API-ключ.")
            if r.status == 429:
                body = await r.text()
                if "insufficient_quota" in body:
                    raise STTError("на балансе OpenAI нет средств — пополните его в разделе Billing.")
                raise STTError("слишком много запросов к OpenAI, попробуйте через минуту.")
            if r.status != 200:
                raise STTError(f"OpenAI вернул ошибку {r.status}: {(await r.text())[:300]}")
            data = await r.json()
    text = (data.get("text") or "").strip()
    if not text:
        raise STTError("Речь не распознана.")
    return text
