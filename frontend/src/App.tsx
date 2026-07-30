import { Box, CircularProgress } from '@mui/material';
import { Navigate, Route, Routes } from 'react-router-dom';

import AppShell from './components/AppShell';
import { useAuth } from './auth/AuthContext';
import AuditHistory from './pages/AuditHistory';
import AutomationSettings from './pages/AutomationSettings';
import ClientSettings from './pages/ClientSettings';
import Documents from './pages/Documents';
import Flags from './pages/Flags';
import JournalEntries from './pages/JournalEntries';
import KarbonSettings from './pages/KarbonSettings';
import Login from './pages/Login';
import MissingInformation from './pages/MissingInformation';
import Outputs from './pages/Outputs';
import Placeholder from './pages/Placeholder';
import Rules from './pages/Rules';
import Runs from './pages/Runs';
import Users from './pages/Users';
import WorkItems from './pages/WorkItems';

export default function App() {
  const { user, loading } = useAuth();

  if (loading) {
    return (
      <Box sx={{ display: 'flex', minHeight: '100vh', alignItems: 'center', justifyContent: 'center' }}>
        <CircularProgress />
      </Box>
    );
  }

  // One gate for the entire application: no session, no app. There is no route
  // reachable from here without a user.
  if (!user) {
    return <Login />;
  }

  return (
    <AppShell>
      <Routes>
        <Route path="/" element={<Navigate to="/work-items" replace />} />

        {/* Built in Phase 1 */}
        <Route path="/audit" element={<AuditHistory />} />
        <Route path="/settings/karbon" element={<KarbonSettings />} />
        <Route path="/settings/users" element={<Users />} />

        {/* Built in Phase 2a */}
        <Route path="/documents" element={<Documents />} />
        <Route path="/missing-information" element={<MissingInformation />} />

        {/* Built in Phase 2 */}
        <Route path="/work-items" element={<WorkItems />} />

        {/* Built in Phase 3 */}
        <Route path="/settings/clients" element={<ClientSettings />} />

        {/* Built in Phase 6 */}
        <Route path="/rules" element={<Rules />} />
        <Route path="/settings/automation" element={<AutomationSettings />} />

        {/* Built in Phase 5 */}
        <Route path="/outputs" element={<Outputs />} />

        {/* Built in Phase 4 */}
        <Route path="/runs" element={<Runs />} />
        <Route path="/journal-entries" element={<JournalEntries />} />
        <Route path="/flags" element={<Flags />} />

        {/* Scheduled for later phases — see docs/roadmap.md */}
        <Route
          path="/settings/privacy"
          element={
            <Placeholder
              title="Deletion & privacy centre"
              description="Remove stored work and learning examples on request."
              phase="Phase 7 — privacy and hardening"
              delivers={[
                'Delete raw source files and AI learning examples',
                'Export audit history',
                'Retain a minimal record that deletion occurred, per spec item 12',
              ]}
            />
          }
        />

        <Route path="*" element={<Navigate to="/work-items" replace />} />
      </Routes>
    </AppShell>
  );
}
