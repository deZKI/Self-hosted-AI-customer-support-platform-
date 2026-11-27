import { test, expect, type APIRequestContext } from '@playwright/test';
import { ensureBoundKb } from '../fixtures/e2e-context';

const ADMIN_EMAIL = process.env.ADMIN_EMAIL || 'test@example.com';
const ADMIN_PASSWORD = process.env.ADMIN_PASSWORD || 'testpassword123';
const API_BASE = process.env.API_BASE_URL || 'http://localhost:8000';
// Origin the widget page is actually served from; used for the real
// allowed_widget_origins config so the backend whitelist matches the page.
const WIDGET_ORIGIN = process.env.BASE_URL || 'http://localhost:3000';
const JINA_API_KEY = process.env.E2E_JINA_API_KEY || '';
const SILICONFLOW_API_KEY = process.env.E2E_SILICONFLOW_API_KEY || '';
const DEEPSEEK_API_KEY = process.env.E2E_DEEPSEEK_API_KEY || '';

type Agent = {
  id: string;
  kb_id?: string | null;
  provider_type?: string;
  model?: string;
  api_base?: string;
  api_key_set?: boolean;
  api_key_masked?: string | null;
  [key: string]: unknown;
};

type KnowledgeBase = {
  id: string;
  embedding_provider?: string;
  embedding_model?: string;
  embedding_base_url?: string | null;
  [key: string]: unknown;
};

async function loginByApi(request: APIRequestContext): Promise<string> {
  const loginRes = await request.post(`${API_BASE}/api/admin/login`, {
    headers: { 'X-Forwarded-For': `203.0.113.${Math.floor(Math.random() * 200) + 1}` },
    data: { email: ADMIN_EMAIL, password: ADMIN_PASSWORD },
  });
  expect(loginRes.status(), await loginRes.text()).toBe(200);
  const loginData = await loginRes.json() as { access_token: string };
  return loginData.access_token;
}

