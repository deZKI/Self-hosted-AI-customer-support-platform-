'use client';

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Navigate, useLocation } from 'react-router-dom';
import { useAuth } from '../context/AuthContext';

// Проверки ролей
function isWorkspaceSuperAdmin(admin: { role: string } | null): boolean {
    return admin?.role === 'super_admin';
}

function isAgentScopedUser(admin: { role: string } | null): boolean {
    // admin и support — в scope агента (нужен AgentMember)
    return admin?.role === 'admin' || admin?.role === 'support';
}

function isSupportRole(admin: { role: string } | null): boolean {
    return admin?.role === 'support';
}

// Маршруты под `/agents/{id}/…`
function isAgentScopedPath(pathname: string): boolean {
    // Паттерн `/agents/{agentId}/…`
    const agentPathMatch = /^\/agents\/[^\/]+/.exec(pathname);
    return agentPathMatch !== null;
}

function extractAgentIdFromPath(pathname: string): string | null {
    const match = /^\/agents\/([^\/]+)/.exec(pathname);
    return match ? match[1] : null;
}

// Корневые маршруты только для super_admin воркспейса
const SUPER_ADMIN_ONLY_ROOT_PATHS = [
    '/',
    '/agents',
    '/users',
    '/playground',
    '/knowledge',
    '/urls',
    '/files',
    '/settings/agent',
];

function isSuperAdminOnlyRootPath(pathname: string): boolean {
    return SUPER_ADMIN_ONLY_ROOT_PATHS.some(p => pathname === p || pathname.startsWith(p + '/'));
}

// Маршруты support внутри контекста агента
const SUPPORT_ALLOWED_AGENT_PATHS = [
    '/sessions',
    '/chat',
];

function isSupportAllowedAgentPath(pathname: string): boolean {
    const agentId = extractAgentIdFromPath(pathname);
    if (!agentId) return false;
    const restPath = pathname.slice(`/agents/${agentId}`.length);
    return SUPPORT_ALLOWED_AGENT_PATHS.some(p => restPath === p || restPath.startsWith(p + '/'));
}

export const RequireAuth = ({ children }: { children: React.ReactNode }) => {
    const { t } = useTranslation('common');
    const { token, admin, isLoading } = useAuth();
    const location = useLocation();
    const [mounted, setMounted] = useState(false);

    useEffect(() => {
        setMounted(true);
    }, []);

    const loadingView = (
        <div style={{
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'center',
            height: '100vh'
        }}>{mounted ? t('status.loading') : 'Loading...'}</div>
    );

    if (isLoading || (token && !admin)) {
        return loadingView;
    }

    if (!token) {
        return <Navigate to="/login" replace />;
    }

    // super_admin воркспейса — полный доступ
    if (isWorkspaceSuperAdmin(admin)) {
        return <>{children}</>;
    }

    // Пользователи в scope агента (admin или support)
    if (isAgentScopedUser(admin)) {
        // Страница выбора агента — без саморедиректа
        if (location.pathname === '/agent-selector') {
            return <>{children}</>;
        }

        // Корневое управление недоступно
        if (isSuperAdminOnlyRootPath(location.pathname) && !isAgentScopedPath(location.pathname)) {
            // К выбору агента
            return <Navigate to="/agent-selector" replace />;
        }

        // Маршруты агента — membership проверяет бэкенд
        if (isAgentScopedPath(location.pathname)) {
            // support только sessions/chat в контексте агента
            if (isSupportRole(admin) && !isSupportAllowedAgentPath(location.pathname)) {
                const agentId = extractAgentIdFromPath(location.pathname);
                if (agentId) {
                    return <Navigate to={`/agents/${agentId}/sessions`} replace />;
                }
                return <Navigate to="/agent-selector" replace />;
            }
            return <>{children}</>;
        }

        // Корневые sessions/chat → выбор агента
        if (location.pathname === '/sessions' || location.pathname === '/chat') {
            return <Navigate to="/agent-selector" replace />;
        }

        // Неизвестный путь → выбор агента
        return <Navigate to="/agent-selector" replace />;
    }

    // Неизвестная/legacy-роль — отказ
    return <Navigate to="/login" replace />;
};