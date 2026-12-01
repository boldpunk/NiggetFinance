"""Резервная копия создаётся и восстанавливается во временную базу (нужны pg_dump/pg_restore/psql)."""
import shutil

import pytest

from nigget_finance.services import backup

from .conftest import TEST_URL


@pytest.mark.skipif(not shutil.which("pg_dump"), reason="нет pg_dump")
async def test_backup_and_verify(session, admin, directory, tmp_path, monkeypatch):
    from nigget_finance.config import get_settings
    from nigget_finance.services.parser import parse_message
    from nigget_finance.services.resolver import next_question
    from nigget_finance.services.transactions import save_draft

    d = parse_message("300$ + 450 000 сум Aluframe — Селхоз", directory)
    next_question(d, directory)
    await save_draft(session, d, admin)
    await session.commit()

    settings = get_settings()
    monkeypatch.setattr(settings, "database_url", TEST_URL)
    monkeypatch.setattr(settings, "backup_dir", str(tmp_path))
    path = await backup.make_backup()
    assert path.exists() and path.stat().st_size > 0
    result = await backup.verify_backup(path)
    assert result.ok, (result.restored, result.live)
    assert result.restored["transactions"] == 1 and result.restored["transaction_items"] == 2
    assert "Копия проверена" in result.summary()
