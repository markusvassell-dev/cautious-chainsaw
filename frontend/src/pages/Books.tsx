/**
 * The books: fiscal periods, the chart of accounts, and the trial balance.
 *
 * Everything a client's file needs before a run can produce work an accountant can use.
 * The three sit on one page because they are set up together at the start of an
 * engagement and reviewed together at each year end, and because they answer the same
 * questions about any figure: *when* does it belong, *where* does it post, and *what did
 * the client's own books say*.
 */

import LockIcon from '@mui/icons-material/Lock';
import LockOpenIcon from '@mui/icons-material/LockOpen';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  Checkbox,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  MenuItem,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useRef, useState } from 'react';

import {
  ACCOUNT_TYPE_LABEL,
  api,
  TAX_ROLE_LABEL,
  formatMoney,
  hasRole,
  TAX_ROLES,
  type Account,
  type ChartImportResult,
  type GifiSuggestion,
  type TaxRole,
  type ClientSettings,
  type FiscalPeriod,
  type ProposedPeriod,
  type TieOut,
  type TrialBalance,
  type TrialBalanceImportResult,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import CcaPools from '../components/CcaPools';
import HstReturns from '../components/HstReturns';
import PageHeader from '../components/PageHeader';

/**
 * One editable GIFI cell.
 *
 * Local state while typing, saved on blur. Typing straight into the account's own record
 * would fire a request per keystroke, and a four-digit code would be rejected three times
 * on the way to being valid.
 */
function GifiCell({
  account,
  onSave,
}: {
  account: Account;
  onSave: (account: Account, change: Partial<Account>) => Promise<void>;
}) {
  const [draft, setDraft] = useState(account.gifi_code);

  // Somebody else's change, or an applied suggestion, should show here.
  useEffect(() => setDraft(account.gifi_code), [account.gifi_code]);

  const malformed = draft.trim() !== '' && !/^\d{4}$/.test(draft.trim());

  return (
    <TextField
      size="small"
      fullWidth
      variant="standard"
      placeholder="1000"
      value={draft}
      error={malformed}
      helperText={malformed ? 'Four digits' : undefined}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        const next = draft.trim();
        if (next === account.gifi_code) return;
        if (malformed) {
          setDraft(account.gifi_code);
          return;
        }
        void onSave(account, { gifi_code: next });
      }}
    />
  );
}

