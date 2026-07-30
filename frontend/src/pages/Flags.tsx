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
  FormControlLabel,
  Paper,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import { api, FLAG_LABEL, formatConfidence, hasRole, type ReviewFlag } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

export default function Flags() {
  const { user } = useAuth();
  const canManage = hasRole(user, 'reviewer');

  const [flags, setFlags] = useState<ReviewFlag[]>([]);
  const [openOnly, setOpenOnly] = useState(true);
  const [blockingOnly, setBlockingOnly] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [resolving, setResolving] = useState<ReviewFlag | null>(null);
  const [resolution, setResolution] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const query = `?open_only=${openOnly}&blocking_only=${blockingOnly}`;
      setFlags(await api.get<ReviewFlag[]>(`/api/flags${query}`));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load flags');
    } finally {
      setLoading(false);
    }
  }, [openOnly, blockingOnly]);

  useEffect(() => {
    void load();
  }, [load]);

  async function submit(dismiss: boolean) {
    if (!resolving || !resolution.trim()) return;
    try {
      await api.post<ReviewFlag>(`/api/flags/${resolving.id}/resolve`, { resolution, dismiss });
      setResolving(null);
      setResolution('');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not resolve that flag');
    }
  }

  return (
    <Box>
      <PageHeader
        title="Internal flag queue"
        description="Everything the AI was unsure about, and everything the system found wrong with its output."
      />

      <Alert severity="warning" sx={{ mb: 3 }}>
        <AlertTitle>Internal only — never sent to a client</AlertTitle>
        Clients receive missing-document requests and nothing else, and only after a member
        of staff has reviewed and sent them.
      </Alert>

      <Stack direction="row" spacing={2} sx={{ mb: 2 }}>
        <FormControlLabel
          control={
            <Switch checked={openOnly} onChange={(event) => setOpenOnly(event.target.checked)} />
          }
          label="Open only"
        />
        <FormControlLabel
          control={
            <Switch
              checked={blockingOnly}
              onChange={(event) => setBlockingOnly(event.target.checked)}
            />
          }
          label="Blocking only"
        />
      </Stack>

      {error && (
        <Alert severity="error" sx={{ mb: 3 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : flags.length === 0 ? (
        <Alert severity="success">Nothing is waiting for review.</Alert>
      ) : (
        <Stack spacing={2}>
          {flags.map((flag) => (
            <Paper key={flag.id} variant="outlined" sx={{ p: 2 }}>
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                <Chip size="small" label={FLAG_LABEL[flag.kind]} />
                {flag.is_blocking && <Chip size="small" color="error" label="Blocks upload" />}
                <Chip size="small" variant="outlined" label={`run #${flag.run_id}`} />
                {flag.confidence && (
                  <Chip
                    size="small"
                    variant="outlined"
                    label={`confidence ${formatConfidence(flag.confidence)}`}
                  />
                )}
                {flag.status !== 'open' && (
                  <Chip size="small" variant="outlined" label={flag.status} />
                )}
                <Box sx={{ flexGrow: 1 }} />
                <Typography variant="caption" color="text.secondary">
                  {new Date(flag.created_at).toLocaleString()}
                </Typography>
              </Stack>

              <Typography variant="subtitle1" sx={{ mt: 1 }}>
                {flag.title}
              </Typography>
              <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>
                {flag.detail}
              </Typography>
              {flag.suggestion && (
                <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
                  <strong>Suggested action:</strong> {flag.suggestion}
                </Typography>
              )}
              {flag.source_document_name && (
                <Typography variant="caption" color="text.secondary">
                  Source: {flag.source_document_name}
                </Typography>
              )}

              {flag.status === 'open'
                ? canManage && (
                    <Button
                      size="small"
                      variant="outlined"
                      sx={{ mt: 1 }}
                      onClick={() => {
                        setResolving(flag);
                        setResolution('');
                      }}
                    >
                      Resolve
                    </Button>
                  )
                : flag.resolution && (
                    <Typography variant="caption" color="text.secondary" display="block">
                      {flag.status} by {flag.resolved_by_email} — {flag.resolution}
                    </Typography>
                  )}
            </Paper>
          ))}
        </Stack>
      )}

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
          <Button disabled={!resolution.trim()} onClick={() => void submit(true)}>
            Dismiss
          </Button>
          <Button
            variant="contained"
            disabled={!resolution.trim()}
            onClick={() => void submit(false)}
          >
            Resolve
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
