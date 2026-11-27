// @vitest-environment jsdom
/**
 * Lane C (#72+#74) — паритет локалей.
 * Нет EN в JSX; ключи в обоих каталогах; RU не копипаста EN.
 */
import { describe, expect, it } from "vitest";
import enUS from "../../locales/en-US/common.json";
import ruRU from "../../locales/ru-RU/common.json";

/** Все leaf-пути объекта, отсортированы. */
function leafPaths(value: unknown, prefix = ""): string[] {
	if (value === null || typeof value !== "object") return [prefix];
	return Object.entries(value as Record<string, unknown>)
		.flatMap(([key, child]) =>
			leafPaths(child, prefix ? `${prefix}.${key}` : key),
		)
		.sort();
}

describe("lane C locale parity (#72 + #74)", () => {
	it("navigation.leads exists in both catalogs", () => {
		expect(enUS.navigation.leads).toBe("Leads");
		expect(ruRU.navigation.leads).toBe("Заявки");
	});

	it("the leads section has the same keys in both catalogs", () => {
		expect(leafPaths(enUS.leads)).toEqual(leafPaths(ruRU.leads));
		// ...and covers the whole surface экран renders.
		for (const key of [
			"title",
			"subtitle",
			"uncontactedCount",
			"totalCount",
			"filterLabel",
			"unknownName",
			"contacted",
			"notContacted",
			"contactedToggle",
			"message",
			"openSession",
			"closeDetail",
			"reload",
			"emptyTitle",
			"emptyDescription",
			"sources.all",
			"sources.offline-form",
			"sources.prechat",
			"sources.trigger",
			"sources.manual",
			"columns.name",
			"columns.email",
			"columns.phone",
			"columns.source",
			"columns.page",
			"columns.created",
			"columns.contacted",
			"errors.loadFailed",
			"errors.updateFailed",
		] as const) {
			const path = key.split(".");
			const read = (catalog: unknown): unknown =>
				path.reduce<unknown>(
					(acc, part) =>
						acc && typeof acc === "object"
							? (acc as Record<string, unknown>)[part]
							: undefined,
					catalog,
				);
			expect(typeof read(enUS.leads), `en-US leads.${key}`).toBe("string");
			expect(typeof read(ruRU.leads), `ru-RU leads.${key}`).toBe("string");
		}
	});

	it("the prechat section has the same keys in both catalogs", () => {
		expect(leafPaths(enUS.prechat)).toEqual(leafPaths(ruRU.prechat));
		// Все три режима prechat есть в обоих каталогах.
		for (const mode of ["off", "optional", "required"] as const) {
			expect(
				typeof (enUS.prechat.modes as Record<string, string>)[mode],
			).toBe("string");
			expect(
				typeof (ruRU.prechat.modes as Record<string, string>)[mode],
			).toBe("string");
			expect(
				typeof (enUS.prechat.modeHints as Record<string, string>)[mode],
			).toBe("string");
			expect(
				typeof (ruRU.prechat.modeHints as Record<string, string>)[mode],
			).toBe("string");
		}
	});

	it("the macros section has the same keys in both catalogs", () => {
		expect(leafPaths(enUS.macros)).toEqual(leafPaths(ruRU.macros));
		for (const key of [
			"title",
			"description",
			"variablesHint",
			"create",
			"save",
			"reload",
			"loadHintTitle",
			"emptyTitle",
			"emptyDescription",
			"nameLabel",
			"bodyLabel",
			"nameCap",
			"bodyCap",
			"editLabel",
			"deleteLabel",
			"pickerToggle",
			"searchPlaceholder",
			"insertLabel",
			"emptyPicker",
			"errors.loadFailed",
			"errors.saveFailed",
			"errors.deleteFailed",
			"errors.required",
			"errors.tooLong",
		] as const) {
			const path = key.split(".");
			const read = (catalog: unknown): unknown =>
				path.reduce<unknown>(
					(acc, part) =>
						acc && typeof acc === "object"
							? (acc as Record<string, unknown>)[part]
							: undefined,
					catalog,
				);
			expect(typeof read(enUS.macros), `en-US macros.${key}`).toBe("string");
			expect(typeof read(ruRU.macros), `ru-RU macros.${key}`).toBe("string");
		}
	});

	it("uses the word macro, never canned", () => {
		// В спеке везде «macro», не «canned» из чужого копирайта.
		const text = JSON.stringify({ enUS: enUS.macros, ruRU: ruRU.macros });
		expect(text.toLowerCase()).not.toContain("canned");
	});

	it("actually translates the Russian copy rather than copying English", () => {
		expect(ruRU.leads.title).not.toBe(enUS.leads.title);
		expect(ruRU.prechat.title).not.toBe(enUS.prechat.title);
		expect(ruRU.macros.title).not.toBe(enUS.macros.title);
		expect(ruRU.macros.emptyTitle).not.toBe(enUS.macros.emptyTitle);
		expect(ruRU.prechat.modeHints.off).not.toBe(enUS.prechat.modeHints.off);
	});
});