export default function Books() {
  const { user } = useAuth();
  const canManage = hasRole(user, 'reviewer');
  const isAdmin = hasRole(user, 'admin');

  const [clients, setClients] = useState<ClientSettings[]>([]);
  const [selected, setSelected] = useState('');
  const [periods, setPeriods] = useState<FiscalPeriod[]>([]);
  const [proposed, setProposed] = useState<ProposedPeriod | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [trialBalance, setTrialBalance] = useState<TrialBalance | null>(null);
  const [tie, setTie] = useState<TieOut | null>(null);

  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);

  const [addingPeriod, setAddingPeriod] = useState(false);
  const [draftStart, setDraftStart] = useState('');
  const [draftEnd, setDraftEnd] = useState('');
  const [locking, setLocking] = useState<FiscalPeriod | null>(null);
  const [lockNote, setLockNote] = useState('');

  const [suggestions, setSuggestions] = useState<GifiSuggestion[] | null>(null);
  const [accepted, setAccepted] = useState<Record<number, boolean>>({});

  // The period the T2 setup below belongs to. The API defaults to the same one, but the
  // page has to say which it is — CCA pools carry forward, and editing the wrong year's
  // opening UCC is a mistake nothing downstream would catch.
  const openPeriod = periods.find((period) => period.status === 'open') ?? null;

  const chartInput = useRef<HTMLInputElement>(null);
  const tbInput = useRef<HTMLInputElement>(null);
  const openingInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    void (async () => {
      try {
        const found = await api.get<ClientSettings[]>('/api/clients');
        setClients(found);
        if (found.length > 0) setSelected(found[0].client_ref);
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Could not load clients');
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  const loadClient = useCallback(async (clientRef: string) => {
    if (!clientRef) return;
    setError(null);
    const ref = encodeURIComponent(clientRef);
    try {
      const [foundPeriods, foundAccounts, foundTb, foundTie, suggestion] = await Promise.all([
        api.get<FiscalPeriod[]>(`/api/clients/${ref}/periods`),
        api.get<Account[]>(`/api/clients/${ref}/accounts`),
        api.get<TrialBalance | null>(`/api/clients/${ref}/trial-balance`),
        api.get<TieOut>(`/api/clients/${ref}/trial-balance/tie-out`),
        api.get<ProposedPeriod>(`/api/clients/${ref}/periods/proposed`),
      ]);
      setPeriods(foundPeriods);
      setAccounts(foundAccounts);
      setTrialBalance(foundTb);
      setTie(foundTie);
      setProposed(suggestion);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load this client');
    }
  }, []);

  useEffect(() => {
    void loadClient(selected);
  }, [selected, loadClient]);

  function openPeriodDialog() {
    setDraftStart(proposed?.start_date ?? '');
    setDraftEnd(proposed?.end_date ?? '');
    setAddingPeriod(true);
  }

  async function addPeriod() {
    setBusy(true);
    setError(null);
    try {
      await api.post<FiscalPeriod>(
        `/api/clients/${encodeURIComponent(selected)}/periods`,
        { start_date: draftStart, end_date: draftEnd },
      );
      setAddingPeriod(false);
      setNotice('Period added.');
      await loadClient(selected);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not add the period');
    } finally {
      setBusy(false);
    }
  }

  async function setLock(period: FiscalPeriod, lock: boolean) {
    setBusy(true);
    setError(null);
    try {
      await api.post<FiscalPeriod>(
        `/api/clients/${encodeURIComponent(selected)}/periods/${period.id}/${
          lock ? 'lock' : 'unlock'
        }`,
        { note: lockNote },
      );
      setLocking(null);
      setLockNote('');
      setNotice(lock ? 'Period locked.' : 'Period reopened.');
      await loadClient(selected);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change the lock');
    } finally {
      setBusy(false);
    }
  }

  /**
   * Save one field of one account.
   *
   * Kept per-field and per-row rather than behind a form with a Save button: mapping a
   * chart is dozens of small independent decisions, and a batched form turns a wrong
   * click on one row into a reason to redo the other forty.
   */
  async function patchAccount(account: Account, change: Partial<Account>) {
    setError(null);
    try {
      const updated = await api.patch<Account>(
        `/api/clients/${encodeURIComponent(selected)}/accounts/${account.id}`,
        change,
      );
      setAccounts((current) =>
        current.map((row) => (row.id === updated.id ? updated : row)),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save that account');
      // Put the row back to what the server has, so the cell never shows a value that
      // was refused.
      await loadClient(selected);
    }
  }

  async function loadSuggestions() {
    setBusy(true);
    setError(null);
    try {
      const found = await api.get<GifiSuggestion[]>(
        `/api/gifi/suggestions/${encodeURIComponent(selected)}`,
      );
      setSuggestions(found);
      // Nothing is ticked to begin with. A dialog that arrives pre-accepted is a dialog
      // people dismiss without reading, which is the opposite of what it is for.
      setAccepted({});
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not work out any suggestions');
    } finally {
      setBusy(false);
    }
  }

  async function applySuggestions() {
    const mapping: Record<number, string> = {};
    for (const suggestion of suggestions ?? []) {
      if (accepted[suggestion.account_id]) {
        mapping[suggestion.account_id] = suggestion.suggested_code;
      }
    }
    setBusy(true);
    setError(null);
    try {
      const changed = await api.post<number>(
        `/api/gifi/apply/${encodeURIComponent(selected)}`,
        mapping,
      );
      setNotice(`${changed} account(s) mapped.`);
      setSuggestions(null);
      await loadClient(selected);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not apply those codes');
    } finally {
      setBusy(false);
    }
  }

  async function uploadChart(file: File) {
    setBusy(true);
    setError(null);
    setWarnings([]);
    try {
      const form = new FormData();
      form.append('file', file);
      const result = await api.upload<ChartImportResult>(
        `/api/clients/${encodeURIComponent(selected)}/accounts/import`,
        form,
      );
      setNotice(
        `${result.created} account(s) added, ${result.updated} updated, ` +
          `${result.unchanged} unchanged.`,
      );
      setWarnings([...result.warnings, ...result.skipped]);
      await loadClient(selected);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not import the chart');
    } finally {
      setBusy(false);
    }
  }

  async function uploadTrialBalance(file: File, kind: 'client' | 'opening') {
    setBusy(true);
    setError(null);
    setWarnings([]);
    try {
      const form = new FormData();
      form.append('file', file);
      form.append('kind', kind);
      const result = await api.upload<TrialBalanceImportResult>(
        `/api/clients/${encodeURIComponent(selected)}/trial-balance/import`,
        form,
      );
      setNotice(
        `${result.trial_balance.line_count} line(s) imported. ` +
          (result.trial_balance.balances ? 'It balances.' : 'It does NOT balance.'),
      );
      setWarnings(result.warnings);
      await loadClient(selected);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not import the trial balance');
    } finally {
      setBusy(false);
    }
  }

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', p: 6 }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Box>
      <PageHeader
        title="Chart & periods"
        description="What the engine needs before it can produce work that reconciles to the client's books."
      />

      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}
      {notice && (
        <Alert severity="success" sx={{ mb: 2 }} onClose={() => setNotice(null)}>
          {notice}
        </Alert>
      )}
      {warnings.length > 0 && (
        <Alert severity="warning" sx={{ mb: 2 }} onClose={() => setWarnings([])}>
          <AlertTitle>Worth checking</AlertTitle>
          <ul style={{ margin: 0, paddingLeft: '1.2rem' }}>
            {warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </Alert>
      )}

      {clients.length === 0 ? (
        <Alert severity="info">
          No clients yet. They are created as Karbon work items are discovered.
        </Alert>
      ) : (
        <Stack spacing={3}>
          <TextField
            select
            label="Client"
            value={selected}
            onChange={(event) => setSelected(event.target.value)}
            sx={{ maxWidth: 420 }}
          >
            {clients.map((client) => (
              <MenuItem key={client.client_ref} value={client.client_ref}>
                {client.name || client.client_ref}
              </MenuItem>
            ))}
          </TextField>

          {/* --- Fiscal periods --- */}
          <Paper variant="outlined" sx={{ p: 3 }}>
            <Stack direction="row" alignItems="center" sx={{ mb: 1 }}>
              <Typography variant="h6" sx={{ flexGrow: 1 }}>
                Fiscal periods
              </Typography>
              {canManage && (
                <Button size="small" variant="outlined" onClick={openPeriodDialog}>
                  Add period
                </Button>
              )}
            </Stack>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
              Real dates, not just a year end — a first year, a changed year end and a
              wind-up are all short years, and each prorates the CCA claim and the small
              business deduction.
            </Typography>

            {periods.length === 0 ? (
              <Alert severity="warning">
                No periods set. Entries cannot be checked for falling in the right year
                until there is at least one.
              </Alert>
            ) : (
              <TableContainer>
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell>Period</TableCell>
                      <TableCell>From</TableCell>
                      <TableCell>To</TableCell>
                      <TableCell align="right">Days</TableCell>
                      <TableCell>Status</TableCell>
                      <TableCell />
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {periods.map((period) => (
                      <TableRow key={period.id}>
                        <TableCell>
                          {period.label}
                          {period.is_short_year && (
                            <Tooltip title="Shorter than twelve months. CCA and the small business deduction are prorated.">
                              <Chip
                                size="small"
                                color="warning"
                                label="short year"
                                sx={{ ml: 1 }}
                              />
                            </Tooltip>
                          )}
                        </TableCell>
                        <TableCell>{period.start_date}</TableCell>
                        <TableCell>{period.end_date}</TableCell>
                        <TableCell align="right">{period.days}</TableCell>
                        <TableCell>
                          <Chip
                            size="small"
                            variant={period.status === 'locked' ? 'filled' : 'outlined'}
                            color={period.status === 'locked' ? 'default' : 'success'}
                            icon={period.status === 'locked' ? <LockIcon /> : undefined}
                            label={period.status}
                          />
                        </TableCell>
                        <TableCell align="right">
                          {period.status === 'open' && canManage && (
                            <Button size="small" onClick={() => setLocking(period)}>
                              Lock
                            </Button>
                          )}
                          {period.status === 'locked' && isAdmin && (
                            <Tooltip title={period.lock_note || 'Locked'}>
                              <Button
                                size="small"
                                startIcon={<LockOpenIcon />}
                                onClick={() => void setLock(period, false)}
                              >
                                Reopen
                              </Button>
                            </Tooltip>
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
            )}
          </Paper>

          {/* --- Chart of accounts --- */}
          <Paper variant="outlined" sx={{ p: 3 }}>
            <Stack direction="row" alignItems="center" sx={{ mb: 1 }}>
              <Typography variant="h6" sx={{ flexGrow: 1 }}>
                Chart of accounts ({accounts.length})
              </Typography>
              {canManage && (
                <>
                  <input
                    ref={chartInput}
                    type="file"
                    hidden
                    accept=".csv,.xlsx,.xls"
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      if (file) void uploadChart(file);
                      event.target.value = '';
                    }}
                  />
                  <Button
                    size="small"
                    variant="outlined"
                    startIcon={<UploadFileIcon />}
                    disabled={busy}
                    onClick={() => chartInput.current?.click()}
                  >
                    Import chart
                  </Button>
                  <Button
                    size="small"
                    disabled={busy || accounts.length === 0}
                    onClick={() => void loadSuggestions()}
                  >
                    Suggest GIFI codes
                  </Button>
                </>
              )}
            </Stack>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
              Export it from the client's bookkeeping package and upload it as it comes.
              Re-importing picks up new accounts and keeps the existing ones, so entries
              already posted keep pointing at the same account.
            </Typography>

            {accounts.length === 0 ? (
              <Alert severity="warning">
                No chart loaded. Until there is one, the AI invents account names from
                prior-year files, and nothing it produces can be reconciled to the
                client's ledger.
              </Alert>
            ) : (
              <TableContainer sx={{ maxHeight: 360 }}>
                <Table size="small" stickyHeader>
                  <TableHead>
                    <TableRow>
                      <TableCell>Code</TableCell>
                      <TableCell>Account</TableCell>
                      <TableCell>Type</TableCell>
                      <TableCell>GIFI</TableCell>
                      <TableCell>Tax role</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {accounts.map((account) => (
                      <TableRow key={account.id}>
                        <TableCell>{account.code}</TableCell>
                        <TableCell>{account.name}</TableCell>
                        <TableCell>{ACCOUNT_TYPE_LABEL[account.type]}</TableCell>
                        <TableCell sx={{ width: 110 }}>
                          {canManage ? (
                            <GifiCell account={account} onSave={patchAccount} />
                          ) : (
                            account.gifi_code || '—'
                          )}
                        </TableCell>
                        <TableCell sx={{ width: 210 }}>
                          {canManage ? (
                            <TextField
                              select
                              size="small"
                              fullWidth
                              variant="standard"
                              value={account.tax_role}
                              onChange={(event) =>
                                void patchAccount(account, {
                                  tax_role: event.target.value as TaxRole,
                                })
                              }
                            >
                              {TAX_ROLES.map((role) => (
                                <MenuItem key={role} value={role}>
                                  {role === 'none' ? 'None' : TAX_ROLE_LABEL[role]}
                                </MenuItem>
                              ))}
                            </TextField>
                          ) : account.tax_role === 'none' ? (
                            '—'
                          ) : (
                            <Chip
                              size="small"
                              variant="outlined"
                              label={TAX_ROLE_LABEL[account.tax_role]}
                            />
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
            )}
          </Paper>

          {/* --- The T2 inputs ---
              Both are scoped to the open period, because both are things you set up once
              a year and then leave alone. Named on screen so nobody edits last year's
              pools believing they are this year's. */}
          {openPeriod === null ? (
            <Alert severity="info">
              Open a fiscal period to set up CCA pools and record HST returns against it.
            </Alert>
          ) : (
            <>
              <Typography variant="overline" color="text.secondary">
                Tax setup — {openPeriod.label}
              </Typography>
              <CcaPools
                clientRef={selected}
                periodId={openPeriod.id}
                canManage={canManage}
                onError={(message) => (message ? setError(message) : setError(null))}
              />
              <HstReturns
                clientRef={selected}
                periodId={openPeriod.id}
                canManage={canManage}
                onError={(message) => (message ? setError(message) : setError(null))}
              />
            </>
          )}

          {/* --- Trial balance and the opening tie-out --- */}
          <Paper variant="outlined" sx={{ p: 3 }}>
            <Stack direction="row" alignItems="center" sx={{ mb: 1 }}>
              <Typography variant="h6" sx={{ flexGrow: 1 }}>
                Trial balance
              </Typography>
              {canManage && (
                <>
                  <input
                    ref={tbInput}
                    type="file"
                    hidden
                    accept=".csv,.xlsx,.xls"
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      if (file) void uploadTrialBalance(file, 'client');
                      event.target.value = '';
                    }}
                  />
                  <input
                    ref={openingInput}
                    type="file"
                    hidden
                    accept=".csv,.xlsx,.xls"
                    onChange={(event) => {
                      const file = event.target.files?.[0];
                      if (file) void uploadTrialBalance(file, 'opening');
                      event.target.value = '';
                    }}
                  />
                  <Stack direction="row" spacing={1}>
                    <Button
                      size="small"
                      variant="outlined"
                      disabled={busy}
                      onClick={() => openingInput.current?.click()}
                    >
                      Import opening
                    </Button>
                    <Button
                      size="small"
                      variant="outlined"
                      startIcon={<UploadFileIcon />}
                      disabled={busy}
                      onClick={() => tbInput.current?.click()}
                    >
                      Import client TB
                    </Button>
                  </Stack>
                </>
              )}
            </Stack>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
              The client's unadjusted balances at the year end. The adjusting entries this
              system prepares are added to them to produce the working trial balance in the
              Excel package. Import an <em>opening</em> balance only when the prior year is
              not held here.
            </Typography>

            {tie && (
              <Alert
                severity={!tie.checked ? 'info' : tie.agrees ? 'success' : 'error'}
                sx={{ mb: 2 }}
              >
                <AlertTitle>Opening balances</AlertTitle>
                {tie.summary}
                {tie.differences.length > 0 && (
                  <Table size="small" sx={{ mt: 1 }}>
                    <TableHead>
                      <TableRow>
                        <TableCell>Account</TableCell>
                        <TableCell align="right">Opening</TableCell>
                        <TableCell align="right">Prior close</TableCell>
                        <TableCell align="right">Difference</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {tie.differences.map((line) => (
                        <TableRow key={line.account_code}>
                          <TableCell>
                            {line.account_code} {line.account_name}
                          </TableCell>
                          <TableCell align="right">{formatMoney(line.opening)}</TableCell>
                          <TableCell align="right">
                            {formatMoney(line.prior_closing)}
                          </TableCell>
                          <TableCell align="right">{formatMoney(line.difference)}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </Alert>
            )}

            {trialBalance === null ? (
              <Alert severity="info">
                No client trial balance imported for the open period.
              </Alert>
            ) : (
              <>
                <Stack direction="row" spacing={2} alignItems="center" sx={{ mb: 1 }}>
                  <Typography variant="body2">
                    {trialBalance.line_count} accounts from{' '}
                    {trialBalance.source_filename || 'an upload'}
                  </Typography>
                  <Chip
                    size="small"
                    color={trialBalance.balances ? 'success' : 'error'}
                    label={
                      trialBalance.balances
                        ? 'Balances'
                        : `Out by ${formatMoney(trialBalance.out_by)}`
                    }
                  />
                </Stack>
                <Divider sx={{ mb: 1 }} />
                <TableContainer sx={{ maxHeight: 360 }}>
                  <Table size="small" stickyHeader>
                    <TableHead>
                      <TableRow>
                        <TableCell>Code</TableCell>
                        <TableCell>Account</TableCell>
                        <TableCell align="right">Debit</TableCell>
                        <TableCell align="right">Credit</TableCell>
                      </TableRow>
                    </TableHead>
                    <TableBody>
                      {trialBalance.lines.map((line) => (
                        <TableRow key={`${line.account_code}-${line.account_name}`}>
                          <TableCell>{line.account_code}</TableCell>
                          <TableCell>{line.account_name}</TableCell>
                          <TableCell align="right">{formatMoney(line.debit)}</TableCell>
                          <TableCell align="right">{formatMoney(line.credit)}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </TableContainer>
              </>
            )}
          </Paper>
        </Stack>
      )}

      <Dialog open={addingPeriod} onClose={() => setAddingPeriod(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Add a fiscal period</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {proposed?.reason && <Alert severity="info">{proposed.reason}</Alert>}
            <Typography variant="body2" color="text.secondary">
              Change these if this is a first year, a final year, or a year end that
              moved — the suggestion assumes a normal twelve months.
            </Typography>
            <TextField
              label="Start date"
              value={draftStart}
              onChange={(event) => setDraftStart(event.target.value)}
              placeholder="YYYY-MM-DD"
            />
            <TextField
              label="End date"
              value={draftEnd}
              onChange={(event) => setDraftEnd(event.target.value)}
              placeholder="YYYY-MM-DD"
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setAddingPeriod(false)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={busy || !draftStart || !draftEnd}
            onClick={() => void addPeriod()}
          >
            Add
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={locking !== null} onClose={() => setLocking(null)} maxWidth="sm" fullWidth>
        <DialogTitle>Lock {locking?.label}</DialogTitle>
        <DialogContent>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            Nothing posts into a locked period — not a person, and not an overnight run.
            Reopening it takes an administrator and is recorded.
          </Typography>
          <TextField
            fullWidth
            multiline
            minRows={2}
            label="Why is it being closed?"
            placeholder="e.g. T2 filed 2026-03-01."
            value={lockNote}
            onChange={(event) => setLockNote(event.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setLocking(null)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={busy}
            onClick={() => locking && void setLock(locking, true)}
          >
            Lock period
          </Button>
        </DialogActions>
      </Dialog>

      {/* --- GIFI suggestions ---
          Offered one at a time with a tick box each. The API takes an explicit
          account-to-code mapping rather than "apply all" for the same reason: the
          accountant agreeing to each one is the point of the step. */}
      <Dialog
        open={suggestions !== null}
        onClose={() => setSuggestions(null)}
        maxWidth="md"
        fullWidth
      >
        <DialogTitle>Suggested GIFI codes</DialogTitle>
        <DialogContent>
          {suggestions !== null && suggestions.length === 0 ? (
            <Alert severity="info">
              Nothing to suggest. Either every account already carries a code, or the
              names on the ones that do not are too unlike anything in the list to guess
              from — set those by hand.
            </Alert>
          ) : (
            <>
              <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                Matched on account name against a working subset of the CRA index. Tick
                the ones you agree with; anything left unticked is unchanged, and any
                four-digit code can still be typed straight into the table.
              </Typography>
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell padding="checkbox" />
                    <TableCell>Account</TableCell>
                    <TableCell>Suggested</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {(suggestions ?? []).map((suggestion) => (
                    <TableRow key={suggestion.account_id}>
                      <TableCell padding="checkbox">
                        <Checkbox
                          size="small"
                          checked={accepted[suggestion.account_id] ?? false}
                          onChange={(event) =>
                            setAccepted((current) => ({
                              ...current,
                              [suggestion.account_id]: event.target.checked,
                            }))
                          }
                        />
                      </TableCell>
                      <TableCell>
                        {suggestion.account_code} {suggestion.account_name}
                      </TableCell>
                      <TableCell>
                        <strong>{suggestion.suggested_code}</strong>{' '}
                        <Typography variant="caption" color="text.secondary">
                          {suggestion.suggested_label}
                        </Typography>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setSuggestions(null)}>Close</Button>
          <Button
            variant="contained"
            disabled={busy || Object.values(accepted).every((on) => !on)}
            onClick={() => void applySuggestions()}
          >
            Apply ticked
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
