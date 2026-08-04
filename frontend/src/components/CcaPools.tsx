/**
 * CCA pools for one client and one period — the inputs behind Schedule 8.
 *
 * The continuity itself is shown on the run (`RunTax.tsx`); this is where the pools are
 * set up and maintained. They live on the Chart & periods page because a pool is client
 * standing data that outlives any one run: it opens with last year's closing UCC, takes
 * this year's additions and disposals, and rolls into next year.
 *
 * Two things this deliberately does not do. It does not claim the maximum for you — the
 * claim column is blank until somebody types one, and blank means "claim the maximum",
 * which is a default rather than a decision. And it does not track the Accelerated
 * Investment Incentive phase-out; the first-year factor is a field on the pool, and the
 * note under the table says so rather than letting anyone assume otherwise.
 */

import AddIcon from '@mui/icons-material/Add';
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  MenuItem,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import {
  api,
  formatMoney,
  type CcaClass,
  type CcaPool,
  type ScheduleEight,
} from '../api/client';

interface Props {
  clientRef: string;
  periodId: number | null;
  canManage: boolean;
  onError: (message: string) => void;
}

const BLANK = {
  class_code: '',
  description: '',
  opening_ucc: '',
  additions: '',
  disposals: '',
  rate_percent: '',
  first_year_factor: '0.5',
};

export default function CcaPools({ clientRef, periodId, canManage, onError }: Props) {
  const [schedule, setSchedule] = useState<ScheduleEight | null>(null);
  const [classes, setClasses] = useState<CcaClass[]>([]);
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState({ ...BLANK });
  const [busy, setBusy] = useState(false);
  // A save that fails from inside the dialog has to say so inside the dialog. The page's
  // own error banner sits behind the modal overlay, so reporting there leaves the user
  // looking at a dialog that will not close and no reason why.
  const [dialogError, setDialogError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!clientRef) return;
    const query = periodId === null ? '' : `?period_id=${periodId}`;
    try {
      const [found, knownClasses] = await Promise.all([
        api.get<ScheduleEight>(
          `/api/clients/${encodeURIComponent(clientRef)}/cca${query}`,
        ),
        api.get<CcaClass[]>(`/api/clients/${encodeURIComponent(clientRef)}/cca/classes`),
      ]);
      setSchedule(found);
      setClasses(knownClasses);
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Could not load the CCA pools');
    }
  }, [clientRef, periodId, onError]);

  useEffect(() => {
    void load();
  }, [load]);

  /** Picking a class fills its statutory rate — as a default that can be typed over. */
  function chooseClass(code: string) {
    const known = classes.find((entry) => entry.class_code === code);
    setDraft((current) => ({
      ...current,
      class_code: code,
      rate_percent: known ? String(known.rate_percent) : current.rate_percent,
      description: known?.description ?? current.description,
    }));
  }

  async function addPool() {
    setBusy(true);
    setDialogError(null);
    try {
      await api.post<CcaPool>(`/api/clients/${encodeURIComponent(clientRef)}/cca`, {
        class_code: draft.class_code.trim(),
        period_id: periodId,
        description: draft.description,
        opening_ucc: draft.opening_ucc || '0',
        additions: draft.additions || '0',
        disposals: draft.disposals || '0',
        rate_percent: draft.rate_percent === '' ? null : draft.rate_percent,
        first_year_factor: draft.first_year_factor || '0.5',
      });
      setAdding(false);
      setDraft({ ...BLANK });
      await load();
    } catch (err) {
      setDialogError(err instanceof Error ? err.message : 'Could not add that pool');
    } finally {
      setBusy(false);
    }
  }

  async function patchPool(pool: CcaPool, change: Record<string, unknown>) {
    try {
      await api.patch<CcaPool>(
        `/api/clients/${encodeURIComponent(clientRef)}/cca/${pool.id}`,
        change,
      );
      await load();
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Could not save that pool');
      await load();
    }
  }

  async function rollForward() {
    setBusy(true);
    try {
      const created = await api.post<number>(
        `/api/clients/${encodeURIComponent(clientRef)}/cca/roll-forward`,
        { period_id: periodId },
      );
      onError('');
      await load();
      if (created === 0) {
        onError('Nothing to roll forward — these pools already exist for this period.');
      }
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Could not roll the pools forward');
    } finally {
      setBusy(false);
    }
  }

  const pools = schedule?.pools ?? [];

  return (
    <Paper variant="outlined" sx={{ p: 3 }}>
      <Stack direction="row" alignItems="center" sx={{ mb: 1 }} spacing={1}>
        <Typography variant="h6" sx={{ flexGrow: 1 }}>
          Capital cost allowance
        </Typography>
        {canManage && (
          <>
            <Tooltip title="Open each class with last year's closing UCC. Running it twice does not double anything.">
              <span>
                <Button size="small" disabled={busy} onClick={() => void rollForward()}>
                  Roll forward
                </Button>
              </span>
            </Tooltip>
            <Button
              size="small"
              variant="outlined"
              startIcon={<AddIcon />}
              disabled={busy}
              onClick={() => setAdding(true)}
            >
              Add a class
            </Button>
          </>
        )}
      </Stack>

      {pools.length === 0 ? (
        <Alert severity="info">
          No pools for this period. Add each class the client holds, or roll last year's
          forward. Until there is at least one, the Schedule 1 deduction for CCA sits at
          nil.
        </Alert>
      ) : (
        <>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Class</TableCell>
                <TableCell align="right">Opening UCC</TableCell>
                <TableCell align="right">Additions</TableCell>
                <TableCell align="right">Disposals</TableCell>
                <TableCell align="right">Rate %</TableCell>
                <TableCell align="right">1st-yr factor</TableCell>
                <TableCell align="right">Maximum</TableCell>
                <TableCell align="right">Claiming</TableCell>
                <TableCell align="right">Closing UCC</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {pools.map((pool) => (
                <PoolRow
                  key={pool.id}
                  pool={pool}
                  canManage={canManage}
                  onSave={patchPool}
                />
              ))}
            </TableBody>
          </Table>
          {schedule?.negative_pool_classes.length ? (
            <Alert severity="warning" sx={{ mt: 2 }}>
              Class {schedule.negative_pool_classes.join(', ')} went negative — disposals
              exceeded the pool. That is recapture or a terminal loss depending on whether
              anything is left in the class, which is yours to determine.
            </Alert>
          ) : null}
          <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 2 }}>
            {schedule?.first_year_note}
          </Typography>
          <Typography variant="caption" color="text.secondary" display="block" sx={{ mt: 1 }}>
            Leave <em>claiming</em> blank to claim the maximum. Enter a smaller figure —
            including nil — to preserve UCC; anything above the maximum is refused.
          </Typography>
        </>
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
        <DialogTitle>Add a CCA class</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {dialogError && <Alert severity="error">{dialogError}</Alert>}
            <TextField
              select
              label="Class"
              value={draft.class_code}
              onChange={(event) => chooseClass(event.target.value)}
              helperText="Picking a class fills its usual rate. Both can be typed over."
            >
              {classes.map((entry) => (
                <MenuItem key={entry.class_code} value={entry.class_code}>
                  {entry.class_code} — {entry.description} ({entry.rate_percent}%)
                </MenuItem>
              ))}
            </TextField>
            <TextField
              label="Class code"
              value={draft.class_code}
              onChange={(event) =>
                setDraft((current) => ({ ...current, class_code: event.target.value }))
              }
              helperText="Any class, including one not in the list above — 10.1, 14.1, 53."
            />
            <Stack direction="row" spacing={2}>
              <TextField
                label="Opening UCC"
                value={draft.opening_ucc}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, opening_ucc: event.target.value }))
                }
                fullWidth
              />
              <TextField
                label="Rate %"
                value={draft.rate_percent}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, rate_percent: event.target.value }))
                }
                fullWidth
              />
            </Stack>
            <Stack direction="row" spacing={2}>
              <TextField
                label="Additions"
                value={draft.additions}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, additions: event.target.value }))
                }
                fullWidth
              />
              <TextField
                label="Disposals"
                value={draft.disposals}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, disposals: event.target.value }))
                }
                fullWidth
              />
            </Stack>
            <TextField
              label="First-year factor"
              value={draft.first_year_factor}
              onChange={(event) =>
                setDraft((current) => ({
                  ...current,
                  first_year_factor: event.target.value,
                }))
              }
              helperText="0.5 is the half-year rule. Enter the enhanced factor where the Accelerated Investment Incentive applies — check the current schedule for the property's available-for-use date."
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
          <Button
            variant="contained"
            disabled={busy || draft.class_code.trim() === ''}
            onClick={() => void addPool()}
          >
            Add class
          </Button>
        </DialogActions>
      </Dialog>
    </Paper>
  );
}

