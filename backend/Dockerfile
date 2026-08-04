FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# The source is copied before the install, not after. `pyproject.toml` declares
# `packages = ["app", "worker"]`, so building the wheel needs those directories to exist —
# copying the manifest alone and installing from it fails outright with
# "package directory 'app' does not exist". That is worth a sentence because the
# alternative arrangement is the more familiar one: copy the manifest, install
# dependencies, then copy the source, so that editing a file does not re-resolve every
# dependency. It cannot work with an explicit package list, and the cache layer it buys
# is not worth a build that does not run.
COPY . .

# The extras are installed rather than left optional. Both are lazily imported, so without
# them the app boots happily, passes its health check, and then fails at the first document
# write or the first run — an error at 4pm on a Friday instead of one at build time. They
# add a few tens of megabytes; the alternative is a deployment that looks healthy and
# is not.
RUN pip install --upgrade pip && pip install ".[s3,ai]"

# Run as a non-root user: this process handles client financial data and, from Phase 2,
# executes AI-directed file handling. It has no reason to be root.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
