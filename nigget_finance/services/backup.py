"""Резервное копирование и восстановление базы (pg_dump / pg_restore)."""
from __future__ import annotations

import asyncio
from pathlib import Path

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


async def _run(*args: str) -> None:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise BackupError(err.decode(errors="replace")[-1500:] or f"{args[0]} завершился с кодом {proc.returncode}")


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


def list_backups() -> list[Path]:
    return sorted(backup_dir().glob("nigget_*.dump"), reverse=True)