/** One pool. The editable figures save on blur; the computed ones are never editable. */
function PoolRow({
  pool,
  canManage,
  onSave,
}: {
  pool: CcaPool;
  canManage: boolean;
  onSave: (pool: CcaPool, change: Record<string, unknown>) => Promise<void>;
}) {
  const editable = (
    field: 'opening_ucc' | 'additions' | 'disposals' | 'rate_percent' | 'first_year_factor',
  ) => (
    <TableCell align="right" sx={{ width: 110 }}>
      {canManage ? (
        <MoneyCell value={pool[field]} onCommit={(next) => onSave(pool, { [field]: next })} />
      ) : (
        formatMoney(pool[field])
      )}
    </TableCell>
  );

  return (
    <TableRow>
      <TableCell>
        {pool.class_code}
        <Typography variant="caption" color="text.secondary" display="block">
          {pool.description}
        </Typography>
      </TableCell>
      {editable('opening_ucc')}
      {editable('additions')}
      {editable('disposals')}
      {editable('rate_percent')}
      {editable('first_year_factor')}
      <TableCell align="right">{formatMoney(pool.maximum_cca)}</TableCell>
      <TableCell align="right" sx={{ width: 110 }}>
        {canManage ? (
          <MoneyCell
            value={pool.claim_override ?? ''}
            placeholder={formatMoney(pool.maximum_cca)}
            onCommit={(next) =>
              onSave(
                pool,
                next === ''
                  ? { clear_override: true }
                  : { claim_override: next },
              )
            }
          />
        ) : (
          formatMoney(pool.cca_claimed)
        )}
      </TableCell>
      <TableCell align="right">{formatMoney(pool.closing_ucc)}</TableCell>
    </TableRow>
  );
}

/** A number that saves when you leave it, and puts itself back if you type nonsense. */
function MoneyCell({
  value,
  placeholder,
  onCommit,
}: {
  value: string;
  placeholder?: string;
  onCommit: (next: string) => Promise<void>;
}) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);

  const malformed = draft.trim() !== '' && Number.isNaN(Number(draft));

  return (
    <TextField
      size="small"
      variant="standard"
      fullWidth
      value={draft}
      error={malformed}
      placeholder={placeholder}
      inputProps={{ style: { textAlign: 'right' } }}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={() => {
        const next = draft.trim();
        if (next === value) return;
        if (malformed) {
          setDraft(value);
          return;
        }
        void onCommit(next);
      }}
    />
  );
}
