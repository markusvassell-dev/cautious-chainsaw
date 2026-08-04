/**
 * The HST returns a client actually filed, for one period.
 *
 * This is a record of what was filed, not a computation of what should have been. The
 * system takes these figures, subtracts them from the HST accounts in the ledger, and
 * reports the difference on the run. A difference is a fact worth knowing every year end;
 * what it means is the accountant's to work out.
 *
 * Nothing here is filed anywhere. It is somewhere to type what the returns said, so the
 * reconciliation has something to reconcile against.
 */

import AddIcon from '@mui/icons-material/Add';
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import { api, formatMoney, type HstReturn } from '../api/client';

interface Props {
  clientRef: string;
  periodId: number | null;
  canManage: boolean;
  onError: (message: string) => void;
}

const BLANK = {
  label: '',
  period_start: '',
  period_end: '',
  collected_filed: '',
  itc_filed: '',
  notes: '',
};

export default function HstReturns({ clientRef, periodId, canManage, onError }: Props) {
  const [returns, setReturns] = useState<HstReturn[]>([]);
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState({ ...BLANK });
  const [busy, setBusy] = useState(false);
  // Reported inside the dialog, not on the page behind it — see CcaPools.tsx.
  const [dialogError, setDialogError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!clientRef) return;
    const query = periodId === null ? '' : `?period_id=${periodId}`;
    try {
      setReturns(
        await api.get<HstReturn[]>(
          `/api/clients/${encodeURIComponent(clientRef)}/hst${query}`,
        ),
      );
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Could not load the HST returns');
    }
  }, [clientRef, periodId, onError]);

  useEffect(() => {
    void load();
  }, [load]);

  async function record() {
    setBusy(true);
    setDialogError(null);
    try {
      await api.post<HstReturn>(`/api/clients/${encodeURIComponent(clientRef)}/hst`, {
        period_id: periodId,
        label: draft.label,
        period_start: draft.period_start || null,
        period_end: draft.period_end || null,
        collected_filed: draft.collected_filed || '0',
        itc_filed: draft.itc_filed || '0',
        notes: draft.notes,
      });
      setAdding(false);
      setDraft({ ...BLANK });
      await load();
    } catch (err) {
      setDialogError(err instanceof Error ? err.message : 'Could not record that return');
    } finally {
      setBusy(false);
    }
  }

  return (
    <Paper variant="outlined" sx={{ p: 3 }}>
      <Stack direction="row" alignItems="center" sx={{ mb: 1 }}>
        <Typography variant="h6" sx={{ flexGrow: 1 }}>
          HST returns filed
        </Typography>
        {canManage && (
          <Button
            size="small"
            variant="outlined"
            startIcon={<AddIcon />}
            disabled={busy}
            onClick={() => setAdding(true)}
          >
            Record a return
          </Button>
        )}
      </Stack>

      {returns.length === 0 ? (
        <Alert severity="info">
          Nothing recorded for this period. Enter what each return actually reported and
          the run will reconcile it against the HST accounts in the ledger. Tag those
          accounts with a tax role on the chart above, or there is nothing to compare
          against.
        </Alert>
      ) : (
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>Period</TableCell>
              <TableCell align="right">HST collected</TableCell>
              <TableCell align="right">Input tax credits</TableCell>
              <TableCell align="right">Net filed</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {returns.map((filed) => (
              <TableRow key={filed.id}>
                <TableCell>
                  {filed.label || '—'}
                  <Typography variant="caption" color="text.secondary" display="block">
                    {filed.period_start ?? '?'} to {filed.period_end ?? '?'}
                  </Typography>
                </TableCell>
                <TableCell align="right">{formatMoney(filed.collected_filed)}</TableCell>
                <TableCell align="right">{formatMoney(filed.itc_filed)}</TableCell>
                <TableCell align="right">{formatMoney(filed.net_filed)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}

      <Dialog
        open={adding}
        onClose={() => {
          setAdding(false);
          setDialogError(null);
        }}
        maxWidth="sm"
        fullWidth
      >
        <DialogTitle>Record an HST return</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {dialogError && <Alert severity="error">{dialogError}</Alert>}
            <Typography variant="body2" color="text.secondary">
              What the return reported, exactly as filed. If a return was later amended,
              record the figures that stand now and say so in the note.
            </Typography>
            <TextField
              label="Label"
              placeholder="e.g. Q1 2025"
              value={draft.label}
              onChange={(event) =>
                setDraft((current) => ({ ...current, label: event.target.value }))
              }
            />
            <Stack direction="row" spacing={2}>
              <TextField
                label="Period from"
                type="date"
                fullWidth
                InputLabelProps={{ shrink: true }}
                value={draft.period_start}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, period_start: event.target.value }))
                }
              />
              <TextField
                label="Period to"
                type="date"
                fullWidth
                InputLabelProps={{ shrink: true }}
                value={draft.period_end}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, period_end: event.target.value }))
                }
              />
            </Stack>
            <Stack direction="row" spacing={2}>
              <TextField
                label="HST collected"
                fullWidth
                value={draft.collected_filed}
                onChange={(event) =>
                  setDraft((current) => ({
                    ...current,
                    collected_filed: event.target.value,
                  }))
                }
              />
              <TextField
                label="Input tax credits"
                fullWidth
                value={draft.itc_filed}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, itc_filed: event.target.value }))
                }
              />
            </Stack>
            <TextField
              label="Note"
              multiline
              minRows={2}
              value={draft.notes}
              onChange={(event) =>
                setDraft((current) => ({ ...current, notes: event.target.value }))
              }
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button
            onClick={() => {
              setAdding(false);
              setDialogError(null);
            }}
          >
            Cancel
          </Button>
          <Button variant="contained" disabled={busy} onClick={() => void record()}>
            Record return
          </Button>
        </DialogActions>
      </Dialog>
    </Paper>
  );
}
