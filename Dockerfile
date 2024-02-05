FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY config.py main.py ./
COPY bot ./bot
COPY db ./db
COPY ocr ./ocr
COPY finance ./finance

RUN python -m pip install .

RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data/exports \
    && chown -R appuser:appuser /data /app

USER appuser

ENV DATABASE_PATH=/data/expenses.db \
    EXPORT_DIR=/data/exports \
    HEARTBEAT_PATH=/data/heartbeat.json \
    SCHEDULER_ENABLED=true \
    TZ=UTC

VOLUME ["/data"]

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-m", "bot.health"]

CMD ["python", "main.py"]
