import LogoutIcon from '@mui/icons-material/Logout';
import {
  AppBar,
  Box,
  Chip,
  Divider,
  Drawer,
  IconButton,
  List,
  ListItemButton,
  ListItemText,
  ListSubheader,
  Toolbar,
  Tooltip,
  Typography,
} from '@mui/material';
import type { ReactNode } from 'react';
import { NavLink, useLocation } from 'react-router-dom';

import { hasRole, type Role } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import Logo from './Logo';

const DRAWER_WIDTH = 260;

interface NavItem {
  label: string;
  path: string;
  minimumRole?: Role;
}

interface NavSection {
  heading: string;
  items: NavItem[];
}

/** Mirrors the page list in spec item 12, grouped by what the user is trying to do. */
const NAV: NavSection[] = [
  {
    heading: 'Work',
    items: [
      { label: 'Work items', path: '/work-items' },
      { label: 'Documents', path: '/documents', minimumRole: 'staff' },
      { label: 'AI bookkeeping runs', path: '/runs' },
      { label: 'Journal entries', path: '/journal-entries' },
      { label: 'Excel outputs', path: '/outputs' },
    ],
  },
  {
    heading: 'Queues',
    items: [
      { label: 'Missing information', path: '/missing-information', minimumRole: 'staff' },
      { label: 'Internal flags', path: '/flags' },
      { label: 'Rule manager', path: '/rules' },
    ],
  },
  {
    heading: 'Records',
    items: [{ label: 'Source & audit history', path: '/audit', minimumRole: 'reviewer' }],
  },
  {
    heading: 'Configuration',
    items: [
      { label: 'Karbon integration', path: '/settings/karbon', minimumRole: 'reviewer' },
      { label: 'Automation settings', path: '/settings/automation', minimumRole: 'reviewer' },
      { label: 'Client settings', path: '/settings/clients', minimumRole: 'reviewer' },
      { label: 'Chart & periods', path: '/settings/books', minimumRole: 'staff' },
      { label: 'Corporate tax rates', path: '/settings/tax-rates', minimumRole: 'staff' },
      { label: 'User management', path: '/settings/users', minimumRole: 'admin' },
      // Reviewer, not admin: the page hides the delete controls from non-admins, but the
      // record of what was deleted has to be checkable by someone other than the person
      // who did it.
      { label: 'Deletion & privacy', path: '/settings/privacy', minimumRole: 'reviewer' },
    ],
  },
];

export default function AppShell({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth();
  const location = useLocation();

  return (
    <Box sx={{ display: 'flex', minHeight: '100vh' }}>
      <AppBar
        position="fixed"
        color="inherit"
        elevation={0}
        sx={{ zIndex: (theme) => theme.zIndex.drawer + 1, borderBottom: 1, borderColor: 'divider' }}
      >
        <Toolbar sx={{ gap: 2 }}>
          <Logo size={34} compact />
          <Divider orientation="vertical" flexItem sx={{ my: 1.5 }} />
          <Typography variant="subtitle1" sx={{ flexGrow: 1, color: 'text.secondary' }}>
            Bookkeeping Automation
          </Typography>
          {user && (
            <>
              <Typography variant="body2" color="text.secondary" sx={{ mr: 1 }}>
                {user.email}
              </Typography>
              <Chip size="small" label={user.role} sx={{ mr: 2 }} />
              <Tooltip title="Sign out">
                <IconButton onClick={() => void logout()} size="small">
                  <LogoutIcon fontSize="small" />
                </IconButton>
              </Tooltip>
            </>
          )}
        </Toolbar>
      </AppBar>

      <Drawer
        variant="permanent"
        sx={{
          width: DRAWER_WIDTH,
          flexShrink: 0,
          '& .MuiDrawer-paper': { width: DRAWER_WIDTH, boxSizing: 'border-box' },
        }}
      >
        <Toolbar />
        <Box sx={{ overflow: 'auto', pb: 2 }}>
          {NAV.map((section) => {
            // Hide whole sections the user cannot use, rather than showing dead links.
            const visible = section.items.filter(
              (item) => !item.minimumRole || hasRole(user, item.minimumRole),
            );
            if (visible.length === 0) return null;
            return (
              <List
                key={section.heading}
                dense
                subheader={<ListSubheader disableSticky>{section.heading}</ListSubheader>}
              >
                {visible.map((item) => (
                  <ListItemButton
                    key={item.path}
                    component={NavLink}
                    to={item.path}
                    selected={location.pathname === item.path}
                  >
                    <ListItemText primary={item.label} />
                  </ListItemButton>
                ))}
              </List>
            );
          })}
          <Divider sx={{ my: 1 }} />
          <Typography variant="caption" color="text.secondary" sx={{ px: 2, display: 'block' }}>
            Internal use only. Nothing here is sent to a client without a person
            deciding to send it.
          </Typography>
        </Box>
      </Drawer>

      <Box component="main" sx={{ flexGrow: 1, p: 4, width: `calc(100% - ${DRAWER_WIDTH}px)` }}>
        <Toolbar />
        {children}
      </Box>
    </Box>
  );
}
