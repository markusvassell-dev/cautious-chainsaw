import {
  Alert,
  Box,
  Chip,
  CircularProgress,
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
  formatConfidence,
  formatMoney,
  type JournalEntry,
} from '../api/client';
import PageHeader from '../components/PageHeader';

const STATUS_COLOR: Record<JournalEntry['review_status'], 'default' | 'success' | 'error'> = {
  pending: 'default',
  approved: 'success',
  rejected: 'error',
};

export default function JournalEntries() {
  const [entries, setEntries] = useState<JournalEntry[]>([]);
  const [status, setStatus] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const query = status ? `?review_status=${status}` : '';
      setEntries(await api.get<JournalEntry[]>(`/api/journal-entries${query}`));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load journal entries');
    } finally {
      setLoading(false);
    }
  }, [status]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <Box>
      <PageHeader
        title="Journal entries"
        description="Every prepared entry with its evidence. Approve or reject them on the run they came from."
      />

      <TextField
        select
        size="small"
        label="Review status"
        value={status}
        sx={{ minWidth: 200, mb: 3 }}
        onChange={(event) => setStatus(event.target.value)}
      >
        <MenuItem value="">All</MenuItem>
        <MenuItem value="pending">Pending</MenuItem>
        <MenuItem value="approved">Approved</MenuItem>
        <MenuItem value="rejected">Rejected</MenuItem>
      </TextField>

      {error && (
        <Alert severity="error" sx={{ mb: 3 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : entries.length === 0 ? (
        <Alert severity="info">
          No journal entries yet. They are produced by a bookkeeping run — see{' '}
          <strong>AI bookkeeping runs</strong>.
        </Alert>
      ) : (
        <Stack spacing={2}>
          {entries.map((entry) => (
            <Paper key={entry.id} variant="outlined" sx={{ p: 2 }}>
              <Stack
                direction="row"
                spacing={1}
                alignItems="center"
                flexWrap="wrap"
                sx={{ mb: 1 }}
              >
                <Typography variant="subtitle2">{entry.entry_date || 'no date'}</Typography>
                <Typography variant="body2" sx={{ flexGrow: 1 }}>
                  {entry.memo}
                </Typography>
                <Chip size="small" variant="outlined" label={`run #${entry.run_id}`} />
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
                <Chip
                  size="small"
                  color={STATUS_COLOR[entry.review_status]}
                  label={entry.review_status}
                />
              </Stack>

              <TableContainer>
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell sx={{ fontWeight: 600 }}>Account</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Code</TableCell>
                      <TableCell sx={{ fontWeight: 600 }} align="right">
                        Debit
                      </TableCell>
                      <TableCell sx={{ fontWeight: 600 }} align="right">
                        Credit
                      </TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Description</TableCell>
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
                    <TableRow>
                      <TableCell colSpan={2} sx={{ fontWeight: 600 }}>
                        Total
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(entry.total_debit)}
                      </TableCell>
                      <TableCell align="right" sx={{ fontWeight: 600 }}>
                        {formatMoney(entry.total_credit)}
                      </TableCell>
                      <TableCell />
                    </TableRow>
                  </TableBody>
                </Table>
              </TableContainer>

              <Typography variant="caption" color="text.secondary">
                Source document: {entry.source_document_name || 'not cited'}
                {entry.review_note && ` · Reviewer note: ${entry.review_note}`}
              </Typography>
            </Paper>
          ))}
        </Stack>
      )}
    </Box>
  );
}
