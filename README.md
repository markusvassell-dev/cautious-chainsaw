# Client Bookkeeping Automation

Automates corporate bookkeeping review, completion, journal-entry preparation, and document
return through [Karbon](https://karbonhq.com). Public by URL, private by login.

The app monitors Karbon Work items, detects client document uploads, compares current-year
documents against prior-year source files, uses AI to complete detailed bookkeeping and
prepare journal entries, generates an Excel package, validates it, and — when no blocking
errors exist and the configured review mode allows it — uploads the completed package back
to the same Karbon Work item's Documents tab.

> **Build status: Phase 0 + Phase 1.** The capability probe and the deployable skeleton
> (auth, RBAC, audit log, worker, dashboard shell) are implemented. The AI bookkeeping
> engine, Excel generation, and document processing are Phase 2+ and are not built yet.
> See [`docs/roadmap.md`](docs/roadmap.md).

## Why Phase 0 exists

The whole design depends on what the Karbon API can actually do. Three of the spec's
assumptions were unverified at design time — whether Karbon fires a webhook when a document
is uploaded, whether the API can send an email to a client, and whether it can create
internal team tasks. `scripts/karbon_probe.py` answers all three against your real tenant
before that uncertainty gets baked into the architecture. Run it first.

## Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2 |
| Worker | Celery + Redis |
| Database | PostgreSQL |
| Frontend | React 18, TypeScript, Vite, Material UI |
| AI | Claude API (`claude-opus-5`) via the official `anthropic` SDK |
| Hosting | Railway (API, worker, frontend, PostgreSQL, Redis) |

## Quick start

```bash
cp .env.example .env          # then fill in SECRET_KEY and the Karbon credentials
docker compose up -d db redis # PostgreSQL + Redis

cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload   # http://localhost:8000  (docs at /docs)
```

In a second shell:

```bash
cd frontend
npm install
npm run dev                     # http://localhost:5173
```

And a third, for the worker:

```bash
cd backend
celery -A worker.celery_app worker --beat --loglevel=info
```

Set `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD` in `.env` before first start and
the API creates that admin user once, so you have something to log in with.

## Run the Karbon capability probe

```bash
cd backend
python ../scripts/karbon_probe.py                       # read-only, safe against production
python ../scripts/karbon_probe.py --markdown > ../docs/karbon-capabilities.md
```

Read-only by default. The upload test is skipped unless you explicitly opt in and name a
work item to write to:

```bash
python ../scripts/karbon_probe.py --allow-write --work-item-id <SANDBOX_WORK_ITEM_KEY>
```

## Tests

```bash
cd backend && pytest
```

## Documentation

| Document | Contents |
|---|---|
| [`docs/roadmap.md`](docs/roadmap.md) | Phased build plan and what each phase delivers |
| [`docs/karbon-capabilities.md`](docs/karbon-capabilities.md) | Capability matrix — regenerate with the probe |
| [`docs/deployment.md`](docs/deployment.md) | Railway deployment checklist |
| [`docs/security.md`](docs/security.md) | Auth model, roles, audit logging, data handling |

## Security notes

- No route is reachable without a session; authentication is enforced by default and routes
  opt *out* explicitly rather than opting in.
- Passwords are hashed with bcrypt. Plaintext is never stored or logged.
- Every mutating action writes an audit event recording actor, action, target, and timestamp.
- API keys live in environment variables only. The audit detail blob deliberately excludes
  client financial data.
- Client documents are written to storage that is gitignored; nothing client-owned enters
  version control.
