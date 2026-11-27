/**
 * Глобальный setup Playwright E2E.
 * Создаёт админа, гарантирует дефолтного агента, настраивает окружение.
 * Один раз до всех test projects.
 */

import {
  ADMIN_EMAIL,
  ADMIN_PASSWORD,
  API_BASE,
  loginHeaders,
} from './fixtures/e2e-context';

export default async function globalSetup(): Promise<void> {
  const E2E_JINA_API_KEY = process.env.E2E_JINA_API_KEY || 'test_jina_key_for_e2e';
  const E2E_API_KEY = process.env.E2E_API_KEY || ''; // ключ LLM API (например DeepSeek)

  // Use consistent IP for the setup run (required for rate limiting)
  const setupHeaders = loginHeaders();

  // Helper for API requests
  async function apiFetch(
    path: string,
    opts: { method?: string; data?: unknown; headers?: Record<string, string> } = {}
  ): Promise<{ status: number; json: () => Promise<unknown> }> {
    const { method = 'GET', data, headers = {} } = opts;
    const res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: {
        'Content-Type': 'application/json',
        ...setupHeaders,
        ...headers,
      } as HeadersInit,
      body: data ? JSON.stringify(data) : undefined,
    });
    return {
      status: res.status,
      json: () => res.json(),
    };
  }

  // 1. Попытка регистрации админа
  // 200/201 = создан, 400 = email уже есть, 403 = админ уже настроен
  const registerRes = await apiFetch('/api/admin/register', {
    method: 'POST',
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD, name: 'Test Admin' },
  });

  if (![200, 201, 400, 403].includes(registerRes.status)) {
    throw new Error(`Admin registration failed with unexpected status: ${registerRes.status}`);
  }

  // 2. Логин для получения auth-токена
  const loginRes = await apiFetch('/api/admin/login', {
    method: 'POST',
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
  });

  if (loginRes.status !== 200) {
    throw new Error(
      `Admin login failed with E2E credentials after registration status ${registerRes.status}. ` +
      `Reset the test database or set ADMIN_EMAIL/ADMIN_PASSWORD for the existing admin.`
    );
  }

  const loginData = (await loginRes.json()) as { access_token: string };
  const token = loginData.access_token;
  const authHeaders = { Authorization: `Bearer ${token}` };

  // 3. Дефолтный агент и проверка. В переиспользуемых E2E-БД может не быть
  // admin/workspace but no active agent, so seed one instead of aborting.
  let agentRes = await apiFetch('/api/v1/agent:default', { headers: authHeaders });
  if (agentRes.status === 404) {
    const createAgentRes = await apiFetch('/api/v1/agents', {
      method: 'POST',
      headers: authHeaders,
      data: {
        name: 'E2E Agent',
        description: 'Default agent seeded by E2E global setup',
      },
    });
    if (![200, 201].includes(createAgentRes.status)) {
      throw new Error(`Failed to create E2E default agent after 404: ${createAgentRes.status}`);
    }
    agentRes = createAgentRes;
  }
  if (agentRes.status !== 200 && agentRes.status !== 201) {
    throw new Error(`Failed to get default agent: ${agentRes.status}`);
  }
  const agent = (await agentRes.json()) as { id: string; kb_id?: string | null; api_key_set?: boolean | null };
  if (!agent.id) {
    throw new Error('Default agent has no id');
  }

  // 4. Записать ключ LLM API, если передан и ещё не установлен.
  if (E2E_API_KEY && !agent.api_key_set) {
    const setKeyRes = await apiFetch(`/api/v1/agent?agent_id=${agent.id}`, {
      method: 'PUT',
      headers: authHeaders,
      data: { api_key: E2E_API_KEY },
    });
    if (![200, 201].includes(setKeyRes.status)) {
      throw new Error(`Failed to set API key: ${setKeyRes.status}`);
    }
  }

  // 5. Добавить пример URL в БЗ агента при наличии привязки.
  const crawlTarget = process.env.CRAWL_TARGET_URL || '';
  if (crawlTarget && agent.kb_id) {
    const urlRes = await apiFetch(`/api/v1/knowledge-bases/${agent.kb_id}/urls:create`, {
      method: 'POST',
      headers: authHeaders,
      data: { urls: [crawlTarget] },
    });
    if (![200, 201].includes(urlRes.status)) {
      console.warn(`Warning: Failed to seed URL (status ${urlRes.status}), continuing anyway`);
    }
  } else if (crawlTarget) {
    console.warn('Warning: default agent has no knowledge base, skipping URL seed');
  }

  console.log(`E2E global setup complete: agentId=${agent.id}, adminEmail=${ADMIN_EMAIL}`);
}
