/**
 * ФАЙЛ ГЕНЕРИРУЕТСЯ — НЕ РЕДАКТИРОВАТЬ ВРУЧНУЮ.
 *
 * Источник: `widget/src/theme.ts` (`npm run sync-widget-theme`).
 *
 * Зеркало `frontend/src/index.css` в SPA-пакете (в образе нет `widget/`).
 * `backend/tests/test_widget_palette.py` требует совпадения с источником
 * кроме этого заголовка — превью и виджет не расходятся.
 */

/**
 * Зеркало design tokens виджета (#48, контракт C7).
 *
 * DS консоли — `frontend/src/index.css`. Виджет на чужом сайте не читает CSS
 * runtime — дублируем подмножество здесь; `theme.test.ts` валит сборку при расхождении.
 *
 * Правила:
 *   - Единственное место цветов/радиусов/теней/типографики для виджета.
 *   - `hsl(...)` копируются дословно (не в hex) для parity-теста.
 *   - Spacing: в консоли `rem`, на host rem ≠ наш — отдаём px (сетка 4px).
 *   - `elevationN`: `var()` развёрнуты — на host нет `--color-shadow`.
 *
 * Чистые данные: parity-тест и превью настроек.
 */

/** Палитра, геометрия и типографика одной темы. */
export interface WidgetTheme {
  /* Поверхности — трёхступенчатый ramp консоли */
  surface: string;
  surfaceRaised: string;
  surfaceSunken: string;

  /* Роли текста */
  textPrimary: string;
  textSecondary: string;
  textMuted: string;
  textInverse: string;

  /* Линии */
  border: string;
  borderFocus: string;

  /* Бренд */
  accent: string;
  /** Текст поверх accent-fill (`.btn-primary`). */
  accentContrast: string;

  /* Состояния */
  error: string;
  errorBg: string;
  success: string;
  successBg: string;

  /* Скругления — 6 / 10 / 14 / full */
  radiusSm: string;
  radiusMd: string;
  radiusLg: string;
  radiusFull: string;

  /* Отступы — сетка 4px в px (см. заголовок) */
  space1: string;
  space2: string;
  space3: string;
  space4: string;
  space5: string;
  space6: string;

  /* Тени */
  shadow1: string;
  shadow2: string;
  shadow3: string;

  /* Типографика */
  fontDisplay: string;
  fontText: string;

  /* Elevation — кольцо + тёплая тень, `var()` развёрнуты */
  elevation1: string;
  elevation2: string;
  elevation3: string;

  /* Межстрочный интервал */
  leadingTight: string;
  leadingSnug: string;
  leadingNormal: string;
}

/**
 * Accent консоли — жёлтый логотип, `hsl(48, 96%, 49%)`.
 *
 * Fallback виджета при пустом `agent.widget_color`;
 * тот же литерал, что `DEFAULT_WIDGET_COLOR` (контракт C1).
 */
export const ACCENT = '#F9CA02';

/** Псевдоним {@link ACCENT} — имя из спека. */
export const DEFAULT_ACCENT = ACCENT;

/* --------------------------------------------------------------------------
 * Геометрия, отступы, тип — без привязки к теме (`:root`).
 * ------------------------------------------------------------------------ */

const RADIUS_SM = '6px';
const RADIUS_MD = '10px';
const RADIUS_LG = '14px';
const RADIUS_FULL = '9999px';

const SPACE_1 = '4px';
const SPACE_2 = '8px';
const SPACE_3 = '12px';
const SPACE_4 = '16px';
const SPACE_5 = '20px';
const SPACE_6 = '24px';

const LEADING_TIGHT = '1.25';
const LEADING_SNUG = '1.4';
const LEADING_NORMAL = '1.5';

const FONT_DISPLAY =
  "'Outfit', -apple-system, BlinkMacSystemFont, 'SF Pro Display', 'Segoe UI Variable Display', 'Segoe UI', system-ui, sans-serif";
const FONT_TEXT =
  "-apple-system, BlinkMacSystemFont, 'SF Pro Text', 'Segoe UI Variable Text', 'Segoe UI', system-ui, sans-serif";

/* --------------------------------------------------------------------------
 * Тёмная — `:root, :root[data-theme='dark']`
 * ------------------------------------------------------------------------ */

