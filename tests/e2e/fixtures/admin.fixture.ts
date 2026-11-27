/**
 * Общая фикстура авторизации админа для Playwright E2E.
 * Реэкспорт из e2e-context для обратной совместимости.
 */
import type { Page } from '@playwright/test';

// Реэкспорт из общего контекста для обратной совместимости
export {
  ADMIN_EMAIL,
  ADMIN_PASSWORD,
  API_BASE,
  BASE_URL,
  type E2EAgentContext,
  loginHeaders,
  agentRoute,
  loginByApi,
  getDefaultAgent,
  resolveAgentContext,
} from './e2e-context';

import { adminLogin as sharedAdminLogin } from './e2e-context';

/**
 * Логин в админ-панель и возврат page.
 * Делегирует хелперу общего контекста с корректными заголовками.
 */
export async function adminLogin(page: Page): Promise<void> {
  await sharedAdminLogin(page);
}

/**
 * Переход на страницу дашборда с auth админа.
 */
export async function goToPage(page: Page, path: string): Promise<void> {
  // Сначала убедиться, что залогинены
  const token = await page.evaluate(() => localStorage.getItem('token'));
  if (!token) {
    await adminLogin(page);
  }
  await page.goto(path);
  await page.waitForLoadState('domcontentloaded');
}
