/**
 * E2E smoke: логин админа, сохранение токена и истечение срока.
 *
 * @smoke
 */
import { test, expect } from '@playwright/test';

const ADMIN_EMAIL = process.env.ADMIN_EMAIL || 'test@example.com';
const ADMIN_PASSWORD = process.env.ADMIN_PASSWORD || 'testpassword123';

test.describe('Admin Authentication', () => {
  test.beforeEach(async ({ page }) => {
    // Очистить localStorage для чистого старта
    await page.context().clearCookies();
    await page.context().clearPermissions();
  });

  test('login with valid credentials redirects to dashboard', async ({ page }) => {
    await page.route('**/api/admin/login', async (route) => {
      await route.continue({ headers: { ...route.request().headers(), 'X-Forwarded-For': '203.0.113.11' } });
    });
    await page.goto('/login');

    // У полей логина нет name — искать по тексту label
    await page.locator('input').first().fill(ADMIN_EMAIL);
    await page.locator('input').nth(1).fill(ADMIN_PASSWORD);
    await page.getByRole('button', { name: /login|登录|submit|提交/i }).click();

    // После успешного логина уйти со страницы входа
    await page.waitForLoadState('domcontentloaded');
    await expect(page).not.toHaveURL(/\/login/, { timeout: 15_000 });

    // Токен должен лежать в localStorage
    const token = await page.evaluate(() => localStorage.getItem('token'));
    expect(token).toBeTruthy();

    // Данные админа должны сохраниться
    const admin = await page.evaluate(() => localStorage.getItem('admin'));
    expect(admin).toBeTruthy();
  });

  test('refresh page preserves login state', async ({ page }) => {
    await page.route('**/api/admin/login', async (route) => {
      await route.continue({ headers: { ...route.request().headers(), 'X-Forwarded-For': '203.0.113.12' } });
    });
    // Сначала залогиниться
    await page.goto('/login');
    await page.locator('input').first().fill(ADMIN_EMAIL);
    await page.locator('input').nth(1).fill(ADMIN_PASSWORD);
    await page.getByRole('button', { name: /login|登录|submit|提交/i }).click();
    await page.waitForLoadState('domcontentloaded');
    await expect(page).not.toHaveURL(/\/login/, { timeout: 15_000 });

    // Обновить страницу
    await page.reload();
    await page.waitForLoadState('domcontentloaded');

    // Остаться залогиненным (без редиректа на /login)
    await expect(page).not.toHaveURL(/\/login$/, { timeout: 15_000 });
    const token = await page.evaluate(() => localStorage.getItem('token'));
    expect(token).toBeTruthy();
  });

  test('invalid credentials show error', async ({ page }) => {
    await page.route('**/api/admin/login', async (route) => {
      await route.continue({ headers: { ...route.request().headers(), 'X-Forwarded-For': '203.0.113.13' } });
    });
    await page.goto('/login');
    await page.locator('input').first().fill(ADMIN_EMAIL);
    await page.locator('input').nth(1).fill('wrongpassword');
    await page.getByRole('button', { name: /login|登录|submit|提交/i }).click();

    // Должно показаться сообщение об ошибке. Backend даёт одну общую фразу для
    // «нет аккаунта» и «неверный пароль» (`邮箱或密码不正确` /
    // `Invalid email or password`), so the pattern must not look for the old
    // текста, раскрывающего аккаунт.
    await expect(
      page.getByText(/登录失败|不正確|不正确|invalid|incorrect|failed/i)
    ).toBeVisible({ timeout: 5_000 });
  });

  test('expired token triggers auto-logout', async ({ page }) => {
    // Собрать просроченный JWT (exp в прошлом)
    const expiredPayload = { sub: '1', exp: Math.floor(Date.now() / 1000) - 100 };
    const header = Buffer.from('{"alg":"HS256","typ":"JWT"}').toString('base64url');
    const payload = Buffer.from(JSON.stringify(expiredPayload)).toString('base64url');
    const expiredToken = `${header}.${payload}.fakesignature`;

    // Записать просроченный токен в localStorage
    await page.goto('/');
    await page.evaluate(({ token, admin }) => {
      localStorage.setItem('token', token);
      localStorage.setItem('admin', JSON.stringify(admin));
    }, { token: expiredToken, admin: { id: 1, email: ADMIN_EMAIL, name: 'Test' } });

    // Перезагрузка — AuthContext видит протухший токен и разлогинивает
    await page.reload();
    await page.waitForLoadState('domcontentloaded');

    // Должен редиректнуть на login
    await expect(page).toHaveURL(/\/login/, { timeout: 5_000 });

    // localStorage должен очиститься
    const token = await page.evaluate(() => localStorage.getItem('token'));
    expect(token).toBeFalsy();
  });
});
