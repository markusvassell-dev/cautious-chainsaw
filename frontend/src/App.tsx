import { Box, CircularProgress } from '@mui/material';
import { Navigate, Route, Routes } from 'react-router-dom';

import AppShell from './components/AppShell';
import { useAuth } from './auth/AuthContext';
import AuditHistory from './pages/AuditHistory';
import KarbonSettings from './pages/KarbonSettings';
import Login from './pages/Login';
import Placeholder from './pages/Placeholder';
import Users from './pages/Users';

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

        {/* Scheduled for later phases — see docs/roadmap.md */}
        <Route
          path="/work-items"
          element={
            <Placeholder
              title="Work items"
              description="Karbon work items in scope for automated bookkeeping."
              phase="Phase 2 — Karbon sync"
              delivers={[
                'Discover work items by the configurable name patterns',
                'Show document detection state and the last sync time',
                'Drill into a single work item and its source files',
              ]}
            />
          }
        />
        <Route
          path="/runs"
          element={
            <Placeholder
              title="AI bookkeeping runs"
              description="Each processing run, its inputs, and its decisions."
              phase="Phase 4 — AI bookkeeping engine"
              delivers={[
                'Per-run status, duration, and confidence summary',
                'Every AI decision with source document, reasoning, and confidence',
                'Which rule or prior-year treatment was applied, and whether a human approved it',
              ]}
            />
          }
        />
        <Route
          path="/journal-entries"
          element={
            <Placeholder
              title="Journal entries"
              description="Prepared entries with their supporting evidence."
              phase="Phase 4 — AI bookkeeping engine"
              delivers={[
                'Date, account name and code, debit, credit, description',
                'Source document, AI confidence, and review status per line',
                'Debits-equal-credits validation before anything is released',
              ]}
            />
          }
        />
        <Route
          path="/outputs"
          element={
            <Placeholder
              title="Generated Excel outputs"
              description="Completed bookkeeping packages and their upload state."
              phase="Phase 5 — Excel output and validation"
              delivers={[
                'The full workbook: engagement summary, source files, prior-year reference, detail, classifications, journal entries, AI decision log, validation checks',
                'Download, approve, reject, or re-run',
                'Upload status back to the Karbon Documents tab',
              ]}
            />
          }
        />
        <Route
          path="/missing-information"
          element={
            <Placeholder
              title="Missing information queue"
              description="What clients still need to provide."
              phase="Phase 6 — review modes and queues"
              delivers={[
                'Missing documents and information per client, grouped for one clear email',
                'Configurable quiet period so a client gets one message, not one per upload',
                'Recipient selection from the Karbon client or work-item contact',
              ]}
            />
          }
        />
        <Route
          path="/flags"
          element={
            <Placeholder
              title="Internal flag queue"
              description="Items the AI was unsure about. Internal only — never sent to clients."
              phase="Phase 6 — review modes and queues"
              delivers={[
                'Client, work item, source file, unknown item, AI suggestion and confidence',
                'Reason for the flag and a suggested action, with a link to the work item',
                'Reviewer dropdown to classify or correct, feeding the rule-learning system',
              ]}
            />
          }
        />
        <Route
          path="/rules"
          element={
            <Placeholder
              title="Rule manager"
              description="Learned classifications and their scope."
              phase="Phase 6 — rule learning"
              delivers={[
                'Rules scoped to a work item, a client, or firm-wide',
                'Firm-wide rules require admin approval before they apply',
                'Searchable, versioned, and auditable rule history',
              ]}
            />
          }
        />
        <Route
          path="/settings/automation"
          element={
            <Placeholder
              title="Automation settings"
              description="Review mode and processing controls."
              phase="Phase 6 — review modes"
              delivers={[
                'Auto review/upload, human review required, or human review only when flags exist',
                'Configurable globally, per client, and per work item',
                'Pause, resume, rerun, force human review, approve, reject, reprocess',
              ]}
            />
          }
        />
        <Route
          path="/settings/clients"
          element={
            <Placeholder
              title="Client settings"
              description="Per-client configuration and prior-year baselines."
              phase="Phase 3 — prior-year baseline"
              delivers={[
                'Pin or override the prior-year package used as the baseline',
                'Country, tax type, client type, and bookkeeping workflow',
                'Per-client review mode and contact selection',
              ]}
            />
          }
        />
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
