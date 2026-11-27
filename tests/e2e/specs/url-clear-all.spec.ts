/**
 * E2E tests for URL bug fixes:
 * 1. Bug Fix: URL Status Display Mismatch - crawlPolling sync with taskStatus.is_crawling
 * 2. Bug Fix: Clear All "Method Not Allowed" - DELETE changed to POST with message/deleted_count
 *
 * @smoke
 */
import { test, expect } from "@playwright/test";
import {
	agentRoute,
	API_BASE,
	resolveAgentContext,
	loginByApi,
	adminLogin,
	ensureBoundKb,
} from "../fixtures/e2e-context";

const TEST_URL = "https://example.com/test-page";

test.describe("URL Bug Fixes", () => {
	test("Bug 1: URL status banner clears after crawl completes", async ({
		page,
		request,
	}) => {
		// 1. Получить контекст агента и залогиниться
		const context = await resolveAgentContext(request);

		// 2. Убедиться, что БЗ создана и привязана (URL management requires a binding)
		await ensureBoundKb(request, context.agentId);

		// 3. Логин через UI
		await adminLogin(page);

		// 4. Открыть legacy URL страницы агента — a legacy-закладка с редиректом на
		//    страницу источников привязанной БЗ (`KnowledgeBaseSetup`).
		const urlsRoute = agentRoute(context.agentId, "urls");
		await page.goto(urlsRoute);
		await page.waitForLoadState("domcontentloaded", { timeout: 15_000 });

		// 5. Assert: редирект на detail БЗ with its URL panel
		await expect(page).toHaveURL(/\/knowledge-bases\/[0-9a-f-]{36}/, {
			timeout: 15_000,
		});
		await expect(page.getByTestId("kb-url-panel")).toBeVisible({
			timeout: 10_000,
		});

		// 6. Найти и заполнить поле URL (first input on the page)
		const urlInput = page.locator('input[type="text"]').first();
		await expect(urlInput).toBeVisible({ timeout: 10_000 });
		await urlInput.fill(TEST_URL);

		// 7. Клик по кнопке «Add URL» (single page crawl)
		const addButton = page
			.getByRole("button", { name: /single page|单页抓取/i })
			.or(page.locator("button").filter({ hasText: /add|添加/i }));
		await addButton.click();

		// 8. Дождаться добавления URL (alert or URL appears in list)
		// Дождаться alert об успехе или появления URL
		await page.waitForTimeout(1000);

		// 9. Проверить баннер краулинга (может появиться или нет)
		// Баннер при crawlPolling или taskStatus?.is_crawling
		const crawlingBanner = page
			.locator("div")
			.filter({ hasText: /正在抓取中|Crawling in progress/i });

		// До 30 с на завершение краулинга
		// Баннер исчезает или не появляется, если краулинг быстрый
		await expect(async () => {
			const isBannerVisible = await crawlingBanner
				.isVisible()
				.catch(() => false);
			// After 30 seconds, the banner should NOT be visible
			expect(isBannerVisible).toBe(false);
		}).toPass({ timeout: 35_000 });

		// 10. Проверить URL в списке
		const urlList = page.locator("div").filter({ hasText: TEST_URL });
		await expect(urlList.first()).toBeVisible({ timeout: 10_000 });
	});

	test("Bug 2: Clear All uses POST method and returns deleted_count", async ({
		page,
		request,
	}) => {
		// 1. Получить контекст агента и залогиниться
		const context = await resolveAgentContext(request);

		// 2. Убедиться, что БЗ создана и привязана
		const kbId = await ensureBoundKb(request, context.agentId);

		// 3. Add a test URL via API first to ensure we have something to clear
		const token = await loginByApi(request);
		const addUrlRes = await request.post(
			`${API_BASE}/api/v1/knowledge-bases/${kbId}/urls:create`,
			{
				headers: {
					Authorization: `Bearer ${token}`,
					"Content-Type": "application/json",
				},
				data: { urls: [TEST_URL] },
			},
		);
		expect(addUrlRes.status()).toBe(200);

		// 4. Логин через UI
		await adminLogin(page);

		// 5. Открыть legacy URL страницы агента
		const urlsRoute = agentRoute(context.agentId, "urls");
		await page.goto(urlsRoute);
		await page.waitForLoadState("domcontentloaded", { timeout: 15_000 });

		// 6. Проверить URL в списке
		await page.waitForTimeout(2000);
		const urlListItem = page.locator("div").filter({ hasText: TEST_URL });
		await expect(urlListItem.first()).toBeVisible({ timeout: 10_000 });

		// 7. Найти и нажать «Clear All» (text is "清空列表" in zh-CN)
		const clearAllButton = page
			.getByRole("button", { name: /清空列表|Clear List/i })
			.or(page.locator("button").filter({ hasText: /清空列表|Clear List/i }));
		await expect(clearAllButton).toBeVisible({ timeout: 10_000 });
		await clearAllButton.click();

		// 8. Дождаться confirm и подтвердить
		const confirmButton = page
			.getByRole("button", { name: /确认|Confirm/i })
			.or(page.locator("button").filter({ hasText: /确认|Confirm/i }))
			.last();
		await expect(confirmButton).toBeVisible({ timeout: 5_000 });
		await confirmButton.click();

		// 9. Дождаться alert и закрыть
		// Alert с числом удалённых URL (deleted_count)
		const alertMessage = await page.waitForEvent("dialog", { timeout: 10_000 });
		expect(alertMessage.message()).toMatch(/Successfully cleared|已成功清空/);
		await alertMessage.accept();

		// 10. Проверить, что список URL пуст (no URLs message shown)
		// Дождаться обновления списка
		await page.waitForTimeout(2000);

		// Look for empty state message (text is "暂无 URL" with space)
		const emptyState = page
			.locator("div")
			.filter({ hasText: /暂无 URL|No URLs|please add|请添加/i });
		await expect(emptyState.first()).toBeVisible({ timeout: 10_000 });

		// 11. Дополнительно проверить API напрямую to ensure POST method works
		// Add another URL via API
		const addUrlRes2 = await request.post(
			`${API_BASE}/api/v1/knowledge-bases/${kbId}/urls:create`,
			{
				headers: {
					Authorization: `Bearer ${token}`,
					"Content-Type": "application/json",
				},
				data: { urls: [TEST_URL] },
			},
		);
		expect(addUrlRes2.status()).toBe(200);

		// Call clear_all API directly with POST
		const clearRes = await request.post(
			`${API_BASE}/api/v1/knowledge-bases/${kbId}/urls:clear_all`,
			{
				headers: {
					Authorization: `Bearer ${token}`,
				},
			},
		);
		expect(clearRes.status()).toBe(200);

		// Проверить message и deleted_count в ответе
		const clearData = (await clearRes.json()) as {
			message: string;
			deleted_count: number;
		};
		expect(clearData.message).toBeTruthy();
		expect(typeof clearData.deleted_count).toBe("number");
		expect(clearData.deleted_count).toBeGreaterThanOrEqual(1);
	});
});
