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

## The application never contacts a client

Karbon's API cannot send client emails, so missing-information requests go to the
responsible employee, who emails the client themselves. That makes one invariant
load-bearing, and it is enforced structurally rather than by convention:

`app/notifications/guard.py` checks every outbound recipient against the `users` table
and raises `ExternalRecipientBlocked` unless all of them are active internal users. It
raises rather than filtering, because silently dropping a bad recipient would leave the
queue claiming a message was delivered. The check runs in `notify_staff` *before* the
channel loop, so it holds even on an instance with no channel configured — otherwise a
bad recipient would pass unnoticed until the day someone set up SMTP.

`tests/test_client_requests.py` asserts this directly: a client address, a client address
mixed in with a valid one, and a deactivated user are all rejected.

## Document handling

- Storage is content-addressed by SHA-256, so the stored object can be verified against
  the hash recorded in the audit trail.
- Uploads are size-limited (50 MB default) and MIME-allowlisted; rejections are audited.
- The local backend resolves every key and refuses anything that escapes the storage
  root; key segments are sanitised before that as a first layer.
- Downloads are audited individually (`document.read`).
- Deletion purges the bytes and keeps a tombstone plus the audit event — spec item 12
  requires the record of deletion to survive the deletion.
- Document contents never enter the audit log; only metadata does.

## Sending client data to the AI provider

The bookkeeping engine sends document *text* — extracted from the client's bank
statements, workpapers and schedules — to the Claude API. That is real client financial
data leaving the firm's infrastructure, so the design makes it an explicit act:

- **It is off unless a key is set.** Without `ANTHROPIC_API_KEY` nothing is sent anywhere.
  A run refuses to start with a message naming the missing variable, rather than
  half-running or failing obscurely.
- **The whole test suite runs against a stub.** No test reaches the API, so client-shaped
  fixtures never leave the machine and CI needs no key.
- **What is sent is bounded and recorded.** `AI_MAX_PROMPT_CHARS` caps the payload;
  documents that do not fit are named on the run as a blocking flag rather than dropped
  quietly, so nobody concludes a document was reviewed when it was not.
- **The audit log does not duplicate it.** Runs record counts, confidence and token usage.
  Account names and amounts stay in the tables that need them, out of the trail that gets
  exported.

Documents come from clients and are therefore untrusted input to the model. The engine
treats every field of the response as hostile — amounts re-parsed, balance recomputed,
confidence clamped, flag kinds validated, citations resolved against real rows and left
null when they match nothing. A document that tries to instruct the model can at worst
produce bookkeeping a reviewer rejects; it cannot reach past the schema into the database.

## Internal flags stay internal

Spec item 14 requires that human flags reach only the internal team. Two things enforce it:
the notification guard above means the application cannot email a client at all, and the
client-ready draft is composed from the missing-information list only — never from flag
titles, reasoning, or confidence figures. `tests/test_ai_engine.py` asserts that no flag
title appears in any client-facing draft, and that the draft contains none of the words
"confidence", "journal entry", "flag", "AI" or "model".

## Sending a package back to the client's Karbon file

Upload is the only outward-facing action in this application. Everything else — documents,
runs, decisions, flags — stays inside the firm. Five things guard it:

- **The gate is recomputed at the moment of upload**, not read from the run or from the
  package's stored verdict. A stale answer is wrong in both directions: it would refuse
  work already fixed and pass work whose problems appeared after approval. Because the
  session runs with `expire_on_commit=False`, the gate queries entries and flags rather
  than reading relationship collections that may have been loaded before the last change.
- **A reviewer must approve it**, unless the effective review mode is auto-upload — and
  auto-upload still refuses while any blocking flag is open. A blocking flag overrides the
  review mode rather than being weighed against it.
- **The bytes are verified against their recorded SHA-256** immediately before sending.
  The hash is on the row precisely so it can be checked at the last moment.
