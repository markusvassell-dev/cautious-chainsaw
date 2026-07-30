import RefreshIcon from '@mui/icons-material/Refresh';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  CircularProgress,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import { api, type Capability, type CapabilityReport, type RuntimeSettings } from '../api/client';
import PageHeader from '../components/PageHeader';

const STATUS_STYLE: Record<
  Capability['status'],
  { label: string; color: 'success' | 'error' | 'warning' | 'default' }
> = {
  supported: { label: 'Available', color: 'success' },
  unsupported: { label: 'Not available', color: 'error' },
  unknown: { label: 'Unresolved', color: 'warning' },
  not_configured: { label: 'Not configured', color: 'default' },
};

export default function KarbonSettings() {
  const [report, setReport] = useState<CapabilityReport | null>(null);
  const [settings, setSettings] = useState<RuntimeSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (refresh = false) => {
    setLoading(true);
    setError(null);
    try {
      const [capabilityReport, runtimeSettings] = await Promise.all([
        api.get<CapabilityReport>(`/api/karbon/capabilities${refresh ? '?refresh=true' : ''}`),
        api.get<RuntimeSettings>('/api/settings/runtime'),
      ]);
      setReport(capabilityReport);
      setSettings(runtimeSettings);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load capability report');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <Box>
      <PageHeader
        title="Karbon integration"
        description="What the Karbon API can actually do for this tenant, checked at runtime."
        action={
          <Button
            startIcon={<RefreshIcon />}
            onClick={() => void load(true)}
            disabled={loading}
            variant="outlined"
          >
            Re-check
          </Button>
        }
      />

      {error && (
        <Alert severity="error" sx={{ mb: 3 }}>
          {error}
        </Alert>
      )}

      {loading && !report ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : (
        report && (
          <Stack spacing={3}>
            {!report.configured && (
              <Alert severity="warning">
                <AlertTitle>Karbon credentials are not configured</AlertTitle>
                Set <code>KARBON_APPLICATION_ID</code> and <code>KARBON_ACCESS_KEY</code> in the
                environment, then re-check. The Application ID comes from registering an
                application in the Karbon developer portal; the Access Key from Karbon under
                Settings &rsaquo; Connected Apps &rsaquo; Manage.
              </Alert>
            )}

            {report.blocking.length > 0 && report.configured && (
              <Alert severity="warning">
                <AlertTitle>{report.blocking.length} capability check(s) unresolved</AlertTitle>
                Run the full Phase&nbsp;0 probe for detail and evidence:
                <Box component="code" sx={{ display: 'block', mt: 1 }}>
                  python scripts/karbon_probe.py --markdown
                </Box>
              </Alert>
            )}

            <TableContainer component={Paper} variant="outlined">
              <Table>
                <TableHead>
                  <TableRow>
                    <TableCell sx={{ fontWeight: 600 }}>Capability</TableCell>
                    <TableCell sx={{ fontWeight: 600, width: 150 }}>Status</TableCell>
                    <TableCell sx={{ fontWeight: 600 }}>Detail</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {report.capabilities.map((capability) => {
                    const style = STATUS_STYLE[capability.status];
                    return (
                      <TableRow key={capability.key}>
                        <TableCell>
                          <Typography variant="body2" fontWeight={500}>
                            {capability.question}
                          </Typography>
                          {capability.consequence && (
                            <Typography variant="caption" color="text.secondary">
                              {capability.consequence}
                            </Typography>
                          )}
                        </TableCell>
                        <TableCell>
                          <Chip size="small" label={style.label} color={style.color} />
                        </TableCell>
                        <TableCell>
                          <Typography variant="body2" color="text.secondary">
                            {capability.detail}
                          </Typography>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </TableContainer>

            {settings && (
              <Paper variant="outlined" sx={{ p: 3 }}>
                <Typography variant="h6" gutterBottom>
                  Configuration
                </Typography>
                <Stack spacing={1}>
                  <Detail label="Environment" value={settings.environment} />
                  <Detail label="Karbon base URL" value={settings.karbon_base_url} />
                  <Detail label="AI model" value={settings.ai_model} />
                  <Detail
                    label="AI credentials"
                    value={settings.ai_configured ? 'Configured' : 'Not configured'}
                  />
                  <Detail
                    label="Work item name patterns"
                    value={settings.karbon_work_item_patterns.join(', ')}
                  />
                </Stack>
                <Typography variant="caption" color="text.secondary" sx={{ mt: 2, display: 'block' }}>
                  Credentials themselves are never sent to the browser — only whether they are
                  present. Editing these values from the dashboard arrives with Phase&nbsp;2.
                </Typography>
              </Paper>
            )}
          </Stack>
        )
      )}
    </Box>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <Box sx={{ display: 'flex', gap: 2 }}>
      <Typography variant="body2" color="text.secondary" sx={{ minWidth: 200 }}>
        {label}
      </Typography>
      <Typography variant="body2" sx={{ wordBreak: 'break-word' }}>
        {value}
      </Typography>
    </Box>
  );
}
