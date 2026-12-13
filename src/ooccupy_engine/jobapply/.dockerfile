FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# System deps kept minimal — asyncpg ships wheels for linux/amd64.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src/ ./src/

RUN pip install --upgrade pip && pip install -e ".[jobapply-server]"

# Non-root user.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /app/artifacts && chown -R appuser:appuser /app
USER appuser

EXPOSE 8080
CMD ["uvicorn", "ooccupy_engine.jobapply.service:app", \
     "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]