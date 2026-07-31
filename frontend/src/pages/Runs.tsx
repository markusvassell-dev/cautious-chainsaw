import CancelIcon from '@mui/icons-material/Cancel';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  List,
  ListItem,
  ListItemIcon,
  ListItemText,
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
import { useCallback, useEffect, useState } from 'react';

import {
  api,
  FLAG_LABEL,
  formatConfidence,
  formatMoney,
  hasRole,
  type Account,
  type AIDecision,
  type BookkeepingRun,
  type JournalEntry,
  type JournalEntryEditResult,
  type ReviewFlag,
  type RunStatus,
  type WorkItem,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import EntryEditor from '../components/EntryEditor';
import RunTax from '../components/RunTax';
import RunYearEnd from '../components/RunYearEnd';
import PageHeader from '../components/PageHeader';

const STATUS: Record<RunStatus, { label: string; color: 'default' | 'info' | 'warning' | 'success' | 'error' }> = {
  queued: { label: 'Queued', color: 'default' },
  running: { label: 'Running', color: 'info' },
  needs_review: { label: 'Needs review', color: 'warning' },
  ready: { label: 'Ready', color: 'success' },
  failed: { label: 'Failed', color: 'error' },
  cancelled: { label: 'Rejected', color: 'default' },
};

export default function Runs() {
  const { user } = useAuth();
  const canManage = hasRole(user, 'reviewer');

  const [runs, setRuns] = useState<BookkeepingRun[]>([]);
  const [workItems, setWorkItems] = useState<WorkItem[]>([]);
  const [selectedRun, setSelectedRun] = useState<BookkeepingRun | null>(null);
  const [entries, setEntries] = useState<JournalEntry[]>([]);
  const [editing, setEditing] = useState<JournalEntry | null>(null);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [editWarnings, setEditWarnings] = useState<string[]>([]);
  const [decisions, setDecisions] = useState<AIDecision[]>([]);
  const [flags, setFlags] = useState<ReviewFlag[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [startOpen, setStartOpen] = useState(false);
  const [chosenWorkItem, setChosenWorkItem] = useState<number | ''>('');
  const [resolving, setResolving] = useState<ReviewFlag | null>(null);
  const [resolution, setResolution] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [foundRuns, foundItems] = await Promise.all([
        api.get<BookkeepingRun[]>('/api/runs'),
        api.get<WorkItem[]>('/api/work-items'),
      ]);
      setRuns(foundRuns);
      setWorkItems(foundItems);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load runs');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const openRun = useCallback(async (run: BookkeepingRun) => {
    setSelectedRun(run);
    try {
      const [foundEntries, foundDecisions, foundFlags, chart] = await Promise.all([
        api.get<JournalEntry[]>(`/api/runs/${run.id}/journal-entries`),
        api.get<AIDecision[]>(`/api/runs/${run.id}/decisions`),
        api.get<ReviewFlag[]>(`/api/runs/${run.id}/flags`),
        // The chart is what the correction dialog offers instead of a free-text box.
        // A client with no chart yet is fine — the field falls back to plain text.
        api
          .get<Account[]>(`/api/clients/${encodeURIComponent(run.client_ref)}/accounts`)
          .catch(() => [] as Account[]),
      ]);
      setEntries(foundEntries);
      setDecisions(foundDecisions);
      setFlags(foundFlags);
      setAccounts(chart);
      setEditWarnings([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load this run');
    }
  }, []);

  async function startRun() {
    if (chosenWorkItem === '') return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const run = await api.post<BookkeepingRun>('/api/runs', { work_item_id: chosenWorkItem });
      setNotice(
        `Run ${run.id} finished with ${run.entry_count} entry/entries and ` +
          `${run.open_flag_count} open flag(s).`,
      );
      setStartOpen(false);
      await load();
      await openRun(run);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The run could not be started');
    } finally {
      setBusy(false);
    }
  }

  async function decide(run: BookkeepingRun, approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      const updated = await api.post<BookkeepingRun>(`/api/runs/${run.id}/decision`, {
        approve,
      });
      setNotice(approve ? `Run ${run.id} approved.` : `Run ${run.id} rejected.`);
      setSelectedRun(updated);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not record that decision');
    } finally {
      setBusy(false);
    }
  }

  async function reviewEntry(entry: JournalEntry, approve: boolean) {
    try {
      await api.post<JournalEntry>(`/api/journal-entries/${entry.id}/review`, { approve });
      if (selectedRun) await openRun(selectedRun);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not review that entry');
    }
  }

  async function submitResolution(dismiss: boolean) {
    if (!resolving || !resolution.trim()) return;
    try {
      await api.post<ReviewFlag>(`/api/flags/${resolving.id}/resolve`, {
        resolution,
        dismiss,
      });
      setResolving(null);
      setResolution('');
      if (selectedRun) {
        await openRun(selectedRun);
        await load();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not resolve that flag');
    }
  }

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', py: 8 }}>
        <CircularProgress />
      </Box>
    );
  }

  const openFlags = flags.filter((flag) => flag.status === 'open');
  const blockingOpen = openFlags.filter((flag) => flag.is_blocking);

  return (
    <Box>
      <PageHeader
        title="AI bookkeeping runs"
        description="Each processing run, the evidence behind it, and everything it was unsure about."
        action={
          canManage && (
            <Button
              variant="contained"
              startIcon={<PlayArrowIcon />}
              onClick={() => setStartOpen(true)}
            >
              Run now
            </Button>
          )
        }
      />

      <Alert severity="info" sx={{ mb: 3 }}>
        <AlertTitle>Flags stay inside the firm</AlertTitle>
        Everything on this page is internal. Clients only ever receive missing-document
        requests, and only after a member of staff has reviewed and sent them.
      </Alert>

      {error && (
        <Alert severity="error" sx={{ mb: 3 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}
      {notice && (
        <Alert severity="success" sx={{ mb: 3 }} onClose={() => setNotice(null)}>
          {notice}
        </Alert>
      )}

      {runs.length === 0 ? (
        <Alert severity="info">
          No runs yet. Once a work item has documents and a prior-year baseline, press{' '}
          <strong>Run now</strong>.
        </Alert>
      ) : (
        <TableContainer component={Paper} variant="outlined" sx={{ mb: 3 }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600 }}>Run</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Client</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Status</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Entries</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Flags</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Confidence</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Started</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {runs.map((run) => (
                <TableRow
                  key={run.id}
                  hover
                  selected={selectedRun?.id === run.id}
                  sx={{ cursor: 'pointer' }}
                  onClick={() => void openRun(run)}
                >
                  <TableCell>
                    <Typography variant="body2">#{run.id}</Typography>
                    <Typography variant="caption" color="text.secondary">
                      {run.work_item_title}
                    </Typography>
                  </TableCell>
                  <TableCell>{run.client_name || run.client_ref || '—'}</TableCell>
                  <TableCell>
                    <Chip
                      size="small"
                      label={STATUS[run.status].label}
                      color={STATUS[run.status].color}
                    />
                  </TableCell>
                  <TableCell>{run.entry_count}</TableCell>
                  <TableCell>
                    {run.open_flag_count === 0 ? (
                      '—'
                    ) : (
                      <Chip
                        size="small"
                        color={run.blocking_flag_count > 0 ? 'error' : 'warning'}
                        label={`${run.open_flag_count} open`}
                      />
                    )}
                  </TableCell>
                  <TableCell>{formatConfidence(run.average_confidence)}</TableCell>
                  <TableCell>
                    <Typography variant="caption">
                      {new Date(run.started_at).toLocaleString()}
                    </Typography>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      {selectedRun && (
        <Paper variant="outlined" sx={{ p: 3 }}>
          <Stack direction="row" justifyContent="space-between" alignItems="flex-start">
            <Box>
              <Typography variant="h6">Run #{selectedRun.id}</Typography>
              <Typography variant="body2" color="text.secondary">
                {selectedRun.work_item_title} · {selectedRun.model} ·{' '}
                {selectedRun.duration_seconds
                  ? `${Math.round(selectedRun.duration_seconds)}s`
                  : 'in progress'}
              </Typography>
            </Box>
            {canManage && (
              <Stack direction="row" spacing={1}>
                <Tooltip
                  title={
                    blockingOpen.length > 0
                      ? `${blockingOpen.length} blocking flag(s) must be resolved first`
                      : 'Approve this run for upload'
                  }
                >
                  <span>
                    <Button
                      variant="contained"
                      startIcon={<CheckCircleIcon />}
                      disabled={busy || blockingOpen.length > 0}
                      onClick={() => void decide(selectedRun, true)}
                    >
                      Approve
                    </Button>
                  </span>
                </Tooltip>
                <Button
                  color="error"
                  startIcon={<CancelIcon />}
                  disabled={busy}
                  onClick={() => void decide(selectedRun, false)}
                >
                  Reject
                </Button>
              </Stack>
            )}
          </Stack>

          {selectedRun.error && (
            <Alert severity="error" sx={{ mt: 2 }}>
              {selectedRun.error}
            </Alert>
          )}

          {selectedRun.summary && (
            <Alert severity="info" sx={{ mt: 2 }}>
              {selectedRun.summary}
            </Alert>
          )}

          <Typography variant="body2" color="text.secondary" sx={{ mt: 2 }}>
            <strong>Baseline:</strong> {selectedRun.baseline_reason}
          </Typography>
          <Typography variant="body2" color="text.secondary">
            {selectedRun.documents_considered} current-year document(s),{' '}
            {selectedRun.prior_year_documents} prior-year,{' '}
            {selectedRun.documents_unreadable} unreadable.
          </Typography>

          <Divider sx={{ my: 2 }} />

          <Box sx={{ mb: 2 }}>
            <RunYearEnd
              run={selectedRun}
              canManage={canManage}
              onEntriesChanged={() => void openRun(selectedRun)}
            />
          </Box>

          <Box sx={{ mb: 2 }}>
            <RunTax run={selectedRun} canManage={canManage} />
          </Box>

          <Accordion defaultExpanded={openFlags.length > 0}>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}>
              <Typography sx={{ fontWeight: 600 }}>
                Internal flags ({openFlags.length} open)
              </Typography>
            </AccordionSummary>
            <AccordionDetails>
              {flags.length === 0 ? (
                <Typography variant="body2" color="text.secondary">
                  Nothing was flagged.
                </Typography>
              ) : (
                <Stack spacing={1.5}>
                  {flags.map((flag) => (
                    <Paper key={flag.id} variant="outlined" sx={{ p: 2 }}>
                      <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 0.5 }}>
                        <Chip size="small" label={FLAG_LABEL[flag.kind]} />
                        {flag.is_blocking && (
                          <Chip size="small" color="error" label="Blocks upload" />
                        )}
                        {flag.status !== 'open' && (
                          <Chip size="small" variant="outlined" label={flag.status} />
                        )}
                        {flag.confidence && (
                          <Typography variant="caption" color="text.secondary">
                            confidence {formatConfidence(flag.confidence)}
                          </Typography>
                        )}
                      </Stack>
                      <Typography variant="subtitle2">{flag.title}</Typography>
                      <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>
                        {flag.detail}
                      </Typography>
                      {flag.suggestion && (
                        <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
                          Suggested: {flag.suggestion}
                        </Typography>
                      )}
                      {flag.status !== 'open' ? (
                        <Typography variant="caption" color="text.secondary">
                          {flag.status} by {flag.resolved_by_email} — {flag.resolution}
                        </Typography>
                      ) : (
                        canManage && (
                          <Button
                            size="small"
                            sx={{ mt: 1 }}
                            onClick={() => {
                              setResolving(flag);
                              setResolution('');
                            }}
                          >
                            Resolve
                          </Button>
                        )
                      )}
                    </Paper>
                  ))}
                </Stack>
              )}
            </AccordionDetails>
          </Accordion>

          <Accordion>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}>
              <Typography sx={{ fontWeight: 600 }}>
                Journal entries ({entries.length})
              </Typography>
            </AccordionSummary>
            <AccordionDetails>
              {editWarnings.length > 0 && (
                <Alert
                  severity="warning"
                  sx={{ mb: 2 }}
                  onClose={() => setEditWarnings([])}
                >
                  <AlertTitle>The correction was saved</AlertTitle>
                  <ul style={{ margin: 0, paddingLeft: '1.2rem' }}>
                    {editWarnings.map((warning) => (
                      <li key={warning}>{warning}</li>
                    ))}
                  </ul>
                </Alert>
              )}
              {entries.length === 0 ? (
                <Typography variant="body2" color="text.secondary">
                  No entries were prepared.
                </Typography>
              ) : (
                <Stack spacing={2}>
                  {entries.map((entry) => (
                    <Paper key={entry.id} variant="outlined" sx={{ p: 2 }}>
                      <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }}>
                        <Typography variant="subtitle2">{entry.entry_date}</Typography>
                        <Typography variant="body2">{entry.memo}</Typography>
                        <Chip
                          size="small"
                          color={entry.balances ? 'success' : 'error'}
                          label={entry.balances ? 'Balances' : 'Does not balance'}
                        />
                        <Chip
                          size="small"
                          variant="outlined"
                          label={`confidence ${formatConfidence(entry.confidence)}`}
                        />
                        <Chip size="small" variant="outlined" label={entry.review_status} />
                        {entry.was_edited && (
                          <Tooltip
                            title={
                              entry.edit_note
                                ? `${entry.edited_by_email ?? 'Someone'}: ${entry.edit_note}`
                                : `Corrected by ${entry.edited_by_email ?? 'a reviewer'}`
                            }
                          >
                            <Chip size="small" color="secondary" label="corrected" />
                          </Tooltip>
                        )}
                      </Stack>
                      <Table size="small">
                        <TableHead>
                          <TableRow>
                            <TableCell>Account</TableCell>
                            <TableCell>Code</TableCell>
                            <TableCell align="right">Debit</TableCell>
                            <TableCell align="right">Credit</TableCell>
                            <TableCell>Description</TableCell>
                          </TableRow>
                        </TableHead>
                        <TableBody>
                          {entry.lines.map((line) => (
                            <TableRow key={line.id}>
                              <TableCell>{line.account_name}</TableCell>
                              <TableCell>{line.account_code || '—'}</TableCell>
                              <TableCell align="right">{formatMoney(line.debit)}</TableCell>
                              <TableCell align="right">{formatMoney(line.credit)}</TableCell>
                              <TableCell>{line.description}</TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                      <Typography variant="caption" color="text.secondary">
                        Source: {entry.source_document_name || 'not cited'}
                      </Typography>
                      {canManage && (
                        <Stack direction="row" spacing={1} sx={{ mt: 1 }}>
                          {entry.review_status === 'pending' && (
                            <>
                              <Button size="small" onClick={() => void reviewEntry(entry, true)}>
                                Approve entry
                              </Button>
                              <Button
                                size="small"
                                color="error"
                                onClick={() => void reviewEntry(entry, false)}
                              >
                                Reject
                              </Button>
                            </>
                          )}
                          {/* Available whatever the review status: correcting an entry
                              somebody approved is exactly when this is needed most, and
                              the server returns it to pending. */}
                          <Button size="small" onClick={() => setEditing(entry)}>
                            Correct
                          </Button>
                        </Stack>
                      )}
                      {entry.was_edited && entry.original_proposal && (
                        <Typography
                          variant="caption"
                          color="text.secondary"
                          sx={{ display: 'block', mt: 1 }}
                        >
                          The AI originally proposed{' '}
                          {(entry.original_proposal.lines as { account_name: string }[] | undefined)
                            ?.map((line) => line.account_name)
                            .join(', ') || 'a different entry'}
                          .
                        </Typography>
                      )}
                    </Paper>
                  ))}
                </Stack>
              )}
            </AccordionDetails>
          </Accordion>

          <Accordion>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}>
              <Typography sx={{ fontWeight: 600 }}>
                AI decision log ({decisions.length})
              </Typography>
            </AccordionSummary>
            <AccordionDetails>
              <TableContainer>
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell sx={{ fontWeight: 600 }}>Subject</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Decision</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Basis</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Source</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Confidence</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Origin</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {decisions.map((decision) => (
                      <TableRow key={decision.id}>
                        <TableCell>{decision.subject}</TableCell>
                        <TableCell>
                          <Typography variant="body2">{decision.decision}</Typography>
                          {decision.reasoning && (
                            <Typography variant="caption" color="text.secondary">
                              {decision.reasoning}
                            </Typography>
                          )}
                        </TableCell>
                        <TableCell>{decision.basis || '—'}</TableCell>
                        <TableCell>{decision.source_document_name || '—'}</TableCell>
                        <TableCell>{formatConfidence(decision.confidence)}</TableCell>
                        <TableCell>
                          <Chip
                            size="small"
                            variant="outlined"
                            label={decision.origin.replace('_', ' ')}
                          />
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
            </AccordionDetails>
          </Accordion>

          <Accordion>
            <AccordionSummary expandIcon={<ExpandMoreIcon />}>
              <Typography sx={{ fontWeight: 600 }}>Validation checks</Typography>
            </AccordionSummary>
            <AccordionDetails>
              <List dense>
                {(selectedRun.validation.checks ?? []).map((check) => (
                  <ListItem key={check.check}>
                    <ListItemIcon>
                      {check.passed ? (
                        <CheckCircleIcon color="success" fontSize="small" />
                      ) : (
                        <CancelIcon color="error" fontSize="small" />
                      )}
                    </ListItemIcon>
                    <ListItemText primary={check.check} secondary={check.detail} />
                  </ListItem>
                ))}
              </List>
            </AccordionDetails>
          </Accordion>
        </Paper>
      )}

      <Dialog open={startOpen} onClose={() => setStartOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>Run bookkeeping now</DialogTitle>
        <DialogContent>
          <TextField
            select
            fullWidth
            label="Work item"
            sx={{ mt: 1 }}
            value={chosenWorkItem}
            onChange={(event) => setChosenWorkItem(Number(event.target.value))}
          >
            {workItems.map((item) => (
              <MenuItem key={item.id} value={item.id}>
                {item.title} — {item.client_name || item.client_ref}
              </MenuItem>
            ))}
          </TextField>
          <Typography variant="caption" color="text.secondary">
            This runs synchronously and can take several minutes.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setStartOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={busy || chosenWorkItem === ''}
            onClick={() => void startRun()}
          >
            {busy ? 'Running…' : 'Start'}
          </Button>
        </DialogActions>
      </Dialog>

      <Dialog open={resolving !== null} onClose={() => setResolving(null)} fullWidth maxWidth="sm">
        <DialogTitle>Resolve flag</DialogTitle>
        <DialogContent>
          <Typography variant="subtitle2" gutterBottom>
            {resolving?.title}
          </Typography>
          <TextField
            fullWidth
            multiline
            minRows={3}
            label="What did you do about it?"
            helperText="Required. A dismissal with no reason is indistinguishable from nobody looking."
            value={resolution}
            onChange={(event) => setResolution(event.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setResolving(null)}>Cancel</Button>
          <Button disabled={!resolution.trim()} onClick={() => void submitResolution(true)}>
            Dismiss
          </Button>
          <Button
            variant="contained"
            disabled={!resolution.trim()}
            onClick={() => void submitResolution(false)}
          >
            Resolve
          </Button>
        </DialogActions>
      </Dialog>

      {editing && (
        <EntryEditor
          entry={editing}
          accounts={accounts}
          onClose={() => setEditing(null)}
          onSaved={(result: JournalEntryEditResult) => {
            setEntries((current) =>
              current.map((entry) => (entry.id === result.entry.id ? result.entry : entry)),
            );
            setEditWarnings(result.warnings);
            setEditing(null);
            // A correction can change the run's verdict, because the gate is recomputed
            // from the entries. Refresh just this run — reloading the whole list would
            // re-render the panel and collapse the section being worked in.
            if (selectedRun) {
              void api
                .get<BookkeepingRun>(`/api/runs/${selectedRun.id}`)
                .then((fresh) => {
                  setSelectedRun(fresh);
                  setRuns((current) =>
                    current.map((run) => (run.id === fresh.id ? fresh : run)),
                  );
                })
                .catch(() => undefined);
            }
          }}
        />
      )}
    </Box>
  );
}
