# Security model

This application is public by URL and private by login, and it handles client financial
records. This document states what is enforced today and what each later phase must add.

## Authentication

**Sessions, not JWTs.** A login creates a random 256-bit token, returns it in an HttpOnly
cookie, and stores only its SHA-256 hash. That choice buys immediate revocation: logging
out, changing a password, or an admin deactivating an account kills access on the *next
request*, rather than leaving a valid self-contained token alive until it expires.

Cookie flags: `HttpOnly` always (so no script can read it), `Secure` in production,
`SameSite=Lax`.

**Password hashing** is bcrypt, with a SHA-256 + base64 pre-hash. Without the pre-hash,
bcrypt silently truncates at 72 bytes and a long passphrase would only be verified up to
that point. `tests/test_auth.py::test_long_passwords_are_not_truncated_at_72_bytes` asserts
the fix works.

Password rules: at least 12 characters, mixed case, at least one digit.

**Login does not leak which emails have accounts.** An unknown address and a wrong password
return the same status and the same message, and an unknown address is still verified
against a real bcrypt hash so the two paths take comparable time.

## Authorisation

Four roles in a hierarchy — `viewer` < `staff` < `reviewer` < `admin`. A check for
`reviewer` is satisfied by an admin.

**Protection is the default, not a per-route decision.** `app/main.py` mounts every router
with `Depends(get_current_user)`; only the deliberately public router (health probes and
login) is mounted without it. A new endpoint added to the wrong place fails closed.

Two self-lockout guards: an admin cannot change their own role, and cannot deactivate their
own account. Without them, one careless click can leave a firm with no administrator.

## Audit trail

Every mutating action goes through `write_audit_event` in `app/core/audit.py`. One function
means one place where a field can be forgotten and one place where scrubbing happens.

- `scrub_detail` drops any key that looks like a credential (`password`, `token`,
  `api_key`, `authorization`, …) before it can reach the database.
- The event records actor, action, target type and id, timestamp, IP, and a JSON detail
  blob. The actor's email is denormalised so the trail survives the user record's deletion.
- Failed logins are committed independently, so a rejected request is still recorded.
- **There is no API to modify or delete audit events.** Append-only by surface area, not
  just by convention — `test_there_is_no_endpoint_to_modify_the_audit_trail` asserts it.

## Data handling

- Secrets live only in environment variables. `.env` is gitignored; `.env.example`
  documents variable *names* and nothing else.
- The Karbon client never logs response bodies — only method, path, and status — because
  those bodies contain client data.
- `/api/settings/runtime` reports *whether* credentials are configured, never their values.
- No API response includes a password or a password hash.
- Client documents are written to gitignored storage paths.
- The API container runs as a non-root user.
- The frontend sends `noindex, nofollow`.

## What later phases must add

| Phase | Requirement |
|---|---|
| 2 | Durable, access-controlled document storage with a retention policy. Virus/malware scanning of client uploads before processing. |
| 4 | A decision before any client data reaches the Claude API — see `docs/roadmap.md` open questions. Prompt-injection resistance: documents come from clients and are untrusted input to the model. |
| 6 | Confirmation that no internal flag content can reach a client email. Spec item 14 is explicit that human flags go only to the internal team. |
| 7 | Deletion that genuinely removes raw files and learning examples while retaining the minimal audit record; audit-history export. |
| Any | Rate limiting on `/api/auth/login`. Not implemented in Phase 1 — the current defence is bcrypt's cost plus the audit record of each failure. Add this before the app is publicly reachable with real accounts. |
| Any | Optional MFA (spec item 7 lists it as a later addition). |

## Reporting

If you find a security problem in this application, raise it privately with the firm's
technical contact rather than opening a public issue.
