// Main App Component for Vanta
// Router and sign-in gate only. The screens live in components/: auth and
// password-reset views in AuthViews.tsx, settings in SettingsView.tsx, and
// the heavy signed-in views are lazy-loaded per route below.
import React, { useEffect, useState } from 'react';
import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom';
import Layout from '@/components/Layout';
import { LoginView, ForgotPasswordView, ResetPasswordView } from '@/components/AuthViews';
import { SettingsView } from '@/components/SettingsView';
import { TeamsView } from '@/components/TeamsView';
import { TOKEN_KEY } from '@/hooks/useAuth';

// The heavy views pull in the charting library, which is most of the bundle.
// They are loaded per route so signing in no longer downloads them upfront;
// Layout is static, so the shell (nav, header) still paints immediately.
const Dashboard = React.lazy(() => import('@/components/Dashboard'));
const TasksList = React.lazy(() => import('@/components/TasksList'));
const TaskView = React.lazy(() => import('@/components/TaskView'));
const ResultView = React.lazy(() => import('@/components/ResultView'));

const App: React.FC = () => {
  const [authed, setAuthed] = useState<boolean>(() => !!localStorage.getItem(TOKEN_KEY));

  // The token can be dropped after mount: it expired, or the server rejected
  // it. Without this, the gate stayed open and an expired session rendered the
  // authenticated shell around "Error Loading Task" instead of the sign-in
  // screen — a dead end that looked like a broken app rather than a logout.
  useEffect(() => {
    const onExpired = () => setAuthed(false);
    window.addEventListener('vanta:auth-expired', onExpired);
    return () => window.removeEventListener('vanta:auth-expired', onExpired);
  }, []);

  return (
    <Router>
      <div className="App">
        <Routes>
          <Route
            path="/login"
            element={authed ? <Navigate to="/dashboard" replace /> : <LoginView onSuccess={() => setAuthed(true)} />}
          />
          {/* Public: reachable while signed out, and while signed in (a user
              may be resetting after a locked-out session). */}
          <Route path="/forgot-password" element={<ForgotPasswordView />} />
          <Route path="/reset-password" element={<ResetPasswordView />} />
          <Route path="/" element={authed ? <Layout /> : <Navigate to="/login" replace />}>
            <Route index element={<Navigate to="dashboard" replace />} />
            <Route path="dashboard" element={<Dashboard />} />
            <Route path="tasks" element={<TasksList />} />
            <Route path="tasks/:id" element={<TaskView />} />
            <Route path="tasks/:id/results" element={<ResultView />} />
            <Route path="settings" element={<SettingsView />} />
            <Route path="teams" element={<TeamsView />} />
            <Route path="*" element={<Navigate to="dashboard" replace />} />
          </Route>
        </Routes>
      </div>
    </Router>
  );
};

export default App;
