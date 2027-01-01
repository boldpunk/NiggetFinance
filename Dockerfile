FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Tashkent

# postgresql-client 18 из репозитория PostgreSQL — для резервных копий (pg_dump/pg_restore) любой версии сервера до 18;
# шрифты — для PDF/PNG с кириллицей
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg fonts-dejavu-core tzdata \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc https://www.postgresql.org/media/keys/ACCC4CF8.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-18 \
    && apt-get purge -y curl gnupg && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Mini App и /health
EXPOSE 8080

# exec обязателен: иначе сигнал остановки при обновлении получает sh, а бот обрывается и считает это аварией
CMD ["sh", "-c", "alembic upgrade head && exec python -m nigget_finance.bot.main"]
