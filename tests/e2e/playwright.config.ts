import { defineConfig, devices } from "@playwright/test";

/**
 * Конфигурация Playwright E2E для Basjoo.
 *
 * Два основных режима проектов:
 * - 'smoke': быстрый функциональный E2E на dev (localhost:3000)
 * - 'prod-like': E2E, близкий к продакшену, через nginx (localhost:80/443)
 *
 * Переменные окружения:
 * - BASE_URL: URL админ-панели (по умолчанию: http://localhost:3000)
 * - API_BASE_URL: URL backend API (по умолчанию: http://localhost:8000)
 * - ADMIN_EMAIL: email тестового админа (по умолчанию: test@example.com)
 * - ADMIN_PASSWORD: пароль тестового админа (по умолчанию: testpassword123)
 */

const isCI = !!process.env.CI;
const isProdLike = process.env.E2E_ENV === "prod";

const baseURL =
	process.env.BASE_URL ||
	(isProdLike ? "http://localhost" : "http://localhost:3000");

export default defineConfig({
	testDir: "./specs",
	fullyParallel: false,
	forbidOnly: isCI,
	retries: isCI ? 2 : 0,
	workers: 1, // Последовательный запуск, чтобы избежать гонок в тестах логина
	ignoreSnapshots: false,
	reporter: [["html", { outputFolder: "../playwright-report" }], ["list"]],
	// Не подхватывать vitest-файлы frontend (не Playwright)
	testIgnore: ["**/frontend/**", "**/widget/**", "**/backend/**"],
	use: {
		baseURL,
		trace: "on-first-retry",
		video: "retain-on-failure",
		screenshot: "only-on-failure",
	},
	// Global setup runs once before all tests: ensures admin login works and default agent context exists
	globalSetup: "./global.setup.ts",
	projects: [
		// Smoke E2E against dev environment - runs core admin/chat specs only
		{
			name: "smoke",
			testMatch: [
				"admin-auth.spec.ts",
				"playground-streaming.spec.ts",
				"knowledge-indexing.spec.ts",
				"sessions-takeover.spec.ts",
				"recent-commits.spec.ts",
				"api-keys-validation.spec.ts",
				"url-clear-all.spec.ts",
				"mobile-scroll.spec.ts",
			],
			use: {
				...devices["Desktop Chrome"],
				baseURL: process.env.BASE_URL || "http://localhost:3000",
				viewport: { width: 1280, height: 720 },
			},
		},
		// Widget cross-origin E2E (requires host pages and external config)
		{
			name: "widget-cross-origin",
			testMatch: ["widget-cross-origin.spec.ts"],
			use: {
				...devices["Desktop Chrome"],
				baseURL: process.env.HOST_BASE_URL || "http://localhost",
				viewport: { width: 1280, height: 720 },
			},
		},
		// Production-approximate E2E via nginx (runs all specs via nginx)
		{
			name: "prod-like",
			timeout: 60_000, // С 30 с по умолчанию до 60 с из-за задержки nginx
			use: {
				...devices["Desktop Chrome"],
				baseURL: process.env.BASE_URL || "http://localhost",
				viewport: { width: 1280, height: 720 },
			},
		},
	],
	webServer: isProdLike
		? undefined
		: [
				{
					command: "docker compose --profile dev up -d",
					url: "http://localhost:3000",
					timeout: 120_000,
					reuseExistingServer: true,
				},
			],
});
