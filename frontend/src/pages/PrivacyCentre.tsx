import DeleteForeverIcon from '@mui/icons-material/DeleteForever';
import DownloadIcon from '@mui/icons-material/Download';
import WarningAmberIcon from '@mui/icons-material/WarningAmber';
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
  FormControlLabel,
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
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import {
  api,
  DELETION_SCOPE_LABEL,
  formatBytes,
  hasRole,
  type DeletionPlan,
  type DeletionRecord,
  type DeletionScope,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

export default function PrivacyCentre() {
  const { user } = useAuth();
  const isAdmin = hasRole(user, 'admin');

  const [scope, setScope] = useState<DeletionScope>('client');
  const [target, setTarget] = useState('');
  const [plan, setPlan] = useState<DeletionPlan | null>(null);
  const [records, setRecords] = useState<DeletionRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [reason, setReason] = useState('');
  const [includeFirmWide, setIncludeFirmWide] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setRecords(await api.get<DeletionRecord[]>('/api/privacy/deletions'));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the deletion history');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function preview() {
    if (!target.trim()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    setPlan(null);
    try {
      setPlan(
        await api.post<DeletionPlan>('/api/privacy/deletions/preview', {
          scope,
          target: target.trim(),
        }),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not work out what that covers');
    } finally {
      setBusy(false);
    }
  }

  async function execute() {
    if (!plan || reason.trim().length < 3) return;
    setBusy(true);
    setError(null);
    try {
      const record = await api.post<DeletionRecord>('/api/privacy/deletions', {
        scope: plan.scope,
        target: plan.target,
        reason: reason.trim(),
        include_firm_wide_rules: includeFirmWide,
        confirm_documents: plan.documents,
        confirm_runs: plan.runs,
      });
      setNotice(
        `Deleted. ${record.documents_purged} document(s) purged, ` +
          `${record.runs_deleted} run(s) removed. Record #${record.id} is kept permanently.`,
      );
      setConfirmOpen(false);
      setPlan(null);
      setReason('');
      setTarget('');
      setIncludeFirmWide(false);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The deletion failed');
      setConfirmOpen(false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Box>
      <PageHeader
        title="Deletion & privacy centre"
        description="Remove stored work for a privacy request or a mistake, and export the audit history."
      />

      <Alert severity="error" icon={<WarningAmberIcon />} sx={{ mb: 3 }}>
        <AlertTitle>Deletion cannot be undone</AlertTitle>
        The stored files are purged from disk. What survives is a permanent record that the
        deletion happened — its scope, its counts, who asked and why — and the audit trail.
        A package already uploaded to Karbon is not removed from the client&rsquo;s Karbon
        file; that has to be done there.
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

      <Paper variant="outlined" sx={{ p: 3, mb: 3 }}>
        <Typography variant="h6" gutterBottom>
          Export the audit history
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          The full record of who did what. The export is itself recorded in the trail.
        </Typography>
        <Stack direction="row" spacing={1}>
          <Button
            startIcon={<DownloadIcon />}
            variant="outlined"
            onClick={() =>
              void api
                .download(
                  '/api/privacy/audit-export?fmt=csv',
                  `audit-${new Date().toISOString().slice(0, 10)}.csv`,
                )
                .catch((err) =>
                  setError(err instanceof Error ? err.message : 'Export failed'),
                )
            }
          >
            CSV
          </Button>
          <Button
            startIcon={<DownloadIcon />}
            variant="outlined"
            onClick={() =>
              void api
                .download(
                  '/api/privacy/audit-export?fmt=json',
                  `audit-${new Date().toISOString().slice(0, 10)}.json`,
                )
                .catch((err) =>
                  setError(err instanceof Error ? err.message : 'Export failed'),
                )
            }
          >
            JSON
          </Button>
        </Stack>
      </Paper>

      {isAdmin ? (
        <Paper variant="outlined" sx={{ p: 3, mb: 3 }}>
          <Typography variant="h6" gutterBottom>
            Delete stored work
          </Typography>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            Check what it covers first. Nothing is removed until you confirm the figures.
          </Typography>

          <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} sx={{ mb: 2 }}>
            <TextField
              select
              label="Scope"
              value={scope}
              sx={{ minWidth: 340 }}
              onChange={(event) => {
                setScope(event.target.value as DeletionScope);
                setPlan(null);
              }}
            >
              {(Object.keys(DELETION_SCOPE_LABEL) as DeletionScope[]).map((option) => (
                <MenuItem key={option} value={option}>
                  {DELETION_SCOPE_LABEL[option]}
                </MenuItem>
              ))}
            </TextField>
            <TextField
              label={
                scope === 'client'
                  ? 'Client reference'
                  : scope === 'work_item'
                    ? 'Work item key'
                    : scope === 'run'
                      ? 'Run number'
                      : 'Document number'
              }
              value={target}
              sx={{ minWidth: 260 }}
              onChange={(event) => {
                setTarget(event.target.value);
                setPlan(null);
              }}
            />
            <Button
              variant="outlined"
              disabled={busy || !target.trim()}
              onClick={() => void preview()}
              sx={{ alignSelf: { md: 'center' } }}
            >
              Check what this covers
            </Button>
          </Stack>

          {plan && (
            <Paper variant="outlined" sx={{ p: 2, bgcolor: 'action.hover' }}>
              <Typography variant="subtitle1" gutterBottom>
                {plan.target_label}
              </Typography>

              {plan.is_empty ? (
                <Alert severity="info">Nothing is stored for that.</Alert>
              ) : (
                <>
                  <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap sx={{ mb: 2 }}>
                    <Chip
                      label={`${plan.documents} document(s) — ${formatBytes(plan.document_bytes)}`}
                      color={plan.documents > 0 ? 'error' : 'default'}
                    />
                    <Chip label={`${plan.runs} run(s)`} />
                    <Chip label={`${plan.journal_entries} journal entries`} />
                    <Chip label={`${plan.decisions} AI decisions`} />
                    <Chip label={`${plan.flags} flags`} />
                    <Chip label={`${plan.outputs} Excel package(s)`} />
                    <Chip label={`${plan.client_requests} missing-info request(s)`} />
                    <Chip label={`${plan.rules} learned rule(s)`} />
                  </Stack>

                  {plan.notes.map((note) => (
                    <Alert severity="warning" key={note} sx={{ mb: 1 }}>
                      {note}
                    </Alert>
                  ))}

                  {plan.firm_wide_rules.length > 0 && (
                    <FormControlLabel
                      control={
                        <Checkbox
                          checked={includeFirmWide}
                          onChange={(event) => setIncludeFirmWide(event.target.checked)}
                        />
                      }
                      label={`Also delete the ${plan.firm_wide_rules.length} firm-wide rule(s) — this changes how other clients are booked`}
                    />
                  )}

                  <Box sx={{ mt: 2 }}>
                    <Button
                      variant="contained"
                      color="error"
                      startIcon={<DeleteForeverIcon />}
                      onClick={() => setConfirmOpen(true)}
                    >
                      Delete this permanently
                    </Button>
                  </Box>
                </>
              )}
            </Paper>
          )}
        </Paper>
      ) : (
        <Alert severity="info" sx={{ mb: 3 }}>
          Deleting stored work is an admin action. The history below is readable by any
          reviewer, so a privacy request can be checked by someone other than the person
          who carried it out.
        </Alert>
      )}

      <Divider sx={{ my: 3 }} />

      <Typography variant="h6" gutterBottom>
        What has been deleted
      </Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        These records are permanent — they are what proves a request was honoured.
      </Typography>

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
          <CircularProgress />
        </Box>
      ) : records.length === 0 ? (
        <Alert severity="info">Nothing has been deleted.</Alert>
      ) : (
        <TableContainer component={Paper} variant="outlined">
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600 }}>What</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Removed</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Reason</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>By</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>When</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {records.map((record) => (
                <TableRow key={record.id} hover>
                  <TableCell>
                    <Typography variant="body2">{record.target_label}</Typography>
                    <Typography variant="caption" color="text.secondary">
                      {record.scope.replace('_', ' ')} · {record.target}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Typography variant="body2">
                      {record.documents_purged} file(s), {formatBytes(record.bytes_purged)}
                    </Typography>
                    <Typography variant="caption" color="text.secondary">
                      {record.runs_deleted} run(s), {record.outputs_deleted} package(s),{' '}
                      {record.rules_deleted} rule(s)
                      {record.rules_retained > 0 &&
                        ` · ${record.rules_retained} firm-wide rule(s) kept`}
                    </Typography>
                    {record.warnings.map((warning) => (
                      <Typography key={warning} variant="caption" color="error" display="block">
                        {warning}
                      </Typography>
                    ))}
                  </TableCell>
                  <TableCell>{record.reason}</TableCell>
                  <TableCell>{record.requested_by_email}</TableCell>
                  <TableCell>
                    <Typography variant="caption">
                      {new Date(record.requested_at).toLocaleString()}
                    </Typography>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      <Dialog open={confirmOpen} onClose={() => setConfirmOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>Delete {plan?.target_label}?</DialogTitle>
        <DialogContent>
          <Alert severity="error" sx={{ mb: 2 }}>
            This removes {plan?.documents} document(s), {plan?.runs} run(s) and{' '}
            {plan?.outputs} generated package(s) from disk. It cannot be undone.
          </Alert>
          <TextField
            fullWidth
            multiline
            minRows={3}
            label="Why is this being deleted?"
            helperText="Required, and kept permanently in the deletion record."
            value={reason}
            onChange={(event) => setReason(event.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            color="error"
            disabled={busy || reason.trim().length < 3}
            onClick={() => void execute()}
          >
            {busy ? 'Deleting…' : 'Delete permanently'}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
