import BlockIcon from '@mui/icons-material/Block';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import EditIcon from '@mui/icons-material/Edit';
import HistoryIcon from '@mui/icons-material/History';
import SearchIcon from '@mui/icons-material/Search';
import {
  Alert,
  AlertTitle,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  InputAdornment,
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
  Tooltip,
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import {
  api,
  hasRole,
  RULE_SCOPE_LABEL,
  type MatchField,
  type Rule,
  type RuleScope,
  type RuleStatus,
} from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const STATUS: Record<RuleStatus, { label: string; color: 'default' | 'success' | 'warning' | 'error' }> = {
  proposed: { label: 'Awaiting an admin', color: 'warning' },
  active: { label: 'Active', color: 'success' },
  rejected: { label: 'Rejected', color: 'error' },
  superseded: { label: 'Superseded', color: 'default' },
  retired: { label: 'Retired', color: 'default' },
};

interface Draft {
  scope: RuleScope;
  match_field: MatchField;
  match_text: string;
  account_name: string;
  account_code: string;
  client_ref: string;
  note: string;
}

const EMPTY: Draft = {
  scope: 'client',
  match_field: 'description',
  match_text: '',
  account_name: '',
  account_code: '',
  client_ref: '',
  note: '',
};

export default function Rules() {
  const { user } = useAuth();
  const canManage = hasRole(user, 'reviewer');
  const isAdmin = hasRole(user, 'admin');

  const [rules, setRules] = useState<Rule[]>([]);
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [editing, setEditing] = useState<Rule | null>(null);
  const [history, setHistory] = useState<Rule[] | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const params = new URLSearchParams();
      if (search.trim()) params.set('search', search.trim());
      if (statusFilter) params.set('rule_status', statusFilter);
      const query = params.toString();
      setRules(await api.get<Rule[]>(`/api/rules${query ? `?${query}` : ''}`));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the rule book');
    } finally {
      setLoading(false);
    }
  }, [search, statusFilter]);

  useEffect(() => {
    void load();
  }, [load]);

  async function create() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const created = await api.post<Rule>('/api/rules', {
        ...draft,
        client_ref: draft.scope === 'firm_wide' ? '' : draft.client_ref,
      });
      setNotice(
        created.status === 'proposed'
          ? 'Proposed. A firm-wide rule applies to every client, so an admin has to approve it first.'
          : 'Rule saved and active.',
      );
      setCreateOpen(false);
      setDraft(EMPTY);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save that rule');
    } finally {
      setBusy(false);
    }
  }

  async function revise() {
    if (!editing) return;
    setBusy(true);
    setError(null);
    try {
      await api.post<Rule>(`/api/rules/${editing.id}/revise`, {
        match_text: editing.match_text,
        account_name: editing.account_name,
        account_code: editing.account_code,
        match_field: editing.match_field,
        note: editing.note,
      });
      setNotice('Saved as a new version. The previous one is kept for the audit trail.');
      setEditing(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not revise that rule');
    } finally {
      setBusy(false);
    }
  }

  async function decide(rule: Rule, approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      await api.post<Rule>(`/api/rules/${rule.id}/decision`, { approve });
      setNotice(approve ? 'Approved — it now applies to every client.' : 'Rejected.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not record that decision');
    } finally {
      setBusy(false);
    }
  }

  async function retire(rule: Rule) {
    setBusy(true);
    setError(null);
    try {
      await api.post<Rule>(`/api/rules/${rule.id}/retire`, { note: '' });
      setNotice('Retired. It no longer applies, and the record of what it did is kept.');
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not retire that rule');
    } finally {
      setBusy(false);
    }
  }

  async function showHistory(rule: Rule) {
    try {
      setHistory(await api.get<Rule[]>(`/api/rules/${rule.id}/history`));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load the history');
    }
  }

  const proposals = rules.filter((rule) => rule.status === 'proposed');

  return (
    <Box>
      <PageHeader
        title="Rule manager"
        description="Corrections the firm has made, and how they are applied from now on."
        action={
          canManage && (
            <Button variant="contained" onClick={() => setCreateOpen(true)}>
              New rule
            </Button>
          )
        }
      />

      <Alert severity="info" sx={{ mb: 3 }}>
        <AlertTitle>The narrowest scope wins</AlertTitle>
        A rule for one work item beats one for the client, which beats a firm-wide rule. A
        firm-wide rule applies to every client and needs an admin&rsquo;s approval first.
      </Alert>

      {proposals.length > 0 && isAdmin && (
        <Alert severity="warning" sx={{ mb: 3 }}>
          {proposals.length} firm-wide rule(s) are waiting for your approval.
        </Alert>
      )}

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

      <Stack direction="row" spacing={2} sx={{ mb: 2 }}>
        <TextField
          size="small"
          placeholder="Search the rule book"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          sx={{ minWidth: 280 }}
          InputProps={{
            startAdornment: (
              <InputAdornment position="start">
                <SearchIcon fontSize="small" />
              </InputAdornment>
            ),
          }}
        />
        <TextField
          select
          size="small"
          label="Status"
          value={statusFilter}
          onChange={(event) => setStatusFilter(event.target.value)}
          sx={{ minWidth: 180 }}
        >
          <MenuItem value="">All current</MenuItem>
          <MenuItem value="proposed">Awaiting approval</MenuItem>
          <MenuItem value="active">Active</MenuItem>
          <MenuItem value="retired">Retired</MenuItem>
          <MenuItem value="rejected">Rejected</MenuItem>
          <MenuItem value="superseded">Superseded versions</MenuItem>
        </TextField>
      </Stack>

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : rules.length === 0 ? (
        <Alert severity="info">
          No rules yet. They are created when a reviewer corrects a classification and
          chooses to save it, or by hand with <strong>New rule</strong>.
        </Alert>
      ) : (
        <TableContainer component={Paper} variant="outlined">
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600 }}>When</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Book to</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Scope</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Status</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Applied</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 180 }} />
              </TableRow>
            </TableHead>
            <TableBody>
              {rules.map((rule) => (
                <TableRow key={rule.id} hover>
                  <TableCell>
                    <Typography variant="body2">
                      {rule.match_field === 'description' ? 'description' : 'account name'}{' '}
                      contains &ldquo;{rule.match_text}&rdquo;
                    </Typography>
                    {rule.note && (
                      <Typography variant="caption" color="text.secondary">
                        {rule.note}
                      </Typography>
                    )}
                  </TableCell>
                  <TableCell>
                    {rule.account_name}
                    {rule.account_code && (
                      <Typography variant="caption" color="text.secondary">
                        {' '}
                        ({rule.account_code})
                      </Typography>
                    )}
                  </TableCell>
                  <TableCell>
                    <Chip size="small" variant="outlined" label={rule.scope_label} />
                  </TableCell>
                  <TableCell>
                    <Chip
                      size="small"
                      label={STATUS[rule.status].label}
                      color={STATUS[rule.status].color}
                    />
                    <Typography variant="caption" color="text.secondary" display="block">
                      v{rule.version}
                      {rule.created_by_email && ` · ${rule.created_by_email}`}
                    </Typography>
                  </TableCell>
                  <TableCell>
                    <Tooltip
                      title={
                        rule.times_applied === 0
                          ? 'This rule has never changed an entry — it may be wrong or obsolete'
                          : `Last applied ${rule.last_applied_at ? new Date(rule.last_applied_at).toLocaleString() : ''}`
                      }
                    >
                      <span>{rule.times_applied}×</span>
                    </Tooltip>
                  </TableCell>
                  <TableCell>
                    <Stack direction="row" spacing={0.5}>
                      <Tooltip title="Version history">
                        <Button size="small" onClick={() => void showHistory(rule)}>
                          <HistoryIcon fontSize="small" />
                        </Button>
                      </Tooltip>
                      {canManage && rule.status !== 'superseded' && (
                        <Tooltip title="Edit — saves a new version">
                          <Button size="small" onClick={() => setEditing({ ...rule })}>
                            <EditIcon fontSize="small" />
                          </Button>
                        </Tooltip>
                      )}
                      {isAdmin && rule.status === 'proposed' && (
                        <>
                          <Tooltip title="Approve for all clients">
                            <Button
                              size="small"
                              color="success"
                              disabled={busy}
                              onClick={() => void decide(rule, true)}
                            >
                              <CheckCircleIcon fontSize="small" />
                            </Button>
                          </Tooltip>
                          <Tooltip title="Reject">
                            <Button
                              size="small"
                              color="error"
                              disabled={busy}
                              onClick={() => void decide(rule, false)}
                            >
                              <BlockIcon fontSize="small" />
                            </Button>
                          </Tooltip>
                        </>
                      )}
                      {canManage && rule.status === 'active' && (
                        <Tooltip title="Retire — stops it applying, keeps the record">
                          <Button size="small" disabled={busy} onClick={() => void retire(rule)}>
                            <BlockIcon fontSize="small" />
                          </Button>
                        </Tooltip>
                      )}
                    </Stack>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      {/* Create */}
      <Dialog open={createOpen} onClose={() => setCreateOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>New rule</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            <TextField
              select
              label="Applies to"
              value={draft.scope}
              onChange={(event) =>
                setDraft({ ...draft, scope: event.target.value as RuleScope })
              }
            >
              {(Object.keys(RULE_SCOPE_LABEL) as RuleScope[]).map((scope) => (
                <MenuItem key={scope} value={scope}>
                  {RULE_SCOPE_LABEL[scope]}
                </MenuItem>
              ))}
            </TextField>
            {draft.scope !== 'firm_wide' && (
              <TextField
                label="Client reference"
                value={draft.client_ref}
                onChange={(event) => setDraft({ ...draft, client_ref: event.target.value })}
                helperText="The Karbon client key this applies to."
              />
            )}
            <TextField
              select
              label="Match on"
              value={draft.match_field}
              onChange={(event) =>
                setDraft({ ...draft, match_field: event.target.value as MatchField })
              }
            >
              <MenuItem value="description">The transaction description</MenuItem>
              <MenuItem value="account_name">The account the AI chose</MenuItem>
            </TextField>
            <TextField
              label="When it contains"
              value={draft.match_text}
              onChange={(event) => setDraft({ ...draft, match_text: event.target.value })}
              helperText="Case-insensitive. Any line containing this text is re-booked."
            />
            <TextField
              label="Book to account"
              value={draft.account_name}
              onChange={(event) => setDraft({ ...draft, account_name: event.target.value })}
            />
            <TextField
              label="Account code"
              value={draft.account_code}
              onChange={(event) => setDraft({ ...draft, account_code: event.target.value })}
            />
            <TextField
              label="Why"
              multiline
              minRows={2}
              value={draft.note}
              onChange={(event) => setDraft({ ...draft, note: event.target.value })}
              helperText="Read by whoever wonders about this in six months."
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setCreateOpen(false)}>Cancel</Button>
          <Button
            variant="contained"
            disabled={busy || !draft.match_text.trim() || !draft.account_name.trim()}
            onClick={() => void create()}
          >
            Save
          </Button>
        </DialogActions>
      </Dialog>

      {/* Edit */}
      <Dialog open={editing !== null} onClose={() => setEditing(null)} fullWidth maxWidth="sm">
        <DialogTitle>Edit rule</DialogTitle>
        <DialogContent>
          <Alert severity="info" sx={{ mb: 2 }}>
            This saves a new version. The current one is kept so past runs stay explainable.
            {editing?.scope === 'firm_wide' &&
              ' A revised firm-wide rule goes back for admin approval.'}
          </Alert>
          {editing && (
            <Stack spacing={2}>
              <TextField
                label="When it contains"
                value={editing.match_text}
                onChange={(event) =>
                  setEditing({ ...editing, match_text: event.target.value })
                }
              />
              <TextField
                label="Book to account"
                value={editing.account_name}
                onChange={(event) =>
                  setEditing({ ...editing, account_name: event.target.value })
                }
              />
              <TextField
                label="Account code"
                value={editing.account_code}
                onChange={(event) =>
                  setEditing({ ...editing, account_code: event.target.value })
                }
              />
              <TextField
                label="Why"
                multiline
                minRows={2}
                value={editing.note}
                onChange={(event) => setEditing({ ...editing, note: event.target.value })}
              />
            </Stack>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setEditing(null)}>Cancel</Button>
          <Button variant="contained" disabled={busy} onClick={() => void revise()}>
            Save as a new version
          </Button>
        </DialogActions>
      </Dialog>

      {/* History */}
      <Dialog open={history !== null} onClose={() => setHistory(null)} fullWidth maxWidth="md">
        <DialogTitle>Version history</DialogTitle>
        <DialogContent>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Version</TableCell>
                <TableCell>When it contains</TableCell>
                <TableCell>Book to</TableCell>
                <TableCell>Status</TableCell>
                <TableCell>By</TableCell>
                <TableCell>Created</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {(history ?? []).map((version) => (
                <TableRow key={version.id}>
                  <TableCell>v{version.version}</TableCell>
                  <TableCell>{version.match_text}</TableCell>
                  <TableCell>
                    {version.account_name}
                    {version.account_code && ` (${version.account_code})`}
                  </TableCell>
                  <TableCell>{STATUS[version.status].label}</TableCell>
                  <TableCell>{version.created_by_email ?? '—'}</TableCell>
                  <TableCell>{new Date(version.created_at).toLocaleString()}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setHistory(null)}>Close</Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
}
