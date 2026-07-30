import AddIcon from '@mui/icons-material/Add';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  IconButton,
  Stack,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import { api, hasRole, type ClientRequest } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const STATUS_LABEL: Record<
  ClientRequest['status'],
  { label: string; color: 'default' | 'info' | 'success' | 'warning' }
> = {
  draft: { label: 'Waiting (quiet period)', color: 'warning' },
  sent_to_staff: { label: 'With staff — needs sending', color: 'info' },
  marked_sent_to_client: { label: 'Sent to client', color: 'success' },
  resolved: { label: 'Resolved', color: 'success' },
  cancelled: { label: 'Cancelled', color: 'default' },
};

export default function MissingInformation() {
  const { user } = useAuth();
  const [requests, setRequests] = useState<ClientRequest[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  const canSendNow = hasRole(user, 'reviewer');

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setRequests(await api.get<ClientRequest[]>('/api/client-requests'));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load the queue');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function act(id: number, action: 'send' | 'mark-sent' | 'resolve') {
    setError(null);
    try {
      await api.post<ClientRequest>(`/api/client-requests/${id}/${action}`, {});
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Action failed');
    }
  }

  return (
    <Box>
      <PageHeader
        title="Missing information"
        description="Requests prepared for clients — sent by a person, not by this system."
        action={
          <Button startIcon={<AddIcon />} variant="contained" onClick={() => setDialogOpen(true)}>
            New request
          </Button>
        }
      />

      <Alert severity="info" sx={{ mb: 3 }}>
        <AlertTitle>How this works</AlertTitle>
        This system never emails a client. It prepares the message and sends it to the
        responsible team member, who reviews it, emails the client, and marks it sent here.
      </Alert>

      {error && (
        <Alert severity="error" sx={{ mb: 3 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : requests.length === 0 ? (
        <Alert severity="success">Nothing outstanding — no clients are being chased.</Alert>
      ) : (
        <Stack spacing={2}>
          {requests.map((request) => {
            const status = STATUS_LABEL[request.status];
            return (
              <Card key={request.id} variant="outlined">
                <CardContent>
                  <Stack
                    direction={{ xs: 'column', sm: 'row' }}
                    justifyContent="space-between"
                    alignItems={{ sm: 'center' }}
                    spacing={1}
                    mb={1.5}
                  >
                    <Box>
                      <Typography variant="subtitle1" fontWeight={600}>
                        {request.client_name || request.client_ref}
                      </Typography>
                      <Typography variant="caption" color="text.secondary">
                        {request.work_item_title || request.work_item_ref || 'No work item'}
                      </Typography>
                    </Box>
                    <Chip size="small" label={status.label} color={status.color} />
                  </Stack>

                  <Typography variant="body2" color="text.secondary" gutterBottom>
                    Outstanding items
                  </Typography>
                  <Stack component="ul" sx={{ pl: 3, mt: 0, mb: 2 }} spacing={0.25}>
                    {request.missing_items.map((item, index) => (
                      <Typography component="li" variant="body2" key={index}>
                        {item.description}
                        {item.period ? ` (${item.period})` : ''}
                      </Typography>
                    ))}
                  </Stack>

                  <Typography variant="caption" color="text.secondary" display="block">
                    Assigned to {request.assigned_to_email ?? 'nobody yet'}
                    {request.assignment_reason ? ` — ${request.assignment_reason}` : ''}
                  </Typography>
                  {request.delivered_via.length > 0 && (
                    <Typography variant="caption" color="text.secondary" display="block">
                      Notified via {request.delivered_via.join(', ')}
                    </Typography>
                  )}
                  {request.status === 'draft' && request.quiet_period_ends_at && (
                    <Typography variant="caption" color="text.secondary" display="block">
                      Batching further items until{' '}
                      {new Date(request.quiet_period_ends_at).toLocaleTimeString()}
                    </Typography>
                  )}

                  {request.draft_body && (
                    <>
                      <Divider sx={{ my: 2 }} />
                      <Stack direction="row" alignItems="center" spacing={1} mb={1}>
                        <Typography variant="body2" color="text.secondary">
                          Message to send to the client
                        </Typography>
                        <Tooltip title="Copy">
                          <IconButton
                            size="small"
                            onClick={() => void navigator.clipboard.writeText(request.draft_body)}
                          >
                            <ContentCopyIcon fontSize="small" />
                          </IconButton>
                        </Tooltip>
                      </Stack>
                      <Box
                        component="pre"
                        sx={{
                          bgcolor: 'action.hover',
                          p: 2,
                          borderRadius: 1,
                          fontSize: 13,
                          whiteSpace: 'pre-wrap',
                          fontFamily: 'inherit',
                          m: 0,
                        }}
                      >
                        {request.draft_body}
                      </Box>
                    </>
                  )}

                  <Stack direction="row" spacing={1} mt={2}>
                    {request.status === 'draft' && canSendNow && (
                      <Button
                        size="small"
                        variant="outlined"
                        onClick={() => void act(request.id, 'send')}
                      >
                        Send to staff now
                      </Button>
                    )}
                    {request.status === 'sent_to_staff' && (
                      <Button
                        size="small"
                        variant="contained"
                        onClick={() => void act(request.id, 'mark-sent')}
                      >
                        I&rsquo;ve emailed the client
                      </Button>
                    )}
                    {request.status === 'marked_sent_to_client' && (
                      <Button size="small" onClick={() => void act(request.id, 'resolve')}>
                        Mark resolved
                      </Button>
                    )}
                  </Stack>
                </CardContent>
              </Card>
            );
          })}
        </Stack>
      )}

      <NewRequestDialog
        open={dialogOpen}
        onClose={() => setDialogOpen(false)}
        onCreated={() => {
          setDialogOpen(false);
          void load();
        }}
      />
    </Box>
  );
}

function NewRequestDialog({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: () => void;
}) {
  const [clientRef, setClientRef] = useState('');
  const [clientName, setClientName] = useState('');
  const [workItemTitle, setWorkItemTitle] = useState('');
  const [items, setItems] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit() {
    setSubmitting(true);
    setError(null);
    try {
      await api.post<ClientRequest>('/api/client-requests', {
        client_ref: clientRef.trim(),
        client_name: clientName.trim(),
        work_item_title: workItemTitle.trim(),
        missing_items: items
          .split('\n')
          .map((line) => line.trim())
          .filter(Boolean)
          .map((description) => ({ description })),
      });
      setClientRef('');
      setClientName('');
      setWorkItemTitle('');
      setItems('');
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create the request');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>New client request</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          {error && <Alert severity="error">{error}</Alert>}
          <TextField
            label="Client reference"
            required
            value={clientRef}
            onChange={(event) => setClientRef(event.target.value)}
            fullWidth
          />
          <TextField
            label="Client name"
            value={clientName}
            onChange={(event) => setClientName(event.target.value)}
            helperText="Used to address the client in the message."
            fullWidth
          />
          <TextField
            label="Work item"
            value={workItemTitle}
            onChange={(event) => setWorkItemTitle(event.target.value)}
            fullWidth
          />
          <TextField
            label="Missing items"
            required
            multiline
            minRows={4}
            value={items}
            onChange={(event) => setItems(event.target.value)}
            helperText="One per line, in plain language — the client reads these exactly as written."
            fullWidth
          />
        </Stack>
      </DialogContent>
      <DialogActions sx={{ px: 3, pb: 2 }}>
        <Button onClick={onClose}>Cancel</Button>
        <Button
          variant="contained"
          onClick={() => void submit()}
          disabled={submitting || !clientRef.trim() || !items.trim()}
        >
          {submitting ? 'Creating…' : 'Create request'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
