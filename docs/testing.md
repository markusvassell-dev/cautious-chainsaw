# Testing

```bash
cd backend && pytest
```

No test reaches the Claude API or Karbon. The bookkeeping engine takes a model object and
the suite passes a stub; Karbon is stubbed the same way. That keeps the suite fast,
deterministic and free, and — more importantly — means client-shaped fixtures never leave
the machine and CI needs no credentials.

## What the tests are actually for

The interesting cases are the failures. Anyone can assert that a clean run produces clean
output; what decides whether this system is trustworthy is what it does when the model
returns an unbalanced entry, when a scanned receipt cannot be read, when a rule contradicts
the model, when a reviewer approves something the gate rejects, or when a deletion is asked
for twice. Most of the suite is those.

## Spec item 16 coverage

The specification names twelve areas that must have tests. This is where each one lives.

| Spec item 16 requires | Where it is covered |
|---|---|
| Login | `test_auth.py` — success, wrong password, unknown account not distinguishable from a wrong password, long passwords not truncated at bcrypt's 72 bytes, session revocation on logout and password change, replayed tokens rejected. `test_rate_limit.py` — throttling after repeated failures, and that throttling is not an account-existence oracle. |
| Role permissions | `test_rbac_and_users.py` — the four-role hierarchy, admin self-lockout guards, user management. Role boundaries are also asserted at every endpoint in the feature suites (`test_documents_api.py`, `test_karbon_sync.py`, `test_outputs.py`, `test_rules.py`, `test_automation.py`, `test_privacy.py`). |
| Karbon file sync | `test_karbon_sync.py` — title pattern matching, discovery is idempotent, pinned scope survives re-discovery, documents dedupe on Karbon id, one work item's failure does not stop the others. |
| Missing information detection | `test_client_requests.py` — quiet-period batching, assignee resolution and fallback, the guard that refuses any external recipient. `test_ai_engine.py` — a run's missing items open a staff request and email nobody. |
| AI bookkeeping run creation | `test_ai_engine.py` — a clean run end to end, the prompt carries both prior and current-year documents, the run records which baseline it used and why, a model failure leaves a `failed` run rather than nothing. |
| Journal-entry balancing | `test_ai_engine.py` — balance is recomputed rather than believed, an unbalanced entry is flagged *and kept*, money survives as `Decimal`, currency symbols and thousands separators parse. |
| Human flag creation | `test_ai_engine.py` — unreadable files flagged whether or not the model noticed, low-confidence entries flagged against the effective threshold, no baseline is a blocking flag, an unrecognised flag kind degrades rather than being dropped. |
| Rule learning | `test_rules.py` — scope precedence, firm-wide approval, versioning on edit, enforcement over the model's output, corrections saved as rules from both a flag and an entry review. |
| Auto upload | `test_outputs.py` — auto-upload skips approval but not validation, a clean run under auto-upload uploads exactly once, a second attempt is refused. |
| Human review mode | `test_ai_engine.py` — human-review-required holds a clean run, auto-upload still holds a run with blocking flags, a work-item mode beats the client's. `test_automation.py` — the firm default reaches a client with no override, and a client override beats a changed firm default. |
| Deletion/privacy action | `test_privacy.py` — preview counts without touching anything, bytes are purged and the tombstone kept, the record and audit event survive the data, another client is untouched, a stale confirmation is refused, firm-wide rules are kept and reported. |
| Audit logging | `test_audit_and_system.py` — credential scrubbing, no endpoint modifies the trail. Every feature suite asserts its own actions are recorded, and several assert the detail blob carries no client financial data. |

## The hardening controls

`test_security.py` covers the six controls in `docs/security.md`'s "Hostile input" section,
one group per control: Karbon URLs are not followed off-host or over plaintext and each
redirect hop is re-checked; no cell in a generated workbook can start a formula; a filename
containing quotes or newlines produces one safe header line; the security headers are on
every response including errors; an executable is refused whatever it claims to be; and
rotating `X-Forwarded-For` does not reset the per-IP login limit.

Each is written as *the attack does not work* rather than *the function returns the right
string*, and each was checked by breaking the fix and confirming the test fails — a test
that passes against the vulnerable code is worse than no test, because it reads like
coverage. Two did initially and were rewritten: the limiter test was tripping the per-email
limit of 8 without ever reaching the per-IP limit of 30, and the "no formulas anywhere"
sweep passed on fixture data that contained no hostile strings to begin with.

## Things asserted because getting them wrong would be quiet

