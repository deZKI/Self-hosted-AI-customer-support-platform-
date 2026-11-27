/**
 * Snippet установки виджета (#40).
 *
 * Раньше URL собирали из `window.location.origin` при пустом `VITE_API_BASE_URL` —
 * с localhost уходил localhost-код. Сейчас `/api/v1/agents/{id}/embed.js` рендерится
 * на сервере с `api_base`, allowlist, excluded paths и display mode; origin —
 * `PUBLIC_BASE_URL` / `X-Forwarded-Host` (как `/config:public`). Браузер только
 * склеивает origin сервера.
 */

/**
 * Единственный origin для snippet.
 *
 * `window.location.origin` не используется — на dev-машине это localhost,
 * ради чего модуль и существует. Origin передаёт ответ сервера.
 */
export function resolveWidgetScriptBaseUrl(
  publicOrigin: string | null | undefined,
): string {
  const trimmed = publicOrigin?.trim().replace(/\/+$/, '');
  return trimmed && /^https?:\/\//.test(trimmed) ? trimmed : '';
}

/**
 * Origin сервера указывает на эту машину (loopback).
 *
 * Так бывает без `PUBLIC_BASE_URL` и прокси (#40). Snippet всё равно копируют,
 * но консоль предупреждает — делиться кодом можно только с нормальным адресом.
 */
export function isLoopbackOrigin(origin: string | null | undefined): boolean {
  const trimmed = origin?.trim().replace(/\/+$/, '');
  if (!trimmed) return false;
  try {
    const { hostname } = new URL(trimmed);
    if (hostname === 'localhost' || hostname.endsWith('.localhost')) return true;
    // IPv6 в скобках: `[::1]`.
    const bare = hostname.replace(/^\[|\]$/g, '');
    if (bare === '::1' || bare === '0.0.0.0') return true;
    // 127.0.0.0/8 — dotted-форма, литерал адреса.
    return bare.startsWith('127.');
  } catch {
    return false;
  }
}

/**
 * Один тег `<script>`, без inline-конфига — всё в `embed.js`.
 * Текст для кнопки «Копировать».
 */
export function buildWidgetEmbedCode(
  agentId: string,
  publicOrigin: string | null | undefined,
): string {
  const base = resolveWidgetScriptBaseUrl(publicOrigin);
  if (!base || !agentId) {
    return '';
  }
  const src = `${base}/api/v1/agents/${encodeURIComponent(agentId)}/embed.js`;
  return `<script src="${src}" async></script>`;
}