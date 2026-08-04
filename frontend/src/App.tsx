import { Box, CircularProgress } from '@mui/material';
import { Navigate, Route, Routes } from 'react-router-dom';

import AppShell from './components/AppShell';
import { useAuth } from './auth/AuthContext';
import AuditHistory from './pages/AuditHistory';
import AutomationSettings from './pages/AutomationSettings';
import Books from './pages/Books';
import ClientSettings from './pages/ClientSettings';
import Documents from './pages/Documents';
import Flags from './pages/Flags';
import JournalEntries from './pages/JournalEntries';
import KarbonSettings from './pages/KarbonSettings';
import Login from './pages/Login';
import MissingInformation from './pages/MissingInformation';
import Outputs from './pages/Outputs';
import PrivacyCentre from './pages/PrivacyCentre';
import Rules from './pages/Rules';
import Runs from './pages/Runs';
import TaxRates from './pages/TaxRates';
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
        <Route path="/settings/books" element={<Books />} />
        <Route path="/settings/tax-rates" element={<TaxRates />} />

        {/* Built in Phase 7 */}
        <Route path="/settings/privacy" element={<PrivacyCentre />} />

        {/* Built in Phase 6 */}
        <Route path="/rules" element={<Rules />} />
        <Route path="/settings/automation" element={<AutomationSettings />} />

        {/* Built in Phase 5 */}
        <Route path="/outputs" element={<Outputs />} />

        {/* Built in Phase 4 */}
        <Route path="/runs" element={<Runs />} />
        <Route path="/journal-entries" element={<JournalEntries />} />
        <Route path="/flags" element={<Flags />} />


        <Route path="*" element={<Navigate to="/work-items" replace />} />
      </Routes>
    </AppShell>
  );
}
