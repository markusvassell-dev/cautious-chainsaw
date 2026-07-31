/**
 * The three things an accountant does around a finished run that are not "read what the
 * model produced": check what moved against last year, add the entries the model could
 * never have known about, and put names on the file.
 *
 * They sit together because they are the closing sequence of a year-end, done in roughly
 * this order, and splitting them across three screens would mean three round trips
 * through the navigation for one piece of work.
 */

import AssignmentTurnedInIcon from '@mui/icons-material/AssignmentTurnedIn';
import PlaylistAddIcon from '@mui/icons-material/PlaylistAdd';
import TrendingUpIcon from '@mui/icons-material/TrendingUp';
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Tooltip,
  Typography,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useCallback, useEffect, useState } from 'react';

import {
  api,
  formatMoney,
  SIGN_OFF_LABEL,
  SIGN_OFF_ORDER,
  type BookkeepingRun,
  type EntryTemplate,
  type SignOff,
  type SignOffRole,
  type TemplateApplyResult,
  type VarianceReport,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';

export default function RunYearEnd({
  run,
  canManage,
  onEntriesChanged,
}: {
  run: BookkeepingRun;
  canManage: boolean;
  onEntriesChanged: () => void;
}) {
  const { user } = useAuth();
  const [variance, setVariance] = useState<VarianceReport | null>(null);
  const [templates, setTemplates] = useState<EntryTemplate[]>([]);
  const [signOffs, setSignOffs] = useState<SignOff[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string[]>([]);

  const load = useCallback(async () => {
    setError(null);
    try {
      const [report, available, signed] = await Promise.all([
        api.get<VarianceReport>(`/api/runs/${run.id}/variance`),
        api.get<EntryTemplate[]>(
          `/api/entry-templates?client_ref=${encodeURIComponent(run.client_ref)}`,
        ),
        api.get<SignOff[]>(`/api/runs/${run.id}/sign-off`),
      ]);
      setVariance(report);
      setTemplates(available);
      setSignOffs(signed);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the year-end panel');
    }
  }, [run.id, run.client_ref]);

  useEffect(() => {
    void load();
  }, [load]);

  async function applyTemplate(template: EntryTemplate) {
    setBusy(true);
    setError(null);
    setNotice([]);
    try {
      const result = await api.post<TemplateApplyResult>(
        `/api/entry-templates/${template.id}/apply`,
        { run_id: run.id },
      );
      setNotice([`${template.name} added as a pending entry.`, ...result.warnings]);
      onEntriesChanged();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not apply that entry');
    } finally {
      setBusy(false);
    }
  }

  async function toggleSignOff(role: SignOffRole, held: SignOff | undefined) {
    setBusy(true);
    setError(null);
    try {
      const updated =
        held && held.signed_by_email === user?.email
          ? await api.delete<SignOff[]>(`/api/runs/${run.id}/sign-off/${role}`)
          : await api.post<SignOff[]>(`/api/runs/${run.id}/sign-off`, { role });
      setSignOffs(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not change the sign-off');
    } finally {
      setBusy(false);
    }
  }

  const held = new Map(signOffs.map((item) => [item.role, item]));

  return (
    <Stack spacing={1}>
      {error && (
        <Alert severity="error" onClose={() => setError(null)}>
          {error}
        </Alert>
      )}
      {notice.length > 0 && (
        <Alert severity="info" onClose={() => setNotice([])}>
          {notice.map((line) => (
            <div key={line}>{line}</div>
          ))}
        </Alert>
      )}

      {/* --- Prior-year variance --- */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <TrendingUpIcon fontSize="small" sx={{ mr: 1, color: 'text.secondary' }} />
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            Prior-year variance
            {variance?.flagged.length ? ` (${variance.flagged.length})` : ''}
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          {variance === null ? (
            <Typography variant="body2" color="text.secondary">
              Loading…
            </Typography>
          ) : (
            <>
              <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
                {variance.summary}
              </Typography>
              {variance.checked && (
                <Typography variant="caption" color="text.secondary" sx={{ mb: 1, display: 'block' }}>
                  Flagged when an account moved at least {formatMoney(variance.threshold_amount)}{' '}
                  <strong>and</strong> at least {variance.threshold_percent}%. Both must be
                  exceeded, so a large account drifting 1% and a tiny account doubling are
                  both left alone.
                </Typography>
              )}
              {variance.flagged.length > 0 && (
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell>Account</TableCell>
                      <TableCell align="right">{variance.prior_label || 'Prior'}</TableCell>
                      <TableCell align="right">This year</TableCell>
                      <TableCell align="right">Change</TableCell>
                      <TableCell align="right">%</TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {variance.flagged.map((line) => (
                      <TableRow key={line.account_code}>
                        <TableCell>
                          {line.account_code} {line.account_name}
                          {line.is_new_account && (
                            <Chip size="small" label="new" sx={{ ml: 1 }} />
                          )}
                          {line.disappeared && (
                            <Chip size="small" label="nil this year" sx={{ ml: 1 }} />
                          )}
                        </TableCell>
                        <TableCell align="right">{formatMoney(line.prior)}</TableCell>
                        <TableCell align="right">{formatMoney(line.current)}</TableCell>
                        <TableCell align="right">{formatMoney(line.change)}</TableCell>
                        <TableCell align="right">
                          {line.percent === null ? '—' : `${line.percent}%`}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </>
          )}
        </AccordionDetails>
      </Accordion>

      {/* --- Standard year-end entries --- */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <PlaylistAddIcon fontSize="small" sx={{ mr: 1, color: 'text.secondary' }} />
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            Standard year-end entries ({templates.length})
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          {templates.length === 0 ? (
            <Typography variant="body2" color="text.secondary">
              None defined. Amortization, accruals, the bonus and the tax provision are the
              usual ones — set them up once and apply them each year.
            </Typography>
          ) : (
            <Table size="small">
              <TableBody>
                {templates.map((template) => (
                  <TableRow key={template.id}>
                    <TableCell>
                      {template.name}
                      {template.scope === 'firm_wide' && (
                        <Chip size="small" variant="outlined" label="firm" sx={{ ml: 1 }} />
                      )}
                      {!template.is_complete && (
                        <Tooltip title="Some lines have no amount. The entry arrives with them at zero for you to fill in.">
                          <Chip
                            size="small"
                            color="warning"
                            label="amounts blank"
                            sx={{ ml: 1 }}
                          />
                        </Tooltip>
                      )}
                    </TableCell>
                    <TableCell sx={{ color: 'text.secondary' }}>
                      {template.lines.length} line(s)
                      {template.times_applied > 0 && ` · used ${template.times_applied}×`}
                    </TableCell>
                    <TableCell align="right">
                      {canManage && (
                        <Button
                          size="small"
                          disabled={busy}
                          onClick={() => void applyTemplate(template)}
                        >
                          Add to this run
                        </Button>
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </AccordionDetails>
      </Accordion>

      {/* --- Sign-off --- */}
      <Accordion disableGutters variant="outlined">
        <AccordionSummary expandIcon={<ExpandMoreIcon />}>
          <AssignmentTurnedInIcon fontSize="small" sx={{ mr: 1, color: 'text.secondary' }} />
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            Sign-off ({signOffs.length}/3)
          </Typography>
        </AccordionSummary>
        <AccordionDetails>
          <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
            Who prepared the file, who reviewed it, and who takes responsibility for it
            leaving the firm. One person cannot hold two capacities — a review of your own
            work is not a review. This is the record, not a gate: it does not block upload.
          </Typography>
          <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
            {SIGN_OFF_ORDER.map((role) => {
              const signature = held.get(role);
              const mine = signature?.signed_by_email === user?.email;
              return (
                <Tooltip
                  key={role}
                  title={
                    signature
                      ? `${signature.signed_by_email} on ${new Date(
                          signature.signed_at,
                        ).toLocaleDateString()}`
                      : `Sign as ${SIGN_OFF_LABEL[role].toLowerCase()}`
                  }
                >
                  <span>
                    <Button
                      size="small"
                      variant={signature ? 'contained' : 'outlined'}
                      color={signature ? 'primary' : 'inherit'}
                      disabled={busy || !canManage || (!!signature && !mine)}
                      onClick={() => void toggleSignOff(role, signature)}
                    >
                      {SIGN_OFF_LABEL[role]}
                      {signature ? ` · ${signature.signed_by_email.split('@')[0]}` : ''}
                    </Button>
                  </span>
                </Tooltip>
              );
            })}
          </Stack>
          {signOffs.length === 0 && (
            <Box sx={{ mt: 1 }}>
              <Alert severity="info" variant="outlined">
                <AlertTitle>Not signed</AlertTitle>
                Nobody has put their name to this file yet.
              </Alert>
            </Box>
          )}
        </AccordionDetails>
      </Accordion>
    </Stack>
  );
}
