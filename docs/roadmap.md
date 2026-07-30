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

## Phase 3 — prior-year baseline

- Upload and auto-discovery of prior-year packages: Excel workpapers, bookkeeping
  spreadsheets, PDFs, CSVs, prior journal entries, supporting schedules, notes
- Prior-year retrieval per spec item 5: search the same client's completed prior
  bookkeeping or T2/corporate-tax work items, take the most recent, allow an admin to pin
  or override
- **No trial balance requirement** (spec item 1) — a TB is used if present, never required
- Client Settings page becomes real

## Phase 4 — AI bookkeeping engine

Claude (`claude-opus-5`) via the official `anthropic` SDK.

- Extract account categories, identify recurring patterns, match current-year items to
  prior-year treatment, classify transactions, prepare journal entries
- Compare on structure, categories, expected documents, supporting evidence, descriptions
  and material variances — **not** on exact amounts matching prior year (spec item 9)
- Every decision recorded with source document, reasoning summary, confidence level, the
  rule or prior-year source used, and whether it was automatic or human-approved
- Unknown items do not halt the run; they are flagged and block only final upload
- AI Bookkeeping Runs and Journal Entries pages become real

## Phase 5 — Excel output and validation

- The workbook from spec item 5: engagement summary, source file list, prior-year reference,
  current-year detail, account classifications, journal entries, missing items, AI decision
  log, human review notes, validation checks, final summary
- Journal entry columns: date, account name, account code, debit, credit, description,
  source document, AI confidence, review status
- The validation gate from spec item 6 — debits equal credits, required documents present,
  no blocking unknowns, no unreadable required files, no unresolved flags, entries balance,
  confidence meets threshold, treatment explainable from prior year/rules/approved mappings
- Generated Excel Outputs page becomes real

## Phase 6 — review modes, queues, email, rule learning

- Review mode: auto upload / human review required / human review only when flags exist,
  configurable globally, per client, and per work item
- Internal flag queue — internal only, never sent to the client
- Missing-information email through Karbon, batched after a configurable quiet period
  (**blocked on Phase 0's client-email finding** — see Open questions)
- Rule learning: a human correction becomes a rule scoped to this work item, this client,
  or proposed firm-wide; firm-wide requires admin approval; rules versioned and auditable
- Automation controls: pause, resume, rerun, force human review, approve, reject, delete,
  reprocess

## Phase 7 — privacy, deletion, hardening

- Deletion/privacy centre: delete raw source files and AI learning examples, export audit
  history, retain a minimal record that deletion occurred
- Full test matrix per spec item 16
- Internationalisation of the workflow config: country, tax type, client type, bookkeeping
  workflow (spec item 13 — the system is not Canada-only)

## Open questions

These need a decision from the firm, not from engineering:

1. ~~**Client email.**~~ **Resolved.** The app emails the responsible employee, who sends
   the message to the client. Built in Phase 2a. No automated message reaches a client.
2. **AI provider and client data.** Phase 4 sends client financial documents to the Claude
   API. Anthropic does not train on API data, but this should be a deliberate decision
   checked against engagement letters and privacy obligations before Phase 4 starts.
3. **Document storage backend.** The interface and both backends are built. Choose
   S3-compatible or a Railway volume before real client files land — see
   `docs/deployment.md`.
4. **SMTP credentials.** Needed before staff notification can actually send. Until then
   requests queue in the dashboard.
