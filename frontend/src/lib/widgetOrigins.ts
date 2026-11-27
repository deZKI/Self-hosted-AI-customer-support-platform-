/**
 * Разбор и валидация origin виджета.
 *
 * Для поля `allowed_widget_origins` в AgentSettings.
 * Поведение как `normalize_widget_origin` в `backend/api/v1/schemas.py`.
 */

export interface WidgetOriginValidationResult {
  normalizedOrigins: string[];
  invalidOrigins: string[];
}

/**
 * Многострочный/через запятую ввод → список origin.
 * Режем по переводу строки или запятой, trim, пустые отбрасываем.
 */
export function parseAllowedWidgetOriginsText(value: string): string[] {
  return value
    .split(/[\n,]/)
    .map((origin) => origin.trim())
    .filter(Boolean);
}

/**
 * Нормализация и проверка origin виджета.
 *
 * - Разделители: перевод строки или запятая
 * - Только http/https
 * - Без учётных данных в URL
 * - origin в нижнем регистре (protocol + host)
 * - Без path, query, fragment
 * - Дедупликация после нормализации
 *
 * Возвращает валидные origin и список невалидных строк.
 */
export function validateAllowedWidgetOriginsText(
  value: string,
): WidgetOriginValidationResult {
  const normalizedOrigins: string[] = [];
  const invalidOrigins: string[] = [];
  const seenOrigins = new Set<string>();

  for (const origin of parseAllowedWidgetOriginsText(value)) {
    try {
      const url = new URL(origin);
      const protocol = url.protocol.toLowerCase();
      if (
        (protocol !== 'http:' && protocol !== 'https:') ||
        !url.host ||
        url.username ||
        url.password
      ) {
        invalidOrigins.push(origin);
        continue;
      }

      const normalizedOrigin = `${protocol}//${url.host.toLowerCase()}`;
      if (!seenOrigins.has(normalizedOrigin)) {
        seenOrigins.add(normalizedOrigin);
        normalizedOrigins.push(normalizedOrigin);
      }
    } catch {
      invalidOrigins.push(origin);
    }
  }

  return { normalizedOrigins, invalidOrigins };
}