- **Upload happens at most once.** A package already in Karbon is never re-sent.
- **Both outcomes are audited.** `output.uploaded` and `output.upload_failed` are separate
  actions, and a tenant with no working upload endpoint is recorded as `unsupported` —
  a capability fact, not a transient failure to retry.

A reviewer cannot approve a package whose validation currently fails. A gate anyone can
wave through is decoration.

## Rules, settings and who can change what

Three levels, and the split is deliberate.

- **Pausing the automation is reviewer-level.** Stopping is the safe direction, and
  someone who has noticed something wrong should not have to find an admin first.
- **Firm-wide settings are admin-level.** The review mode set on the Automation settings
  page decides what happens to work for every client nobody has configured individually —
  which is most of them.
- **Firm-wide rules need an admin, and creating one is always a proposal** — even when an
  admin creates it. Approval is a separate recorded act rather than an accident of who was
  logged in, so the trail always shows a decision (spec item 11).

Every settings change is audited with its old and new value: "who turned auto-upload on?"
is a question the trail has to answer. Setting values are configuration rather than client
data, so recording them is safe and useful.

Rules are never deleted or edited in place. A revision supersedes and links back; retiring
switches a rule off. Both keep the version that explains what an earlier run did — deleting
would remove the explanation for entries that may already have gone to a client.

## Deletion, and what survives it

Spec item 12 requires deletion to remove stored raw files and learning examples while
keeping a minimal record that it happened. Both halves matter, and they pull in opposite
directions, so the split is explicit:

**Destroyed**: the stored bytes (purged from the document store), the run and everything
it produced — journal entries, decisions, flags — the generated Excel packages, the
missing-information requests, and the rules scoped to that client or work item.

**Kept**: a `deletion_records` row and the audit events. The record carries scope, counts,
the client's name, who asked, when, and why. It carries no account names, filenames or
amounts — a record listing what it destroyed would defeat the deletion. It keeps the
client's name and the counts because a record that cannot say *whose* data it removed, or
how much, cannot demonstrate a request was honoured.

**Kept and reported**: firm-wide rules learned from that client's corrections. Once an
admin has approved one it is firm policy, and removing it would silently change how every
other client is booked. The preview names them; an operator can include them explicitly if
that is genuinely what the request requires.

**Not touched**: a package already uploaded to Karbon. Deleting here removes this system's
copy; the file in the client's Karbon Documents tab has to be removed there. The preview
says so rather than leaving the operator to assume otherwise.

Ordering is bytes first, then the row. A crash between the two leaves a row marked deleted
whose bytes are already gone — recoverable and honest. The other order would leave orphaned
bytes in the store that nothing points at, which is the failure that matters here.

Deletion is admin-only and two-step: preview, then execute with a reason and the counts
echoed back. If the data changed in between, it is refused. The deletion *history* is
readable by any reviewer, because checking a privacy request was honoured should not depend
on the person who carried it out.

Exporting the audit history is itself audited. An export copies the firm's whole record of
who did what into a file that leaves the system.

## Known gaps

Every phase in the roadmap is built, so these are open items rather than scheduled work.

| Gap | Where it stands |
|---|---|
| Virus and malware scanning | Uploads are MIME-allowlisted and size-capped, but nothing inspects their contents. Worth adding before a client can upload into a shared tenant. |
| Automatic retention expiry | Deletion is on request. Nothing ages data out on its own, so a firm with a stated retention period has to enforce it by hand. |
| Firm-wide rule text | A firm-wide rule's match text is written by a reviewer looking at one client's transactions, so it can carry that client's detail into every other client's prompt. Admin approval is the control; a reviewer approving one should read it with that in mind. |
| Optional MFA | Spec item 7 lists it as a later addition. Not built. |
| Karbon upload and webhooks | Unverified against a real tenant — see `docs/karbon-capabilities.md`. The code reports `unsupported` rather than guessing. |

## Reporting

If you find a security problem in this application, raise it privately with the firm's
technical contact rather than opening a public issue.
