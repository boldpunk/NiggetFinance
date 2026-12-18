"""Обращения к языковой модели OpenAI: ответ строго по JSON-схеме (текст и фото).
Модель только разбирает текст/фото в структуру — цифры бот всегда считает сам по базе."""
from __future__ import annotations

import base64
import json

import aiohttp

from ..config import get_settings
from .stt import STTError, STTNotConfigured, _ssl_context

CHAT_URL = "https://api.openai.com/v1/chat/completions"


class LLMError(STTError):
    pass


class LLMNotConfigured(STTNotConfigured, LLMError):
    pass


def image_part(data: bytes, mime: str = "image/jpeg") -> dict:
    return {"type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}", "detail": "high"}}


async def chat_json(system: str, user: str | list, schema: dict, name: str = "answer", timeout: int = 60) -> dict:
    cfg = get_settings()
    key = cfg.openai_api_key or "sk-injected-by-proxy"  # ключ может подставлять прокси окружения
    body = {
        "model": cfg.llm_model,
        "temperature": 0,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}},
    }
    async with aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        async with s.post(CHAT_URL, json=body, headers={"Authorization": f"Bearer {key}"}, ssl=_ssl_context()) as r:
            if r.status in (401, 403):
                raise LLMNotConfigured("Нет доступа к OpenAI: не задан или неверный API-ключ.")
            if r.status == 429:
                text = await r.text()
                if "insufficient_quota" in text:
                    raise LLMError("на балансе OpenAI нет средств — пополните его в разделе Billing.")
                raise LLMError("слишком много запросов к OpenAI, попробуйте через минуту.")
            if r.status != 200:
                raise LLMError(f"OpenAI вернул ошибку {r.status}: {(await r.text())[:300]}")
            data = await r.json()
    try:
        return json.loads(data["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise LLMError("Модель вернула непонятный ответ.") from e


def nullable(t: str = "string") -> dict:
    return {"type": [t, "null"]}
