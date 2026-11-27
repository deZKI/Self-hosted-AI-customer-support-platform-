const SUPPORTED_LOCALES = new Set(['ru-RU', 'en-US']);

/** Resolve stored/requested locale; legacy zh-CN and unknowns → ru-RU. */
export function resolveAppLocale(raw: string | null | undefined): string {
  if (raw && SUPPORTED_LOCALES.has(raw)) {
    return raw;
  }
  return 'ru-RU';
}
