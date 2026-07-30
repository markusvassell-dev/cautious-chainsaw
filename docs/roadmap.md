# Roadmap

The specification describes a complete production system. This is the order it gets built
in, and why that order.

The sequencing rule: **resolve the unknowns that could invalidate the architecture before
building on top of them.** Everything the app does flows through the Karbon API, and three
of the spec's assumptions about that API were unverified — so they come first, in Phase 0,
where a wrong answer costs hours instead of months.

## Phase 0 — Karbon capability probe ✅ built

`scripts/karbon_probe.py`, run against the real tenant.

Answers, with evidence: can we read work items; can we enumerate documents on a work item;
does Karbon fire a webhook when a document is uploaded; can the API send a client email;
can it create internal tasks; can we upload a file back to a work item; what are the rate
limits. Output goes to `docs/karbon-capabilities.md`.

Read-only by default — the upload test requires `--allow-write` and a named work item.

## Phase 1 — deployable skeleton ✅ built

The thinnest thing that proves the whole Railway topology runs.

- Email/password login, bcrypt hashing, server-side revocable sessions
- Four roles (viewer, staff, reviewer, admin) as a hierarchy, enforced by dependency
- Audit log written through a single helper, with credential scrubbing
- Admin user management: create, promote, deactivate, reset password
- Runtime Karbon capability endpoint (the capability test spec item 6 requires)
- Celery worker with a heartbeat task proving Redis and the database are reachable
- React dashboard: login, user management, live capability matrix, audit history, and
  routed placeholders for every remaining page in spec item 12

Not included: any AI call, Excel generation, document processing, or client email.

## Phase 2a — storage, credentials, staff-mediated client contact ✅ built

- **Karbon credentials named correctly.** `KARBON_APPLICATION_ID` + `KARBON_ACCESS_KEY`,
  matching what Karbon actually issues. Which one belongs in which header is ambiguous in
  Karbon's own documentation, so the app tries both once and remembers — and the probe
  reports the answer explicitly.
- **Document storage for ~10,000 documents.** A `DocumentStore` interface with local and
  S3-compatible backends, content-addressed by SHA-256 so repeat uploads dedupe, with
  size and MIME guards, streamed reads and writes, and capacity reporting. Deletion purges
  the bytes and leaves a tombstone plus the audit event (spec item 12).
- **Staff-mediated client contact.** Karbon cannot email clients, so the app emails the
  responsible employee with a ready-to-send message and the employee sends it on. A guard
  makes "never send to a client" structural: every recipient must be an active user of
  this system, or the send raises.

## Phase 2 — Karbon sync and the source database

Depends on Phase 0's webhook finding.

- Work item discovery using the configurable name patterns, editable from Settings
- Document detection — webhook subscription if available, polling loop if not
- File ingestion into persistent storage (**decide storage before this phase**; Railway's
  ephemeral filesystem will not do)
- Source/history tables: what was received, when, from which work item, and its hash
- Work Items Overview and Work Item Detail pages become real

## Phase 3 — prior-year baseline ✅ built

- **Document reading.** `app/extraction/` turns stored bytes into text the engine can use:
  Excel via openpyxl (cached formula values, dates as dates), CSV with delimiter sniffing
  and cp1252 fallback, PDF via pdfplumber, plain text. There is deliberately **no OCR** —
  a scanned page is reported as unreadable with a reason, because a bookkeeping system
  that quietly guessed at a source document would be worse than one that asked.
- **Per-client settings** (`clients` table): country, tax type, client type, bookkeeping
  workflow, fiscal year end. Review mode and confidence threshold are nullable overrides,
  so null means "inherit" and changing the firm default actually reaches every client.
- **Prior-year packages** with auto-discovery per spec item 5: search the same client's
  *completed* prior bookkeeping or T2/corporate-tax work items, take the most recent, and
  let an admin pin one. **A pin beats recency, always** — a newly discovered package never
  silently replaces a deliberate choice.
- **No trial balance requirement** (spec item 1). Nothing checks for one. What is checked
  is whether anything in the package is *readable*, and the client settings page says so
  before a run is committed to a baseline of scans.
- Client Settings page is real.

## Phase 4 — AI bookkeeping engine ✅ built

Claude (`claude-opus-5`) via the official `anthropic` SDK, requested through a tool schema
so the response shape is enforced rather than hoped for.

- Account classification, prior-year pattern matching, transaction classification and
  journal entry preparation, from the baseline plus the current year's documents
- The system prompt forbids matching prior-year *amounts* (spec item 9) and forbids
  reaching tax conclusions (safeguard 1)
- Every decision records source document, reasoning, confidence, the prior-year source or
  rule used, and whether it was automatic or human-approved
- **The engine checks the model's work.** Amounts re-parsed into `Decimal`, balance
  recomputed from the lines rather than believed, confidence clamped, unreadable files
  flagged whether or not the model noticed
- Unknown items do not halt the run — they are flagged, and only final upload is blocked.
  Approving a run with open blocking flags is refused.
- AI Bookkeeping Runs, Journal Entries and Internal Flags pages are real

## Phase 5 — Excel output and validation ✅ built

- **The workbook**, all eleven sections from spec item 5 as sheets, with the journal-entry
  columns the spec names. Amounts are written as numbers with an accounting format, not
  strings, because an accountant is going to sum that column.