const DARK: WidgetTheme = {
  surface: 'hsl(30, 7%, 9.5%)',
  surfaceRaised: 'hsl(30, 8%, 12.5%)',
  surfaceSunken: 'hsl(30, 6%, 13%)',

  textPrimary: 'hsl(40, 20%, 96%)',
  textSecondary: 'hsl(40, 10%, 76%)',
  textMuted: 'hsl(40, 8%, 63%)',
  // Тёплый near-black поверх жёлтой заливки (`.btn-primary`).
  textInverse: 'hsl(40, 30%, 8%)',

  border: 'hsl(35, 12%, 46%)',
  borderFocus: 'hsl(48, 96%, 49%)',

  accent: 'hsl(48, 96%, 49%)',
  accentContrast: 'hsl(40, 30%, 8%)',

  error: 'hsl(352, 80%, 68%)',
  errorBg: 'hsl(352, 22%, 15%)',
  success: 'hsl(150, 55%, 52%)',
  successBg: 'hsl(150, 20%, 13%)',

  radiusSm: RADIUS_SM,
  radiusMd: RADIUS_MD,
  radiusLg: RADIUS_LG,
  radiusFull: RADIUS_FULL,

  space1: SPACE_1,
  space2: SPACE_2,
  space3: SPACE_3,
  space4: SPACE_4,
  space5: SPACE_5,
  space6: SPACE_6,

  shadow1: '0 1px 2px hsl(30, 40%, 2%, 0.28)',
  shadow2:
    '0 2px 6px hsl(30, 40%, 2%, 0.32), 0 8px 20px -12px hsl(30, 40%, 2%, 0.4)',
  shadow3:
    '0 12px 32px -16px hsl(30, 40%, 2%, 0.55), 0 2px 8px hsl(30, 40%, 2%, 0.3)',

  fontDisplay: FONT_DISPLAY,
  fontText: FONT_TEXT,

  elevation1: '0 1px 2px hsl(30, 40%, 2%, 0.35), 0 0 0 1px hsl(35, 12%, 46%)',
  elevation2: '0 2px 4px hsl(30, 40%, 2%, 0.5), 0 0 0 1px hsl(35, 12%, 46%)',
  elevation3: '0 12px 32px hsl(30, 40%, 2%, 0.5), 0 0 0 1px hsl(35, 12%, 46%)',

  leadingTight: LEADING_TIGHT,
  leadingSnug: LEADING_SNUG,
  leadingNormal: LEADING_NORMAL,
};

/* --------------------------------------------------------------------------
 * Светлая — `:root[data-theme='light']`
 * ------------------------------------------------------------------------ */

const LIGHT: WidgetTheme = {
  surface: 'hsl(40, 30%, 97.5%)',
  surfaceRaised: 'hsl(40, 25%, 100%)',
  surfaceSunken: 'hsl(40, 15%, 90%)',

  textPrimary: 'hsl(30, 25%, 11%)',
  textSecondary: 'hsl(30, 14%, 30%)',
  textMuted: 'hsl(30, 10%, 40%)',
  textInverse: 'hsl(0, 0%, 100%)',

  border: 'hsl(35, 12%, 46%)',
  borderFocus: 'hsl(38, 92%, 26%)',

  // На светлой accent 26% — контраст 4.5:1; заливка с белым текстом.
  accent: 'hsl(38, 92%, 26%)',
  accentContrast: 'hsl(0, 0%, 100%)',

  error: 'hsl(348, 78%, 38%)',
  errorBg: 'hsl(348, 80%, 95%)',
  success: 'hsl(154, 85%, 24%)',
  successBg: 'hsl(152, 60%, 94%)',

  radiusSm: RADIUS_SM,
  radiusMd: RADIUS_MD,
  radiusLg: RADIUS_LG,
  radiusFull: RADIUS_FULL,

  space1: SPACE_1,
  space2: SPACE_2,
  space3: SPACE_3,
  space4: SPACE_4,
  space5: SPACE_5,
  space6: SPACE_6,

  shadow1: '0 1px 2px hsl(30, 30%, 20%, 0.12)',
  shadow2:
    '0 2px 6px hsl(30, 30%, 20%, 0.14), 0 8px 20px -12px hsl(30, 30%, 20%, 0.18)',
  shadow3:
    '0 12px 32px -16px hsl(30, 30%, 20%, 0.24), 0 2px 8px hsl(30, 30%, 20%, 0.12)',

  fontDisplay: FONT_DISPLAY,
  fontText: FONT_TEXT,

  elevation1: '0 1px 2px hsl(30, 30%, 20%, 0.12), 0 0 0 1px hsl(35, 12%, 46%)',
  elevation2: '0 2px 4px hsl(30, 30%, 20%, 0.18), 0 0 0 1px hsl(35, 12%, 46%)',
  elevation3: '0 12px 32px hsl(30, 30%, 20%, 0.18), 0 0 0 1px hsl(35, 12%, 46%)',

  leadingTight: LEADING_TIGHT,
  leadingSnug: LEADING_SNUG,
  leadingNormal: LEADING_NORMAL,
};

/** Обе палитры. */
export const THEMES: { light: WidgetTheme; dark: WidgetTheme } = {
  light: LIGHT,
  dark: DARK,
};

/** Палитра одной темы. */
export function resolveTheme(prefersDark: boolean): WidgetTheme {
  return prefersDark ? THEMES.dark : THEMES.light;
}
