import DeleteIcon from '@mui/icons-material/DeleteOutline';
import DownloadIcon from '@mui/icons-material/Download';
import UploadIcon from '@mui/icons-material/UploadFile';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  IconButton,
  LinearProgress,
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

import { api, hasRole, type Document, type StorageUsage } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const KINDS = [
  { value: 'current_year_source', label: 'Current-year source' },
  { value: 'prior_year_baseline', label: 'Prior-year baseline' },
  { value: 'supporting', label: 'Supporting document' },
  { value: 'generated_output', label: 'Generated output' },
];

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export default function Documents() {
  const { user } = useAuth();
  const [documents, setDocuments] = useState<Document[]>([]);
  const [usage, setUsage] = useState<StorageUsage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [clientRef, setClientRef] = useState('');
  const [workItemRef, setWorkItemRef] = useState('');
  const [kind, setKind] = useState(KINDS[0].value);
  const [pendingDelete, setPendingDelete] = useState<Document | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const canDelete = hasRole(user, 'admin');
  const canSeeUsage = hasRole(user, 'reviewer');

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setDocuments(await api.get<Document[]>('/api/documents'));
      if (canSeeUsage) {
        setUsage(await api.get<StorageUsage>('/api/storage/usage'));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load documents');
    } finally {
      setLoading(false);
    }
  }, [canSeeUsage]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleUpload(file: File) {
    if (!clientRef.trim()) {
      setError('Enter a client reference before uploading.');
      return;
    }
    setUploading(true);
    setError(null);
    try {
      const form = new FormData();
      form.append('file', file);
      form.append('client_ref', clientRef.trim());
      form.append('work_item_ref', workItemRef.trim());
      form.append('kind', kind);
      await api.upload<Document>('/api/documents', form);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Upload failed');
    } finally {
      setUploading(false);
      if (fileInput.current) fileInput.current.value = '';
    }
  }

  async function confirmDelete(reason: string) {
    if (!pendingDelete) return;
    setError(null);
    try {
      await api.delete<Document>(`/api/documents/${pendingDelete.id}`, { reason });
      setPendingDelete(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Delete failed');
    }
  }

  return (
    <Box>
      <PageHeader
        title="Documents"
        description="Client source files, prior-year packages, and generated output."
      />

      {error && (
        <Alert severity="error" sx={{ mb: 3 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {usage && (
        <Paper variant="outlined" sx={{ p: 2.5, mb: 3 }}>
          <Stack direction="row" justifyContent="space-between" alignItems="center" mb={1}>
            <Typography variant="subtitle2">
              {usage.live_documents.toLocaleString()} of {usage.capacity_target.toLocaleString()}{' '}
              documents &middot; {usage.total_megabytes} MB &middot; {usage.backend} backend
            </Typography>
            <Typography variant="caption" color="text.secondary">
              {usage.deleted_documents} deleted (records retained)
            </Typography>
          </Stack>
          <LinearProgress
            variant="determinate"
            value={Math.min(usage.percent_of_target, 100)}
            sx={{ height: 6, borderRadius: 3 }}
          />
          {usage.detail && (
            <Typography variant="caption" color="error" sx={{ mt: 1, display: 'block' }}>
              {usage.detail}
            </Typography>
          )}
        </Paper>
      )}

      <Paper variant="outlined" sx={{ p: 2.5, mb: 3 }}>
        <Typography variant="subtitle2" gutterBottom>
          Upload
        </Typography>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} alignItems="flex-start">
          <TextField
            label="Client reference"
            size="small"
            required
            value={clientRef}
            onChange={(event) => setClientRef(event.target.value)}
            sx={{ minWidth: 200 }}
          />
          <TextField
            label="Work item reference"
            size="small"
            value={workItemRef}
            onChange={(event) => setWorkItemRef(event.target.value)}
            sx={{ minWidth: 200 }}
          />
          <TextField
            select
            label="Kind"
            size="small"
            value={kind}
            onChange={(event) => setKind(event.target.value)}
            sx={{ minWidth: 220 }}
          >
            {KINDS.map((option) => (
              <MenuItem key={option.value} value={option.value}>
                {option.label}
              </MenuItem>
            ))}
          </TextField>
          <Button
            component="label"
            variant="contained"
            startIcon={<UploadIcon />}
            disabled={uploading}
          >
            {uploading ? 'Uploading…' : 'Choose file'}
            <input
              ref={fileInput}
              type="file"
              hidden
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) void handleUpload(file);
              }}
            />
          </Button>
        </Stack>
        <Typography variant="caption" color="text.secondary" sx={{ mt: 1.5, display: 'block' }}>
          PDF, Excel, Word, CSV, plain text and common image formats, up to 50 MB. Uploading the
          same file twice stores it once.
        </Typography>
      </Paper>

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : documents.length === 0 ? (
        <Alert severity="info">No documents yet.</Alert>
      ) : (
        <TableContainer component={Paper} variant="outlined">
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600 }}>File</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Client</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Work item</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Kind</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Size</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Received</TableCell>
                <TableCell align="right" sx={{ fontWeight: 600 }}>
                  Actions
                </TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {documents.map((document) => (
                <TableRow key={document.id} hover>
                  <TableCell>
                    <Typography variant="body2">{document.filename}</Typography>
                    <Tooltip title={document.sha256}>
                      <Typography variant="caption" color="text.secondary">
                        {document.sha256.slice(0, 12)}…
                      </Typography>
                    </Tooltip>
                  </TableCell>
                  <TableCell>{document.client_ref}</TableCell>
                  <TableCell>{document.work_item_ref || '—'}</TableCell>
                  <TableCell>
                    <Chip size="small" variant="outlined" label={document.kind.replace(/_/g, ' ')} />
                  </TableCell>
                  <TableCell>{formatBytes(document.size_bytes)}</TableCell>
                  <TableCell>
                    <Typography variant="caption">
                      {new Date(document.received_at).toLocaleString()}
                    </Typography>
                  </TableCell>
                  <TableCell align="right">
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
                              setError(err instanceof Error ? err.message : 'Download failed'),
                            )
                        }
                      >
                        <DownloadIcon fontSize="small" />
                      </IconButton>
                    </Tooltip>
                    {canDelete && (
                      <Tooltip title="Delete">
                        <IconButton size="small" onClick={() => setPendingDelete(document)}>
                          <DeleteIcon fontSize="small" />
                        </IconButton>
                      </Tooltip>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      <DeleteDialog
        document={pendingDelete}
        onCancel={() => setPendingDelete(null)}
        onConfirm={confirmDelete}
      />
    </Box>
  );
}

function DeleteDialog({
  document,
  onCancel,
  onConfirm,
}: {
  document: Document | null;
  onCancel: () => void;
  onConfirm: (reason: string) => void;
}) {
  const [reason, setReason] = useState('');

  return (
    <Dialog open={document !== null} onClose={onCancel} fullWidth maxWidth="sm">
      <DialogTitle>Delete {document?.filename}?</DialogTitle>
      <DialogContent>
        <DialogContentText sx={{ mb: 2 }}>
          The stored file is removed permanently. A record that the deletion happened —
          including this reason — is kept in the audit trail and cannot be removed.
        </DialogContentText>
        <TextField
          label="Reason"
          fullWidth
          required
          autoFocus
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          helperText="Recorded permanently. For example: client requested removal, uploaded in error."
        />
      </DialogContent>
      <DialogActions sx={{ px: 3, pb: 2 }}>
        <Button onClick={onCancel}>Cancel</Button>
        <Button
          color="error"
          variant="contained"
          disabled={reason.trim().length < 3}
          onClick={() => {
            onConfirm(reason.trim());
            setReason('');
          }}
        >
          Delete permanently
        </Button>
      </DialogActions>
    </Dialog>
  );
}