- **It shows the problems, not only the successes.** Unreadable files, open flags, failed
  checks and low-confidence decisions all appear — a reviewer's first question is what it
  could not do, and a workbook that hid that would make the question unanswerable. The
  engagement summary states plainly whether the package is fit to upload.
- **One validation gate**, in `app/services/validation.py`, used by the engine and by the
  packager. It is **recomputed at generation and again at upload**, never read from a
  stored verdict: flags get resolved and entries reviewed after a run finishes, and a stale
  answer is wrong in both directions.
- **Upload is the only thing this system does that a client can see.** It requires a
  reviewer's approval unless the review mode is auto-upload, refuses while any blocking
  flag is open, verifies the stored bytes against their recorded hash immediately before
  sending, happens at most once, and is audited whether it succeeds or fails.
- Generated Excel Outputs page is real.

Karbon's upload endpoint is unverified — the Phase 0 probe deliberately does not test it,
since verifying it means writing a real file to a real work item. The client tries the
plausible paths and records `unsupported` as a distinct state from `failed`, so nobody
spends an afternoon retrying something that was never going to work. Confirm it with
`python scripts/karbon_probe.py --allow-write --work-item-id <SANDBOX_KEY>`.

## Phase 6 — rule learning, operator settings, automation controls ✅ built

Review modes, the internal flag queue and staff-mediated missing-information requests were
built in earlier phases. What this one adds:

- **Rule learning** (spec item 10, safeguard 6). Correcting a flag or a journal entry can
  save the correction as a rule in the same request — a separate step is a step people
  skip, and a correction nobody records is one the system makes again next month.
- **Scope is a hierarchy and the narrowest wins**: work item, then client, then firm-wide.
  A firm-wide rule is a sensible default; a client who books something differently
  overrides it rather than arguing with it.
- **Firm-wide rules require admin approval** (spec item 11), and a proposal has no effect
  on anybody's books while it waits. Creating one is always a proposal, even for an admin,
  so the trail always shows a decision.
- **Editing versions rather than mutates.** A revision supersedes and links back; nothing
  is overwritten, so "why was this booked there in March?" is answerable with the rule as
  it stood in March. Retiring switches a rule off without destroying that record.
- **Rules are enforced, not merely suggested.** They go into the prompt as firm policy
  *and* are applied deterministically to the output afterwards. Each correction writes a
  decision naming the rule and the account it replaced — an unexplained account change
  would be worse than no rule at all.
- **Settings are editable from the dashboard** (spec item 10). Review mode, confidence
  threshold, work-item patterns and the quiet period live in a `settings` table layered
  over the environment: a row overrides, no row means the deployed value. Every change is
  audited with its old and new value, and the page says where each value came from.
- **Automation controls** (safeguard 4): a firm-wide pause that stops every run and every
  upload, force-human-review that clears an approval, and reprocess — which starts a *new*
  run rather than editing the old one, because the old run is the record of what happened
  then.

Rule manager and Automation settings pages are real. The only remaining placeholder is the
Phase 7 deletion and privacy centre.

## Phase 7 — privacy, deletion, hardening ✅ built

- **Deletion is two-step.** `preview` counts exactly what would go without touching
  anything; executing requires a reason and the counts echoed back. If the data changed in
  between — a sync brought in new documents — the deletion is refused rather than silently
  removing more than the operator agreed to.
- **The record outlives the data** (spec item 12). A `deletion_records` row and the audit
  events survive, carrying scope, counts, who asked, when and why — and nothing about
  contents, because a record listing what it destroyed would defeat the deletion. The
  client's name and the counts *do* survive: a record that cannot say whose data it removed
  cannot demonstrate a request was honoured.
- **Bytes first, rows second.** A crash between the two leaves a row marked deleted whose
  bytes are already gone, which is recoverable. The other order leaves orphaned bytes
  nothing points at — the failure that actually matters for a privacy request.
- **Firm-wide rules are kept, reported, and unlinked.** A rule that began as one client's
  correction and was then approved for every client is firm policy; deleting it would
  silently rebook other clients. The preview names them and an operator can include them
  explicitly.
- **Audit export** as CSV or JSON, filterable, and itself audited — an export copies the
  firm's whole record of who did what into a file that leaves the system.
- Deletion & privacy centre page is real. It was the last placeholder.

Also in this phase: the per-work-item review mode override reached the dashboard (spec
item 3 requires review mode configurable per work item; the model and API had it, the UI
did not), and [`docs/testing.md`](testing.md) maps the suite to spec item 16's twelve
required areas and states what is not covered.

Spec item 13's internationalisation — country, tax type, client type and bookkeeping
workflow per client — was built in Phase 3.

## Open questions

These need a decision from the firm, not from engineering:

1. ~~**Client email.**~~ **Resolved.** The app emails the responsible employee, who sends
   the message to the client. Built in Phase 2a. No automated message reaches a client.
2. **AI provider and client data.** Phase 4 sends client financial documents to the Claude
   API. Anthropic does not train on API data, but this should be a deliberate decision
   checked against engagement letters and privacy obligations. The engine is built and
   switched off: without `ANTHROPIC_API_KEY` nothing is sent anywhere, and a run refuses
   to start with a message saying why. Setting that key is the decision.
3. **Document storage backend.** The interface and both backends are built. Choose
   S3-compatible or a Railway volume before real client files land — see
   `docs/deployment.md`.
4. **SMTP credentials.** Needed before staff notification can actually send. Until then
   requests queue in the dashboard.
