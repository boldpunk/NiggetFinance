from __future__ import annotations

from functools import lru_cache
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    bot_token: str = ""
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/nigget"
    # «111, 222» или «111;222» — без JSON
    admin_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)
    tz: str = "Asia/Tashkent"
    backup_dir: str = "backups"
    # Распознавание голосовых (OpenAI). Ключ можно не задавать, если его подставляет прокси окружения.
    openai_api_key: str = ""
    stt_model: str = "gpt-4o-transcribe"
    llm_model: str = "gpt-4.1-mini"  # разбор вопросов и фото чеков

    # Mini App: порт HTTP-сервера и публичный https-адрес (на Railway домен подставляется сам)
    port: int = 8080
    webapp_url: str = ""
    railway_public_domain: str = ""

    @property
    def app_url(self) -> str:
        """Адрес приложения для кнопок Telegram; пусто — кнопок нет (Telegram принимает только https)."""
        url = self.webapp_url or (f"https://{self.railway_public_domain}" if self.railway_public_domain else "")
        return url if url.startswith("https://") else ""

    @field_validator("database_url", mode="after")
    @classmethod
    def _async_driver(cls, v: str) -> str:
        """Хостинги (Railway, Render, Heroku) дают postgres:// или postgresql:// — переводим на asyncpg.
        Параметр sslmode asyncpg не понимает: заменяем на ssl."""
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                v = "postgresql+asyncpg://" + v[len(prefix):]
        return v.replace("sslmode=", "ssl=")

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _split_ids(cls, v):
        if isinstance(v, str):
            return [int(x) for x in v.replace(";", ",").split(",") if x.strip()]
        if isinstance(v, int):
            return [v]
        return v

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.tz)

    @property
    def sync_database_url(self) -> str:
        """URL для pg_dump / psql / alembic offline."""
        return self.database_url.replace("+asyncpg", "").replace("ssl=", "sslmode=")


@lru_cache
def get_settings() -> Settings:
    return Settings()
