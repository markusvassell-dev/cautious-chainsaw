FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependency layer first so application edits do not invalidate the pip cache.
COPY pyproject.toml ./
# The extras are installed here rather than left optional. Both are lazily imported, so
# without them the app boots happily and then fails at the first document write or the
# first run — an error at 4pm on a Friday instead of one at build time. They add a few
# tens of megabytes; the alternative is a deployment that looks healthy and is not.
RUN pip install --upgrade pip && pip install ".[s3,ai]"

COPY . .

# Run as a non-root user: this process handles client financial data and, from Phase 2,
# executes AI-directed file handling. It has no reason to be root.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
