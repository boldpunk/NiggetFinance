#!/bin/bash
# Запуск Nigget Finance без Docker (облачная сессия / dev-сервер): локальный PostgreSQL + миграции + бот в фоне.
# Требует переменных BOT_TOKEN и ADMIN_IDS. Лог: /var/tmp/nigget_bot.log
set -e
: "${BOT_TOKEN:?Не задан BOT_TOKEN}"
cd "$(dirname "$0")/.."
python3 -c "import aiogram, asyncpg, apscheduler" 2>/dev/null || pip install --break-system-packages -q -r requirements.txt
if ! pg_isready -h localhost -q; then
  mkdir -p /var/tmp/pg && chown postgres /var/tmp/pg
  [ -d /var/tmp/pg/data ] || su postgres -c "/usr/lib/postgresql/16/bin/initdb -D /var/tmp/pg/data -U postgres --auth=trust -E UTF8 >/dev/null"
  su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D /var/tmp/pg/data -o '-k /var/tmp/pg -p 5432 -c listen_addresses=localhost' -l /var/tmp/pg/log start" >/dev/null
  sleep 2
fi
psql -h localhost -U postgres -tc "select 1 from pg_database where datname='nigget'" | grep -q 1 || psql -h localhost -U postgres -c "create database nigget" >/dev/null
export DATABASE_URL=postgresql+asyncpg://postgres@localhost:5432/nigget
export BACKUP_DIR=/var/tmp/nigget_backups
alembic upgrade head
pkill -f "python3 -m nigget_finance[.]bot[.]main" || true
nohup python3 -m nigget_finance.bot.main > /var/tmp/nigget_bot.log 2>&1 &
sleep 5
tail -5 /var/tmp/nigget_bot.log
