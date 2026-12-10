---
name: test
description: Прогнать проверки Nigget Finance — pyflakes, миграции Alembic и pytest на локальном PostgreSQL. Использовать перед коммитом/релизом и когда пользователь говорит «/test», «прогони тесты», «проверь что всё работает».
---

# /test — проверки Nigget Finance

Те же шаги, что в GitHub Actions (`.github/workflows/tests.yml`). Аргумент — необязательный фильтр pytest (`-k objects`, путь к файлу).

1. **PostgreSQL.** `scripts/dev_postgres.sh` — поднимает локальный сервер, если он не работает (после перезапуска облачного контейнера он остановлен), и создаёт базу `nigget_test`.
2. **Статическая проверка.** `python3 -m pyflakes nigget_finance tests` — должно быть пусто.
3. **Миграции** (если менялись `nigget_finance/db/models.py` или `alembic/versions/`):
   ```bash
   psql postgresql://postgres@localhost:5432/postgres -qc "DROP DATABASE IF EXISTS nigget_mig" -c "CREATE DATABASE nigget_mig"
   DATABASE_URL=postgresql+asyncpg://postgres@localhost:5432/nigget_mig sh -c 'alembic upgrade head && alembic check && alembic downgrade base && alembic upgrade head'
   ```
   `alembic check` должен сказать «No new upgrade operations detected». Если нет — не хватает миграции: напиши новую `alembic/versions/00NN_*.py` (с переносом существующих данных, если нужно), не правь старые.
4. **Тесты.** `python3 -m pytest -q $ARGUMENTS` (весь набор ≈30 с). Тесты бота (`tests/test_bot_flow.py`) гоняют настоящий диспетчер aiogram через `Harness` с поддельной сессией Telegram — новый сценарий в боте проверяй именно там.

## Правила
- Отчитывайся честно: сколько прошло/упало, с выводом упавших. Не пропускай, не помечай `skip`/`xfail` и не ослабляй тест, чтобы стало зелёно — чини код или спроси пользователя.
- Новая функция → новый тест (сервис — юнит-тест, кнопки/диалоги — сценарий в `test_bot_flow.py`).
- `tests/test_guards.py` ловит известные классы ошибок (например `expect(..., kind=...)`) — если он упал, это настоящая ошибка, а не помеха.
- Не трассируй скрипты с секретами (`bash -x`) и не печатай переменные окружения.
