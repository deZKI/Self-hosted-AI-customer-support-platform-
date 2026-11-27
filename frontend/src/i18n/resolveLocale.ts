const SUPPORTED_LOCALES = new Set(['ru-RU', 'en-US']);

/**
 * Нормализует сохранённую/запрошенную локаль.
 * Legacy zh-CN и неизвестные значения → ru-RU (дефолт продукта).
 */
export function resolveAppLocale(raw: string | null | undefined): string {
  if (raw && SUPPORTED_LOCALES.has(raw)) {
    return raw;
  }
  return 'ru-RU';
}
