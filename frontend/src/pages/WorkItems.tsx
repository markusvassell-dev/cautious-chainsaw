import DownloadIcon from '@mui/icons-material/Download';
import ErrorOutlineIcon from '@mui/icons-material/ErrorOutline';
import SyncIcon from '@mui/icons-material/Sync';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  CircularProgress,
  Collapse,
  IconButton,
  Paper,
  Stack,
  MenuItem,
  Switch,
  Table,
  TextField,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tooltip,
  Typography,
} from '@mui/material';
import { Fragment, useCallback, useEffect, useState } from 'react';

import {
  api,
  hasRole,
  REVIEW_MODE_LABEL,
  type Document,
  type ReviewMode,
  type SyncResult,
  type WorkItem,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const SYNC_LABEL: Record<
  WorkItem['sync_state'],
  { label: string; color: 'default' | 'success' | 'error' }
> = {
  never_synced: { label: 'Not yet synced', color: 'default' },
  ok: { label: 'Synced', color: 'success' },
  failed: { label: 'Failed', color: 'error' },
};

export default function WorkItems() {
  const { user } = useAuth();
  const [workItems, setWorkItems] = useState<WorkItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [documents, setDocuments] = useState<Record<number, Document[]>>({});

  const canManage = hasRole(user, 'reviewer');

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setWorkItems(await api.get<WorkItem[]>('/api/work-items?in_scope_only=false'));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load work items');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function runSync() {
    setSyncing(true);
    setError(null);
    setNotice(null);
    try {
      const result = await api.post<SyncResult>('/api/work-items/sync');
      setNotice(
        result.skipped
          ? 'Karbon is not configured, so nothing was synced.'
          : `Synced ${result.synced} work item(s); ingested ${result.documents} document(s).` +
            (result.failed ? ` ${result.failed} failed — see the rows below.` : ''),
      );
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Sync failed');
    } finally {
      setSyncing(false);
    }
  }

  async function toggleScope(workItem: WorkItem) {
    setError(null);
    try {
      await api.patch<WorkItem>(`/api/work-items/${workItem.id}/scope`, {
        in_scope: !workItem.in_scope,
        pin: true,
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change scope');
    }
  }

  async function setReviewMode(workItem: WorkItem, mode: ReviewMode | '') {
    setError(null);
    try {
      await api.patch<WorkItem>(`/api/work-items/${workItem.id}/review-mode`, {
        review_mode: mode === '' ? null : mode,
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change the review mode');
    }
  }

  async function toggleDocuments(workItem: WorkItem) {
    if (expanded === workItem.id) {
      setExpanded(null);
      return;
    }
    setExpanded(workItem.id);
    if (!documents[workItem.id]) {
      try {
        const found = await api.get<Document[]>(`/api/work-items/${workItem.id}/documents`);
        setDocuments((current) => ({ ...current, [workItem.id]: found }));
      } catch {
        setDocuments((current) => ({ ...current, [workItem.id]: [] }));
      }
    }
  }

  return (
    <Box>
      <PageHeader
        title="Work items"
        description="Karbon work items matched by the configured bookkeeping name patterns."
        action={
          canManage && (
            <Button
              startIcon={<SyncIcon />}
              variant="contained"
              onClick={() => void runSync()}
              disabled={syncing}
            >
              {syncing ? 'Syncing…' : 'Sync now'}
            </Button>
          )
        }
      />

      <Alert severity="info" sx={{ mb: 3 }}>
        <AlertTitle>Document detection is a poll, not a webhook</AlertTitle>
        Karbon&rsquo;s published webhook events do not include document uploads, so the worker
        checks for new documents every ten minutes. Run{' '}
        <code>scripts/karbon_probe.py</code> against your tenant to confirm whether a
        document webhook exists after all.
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

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : workItems.length === 0 ? (
        <Alert severity="info">
          No work items yet. Once Karbon credentials are configured, press{' '}
          <strong>Sync now</strong> to discover them.
        </Alert>
      ) : (
        <TableContainer component={Paper} variant="outlined">
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600 }}>Work item</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Client</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Sync</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Documents</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 210 }}>Review mode</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 110 }}>In scope</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {workItems.map((workItem) => {
                const sync = SYNC_LABEL[workItem.sync_state];
                return (
                  <Fragment key={workItem.id}>
                    <TableRow hover>
                      <TableCell>
                        <Typography variant="body2">{workItem.title}</Typography>
                        <Typography variant="caption" color="text.secondary">
                          {workItem.karbon_key}
                          {workItem.matched_pattern && ` · matched “${workItem.matched_pattern}”`}
                        </Typography>
                      </TableCell>
                      <TableCell>{workItem.client_name || workItem.client_ref || '—'}</TableCell>
                      <TableCell>
                        <Stack direction="row" spacing={0.5} alignItems="center">
                          <Chip size="small" label={sync.label} color={sync.color} />
                          {workItem.sync_state === 'failed' && workItem.last_sync_error && (
                            <Tooltip title={workItem.last_sync_error}>
                              <ErrorOutlineIcon fontSize="small" color="error" />
                            </Tooltip>
                          )}
                        </Stack>
                        {workItem.last_synced_at && (
                          <Typography variant="caption" color="text.secondary">
                            {new Date(workItem.last_synced_at).toLocaleString()}
                          </Typography>
                        )}
                      </TableCell>
                      <TableCell>
                        <Button size="small" onClick={() => void toggleDocuments(workItem)}>
                          {workItem.documents_ingested} ingested
                        </Button>
                      </TableCell>
                      <TableCell>
                        <TextField
                          select
                          size="small"
                          fullWidth
                          disabled={!canManage}
                          value={workItem.review_mode ?? ''}
                          onChange={(event) =>
                            void setReviewMode(
                              workItem,
                              event.target.value as ReviewMode | '',
                            )
                          }
                        >
                          <MenuItem value="">Inherit from the client</MenuItem>
                          {(Object.keys(REVIEW_MODE_LABEL) as ReviewMode[]).map((mode) => (
                            <MenuItem key={mode} value={mode}>
                              {REVIEW_MODE_LABEL[mode]}
                            </MenuItem>
                          ))}
                        </TextField>
                      </TableCell>
                      <TableCell>
                        <Switch
                          checked={workItem.in_scope}
                          disabled={!canManage}
                          onChange={() => void toggleScope(workItem)}
                        />
                      </TableCell>
                    </TableRow>
                    <TableRow>
                      <TableCell colSpan={6} sx={{ py: 0, border: 0 }}>
                        <Collapse in={expanded === workItem.id} unmountOnExit>
                          <Box sx={{ py: 2, pl: 2 }}>
                            {(documents[workItem.id] ?? []).length === 0 ? (
                              <Typography variant="body2" color="text.secondary">
                                No documents ingested for this work item yet.
                              </Typography>
                            ) : (
                              <Stack spacing={0.5}>
                                {documents[workItem.id].map((document) => (
                                  <Stack
                                    key={document.id}
                                    direction="row"
                                    spacing={1}
                                    alignItems="center"
                                  >
                                    <Typography variant="body2">{document.filename}</Typography>
                                    <Chip
                                      size="small"
                                      variant="outlined"
                                      label={document.source}
                                    />
                                    <Tooltip title="Download">
                                      <IconButton
                                        size="small"
                                        onClick={() =>
                                          void api
                                            .download(
                                              `/api/documents/${document.id}/content`,
                                              document.filename,
                                            )
                                            .catch((err) =>
                                              setError(
                                                err instanceof Error
                                                  ? err.message
                                                  : 'Download failed',
                                              ),
                                            )
                                        }
                                      >
                                        <DownloadIcon fontSize="small" />
                                      </IconButton>
                                    </Tooltip>
                                  </Stack>
                                ))}
                              </Stack>
                            )}
                          </Box>
                        </Collapse>
                      </TableCell>
                    </TableRow>
                  </Fragment>
                );
              })}
            </TableBody>
          </Table>
        </TableContainer>
      )}
    </Box>
  );
}
