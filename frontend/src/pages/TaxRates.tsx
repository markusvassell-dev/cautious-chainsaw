/**
 * Corporate tax rates the firm maintains.
 *
 * Reference data, deliberately not a calculation. Nothing in this system computes a tax
 * provision from these figures — they are here so that the person doing that work has the
 * firm's own agreed rates in front of them rather than whatever a search returns.
 *
 * That is also why they are editable rather than shipped in the code. Rates change most
 * years and vary by province, and a rate hardcoded in an application is wrong the moment
 * a budget passes. Admins set them; everyone else reads them.
 */

import AddIcon from '@mui/icons-material/Add';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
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
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import { api, hasRole, type TaxRate } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const KIND_LABEL: Record<string, string> = {
  general: 'General',
  small_business: 'Small business',
};

/** Provinces and territories, plus the federal rate. */
const JURISDICTIONS = [
  'FEDERAL',
  'AB',
  'BC',
  'MB',
  'NB',
  'NL',
  'NS',
  'NT',
  'NU',
  'ON',
  'PE',
  'QC',
  'SK',
  'YT',
];

export default function TaxRates() {
  const { user } = useAuth();
  const isAdmin = hasRole(user, 'admin');

  const [rates, setRates] = useState<TaxRate[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  // Inside the dialog, not on the page behind it — see components/CcaPools.tsx.
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [draft, setDraft] = useState({
    jurisdiction: 'FEDERAL',
    tax_year: String(new Date().getFullYear()),
    kind: 'general',
    rate_percent: '',
    notes: '',
  });

  const load = useCallback(async () => {
    try {
      setRates(await api.get<TaxRate[]>('/api/tax-rates'));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the rates');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  function edit(rate: TaxRate) {
    setDraft({
      jurisdiction: rate.jurisdiction,
      tax_year: String(rate.tax_year),
      kind: rate.kind,
      rate_percent: rate.rate_percent,
      notes: rate.notes,
    });
    setEditing(true);
  }

  async function save() {
    setBusy(true);
    setDialogError(null);
    try {
      await api.put<TaxRate>('/api/tax-rates', {
        jurisdiction: draft.jurisdiction,
        tax_year: Number(draft.tax_year),
        kind: draft.kind,
        rate_percent: draft.rate_percent,
        notes: draft.notes,
      });
      setEditing(false);
      setNotice('Rate saved.');
      await load();
    } catch (err) {
      setDialogError(err instanceof Error ? err.message : 'Could not save that rate');
    } finally {
      setBusy(false);
    }
  }

  // Newest year first, which is the one anybody is looking for.
  const years = [...new Set(rates.map((rate) => rate.tax_year))].sort((a, b) => b - a);

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', p: 6 }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Box>
      <PageHeader
        title="Corporate tax rates"
        description="The firm's agreed figures. Reference only — nothing here computes a provision."
        action={
          isAdmin ? (
            <Button
              variant="contained"
              startIcon={<AddIcon />}
              onClick={() => setEditing(true)}
            >
              Set a rate
            </Button>
          ) : undefined
        }
      />

      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}
      {notice && (
        <Alert severity="success" sx={{ mb: 2 }} onClose={() => setNotice(null)}>
          {notice}
        </Alert>
      )}

      <Alert severity="info" sx={{ mb: 3 }}>
        These are typed in and maintained by the firm. Nothing validates them against the
        legislation, and nothing updates them when a budget passes — check them at the
        start of each filing season.
      </Alert>

      {rates.length === 0 ? (
        <Alert severity="warning">
          No rates recorded.{' '}
          {isAdmin
            ? 'Add the federal and provincial rates the firm uses.'
            : 'An administrator needs to add them.'}
        </Alert>
      ) : (
        years.map((year) => (
          <Paper key={year} variant="outlined" sx={{ p: 3, mb: 2 }}>
            <Typography variant="h6" sx={{ mb: 1 }}>
              {year}
            </Typography>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Jurisdiction</TableCell>
                  <TableCell>Kind</TableCell>
                  <TableCell align="right">Rate</TableCell>
                  <TableCell>Note</TableCell>
                  {isAdmin && <TableCell align="right" />}
                </TableRow>
              </TableHead>
              <TableBody>
                {rates
                  .filter((rate) => rate.tax_year === year)
                  .map((rate) => (
                    <TableRow key={rate.id}>
                      <TableCell>{rate.jurisdiction}</TableCell>
                      <TableCell>{KIND_LABEL[rate.kind] ?? rate.kind}</TableCell>
                      <TableCell align="right">{rate.rate_percent}%</TableCell>
                      <TableCell>
                        <Typography variant="caption" color="text.secondary">
                          {rate.notes || '—'}
                        </Typography>
                      </TableCell>
                      {isAdmin && (
                        <TableCell align="right">
                          <Button size="small" onClick={() => edit(rate)}>
                            Edit
                          </Button>
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
              </TableBody>
            </Table>
          </Paper>
        ))
      )}

      <Dialog
        open={editing}
        onClose={() => {
          setEditing(false);
          setDialogError(null);
        }}
        maxWidth="sm"
        fullWidth
      >
        <DialogTitle>Set a rate</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {dialogError && <Alert severity="error">{dialogError}</Alert>}
            <Typography variant="body2" color="text.secondary">
              Saving over an existing jurisdiction, year and kind replaces that rate.
            </Typography>
            <Stack direction="row" spacing={2}>
              <TextField
                select
                label="Jurisdiction"
                fullWidth
                value={draft.jurisdiction}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, jurisdiction: event.target.value }))
                }
              >
                {JURISDICTIONS.map((code) => (
                  <MenuItem key={code} value={code}>
                    {code}
                  </MenuItem>
                ))}
              </TextField>
              <TextField
                label="Tax year"
                fullWidth
                value={draft.tax_year}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, tax_year: event.target.value }))
                }
              />
            </Stack>
            <Stack direction="row" spacing={2}>
              <TextField
                select
                label="Kind"
                fullWidth
                value={draft.kind}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, kind: event.target.value }))
                }
              >
                <MenuItem value="general">General</MenuItem>
                <MenuItem value="small_business">Small business</MenuItem>
              </TextField>
              <TextField
                label="Rate %"
                fullWidth
                value={draft.rate_percent}
                onChange={(event) =>
                  setDraft((current) => ({ ...current, rate_percent: event.target.value }))
                }
              />
            </Stack>
            <TextField
              label="Note"
              multiline
              minRows={2}
              placeholder="e.g. Ontario small business rate, first $500,000 of active business income."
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
              setEditing(false);
              setDialogError(null);
            }}
          >
            Cancel
          </Button>
          <Button
            variant="contained"
            disabled={busy || draft.rate_percent.trim() === ''}
            onClick={() => void save()}
          >
            Save rate
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
