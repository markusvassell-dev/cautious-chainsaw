# Railway deployment checklist

There are two ways to do this. **Start with the first.**

## The short way: one service

The repository root builds an image containing the dashboard *and* the API, with the API
serving the built dashboard. Railway builds the repository root by default, so this needs
**no service settings at all** — no root directory, no config file path. Add the variables
below and deploy.

It is also the better arrangement, not merely the easier one. One origin means the session
cookie stays `SameSite=Lax`, which is what stops a third-party page making an authenticated
request for a logged-in user; CORS never applies; and there is no build-time API URL to
keep in step with a domain. Three settings that can each be wrong simply do not exist.

| Setting | Value |
|---|---|
| Root directory | *leave empty* |
| Config file | `railway.json` (the default, at the repository root) |
| Builder | from `railway.json` — the root `Dockerfile` |
| Health check | `/health` |

Variables — everything else has a working default:

```
DATABASE_URL              ${{Postgres.DATABASE_URL}}
REDIS_URL                 ${{Redis.REDIS_URL}}
SECRET_KEY                <64+ random chars — see below>
ENVIRONMENT               production
DOCUMENT_STORE_BACKEND    local
DOCUMENT_STORAGE_PATH     /data/documents
BOOTSTRAP_ADMIN_EMAIL     <your email — first login only>
BOOTSTRAP_ADMIN_PASSWORD  <strong temporary password>
```

Add a **volume** mounted at `/data`, generate a domain, and that is the deployment. No
`CORS_ORIGINS`, no `SESSION_COOKIE_SAMESITE`, no `VITE_API_BASE_URL` — all three are for
the split deployment below.

The worker is still a second service when you want AI runs; see §3. Because a Railway
volume attaches to exactly one service, the worker cannot share the API's volume, so
switch `DOCUMENT_STORE_BACKEND` to `s3` before adding it — see *Document storage* below.

## The long way: separate services

Three services, if you would rather scale or deploy the dashboard independently. §1 below
applies either way — both arrangements need PostgreSQL and Redis. §2 to §4 describe this
one.

> **Set the root directory first.** This repository is a monorepo — `backend/` and
> `frontend/` — and the *subdirectories* are what each of these services builds. A service
> left pointing at the repository root builds the single-service image above instead, which
> is not what you want here. Each service needs its own
> **Settings → Source → Root Directory**: `backend`, `backend`, `frontend`.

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
| Builder | from `railway.json` — the Dockerfile, not Nixpacks or Railpack |
| Start command | from `railway.json` — runs migrations, then uvicorn |
| Health check | `/health` |

The Dockerfile is used deliberately rather than letting Railway detect the language. It
installs `.[s3,ai]`, and those two extras are lazily imported: without them the app starts
perfectly well and then fails at the first document write or the first run. A builder that
guessed `pip install .` would produce a deployment that looks healthy and is not.

Variables:

```
DATABASE_URL              ${{Postgres.DATABASE_URL}}
REDIS_URL                 ${{Redis.REDIS_URL}}
SECRET_KEY                <64+ random chars — see below>
ENVIRONMENT               production
CORS_ORIGINS              https://<your-frontend-domain>
SESSION_COOKIE_SAMESITE   none        # see "One origin or two" below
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

The start command is `vite preview`, which serves the built `dist/` folder. It works and it
is what the Vite toolchain gives you, but Vite's own documentation says it is not intended
as a production server. It is fine for an internal dashboard behind Railway's router; if
this ever faces anything wider, put the built assets behind a real static server or a CDN
instead.

Once the frontend domain exists, set `CORS_ORIGINS` on the API to exactly that origin and
redeploy the API. Credentialed requests will not work against a wildcard origin, which is
why this is a specific value rather than `*`.

## One origin or two

Only relevant to the split deployment — the single-service image is one origin by
construction and needs none of this.

This decides one variable, and getting it wrong produces the most confusing failure the
app has: **login returns 200 and every request after it returns 401.**

The session is an HttpOnly cookie. A cookie marked `SameSite=Lax` is not sent on a
cross-site `fetch`, and two `*.up.railway.app` subdomains are different sites — `up.railway.app`
is on the Public Suffix List, so the browser does not treat them as related. The browser
accepts the cookie at login, then declines to send it anywhere, and the dashboard reports an
expired session while the API logs show nothing wrong at all.

| Setup | `SESSION_COOKIE_SAMESITE` | Notes |
|---|---|---|
| **Two domains** — separate frontend and API services, each with its own Railway domain. The setup above. | `none` | Requires HTTPS, which Railway gives you. `CORS_ORIGINS` must name the frontend origin exactly. |
| **One origin** — a single domain, with `/api` routed to the API. | `lax` (the default) | Better: `Lax` is what stops a third-party page making an authenticated request for a logged-in user, so keeping it is worth something. Needs a proxy in front of both services. |

The API logs a warning at start-up when `CORS_ORIGINS` names a remote origin while
`SESSION_COOKIE_SAMESITE` is still `lax`, because nothing else would connect those two
settings for you.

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
