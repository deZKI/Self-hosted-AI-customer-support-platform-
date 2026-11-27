import { describe, it, expect } from "vitest";
import enUS from "../../src/locales/en-US/common.json";
import ruRU from "../../src/locales/ru-RU/common.json";

function collectStrings(value: unknown): string[] {
	if (typeof value === "string") return [value];
	if (Array.isArray(value)) return value.flatMap(collectStrings);
	if (value && typeof value === "object") {
		return Object.values(value as Record<string, unknown>).flatMap(
			collectStrings,
		);
	}
	return [];
}

describe("ru-RU debug area copy", () => {
	it("uses Тестирование instead of Playground in Russian copy", () => {
		const allStrings = collectStrings(ruRU);

		expect(ruRU.navigation.playground).toBe("Тестирование");
		expect(allStrings.filter((text) => text.includes("Playground"))).toEqual(
			[],
		);
	});

	it("uses consistent Russian navigation labels", () => {
		expect(ruRU.navigation.dashboard).toMatch(/консол|панел/i);
		expect(ruRU.navigation.agents).toBe("AI-ассистенты");
		expect(ruRU.navigation.sessions).toBe("Диалоги");
		expect(ruRU.navigation.leads).toBe("Заявки");
	});

	it("uses Russian failed status badge (not raw English Failed)", () => {
		expect(ruRU.status.failed).not.toBe("Failed");
		const allStrings = collectStrings(ruRU);
		expect(allStrings.filter((text) => text === "Failed")).toEqual([]);
	});

	it("provides a Russian friendly fallback for unprocessable files", () => {
		expect(ruRU.files.processingFailedFallback).not.toContain(
			"couldn't process",
		);
		expect(ruRU.files.processingFailedFallback).not.toContain("We couldn't");
		expect(ruRU.files.processingFailedFallback).toMatch(/[А-Яа-яЁё]/);
	});
});

describe("#47 webhook and ingestion-error copy", () => {
	it("translates the webhook settings card in both locales", () => {
		for (const catalog of [ruRU, enUS]) {
			expect(Object.keys(catalog.webhooks).sort()).toEqual(
				[
					"description",
					"secretHint",
					"secretLabel",
					"secretMasked",
					"secretPlaceholder",
					"secretSetHint",
					"title",
					"urlHint",
					"urlLabel",
					"urlPlaceholder",
				].sort(),
			);
		}
		expect(ruRU.webhooks.title).toBe(enUS.webhooks.title); // "Webhook" kept
		expect(ruRU.webhooks.urlHint).not.toBe(enUS.webhooks.urlHint);
		for (const event of [
			"session.created",
			"message.created",
			"handoff.requested",
			"lead.created",
			"document.indexed",
		]) {
			expect(ruRU.webhooks.urlHint).toContain(event);
			expect(enUS.webhooks.urlHint).toContain(event);
		}
	});
});
