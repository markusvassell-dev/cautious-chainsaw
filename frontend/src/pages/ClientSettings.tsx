import PushPinIcon from '@mui/icons-material/PushPin';
import PushPinOutlinedIcon from '@mui/icons-material/PushPinOutlined';
import SearchIcon from '@mui/icons-material/Search';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  CircularProgress,
  Divider,
  FormControlLabel,
  IconButton,
  MenuItem,
  Paper,
  Stack,
  Switch,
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
  hasRole,
  REVIEW_MODE_LABEL,
  type BaselineSelection,
  type ClientSettings as ClientSettingsType,
  type EffectiveSettings,
  type PriorYearDocument,
  type PackageReadiness,
  type PriorYearPackage,
  type ReviewMode,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const INHERIT = '__inherit__';

export default function ClientSettings() {
  const { user } = useAuth();
  const canManage = hasRole(user, 'reviewer');

  const [clients, setClients] = useState<ClientSettingsType[]>([]);
  const [selected, setSelected] = useState<string>('');
  const [draft, setDraft] = useState<ClientSettingsType | null>(null);
  const [effective, setEffective] = useState<EffectiveSettings | null>(null);
  const [packages, setPackages] = useState<PriorYearPackage[]>([]);
  const [baseline, setBaseline] = useState<BaselineSelection | null>(null);
  const [contents, setContents] = useState<Record<number, PriorYearDocument[]>>({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const found = await api.get<ClientSettingsType[]>('/api/clients');
        setClients(found);
        if (found.length > 0) setSelected(found[0].client_ref);
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Could not load clients');
      } finally {
        setLoading(false);
      }
    })();
  }, []);

  const loadClient = useCallback(async (clientRef: string) => {
    if (!clientRef) return;
    setError(null);
    try {
      const [client, resolved, found, chosen] = await Promise.all([
        api.get<ClientSettingsType>(`/api/clients/${encodeURIComponent(clientRef)}`),
        api.get<EffectiveSettings>(`/api/clients/${encodeURIComponent(clientRef)}/effective-settings`),
        api.get<PriorYearPackage[]>(`/api/clients/${encodeURIComponent(clientRef)}/prior-year`),
        api.get<BaselineSelection>(`/api/clients/${encodeURIComponent(clientRef)}/baseline`),
      ]);
      setDraft(client);
      setEffective(resolved);
      setPackages(found);
      setBaseline(chosen);
      setContents({});
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load this client');
    }
  }, []);

  useEffect(() => {
    void loadClient(selected);
  }, [selected, loadClient]);

  async function save() {
    if (!draft) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.patch<ClientSettingsType>(`/api/clients/${encodeURIComponent(draft.client_ref)}`, {
        name: draft.name,
        country: draft.country,
        tax_type: draft.tax_type,
        client_type: draft.client_type,
        bookkeeping_workflow: draft.bookkeeping_workflow,
        fiscal_year_end: draft.fiscal_year_end,
        review_mode: draft.review_mode,
        confidence_threshold: draft.confidence_threshold,
        automation_paused: draft.automation_paused,
        pause_reason: draft.pause_reason,
        notes: draft.notes,
      });
      setNotice('Settings saved.');
      await loadClient(draft.client_ref);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save');
    } finally {
      setBusy(false);
    }
  }

  async function discover() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const found = await api.post<PriorYearPackage[]>(
        `/api/clients/${selected}/prior-year/discover`,
      );
      setPackages(found);
      setNotice(
        found.length === 0
          ? 'No completed prior-year work items were found in Karbon for this client.'
          : `Found ${found.length} prior-year package(s).`,
      );
      await loadClient(selected);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Discovery failed');
    } finally {
      setBusy(false);
    }
  }

  async function togglePin(pkg: PriorYearPackage) {
    setError(null);
    try {
      await api.post<PriorYearPackage>(`/api/prior-year/${pkg.id}/pin`, {
        pinned: !pkg.is_pinned,
      });
      await loadClient(selected);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change the pin');
    }
  }

  async function loadContents(pkg: PriorYearPackage) {
    if (contents[pkg.id]) return;
    try {
      const documents = await api.get<PriorYearDocument[]>(
        `/api/prior-year/${pkg.id}/documents`,
      );
      setContents((current) => ({ ...current, [pkg.id]: documents }));
    } catch {
      setContents((current) => ({ ...current, [pkg.id]: [] }));
    }
  }

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', py: 8 }}>
        <CircularProgress />
      </Box>
    );
  }

  // The backend sends {} when there is no package at all, so every field is optional.
  const readiness = baseline?.readiness as Partial<PackageReadiness> | undefined;

  return (
    <Box>
      <PageHeader
        title="Client settings"
        description="Jurisdiction, workflow, review mode, and the prior-year baseline each run compares against."
      />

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

      {clients.length === 0 ? (
        <Alert severity="info">
          No clients yet. They are created automatically as Karbon work items are discovered —
          run a sync from the <strong>Work items</strong> page.
        </Alert>
      ) : (
        <Stack spacing={3}>
          <TextField
            select
            label="Client"
            value={selected}
            onChange={(event) => setSelected(event.target.value)}
            sx={{ maxWidth: 420 }}
          >
            {clients.map((client) => (
              <MenuItem key={client.client_ref} value={client.client_ref}>
                {client.name || client.client_ref}
              </MenuItem>
            ))}
          </TextField>

          {draft && (
            <Paper variant="outlined" sx={{ p: 3 }}>
              <Typography variant="h6" gutterBottom>
                Jurisdiction and workflow
              </Typography>
              <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                This system is not Canada-only. T2 is one workflow among several.
              </Typography>

              <Box
                sx={{
                  display: 'grid',
                  gap: 2,
                  gridTemplateColumns: {
                    xs: '1fr',
                    sm: 'repeat(2, 1fr)',
                    md: 'repeat(4, 1fr)',
                  },
                }}
              >
                <Box>
                  <TextField
                    fullWidth
                    label="Country"
                    helperText="ISO code, e.g. CA, US, GB"
                    value={draft.country}
                    disabled={!canManage}
                    onChange={(event) =>
                      setDraft({ ...draft, country: event.target.value.toUpperCase().slice(0, 2) })
                    }
                  />
                </Box>
                <Box>
                  <TextField
                    fullWidth
                    label="Tax type"
                    helperText="e.g. T2, CT600, 1120"
                    value={draft.tax_type}
                    disabled={!canManage}
                    onChange={(event) => setDraft({ ...draft, tax_type: event.target.value })}
                  />
                </Box>
                <Box>
                  <TextField
                    fullWidth
                    label="Client type"
                    value={draft.client_type}
                    disabled={!canManage}
                    onChange={(event) => setDraft({ ...draft, client_type: event.target.value })}
                  />
                </Box>
                <Box>
                  <TextField
                    fullWidth
                    label="Fiscal year end"
                    helperText="MM-DD"
                    value={draft.fiscal_year_end}
                    disabled={!canManage}
                    onChange={(event) =>
                      setDraft({ ...draft, fiscal_year_end: event.target.value })
                    }
                  />
                </Box>
              </Box>

              <Divider sx={{ my: 3 }} />

              <Typography variant="h6" gutterBottom>
                Review and automation
              </Typography>
              <Box
                sx={{
                  display: 'grid',
                  gap: 2,
                  gridTemplateColumns: { xs: '1fr', md: 'repeat(2, 1fr)' },
                }}
              >
                <Box>
                  <TextField
                    select
                    fullWidth
                    label="Review mode"
                    value={draft.review_mode ?? INHERIT}
                    disabled={!canManage}
                    helperText={
                      effective
                        ? `Currently resolving to “${REVIEW_MODE_LABEL[effective.review_mode]}” from the ${effective.review_mode_source}.`
                        : ' '
                    }
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        review_mode:
                          event.target.value === INHERIT
                            ? null
                            : (event.target.value as ReviewMode),
                      })
                    }
                  >
                    <MenuItem value={INHERIT}>Inherit the firm default</MenuItem>
                    {(Object.keys(REVIEW_MODE_LABEL) as ReviewMode[]).map((mode) => (
                      <MenuItem key={mode} value={mode}>
                        {REVIEW_MODE_LABEL[mode]}
                      </MenuItem>
                    ))}
                  </TextField>
                </Box>
                <Box>
                  <TextField
                    fullWidth
                    type="number"
                    label="Confidence threshold"
                    inputProps={{ min: 0, max: 1, step: 0.05 }}
                    value={draft.confidence_threshold ?? ''}
                    disabled={!canManage}
                    placeholder="Inherit"
                    helperText={
                      effective
                        ? `Currently ${effective.confidence_threshold} from the ${effective.confidence_threshold_source}. Leave blank to inherit.`
                        : ' '
                    }
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        confidence_threshold:
                          event.target.value === '' ? null : Number(event.target.value),
                      })
                    }
                  />
                </Box>
                <Box sx={{ gridColumn: '1 / -1' }}>
                  <FormControlLabel
                    control={
                      <Switch
                        checked={draft.automation_paused}
                        disabled={!canManage}
                        onChange={(event) =>
                          setDraft({ ...draft, automation_paused: event.target.checked })
                        }
                      />
                    }
                    label="Pause automation for this client"
                  />
                  {draft.automation_paused && (
                    <TextField
                      fullWidth
                      label="Why is it paused?"
                      value={draft.pause_reason}
                      disabled={!canManage}
                      sx={{ mt: 1 }}
                      onChange={(event) =>
                        setDraft({ ...draft, pause_reason: event.target.value })
                      }
                    />
                  )}
                </Box>
                <Box sx={{ gridColumn: '1 / -1' }}>
                  <TextField
                    fullWidth
                    multiline
                    minRows={2}
                    label="Notes"
                    value={draft.notes}
                    disabled={!canManage}
                    onChange={(event) => setDraft({ ...draft, notes: event.target.value })}
                  />
                </Box>
              </Box>

              {canManage && (
                <Button
                  variant="contained"
                  sx={{ mt: 3 }}
                  onClick={() => void save()}
                  disabled={busy}
                >
                  Save settings
                </Button>
              )}
            </Paper>
          )}

          <Paper variant="outlined" sx={{ p: 3 }}>
            <Stack
              direction="row"
              justifyContent="space-between"
              alignItems="center"
              sx={{ mb: 1 }}
            >
              <Typography variant="h6">Prior-year baseline</Typography>
              {canManage && (
                <Button
                  startIcon={<SearchIcon />}
                  onClick={() => void discover()}
                  disabled={busy}
                >
                  Search Karbon
                </Button>
              )}
            </Stack>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
              A prior-year trial balance is never required. Workpapers, spreadsheets, PDFs,
              CSVs, prior journal entries and schedules all work as a baseline.
            </Typography>

            {baseline && (
              <Alert
                severity={
                  !baseline.package ? 'warning' : readiness?.usable ? 'success' : 'warning'
                }
                sx={{ mb: 2 }}
              >
                <AlertTitle>
                  {baseline.package
                    ? `Runs will use “${baseline.package.label}”`
                    : 'No baseline available'}
                </AlertTitle>
                {baseline.reason}
                {readiness && readiness.document_count !== undefined && (
                  <Box sx={{ mt: 1 }}>
                    {readiness.readable} of {readiness.document_count} document(s) can be read.
                    {readiness.problems && readiness.problems.length > 0 && (
                      <ul style={{ margin: '4px 0 0 16px' }}>
                        {readiness.problems.map((problem) => (
                          <li key={problem}>{problem}</li>
                        ))}
                      </ul>
                    )}
                  </Box>
                )}
              </Alert>
            )}

            {packages.length === 0 ? (
              <Typography variant="body2" color="text.secondary">
                No prior-year packages yet.
              </Typography>
            ) : (
              <TableContainer>
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell sx={{ fontWeight: 600 }}>Package</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Year</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Source</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>Documents</TableCell>
                      <TableCell sx={{ fontWeight: 600, width: 70 }}>Pin</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {packages.map((pkg) => (
                      <TableRow key={pkg.id} hover>
                        <TableCell>
                          <Typography variant="body2">{pkg.label}</Typography>
                          {pkg.period_end && (
                            <Typography variant="caption" color="text.secondary">
                              Period ending {new Date(pkg.period_end).toLocaleDateString()}
                            </Typography>
                          )}
                        </TableCell>
                        <TableCell>{pkg.tax_year || '—'}</TableCell>
                        <TableCell>
                          <Chip
                            size="small"
                            variant="outlined"
                            label={pkg.source === 'discovered' ? 'Found in Karbon' : 'Uploaded'}
                          />
                        </TableCell>
                        <TableCell>
                          <Button size="small" onClick={() => void loadContents(pkg)}>
                            {pkg.document_count} file(s)
                          </Button>
                          {contents[pkg.id] && (
                            <Stack sx={{ mt: 0.5 }}>
                              {contents[pkg.id].map((document) => (
                                <Typography
                                  key={document.document_id}
                                  variant="caption"
                                  color={document.readable ? 'text.secondary' : 'error'}
                                >
                                  {document.filename}
                                  {!document.readable && ` — ${document.reason}`}
                                </Typography>
                              ))}
                            </Stack>
                          )}
                        </TableCell>
                        <TableCell>
                          <Tooltip
                            title={
                              pkg.is_pinned
                                ? `Pinned by ${pkg.pinned_by_email ?? 'an administrator'}. Unpin to fall back to the most recent.`
                                : 'Pin this package so future runs always use it'
                            }
                          >
                            <span>
                              <IconButton
                                size="small"
                                disabled={!canManage}
                                onClick={() => void togglePin(pkg)}
                              >
                                {pkg.is_pinned ? (
                                  <PushPinIcon fontSize="small" color="primary" />
                                ) : (
                                  <PushPinOutlinedIcon fontSize="small" />
                                )}
                              </IconButton>
                            </span>
                          </Tooltip>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </TableContainer>
            )}
          </Paper>
        </Stack>
      )}
    </Box>
  );
}
