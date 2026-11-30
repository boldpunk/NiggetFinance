FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Tashkent

# postgresql-client — для резервного копирования (pg_dump / pg_restore), шрифты — для PDF/PNG с кириллицей
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client fonts-dejavu-core tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["sh", "-c", "alembic upgrade head && python -m nigget_finance.bot.main"]
