import AddIcon from '@mui/icons-material/Add';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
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
  Typography,
} from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import { api, type Role, type User } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import PageHeader from '../components/PageHeader';

const ROLES: Role[] = ['viewer', 'staff', 'reviewer', 'admin'];

const ROLE_HELP: Record<Role, string> = {
  viewer: 'Read-only access to work items and outputs.',
  staff: 'Can run processing and work the queues.',
  reviewer: 'Can approve or reject output and resolve flags.',
  admin: 'Full access, including user management and firm-wide rule approval.',
};

export default function Users() {
  const { user: currentUser } = useAuth();
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setUsers(await api.get<User[]>('/api/users'));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load users');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function updateUser(user: User, changes: Partial<Pick<User, 'role' | 'is_active'>>) {
    setError(null);
    try {
      await api.patch<User>(`/api/users/${user.id}`, changes);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Update failed');
    }
  }

  return (
    <Box>
      <PageHeader
        title="User management"
        description="Who can access this system, and what they are allowed to do."
        action={
          <Button startIcon={<AddIcon />} variant="contained" onClick={() => setDialogOpen(true)}>
            Add user
          </Button>
        }
      />

      {error && (
        <Alert severity="error" sx={{ mb: 3 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 6 }}>
          <CircularProgress />
        </Box>
      ) : (
        <TableContainer component={Paper} variant="outlined">
          <Table>
            <TableHead>
              <TableRow>
                <TableCell sx={{ fontWeight: 600 }}>Email</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Name</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 170 }}>Role</TableCell>
                <TableCell sx={{ fontWeight: 600, width: 110 }}>Active</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>Last login</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {users.map((user) => {
                const isSelf = user.id === currentUser?.id;
                return (
                  <TableRow key={user.id} hover>
                    <TableCell>
                      <Stack direction="row" spacing={1} alignItems="center">
                        <Typography variant="body2">{user.email}</Typography>
                        {isSelf && <Chip size="small" label="you" variant="outlined" />}
                        {user.must_change_password && (
                          <Chip size="small" label="must change password" color="warning" />
                        )}
                      </Stack>
                    </TableCell>
                    <TableCell>{user.full_name || '—'}</TableCell>
                    <TableCell>
                      <TextField
                        select
                        size="small"
                        value={user.role}
                        // An admin changing their own role could lock everyone out,
                        // so the backend rejects it and the UI does not offer it.
                        disabled={isSelf}
                        onChange={(event) =>
                          void updateUser(user, { role: event.target.value as Role })
                        }
                        fullWidth
                      >
                        {ROLES.map((role) => (
                          <MenuItem key={role} value={role}>
                            {role}
                          </MenuItem>
                        ))}
                      </TextField>
                    </TableCell>
                    <TableCell>
                      <Switch
                        checked={user.is_active}
                        disabled={isSelf}
                        onChange={(event) =>
                          void updateUser(user, { is_active: event.target.checked })
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <Typography variant="body2" color="text.secondary">
                        {user.last_login_at
                          ? new Date(user.last_login_at).toLocaleString()
                          : 'Never'}
                      </Typography>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      <CreateUserDialog
        open={dialogOpen}
        onClose={() => setDialogOpen(false)}
        onCreated={() => {
          setDialogOpen(false);
          void load();
        }}
      />
    </Box>
  );
}

function CreateUserDialog({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: () => void;
}) {
  const [email, setEmail] = useState('');
  const [fullName, setFullName] = useState('');
  const [password, setPassword] = useState('');
  const [role, setRole] = useState<Role>('staff');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function submit() {
    setSubmitting(true);
    setError(null);
    try {
      await api.post<User>('/api/users', {
        email,
        full_name: fullName,
        password,
        role,
      });
      setEmail('');
      setFullName('');
      setPassword('');
      setRole('staff');
      onCreated();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not create the user');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>Add user</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          {error && <Alert severity="error">{error}</Alert>}
          <TextField
            label="Email"
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            required
            fullWidth
          />
          <TextField
            label="Full name"
            value={fullName}
            onChange={(event) => setFullName(event.target.value)}
            fullWidth
          />
          <TextField
            label="Temporary password"
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            helperText="At least 12 characters, mixed case, and a digit. The user must change it at first login."
            required
            fullWidth
          />
          <TextField
            select
            label="Role"
            value={role}
            onChange={(event) => setRole(event.target.value as Role)}
            helperText={ROLE_HELP[role]}
            fullWidth
          >
            {ROLES.map((option) => (
              <MenuItem key={option} value={option}>
                {option}
              </MenuItem>
            ))}
          </TextField>
        </Stack>
      </DialogContent>
      <DialogActions sx={{ px: 3, pb: 2 }}>
        <Button onClick={onClose}>Cancel</Button>
        <Button
          variant="contained"
          onClick={() => void submit()}
          disabled={submitting || !email || !password}
        >
          {submitting ? 'Creating…' : 'Create user'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
