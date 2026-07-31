import PauseCircleIcon from '@mui/icons-material/PauseCircle';
import PlayCircleIcon from '@mui/icons-material/PlayCircle';
import RestartAltIcon from '@mui/icons-material/RestartAlt';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  CircularProgress,
  Divider,
  InputAdornment,
  MenuItem,
  Paper,
  Stack,
  Switch,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import {
  api,
  hasRole,
  REVIEW_MODE_LABEL,
  type AutomationStatus,
  type OperatorSetting,
  type ReviewMode,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

export default function AutomationSettings() {
  const { user } = useAuth();
  const isAdmin = hasRole(user, 'admin');
  const canPause = hasRole(user, 'reviewer');

  const [settings, setSettings] = useState<OperatorSetting[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [status, setStatus] = useState<AutomationStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [found, currentStatus] = await Promise.all([
        api.get<OperatorSetting[]>('/api/automation/settings'),
        api.get<AutomationStatus>('/api/automation/status'),
      ]);
      setSettings(found);
      setStatus(currentStatus);
      setDrafts(
        Object.fromEntries(
          found.map((setting) => [setting.key, formatValue(setting)]),
        ),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the settings');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  function formatValue(setting: OperatorSetting): string {
    if (Array.isArray(setting.value)) return setting.value.join(', ');
    return String(setting.value);
  }

  async function save(setting: OperatorSetting, rawValue?: unknown) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const value = rawValue !== undefined ? rawValue : drafts[setting.key];
      const updated = await api.put<OperatorSetting[]>(
        `/api/automation/settings/${setting.key}`,
        { value },
      );
      setSettings(updated);
      setNotice(`${setting.label} saved.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save that setting');
    } finally {
      setBusy(false);
    }
  }

  async function reset(setting: OperatorSetting) {
    setBusy(true);
    setError(null);
    try {
      setSettings(
        await api.delete<OperatorSetting[]>(`/api/automation/settings/${setting.key}`),
      );
      setNotice(`${setting.label} reset to the deployed value.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not reset that setting');
    } finally {
      setBusy(false);
    }
  }

  async function togglePause(paused: boolean) {
    setBusy(true);
    setError(null);
    try {
      await api.post<OperatorSetting[]>('/api/automation/pause', {
        paused,
        reason: paused ? 'Paused from the dashboard.' : '',
      });
      setNotice(paused ? 'All automation is paused.' : 'Automation resumed.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change the pause');
    } finally {
      setBusy(false);
    }
  }

  if (loading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', py: 8 }}>
        <CircularProgress />
      </Box>
    );
  }

  const paused = status?.paused ?? false;
  const editable = settings.filter((setting) => setting.key !== 'automation_paused');

  return (
    <Box>
      <PageHeader
        title="Automation settings"
        description="Firm-wide defaults, and the controls for stopping everything."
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

      <Paper
        variant="outlined"
        sx={{ p: 3, mb: 3, borderColor: paused ? 'error.main' : undefined }}
      >
        <Stack direction="row" justifyContent="space-between" alignItems="center">
          <Box>
            <Typography variant="h6">
              {paused ? 'Automation is paused' : 'Automation is running'}
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {paused
                ? 'No bookkeeping runs will start and nothing will be uploaded to Karbon.'
                : 'Runs proceed on schedule, subject to each client’s own review mode.'}
            </Typography>
          </Box>
          {canPause && (
            <Button
              variant="contained"
              color={paused ? 'success' : 'error'}
              startIcon={paused ? <PlayCircleIcon /> : <PauseCircleIcon />}
              disabled={busy}
              onClick={() => void togglePause(!paused)}
            >
              {paused ? 'Resume everything' : 'Pause everything'}
            </Button>
          )}
        </Stack>
      </Paper>

      {!isAdmin && (
        <Alert severity="info" sx={{ mb: 3 }}>
          <AlertTitle>Read-only</AlertTitle>
          These settings apply to every client at once, so changing them is an admin action.
          Pausing is not — anyone who has noticed something wrong can stop the automation.
        </Alert>
      )}

      <Stack spacing={2}>
        {editable.map((setting) => (
          <Paper key={setting.key} variant="outlined" sx={{ p: 3 }}>
            <Stack
              direction="row"
              justifyContent="space-between"
              alignItems="flex-start"
              sx={{ mb: 1 }}
            >
              <Box>
                <Typography variant="subtitle1">{setting.label}</Typography>
                <Typography variant="body2" color="text.secondary">
                  {setting.description}
                </Typography>
              </Box>
              <Tooltip
                title={
                  setting.source === 'dashboard'
                    ? `Set here${setting.updated_by_email ? ` by ${setting.updated_by_email}` : ''}. The deployed value is ${JSON.stringify(setting.default)}.`
                    : `Coming from the deployment${setting.env_var ? ` (${setting.env_var})` : ''}.`
                }
              >
                <Chip
                  size="small"
                  variant="outlined"
                  color={setting.source === 'dashboard' ? 'primary' : 'default'}
                  label={setting.source === 'dashboard' ? 'Set here' : 'From the deployment'}
                />
              </Tooltip>
            </Stack>

            <Stack direction="row" spacing={2} alignItems="center" sx={{ mt: 2 }}>
              {setting.kind === 'review_mode' ? (
                <TextField
                  select
                  size="small"
                  sx={{ minWidth: 340 }}
                  disabled={!isAdmin}
                  value={drafts[setting.key] ?? ''}
                  onChange={(event) =>
                    setDrafts({ ...drafts, [setting.key]: event.target.value })
                  }
                >
                  {(Object.keys(REVIEW_MODE_LABEL) as ReviewMode[]).map((mode) => (
                    <MenuItem key={mode} value={mode}>
                      {REVIEW_MODE_LABEL[mode]}
                    </MenuItem>
                  ))}
                </TextField>
              ) : setting.kind === 'patterns' ? (
                <TextField
                  size="small"
                  fullWidth
                  multiline
                  disabled={!isAdmin}
                  helperText="Comma separated."
                  value={drafts[setting.key] ?? ''}
                  onChange={(event) =>
                    setDrafts({ ...drafts, [setting.key]: event.target.value })
                  }
                />
              ) : (
                <TextField
                  size="small"
                  type="number"
                  sx={{ width: 200 }}
                  disabled={!isAdmin}
                  inputProps={
                    setting.kind === 'fraction'
                      ? { min: 0, max: 1, step: 0.05 }
                      : setting.kind === 'money'
                        ? { min: 0, step: 100 }
                        : setting.kind === 'percent'
                          ? { min: 0, step: 1 }
                          : { min: 0, step: 5 }
                  }
                  InputProps={
                    setting.kind === 'money'
                      ? { startAdornment: <InputAdornment position="start">$</InputAdornment> }
                      : setting.kind === 'percent'
                        ? { endAdornment: <InputAdornment position="end">%</InputAdornment> }
                        : undefined
                  }
                  value={drafts[setting.key] ?? ''}
                  onChange={(event) =>
                    setDrafts({ ...drafts, [setting.key]: event.target.value })
                  }
                />
              )}

              {isAdmin && (
                <>
                  <Button
                    variant="contained"
                    size="small"
                    disabled={busy}
                    onClick={() => void save(setting)}
                  >
                    Save
                  </Button>
                  {setting.source === 'dashboard' && (
                    <Tooltip title="Drop the override and use the deployed value again">
                      <Button
                        size="small"
                        startIcon={<RestartAltIcon />}
                        disabled={busy}
                        onClick={() => void reset(setting)}
                      >
                        Reset
                      </Button>
                    </Tooltip>
                  )}
                </>
              )}
            </Stack>

            {setting.updated_at && (
              <Typography variant="caption" color="text.secondary" sx={{ mt: 1, display: 'block' }}>
                Last changed {new Date(setting.updated_at).toLocaleString()}
                {setting.updated_by_email && ` by ${setting.updated_by_email}`}
                {setting.note && ` — ${setting.note}`}
              </Typography>
            )}
          </Paper>
        ))}
      </Stack>

      <Divider sx={{ my: 4 }} />

      <Typography variant="body2" color="text.secondary">
        Per-client review modes and confidence thresholds live on{' '}
        <strong>Client settings</strong>, and override everything here. Per-work-item review
        modes override both.
      </Typography>
      <Stack direction="row" spacing={1} sx={{ mt: 2 }}>
        <Switch checked disabled size="small" />
        <Typography variant="caption" color="text.secondary" sx={{ alignSelf: 'center' }}>
          Every change on this page is recorded in the audit history with the old and new
          value.
        </Typography>
      </Stack>
    </Box>
  );
}
