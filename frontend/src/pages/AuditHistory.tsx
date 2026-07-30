import {
  Alert,
  Box,
  Chip,
  CircularProgress,
  MenuItem,
  Paper,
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

import { api, type AuditEvent } from '../api/client';
import PageHeader from '../components/PageHeader';

// Actions the Phase 1 skeleton can actually produce. Later phases extend this list.
const ACTIONS = [
  'login.succeeded',
  'login.failed',
  'logout',
  'password.changed',
  'user.created',
  'user.updated',
  'user.deactivated',
  'worker.heartbeat',
  'karbon.capability_probe',
];

export default function AuditHistory() {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [action, setAction] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (filter: string) => {
    setLoading(true);
    setError(null);
    try {
      const query = filter ? `?action=${encodeURIComponent(filter)}` : '';
      setEvents(await api.get<AuditEvent[]>(`/api/audit${query}`));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load the audit trail');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(action);
  }, [load, action]);

  return (
    <Box>
      <PageHeader
        title="Source & audit history"
        description="Every recorded action, newest first. Append-only — nothing here can be edited or removed."
      />

      <TextField
        select
        size="small"
        label="Filter by action"
        value={action}
        onChange={(event) => setAction(event.target.value)}
        sx={{ minWidth: 260, mb: 3 }}
      >
        <MenuItem value="">All actions</MenuItem>
        {ACTIONS.map((option) => (
          <MenuItem key={option} value={option}>
            {option}
          </MenuItem>
        ))}
      </TextField>

      {error && (
        <Alert severity="error" sx={{ mb: 3 }}>
          {error}
        </Alert>
      )}

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : events.length === 0 ? (
        <Alert severity="info">No audit events match this filter yet.</Alert>
      ) : (
        <TableContainer component={Paper} variant="outlined">
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600, width: 190 }}>When</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 200 }}>Action</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 220 }}>Actor</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Summary</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {events.map((event) => (
                <TableRow key={event.id} hover>
                  <TableCell>
                    <Typography variant="caption">
                      {new Date(event.occurred_at).toLocaleString()}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Chip
                      size="small"
                      label={event.action}
                      color={event.action === 'login.failed' ? 'warning' : 'default'}
                      variant="outlined"
                    />
                  </TableCell>
                  <TableCell>
                    <Typography variant="body2">{event.actor_email || 'system'}</Typography>
                  </TableCell>
                  <TableCell>
                    <Typography variant="body2">{event.summary}</Typography>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}
    </Box>
  );
}
