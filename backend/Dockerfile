FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependency layer first so application edits do not invalidate the pip cache.
COPY pyproject.toml ./
RUN pip install --upgrade pip && pip install .

COPY . .

# Run as a non-root user: this process handles client financial data and, from Phase 2,
# executes AI-directed file handling. It has no reason to be root.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
