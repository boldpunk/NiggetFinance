"""Резервное копирование и восстановление базы (pg_dump / pg_restore)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from ..config import get_settings
from ..timeutil import now


class BackupError(Exception):
    pass


def _pg_url() -> str:
    return get_settings().sync_database_url


def backup_dir() -> Path:
    p = Path(get_settings().backup_dir)
    p.mkdir(parents=True, exist_ok=True)
    return p


async def _run(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise BackupError(err.decode(errors="replace")[-1500:] or f"{args[0]} завершился с кодом {proc.returncode}")
    return out.decode(errors="replace")


async def make_backup(keep: int = 30, tag: str = "") -> Path:
    path = backup_dir() / f"nigget_{now():%Y%m%d_%H%M%S}{('_' + tag) if tag else ''}.dump"
    await _run("pg_dump", "--format=custom", "--no-owner", "--no-privileges", f"--file={path}", _pg_url())
    # храним последние `keep` копий
    files = sorted(backup_dir().glob("nigget_*.dump"))
    for old in files[:-keep]:
        old.unlink(missing_ok=True)
    return path


async def restore_backup(path: Path) -> None:
    """Восстановление: перед восстановлением автоматически делается страховочная копия текущей базы."""
    if not path.exists() or path.stat().st_size == 0:
        raise BackupError("Файл резервной копии пуст или не найден.")
    await _run("pg_restore", "--list", str(path))  # проверка формата
    await make_backup(tag="before_restore")
    await _run("pg_restore", "--clean", "--if-exists", "--no-owner", "--no-privileges", "--single-transaction",
               f"--dbname={_pg_url()}", str(path))


# Таблицы, по которым сверяется восстановленная копия
CHECK_TABLES = ("users", "transactions", "transaction_items", "daily_balances", "cash_days", "partner_accruals",
                "employees", "partners", "assemblers", "accounts", "audit_logs")


@dataclass
class VerifyResult:
    restored: dict[str, int] = field(default_factory=dict)
    live: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(self.restored.get(t) == self.live.get(t) for t in CHECK_TABLES)

    def summary(self) -> str:
        r = self.restored
        text = (f"операций {r.get('transactions', 0)}, пользователей {r.get('users', 0)}, "
                f"записей журнала {r.get('audit_logs', 0)}")
        if self.ok:
            return "✅ Копия проверена: восстановлена во временную базу, данные совпадают (" + text + ")."
        diff = ", ".join(f"{t}: {self.restored.get(t)} ≠ {self.live.get(t)}" for t in CHECK_TABLES
                         if self.restored.get(t) != self.live.get(t))
        return f"⚠️ Копия восстанавливается, но число записей отличается от живой базы ({diff}). " \
               "Если в этот момент вносились операции — это нормально, проверьте следующую копию."


def _with_db(url: str, db: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + db))


async def _counts(url: str) -> dict[str, int]:
    sql = " union all ".join(f"select '{t}', count(*) from {t}" for t in CHECK_TABLES)
    out = await _run("psql", url, "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1", "-c", sql)
    return {t: int(n) for t, n in (line.split("\t") for line in out.strip().splitlines())}


async def verify_backup(path: Path) -> VerifyResult:
    """Восстанавливает копию во временную базу, сверяет число записей с живой базой и удаляет временную.
    Живые данные не затрагиваются."""
    if not path.exists() or path.stat().st_size == 0:
        raise BackupError("Файл резервной копии пуст или не найден.")
    url = _pg_url()
    tmp = f"nigget_verify_{now():%Y%m%d%H%M%S}"
    await _run("psql", url, "-v", "ON_ERROR_STOP=1", "-c", f'CREATE DATABASE "{tmp}"')
    try:
        tmp_url = _with_db(url, tmp)
        await _run("pg_restore", "--no-owner", "--no-privileges", "--exit-on-error", f"--dbname={tmp_url}", str(path))
        restored = await _counts(tmp_url)
    finally:
        await _run("psql", url, "-v", "ON_ERROR_STOP=1", "-c", f'DROP DATABASE IF EXISTS "{tmp}" WITH (FORCE)')
    return VerifyResult(restored=restored, live=await _counts(url))


def list_backups() -> list[Path]:
    return sorted(backup_dir().glob("nigget_*.dump"), reverse=True)
