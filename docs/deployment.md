# Railway deployment checklist

Five services: **API**, **worker**, **frontend**, **PostgreSQL**, **Redis**. The first three
build from this repository; the last two are Railway plugins.

## 1. Create the project and data stores

1. New Railway project, connected to this GitHub repository.
2. Add **PostgreSQL** (Add service → Database → PostgreSQL). It publishes `DATABASE_URL`.
3. Add **Redis** (Add service → Database → Redis). It publishes `REDIS_URL`.

The app normalises Railway's `postgres://` URL to the `postgresql+psycopg://` form
SQLAlchemy 2 requires, so you can reference the variable as-is.

## 2. API service

| Setting | Value |
|---|---|
| Root directory | `backend` |
| Config file | `railway.json` (the default) |
| Start command | from `railway.json` — runs migrations, then uvicorn |
| Health check | `/health` |

Variables:

```
DATABASE_URL              ${{Postgres.DATABASE_URL}}
REDIS_URL                 ${{Redis.REDIS_URL}}
SECRET_KEY                <64+ random chars — see below>
ENVIRONMENT               production
CORS_ORIGINS              https://<your-frontend-domain>
KARBON_BEARER_TOKEN       <from the Karbon admin console>
KARBON_ACCESS_KEY         <from the Karbon admin console>
BOOTSTRAP_ADMIN_EMAIL     <your email — first login only>
BOOTSTRAP_ADMIN_PASSWORD  <strong temporary password>
```

Generate the secret key with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

The app refuses to start in `production` if `SECRET_KEY` is still the development default —
that check exists so a misconfigured deploy fails loudly instead of running insecurely.

Then generate a public domain for this service (Settings → Networking → Generate Domain).

## 3. Worker service

Add a second service from the same repository:

| Setting | Value |
|---|---|
| Root directory | `backend` |
| Config file | `railway.worker.json` (set `RAILWAY_CONFIG_FILE=railway.worker.json`) |
| Public domain | **None** — the worker must not be internet-reachable |

Variables: the same as the API **except** `BOOTSTRAP_ADMIN_*` and `CORS_ORIGINS`, which it
does not use. It needs `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `ENVIRONMENT`, and the
Karbon credentials.

Do not run migrations from the worker. One service owns schema changes — the API — so two
services can never race each other applying the same migration.

## 4. Frontend service

| Setting | Value |
|---|---|
| Root directory | `frontend` |
| Config file | `railway.json` |

Variables:

```
VITE_API_BASE_URL   https://<your-api-domain>
```

This is a **build-time** variable in Vite: change it and you must redeploy, not just
restart. Generate a public domain for this service too — it is the URL your team uses.

Once the frontend domain exists, set `CORS_ORIGINS` on the API to exactly that origin and
redeploy the API. Credentialed requests will not work against a wildcard origin, which is
why this is a specific value rather than `*`.

## 5. Verify the deployment

```bash
API=https://<your-api-domain>

curl -s $API/health                       # {"status":"ok"}
curl -s $API/health/ready                 # {"status":"ready","database":"connected"}
curl -s -o /dev/null -w '%{http_code}\n' $API/api/auth/me   # 401 — protected as expected
```

Then in the browser:

1. Open the frontend domain. It must show the login page, not the dashboard.
2. Log in with the bootstrap admin. You should be prompted to change the password.
3. Open **Karbon integration** and confirm the capability matrix renders. Anything showing
   "Unresolved" needs the Phase 0 probe run against the tenant.
4. Open **Source & audit history** and confirm your login appears.
5. Wait up to 15 minutes and confirm a `worker.heartbeat` event appears — that proves the
   worker service and Redis are both wired up correctly.

## 6. After first login

- Change the bootstrap password (the app forces this).
- **Remove `BOOTSTRAP_ADMIN_PASSWORD` from the API service variables.** It is not needed
  again; leaving a valid admin password in the environment is an unnecessary exposure.
- Create real user accounts with appropriate roles rather than sharing the admin login.

## Notes

- **Migrations** run on API start. For a large migration later, run it manually via
  `railway run alembic upgrade head` before deploying, so the health check does not time out.
- **Secrets** live only in Railway service variables. Nothing sensitive is committed; `.env`
  is gitignored.
- **Client documents** (Phase 2 onward) need persistent storage. Railway's ephemeral
  filesystem is not suitable — attach a volume or use object storage. Decide this before
  Phase 2 ingests the first real file.
