"""Проверка входа в Mini App. Telegram подписывает initData токеном бота: подпись подтверждает,
что запрос пришёл из Telegram и от этого человека. Доступ и роль берутся из базы на каждый запрос."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

MAX_AGE = 24 * 3600  # приложение, открытое дольше суток, просит открыть себя заново
CLOCK_SKEW = 300


class AuthError(Exception):
    """Подпись неверна или устарела; текст показывается пользователю."""


def sign(fields: dict[str, str], bot_token: str) -> str:
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    return hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()


def telegram_id(init_data: str, bot_token: str, at: float | None = None) -> int:
    """Telegram ID человека из подписанной строки initData."""
    if not init_data or not bot_token:
        raise AuthError("Откройте приложение из чата с ботом.")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise AuthError("Откройте приложение из чата с ботом.") from None
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise AuthError("Откройте приложение из чата с ботом.")
    given = fields.pop("hash", "")
    if not hmac.compare_digest(sign(fields, bot_token).encode(), given.encode()):
        raise AuthError("Откройте приложение из чата с ботом.")
    try:
        age = (time.time() if at is None else at) - int(fields["auth_date"])
        uid = int(json.loads(fields["user"])["id"])
    except (KeyError, ValueError, TypeError):
        raise AuthError("Откройте приложение из чата с ботом.") from None
    if age > MAX_AGE or age < -CLOCK_SKEW:
        raise AuthError("Приложение открыто слишком давно. Закройте его и откройте снова.")
    return uid
