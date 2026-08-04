# One image: the dashboard built and served by the API process.
#
# This exists so that deploying needs no per-service configuration at all. Railway builds
# whatever is at the repository root, and a monorepo normally means telling each service
# which subdirectory is its own — a setting that is easy to miss and whose absence fails
# with "could not determine how to build the app", which names the folders it found rather
# than the setting that is missing.
#
# It also collapses the split-origin problem. With the dashboard and API on one origin the
# session cookie stays SameSite=Lax, CORS never applies, and there is no build-time API
# URL to keep in step with a domain. See app/spa.py.
#
# backend/Dockerfile still exists and still builds the API on its own, for docker-compose
# and for anyone who wants the two-service deployment.

# --- 1. Build the dashboard -------------------------------------------------
FROM node:20-slim AS dashboard

WORKDIR /build
# Manifests first: dependencies change far less often than source, and this layer is worth
# caching. It works here — unlike in the Python stage — because npm reads only these two.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
# No VITE_API_BASE_URL: the dashboard calls /api on its own origin, which is this image.
RUN npm run build

# --- 2. The API, serving it -------------------------------------------------
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    FRONTEND_DIST_PATH=/app/frontend_dist

WORKDIR /app

# The whole backend before the install: pyproject.toml declares an explicit package list,
# so building the wheel needs those directories present.
COPY backend/ /app/

# Both extras, deliberately. They are lazily imported, so without them the app starts,
# passes its health check, and fails at the first document write or the first run.
RUN pip install --upgrade pip && pip install ".[s3,ai]"

COPY --from=dashboard /build/dist /app/frontend_dist

# Import the application at build time. Creating the SQLAlchemy engine does not open a
# connection, so this needs nothing but the code — and it turns a whole class of packaging
# mistake into a failed build instead of a container that starts, runs its migrations, and
# then dies on the first import. A `.dockerignore` pattern once matched `app/storage/` and
# removed a package from the image; everything looked healthy until deploy.
RUN python -c "import app.main"

# This process handles client financial data and executes AI-directed file handling. It
# has no reason to be root.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
