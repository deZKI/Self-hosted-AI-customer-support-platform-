// @vitest-environment jsdom
/**
 * #74 — хелпер подстановки, прямой тест контракта:
 *
 *  1. известные переменные подставляются, прочий текст без изменений;
 *  2. `{{x | fallback}}` — fallback при пустом/отсутствующем `x`;
 *  3. без fallback остаётся литерал `{{x}}`;
 *  4. fallback дословно (trim пробелов, `|` внутри сохраняем);
 *  5. пробелы внутри `{}` не важны.
 */
import { describe, expect, it } from "vitest";
import {
	MACRO_BODY_MAX_LENGTH,
	MACRO_NAME_MAX_LENGTH,
	substituteMacroVariables,
} from "../../services/api";

const context = {
	visitorName: "Dana Visitor",
	visitorEmail: "dana@example.com",
	operatorName: "Olive Operator",
	sessionId: "pub_sess_1",
};

describe("#74 substituteMacroVariables", () => {
	it("fills every variable the console knows", () => {
		expect(
			substituteMacroVariables(
				"{{visitor.name}} <{{visitor.email}}> #{{session.id}} by {{operator.name}}",
				context,
			),
		).toBe("Dana Visitor <dana@example.com> #pub_sess_1 by Olive Operator");
	});

	it("leaves text that carries no variable untouched", () => {
		expect(substituteMacroVariables("Plain reply, no braces.", context)).toBe(
			"Plain reply, no braces.",
		);
		expect(substituteMacroVariables("", context)).toBe("");
	});

	it("renders the fallback when the variable is missing", () => {
		expect(
			substituteMacroVariables("Call {{visitor.phone | 400-800-1234}}.", context),
		).toBe("Call 400-800-1234.");
	});

	it("renders the fallback when the variable is present but empty", () => {
		expect(
			substituteMacroVariables("Hi {{visitor.name | there}}", {
				...context,
				visitorName: "   ",
			}),
		).toBe("Hi there");
	});

	it("prefers the value over the fallback", () => {
		expect(
			substituteMacroVariables("Hi {{visitor.name | there}}", context),
		).toBe("Hi Dana Visitor");
	});

	it("keeps an unresolved variable literal, braces included", () => {
		expect(
			substituteMacroVariables("Org: {{visitor.company}}", context),
		).toBe("Org: {{visitor.company}}");
	});

	it("tolerates whitespace around the name and the pipe", () => {
		expect(
			substituteMacroVariables("{{ visitor.name }} / {{ visitor.phone | n/a }}", context),
		).toBe("Dana Visitor / n/a");
	});

	it("mirrors the API caps", () => {
		// Лимиты совпадают с `MACRO_*_MAX_LENGTH` в backend/api/v1/schemas.py.
		expect(MACRO_NAME_MAX_LENGTH).toBe(200);
		expect(MACRO_BODY_MAX_LENGTH).toBe(2500);
	});
});