A few tests exist because the failure they guard against would not announce itself:

- **The audit detail carries no client financial data** (`test_ai_engine.py`,
  `test_outputs.py`, `test_privacy.py`). A leak here would look like a working system.
- **No flag title reaches a client-facing draft** (`test_ai_engine.py`). Spec item 14
  requires human flags to stay internal, and the notification guard stops the app emailing
  a client at all — but it does not inspect message *content*.
- **A queued client request carries its draft immediately** (`test_ai_engine.py`). It used
  to compose only at dispatch, so a staff member reviewing the queue saw a blank message.
- **A settings change reaches a run** (`test_automation.py`). A settings page that stores a
  value nothing reads is worse than none, because it looks like it worked.
- **A document in both years is flagged once** (`test_ai_engine.py`). Flagging per
  appearance made a reviewer resolve one problem twice.
- **The generated workbook opens** (`test_outputs.py`). Asserted with `openpyxl` rather
  than a byte count, which would pass just as happily for a corrupt file.

## The books: periods, chart of accounts, trial balance

`test_ledger.py` covers what an accountant needs before this system can be used on a live
file, written as "can somebody doing a year-end do the thing they need to do, and are they
stopped from doing the thing that would be wrong":

- **Fiscal periods** — a full year is not a short year; a March-to-December first year is;
  periods cannot overlap; a period longer than 53 weeks (s.249(1)) is refused; adjacent
  years are not treated as overlapping; the next period is proposed from the last one.
- **Chart of accounts** — imports from CSV and from an xlsx with the headers QuickBooks and
  Sage actually export; re-importing updates rather than duplicating, so entries keep
  pointing at the same account; accounts missing from a partial export are kept; an account
  resolves however it was written, but a near-miss deliberately does not.
- **Correcting an entry** — the split that motivated the whole feature ($240 of bank charges
  is really $190 plus $50 of interest); the model's original proposal survives and a second
  edit does not overwrite it; correcting an approved entry returns it to pending; an edit
  into a locked period is refused; an unbalanced correction is allowed but reported.
- **Trial balance** — money parses however the package wrote it, including `(1,234.56)`;
  a TB that does not balance says so; a single signed column is understood; unadjusted plus
  adjustments equals adjusted.
- **The opening tie-out** — matching balances agree; a $250 break is caught with the account
  and the difference named; revenue and expense accounts are correctly not expected to carry
  forward; a tie-out that cannot be performed says why rather than failing the gate.

## Year-end: variance, standard entries, richer rules, sign-off

`test_yearend.py`:

- **Prior-year variance** — the case AI confidence could never catch (sales down $60,000
  with the model entirely confident about every entry); both thresholds must be exceeded,
  proved by checking a big account drifting 1% and a tiny account tripling are *both* left
  alone; either test switches off at zero; a new account is described as new rather than
  given a meaningless percentage; the flags are raised but do not block; and the report
  reads in natural accounting signs, so falling revenue is a negative change.
- **Standard year-end entries** — a template applies as an ordinary pending entry dated at
  the period end; blank amounts are reported rather than invented; a locked period refuses
  it; another client's template cannot be applied; a client's own templates outrank the
  firm-wide set.
- **Richer rules** — an amount condition bounds a rule at both ends; a rule with a
  condition refuses to match when no amount is supplied rather than guessing; an inverted
  range is refused; a split never loses or invents a cent across six amounts including
  thirds and $0.01; percentages that do not sum to 100 are treated as weights; and a split
  rule turns one line into several without unbalancing the entry.
- **Sign-off** — three capacities in file order; one person cannot hold two; signing again
  updates rather than duplicating; somebody else cannot take over a capacity; only the
  signer or an admin can withdraw; and signing does not gate the upload.

The AND-versus-OR logic in the variance threshold was mutation-checked: flipping it to OR
fails two tests, so the intersection is genuinely asserted rather than incidentally true.

## T2: GIFI, CCA, Schedule 1, and the two watches

`test_t2.py`. The line these tests are really defending is the one between arithmetic and
judgement — the spec's first safeguard says the system must not reach tax conclusions, and
several of these tests exist only to prove it still does not.

- **GIFI** — a four-digit code outside the built-in subset is accepted, because the subset
  is a convenience and refusing an unlisted code would make the tool weaker than a sheet of
  paper; a suggestion never crosses schedules, so a balance-sheet account cannot be handed
  an income-statement code however its name reads; the longest matching hint wins, so
  "interest income" beats "interest"; suggestions are offered and never applied; and an
  unmapped account is *listed* rather than dropped or swept into a catch-all, because a
  total that silently excludes three accounts is worse than one that names them.
