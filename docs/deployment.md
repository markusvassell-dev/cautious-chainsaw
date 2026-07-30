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
KARBON_APPLICATION_ID     <Karbon developer portal — your registered application>
KARBON_ACCESS_KEY         <Karbon > Settings > Connected Apps > Manage>
DOCUMENT_STORE_BACKEND    s3
S3_BUCKET                 <your bucket>
S3_ENDPOINT_URL           <R2/B2 endpoint; leave blank for AWS S3>
S3_ACCESS_KEY_ID          <storage credentials>
S3_SECRET_ACCESS_KEY      <storage credentials>
SMTP_HOST                 <your mail relay>
SMTP_FROM_ADDRESS         <address staff notifications come from>
DEFAULT_STAFF_EMAIL       <who gets unassigned requests>
BOOTSTRAP_ADMIN_EMAIL     <your email — first login only>
BOOTSTRAP_ADMIN_PASSWORD  <strong temporary password>
```

You do not need to work out which Karbon credential goes in which header —
`KARBON_HEADER_MODE` defaults to `auto` and the app settles it on first use. Run
`python scripts/karbon_probe.py` to see the answer and pin it if you prefer.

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

## Document storage — sizing and the volume constraint

The target is **10,000 documents**. For a typical accounting workload (bank statement
PDFs, scanned receipts, Excel workpapers, prior-year packages) that averages 1–2 MB
each, so expect **15–25 GB** including generated output packages.

Size is not the hard part. The constraint is that **a Railway volume attaches to exactly
one service**, and both the API (upload and download) and the worker (processing) need
document access.

| Option | Works for | Watch out for |
|---|---|---|
| **S3-compatible** (`DOCUMENT_STORE_BACKEND=s3`) | Cloudflare R2, Backblaze B2, AWS S3, MinIO. Shared by every service, no ceiling. Roughly $0.15–$0.60/month at 25 GB. | One account signup; client files sit with that provider. |
| **Railway volume** (`DOCUMENT_STORE_BACKEND=local`) | Everything stays inside Railway. Volumes resize to 1 TB on Pro. | Attaches to one service only — the API would have to proxy every read and write through the worker. |

Either works after Phase 2a; the application depends on the `DocumentStore` interface,
not on a backend, so switching later is an environment-variable change rather than a
code change. Decide before real client files land.

Storage headroom is visible in the dashboard (Documents page) and at
`GET /api/storage/usage`.

## Notes

- **Migrations** run on API start. For a large migration later, run it manually via
  `railway run alembic upgrade head` before deploying, so the health check does not time out.
- **Secrets** live only in Railway service variables. Nothing sensitive is committed; `.env`
  is gitignored.
- **Staff notification** needs SMTP. Without it, missing-information requests still appear
  in the dashboard queue — they just are not pushed to anyone.