async function getDefaultAgent(request: APIRequestContext, token: string): Promise<Agent> {
  const agentRes = await request.get(`${API_BASE}/api/v1/agent:default`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(agentRes.status(), await agentRes.text()).toBe(200);
  return agentRes.json() as Promise<Agent>;
}

async function updateAgent(
  request: APIRequestContext,
  token: string,
  agentId: string,
  data: Record<string, unknown>,
): Promise<Agent> {
  const updateRes = await request.put(`${API_BASE}/api/v1/agent?agent_id=${agentId}`, {
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    data,
  });
  expect(updateRes.status(), await updateRes.text()).toBe(200);
  return updateRes.json() as Promise<Agent>;
}

async function getKnowledgeBase(
  request: APIRequestContext,
  token: string,
  kbId: string,
): Promise<KnowledgeBase> {
  const res = await request.get(`${API_BASE}/api/v1/knowledge-bases/${kbId}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(res.status(), await res.text()).toBe(200);
  return res.json() as Promise<KnowledgeBase>;
}

/**
 * Persist embedding settings on the knowledge base.
 *
 * PATCH is refused once the KB is locked (has chunks). Reset is the supported
 * path for switching providers after content exists.
 */
async function saveKbEmbedding(
  request: APIRequestContext,
  token: string,
  kbId: string,
  data: {
    embedding_provider: 'jina' | 'siliconflow' | 'custom' | 'local';
    embedding_model: string;
    embedding_api_key: string;
    embedding_base_url?: string | null;
  },
): Promise<KnowledgeBase> {
  const headers = {
    Authorization: `Bearer ${token}`,
    'Content-Type': 'application/json',
  };
  const patchRes = await request.patch(`${API_BASE}/api/v1/knowledge-bases/${kbId}`, {
    headers,
    data,
  });
  if (patchRes.status() === 200) {
    return patchRes.json() as Promise<KnowledgeBase>;
  }
  expect(
    [409, 422].includes(patchRes.status()),
    `unexpected PATCH status ${patchRes.status()}: ${await patchRes.text()}`,
  ).toBe(true);

  const resetRes = await request.post(`${API_BASE}/api/v1/knowledge-bases/${kbId}/reset`, {
    headers,
    data,
  });
  expect(resetRes.status(), await resetRes.text()).toBe(200);
  return getKnowledgeBase(request, token, kbId);
}

async function probeEmbedding(
  request: APIRequestContext,
  token: string,
  data: {
    embedding_provider: 'jina' | 'siliconflow' | 'custom' | 'local';
    embedding_model: string;
    embedding_api_key: string;
    embedding_base_url?: string | null;
  },
): Promise<void> {
  const res = await request.post(`${API_BASE}/api/v1/knowledge-bases/test-embedding`, {
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    data,
  });
  expect(res.status(), await res.text()).toBe(200);
  await expect(res.json()).resolves.toMatchObject({ success: true });
}


test.describe.configure({ mode: 'serial' });

test.describe('Recent commit regressions', () => {
  let token: string;
  let agent: Agent;
  let kbId: string;

  test.beforeAll(async ({ request }) => {
    token = await loginByApi(request);
    agent = await getDefaultAgent(request, token);
    kbId = await ensureBoundKb(request, agent.id);
  });

  test('provider keys are saved, masked, switchable, and usable for embedding API tests', async ({ request }) => {
    test.skip(!JINA_API_KEY || !SILICONFLOW_API_KEY || !DEEPSEEK_API_KEY, 'Provider test keys are required');

    const deepseekAgent = await updateAgent(request, token, agent.id, {
      provider_type: 'deepseek',
      api_key: DEEPSEEK_API_KEY,
      api_base: 'https://api.deepseek.com',
      model: 'deepseek-chat',
    });
    expect(deepseekAgent.provider_type).toBe('deepseek');
    expect(deepseekAgent.api_key_set).toBe(true);
    expect(JSON.stringify(deepseekAgent)).not.toContain(DEEPSEEK_API_KEY);

    const jinaKb = await saveKbEmbedding(request, token, kbId, {
      embedding_provider: 'jina',
      embedding_model: 'jina-embeddings-v3',
      embedding_api_key: JINA_API_KEY,
    });
    expect(jinaKb.embedding_provider).toBe('jina');
    expect(jinaKb.embedding_model).toBe('jina-embeddings-v3');
    expect(JSON.stringify(jinaKb)).not.toContain(JINA_API_KEY);

    await probeEmbedding(request, token, {
      embedding_provider: 'jina',
      embedding_model: 'jina-embeddings-v3',
      embedding_api_key: JINA_API_KEY,
    });

    const siliconflowKb = await saveKbEmbedding(request, token, kbId, {
      embedding_provider: 'siliconflow',
      embedding_model: 'BAAI/bge-m3',
      embedding_api_key: SILICONFLOW_API_KEY,
    });
    expect(siliconflowKb.embedding_provider).toBe('siliconflow');
    expect(siliconflowKb.embedding_model).toBe('BAAI/bge-m3');
    expect(JSON.stringify(siliconflowKb)).not.toContain(SILICONFLOW_API_KEY);

    await probeEmbedding(request, token, {
      embedding_provider: 'siliconflow',
      embedding_model: 'BAAI/bge-m3',
      embedding_api_key: SILICONFLOW_API_KEY,
    });
  });

  test('SiliconFlow embedding key can be saved and validated without legacy QA index', async ({ request }) => {
    test.skip(!SILICONFLOW_API_KEY, 'SiliconFlow test key is required');

    const updated = await saveKbEmbedding(request, token, kbId, {
      embedding_provider: 'siliconflow',
      embedding_model: 'BAAI/bge-m3',
      embedding_api_key: SILICONFLOW_API_KEY,
    });
    expect(updated.embedding_provider).toBe('siliconflow');
    expect(updated.embedding_model).toBe('BAAI/bge-m3');
    expect(JSON.stringify(updated)).not.toContain(SILICONFLOW_API_KEY);

    await probeEmbedding(request, token, {
      embedding_provider: 'siliconflow',
      embedding_model: 'BAAI/bge-m3',
      embedding_api_key: SILICONFLOW_API_KEY,
    });

    const summaryRes = await request.get(`${API_BASE}/api/v1/knowledge-bases/${kbId}/sources:summary`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(summaryRes.status(), await summaryRes.text()).toBe(200);
  });

  test('URL safety rejects SSRF-like URLs without server errors', async ({ request }) => {
    const blockedUrls = [
      'http://localhost',
      'http://127.0.0.1',
      'http://169.254.169.254/latest/meta-data/',
      'http://192.168.0.1',
      'https://user:pass@example.com',
    ];

    expect(kbId, 'SSRF checks go through the knowledge base URL route').toBeTruthy();
    for (const url of blockedUrls) {
      const res = await request.post(`${API_BASE}/api/v1/knowledge-bases/${kbId}/urls:create`, {
        headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        data: { urls: [url] },
      });
      expect(res.status(), `${url}: ${await res.text()}`).toBeGreaterThanOrEqual(400);
      expect(res.status(), url).toBeLessThan(500);
    }
  });

  test('auth language switcher works before login', async ({ page }) => {
    await page.route('**/api/admin/login', async (route) => {
      await route.continue({
        headers: {
          ...route.request().headers(),
          'X-Forwarded-For': `203.0.113.${Math.floor(Math.random() * 200) + 1}`,
        },
      });
    });
    await page.goto('/login');
    await expect(page.getByRole('button', { name: /login|登录/i })).toBeVisible();

    const htmlBefore = await page.locator('body').innerText();
    const languageControls = page.getByRole('button').filter({ hasText: /中文|English|EN|中/i });
    const count = await languageControls.count();
    expect(count).toBeGreaterThan(0);
    const englishControl = page.getByRole('button', { name: /English|EN/i });
    if (await englishControl.count()) {
      await englishControl.first().click();
    } else {
      await languageControls.nth(Math.min(1, count - 1)).click();
    }
    await page.waitForTimeout(500);
    const htmlAfter = await page.locator('body').innerText();
    expect(htmlAfter).not.toBe(htmlBefore);

    await page.locator('input[type="email"]').or(page.getByLabel(/email|邮箱/i)).first().fill(ADMIN_EMAIL);
    await page.locator('input[type="password"]').or(page.getByLabel(/password|密码/i)).first().fill(ADMIN_PASSWORD);
    const loginResponsePromise = page.waitForResponse(
      (response) => response.url().includes('/api/admin/login') && response.request().method() === 'POST',
      { timeout: 15_000 },
    );
    await page.getByRole('button', { name: /login|登录|submit|提交/i }).click();
    const loginResponse = await loginResponsePromise;
    expect(loginResponse.status(), await loginResponse.text()).toBe(200);
    await expect.poll(() => page.evaluate(() => localStorage.getItem('token')), {
      timeout: 15_000,
    }).toBeTruthy();
    await expect(page).not.toHaveURL(/\/login/, { timeout: 15_000 });
  });

  test('widget renderer does not execute malicious markdown-like content in welcome message', async ({ page, request }) => {
    const maliciousWelcome = '[<img src=x onerror=alert(1)>](javascript:alert(1)) <script>alert(2)</script>';

    // Real backend write. No mocking: the agent is configured through the API
    // under test and the value is read back from the real public config route.
    await updateAgent(request, token, agent.id, {
      allowed_widget_origins: [WIDGET_ORIGIN],
      welcome_message: maliciousWelcome,
    });

    const configRes = await request.get(`${API_BASE}/api/v1/config:public?agent_id=${agent.id}`);
    expect(configRes.status(), await configRes.text()).toBe(200);
    const publicConfig = (await configRes.json()) as { welcome_message?: string | null };
    expect(publicConfig.welcome_message).toBe(maliciousWelcome);

    const dialogs: string[] = [];
    page.on('dialog', async (dialog) => {
      dialogs.push(dialog.message());
      await dialog.dismiss();
    });

    await page.goto('/');
    await page.addScriptTag({ url: `${API_BASE}/sdk.js` });
    await page.evaluate(
      ({ currentAgentId, apiBase }) => {
        const WidgetClass = (window as any).BasjooWidget;
        const widget = new WidgetClass({ agentId: currentAgentId, apiBase });
        return widget.init();
      },
      { currentAgentId: agent.id, apiBase: API_BASE },
    );
    await expect(page.locator('#basjoo-widget-button')).toBeVisible({ timeout: 10_000 });
    await page.locator('#basjoo-widget-button').click();

    // The real configured welcome text must render — proving the widget loaded
    // THIS agent's config from the isolated backend, not its built-in default.
    const welcome = page.locator('#basjoo-widget-container .basjoo-message-assistant .basjoo-message-content').first();
    await expect(welcome).toContainText(maliciousWelcome, { timeout: 10_000 });

    // ...and it must be inert text, not markup.
    const renderedHtml = await welcome.innerHTML();
    expect(renderedHtml).toContain('&lt;img');
    expect(renderedHtml).toContain('&lt;script&gt;');
    expect(renderedHtml).not.toContain('<img');
    expect(renderedHtml).not.toContain('<script');
    expect(dialogs).toEqual([]);

    const dangerousNodes = await page.locator('#basjoo-widget-container a[href^="javascript:"], #basjoo-widget-container script, #basjoo-widget-container img[onerror]').count();
    expect(dangerousNodes).toBe(0);
  });
});
