import CancelIcon from '@mui/icons-material/Cancel';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import CloudUploadIcon from '@mui/icons-material/CloudUpload';
import DescriptionIcon from '@mui/icons-material/Description';
import DownloadIcon from '@mui/icons-material/Download';
import {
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
  formatBytes,
  hasRole,
  type BookkeepingRun,
  type OutputPackage,
  type OutputState,
  type UploadState,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const STATE: Record<OutputState, { label: string; color: 'default' | 'success' | 'error' }> = {
  generated: { label: 'Generated', color: 'default' },
  approved: { label: 'Approved', color: 'success' },
  rejected: { label: 'Rejected', color: 'error' },
  superseded: { label: 'Superseded', color: 'default' },
};

const UPLOAD: Record<UploadState, { label: string; color: 'default' | 'success' | 'error' | 'warning' }> = {
  not_attempted: { label: 'Not uploaded', color: 'default' },
  uploaded: { label: 'In Karbon', color: 'success' },
  failed: { label: 'Upload failed', color: 'error' },
  unsupported: { label: 'Karbon cannot accept it', color: 'warning' },
};

export default function Outputs() {
  const { user } = useAuth();
  const canManage = hasRole(user, 'reviewer');

  const [packages, setPackages] = useState<OutputPackage[]>([]);
  const [runs, setRuns] = useState<BookkeepingRun[]>([]);
  const [selected, setSelected] = useState<OutputPackage | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [generateOpen, setGenerateOpen] = useState(false);
  const [chosenRun, setChosenRun] = useState<number | ''>('');

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [foundPackages, foundRuns] = await Promise.all([
        api.get<OutputPackage[]>('/api/outputs'),
        api.get<BookkeepingRun[]>('/api/runs'),
      ]);
      setPackages(foundPackages);
      setRuns(foundRuns.filter((run) => !['queued', 'running', 'failed'].includes(run.status)));
      if (selected) {
        setSelected(foundPackages.find((item) => item.id === selected.id) ?? null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load packages');
    } finally {
      setLoading(false);
    }
    // `selected` is deliberately not a dependency: including it would re-fetch on every
    // selection change, and the refresh above already keeps the open package current.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function generate() {
    if (chosenRun === '') return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const created = await api.post<OutputPackage>('/api/outputs', { run_id: chosenRun });
      setNotice(
        created.validation_passed
          ? `Generated ${created.filename}. It passed validation.`
          : `Generated ${created.filename}, but it does not pass validation — open it to see why.`,
      );
      setGenerateOpen(false);
      setSelected(created);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not generate the package');
    } finally {
      setBusy(false);
    }
  }

  async function decide(pkg: OutputPackage, approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      const updated = await api.post<OutputPackage>(`/api/outputs/${pkg.id}/decision`, {
        approve,
      });
      setSelected(updated);
      setNotice(approve ? 'Package approved.' : 'Package rejected.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not record that decision');
    } finally {
      setBusy(false);
    }
  }

  async function upload(pkg: OutputPackage) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await api.post<OutputPackage>(`/api/outputs/${pkg.id}/upload`);
      setSelected(updated);
      setNotice(`Uploaded to the Karbon work item ${updated.work_item_ref}.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The upload failed');
      await load();
    } finally {
      setBusy(false);
    }
  }

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', py: 8 }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Box>
      <PageHeader
        title="Generated Excel outputs"
        description="Completed bookkeeping packages, their validation, and their return to Karbon."
        action={
          canManage && (
            <Button
              variant="contained"
              startIcon={<DescriptionIcon />}
              onClick={() => setGenerateOpen(true)}
            >
              Generate
            </Button>
          )
        }
      />

      <Alert severity="warning" sx={{ mb: 3 }}>
        <AlertTitle>Uploading writes to the client&rsquo;s Karbon file</AlertTitle>
        This is the only action in the application a client can see. The validation gate is
        re-checked at the moment you press upload, not when the package was generated.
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

      {packages.length === 0 ? (
        <Alert severity="info">
          No packages yet. Finish a bookkeeping run, then press <strong>Generate</strong>.
        </Alert>
      ) : (
        <TableContainer component={Paper} variant="outlined" sx={{ mb: 3 }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600 }}>Package</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Client</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Validation</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>State</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Karbon</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Generated</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 60 }} />
              </TableRow>
            </TableHead>
            <TableBody>
              {packages.map((pkg) => (
                <TableRow
                  key={pkg.id}
                  hover
                  selected={selected?.id === pkg.id}
                  sx={{ cursor: 'pointer' }}
                  onClick={() => setSelected(pkg)}
                >
                  <TableCell>
                    <Typography variant="body2">{pkg.filename}</Typography>
                    <Typography variant="caption" color="text.secondary">
                      run #{pkg.run_id} · {formatBytes(pkg.size_bytes)}
                    </Typography>
                  </TableCell>
                  <TableCell>{pkg.client_name || pkg.client_ref || '—'}</TableCell>
                  <TableCell>
                    <Chip
                      size="small"
                      color={pkg.validation_passed ? 'success' : 'error'}
                      label={pkg.validation_passed ? 'Passed' : 'Failed'}
                    />
                  </TableCell>
                  <TableCell>
                    <Chip size="small" label={STATE[pkg.state].label} color={STATE[pkg.state].color} />
                  </TableCell>
                  <TableCell>
                    <Chip
                      size="small"
                      variant="outlined"
                      label={UPLOAD[pkg.upload_state].label}
                      color={UPLOAD[pkg.upload_state].color}
                    />
                  </TableCell>
                  <TableCell>
                    <Typography variant="caption">
                      {new Date(pkg.generated_at).toLocaleString()}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Tooltip title="Download the workbook">
                      <Button
                        size="small"
                        onClick={(event) => {
                          event.stopPropagation();
                          void api
                            .download(`/api/outputs/${pkg.id}/content`, pkg.filename)
                            .catch((err) =>
                              setError(err instanceof Error ? err.message : 'Download failed'),
                            );
                        }}
                      >
                        <DownloadIcon fontSize="small" />
                      </Button>
                    </Tooltip>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      {selected && (
        <Paper variant="outlined" sx={{ p: 3 }}>
          <Stack direction="row" justifyContent="space-between" alignItems="flex-start">
            <Box>
              <Typography variant="h6">{selected.filename}</Typography>
              <Typography variant="body2" color="text.secondary">
                Run #{selected.run_id} · {formatBytes(selected.size_bytes)} · generated{' '}
                {new Date(selected.generated_at).toLocaleString()}
                {selected.generated_by_email && ` by ${selected.generated_by_email}`}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                SHA-256 {selected.sha256.slice(0, 16)}…
              </Typography>
            </Box>
            <Stack direction="row" spacing={1}>
              <Button
                startIcon={<DownloadIcon />}
                onClick={() =>
                  void api
                    .download(`/api/outputs/${selected.id}/content`, selected.filename)
                    .catch((err) =>
                      setError(err instanceof Error ? err.message : 'Download failed'),
                    )
                }
              >
                Download
              </Button>
              {canManage && selected.state === 'generated' && (
                <>
                  <Tooltip
                    title={
                      selected.validation_passed
                        ? 'Approve this package for upload'
                        : 'Validation must pass before it can be approved'
                    }
                  >
                    <span>
                      <Button
                        variant="contained"
                        startIcon={<CheckCircleIcon />}
                        disabled={busy || !selected.validation_passed}
                        onClick={() => void decide(selected, true)}
                      >
                        Approve
                      </Button>
                    </span>
                  </Tooltip>
                  <Button
                    color="error"
                    startIcon={<CancelIcon />}
                    disabled={busy}
                    onClick={() => void decide(selected, false)}
                  >
                    Reject
                  </Button>
                </>
              )}
              {canManage && selected.upload_state !== 'uploaded' && (
                <Tooltip
                  title={
                    selected.blocked_reasons.length > 0
                      ? selected.blocked_reasons.join(' ')
                      : 'Send this package to the Karbon work item'
                  }
                >
                  <span>
                    <Button
                      variant="contained"
                      color="secondary"
                      startIcon={<CloudUploadIcon />}
                      disabled={busy || selected.blocked_reasons.length > 0}
                      onClick={() => void upload(selected)}
                    >
                      Upload to Karbon
                    </Button>
                  </span>
                </Tooltip>
              )}
            </Stack>
          </Stack>

          {selected.upload_state === 'uploaded' && (
            <Alert severity="success" sx={{ mt: 2 }}>
              Uploaded to Karbon work item {selected.work_item_ref}
              {selected.karbon_document_id && ` as document ${selected.karbon_document_id}`}
              {selected.uploaded_at && ` on ${new Date(selected.uploaded_at).toLocaleString()}`}
              {selected.uploaded_by_email && ` by ${selected.uploaded_by_email}`}.
            </Alert>
          )}

          {selected.upload_error && (
            <Alert severity={selected.upload_state === 'unsupported' ? 'warning' : 'error'} sx={{ mt: 2 }}>
              <AlertTitle>
                {selected.upload_state === 'unsupported'
                  ? 'Karbon did not accept the upload'
                  : 'The upload failed'}
              </AlertTitle>
              {selected.upload_error}
            </Alert>
          )}

          {selected.blocked_reasons.length > 0 && (
            <Alert severity="warning" sx={{ mt: 2 }}>
              <AlertTitle>Not ready to upload</AlertTitle>
              <ul style={{ margin: '4px 0 0 16px' }}>
                {selected.blocked_reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            </Alert>
          )}

          {selected.decision_note && (
            <Typography variant="body2" sx={{ mt: 2 }}>
              <strong>Reviewer note:</strong> {selected.decision_note}
              {selected.decided_by_email && ` — ${selected.decided_by_email}`}
            </Typography>
          )}

          <Typography variant="subtitle2" sx={{ mt: 3, mb: 1 }}>
            Validation checks
          </Typography>
          <List dense>
            {(selected.validation.checks ?? []).map((check) => (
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
        </Paper>
      )}

      <Dialog open={generateOpen} onClose={() => setGenerateOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>Generate a package</DialogTitle>
        <DialogContent>
          <TextField
            select
            fullWidth
            label="Run"
            sx={{ mt: 1 }}
            value={chosenRun}
            onChange={(event) => setChosenRun(Number(event.target.value))}
          >
            {runs.map((run) => (
              <MenuItem key={run.id} value={run.id}>
                #{run.id} — {run.work_item_title} ({run.entry_count} entries)
              </MenuItem>
            ))}
          </TextField>
          <Typography variant="caption" color="text.secondary">
            A package can be generated even when validation fails — the workbook is how you
            see why.
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setGenerateOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={busy || chosenRun === ''}
            onClick={() => void generate()}
          >
            {busy ? 'Generating…' : 'Generate'}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
