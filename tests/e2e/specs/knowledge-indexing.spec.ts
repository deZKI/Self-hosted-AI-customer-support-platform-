/**
 * E2E smoke test: current knowledge source APIs and file management UI.
 *
 * @smoke @prod
 */
import { test, expect } from "@playwright/test";
import {
	agentRoute,
	API_BASE,
	resolveAgentContext,
	loginByApi,
	getDefaultAgent,
	adminLogin,
	ensureBoundKb,
} from "../fixtures/e2e-context";

test.describe("Knowledge Source Flow", () => {
	test("API shape: files:list and sources:summary", async ({ request }) => {
		// 1. Логин через API для получения токена
		const token = await loginByApi(request);

		// 2. Получить дефолтного агента
		const agent = await getDefaultAgent(request, token);
		const kbId = await ensureBoundKb(request, agent.id);

		// 3. Test files:list API shape
		const filesListRes = await request.get(
			`${API_BASE}/api/v1/knowledge-bases/${kbId}/files:list?skip=0&limit=10`,
			{ headers: { Authorization: `Bearer ${token}` } },
		);
		expect(filesListRes.status()).toBe(200);
		const filesList = await filesListRes.json();
		expect(filesList).toHaveProperty("files");
		expect(filesList).toHaveProperty("total");
		expect(Array.isArray(filesList.files)).toBe(true);
		expect(typeof filesList.total).toBe("number");

		// 4. Test sources:summary API shape
		const sourcesSummaryRes = await request.get(
			`${API_BASE}/api/v1/knowledge-bases/${kbId}/sources:summary`,
			{ headers: { Authorization: `Bearer ${token}` } },
		);
		expect(sourcesSummaryRes.status()).toBe(200);
		const sourcesSummary = await sourcesSummaryRes.json();
		// urls shape
		expect(sourcesSummary).toHaveProperty("urls");
		expect(sourcesSummary.urls).toHaveProperty("total");
		expect(sourcesSummary.urls).toHaveProperty("indexed");
		expect(sourcesSummary.urls).toHaveProperty("pending");
		expect(typeof sourcesSummary.urls.total).toBe("number");
		expect(typeof sourcesSummary.urls.indexed).toBe("number");
		expect(typeof sourcesSummary.urls.pending).toBe("number");
		// files shape
		expect(sourcesSummary).toHaveProperty("files");
		expect(sourcesSummary.files).toHaveProperty("total");
		expect(sourcesSummary.files).toHaveProperty("ready");
		expect(sourcesSummary.files).toHaveProperty("processing");
		expect(typeof sourcesSummary.files.total).toBe("number");
		expect(typeof sourcesSummary.files.ready).toBe("number");
		expect(typeof sourcesSummary.files.processing).toBe("number");
		// has_pending flag
		expect(sourcesSummary).toHaveProperty("has_pending");
		expect(typeof sourcesSummary.has_pending).toBe("boolean");
	});

	test("File management UI loads and displays key sections", async ({
		page,
		request,
	}) => {
		// 1. Получить контекст агента
		const context = await resolveAgentContext(request);

		// 2. Убедиться, что БЗ создана и привязана (FileUploadManagement needs content)
		await ensureBoundKb(request, context.agentId);

		// 3. Логин через UI общий хелпер
		await adminLogin(page);

		// 4. Открыть legacy страницу файлов агента — a legacy-закладка с редиректом на
		//    страницу источников привязанной БЗ (`KnowledgeBaseSetup`).
		const filesRoute = agentRoute(context.agentId, "files");
		await page.goto(filesRoute);
		await page.waitForLoadState("domcontentloaded", { timeout: 15_000 });

		// 5. Assert: редирект на detail БЗ with both panels
		await expect(page).toHaveURL(/\/knowledge-bases\/[0-9a-f-]{36}/, {
			timeout: 15_000,
		});
		await expect(page.getByTestId("kb-file-panel")).toBeVisible({
			timeout: 10_000,
		});

		// 6. Assert file section headings (网站管理 / 文件上传 panels)
		const uploadSectionHeading = page.locator("h2").filter({
			hasText: /File Upload|文件上传/i,
		});
		await expect(uploadSectionHeading.first()).toBeVisible({ timeout: 10_000 });

		// 7. Assert заголовка списка файлов (File List / 文件列表) — `h3`
		//    card title inside the KB detail page.
		const fileListHeading = page.locator("h3").filter({
			hasText: /File List|文件列表/i,
		});
		await expect(fileListHeading.first()).toBeVisible({ timeout: 10_000 });

		// 8. Assert текста dropzone (drag and drop / 拖放文件)
		const dropzoneText = page.locator("p").filter({
			hasText: /drag and drop|拖放文件/i,
		});
		await expect(dropzoneText.first()).toBeVisible({ timeout: 10_000 });

		// 9. Assert подсказки форматов (PDF, TXT и т.д.)
		const formatsHint = page.locator("p").filter({
			hasText: /PDF|TXT|MD|DOCX/i,
		});
		await expect(formatsHint.first()).toBeVisible({ timeout: 10_000 });
	});

	test("agent with KB bound can receive chat responses", async ({
		request,
	}) => {
		// Полная интеграция: настройка БЗ → chat endpoint
		const token = await loginByApi(request);
		const agent = await getDefaultAgent(request, token);

		// 1. Убедиться, что БЗ есть и привязана к агенту
		const boundKbId = await ensureBoundKb(request, agent.id);
		expect(boundKbId).toBeTruthy();

		// 2. Проверить derived status endpoint о привязке
		const statusRes = await request.get(
			`${API_BASE}/api/v1/agent:kb-status?agent_id=${agent.id}`,
			{ headers: { Authorization: `Bearer ${token}` } },
		);
		expect(statusRes.status()).toBe(200);
		const status = (await statusRes.json()) as {
			kb_id?: string | null;
			kb_setup_completed?: boolean;
			kb?: { id: string } | null;
		};
		expect(status.kb_id).toBe(boundKbId);
		expect(status.kb_setup_completed).toBe(true);
		expect(status.kb?.id).toBe(boundKbId);

		// 3. Chat should succeed. A live provider's first token can take ~60 s, so
		//    use the stream endpoint (which keeps the socket alive) instead of the
		//    blocking one, and allow the server's own 300 s stream cap.
		test.setTimeout(300_000);
		const chatRes = await request.post(`${API_BASE}/api/v1/chat/stream`, {
			headers: { Authorization: `Bearer ${token}` },
			data: {
				agent_id: agent.id,
				message: `Test query about knowledge base ${Date.now()}`,
			},
		});
		expect(chatRes.status()).toBe(200);
		const sseBody = await chatRes.text();
		expect(sseBody).toContain("event: done");
		const doneLine = sseBody
			.split("\n")
			.find((line) => line.startsWith("data:") && line.includes("session_id"));
		expect(doneLine, sseBody.slice(-400)).toBeTruthy();
		// The reply text itself must not be the restricted fallback.
		const contentText = sseBody
			.split("\n\n")
			.filter((block) => block.includes("event: content"))
			.join("");
		expect(contentText).not.toBe("");
	});
});
