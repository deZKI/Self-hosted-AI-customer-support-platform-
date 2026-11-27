import { Navigate, Outlet, Route, Routes } from 'react-router-dom';
import { RequireAuth } from './components/RequireAuth';
import { AuthLanguageSwitcher } from './components/AuthLanguageSwitcher';

import { Login } from './views/Login';
import { Register } from './views/Register';
import AgentSelector from './views/AgentSelector';
import Agents from './views/Agents';
import Home from './views/Home';
import Dashboard from './views/Dashboard';
import KnowledgeBaseDetail from './views/KnowledgeBaseDetail';
import KnowledgeBaseSetup from './views/KnowledgeBaseSetup';
import KnowledgeBases from './views/KnowledgeBases';
import Leads from './views/Leads';
import Playground from './views/Playground';
import Sessions from './views/Sessions';
import AgentSettings from './views/AgentSettings';
import AccountSettings from './views/AccountSettings';
import Chat from './views/Chat';
import NotFound from './views/NotFound';

/** Аналог бывшего `app/(auth)/layout.tsx`. */
function AuthLayout() {
  return (
    <div style={{ position: 'relative', minHeight: '100vh' }}>
      <AuthLanguageSwitcher />
      <Outlet />
    </div>
  );
}

/** Аналог бывшего `app/(dashboard)/layout.tsx`. */
function DashboardLayout() {
  return (
    <RequireAuth>
      <Outlet />
    </RequireAuth>
  );
}

export function App() {
  return (
    <Routes>
      <Route element={<AuthLayout />}>
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />
      </Route>

      <Route element={<DashboardLayout />}>
        <Route path="/agent-selector" element={<AgentSelector />} />
        <Route path="/" element={<Home />} />
        <Route path="/agents" element={<Agents />} />
        {/* #72: inbox лидов воркспейса (все агенты). */}
        <Route path="/leads" element={<Leads />} />
        <Route path="/agents/:agentId/dashboard" element={<Dashboard />} />
        {/*
         * `KnowledgeBaseSetup` берёт `agent.kb_id` из `/api/v1/agent:kb-status`.
         * `/knowledge` — приглашение привязать БЗ, если её нет; `/urls` и `/files` —
         * устаревшие закладки с редиректом на БЗ / лист привязки.
         */}
        <Route path="/agents/:agentId/files" element={<KnowledgeBaseSetup />} />
        <Route path="/agents/:agentId/urls" element={<KnowledgeBaseSetup />} />
        <Route path="/agents/:agentId/knowledge" element={<KnowledgeBaseSetup />} />
        <Route path="/agents/:agentId/playground" element={<Playground />} />
        <Route path="/agents/:agentId/sessions" element={<Sessions />} />
        {/*
         * Входящие лидов агента (#72): тот же экран, что и `/leads`,
         * с `?agent_id=` — участник видит только своего агента.
         */}
        <Route path="/agents/:agentId/leads" element={<Leads />} />
        <Route path="/agents/:agentId/settings/agent" element={<AgentSettings />} />
        <Route path="/chat/:sessionId" element={<Chat />} />
        <Route path="/settings/agent" element={<AgentSettings />} />
        <Route path="/settings/account" element={<AccountSettings />} />

        <Route path="/knowledge-bases" element={<KnowledgeBases />} />
        <Route path="/knowledge-bases/:kbId" element={<KnowledgeBaseDetail />} />
        <Route path="/knowledge" element={<Redirect to="/knowledge-bases" />} />
        <Route path="/files" element={<Redirect to="/knowledge-bases" />} />
        <Route path="/qa" element={<Redirect to="/knowledge-bases" />} />
        <Route path="/playground" element={<Redirect to="/" />} />
        <Route path="/urls" element={<Redirect to="/knowledge-bases" />} />
        {/*
         * Catch-all внутри авторизованной оболочки. Иначе неизвестный путь
         * (опечатка, старая закладка) не матчится — пустая страница.
         * Последний маршрут группы, реальные пути выше имеют приоритет.
         */}
        <Route path="*" element={<NotFound />} />
      </Route>

      {/*
       * Второй catch-all для гостевой зоны: после dashboard-группы, чтобы
       * авторизованный splat шёл первым; без логина — NotFound, не пустота
       * (RequireAuth иначе отправит на /login).
       */}
      <Route element={<AuthLayout />}>
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}

function Redirect({ to }: { to: string }) {
  return <Navigate to={to} replace />;
}
