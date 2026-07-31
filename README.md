# Client Bookkeeping Automation

Automates corporate bookkeeping review, completion, journal-entry preparation, and document
return through [Karbon](https://karbonhq.com). Public by URL, private by login.

The app monitors Karbon Work items, detects client document uploads, compares current-year
documents against prior-year source files, uses AI to complete detailed bookkeeping and
prepare journal entries, generates an Excel package, validates it, and — when no blocking
errors exist and the configured review mode allows it — uploads the completed package back
to the same Karbon Work item's Documents tab.

> **Build status: Phases 0–7.** Every page the specification lists exists and there are no
> placeholders left: the Karbon capability probe; the deployable skeleton (auth, RBAC,
> audit log, worker, dashboard); document storage sized for 10,000 files; staff-mediated
> client contact; Karbon work-item sync and document ingestion; per-client settings;
> prior-year baseline discovery and pinning; the AI bookkeeping engine with its decision
> log, journal entries and internal flag queue; the completed Excel package with its
> validation gate and the return to Karbon; rule learning, dashboard-editable settings and
> the automation controls; and the deletion and privacy centre with audit export.
> See [`docs/roadmap.md`](docs/roadmap.md).
>
> Two things are built but unverified against the real Karbon tenant, because verifying
> them means writing to a live work item: **document upload** and **whether a document
> webhook exists**. Run the probe before this goes near a client.
>
> The engine ships switched off. Without `ANTHROPIC_API_KEY` no client data is sent
> anywhere and a run refuses to start, saying why — setting that key is a deliberate
> decision about client data, not a configuration step.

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

No test reaches the Claude API or Karbon — both are stubbed, so the suite is fast,
deterministic, free, and never sends fixtures to a third party. What the tests actually
check is the handling of *bad* input: unbalanced entries, unreadable scans, citations to
files that do not exist, stale confirmations on a deletion. That is where a bookkeeping
system either holds up or quietly produces a clean-looking package with a hole in it.

[`docs/testing.md`](docs/testing.md) maps the suite to the twelve areas spec item 16
requires, and states what is *not* covered.

## Documentation

| Document | Contents |
|---|---|
| [`docs/roadmap.md`](docs/roadmap.md) | Phased build plan and what each phase delivers |
| [`docs/karbon-capabilities.md`](docs/karbon-capabilities.md) | Capability matrix — regenerate with the probe |
| [`docs/deployment.md`](docs/deployment.md) | Railway deployment checklist |
| [`docs/security.md`](docs/security.md) | Auth model, roles, audit logging, data handling |
| [`docs/testing.md`](docs/testing.md) | What the suite covers, mapped to spec item 16 |
| [`docs/branding.md`](docs/branding.md) | Brand palette, contrast decisions, replacing the logo |

## Security notes

- No route is reachable without a session; authentication is enforced by default and routes
  opt *out* explicitly rather than opting in.
- Passwords are hashed with bcrypt. Plaintext is never stored or logged.
- Every mutating action writes an audit event recording actor, action, target, and timestamp.
- API keys live in environment variables only. The audit detail blob deliberately excludes
  client financial data.
- Client documents are written to storage that is gitignored; nothing client-owned enters
  version control.