- **CCA** — the continuity foots (opening + additions − disposals − claim = closing); the
  half-year rule halves net additions and not the whole pool; a claim above the maximum is
  capped rather than accepted, since that is an error and not a decision; a nil claim is
  honoured and preserves the UCC, which is what a corporation with a loss actually wants;
  disposals exceeding the pool are reported as negative rather than characterised as
  recapture; and the roll-forward is idempotent, so running it twice does not double a
  pool's opening balance.
- **Schedule 1** — proposals never overwrite a confirmed line, proved by confirming an
  amount by hand and re-proposing over it; meals are proposed at half with the s.67.1
  guidance attached; the CCA line is pulled from Schedule 8 rather than re-derived; a line
  with no tagged account says how to fix itself instead of silently sitting at nil; the
  reconciliation reports confirmed and unconfirmed totals separately; and nil lines are
  excluded from the outstanding count, because demanding confirmation of every zero trains
  people to confirm without looking.
- **The two watches** — a shareholder loan in debit at year end is reported with the
  s.15(2) and s.80.4 considerations named and *no* view taken on whether either applies;
  HST per the books is reconciled to what was filed, with agreement and a difference both
  asserted, and the difference is explained by likely cause rather than by conclusion.
- **Tax rates** — reference data, editable by admins only; staff can read but not write,
  which is asserted with two separate clients rather than one, since a shared TestClient
  carries the admin's cookie and would make the 403 test vacuous.

- **The basis never contradicts the amount** — confirming a line at a figure other than the
  one proposed rewrites the basis to say so and quotes the proposal, because leaving "× 0.5
  = 12,000.00" beside a column reading 11,500.00 produces a working paper that argues with
  itself and gives a reviewer no way to tell which half is wrong. Confirming *at* the
  proposed figure is not an override and must not read like one. Confirming twice records
  one override rather than nesting a second inside the first, and it is still the system's
  own figure that is quoted, not the intermediate one.
- **The working trial balance is served, not only written to Excel** — it carries all three
  column pairs and it foots. This test exists because it was for a while reachable only by
  generating and downloading the workbook, so "where did that number come from" could not
  be answered without leaving the app.

Five properties were mutation-checked. Removing the maximum-CCA cap fails the over-claim
test rather than passing silently; dropping the thousands separators from the money
formatter fails both prose tests; skipping the basis rewrite on an override fails two
tests; removing the re-entry guard nests one override note inside another; and rewriting
the basis even when the confirmed figure agrees with the proposal fails the agreement test.

## What tests could not have caught

Three defects in this layer were found by running the application and looking at it. None
would have failed a test, because in each case the backend was right and the seam was
elsewhere:

- **The GIFI trial balance rendered without totals.** The API had been sending
  `total_debit`, `total_credit` and `balances` all along and the front end read none of
  them. A trial balance whose entire purpose is to foot was showing no total.
- **Figures inside server-generated prose were not thousands-separated**, so "claiming
  31400.00" sat directly beside "31,400.00" in the amount column — one number written two
  ways.
- **Errors raised inside a dialog rendered behind it.** A duplicate CCA class returns 409;
  the page's error banner showed the reason at the top of the page, under the modal
  overlay. The user saw a dialog that would not close and no explanation.

There is a fourth, worse than those three, and it is a lesson about *how* to verify rather
than about what: the T2 layer shipped once with **no way to create any of its inputs from
the application**. CCA pools, HST returns, tax rates and GIFI codes were reachable only by
calling the API directly, and one panel told the user to set pools up on a page that had no
such control. The browser check meant to catch this did not, because the scenario had been
**seeded straight into SQLite** — it exercised every read path and not one write path.

A verification that builds its own fixtures behind the application's back proves the
application can display data. It proves nothing about whether anybody can enter it. Drive
the write path, through the interface, the way a user would.

## What is not covered

- **No end-to-end test against real Karbon or a real model.** Both are stubbed. The Karbon
  capability probe (`scripts/karbon_probe.py`) is the tool for verifying the real API, and
  it is deliberately not part of the suite.
- **No frontend tests.** The frontend is typechecked and built in CI; its behaviour is
  exercised by hand against a running instance before each increment lands.
- **No load or concurrency testing.** Two workers processing the same work item at once is
  guarded by the ingest dedupe, not proven by a test.
