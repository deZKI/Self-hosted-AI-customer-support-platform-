import { describe, expect, it } from "vitest";
import { resolveAppLocale } from "../../src/i18n/resolveLocale";

describe("resolveAppLocale", () => {
	it("defaults unsupported and legacy zh-CN to ru-RU", () => {
		expect(resolveAppLocale(null)).toBe("ru-RU");
		expect(resolveAppLocale(undefined)).toBe("ru-RU");
		expect(resolveAppLocale("zh-CN")).toBe("ru-RU");
		expect(resolveAppLocale("fr-FR")).toBe("ru-RU");
	});

	it("keeps supported locales", () => {
		expect(resolveAppLocale("ru-RU")).toBe("ru-RU");
		expect(resolveAppLocale("en-US")).toBe("en-US");
	});
});
