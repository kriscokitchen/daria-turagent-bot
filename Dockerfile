FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN pip install --no-cache-dir \
        "aiogram>=3.33.0,<4.0.0" \
        "aiosqlite>=0.20.0,<1.0.0" \
        "python-dotenv>=1.0.1,<2.0.0" \
    && useradd --create-home --shell /bin/bash appuser

COPY bot ./bot
COPY config ./config

RUN mkdir -p /app/data \
    && chown -R appuser:appuser /app

USER appuser

CMD ["python", "-m", "bot.main"]
