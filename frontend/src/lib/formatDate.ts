/**
 * Locale-aware date/time helpers for the admin console.
 *
 * Uses the active i18n language when provided; falls back to `ru-RU`.
 * Russian and other 24h locales get `hour12: false`.
 */

const DEFAULT_LOCALE = 'ru-RU';

function resolveLocale(locale?: string | null): string {
  if (locale === 'en-US' || locale === 'ru-RU') {
    return locale;
  }
  return DEFAULT_LOCALE;
}

function wants24Hour(locale: string): boolean {
  return locale !== 'en-US';
}

/** Short date + time for lists (sessions, leads, Q&A hits). */
export function formatDateTime(
  value: string | Date | null | undefined,
  locale?: string | null,
): string {
  if (value == null || value === '') return '';
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return '';
  const resolved = resolveLocale(locale);
  return date.toLocaleString(resolved, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: wants24Hour(resolved) ? false : undefined,
  });
}

/** Date only (agent list meta). */
export function formatDateOnly(
  value: string | Date | null | undefined,
  locale?: string | null,
): string | null {
  if (value == null || value === '') return null;
  const date = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString(resolveLocale(locale));
}
