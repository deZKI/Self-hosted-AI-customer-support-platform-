/**
 * Basjoo AI Chat Widget — встраиваемый чат.
 *
 * Цвета, радиусы, отступы, тени и типографика — из `./theme`, зеркала
 * `frontend/src/index.css` (единый источник правды консоли). `theme.test.ts`
 * падает, если зеркало разъехалось.
 *
 * Не добавляйте сюда литералы цвета/радиуса/тени/шрифта: красьте через
 * `theme.*` (или операторский `widget_color`), иначе виджет будет выглядеть
 * как другой продукт. См. issue #48.
 */

import { DEFAULT_ACCENT, resolveTheme } from './theme';

interface WidgetConfig {
  agentId: string;
  apiBase?: string;
  themeColor?: string;
  logoUrl?: string;
  title?: string;
  welcomeMessage?: string;
  language?: 'auto' | string;
  position?: 'left' | 'right';
  theme?: 'light' | 'dark' | 'auto';
}

interface PublicWidgetConfig {
  widget_title?: string | null;
  welcome_message?: string | null;
  widget_color?: string | null;
  default_agent_id?: string | null;
  /** #43: `online` считается на сервере из business_hours при каждом запросе. */
  online?: boolean | null;
  business_hours?: BusinessHoursConfig | null;
  away_message?: string | null;
  /** #46: агент принимает только подписанные идентичности (HMAC по email). */
  identity_required?: boolean | null;
  /** #73: `off` | `optional` | `required` — политика prechat-формы. */
  prechat_mode?: string | null;
  /** #73: текст оператора о том, что диалог с ИИ — показывается дословно. */
  ai_disclosure?: string | null;
}

/**
 * #46: подписанная идентичность, которую хост считает на сервере.
 *
 * `hash` — `hmac_sha256(identity_secret, email)` в hex. Секрет в браузер не
 * попадает: после логина хост передаёт объект в `window.Basjoo.identify()`.
 * Виджет хранит только `email:hash` — это и есть `visitor_id`.
 */
interface VisitorIdentity {
  email?: string;
  hash?: string;
}

/** Контракт C6: день 0 = понедельник, минуты от локальной полуночи. */
interface BusinessHoursConfig {
  timezone?: string;
  schedule?: Array<{ day: number; start: number; end: number }>;
}

/** #40: стартер над композером; `path` ограничивает страницей. */
interface WidgetStarter {
  label?: string;
  action?: 'message' | 'link';
  /** Текст при `message`, URL при `link`. */
  value?: string;
  url?: string;
  /** Опциональный regex: стартер только где совпадает `location.pathname`. */
  path?: string;
}

/** #40: карточка на экране входа. Нет карточек = приветствие по умолчанию. */
interface WidgetCard {
  logo?: string;
  heading?: string;
  text?: string;
  chat?: boolean | string;
  kb_search?: boolean | string;
  form?: boolean | string;
}

/**
 * #40: литерал, который сервер «запекает» в `embed.js`.
 *
 * Все поля — константы для этого хоста: при наличии объекта виджет никогда
 * не выводит origin и API base из `window.location` — loader одинаков
 * для каждого посетителя.
 */
interface EmbedConfig {
  agent_id?: string;
  api_base?: string;
  allowed_domains?: string[];
  excluded_paths?: string[];
  display_mode?: 'bubble' | 'inline' | 'iframe';
  starters?: WidgetStarter[];
  cards?: WidgetCard[];
  traffic_percentage?: number;
  inline_container?: string | null;
}

/**
 * #70: кто сгенерировал реплику ассистента. `human` — оператор, `scripted` —
 * FAQ без модели; такие ходы не оцениваются: thumbs — про ответ *модели*,
 * на человеческий ответ в аналитике будет лишняя строка.
 */
type AnswerMode = 'ai' | 'human' | 'scripted'

interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  sources?: Source[];
  timestamp: Date;
  /** #70: сохранённая строка ассистента для отправки оценки. */
  messageId?: number | null;
  /** #70: сохранённый голос на этом ходе (-1 | 0 | 1). */
  rating?: number;
  /** #70: кто ответил — оценивать можно только ходы `ai`. */
  answerMode?: AnswerMode;
}

/** #71: файл, который посетитель прикрепил и сервер принял. */
interface PendingAttachment {
  id: string;
  filename: string;
  mime: string;
  kind: 'image' | 'document';
  /** #71: локальный preview URL для чипа изображения (нигде не уходит). */
  previewUrl?: string;
}

/**
 * #71: подмножество `ChatAttachmentPayload` для виджета. Текст документа —
 * материал промпта и намеренно не в payload.
 */
interface ChatAttachmentResponse {
  id?: string;
  filename?: string;
  mime?: string | null;
  kind?: string | null;
  status?: string | null;
  /**
   * #71: ПУБЛИЧНАЯ сессия вложения. Роут загрузки создаёт её до первого
   * сообщения; следующий ход обязан переиспользовать сессию — иначе
   * `load_turn_attachments` (session-scoped) молча потеряет файл.
   */
  session_id?: string | null;
}

/** #73: данные prechat-формы. Только оверлей. */
interface PrechatValues {
  name: string;
  email: string;
}

interface Source {
  type: 'url' | 'qa';
  title?: string;
  url?: string;
  snippet?: string;
  question?: string;
  id?: string;
}

interface StreamDoneMeta {
  message_id?: number | null;
  session_id?: string;
  taken_over?: boolean;
  /**
   * #43: кто отвечает дальше. `taken_over` ⇒ `human`.
   * #60: `scripted` — FAQ по ключу без модели.
   */
  mode?: 'ai' | 'human' | 'scripted';
  no_answer_reason?: string | null;
  /** #60: что сматчило `scripted` — пока всегда `keyword`. */
  matched_by?: string | null;
}

interface StreamErrorPayload {
  error?: string;
  code?: string;
}

interface StreamEventPayload {
  sources?: Source[];
  content?: string;
  elapsed?: number;
}

interface ChatHistoryMessage {
  id: number;
  role: 'user' | 'assistant' | 'system';
  content: string;
  sources?: Source[];
  /**
   * #70: голос хранится на *ходе посетителя*; после reload ответ показывает
   * оценку user-строки над ним.
   */
  rating?: number | null;
  /** #70: `human` — оператор, оценивать нельзя. */
  sender_type?: string | null;
  /**
   * #70: если сервер отдаст источник ответа (в админ-транскрипте есть `mode`;
   * `/chat/messages` пока нет). Нет поля = `ai`.
   */
  mode?: string | null;
}

function formatAssistantMessage(content: string, sources: Source[] = []): { content: string; references: Array<{ title: string; url: string }> } {
  if (!content) {
    return { content, references: [] };
  }

  const references: Array<{ title: string; url: string }> = [];
  const seenUrls = new Set<string>();
  const sourceByUrl = new Map<string, Source & { type: 'url'; url: string }>();

  for (const source of sources) {
    if (source.type !== 'url' || typeof source.url !== 'string' || !/^https?:\/\//.test(source.url) || sourceByUrl.has(source.url)) {
      continue;
    }
    sourceByUrl.set(source.url, source as Source & { type: 'url'; url: string });
  }

  const addReference = (url: string) => {
    if (seenUrls.has(url)) {
      return;
    }
    seenUrls.add(url);
    const source = sourceByUrl.get(url);
    references.push({
      title: source?.title?.trim() || url,
      url,
    });
  };

  const formattedContent = content.replace(
    /\[([^\]]+)\]\((#source-(\d+)|https?:\/\/[^\s)]+)\)/g,
    (_match, label: string, target: string, sourceIndexText?: string) => {
      if (sourceIndexText) {
        const sourceIndex = Number(sourceIndexText) - 1;
        const source = sources[sourceIndex];
        if (source && source.type === 'url' && source.url && /^https?:\/\//.test(source.url)) {
          addReference(source.url);
        }
        return label;
      }

      if (sourceByUrl.has(target)) {
        addReference(target);
        return label;
      }

      return _match;
    },
  );

  return {
    content: formattedContent,
    references,
  };
}

const AUTO_INIT_SCRIPT_PARAM_MAP = {
  agentId: ['agentId', 'agent_id'],
  apiBase: ['apiBase', 'api_base'],
  themeColor: ['themeColor', 'theme_color'],
  welcomeMessage: ['welcomeMessage', 'welcome_message'],
  language: ['language', 'locale'],
  position: ['position'],
  theme: ['theme'],
} as const

function buildDefaultLogoUrl(apiBase: string): string {
  if (!apiBase) {
    return '/basjoo-logo.png'
  }

  try {
    return new URL('/basjoo-logo.png', `${apiBase}/`).toString()
  } catch {
    return '/basjoo-logo.png'
  }
}

// --- #40: install surface ----------------------------------------------------

/** Точка монтирования inline/iframe по умолчанию, если оператор не задал селектор. */
const DEFAULT_INLINE_CONTAINER = '#basjoo-chat'
/** Вернувшемуся с телефона посетителю нельзя показывать полноэкранный takeover. */
const FINE_POINTER_QUERY = '(pointer: fine)'
const OPEN_STATE_KEY_PREFIX = 'basjoo_open_'
const ROLLOUT_KEY_PREFIX = 'basjoo_rollout_'

/**
 * Единый лимит длины сообщения, зеркало `ChatRequest.message.max_length`
 * (`backend/api/v1/schemas.py`). Лимит сервера и виджета не должны расходиться:
 * при 2000 виджет принимал то, что бэкенд рубил `422 string_too_long`, и
 * посетитель видел «Send failed». Пару фиксирует `tests/test_message_length_contract.py`.
 */
export const MAX_MESSAGE_LENGTH = 1000

/**
 * #71: лимиты вложений из `backend/api/v1/schemas.py`
 * (`ATTACHMENT_MAX_FILES` / `ATTACHMENT_MAX_FILE_BYTES`). Перебор отсекаем
 * на клиенте с понятным текстом — иначе 4xx сервера превращается в «Send failed».
 */
export const ATTACHMENT_MAX_FILES = 5
export const ATTACHMENT_MAX_FILE_BYTES = 5 * 1024 * 1024

/**
 * Литерал из `embed.js`, «запечённый» сервером.
 *
 * Читается один раз при загрузке модуля; только он может переопределить
 * `apiBase` — при наличии server config origin из `window.location` не выводим.
 */
function readEmbedConfig(): EmbedConfig | null {
  const raw = (window as Window & typeof globalThis & { __BASJOO_CONFIG__?: EmbedConfig }).__BASJOO_CONFIG__
  if (!raw || typeof raw !== 'object') {
    return null
  }
  return raw
}

/**
 * #46: похож ли `visitor_id` на подписанный `email:hash`?
 *
 * Как проверка формы на сервере (`services/visitor_identity.py`): один `:`
 * и 64 hex-символа. Только для решения, считать ли *сохранённое* значение
 * подписанным после reload; верификация подписи — только на сервере.
 */
function looksSigned(visitorId: string | null | undefined): boolean {
  if (typeof visitorId !== 'string') {
    return false
  }
  const separator = visitorId.lastIndexOf(':')
  if (separator <= 0) {
    return false
  }
  const digest = visitorId.slice(separator + 1)
  return digest.length === 64 && /^[0-9a-f]{64}$/.test(digest)
}

/**
 * #40: страница в списке исключений оператора?
 *
 * Битый шаблон игнорируем с warning — плохой regex не должен ломать хост.
 * Поэтому это выполняется до создания DOM.
 */
function isPathExcluded(pathname: string, patterns: readonly string[] | undefined): boolean {
  if (!Array.isArray(patterns)) {
    return false
  }

  for (const pattern of patterns) {
    if (typeof pattern !== 'string' || !pattern) {
      continue
    }
    try {
      if (new RegExp(pattern).test(pathname)) {
        return true
      }
    } catch {
      console.warn(`[Basjoo Widget] Ignoring an invalid excluded_paths pattern: ${pattern}`)
    }
  }

  return false
}

/** #40: показывать ли стартер на этой странице; непарсимый `path` игнорируем. */
function isStarterVisible(starter: WidgetStarter, pathname: string): boolean {
  const scope = typeof starter.path === 'string' ? starter.path.trim() : ''
  if (!scope) {
    return true
  }

  try {
    return new RegExp(scope).test(pathname)
  } catch {
    console.warn(`[Basjoo Widget] Ignoring an invalid starter path pattern: ${scope}`)
    return true
  }
}

/** Origin страницы: `scheme://host` без path и хвостового слэша. */
function currentOrigin(): string {
  try {
    return window.location.origin
  } catch {
    return ''
  }
}

/**
 * #40: «липкое» решение по rollout.
 *
 * Один раз на посетителя и сохраняем — без мерцания между перезагрузками.
 * При сбое storage — новая жеребьёвка, а не блокировка.
 */
function rolloutDecision(agentId: string, percentage: number, storage: StorageAdapter): boolean {
  if (percentage >= 100) {
    return true
  }
  if (percentage <= 0) {
    return false
  }

  const key = `${ROLLOUT_KEY_PREFIX}${agentId}`
  const stored = storage.getItem(key)
  if (stored === 'in') {
    return true
  }
  if (stored === 'out') {
    return false
  }

  const included = Math.random() * 100 < percentage
  storage.setItem(key, included ? 'in' : 'out')
  return included
}

/** Безопасный URL для `href`/`src`; `javascript:` и подобное отбрасываем. */
function safeExternalUrl(value: string | undefined): string {
  if (typeof value !== 'string' || !value.trim()) {
    return ''
  }
  const trimmed = value.trim()
  try {
    const url = new URL(trimmed, window.location.href)
    if (url.protocol !== 'http:' && url.protocol !== 'https:') {
      return ''
    }
    return url.toString()
  } catch {
    return ''
  }
}

// Обёртка над localStorage с try/catch и fallback в память
class StorageAdapter {
  private memoryStore = new Map<string, string>();
  private storageAvailable: boolean | null = null;

  private isAvailable(): boolean {
    if (this.storageAvailable !== null) {
      return this.storageAvailable;
    }
    try {
      const testKey = '__storage_test__';
      window.localStorage.setItem(testKey, 'test');
      window.localStorage.removeItem(testKey);
      this.storageAvailable = true;
      return true;
    } catch {
      this.storageAvailable = false;
      return false;
    }
  }

  getItem(key: string): string | null {
    if (this.isAvailable()) {
      try {
        return window.localStorage.getItem(key);
      } catch {
        // Переходим к хранилищу в памяти
      }
    }
    return this.memoryStore.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    if (this.isAvailable()) {
      try {
        window.localStorage.setItem(key, value);
        return;
      } catch {
        // Переходим к хранилищу в памяти
      }
    }
    this.memoryStore.set(key, value);
  }

  removeItem(key: string): void {
    if (this.isAvailable()) {
      try {
        window.localStorage.removeItem(key);
        return;
      } catch {
        // Переходим к хранилищу в памяти
      }
    }
    this.memoryStore.delete(key);
  }
}

class BasjooWidget {
  private config: Required<WidgetConfig>;
  private readonly hasTitleOverride: boolean;
  private readonly hasWelcomeMessageOverride: boolean;
  private container: HTMLElement | null = null;
  private button: HTMLElement | null = null;
  private unreadBadge: HTMLSpanElement | null = null;
  private chatWindow: HTMLElement | null = null;
  private messages: ChatMessage[] = [];
  private sessionId: string | null = null;
  private isOpen = false;
  private STORAGE_KEY: string;
  private readonly VISITOR_STORAGE_KEY = 'basjoo_visitor_id';
  private visitorId: string;
  // #46: `true`, когда хост передал подписанную идентичность. Виджет
  // шлёт `email:hash` как `visitor_id` и просит сервер поднять
  // тред этого человека, а не сессию из storage браузера.
  private identitySigned = false;
  // #46: агент режет неподписанных. Показываем строку в композере,
  // а не голый 403 в Network.
  private identityRequired = false;
  private storage: StorageAdapter;
  private effectiveTheme: 'light' | 'dark' = 'light';
  private originalTitle: string = '';
  private titleBlinkInterval: number | null = null;
  private hasUnread = false;
  private pollIntervalId: number | null = null;
  private lastMessageId: number = 0;
  private isSending = false;
  private streamAbortController: AbortController | null = null;
  private streamingMessage: HTMLDivElement | null = null;
  private streamingMessageContent: HTMLDivElement | null = null;
  private thinkingIndicator: HTMLDivElement | null = null;
  private thinkingIndicatorText: HTMLSpanElement | null = null;
  private thinkingElapsed = 0;
  private thinkingTimerId: number | null = null;
  private currentStreamContent = '';
  private currentStreamSources: Source[] = [];
  // #43 handoff: mode сессии, away-копия оператора и
  // флаг business-hours из `config:public`.
  private sessionMode: 'ai' | 'human' = 'ai';
  private isOnline = true;
  private awayMessage = '';
  private humanNoticeBar: HTMLElement | null = null;
  private headerHumanButton: HTMLButtonElement | null = null;
  private onlineCheckIntervalId: number | null = null;
  // Учёт императивных listener'ов для cleanup
  private _buttonClickListener: (() => void) | null = null;
  private _closeBtnClickListener: (() => void) | null = null;
  private _sendBtnClickListener: (() => void) | null = null;
  private _inputKeypressListener: ((e: KeyboardEvent) => void) | null = null;
  private _humanBtnClickListener: (() => void) | null = null;
  private _continueAiClickListener: (() => void) | null = null;
  // #40 install surface: server-baked литерал, режим отображения
  // и контейнер для inline/iframe.
  private embed: EmbedConfig | null;
  private displayMode: 'bubble' | 'inline' | 'iframe' = 'bubble';
  private mountTarget: HTMLElement | null = null;
  private iframeElement: HTMLIFrameElement | null = null;
  private cardsRendered = false;
  private openStateStorageKey: string;
  private _cardActionListeners: Array<() => void> = [];
  private _starterClickListeners: Array<() => void> = [];
  // #71: файлы для *следующего* хода. После send очищаем; ids —
  // то, что уходит в теле чата (`attachment_ids`).
  private pendingAttachments: PendingAttachment[] = [];
  // #71: >0 пока идёт upload — send блокируем.
  private uploadsInFlight = 0;
  // #71: upload строго по одному. Параллельные pre-chat pick'и
  // каждый минтят сессию (вторая чужая adopt'нутой),
  // оба читают `pendingAttachments` до записи файлов —
  // лимит 5 файлов можно удвоить.
  private attachmentUploadChain: Promise<void> = Promise.resolve();
  // #71/#75: epoch при сбросе диалога (New/End chat / смена identity).
  // Upload со старой сессии при завершении отбрасываем, не contaminating новую.
  // #71/#75: in-flight upload. При reset — abort: зависший stale upload
  private attachmentEpoch = 0;
  // не держит цепочку и выключенный композер
  // после ухода посетителя из разговора.
  // #73: политика prechat + disclosure из
  private attachmentAbortController: AbortController | null = null;
  // `config:public`. `off` и пустой disclosure — как сейчас.
  // #73: значения prechat. ТОЛЬКО ОВЕРЛЕЙ — не в
  private prechatMode: 'off' | 'optional' | 'required' = 'off';
  private aiDisclosure = '';
  // `this.messages`, поэтому после
  // `loadHistory()` их нет в транскрипте.
  // #73: `true`, пока значения не уехали в первом ходе.
  private prechatValues: PrechatValues | null = null;
  // Отдельно от `prechatValues`: форма остаётся submitted
  // (композер открыт) после отправки значений.
  // #73: только `optional` — посетитель закрыл форму, она не
  private prechatPending = false;
  // вернётся на странице («skip never repeats»).
  // #75: меню посетителя (New chat / End chat) и две action.
  private prechatSkipped = false;
  /**
   * #75: число *настоящих* ходов в сессии. Welcome — строка ассистента, не ход;
   * сессия есть после реплики посетителя. По `this.messages` меню откроется
   * на пустом виджете. Сброс: New/End chat.
   */
  private headerMenuButton: HTMLButtonElement | null = null;
  private headerMenu: HTMLElement | null = null;
  private newChatButton: HTMLButtonElement | null = null;
  private endChatButton: HTMLButtonElement | null = null;
  // #70/#71/#75/#73: учёт listener'ов для новых контролов.
  private realTurnCount = 0;
  // #40: контекст хоста через `window.Basjoo.setContext`.
  private _menuBtnClickListener: (() => void) | null = null;
  private _newChatClickListener: (() => void) | null = null;
  private _endChatClickListener: (() => void) | null = null;
  private _attachBtnClickListener: (() => void) | null = null;
  private _attachInputChangeListener: ((event: Event) => void) | null = null;
  private _prechatSubmitListener: ((event: Event) => void) | null = null;
  private _prechatSkipClickListener: (() => void) | null = null;
  private _documentClickListener: ((event: Event) => void) | null = null;
  // #46: живые инстансы на странице — `window.Basjoo.identify()` доходит
  private static pageContext: { before: string; after: string } = { before: '', after: '' }
  // #46: живые инстансы на странице — `window.Basjoo.identify()` доходит
  // до виджета, который хост сам не создал; pending identity
  // переживает паузу между `identify()` и монтированием
  // (server-rendered embed стартует на DOMContentLoaded).
  private static instances: BasjooWidget[] = []
  private static pendingIdentity: VisitorIdentity | null | undefined = undefined

  constructor(config: WidgetConfig) {
    // Server-rendered loader авторитетен: если есть — его
    // `api_base` — API base, `agent_id` подставляет пропущенный. Ничего
    // не выводим из `window.location` — те же байты на
    // на каждой странице хоста.
    this.embed = readEmbedConfig();
    const embedAgentId = this.embed?.agent_id
    const embedApiBase = this.embed?.api_base

    const apiBase = this.detectApiBase(config.apiBase || embedApiBase);
    const agentId = config.agentId || embedAgentId || '';
    this.hasTitleOverride = typeof config.title === 'string' && config.title.trim().length > 0;
    this.hasWelcomeMessageOverride = typeof config.welcomeMessage === 'string' && config.welcomeMessage.trim().length > 0;

    this.config = {
      agentId,
      apiBase,
      themeColor: config.themeColor || '',
      logoUrl: config.logoUrl || buildDefaultLogoUrl(apiBase),
      title: config.title || 'AI Assistant',
      welcomeMessage: config.welcomeMessage || 'Здравствуйте! Чем могу помочь?',
      language: config.language || 'auto',
      position: config.position || 'right',
      theme: config.theme || 'auto',
    };

    this.STORAGE_KEY = `basjoo_session_${this.config.agentId}`;
    this.openStateStorageKey = `${OPEN_STATE_KEY_PREFIX}${this.config.agentId}`;
    this.storage = new StorageAdapter();
    this.sessionId = this.storage.getItem(this.STORAGE_KEY);
    this.visitorId = this.storage.getItem(this.VISITOR_STORAGE_KEY) || this.generateVisitorId();
    // #46: сохранённый `email:hash` с прошлой загрузки всё ещё подписан;
    // reload сам по себе не делает посетителя анонимным.
    this.identitySigned = looksSigned(this.visitorId);
    BasjooWidget.instances.push(this);
    if (BasjooWidget.pendingIdentity !== undefined) {
      // Одноразово: хост идентифицировал посетителя до loader'а
      // смонтировался — первый виджет adopt'ит, дальше не повторяет.
      const pending = BasjooWidget.pendingIdentity
      BasjooWidget.pendingIdentity = undefined
      this.identify(pending)
    }

    const mode = this.embed?.display_mode
    this.displayMode = mode === 'inline' || mode === 'iframe' ? mode : 'bubble';

    this.effectiveTheme = this.getEffectiveTheme();
  }

  /**
   * #40: хост пишет контекст в два prompt-слота. Строки уходят как есть;
   * сервер оборачивает в блок и помечает как контекст страницы, не инструкции.
   */
  static setContext(context: { before?: string; after?: string } | null): void {
    const next = context && typeof context === 'object' ? context : {}
    BasjooWidget.pageContext = {
      before: typeof next.before === 'string' ? next.before : '',
      after: typeof next.after === 'string' ? next.after : '',
    }
  }

  /**
   * #46: identity во все живые виджеты + память для грядущих mount.
   * Публично — `window.Basjoo.identify` без экспорта списка инстансов.
   */
  static applyIdentity(identity: VisitorIdentity | null | undefined): void {
    // Контейнер снят с страницы — не live surface:
    // identity в detached-дерево бессмысленна и,
    // хуже, мешает запомнить значение для следующего виджета —
    // сначала чистим мёртвые инстансы.
    BasjooWidget.instances = BasjooWidget.instances.filter(
      (widget) => widget.container?.isConnected ?? false,
    )
    // Запоминать нужно только вызов без живого виджета — смонтированный
    // получает identity напрямую, stale не replay в
    // следующий виджет на этой же странице.
    if (BasjooWidget.instances.length === 0) {
      BasjooWidget.pendingIdentity = identity ?? null
    }
    for (const widget of BasjooWidget.instances.slice()) {
      widget.identify(identity ?? null)
    }
  }

  /**
   * #46: adopt подписанной identity с сервера хоста.
   *
   * После логина хост знает email и `identity_secret`, шлёт `{ email, hash }`,
   * `hash = hmac_sha256(secret, email)` в hex. Виджет хранит `email:hash` —
   * тот же email на втором устройстве = тот же visitor.
   *
   * Защита: битые поля — warning, не запрос (иначе 403). `null` — logout.
   */
  identify(identity: VisitorIdentity | null | undefined): void {
    if (identity === null || identity === undefined) {
      this.identitySigned = false;
      const anonymous = this.generateVisitorId();
      this.visitorId = anonymous;
      this.clearSessionForIdentityChange();
      this.applyBusinessHoursState();
      this.renderModeNotice();
      return;
    }

    const email = typeof identity.email === 'string' ? identity.email.trim().toLowerCase() : '';
    const hash = typeof identity.hash === 'string' ? identity.hash.trim().toLowerCase() : '';
    if (!email || !hash) {
      console.warn('[Basjoo Widget] identify() needs both `email` and `hash`; ignoring.', identity);
      return;
    }

    const signed = `${email}:${hash}`;
    if (signed === this.visitorId) {
      return;
    }

    this.visitorId = signed;
    this.identitySigned = true;
    // Пишем в storage: тот же visitor до следующего `identify()`
    // с (возможно другим) вошедшим пользователем.
    this.storage.setItem(this.VISITOR_STORAGE_KEY, signed);
    // Другой человек в браузере — session id прошлого visitor'а не reuse.
    // Кэшированный session id нельзя переиспользовать.
    this.clearSessionForIdentityChange();

    // Композер, закрытый из‑за identity, можно открыть.
    this.applyBusinessHoursState();
    this.renderModeNotice();

    if (this.chatWindow) {
      void this.resumeIdentitySession();
    }
  }

  /** Сбросить кэш сессии при смене identity под виджетом. */
  private clearSessionForIdentityChange(): void {
    this.attachmentEpoch += 1;
    this.abortAttachmentUploads();
    this.sessionId = null;
    this.lastMessageId = 0;
    this.storage.removeItem(this.STORAGE_KEY);
    this.stopPolling();
  }

  /**
   * #46: спросить у сервера сессию для этой identity.
   *
   * «Тот же email, второе устройство»: `localStorage` локален, id нет —
   * сервер отвечает в scope агента и identity.
   */
  private async resumeIdentitySession(): Promise<boolean> {
    if (!this.identitySigned || !this.visitorId) {
      return false;
    }

    try {
      const url = new URL(`${this.config.apiBase}/api/v1/chat/session:current`);
      url.searchParams.set('agent_id', this.config.agentId);
      url.searchParams.set('visitor_id', this.visitorId);
      const response = await fetch(url.toString());
      if (!response.ok) {
        return false;
      }

      const payload = (await response.json()) as { session_id?: string | null };
      if (!payload.session_id) {
        return false;
      }

      this.sessionId = payload.session_id;
      this.storage.setItem(this.STORAGE_KEY, payload.session_id);
      await this.loadHistory();
      return true;
    } catch (error) {
      console.warn('[Basjoo Widget] Could not resume the signed-in visitor history.', error);
      return false;
    }
  }

  private generateVisitorId(): string {
    const visitorId = `visitor_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 11)}`;
    this.storage.setItem(this.VISITOR_STORAGE_KEY, visitorId);
    return visitorId;
  }

  /**
   * #40/#46: agent id с сервера (embed без id). Ключи session/open от agent id —
   * пересобираем, не оставляем пустой configured id.
   */
  private applyAgentId(agentId: string): void {
    if (!agentId || agentId === this.config.agentId) {
      return;
    }
    this.config.agentId = agentId;
    this.STORAGE_KEY = `basjoo_session_${agentId}`;
    this.openStateStorageKey = `${OPEN_STATE_KEY_PREFIX}${agentId}`;
    // Перечитать session под исправленным ключом — конструктор видел empty-id.
    // ключ.
    this.sessionId = this.storage.getItem(this.STORAGE_KEY);
  }

  private detectApiBase(configuredApiBase?: string): string {
    if (configuredApiBase) {
      try {
        const url = new URL(configuredApiBase, window.location.href)
        if ((url.protocol === 'http:' || url.protocol === 'https:') && url.port === '3000') {
          const directBase = `${url.protocol}//${url.hostname}:8000`
          console.info('[Basjoo Widget] Rewriting configured dev apiBase to direct backend:', directBase)
          return directBase
        }
        return url.toString().replace(/\/$/, '')
      } catch {
        return configuredApiBase;
      }
    }

    const currentScript = document.currentScript;
    if (currentScript instanceof HTMLScriptElement && currentScript.src) {
      try {
        const scriptUrl = new URL(currentScript.src, window.location.href);
        console.info('[Basjoo Widget] Detected API base from current script:', scriptUrl.origin);
        return scriptUrl.origin;
      } catch {
        // Игнорируем и продолжаем fallback.
      }
    }

    const scripts = document.querySelectorAll('script[src]');
    for (const script of scripts) {
      const src = script.getAttribute('src') || '';
      if (!src.includes('sdk.js') && !src.includes('basjoo')) {
        continue;
      }

      try {
        const scriptUrl = new URL(src, window.location.href);
        console.info('[Basjoo Widget] Detected API base from script src:', scriptUrl.origin);
        return scriptUrl.origin;
      } catch {
        // Битый URL скрипта — игнор, сканируем дальше.
      }
    }

    const port = window.location.port;
    if (port === '3000' || port === '5173') {
      const devBase = `${window.location.protocol}//${window.location.hostname}:8000`;
      console.info('[Basjoo Widget] Development mode detected, using:', devBase);
      return devBase;
    }

    if (window.location.protocol === 'file:') {
      console.error('[Basjoo Widget] Cannot determine API base from a local file. Please set apiBase explicitly.');
      return '';
    }

    console.warn('[Basjoo Widget] Falling back to window.location.origin. Set apiBase explicitly if the API is hosted elsewhere.');
    return window.location.origin;
  }

  private getEffectiveTheme(): 'light' | 'dark' {
    if (this.config.theme === 'light' || this.config.theme === 'dark') {
      return this.config.theme;
    }
    if (typeof window !== 'undefined' && window.matchMedia) {
      return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }
    return 'light';
  }

  private async loadPublicConfig() {
    if (!this.config.apiBase) {
      console.warn('[Basjoo Widget] Skipping public config fetch because apiBase could not be determined.');
      return;
    }

    try {
      const publicConfigUrl = new URL(`${this.config.apiBase}/api/v1/config:public`)
      if (this.config.agentId) {
        publicConfigUrl.searchParams.set('agent_id', this.config.agentId)
      }
      const response = await fetch(publicConfigUrl.toString())
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}: ${response.statusText}`)
      }

      const data = await response.json() as PublicWidgetConfig
      if (!this.config.agentId && data.default_agent_id) {
        // Сервер дал agent id. Ключ строили из пустого id в конструкторе —
        // пересчитать, иначе session под `basjoo_session_` и коллизия
        // второго default-id виджета на странице.
        // Fallback — accent консоли, одно место (контракт C1).
        this.applyAgentId(data.default_agent_id)
      }
      // Не второй «ручной» brand-цвет.
      // #43: сервер решает `online` на каждом запросе; без business hours —
      this.config.themeColor = this.config.themeColor || data.widget_color || DEFAULT_ACCENT
      if (!this.hasTitleOverride) {
        this.config.title = data.widget_title || 'AI Assistant'
      }
      if (!this.hasWelcomeMessageOverride) {
        this.config.welcomeMessage = data.welcome_message || this.getText('greetingBubble')
      }
      // `true`, как сейчас.
      // #46: signing agent принимает только `email:hash`. Помним,
      this.isOnline = data.online !== false
      this.awayMessage = (data.away_message || '').trim()
      // чтобы композер сказал, почему send ждёт `identify()`,
      // а не 403 после факта.
      // #73: политика prechat и disclosure. Неизвестный / нет `prechat_mode` —
      this.identityRequired = data.identity_required === true
      // `off`; пустой `ai_disclosure` не рисуем.
      /**
   * #40: allowlist доменов оператора — одна читаемая фраза.
   *
   * Раньше disallowed origin был голым 403. Виджет пишет, что отклонено
   * и что разрешено — проще отладка установки.
   */
      /** #40: `true`, если у устройства точный указатель (мышь/тачпад). */
      const prechatMode = typeof data.prechat_mode === 'string' ? data.prechat_mode : ''
      this.prechatMode =
        prechatMode === 'optional' || prechatMode === 'required' ? prechatMode : 'off'
      this.aiDisclosure = typeof data.ai_disclosure === 'string' ? data.ai_disclosure.trim() : ''
      this.effectiveTheme = this.getEffectiveTheme()
    } catch (error) {
      console.warn('[Basjoo Widget] Failed to load public config, using defaults.', error)
      if (error instanceof TypeError) {
        console.warn('[Basjoo Widget] Public config request may be blocked by CORS, network issues, or an incorrect apiBase:', this.config.apiBase)
      }
    }
  }

  /**
   * #40: асимметрия reopen.
   *
   * Open state только на fine pointer: fullscreen на телефоне вреден —
   * touch стартует закрытым.
   */
  private isOriginAllowed(): boolean {
    const allowed = (this.embed?.allowed_domains || []).filter(
      (origin): origin is string => typeof origin === 'string' && origin.length > 0,
    )
    if (allowed.length === 0) {
      return true
    }

    const origin = currentOrigin()
    if (allowed.includes(origin)) {
      return true
    }

    console.error(
      `Basjoo: origin ${origin || '(unknown)'} is not allowed for this agent (allowed: ${allowed.join(', ')})`,
    )
    return false
  }

  // #40: install gates ДО создания чего‑либо — ни DOM, ни
  private hasFinePointer(): boolean {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return false
    }
    return window.matchMedia(FINE_POINTER_QUERY).matches
  }

  // запроса, ни bubble. Исключённый path / visitor вне rollout —
  private restoreOpenState(): void {
    if (!this.hasFinePointer()) {
      return
    }
    if (this.storage.getItem(this.openStateStorageKey) === 'open') {
      this.open(true)
    }
  }

  /** Инициализация виджета. */
  async init() {
    if (!document.body) {
      console.warn('[Basjoo Widget] document.body is not available yet. Call init() after DOMContentLoaded or place the embed code near the end of <body>.')
      return
    }

    if (document.getElementById('basjoo-widget-container')) {
      console.warn('[Basjoo Widget] Initialization skipped because #basjoo-widget-container already exists. Avoid loading or initializing the widget twice on the same page.')
      return
    }

    // невидимы, а не просто closed.
    // #40: `iframe` — голый frame, без bubble и своего chat DOM.
    // #40: `inline` в контейнер оператора, БЕЗ floating button;
    if (isPathExcluded(window.location.pathname, this.embed?.excluded_paths)) {
      return
    }
    if (!this.isOriginAllowed()) {
      return
    }

    const percentage = this.embed?.traffic_percentage
    if (typeof percentage === 'number' && !rolloutDecision(this.config.agentId, percentage, this.storage)) {
      return
    }

    await this.loadPublicConfig()

    // Оригинальный title нужен, чтобы мигание могло его вернуть.
    this.originalTitle = document.title;

    this.createStyles();

    // `bubble` (default) — как сейчас.
    if (this.displayMode === 'iframe') {
      this.mountIframe()
      return
    }

    // Inline без launcher — сразу open, без мигания.
    // #43: `online` на сервере. Виджет читает `config:public` один раз;
    if (this.displayMode === 'inline') {
      if (!this.mountInline()) {
        return
      }
    } else {
      this.createContainer()
      this.createButton()
    }

    this.createChatWindow()

    if (this.displayMode === 'inline') {
      // вкладка через closing time иначе вечно open — раз в минуту
      this.open(true)
    } else {
      this.showGreetingBubble()

      // Сразу мигаем title вкладки — привлечь открыть чат.
      this.startTitleBlink()
    }

    // перечитываем флаг: бэкенду не нужен scheduler и кэш
    // в синхронизации (см. отчёт).
    // #46: подписанный visitor без cached session — второе устройство
    // или чистый storage. Спросить тред до greeting,
    // чтобы транскрипт не рос под уже прочитанным welcome.
    this.startOnlineWatcher();

    if (this.sessionId) {
      void this.loadHistory();
      return;
    }
    // #40: карточки входа вместо welcome, если настроены;
    // пустой список — поведение по умолчанию.
    /**
   * #40: смонтировать окно чата в контейнер оператора.
   *
   * `false`, если селектор ни во что не попал — ничего не создаём.
   */
    /** #40: `iframe` — голый frame на demo-surface виджета. */
    if (this.identitySigned && (await this.resumeIdentitySession())) {
      this.restoreOpenState();
      return;
    }

    /** Невалидный CSS-селектор — warning, не throw. */
    /**
   * #40: экран входа по карточкам.
   *
   * `true`, если карточки есть — иначе fallback на welcome. Не чаще раза на виджет.
   */
    if (!this.renderCards() && this.config.welcomeMessage) {
      this.addMessage({
        role: 'assistant',
        content: this.config.welcomeMessage,
        timestamp: new Date(),
      });
    }

    this.renderStarters()
    this.restoreOpenState()
  }

  // `chat`, `kb_search`, `form` сводятся к «засеять композер текстом»:
  private mountInline(): boolean {
    const selector = this.embed?.inline_container || DEFAULT_INLINE_CONTAINER
    const target = this.resolveMountTarget(selector)
    if (!target) {
      console.warn(
        `[Basjoo Widget] Inline mode found no container matching "${selector}". Add an element with that selector, or change the install setting.`,
      )
      return false
    }

    this.mountTarget = target
    const host = document.createElement('div')
    host.className = 'basjoo-inline-host'
    target.appendChild(host)
    this.container = host
    return true
  }

  // оператор пишет opener, бот отвечает.
  private mountIframe(): void {
    const selector = this.embed?.inline_container || DEFAULT_INLINE_CONTAINER
    const target = this.resolveMountTarget(selector)
    if (!target) {
      console.warn(
        `[Basjoo Widget] iframe mode found no container matching "${selector}". Add an element with that selector, or change the install setting.`,
      )
      return
    }

    this.mountTarget = target
    const host = document.createElement('div')
    host.className = 'basjoo-inline-host'

    const frame = document.createElement('iframe')
    frame.className = 'basjoo-inline-frame'
    frame.title = this.config.title
    const src = new URL('/widget-demo', `${this.config.apiBase}/`)
    src.searchParams.set('agent_id', this.config.agentId)
    frame.src = src.toString()

    host.appendChild(frame)
    target.appendChild(host)
    this.container = host
    this.iframeElement = frame
  }

  /** #40: стартеры над композером, фильтр по path. */
  private resolveMountTarget(selector: string): HTMLElement | null {
    try {
      return document.querySelector<HTMLElement>(selector)
    } catch {
      console.warn(`[Basjoo Widget] Ignoring an invalid container selector: ${selector}`)
      return null
    }
  }

  // #46: протухшая identity ≠ протухшая session — сброс id
  private renderCards(): boolean {
    const cards = (this.embed?.cards || []).filter(
      (card): card is WidgetCard => Boolean(card) && typeof card === 'object',
    )
    if (cards.length === 0 || this.cardsRendered) {
      return false
    }

    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null
    if (!messagesContainer) {
      return false
    }

    this.cardsRendered = true
    const list = document.createElement('div')
    list.className = 'basjoo-cards'

    for (const card of cards) {
      const item = document.createElement('div')
      item.className = 'basjoo-card'

      const logo = safeExternalUrl(card.logo)
      if (logo) {
        const logoImage = document.createElement('img')
        logoImage.className = 'basjoo-card-logo'
        logoImage.src = logo
        logoImage.alt = ''
        item.appendChild(logoImage)
      }

      const heading = typeof card.heading === 'string' ? card.heading.trim() : ''
      if (heading) {
        const headingNode = document.createElement('div')
        headingNode.className = 'basjoo-card-heading'
        headingNode.textContent = heading
        item.appendChild(headingNode)
      }

      const text = typeof card.text === 'string' ? card.text.trim() : ''
      if (text) {
        const textNode = document.createElement('div')
        textNode.className = 'basjoo-card-text'
        textNode.textContent = text
        item.appendChild(textNode)
      }

      // тихо выбросит тред вместо «войдите снова», send всё равно 403.
      // Только 404 — session реально отсутствует (чужой id).
      const seed = card.chat ?? card.kb_search ?? card.form
      const seedText = typeof seed === 'string' ? seed.trim() : ''
      if (seedText) {
        const button = document.createElement('button')
        button.type = 'button'
        button.className = 'basjoo-card-action'
        button.textContent = heading || seedText
        const listener = () => {
          void this.sendMessage(seedText)
        }
        this._cardActionListeners.push(listener)
        button.addEventListener('click', listener)
        item.appendChild(button)
      }

      list.appendChild(item)
    }

    messagesContainer.appendChild(list)
    messagesContainer.scrollTop = messagesContainer.scrollHeight
    return true
  }

  // 5xx и прочее временно — тред жив на сервере, id держим.
  private renderStarters(): void {
    const starters = (this.embed?.starters || []).filter(
      (starter) => Boolean(starter) && typeof starter.label === 'string' && starter.label.trim().length > 0,
    )
    if (starters.length === 0) {
      return
    }

    const visible = starters.filter((starter) => isStarterVisible(starter, window.location.pathname))
    if (visible.length === 0) {
      return
    }

    const inputArea = this.chatWindow?.querySelector('.basjoo-input-area') as HTMLElement | null
    if (!inputArea) {
      return
    }

    const row = document.createElement('div')
    row.className = 'basjoo-starters'

    for (const starter of visible) {
      const button = document.createElement('button')
      button.type = 'button'
      button.className = 'basjoo-starter'
      button.textContent = starter.label || ''

      let listener: () => void
      if (starter.action === 'link') {
        const href = safeExternalUrl(starter.url ?? starter.value)
        listener = href
          ? () => {
              window.open(href, '_blank', 'noopener')
            }
          : () => {
              console.warn(`[Basjoo Widget] Starter "${starter.label}" has no usable link target.`)
            }
      } else {
        const text = (starter.value ?? starter.label ?? '').trim()
        listener = () => {
          void this.sendMessage(text)
        }
      }

      this._starterClickListeners.push(listener)
      button.addEventListener('click', listener)
      row.appendChild(button)
    }

    inputArea.parentNode?.insertBefore(row, inputArea)
  }

  /** Приветственный bubble у кнопки. */
  private showGreetingBubble() {
    if (!this.button) return;

    const bubble = document.createElement('div');
    bubble.className = 'basjoo-greeting-bubble';
    bubble.textContent = this.getText('greetingBubble');

    // Смещение bubble влево-вверх от кнопки.
    const position = this.config.position;
    bubble.style.position = 'fixed';
    bubble.style.bottom = '100px';
    bubble.style[position] = '24px';
    bubble.style.zIndex = '9999';

    document.body.appendChild(bubble);

    // Автоскрытие через 5 с.
    setTimeout(() => {
      bubble.remove();
    }, 5000);
  }

  private async loadHistory() {
    if (!this.sessionId) return;

    let sessionGone = false;
    try {
      const response = await fetch(
        `${this.config.apiBase}/api/v1/chat/messages?session_id=${encodeURIComponent(this.sessionId)}&visitor_id=${encodeURIComponent(this.visitorId)}`
      );
      if (!response.ok) {
        // #70: голос на *ходе посетителя*, ответ наследует для UI.
        // Достаточно последней user-строки в id-порядке:
        // thumbs судит вопрос прямо над ответом.
        if (await this.reportIdentityRejection(response)) {
          return;
        }
        // #70: в `/chat/messages` пока нет `mode` — scripted в reload
        // не отличить от модели. Читаем если есть, иначе `ai`;
        // отклонение репортим родителю, не угадываем.
        sessionGone = response.status === 404;
      } else {
        const messages = await response.json() as ChatHistoryMessage[];
        if (messages && messages.length > 0) {
          // #73: history ⇒ prechat уже был — не показываем снова
          // поверх загруженного транскрипта.
          // Сеть/parse временно — session может жить, ЗДЕСЬ не дропаем.
          // Только явный 404 сбрасывает ниже.
          let lastUserRating = 0;
          for (const message of messages) {
            this.realTurnCount += 1;
            if (message.role === 'user') {
              lastUserRating = typeof message.rating === 'number' ? message.rating : 0;
              this.addMessage({
                role: 'user',
                content: message.content,
                sources: message.sources,
                timestamp: new Date(),
              });
            } else {
              const humanReply = message.sender_type === 'human';
              /**
   * Разбор цветов оператора в каналы 0–255: hex 3/6, hsl с % —
   * как токены консоли. Иначе `null` и fallback, не битый CSS.
   */
              /** Осветлить (+) или затемнить (−) каждый канал на `amount`. */
              // #71: upload должен завершиться до хода, который ссылается на файл.
              // #43: «Человека» в шапке. Вне business hours скрыто,
              const mode = message.mode === 'human' || message.mode === 'scripted'
                ? message.mode
                : humanReply ? 'human' : 'ai';
              this.addMessage({
                role: 'assistant',
                content: message.content,
                sources: message.sources,
                timestamp: new Date(),
                messageId: mode === 'human' ? null : message.id,
                rating: mode === 'human' ? 0 : lastUserRating,
                answerMode: mode,
              });
            }
            if (message.id > this.lastMessageId) {
              this.lastMessageId = message.id;
            }
          }
          this.startPolling();
          this.updateVisitorMenuState();
          // когда некому отвечать, и пока сессия уже в human mode.
          // снова не показываем поверх загруженного транскрипта.
          this.renderPrechat();
          this.applyBusinessHoursState();
          return;
        }
      }
    } catch {
      // #75: меню посетителя (New chat / End chat).
      // Клик мимо закрывает панель (меню поверх транскрипта = «завис»).
      sessionGone = false;
    }

    if (sessionGone) {
      this.sessionId = null;
      this.storage.removeItem(this.STORAGE_KEY);
    }
    this.renderPrechat();
    this.applyBusinessHoursState();
    if (this.config.welcomeMessage && this.messages.length === 0) {
      this.addMessage({
        role: 'assistant',
        content: this.config.welcomeMessage,
        timestamp: new Date(),
      });
    }
  }

  /** Старт мигания document.title. */
  private startTitleBlink() {
    if (this.titleBlinkInterval) return;

    this.hasUnread = true;
    this.updateUnreadBadge();
    let showOriginal = true;

    this.titleBlinkInterval = window.setInterval(() => {
      document.title = showOriginal ? this.originalTitle : '❗ ' + this.getText('newMessage');
      showOriginal = !showOriginal;
    }, 1000);
  }

  /** Стоп мигания title и восстановление originalTitle. */
  private stopTitleBlink() {
    if (this.titleBlinkInterval) {
      clearInterval(this.titleBlinkInterval);
      this.titleBlinkInterval = null;
    }
    document.title = this.originalTitle;
    this.hasUnread = false;
    this.updateUnreadBadge();
  }

  private createStyles() {
    const style = document.createElement('style');
    style.id = 'basjoo-widget-styles';
    const theme = resolveTheme(this.effectiveTheme === 'dark');

    style.textContent = `
      #basjoo-widget-container, #basjoo-widget-container * {
        box-sizing: border-box;
        font-family: ${theme.fontText};
      }

      #basjoo-widget-button {
        position: fixed;
        bottom: ${theme.space6};
        ${this.config.position === 'left' ? 'left' : 'right'}: ${theme.space6};
        width: 60px;
        height: 60px;
        border-radius: ${theme.radiusFull};
        background-color: ${this.config.themeColor};
        cursor: pointer;
        box-shadow: ${theme.shadow2};
        display: flex;
        align-items: center;
        justify-content: center;
        transition: transform 0.2s, box-shadow 0.2s;
        z-index: 9999;
      }

      #basjoo-widget-button:hover {
        transform: scale(1.05);
        box-shadow: ${theme.shadow3};
      }

      #basjoo-widget-button svg {
        width: 30px;
        height: 30px;
        fill: ${theme.accentContrast};
      }

      .basjoo-unread-badge {
        position: absolute;
        top: -4px;
        right: -4px;
        min-width: 20px;
        height: 20px;
        padding: 0 6px;
        border-radius: ${theme.radiusMd};
        background: ${theme.error};
        color: ${theme.textInverse};
        font-size: 11px;
        font-weight: 600;
        display: flex;
        align-items: center;
        justify-content: center;
        border: 2px solid ${theme.surface};
      }

      .basjoo-greeting-bubble {
        background: ${theme.surfaceRaised};
        color: ${theme.textPrimary};
        padding: 10px 14px;
        border-radius: ${theme.radiusMd};
        box-shadow: ${theme.shadow2};
        font-family: ${theme.fontDisplay};
        font-size: 13px;
        line-height: ${theme.leadingSnug};
        animation: basjoo-bubble-fadein 0.3s ease-out;
        max-width: 200px;
      }

      .basjoo-greeting-bubble::after {
        content: '';
        position: absolute;
        bottom: -6px;
        ${this.config.position === 'left' ? 'left' : 'right'}: 30px;
        width: 12px;
        height: 12px;
        background: ${theme.surfaceRaised};
        transform: rotate(45deg);
        border-bottom: 1px solid ${theme.border};
        border-right: 1px solid ${theme.border};
      }

      @keyframes basjoo-bubble-fadein {
        from {
          opacity: 0;
          transform: translateY(10px);
        }
        to {
          opacity: 1;
          transform: translateY(0);
        }
      }

      #basjoo-chat-window {
        position: fixed;
        bottom: 96px;
        ${this.config.position === 'left' ? 'left' : 'right'}: ${theme.space6};
        width: 380px;
        height: 600px;
        max-height: calc(100vh - 120px);
        background: ${theme.surface};
        border-radius: ${theme.radiusLg};
        box-shadow: ${theme.shadow3};
        display: flex;
        flex-direction: column;
        overflow: hidden;
        transform: scale(0);
        transform-origin: ${this.config.position === 'left' ? 'bottom left' : 'bottom right'};
        transition: transform 0.3s ease;
        z-index: 9998;
      }

      #basjoo-chat-window.open {
        transform: scale(1);
      }

      #basjoo-chat-window.closing {
        transform: scale(0);
      }

      .basjoo-header {
        background: linear-gradient(135deg, ${this.config.themeColor} 0%, ${this.adjustColor(this.config.themeColor, -20)} 100%);
        color: ${theme.accentContrast};
        padding: ${theme.space5} ${theme.space6};
        display: flex;
        align-items: center;
        justify-content: space-between;
        flex-shrink: 0;
      }

      /* Осознанно в scope контейнера: общее правило
         #basjoo-widget-container * (1,0,0) перебьёт .basjoo-header-title (0,1,0)
         и тихо сбросит display face. Дочернее правило дублирует только type:
         иначе * в blanket победит внутри span заголовка. */
      #basjoo-widget-container .basjoo-header-title {
        display: flex;
        align-items: center;
        gap: ${theme.space3};
        font-family: ${theme.fontDisplay};
        font-size: 18px;
        font-weight: 600;
      }

      #basjoo-widget-container .basjoo-header-title span {
        font-family: ${theme.fontDisplay};
        font-size: 18px;
        font-weight: 600;
      }

      .basjoo-header-logo {
        width: 32px;
        height: 32px;
        object-fit: contain;
        border-radius: ${theme.radiusSm};
        background: ${this.hexToRgba(theme.accentContrast, 0.18)};
        padding: ${theme.space1};
        flex-shrink: 0;
      }

      .basjoo-close {
        width: 32px;
        height: 32px;
        border: none;
        background: ${this.hexToRgba(theme.accentContrast, 0.15)};
        border-radius: ${theme.radiusSm};
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        transition: background 0.2s;
        color: ${theme.accentContrast};
      }

      .basjoo-close:hover {
        background: ${this.hexToRgba(theme.accentContrast, 0.28)};
      }

      .basjoo-header-actions {
        display: flex;
        align-items: center;
        gap: 8px;
        flex-shrink: 0;
      }

      /* #43: «Позвать человека» — подпись, не голая иконка. */
      .basjoo-human {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        min-height: 32px;
        padding: 0 12px;
        border: 1px solid ${this.hexToRgba(theme.accentContrast, 0.35)};
        background: ${this.hexToRgba(theme.accentContrast, 0.15)};
        border-radius: 16px;
        cursor: pointer;
        color: ${theme.accentContrast};
        font-size: 13px;
        font-weight: 500;
        transition: background 0.2s;
      }

      .basjoo-human:hover {
        background: ${this.hexToRgba(theme.accentContrast, 0.28)};
      }

      .basjoo-human[hidden] {
        display: none;
      }

      .basjoo-human svg {
        flex-shrink: 0;
      }

      /* #75: меню (New/End chat) рядом с handoff; панель в wrapper — не уезжает
         из шапки на узком телефоне. */
      .basjoo-menu-wrap {
        position: relative;
        display: flex;
        align-items: center;
      }

      .basjoo-menu-toggle {
        width: 32px;
        height: 32px;
        padding: 0;
        border: none;
        background: ${this.hexToRgba(theme.accentContrast, 0.15)};
        border-radius: ${theme.radiusSm};
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        color: ${theme.accentContrast};
        transition: background 0.2s;
      }

      .basjoo-menu-toggle:hover {
        background: ${this.hexToRgba(theme.accentContrast, 0.28)};
      }

      .basjoo-menu {
        position: absolute;
        top: 38px;
        right: 0;
        min-width: 168px;
        padding: ${theme.space1};
        background: ${theme.surfaceRaised};
        border: 1px solid ${theme.border};
        border-radius: ${theme.radiusMd};
        box-shadow: ${theme.shadow2};
        display: flex;
        flex-direction: column;
        gap: 2px;
        z-index: 1;
      }

      .basjoo-menu[hidden] {
        display: none;
      }

      .basjoo-menu-item {
        min-height: 32px;
        padding: 0 ${theme.space3};
        border: none;
        background: transparent;
        color: ${theme.textPrimary};
        border-radius: ${theme.radiusSm};
        font-size: 13px;
        text-align: left;
        cursor: pointer;
      }

      .basjoo-menu-item:hover:not(:disabled) {
        background: ${theme.surfaceSunken};
      }

      .basjoo-menu-item:disabled {
        color: ${theme.textMuted};
        opacity: 0.6;
        cursor: not-allowed;
      }

      /* #43: notice bar human-mode над транскриптом. */
      .basjoo-notice {
        display: flex;
        align-items: center;
        gap: 12px;
        flex-wrap: wrap;
        padding: 10px 16px;
        background: ${theme.surfaceSunken};
        border-bottom: 1px solid ${theme.border};
        color: ${theme.textPrimary};
        font-size: 13px;
        line-height: 1.4;
        flex-shrink: 0;
      }

      .basjoo-notice[hidden] {
        display: none;
      }

      .basjoo-notice-text {
        flex: 1;
        min-width: 0;
      }

      /* #73: AI-disclosure оператора в той же полосе, что handoff — один слот notice. */
      .basjoo-disclosure {
        flex: 1;
        min-width: 0;
      }

      .basjoo-continue-ai {
        min-height: 32px;
        padding: 0 14px;
        border: 1px solid ${this.config.themeColor};
        background: transparent;
        color: ${this.adjustColor(this.config.themeColor, -30)};
        border-radius: 16px;
        cursor: pointer;
        font-size: 13px;
        font-weight: 600;
        white-space: nowrap;
      }

      .basjoo-continue-ai:hover {
        background: ${this.hexToRgba(this.config.themeColor, 0.12)};
      }

      /* #60: notice scripted — короткая приглушённая строка, без заливки. */
      .basjoo-scripted {
        margin: -8px 0 0 0;
        padding: 0 4px;
        color: ${theme.textMuted};
        font-size: 12px;
        line-height: 1.5;
      }

      /* #40: inline/iframe в контейнере хоста — статичный блок, не floating panel. */
      .basjoo-inline-host {
        display: block;
        width: 100%;
      }

      .basjoo-inline-host #basjoo-chat-window {
        position: static;
        width: 100%;
        height: 520px;
        max-height: none;
        transform: none;
        transform-origin: center;
      }

      .basjoo-inline-host #basjoo-chat-window.closing {
        transform: none;
      }

      .basjoo-inline-frame {
        display: block;
        width: 100%;
        height: 520px;
        border: 0;
        border-radius: 20px;
      }

      /* #40: экран входа по карточкам. */
      .basjoo-cards {
        display: flex;
        flex-direction: column;
        gap: 8px;
        padding: 4px 0;
      }

      .basjoo-card {
        padding: 12px 14px;
        border: 1px solid ${theme.border};
        border-radius: 12px;
        background: ${theme.surfaceSunken};
      }

      .basjoo-card-logo {
        width: 28px;
        height: 28px;
        margin-bottom: 8px;
        border-radius: 6px;
        object-fit: contain;
      }

      .basjoo-card-heading {
        color: ${theme.textPrimary};
        font-size: 14px;
        font-weight: 600;
        line-height: 1.4;
      }

      .basjoo-card-text {
        margin-top: 4px;
        color: ${theme.textMuted};
        font-size: 13px;
        line-height: 1.5;
      }

      .basjoo-card-action {
        margin-top: 8px;
        padding: 6px 12px;
        border: 1px solid ${theme.border};
        border-radius: 999px;
        background: transparent;
        color: ${theme.textPrimary};
        font-size: 13px;
        font-weight: 600;
        cursor: pointer;
      }

      .basjoo-card-action:hover {
        background: ${this.hexToRgba(this.config.themeColor, 0.12)};
      }

      /* #40: стартеры между транскриптом и композером. */
      .basjoo-starters {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        padding: 8px 16px;
        border-top: 1px solid ${theme.border};
        flex-shrink: 0;
      }

      .basjoo-starter {
        padding: 6px 12px;
        border: 1px solid ${theme.border};
        border-radius: 999px;
        background: ${theme.surfaceRaised};
        color: ${theme.textPrimary};
        font-size: 13px;
        cursor: pointer;
      }

      .basjoo-starter:hover {
        border-color: ${this.config.themeColor};
      }

      /* #43: вне часов композер заменяется этим блоком. */
      .basjoo-away {
        padding: 16px 20px 24px 20px;
        border-top: 1px solid ${theme.border};
        background: ${theme.surfaceRaised};
        color: ${theme.textMuted};
        font-size: 13px;
        line-height: 1.5;
        flex-shrink: 0;
      }

      .basjoo-input-area[hidden] {
        display: none;
      }

      /* #71: чипы вложений между транскриптом и композером — тот же слот, что стартеры. */
      .basjoo-attachments {
        display: flex;
        flex-wrap: wrap;
        gap: ${theme.space2};
        padding: ${theme.space3} ${theme.space5} 0 ${theme.space5};
        border-top: 1px solid ${theme.border};
        background: ${theme.surface};
        flex-shrink: 0;
      }

      .basjoo-attachments[hidden] {
        display: none;
      }

      .basjoo-attachment {
        display: inline-flex;
        align-items: center;
        gap: ${theme.space2};
        max-width: 100%;
        padding: ${theme.space1} ${theme.space2};
        border: 1px solid ${theme.border};
        border-radius: ${theme.radiusMd};
        background: ${theme.surfaceRaised};
        color: ${theme.textSecondary};
        font-size: 12px;
      }

      .basjoo-attachment-name {
        max-width: 180px;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }

      .basjoo-attachment-thumb {
        width: 28px;
        height: 28px;
        border-radius: ${theme.radiusSm};
        object-fit: cover;
      }

      .basjoo-attachment-remove {
        padding: 0 ${theme.space1};
        border: none;
        background: transparent;
        color: ${theme.textMuted};
        font-size: 14px;
        line-height: 1;
        cursor: pointer;
      }

      .basjoo-attachment-remove:hover {
        color: ${theme.error};
      }

      .basjoo-attach {
        width: 48px;
        height: 48px;
        border: 1px solid ${theme.border};
        border-radius: ${theme.radiusFull};
        background: ${theme.surfaceRaised};
        color: ${theme.textSecondary};
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        flex-shrink: 0;
      }

      .basjoo-attach:hover:not(:disabled) {
        border-color: ${this.config.themeColor};
      }

      .basjoo-attach:disabled {
        opacity: 0.5;
        cursor: not-allowed;
      }

      .basjoo-attach svg {
        width: 20px;
        height: 20px;
        stroke: currentColor;
      }

      .basjoo-file-input {
        display: none;
      }

      /* #73: prechat. `required` заменяет композер до submit; `optional` сверху + skip.
         Значения — оверлей: уходят в первом ходе как prechat, не строки транскрипта. */
      .basjoo-prechat {
        display: flex;
        flex-direction: column;
        gap: ${theme.space2};
        padding: ${theme.space4} ${theme.space5} ${theme.space5} ${theme.space5};
        border-top: 1px solid ${theme.border};
        background: ${theme.surfaceRaised};
        flex-shrink: 0;
      }

      .basjoo-prechat[hidden] {
        display: none;
      }

      .basjoo-prechat-title {
        color: ${theme.textPrimary};
        font-family: ${theme.fontDisplay};
        font-size: 14px;
        font-weight: 600;
      }

      .basjoo-prechat-label {
        color: ${theme.textMuted};
        font-size: 12px;
      }

      .basjoo-prechat-input {
        height: 40px;
        padding: 0 ${theme.space3};
        border: 1px solid ${theme.border};
        border-radius: ${theme.radiusMd};
        background: ${theme.surface};
        color: ${theme.textPrimary};
        font-size: 14px;
        outline: none;
      }

      .basjoo-prechat-input:focus {
        border-color: ${this.config.themeColor};
      }

      .basjoo-prechat-error {
        color: ${theme.error};
        font-size: 12px;
      }

      .basjoo-prechat-actions {
        display: flex;
        align-items: center;
        gap: ${theme.space2};
        margin-top: ${theme.space1};
      }

      .basjoo-prechat-submit {
        min-height: 32px;
        padding: 0 ${theme.space4};
        border: none;
        border-radius: ${theme.radiusFull};
        background: ${this.config.themeColor};
        color: ${theme.accentContrast};
        font-size: 13px;
        font-weight: 600;
        cursor: pointer;
      }

      .basjoo-prechat-skip {
        min-height: 32px;
        padding: 0 ${theme.space3};
        border: 1px solid ${theme.border};
        border-radius: ${theme.radiusFull};
        background: transparent;
        color: ${theme.textSecondary};
        font-size: 13px;
        cursor: pointer;
      }

      /* #70: ряд 👍/👎 под ответом ИИ. */
      .basjoo-feedback {
        display: flex;
        align-items: center;
        gap: ${theme.space1};
        margin-top: ${theme.space1};
      }

      .basjoo-thumb {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 28px;
        height: 28px;
        padding: 0;
        border: 1px solid transparent;
        border-radius: ${theme.radiusFull};
        background: transparent;
        color: ${theme.textMuted};
        cursor: pointer;
        transition: color 0.2s, background 0.2s;
      }

      .basjoo-thumb:hover {
        color: ${theme.textPrimary};
        background: ${theme.surfaceSunken};
      }

      .basjoo-thumb[aria-pressed='true'] {
        color: ${theme.accentContrast};
        background: ${this.config.themeColor};
        border-color: ${this.config.themeColor};
      }

      .basjoo-messages {
        flex: 1;
        overflow-y: auto;
        padding: ${theme.space5};
        display: flex;
        flex-direction: column;
        gap: ${theme.space4};
        background: ${theme.surfaceSunken};
      }

      #basjoo-widget-container .basjoo-message {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        max-width: 85%;
        min-width: 0;
        width: fit-content;
        animation: basjoo-message-fadein 0.3s ease-out;
      }

      #basjoo-widget-container .basjoo-message-user {
        align-self: flex-end;
        align-items: flex-end;
      }

      #basjoo-widget-container .basjoo-message-assistant {
        align-self: flex-start;
        align-items: flex-start;
      }

      #basjoo-widget-container .basjoo-message-content {
        display: block;
        align-self: flex-start;
        width: fit-content;
        max-width: 100%;
        min-width: 0;
        padding: ${theme.space3} ${theme.space4};
        border-radius: ${theme.radiusLg};
        font-size: 14px;
        line-height: ${theme.leadingNormal};
        white-space: pre-wrap;
        word-break: break-word;
        overflow-wrap: anywhere;
      }

      #basjoo-widget-container .basjoo-message-user .basjoo-message-content {
        align-self: flex-end;
      }

      #basjoo-widget-container .basjoo-message-content > * {
        display: block;
        max-width: 100%;
      }

      #basjoo-widget-container .basjoo-message-content p,
      #basjoo-widget-container .basjoo-message-content ul,
      #basjoo-widget-container .basjoo-message-content ol,
      #basjoo-widget-container .basjoo-message-content pre,
      #basjoo-widget-container .basjoo-message-content blockquote {
        margin: 0 0 10px;
      }

      #basjoo-widget-container .basjoo-message-content p:last-child,
      #basjoo-widget-container .basjoo-message-content ul:last-child,
      #basjoo-widget-container .basjoo-message-content ol:last-child,
      #basjoo-widget-container .basjoo-message-content pre:last-child,
      #basjoo-widget-container .basjoo-message-content blockquote:last-child {
        margin-bottom: 0;
      }

      #basjoo-widget-container .basjoo-message-content ul,
      #basjoo-widget-container .basjoo-message-content ol {
        padding-left: 18px;
      }

      #basjoo-widget-container .basjoo-message-content code {
        font-family: SFMono-Regular, Consolas, Liberation Mono, Menlo, monospace;
        font-size: 12px;
        background: ${theme.surfaceSunken};
        padding: 1px ${theme.space1};
        border-radius: ${theme.radiusSm};
      }

      #basjoo-widget-container .basjoo-message-content pre {
        background: ${theme.surfaceSunken};
        color: ${theme.textPrimary};
        padding: 10px ${theme.space3};
        border-radius: ${theme.radiusMd};
        overflow-x: auto;
      }

      #basjoo-widget-container .basjoo-message-content pre code {
        background: transparent;
        padding: 0;
        color: inherit;
      }

      #basjoo-widget-container .basjoo-message-content a {
        color: ${this.adjustColor(this.config.themeColor, -10)};
        text-decoration: underline;
      }

      #basjoo-widget-container .basjoo-message-content blockquote {
        padding-left: ${theme.space3};
        border-left: 3px solid ${theme.border};
        color: ${theme.textMuted};
      }

      #basjoo-widget-container .basjoo-message-user .basjoo-message-content {
        background: ${this.config.themeColor};
        color: ${theme.accentContrast};
        border-bottom-right-radius: ${theme.radiusSm};
      }

      #basjoo-widget-container .basjoo-message-user .basjoo-message-content a {
        color: ${theme.accentContrast};
      }

      #basjoo-widget-container .basjoo-message-user .basjoo-message-content code {
        background: ${this.hexToRgba(theme.accentContrast, 0.2)};
        color: ${theme.accentContrast};
      }

      #basjoo-widget-container .basjoo-message-assistant .basjoo-message-content {
        background: ${theme.surfaceRaised};
        color: ${theme.textPrimary};
        border-bottom-left-radius: ${theme.radiusSm};
      }

      #basjoo-widget-container .basjoo-message-error .basjoo-message-content {
        background: ${theme.errorBg};
        color: ${theme.error};
        border: 1px solid ${theme.error};
      }

      .basjoo-stream-cursor {
        display: inline-block;
        width: 0.5rem;
        height: 1em;
        margin-left: 0.12rem;
        vertical-align: text-bottom;
        background: ${this.config.themeColor};
        animation: basjoo-cursor-blink 1s steps(1) infinite;
      }

      @keyframes basjoo-cursor-blink {
        0%, 50% { opacity: 1; }
        50.01%, 100% { opacity: 0; }
      }

      .basjoo-loading {
        display: flex;
        gap: ${theme.space1};
        padding: ${theme.space3} ${theme.space4} !important;
        align-self: flex-start;
        margin-top: ${theme.space1} !important;
      }

      .basjoo-loading-dot {
        width: 8px;
        height: 8px;
        border-radius: ${theme.radiusFull};
        background: ${theme.textMuted};
        animation: basjoo-bounce 1.4s infinite ease-in-out both;
      }

      .basjoo-loading-dot:nth-child(1) { animation-delay: -0.32s; }
      .basjoo-loading-dot:nth-child(2) { animation-delay: -0.16s; }

      @keyframes basjoo-bounce {
        0%, 80%, 100% { transform: scale(0.6); opacity: 0.4; }
        40% { transform: scale(1); opacity: 1; }
      }

      .basjoo-input-area {
        padding: ${theme.space4} ${theme.space5} ${theme.space6} ${theme.space5} !important;
        border-top: 1px solid ${theme.border};
        display: flex;
        gap: ${theme.space3};
        background: ${theme.surface};
        flex-shrink: 0;
      }

      .basjoo-input {
        flex: 1;
        height: 48px;
        padding: 0 ${theme.space5} !important;
        border: 1px solid ${theme.border};
        border-radius: ${theme.radiusLg};
        font-size: 14px;
        outline: none;
        transition: all 0.2s;
        background: ${theme.surfaceRaised};
        color: ${theme.textPrimary};
        margin-bottom: ${theme.space2} !important;
        margin-left: ${theme.space1} !important;
      }

      .basjoo-input::placeholder {
        color: ${theme.textMuted};
      }

      .basjoo-input:focus {
        border-color: ${this.config.themeColor};
        box-shadow: 0 0 0 3px ${this.hexToRgba(this.config.themeColor, 0.1)};
      }

      .basjoo-send {
        width: 48px;
        height: 48px;
        border: none;
        border-radius: ${theme.radiusFull};
        background: ${this.config.themeColor};
        color: ${theme.accentContrast};
        cursor: pointer;
        display: flex;
        align-items: center;
        justify-content: center;
        transition: all 0.2s;
        flex-shrink: 0;
      }

      .basjoo-send:hover:not(:disabled) {
        transform: scale(1.05);
        box-shadow: 0 4px 12px ${this.hexToRgba(this.config.themeColor, 0.3)};
      }

      .basjoo-send:disabled {
        opacity: 0.5;
        cursor: not-allowed;
      }

      .basjoo-send svg {
        width: 20px;
        height: 20px;
        stroke: currentColor;
      }

      .basjoo-error {
        padding: ${theme.space3} ${theme.space4};
        background: ${theme.errorBg};
        color: ${theme.error};
        font-size: 13px;
        text-align: center;
        border-top: 1px solid ${theme.error};
      }

      #basjoo-widget-container .basjoo-message-time {
        font-size: 11px;
        color: ${theme.textMuted};
        margin-top: ${theme.space1};
        padding: 0 ${theme.space1};
      }

      #basjoo-widget-container .basjoo-message-user .basjoo-message-time {
        text-align: right;
      }

      .basjoo-thinking {
        display: inline-flex;
        align-items: center;
        gap: 6px;
        color: ${theme.textMuted};
        font-size: 12px;
        margin-top: ${theme.space2};
      }

      .basjoo-thinking-spinner {
        width: 12px;
        height: 12px;
        border: 2px solid ${this.hexToRgba(this.config.themeColor, 0.2)};
        border-top-color: ${this.config.themeColor};
        border-radius: ${theme.radiusFull};
        animation: basjoo-spin 0.8s linear infinite;
      }

      @keyframes basjoo-spin {
        to { transform: rotate(360deg); }
      }

      @keyframes basjoo-message-fadein {
        from {
          opacity: 0;
          transform: translateY(10px);
        }
        to {
          opacity: 1;
          transform: translateY(0);
        }
      }

      @media (max-width: 480px) {
        #basjoo-chat-window {
          width: calc(100vw - 32px);
          height: calc(100vh - 120px);
          max-height: 640px;
          bottom: 88px;
          left: ${theme.space4} !important;
          right: ${theme.space4} !important;
        }

        #basjoo-widget-button {
          bottom: ${theme.space4};
          ${this.config.position === 'left' ? 'left' : 'right'}: ${theme.space4};
        }
      }
    `;
    document.head.appendChild(style);
  }

  // открытое меню над лентой — классический «виджет завис».
  private parseColor(value: string): { r: number; g: number; b: number } | null {
    const raw = (value || '').trim();

    const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(raw);
    if (hex) {
      const digits = hex[1];
      const bytes = digits.length === 3
        ? digits.split('').map((digit) => parseInt(digit + digit, 16))
        : [0, 2, 4].map((index) => parseInt(digits.slice(index, index + 2), 16));
      return { r: bytes[0], g: bytes[1], b: bytes[2] };
    }

    const hsl = /^hsla?\(\s*([\d.]+)(?:deg)?[\s,]+([\d.]+)%[\s,]+([\d.]+)%/i.exec(raw);
    if (hsl) {
      const hue = ((Number.parseFloat(hsl[1]) % 360) + 360) % 360;
      const saturation = Number.parseFloat(hsl[2]) / 100;
      const lightness = Number.parseFloat(hsl[3]) / 100;
      const chroma = (1 - Math.abs(2 * lightness - 1)) * saturation;
      const second = chroma * (1 - Math.abs(((hue / 60) % 2) - 1));
      const offset = lightness - chroma / 2;
      let rgb: [number, number, number];
      if (hue < 60) rgb = [chroma, second, 0];
      else if (hue < 120) rgb = [second, chroma, 0];
      else if (hue < 180) rgb = [0, chroma, second];
      else if (hue < 240) rgb = [0, second, chroma];
      else if (hue < 300) rgb = [second, 0, chroma];
      else rgb = [chroma, 0, second];
      return {
        r: Math.round((rgb[0] + offset) * 255),
        g: Math.round((rgb[1] + offset) * 255),
        b: Math.round((rgb[2] + offset) * 255),
      };
    }

    return null;
  }

  // #71: скрепка открывает picker, файлы грузятся сразу.
  private adjustColor(color: string, amount: number): string {
    const parsed = this.parseColor(color);
    if (!parsed) {
      return color;
    }

    const clamp = (channel: number) => Math.max(0, Math.min(255, channel + amount));
    const r = clamp(parsed.r);
    const g = clamp(parsed.g);
    const b = clamp(parsed.b);

    return `#${((r << 16) | (g << 8) | b).toString(16).padStart(6, '0')}`;
  }

  private hexToRgba(color: string, alpha: number): string {
    const parsed = this.parseColor(color) ?? this.parseColor(DEFAULT_ACCENT);
    const { r, g, b } = parsed ?? { r: 0, g: 0, b: 0 };
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  private updateUnreadBadge() {
    if (!this.button) {
      return;
    }

    if (this.hasUnread) {
      if (!this.unreadBadge) {
        const badge = document.createElement('span');
        badge.className = 'basjoo-unread-badge';
        badge.textContent = '1';
        this.button.appendChild(badge);
        this.unreadBadge = badge;
      }
      return;
    }

    this.unreadBadge?.remove();
    this.unreadBadge = null;
  }

  private createContainer() {
    this.container = document.createElement('div');
    this.container.id = 'basjoo-widget-container';
    document.body.appendChild(this.container);
  }

  private createButton() {
    this.button = document.createElement('div');
    this.button.id = 'basjoo-widget-button';
    this.button.innerHTML = `
      <svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">
        <path d="M20 2H4c-1.1 0-2 .9-2 2v18l4-4h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2z"/>
      </svg>
    `;
    this._buttonClickListener = () => this.toggle();
    this.button.addEventListener('click', this._buttonClickListener);
    this.container!.appendChild(this.button);
    this.updateUnreadBadge();
  }

  private createChatWindow() {
    this.chatWindow = document.createElement('div');
    this.chatWindow.id = 'basjoo-chat-window';

    const safeLogoUrl = this.config.logoUrl ? this.sanitizeUrlAttribute(this.config.logoUrl) : '';
    const safeTitle = this.escapeHtml(this.config.title);
    const safePlaceholder = this.escapeHtml(this.getText('inputPlaceholder'));
    const safeHumanLabel = this.escapeHtml(this.getText('talkToHuman'));
    const safeMenuLabel = this.escapeHtml(this.getText('visitorMenu'));
    const safeNewChatLabel = this.escapeHtml(this.getText('newChat'));
    const safeEndChatLabel = this.escapeHtml(this.getText('endChat'));
    const safeAttachLabel = this.escapeHtml(this.getText('attachFile'));

    this.chatWindow.innerHTML = `
      <div class="basjoo-header">
        <div class="basjoo-header-title">
          ${safeLogoUrl ? `<img src="${safeLogoUrl}" class="basjoo-header-logo" alt="">` : ''}
          <span>${safeTitle}</span>
        </div>
        <div class="basjoo-header-actions">
          <button class="basjoo-human" type="button" aria-label="${safeHumanLabel}" title="${safeHumanLabel}">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path>
              <circle cx="8.5" cy="7" r="4"></circle>
              <polyline points="17 11 19 13 23 9"></polyline>
            </svg>
            <span class="basjoo-human-label">${safeHumanLabel}</span>
          </button>
          <div class="basjoo-menu-wrap">
            <button class="basjoo-menu-toggle" type="button" aria-label="${safeMenuLabel}" title="${safeMenuLabel}" aria-haspopup="true" aria-expanded="false">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                <circle cx="12" cy="5" r="2"></circle>
                <circle cx="12" cy="12" r="2"></circle>
                <circle cx="12" cy="19" r="2"></circle>
              </svg>
            </button>
            <div class="basjoo-menu" role="menu" hidden>
              <button class="basjoo-menu-item basjoo-new-chat" type="button" role="menuitem" disabled>${safeNewChatLabel}</button>
              <button class="basjoo-menu-item basjoo-end-chat" type="button" role="menuitem" disabled>${safeEndChatLabel}</button>
            </div>
          </div>
          <button class="basjoo-close" type="button" aria-label="${this.escapeHtml(this.getText('closeWindow'))}">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <line x1="18" y1="6" x2="6" y2="18"></line>
              <line x1="6" y1="6" x2="18" y2="18"></line>
            </svg>
          </button>
        </div>
      </div>
      <div class="basjoo-notice" hidden></div>
      <div class="basjoo-messages"></div>
      <form class="basjoo-prechat" hidden novalidate>
        <div class="basjoo-prechat-title">${this.escapeHtml(this.getText('prechatTitle'))}</div>
        <label class="basjoo-prechat-label" for="basjoo-prechat-name">${this.escapeHtml(this.getText('prechatName'))}</label>
        <input id="basjoo-prechat-name" class="basjoo-prechat-input basjoo-prechat-name-input" type="text" autocomplete="name" maxlength="120">
        <label class="basjoo-prechat-label" for="basjoo-prechat-email">${this.escapeHtml(this.getText('prechatEmail'))}</label>
        <input id="basjoo-prechat-email" class="basjoo-prechat-input basjoo-prechat-email-input" type="email" autocomplete="email" maxlength="255">
        <div class="basjoo-prechat-error" role="alert" hidden></div>
        <div class="basjoo-prechat-actions">
          <button class="basjoo-prechat-submit" type="submit">${this.escapeHtml(this.getText('prechatSubmit'))}</button>
          <button class="basjoo-prechat-skip" type="button" hidden>${this.escapeHtml(this.getText('prechatSkip'))}</button>
        </div>
      </form>
      <div class="basjoo-attachments" hidden></div>
      <div class="basjoo-input-area">
        <input type="text" class="basjoo-input" placeholder="${safePlaceholder}" maxlength="${MAX_MESSAGE_LENGTH}">
        <input type="file" class="basjoo-file-input" multiple hidden accept=".txt,.md,.html,.pdf,.docx,.xlsx,.png,.jpg,.jpeg">
        <button class="basjoo-attach" type="button" aria-label="${safeAttachLabel}" title="${safeAttachLabel}">
          <svg viewBox="0 0 24 24" fill="none" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"></path>
          </svg>
        </button>
        <button class="basjoo-send">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <line x1="22" y1="2" x2="11" y2="13"></line>
            <polygon points="22 2 15 22 11 13 2 9 22 2"></polygon>
          </svg>
        </button>
      </div>
    `;

    const closeBtn = this.chatWindow.querySelector('.basjoo-close') as HTMLElement;
    this._closeBtnClickListener = () => this.close();
    closeBtn.addEventListener('click', this._closeBtnClickListener);

    const input = this.chatWindow.querySelector('.basjoo-input') as HTMLInputElement;
    const sendBtn = this.chatWindow.querySelector('.basjoo-send') as HTMLButtonElement;

    this._sendBtnClickListener = () => {
      if (this.isSending) {
        return;
      }
      // Повторный тот же файл должен снова вызвать `change`.
      if (this.uploadsInFlight > 0) {
        return;
      }
      const message = input.value.trim();
      if (message) {
        if (message.length > MAX_MESSAGE_LENGTH) {
          this.showError(this.getText('messageTooLong'));
          return;
        }
        this.sendMessage(message);
        input.value = '';
      }
    };

    sendBtn.addEventListener('click', this._sendBtnClickListener);
    this._inputKeypressListener = (e: KeyboardEvent) => {
      if (e.key === 'Enter') this._sendBtnClickListener?.();
    };
    input.addEventListener('keypress', this._inputKeypressListener);

    // #73: prechat — настоящая форма, Enter сабмитит.
    /**
   * #43: раз в минуту перечитываем `online` — вкладка через closing time
   * закроется в минуту, не до reload. Трогаем только online/away; заголовок,
   * цвет и welcome не переписываем.
   */
    // human mode.
    this.headerHumanButton = this.chatWindow.querySelector(
      '.basjoo-human'
    ) as HTMLButtonElement | null;
    this._humanBtnClickListener = () => {
      void this.requestHumanHandoff();
    };
    this.headerHumanButton?.addEventListener('click', this._humanBtnClickListener);

    /**
   * #43: вне business hours композер = away (или дефолт), human скрыт.
   *
   * #46: тот же placeholder — «сначала войдите» для signing agent;
   * причины взаимоисключающие, но вид одинаков. Без строки хост без
   * `Basjoo.identify()` получил бы 403 только после send.
   */
    this.headerMenuButton = this.chatWindow.querySelector(
      '.basjoo-menu-toggle'
    ) as HTMLButtonElement | null;
    this.headerMenu = this.chatWindow.querySelector('.basjoo-menu') as HTMLElement | null;
    this.newChatButton = this.chatWindow.querySelector('.basjoo-new-chat') as HTMLButtonElement | null;
    this.endChatButton = this.chatWindow.querySelector('.basjoo-end-chat') as HTMLButtonElement | null;
    this._menuBtnClickListener = () => {
      this.toggleVisitorMenu();
    };
    this.headerMenuButton?.addEventListener('click', this._menuBtnClickListener);
    this._newChatClickListener = () => {
      this.closeVisitorMenu();
      this.startNewChat();
    };
    this.newChatButton?.addEventListener('click', this._newChatClickListener);
    this._endChatClickListener = () => {
      this.closeVisitorMenu();
      void this.endChat();
    };
    this.endChatButton?.addEventListener('click', this._endChatClickListener);
    // #73: в `required` prechat заменяет композер до submit.
    // открытое меню поверх ленты — классический «виджет завис».
    this._documentClickListener = (event: Event) => {
      if (!this.headerMenu || this.headerMenu.hidden) {
        return;
      }
      const target = event.target as Node | null;
      if (target && this.headerMenu.parentElement?.contains(target)) {
        return;
      }
      this.closeVisitorMenu();
    };
    document.addEventListener('click', this._documentClickListener);

    // away-копия НЕ показывается — блокирует не оператор, а форма.
    const attachBtn = this.chatWindow.querySelector('.basjoo-attach') as HTMLButtonElement | null;
    const fileInput = this.chatWindow.querySelector('.basjoo-file-input') as HTMLInputElement | null;
    this._attachBtnClickListener = () => {
      fileInput?.click();
    };
    attachBtn?.addEventListener('click', this._attachBtnClickListener);
    this._attachInputChangeListener = () => {
      const files = fileInput?.files;
      if (files && files.length > 0) {
        void this.uploadAttachments(Array.from(files));
      }
      // Не показываем away: visitor не ждёт оператора —
      if (fileInput) {
        fileInput.value = '';
      }
    };
    fileInput?.addEventListener('change', this._attachInputChangeListener);

    // короткую форму заполнить.
    const prechatForm = this.chatWindow.querySelector('.basjoo-prechat') as HTMLFormElement | null;
    const prechatSkip = this.chatWindow.querySelector('.basjoo-prechat-skip') as HTMLButtonElement | null;
    this._prechatSubmitListener = (event: Event) => {
      event.preventDefault();
      this.submitPrechat();
    };
    prechatForm?.addEventListener('submit', this._prechatSubmitListener);
    this._prechatSkipClickListener = () => {
      this.skipPrechat();
    };
    prechatSkip?.addEventListener('click', this._prechatSkipClickListener);

    this.container!.appendChild(this.chatWindow);

    this.renderPrechat();
    this.applyBusinessHoursState();
    this.renderModeNotice();
    this.updateVisitorMenuState();
  }

  /**
   * #43: notice bar при ожидании человека + «Продолжить с ИИ».
   *
   * #73: же бар несёт `ai_disclosure`. Взаимоисключимы: disclosure — политика,
   * handoff — live state; побеждает handoff. Пустой disclosure + `ai` = скрыто
   * (как до #73).
   */
  private startOnlineWatcher() {
    if (this.onlineCheckIntervalId) return;

    this.onlineCheckIntervalId = window.setInterval(() => {
      void this.refreshOnlineState();
    }, 60_000);
  }

  private stopOnlineWatcher() {
    if (this.onlineCheckIntervalId) {
      window.clearInterval(this.onlineCheckIntervalId);
      this.onlineCheckIntervalId = null;
    }
  }

  private async refreshOnlineState() {
    if (!this.config.apiBase) return;

    try {
      const url = new URL(`${this.config.apiBase}/api/v1/config:public`);
      if (this.config.agentId) {
        url.searchParams.set('agent_id', this.config.agentId);
      }
      const response = await fetch(url.toString());
      if (!response.ok) return;

      const data = (await response.json()) as PublicWidgetConfig;
      const nextOnline = data.online !== false;
      const nextAway = (data.away_message || '').trim();
      if (nextOnline === this.isOnline && nextAway === this.awayMessage) {
        return;
      }

      this.isOnline = nextOnline;
      this.awayMessage = nextAway;
      this.applyBusinessHoursState();
    } catch (error) {
      // #46: неподписанному на signing agent — тоже нет affordance.
      console.warn('[Basjoo Widget] Could not refresh the business-hours state.', error);
    }
  }

  /**
   * #73: `ai_disclosure` в notice bar. Текст оператора — TEXT, не разметка,
   * без перевода. Пустое поле = бар скрыт — байт-идентично «до фичи».
   */
  private applyBusinessHoursState() {
    if (!this.chatWindow) return;

    const inputArea = this.chatWindow.querySelector('.basjoo-input-area') as HTMLElement | null;
    const away = this.chatWindow.querySelector('.basjoo-away') as HTMLElement | null;

    const signedIdentityMissing = this.identityRequired && !this.identitySigned;
    /* ========================================================================
   * #73 — prechat
   *
   * ОВЕРЛЕЙ: значения в `prechatValues`, уходят как `prechat` в первом ходе.
   * Не через `addMessage()` — нет в транскрипте и после `loadHistory()`.
   * ===================================================================== */
    /** #73: форма, если политика требует и visitor ещё не отвечал. */
    // `optional` даёт skip; `required` — нет: суть режима — непропускаемость.
    // `required` выбран именно чтобы форму нельзя было скипнуть.
    /**
   * #73: prechat сейчас «ворота»?
   *
   * Три условия: `prechat_mode !== 'off'`; ещё не ответили/не skip;
   * нет истории — reload с транскриптом = форма уже была, не вторые ворота.
   */
    const prechatBlocking = this.prechatMode === 'required' && this.prechatIsOpen();
    const blockedMessage = !this.isOnline
      ? this.awayMessage || this.getText('awayDefault')
      : signedIdentityMissing
        ? this.getText('identityRequired')
        : null;

    if (prechatBlocking && blockedMessage === null) {
      if (inputArea) inputArea.hidden = true;
      away?.remove();
    } else if (blockedMessage === null) {
      if (inputArea) inputArea.hidden = false;
      away?.remove();
    } else {
      if (inputArea) inputArea.hidden = true;
      if (!away) {
        const awayEl = document.createElement('div');
        awayEl.className = 'basjoo-away';
        awayEl.setAttribute('role', 'status');
        awayEl.textContent = blockedMessage;
        this.chatWindow.appendChild(awayEl);
      } else {
        away.textContent = blockedMessage;
      }
    }

    if (this.headerHumanButton) {
      this.headerHumanButton.hidden =
        !this.isOnline || this.sessionMode === 'human' || signedIdentityMissing;
    }
  }

  /** #73: валидация и capture (ещё не отправка). */
  private renderModeNotice() {
    if (!this.chatWindow) return;

    const bar = this.chatWindow.querySelector('.basjoo-notice') as HTMLElement | null;
    if (!bar) return;

    if (this.sessionMode !== 'human') {
      this.humanNoticeBar = null;
      this._continueAiClickListener = null;
      if (this.headerHumanButton) {
        // `required` прятал композер; submit его открывает.
        this.headerHumanButton.hidden =
          !this.isOnline || (this.identityRequired && !this.identitySigned);
      }
      this.renderDisclosure(bar);
      return;
    }

    if (this.headerHumanButton) {
      this.headerHumanButton.hidden = true;
    }

    if (this.humanNoticeBar === bar) {
      return;
    }

    bar.textContent = '';
    bar.hidden = false;

    const label = document.createElement('span');
    label.className = 'basjoo-notice-text';
    label.textContent = this.getText('takenOverNotice');

    const continueButton = document.createElement('button');
    continueButton.type = 'button';
    continueButton.className = 'basjoo-continue-ai';
    continueButton.textContent = this.getText('continueWithAi');
    this._continueAiClickListener = () => {
      void this.releaseToAi();
    };
    continueButton.addEventListener('click', this._continueAiClickListener);

    bar.appendChild(label);
    bar.appendChild(continueButton);
    this.humanNoticeBar = bar;
  }

  /** #73: `optional` — закрыть без capture навсегда. */
  private renderDisclosure(bar: HTMLElement): void {
    if (!this.aiDisclosure) {
      bar.hidden = true;
      bar.textContent = '';
      return;
    }

    bar.textContent = '';
    bar.hidden = false;

    const text = document.createElement('span');
    text.className = 'basjoo-disclosure';
    text.setAttribute('data-testid', 'basjoo-ai-disclosure');
    text.textContent = this.aiDisclosure;
    bar.appendChild(text);
  }

  private setSessionMode(mode: 'ai' | 'human') {
    this.sessionMode = mode;
    this.applyBusinessHoursState();
    this.renderModeNotice();
  }

  /** #73: тело `prechat` для следующего хода или `undefined`. */

  /* ========================================================================
   * #71 — вложения
   * ===================================================================== */
  private renderPrechat(): void {
    if (!this.chatWindow) return;

    const form = this.chatWindow.querySelector('.basjoo-prechat') as HTMLFormElement | null;
    if (!form) return;

    form.hidden = !this.prechatIsOpen();

    /**
   * #71: залить файлы, держать id сервера.
   *
   * Лимиты из schema — здесь, с читаемым текстом; иначе 4xx = «Send failed».
   * По одному файлу на запрос; один упал — остальные остаются.
   */
    // Считаем batch в очереди, чтобы send был заблокирован до конца,
    const skip = form.querySelector('.basjoo-prechat-skip') as HTMLButtonElement | null;
    if (skip) {
      skip.hidden = this.prechatMode !== 'optional';
    }
  }

  // даже за другим batch.
  private prechatIsOpen(): boolean {
    if (this.prechatMode === 'off') {
      return false;
    }
    if (this.prechatValues !== null || this.prechatSkipped) {
      return false;
    }
    return this.realTurnCount === 0 && this.sessionId === null;
  }

  /**
   * #71: тело одного upload-batch на сериализованной цепочке — видит session
   * и pending после предыдущих.
   */
  private submitPrechat(): void {
    if (!this.chatWindow) return;

    const nameInput = this.chatWindow.querySelector('.basjoo-prechat-name-input') as HTMLInputElement | null;
    const emailInput = this.chatWindow.querySelector('.basjoo-prechat-email-input') as HTMLInputElement | null;
    const error = this.chatWindow.querySelector('.basjoo-prechat-error') as HTMLElement | null;

    const name = (nameInput?.value || '').trim();
    const email = (emailInput?.value || '').trim();

    const fail = (message: string) => {
      if (error) {
        error.textContent = message;
        error.hidden = false;
      }
    };

    if (!name) {
      fail(this.getText('prechatNameRequired'));
      return;
    }
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      fail(this.getText('prechatEmailInvalid'));
      return;
    }

    if (error) {
      error.hidden = true;
      error.textContent = '';
    }

    this.prechatValues = { name, email };
    this.prechatPending = true;
    this.renderPrechat();
    // Batch принадлежит разговору на момент выбора; reset до/во время —
    this.applyBusinessHoursState();
  }

  // сразу выбрасываем.
  private skipPrechat(): void {
    this.prechatSkipped = true;
    this.prechatValues = null;
    this.prechatPending = false;
    this.renderPrechat();
    this.applyBusinessHoursState();
  }

  // Session владельца отправляем, если уже есть. Файл до первого слова —
  private pendingPrechat(): { name: string; email: string } | undefined {
    if (!this.prechatPending || !this.prechatValues) {
      return undefined;
    }
    return { name: this.prechatValues.name, email: this.prechatValues.email };
  }

  // нормально: виджет не требует id здесь — решает upload route

  // (см. deviation в отчёте).
  private uploadAttachments(files: File[]): Promise<void> {
    if (files.length === 0) {
      return Promise.resolve();
    }

    // До первого хода upload route минтит session — adopt,
    // иначе другой turn → другая session и файл чужой.
    this.uploadsInFlight += 1;
    this.updateComposerDisabledState();

    const epoch = this.attachmentEpoch;
    const run = this.attachmentUploadChain.then(() => this.performAttachmentUpload(files, epoch));
    const settled = run
      .catch((error) => {
        console.error('[Basjoo Widget] Attachment upload failed:', error);
        this.showError(this.getText('attachmentUploadFailed'));
      })
      .finally(() => {
        this.uploadsInFlight -= 1;
        this.updateComposerDisabledState();
        this.renderAttachments();
      });
    this.attachmentUploadChain = settled;
    return settled;
  }

  // Держим AbortController до полного чтения body:
  private async performAttachmentUpload(files: File[], epoch: number): Promise<void> {
    // очистка после headers — зависшее body, composer навсегда off.
    /** #71: object URL для thumbnail чипа (revoke при удалении). */
    /** #71: ряд чипов над композером. */
    if (epoch !== this.attachmentEpoch) {
      return;
    }

    const accepted: File[] = [];
    for (const file of files) {
      if (this.pendingAttachments.length + accepted.length >= ATTACHMENT_MAX_FILES) {
        this.showError(this.getText('attachmentTooMany'));
        break;
      }
      if (file.size > ATTACHMENT_MAX_FILE_BYTES) {
        this.showError(this.getText('attachmentTooLarge'));
        continue;
      }
      accepted.push(file);
    }
    if (accepted.length === 0) {
      return;
    }

    for (const file of accepted) {
      if (epoch !== this.attachmentEpoch) {
        return;
      }
      const controller = new AbortController();
      this.attachmentAbortController = controller;
      try {
        const form = new FormData();
        form.append('file', file);
        const url = new URL(`${this.config.apiBase}/api/v1/chat/attachments`);
        /** #71: убрать одно вложение (и preview) без send. */
        /** #71: убрать все вложения (после send или reset). */
        /**
   * #71/#75: abort in-flight upload при reset сессии. Epoch и так отбросит
   * результат; abort ещё освобождает цепочку и композер.
   */
        /** #71: send disabled, пока идёт upload. */
        if (this.sessionId) {
          url.searchParams.set('session_id', this.sessionId);
        }
        url.searchParams.set('visitor_id', this.visitorId);
        url.searchParams.set('agent_id', this.config.agentId);
        const response = await fetch(url.toString(), {
          method: 'POST',
          body: form,
          signal: controller.signal,
        });
        if (!response.ok) {
          if (await this.reportIdentityRejection(response, () => epoch === this.attachmentEpoch)) {
            break;
          }
          throw new Error(`HTTP ${response.status}`);
        }
        const payload = (await response.json()) as ChatAttachmentResponse;
        if (epoch !== this.attachmentEpoch) {
          return;
        }
        if (!payload.id) {
          throw new Error('Attachment response carried no id');
        }
        /* ========================================================================
   * #75 — меню посетителя (New chat / End chat)
   * ===================================================================== */
        /** #75: открыть/закрыть панель в шапке. */
        /** #75: обе action нужна сессия с ≥1 настоящим ходом. */
        if (!this.sessionId && payload.session_id) {
          this.sessionId = payload.session_id;
          this.storage.setItem(this.STORAGE_KEY, payload.session_id);
        }
        const kind = payload.kind === 'image' || file.type.startsWith('image/') ? 'image' : 'document';
        const attachment: PendingAttachment = {
          id: payload.id,
          filename: payload.filename || file.name,
          mime: payload.mime || file.type || '',
          kind,
          previewUrl: kind === 'image' ? this.createPreviewUrl(file) : undefined,
        };
        this.pendingAttachments.push(attachment);
      } catch (error) {
        if (epoch !== this.attachmentEpoch) {
          return;
        }
        console.error('[Basjoo Widget] Attachment upload failed:', error);
        this.showError(this.getText('attachmentUploadFailed'));
      } finally {
        /**
   * #75: «New chat» — забыть session, visitor тот же.
   *
   * Чистим только `basjoo_session_<agentId>`; visitor id остаётся.
   */
        /**
   * #75: «End chat» — закрыть на сервере, потом локально забыть.
   *
   * Порядок: local id только после успеха — иначе visitor не теряет тред.
   */
        // Сразу при уходе из разговора инвалидируем upload,
        if (this.attachmentAbortController === controller) {
          this.attachmentAbortController = null;
        }
      }
    }
  }

  // чтобы ответ не приземлился в следующий.
  private createPreviewUrl(file: File): string | undefined {
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
      return undefined;
    }
    try {
      return URL.createObjectURL(file);
    } catch {
      return undefined;
    }
  }

  /**
   * #43: запрос человека. `mode="human"` на сервере; `status` не трогаем —
   * оператор может вернуть к боту.
   */
  private renderAttachments(): void {
    if (!this.chatWindow) return;

    const row = this.chatWindow.querySelector('.basjoo-attachments') as HTMLElement | null;
    if (!row) return;

    row.textContent = '';
    if (this.pendingAttachments.length === 0) {
      row.hidden = true;
      return;
    }

    row.hidden = false;
    for (const attachment of this.pendingAttachments) {
      const chip = document.createElement('span');
      chip.className = 'basjoo-attachment';
      chip.setAttribute('data-attachment-id', attachment.id);

      if (attachment.kind === 'image' && attachment.previewUrl) {
        const thumb = document.createElement('img');
        thumb.className = 'basjoo-attachment-thumb';
        thumb.src = attachment.previewUrl;
        thumb.alt = attachment.filename;
        chip.appendChild(thumb);
      }

      const name = document.createElement('span');
      name.className = 'basjoo-attachment-name';
      name.textContent = attachment.filename;
      chip.appendChild(name);

      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'basjoo-attachment-remove';
      remove.setAttribute('aria-label', this.getText('attachmentRemove'));
      remove.setAttribute('title', this.getText('attachmentRemove'));
      remove.textContent = '\u00d7';
      remove.addEventListener('click', () => {
        this.removeAttachment(attachment.id);
      });
      chip.appendChild(remove);

      row.appendChild(chip);
    }
  }

  /**
   * #46: отказ identity — предложение в окне чата.
   *
   * escalate/release/messages дают 403 `identity_mismatch` в JSON `detail`,
   * не SSE — без этого generic «Could not reach a human…» вместо «войдите снова».
   * `true`, если уже показали и caller должен остановиться.
   */
  private removeAttachment(id: string): void {
    const index = this.pendingAttachments.findIndex((attachment) => attachment.id === id);
    if (index === -1) {
      return;
    }
    const [removed] = this.pendingAttachments.splice(index, 1);
    if (removed?.previewUrl && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
      URL.revokeObjectURL(removed.previewUrl);
    }
    this.renderAttachments();
  }

  // 403, чей body дочитали после reset, относится к старому разговору.
  private clearAttachments(): void {
    for (const attachment of this.pendingAttachments) {
      if (attachment.previewUrl && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(attachment.previewUrl);
      }
    }
    this.pendingAttachments = [];
    this.renderAttachments();
  }

  // показали бы identity-ошибку на новом чате; guard здесь перепроверяем
  private abortAttachmentUploads(): void {
    this.attachmentAbortController?.abort();
    this.attachmentAbortController = null;
  }

  // после `await` — и reset vs parse, и parse до начала call.
  private updateComposerDisabledState(): void {
    if (!this.chatWindow) return;
    const sendBtn = this.chatWindow.querySelector('.basjoo-send') as HTMLButtonElement | null;
    if (sendBtn) {
      sendBtn.disabled = this.uploadsInFlight > 0;
    }
    const attachBtn = this.chatWindow.querySelector('.basjoo-attach') as HTMLButtonElement | null;
    if (attachBtn) {
      attachBtn.disabled = this.uploadsInFlight > 0;
    }
  }

  /* ========================================================================
   * #75 — меню посетителя (New chat / End chat)
   * ===================================================================== */

  /** #75: открыть/закрыть панель в шапке. */
  private toggleVisitorMenu(): void {
    if (!this.headerMenu) return;
    const nextOpen = this.headerMenu.hidden;
    this.headerMenu.hidden = !nextOpen;
    this.headerMenuButton?.setAttribute('aria-expanded', nextOpen ? 'true' : 'false');
  }

  private closeVisitorMenu(): void {
    if (!this.headerMenu || this.headerMenu.hidden) {
      return;
    }
    this.headerMenu.hidden = true;
    this.headerMenuButton?.setAttribute('aria-expanded', 'false');
  }

  /** #75: обе action нужна сессия с ≥1 настоящим ходом. */
  private updateVisitorMenuState(): void {
    const hasTurns = this.realTurnCount > 0;
    if (this.newChatButton) this.newChatButton.disabled = !hasTurns;
    if (this.endChatButton) this.endChatButton.disabled = !hasTurns;
  }

  /**
   * #75: «New chat» — забыть session, visitor тот же.
   *
   * Чистим только `basjoo_session_<agentId>`; visitor id остаётся.
   */
  private startNewChat(): void {
    this.attachmentEpoch += 1;
    this.abortAttachmentUploads();
    this.stopPolling();
    this.abortStream();
    this.cleanupAfterStreamError();
    this.sessionId = null;
    this.lastMessageId = 0;
    this.storage.removeItem(this.STORAGE_KEY);
    this.clearAttachments();

    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    if (messagesContainer) {
      messagesContainer.textContent = '';
    }
    this.messages = [];
    this.realTurnCount = 0;
    this.setSessionMode('ai');

    if (this.config.welcomeMessage) {
      this.addMessage({
        role: 'assistant',
        content: this.config.welcomeMessage,
        timestamp: new Date(),
      });
    }
    this.updateVisitorMenuState();
  }

  /**
   * #75: «End chat» — закрыть на сервере, потом локально забыть.
   *
   * Порядок: local id только после успеха.
   */
  private async endChat(): Promise<void> {
    if (!this.sessionId) {
      return;
    }

    const endingSessionId = this.sessionId;
    // Сразу при уходе инвалидируем in-flight upload,
    // чтобы ответ не приземлился в следующий разговор.
    this.attachmentEpoch += 1;
    this.abortAttachmentUploads();

    try {
      const response = await fetch(`${this.config.apiBase}/api/v1/chat/session:end`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          agent_id: this.config.agentId,
          session_id: endingSessionId,
          visitor_id: this.visitorId,
        }),
      });
      if (!response.ok) {
        if (await this.reportIdentityRejection(response)) {
          return;
        }
        throw new Error(`HTTP ${response.status}`);
      }
    } catch (error) {
      console.error('[Basjoo Widget] Failed to end the chat:', error);
      this.showError(this.getText('endChatFailed'));
      return;
    }

    this.stopPolling();
    this.abortStream();
    this.cleanupAfterStreamError();
    this.sessionId = null;
    this.lastMessageId = 0;
    this.storage.removeItem(this.STORAGE_KEY);
    this.clearAttachments();

    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    if (messagesContainer) {
      messagesContainer.textContent = '';
    }
    this.messages = [];
    this.realTurnCount = 0;
    this.setSessionMode('ai');
    if (this.config.welcomeMessage) {
      this.addMessage({
        role: 'assistant',
        content: this.config.welcomeMessage,
        timestamp: new Date(),
      });
    }
    this.updateVisitorMenuState();
  }
  /**
   * #43: запрос человека. `mode="human"`; `status` не трогаем.
   */
  private async requestHumanHandoff() {
    if (!this.sessionId) {
      this.showError(this.getText('humanNeedsSession'));
      return;
    }

    try {
      const response = await fetch(`${this.config.apiBase}/api/v1/chat/escalate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          agent_id: this.config.agentId,
          session_id: this.sessionId,
          visitor_id: this.visitorId,
          reason: this.getText('talkToHuman'),
        }),
      });

      if (!response.ok) {
        if (await this.reportIdentityRejection(response)) {
          return;
        }
        throw new Error(`HTTP ${response.status}`);
      }

      this.setSessionMode('human');
      this.addMessage({
        role: 'assistant',
        content: this.getText('takenOverNotice'),
        timestamp: new Date(),
      });
      this.startPolling();
    } catch (error) {
      console.error('[Basjoo Widget] Failed to request a human handoff:', error);
      this.showError(this.getText('humanFailed'));
    }
  }

  /**
   * #46: 403 identity → предложение в окне чата (не generic human-fallback).
   *
   * Возвращает `true`, если caller должен остановиться.
   */
  private async reportIdentityRejection(response: Response, stillCurrent?: () => boolean): Promise<boolean> {
    if (response.status !== 403) {
      return false;
    }

    try {
      const payload = (await response.json()) as {
        detail?: string;
        code?: string;
      };
      if (payload?.detail !== 'identity_mismatch' && payload?.code !== 'identity_mismatch') {
        return false;
      }
    } catch {
      return false;
    }

    // 403, body дочитанный после reset, относится к старому разговору.
    // Показать identity-ошибку на новом чате плохо — guard перепроверяем
    // после `await`, где видно гонку reset с JSON parse.
    // Точка после `await` покрывает reset во время parse и до вызова.
    // и parse, начатый ещё до этого call.
    if (stillCurrent && !stillCurrent()) {
      return false;
    }

    this.showError(this.getText('identityMismatch'));
    return true;
  }

  /**
   * #43: «Продолжить с ИИ» — публичный release, не админский token.
   */
  private async releaseToAi() {
    if (!this.sessionId) return;

    try {
      const response = await fetch(`${this.config.apiBase}/api/v1/chat/release`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          agent_id: this.config.agentId,
          session_id: this.sessionId,
          visitor_id: this.visitorId,
        }),
      });

      if (!response.ok) {
        if (await this.reportIdentityRejection(response)) {
          return;
        }
        throw new Error(`HTTP ${response.status}`);
      }

      this.setSessionMode('ai');
    } catch (error) {
      console.error('[Basjoo Widget] Failed to release the session to AI:', error);
      this.showError(this.getText('humanFailed'));
    }
  }

  /** Открыть/закрыть окно чата. */
  private toggle() {
    if (this.isOpen) {
      this.close();
      return;
    }
    this.open();
  }

  /**
   * `restore` без focus: восстановление open state не крадёт focus хоста.
   */
  private open(restore = false) {
    this.isOpen = true;
    this.chatWindow?.classList.remove('closing');
    this.chatWindow?.classList.add('open');
    this.persistOpenState();
    this.stopTitleBlink();
    this.updateUnreadBadge();
    const input = this.chatWindow?.querySelector('.basjoo-input') as HTMLInputElement | null;
    setTimeout(() => {
      // #43: вне часов композер скрыт — нечего фокусировать.
      // (скрытый input в части браузеров бросает при focus).
      if (input && !input.closest('.basjoo-input-area[hidden]') && !restore) {
        input.focus();
      }
    }, 300);
  }

  private close() {
    this.isOpen = false;
    this.chatWindow?.classList.remove('open');
    this.chatWindow?.classList.add('closing');
    this.persistOpenState();
  }

  /**
   * #40: асимметрия reopen — open *пишем* только на fine pointer.
   */
  private persistOpenState(): void {
    if (!this.hasFinePointer()) {
      return
    }
    this.storage.setItem(this.openStateStorageKey, this.isOpen ? 'open' : 'closed')
  }

  private getRequestLocale(): string {
    if (this.config.language && this.config.language !== 'auto') {
      return this.config.language
    }

    // Русский по умолчанию, если хост не задал язык.
    return navigator.language || 'ru-RU'
  }

  /**
   * Локализованные строки по настройке языка.
   */
  private getText(key: 'sendFailed' | 'networkError' | 'takenOverNotice' | 'inputPlaceholder' | 'messageTooLong' | 'greetingBubble' | 'newMessage' | 'thinking' | 'references' | 'talkToHuman' | 'continueWithAi' | 'awayDefault' | 'closeWindow' | 'humanNeedsSession' | 'humanFailed' | 'scriptedNotice' | 'identityMismatch' | 'identityRequired' | 'thumbUp' | 'thumbDown' | 'attachFile' | 'attachmentTooMany' | 'attachmentTooLarge' | 'attachmentUploadFailed' | 'attachmentRemove' | 'prechatTitle' | 'prechatName' | 'prechatEmail' | 'prechatSubmit' | 'prechatSkip' | 'prechatNameRequired' | 'prechatEmailInvalid' | 'visitorMenu' | 'newChat' | 'endChat' | 'endChatFailed'): string {
    const texts: Record<string, Record<string, string>> = {
      sendFailed: { 'en-US': 'Send failed, please try again later', 'ru-RU': 'Не удалось отправить, попробуйте позже' },
      networkError: { 'en-US': 'Network connection failed, please check your connection', 'ru-RU': 'Ошибка сети, проверьте подключение' },
      takenOverNotice: { 'en-US': 'Your conversation has been transferred to a human agent. Please wait for their reply.', 'ru-RU': 'Диалог передан оператору. Пожалуйста, дождитесь ответа.' },
      inputPlaceholder: { 'en-US': 'Type your question...', 'ru-RU': 'Введите ваш вопрос...' },
      messageTooLong: { 'en-US': `Message too long (max ${MAX_MESSAGE_LENGTH} characters)`, 'ru-RU': `Слишком длинное сообщение (максимум ${MAX_MESSAGE_LENGTH} символов)` },
      greetingBubble: { 'en-US': 'Hi! How can I help you?', 'ru-RU': 'Здравствуйте! Чем могу помочь?' },
      newMessage: { 'en-US': 'New message', 'ru-RU': 'Новое сообщение' },
      thinking: { 'en-US': 'Thinking...', 'ru-RU': 'Думаю...' },
      references: { 'en-US': 'References', 'ru-RU': 'Источники' },
      talkToHuman: { 'en-US': 'Talk to a human', 'ru-RU': 'Связаться с оператором' },
      continueWithAi: { 'en-US': 'Continue with AI', 'ru-RU': 'Продолжить с ИИ' },
      awayDefault: { 'en-US': 'We are away right now. Leave a message and we will get back to you.', 'ru-RU': 'Сейчас мы не на связи. Оставьте сообщение — мы ответим позже.' },
      closeWindow: { 'en-US': 'Close', 'ru-RU': 'Закрыть' },
      humanNeedsSession: { 'en-US': 'Send a message first, then you can ask for a human.', 'ru-RU': 'Сначала отправьте сообщение, затем можно вызвать оператора.' },
      humanFailed: { 'en-US': 'Could not reach a human agent. Please try again.', 'ru-RU': 'Не удалось связаться с оператором. Попробуйте ещё раз.' },
      scriptedNotice: { 'en-US': 'Answered from a saved FAQ', 'ru-RU': 'Ответ из сохранённого FAQ' },
      identityMismatch: { 'en-US': 'We could not verify your identity. Please refresh the page and sign in again.', 'ru-RU': 'Не удалось подтвердить вашу личность. Обновите страницу и войдите снова.' },
      identityRequired: { 'en-US': 'Please sign in on this page to start chatting.', 'ru-RU': 'Войдите на этой странице, чтобы начать диалог.' },
      // #70 — оценки (thumbs).
      thumbUp: { 'en-US': 'Helpful', 'ru-RU': 'Полезно' },
      thumbDown: { 'en-US': 'Not helpful', 'ru-RU': 'Бесполезно' },
      // #71 — вложения.
      attachFile: { 'en-US': 'Attach a file', 'ru-RU': 'Прикрепить файл' },
      attachmentTooMany: { 'en-US': `You can attach up to ${ATTACHMENT_MAX_FILES} files`, 'ru-RU': `Можно прикрепить не более ${ATTACHMENT_MAX_FILES} файлов` },
      attachmentTooLarge: { 'en-US': `Each file must be 5 MB or smaller`, 'ru-RU': 'Каждый файл должен быть не больше 5 МБ' },
      attachmentUploadFailed: { 'en-US': 'That file could not be uploaded. Please try again.', 'ru-RU': 'Не удалось загрузить файл. Попробуйте ещё раз.' },
      attachmentRemove: { 'en-US': 'Remove attachment', 'ru-RU': 'Удалить вложение' },
      // #73 — prechat.
      prechatTitle: { 'en-US': 'Before we start', 'ru-RU': 'Перед началом' },
      prechatName: { 'en-US': 'Name', 'ru-RU': 'Имя' },
      prechatEmail: { 'en-US': 'E-mail', 'ru-RU': 'Эл. почта' },
      prechatSubmit: { 'en-US': 'Start chat', 'ru-RU': 'Начать диалог' },
      prechatSkip: { 'en-US': 'Skip', 'ru-RU': 'Пропустить' },
      prechatNameRequired: { 'en-US': 'Please enter your name.', 'ru-RU': 'Пожалуйста, введите ваше имя.' },
      prechatEmailInvalid: { 'en-US': 'Please enter a valid e-mail address.', 'ru-RU': 'Введите корректный адрес электронной почты.' },
      // #75 — меню посетителя.
      visitorMenu: { 'en-US': 'Chat options', 'ru-RU': 'Параметры чата' },
      newChat: { 'en-US': 'New chat', 'ru-RU': 'Новый диалог' },
      endChat: { 'en-US': 'End chat', 'ru-RU': 'Завершить диалог' },
      endChatFailed: { 'en-US': 'Could not end the chat. Please try again.', 'ru-RU': 'Не удалось завершить диалог. Попробуйте ещё раз.' },
    };

    // Русский основной; legacy zh-* → русский; остальное → English.
    const locale = this.getRequestLocale().toLowerCase()
    const useRussian = locale.startsWith('ru') || locale.startsWith('zh') || !locale
    return useRussian
      ? texts[key]['ru-RU'] || texts[key]['en-US'] || key
      : texts[key]['en-US'] || texts[key]['ru-RU'] || key
  }

  /**
   * Экранирует plain text в HTML (XSS: текст посетителя не должен стать разметкой).
   */
  private escapeHtml(text: string): string {
    return text
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  /**
   * Безопасный URL для HTML-атрибутов (src/href): только http/https, остальное — пусто.
   */
  private sanitizeUrlAttribute(url: string): string {
    try {
      const parsed = new URL(url);
      if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
        return this.escapeHtml(url);
      }
    } catch { /* invalid URL */ }
    return '';
  }

  /**
   * Безопасный рендер базового Markdown (без сырого HTML от модели/пользователя).
   */
  private renderMarkdown(markdown: string): string {
    if (!markdown) {
      return '';
    }

    const blocks = markdown
      .replace(/\r\n/g, '\n')
      .split(/\n{2,}/)
      .map((block) => block.trim())
      .filter(Boolean);

    const renderInline = (text: string): string => {
      let html = this.escapeHtml(text);
      html = html.replace(/`([^`]+)`/g, '<code>$1</code>');
      html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
      html = html.replace(/__([^_]+)__/g, '<strong>$1</strong>');
      html = html.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, '$1<em>$2</em>');
      html = html.replace(/(^|[^_])_([^_]+)_(?!_)/g, '$1<em>$2</em>');
      html = html.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_match, label, url) => {
        const safeLabel = label;
        const safeUrl = this.sanitizeUrlAttribute(url);
        if (!safeUrl) {
          return safeLabel;
        }
        return `<a href="${safeUrl}" target="_blank" rel="noopener noreferrer">${safeLabel}</a>`;
      });
      return html;
    };

    const renderedBlocks = blocks.map((block) => {
      if (/^```/.test(block) && /```$/.test(block)) {
        const code = block.replace(/^```\w*\n?/, '').replace(/```$/, '');
        return `<pre><code>${this.escapeHtml(code)}</code></pre>`;
      }

      if (/^(?:[-*]\s.+\n?)+$/.test(block)) {
        const items = block
          .split('\n')
          .map((line) => line.replace(/^[-*]\s+/, '').trim())
          .filter(Boolean)
          .map((line) => `<li>${renderInline(line)}</li>`)
          .join('');
        return `<ul>${items}</ul>`;
      }

      if (/^(?:\d+\.\s.+\n?)+$/.test(block)) {
        const items = block
          .split('\n')
          .map((line) => line.replace(/^\d+\.\s+/, '').trim())
          .filter(Boolean)
          .map((line) => `<li>${renderInline(line)}</li>`)
          .join('');
        return `<ol>${items}</ol>`;
      }

      if (/^>\s?/.test(block)) {
        const quote = block
          .split('\n')
          .map((line) => line.replace(/^>\s?/, ''))
          .join('<br>');
        return `<blockquote>${renderInline(quote)}</blockquote>`;
      }

      if (/^#{1,6}\s/.test(block)) {
        const headingText = block.replace(/^#{1,6}\s+/, '');
        return `<p><strong>${renderInline(headingText)}</strong></p>`;
      }

      return `<p>${renderInline(block).replace(/\n/g, '<br>')}</p>`;
    });

    return renderedBlocks.join('');
  }

  private updateMessageContent(element: HTMLElement, content: string, includeCursor = false): void {
    element.innerHTML = this.renderMarkdown(content) + (includeCursor ? '<span class="basjoo-stream-cursor"></span>' : '');
  }

  private createMessageElement(message: ChatMessage): HTMLDivElement {
    const messageDiv = document.createElement('div');
    messageDiv.className = `basjoo-message basjoo-message-${message.role}`;

    const contentDiv = document.createElement('div');
    contentDiv.className = 'basjoo-message-content';

    if (message.role === 'assistant') {
      const formattedMessage = formatAssistantMessage(message.content, message.sources);
      const referenceMarkdown = formattedMessage.references.length > 0
        ? `\n\n**${this.getText('references')}**\n${formattedMessage.references.map((reference) => `- [${reference.title}](${reference.url})`).join('\n')}`
        : '';
      this.updateMessageContent(contentDiv, formattedMessage.content + referenceMarkdown);
    } else {
      this.updateMessageContent(contentDiv, message.content);
    }

    messageDiv.appendChild(contentDiv);
    this.renderFeedback(messageDiv, message);

    const timeDiv = document.createElement('div');
    timeDiv.className = 'basjoo-message-time';
    timeDiv.textContent = message.timestamp.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    messageDiv.appendChild(timeDiv);

    return messageDiv;
  }

  /**
   * #70: можно ли оценить этот ход?
   *
   * Голос — только за ответ модели. `human` и `scripted` искажают аналитику.
   * Пустой `answerMode` = модель (история до #70) → оцениваемо.
   */
  private isRateableMessage(message: ChatMessage): boolean {
    if (message.role !== 'assistant') {
      return false;
    }
    if (typeof message.messageId !== 'number') {
      return false;
    }
    return (message.answerMode ?? 'ai') === 'ai';
  }

  /**
   * #70: пара 👍/👎 под одним ответом модели.
   *
   * Семантика сервера: активный голос → `0` (сброс), другой — переключение.
   * `data-rating` в строке; `aria-pressed` для a11y.
   */
  private renderFeedback(messageDiv: HTMLElement, message: ChatMessage): void {
    if (!this.isRateableMessage(message)) {
      return;
    }

    const messageId = message.messageId as number;
    const row = document.createElement('div');
    row.className = 'basjoo-feedback';
    row.setAttribute('data-message-id', String(messageId));
    row.setAttribute('data-rating', String(message.rating ?? 0));

    const up = document.createElement('button');
    up.type = 'button';
    up.className = 'basjoo-thumb basjoo-thumb-up';
    up.setAttribute('data-value', '1');
    up.setAttribute('aria-label', this.getText('thumbUp'));
    up.setAttribute('title', this.getText('thumbUp'));
    up.innerHTML =
      '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M7 10v12"></path><path d="M15 5.88L14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2h0a3.13 3.13 0 0 1 3 3.88z"></path>' +
      '</svg>';

    const down = document.createElement('button');
    down.type = 'button';
    down.className = 'basjoo-thumb basjoo-thumb-down';
    down.setAttribute('data-value', '-1');
    down.setAttribute('aria-label', this.getText('thumbDown'));
    down.setAttribute('title', this.getText('thumbDown'));
    down.innerHTML =
      '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M17 14V2"></path><path d="M9 18.12L10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22h0a3.13 3.13 0 0 1-3-3.88z"></path>' +
      '</svg>';

    for (const button of [up, down]) {
      button.addEventListener('click', () => {
        // Только эти две кнопки меняют значение.
        const value: 1 | -1 = button === up ? 1 : -1;
        void this.castVote(messageId, value, row);
      });
    }

    row.appendChild(up);
    row.appendChild(down);
    this.paintVote(row, message.rating ?? 0);
    messageDiv.appendChild(row);
  }

  /** Отразить голос в DOM: `aria-pressed` + состояние строки. */
  private paintVote(row: HTMLElement, value: number): void {
    row.setAttribute('data-rating', String(value));
    const up = row.querySelector('.basjoo-thumb-up') as HTMLButtonElement | null;
    const down = row.querySelector('.basjoo-thumb-down') as HTMLButtonElement | null;
    if (up) up.setAttribute('aria-pressed', value === 1 ? 'true' : 'false');
    if (down) down.setAttribute('aria-pressed', value === -1 ? 'true' : 'false');
  }

  /**
   * #70: отправить голос и перерисовать. ACTIVE → `0`, иначе flip.
   * DOM после успеха сервера — иначе голоса в транскрипте нет.
   */
  private async castVote(messageId: number, value: 1 | -1, row: HTMLElement): Promise<void> {
    if (!this.sessionId) {
      return;
    }

    const current = Number(row.getAttribute('data-rating') || '0');
    const next = current === value ? 0 : value;

    try {
      const url = new URL(`${this.config.apiBase}/api/v1/chat/feedback`);
      url.searchParams.set('session_id', this.sessionId);
      url.searchParams.set('message_id', String(messageId));
      url.searchParams.set('visitor_id', this.visitorId);
      const response = await fetch(url.toString(), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ value: next }),
      });
      if (!response.ok) {
        if (await this.reportIdentityRejection(response)) {
          return;
        }
        throw new Error(`HTTP ${response.status}`);
      }

      this.paintVote(row, next);
      // Держим turn в памяти — re-render рисует тот же голос.
      const stored = this.messages.find((message) => message.messageId === messageId);
      if (stored) {
        stored.rating = next;
      }
    } catch (error) {
      console.error('[Basjoo Widget] Failed to save the message feedback:', error);
    }
  }

  private formatThinkingText(): string {
    return `${this.getText('thinking')} ${this.thinkingElapsed}s`;
  }

  private showThinkingIndicator(elapsed = 0): void {
    this.hideLoading();
    if (!this.currentStreamContent.trim()) {
      this.streamingMessage?.remove();
      this.streamingMessage = null;
      this.streamingMessageContent = null;
    }
    this.thinkingElapsed = elapsed;
    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    if (!messagesContainer) {
      return;
    }

    if (!this.thinkingIndicator) {
      const indicator = document.createElement('div');
      indicator.className = 'basjoo-thinking';
      indicator.innerHTML = `
        <span class="basjoo-thinking-spinner"></span>
        <span>${this.getText('thinking')}</span>
      `;
      messagesContainer.appendChild(indicator);
      this.thinkingIndicator = indicator;
      this.thinkingIndicatorText = indicator.querySelector('span:last-child') as HTMLSpanElement | null;
    }

    if (this.thinkingIndicatorText) {
      this.thinkingIndicatorText.textContent = this.formatThinkingText();
    }
    messagesContainer.scrollTop = messagesContainer.scrollHeight;

    if (this.thinkingTimerId === null) {
      this.thinkingTimerId = window.setInterval(() => {
        this.thinkingElapsed += 1;
        if (this.thinkingIndicatorText) {
          this.thinkingIndicatorText.textContent = this.formatThinkingText();
        }
      }, 1000);
    }
  }

  private hideThinkingIndicator(): void {
    if (this.thinkingTimerId !== null) {
      window.clearInterval(this.thinkingTimerId);
      this.thinkingTimerId = null;
    }
    this.thinkingIndicator?.remove();
    this.thinkingIndicator = null;
    this.thinkingIndicatorText = null;
    this.thinkingElapsed = 0;
  }

  private removeStreamingMessage(): void {
    this.streamingMessage?.remove();
    this.streamingMessage = null;
    this.streamingMessageContent = null;
    this.currentStreamContent = '';
    this.currentStreamSources = [];
  }

  private createStreamingMessage(includeCursor = false): HTMLDivElement {
    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    const messageDiv = document.createElement('div');
    messageDiv.className = 'basjoo-message basjoo-message-assistant';

    const contentDiv = document.createElement('div');
    contentDiv.className = 'basjoo-message-content';
    this.updateMessageContent(contentDiv, this.currentStreamContent, includeCursor);
    messageDiv.appendChild(contentDiv);

    if (!messagesContainer) {
      this.streamingMessage = messageDiv;
      this.streamingMessageContent = contentDiv;
      this.currentStreamContent = '';
      return messageDiv;
    }

    messagesContainer.appendChild(messageDiv);
    messagesContainer.scrollTop = messagesContainer.scrollHeight;

    this.streamingMessage = messageDiv;
    this.streamingMessageContent = contentDiv;
    this.currentStreamContent = '';
    return messageDiv;
  }

  private appendToStreamingMessage(chunk: string): void {
    if (!this.streamingMessage || !this.streamingMessageContent) {
      this.hideThinkingIndicator();
      this.createStreamingMessage();
    }

    this.currentStreamContent += chunk;
    if (this.streamingMessageContent) {
      this.updateMessageContent(this.streamingMessageContent, this.currentStreamContent, true);
    }

    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    if (!messagesContainer) {
      return;
    }
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  }

  /**
   * #70: `finalizeStreamingMessage` принимает payload `done` — там `message_id` и `mode`.
   * Ход сохраняет их для thumbs; `human`/`scripted` без оценки.
   */
  private finalizeStreamingMessage(sources: Source[] = [], done?: StreamDoneMeta): void {
    if (!this.streamingMessage || !this.streamingMessageContent) {
      return;
    }

    if (!this.currentStreamContent.trim()) {
      this.removeStreamingMessage();
      return;
    }

    const cursor = this.streamingMessage.querySelector('.basjoo-stream-cursor');
    cursor?.remove();
    this.currentStreamSources = sources;
    const formattedMessage = formatAssistantMessage(this.currentStreamContent, sources);
    const referenceMarkdown = formattedMessage.references.length > 0
      ? `\n\n**${this.getText('references')}**\n${formattedMessage.references.map((reference) => `- [${reference.title}](${reference.url})`).join('\n')}`
      : '';
    const finalContent = formattedMessage.content + referenceMarkdown;
    this.updateMessageContent(this.streamingMessageContent, finalContent);

    const mode = done?.mode
    const answerMode: AnswerMode =
      mode === 'human' || mode === 'scripted' ? mode : 'ai'
    const messageId = typeof done?.message_id === 'number' ? done.message_id : null

    const stored: ChatMessage = {
      role: 'assistant',
      content: finalContent,
      sources,
      timestamp: new Date(),
      messageId,
      rating: 0,
      answerMode,
    }
    this.messages.push(stored);

    // #70: thumbs вешаем на узел, уже лежащий в транскрипте.
    this.renderFeedback(this.streamingMessage, stored);

    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement;
    messagesContainer.scrollTop = messagesContainer.scrollHeight;

    this.streamingMessage = null;
    this.streamingMessageContent = null;
    this.currentStreamContent = '';
    this.currentStreamSources = [];
  }

  private addMessage(message: ChatMessage) {
    this.messages.push(message);
    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;

    if (!message.content) {
      console.error('Message content is null or undefined:', message);
      return;
    }

    if (!messagesContainer) {
      return;
    }

    const messageDiv = this.createMessageElement(message);
    messagesContainer.appendChild(messageDiv);
    messagesContainer.scrollTop = messagesContainer.scrollHeight;

    if (message.role === 'assistant' && !this.isOpen) {
      this.hasUnread = true;
      this.updateUnreadBadge();
    }

    // #75: New/End chat доступны после хотя бы одного настоящего хода.
    this.updateVisitorMenuState();
  }

  private showLoading() {
    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    if (!messagesContainer) {
      return;
    }

    const loadingDiv = document.createElement('div');
    loadingDiv.className = 'basjoo-loading';
    loadingDiv.id = 'basjoo-loading';
    loadingDiv.innerHTML = `
      <div class="basjoo-loading-dot"></div>
      <div class="basjoo-loading-dot"></div>
      <div class="basjoo-loading-dot"></div>
    `;
    messagesContainer.appendChild(loadingDiv);
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  }

  private hideLoading() {
    const loading = this.chatWindow?.querySelector('#basjoo-loading');
    loading?.remove();
  }

  private showError(message: string) {
    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    if (!messagesContainer) {
      return;
    }

    const errorDiv = document.createElement('div');
    errorDiv.className = 'basjoo-error';
    errorDiv.textContent = message;
    messagesContainer.appendChild(errorDiv);
    messagesContainer.scrollTop = messagesContainer.scrollHeight;

    setTimeout(() => errorDiv.remove(), 5000);
  }

  /**
   * #60: строка под FAQ-ответом по ключу. В `done` — `mode: 'scripted'` и `matched_by`;
   * только информирование, не сообщение и не в persistence.
   */
  private showScriptedNotice() {
    const messagesContainer = this.chatWindow?.querySelector('.basjoo-messages') as HTMLElement | null;
    if (!messagesContainer) {
      return;
    }

    const notice = document.createElement('div');
    notice.className = 'basjoo-scripted';
    notice.setAttribute('role', 'status');
    notice.textContent = this.getText('scriptedNotice');
    messagesContainer.appendChild(notice);
    messagesContainer.scrollTop = messagesContainer.scrollHeight;
  }

  /**
   * Старт polling новых сообщений (после handoff — ответы админа).
   */
  private startPolling() {
    if (this.pollIntervalId) return;
    this.pollIntervalId = window.setInterval(() => this.pollMessages(), 3000);
  }

  private stopPolling() {
    if (this.pollIntervalId) {
      clearInterval(this.pollIntervalId);
      this.pollIntervalId = null;
    }
  }

  /** Один тик polling: подтянуть новые сообщения. */
  private async pollMessages() {
    if (!this.sessionId) return;

    try {
      const response = await fetch(
        `${this.config.apiBase}/api/v1/chat/messages?session_id=${encodeURIComponent(this.sessionId)}&visitor_id=${encodeURIComponent(this.visitorId)}&after_id=${this.lastMessageId}&role=assistant`
      );
      if (!response.ok) return;

      const messages = await response.json() as ChatHistoryMessage[];
      for (const msg of messages) {
        if (msg.content) {
          // #70: polled reply по сути human operator —
          // этот route доставляет сообщение оператора —
          // без контрола thumbs.
          const humanReply = msg.sender_type === 'human';
          this.realTurnCount += 1;
          this.addMessage({
            role: msg.role === 'user' ? 'user' : 'assistant',
            content: msg.content,
            sources: msg.sources,
            timestamp: new Date(),
            messageId: humanReply ? null : msg.id,
            rating: 0,
            answerMode: humanReply ? 'human' : 'ai',
          });
          if (!this.isOpen) {
            this.startTitleBlink();
          }
        }
        if (msg.id > this.lastMessageId) {
          this.lastMessageId = msg.id;
        }
      }
      // #75: ответ из poll ⇒ в сессии есть ход.
      this.updateVisitorMenuState();
    } catch {
      // Сбой polling глотаем: чат не должен мигать ошибками каждые N секунд.
    }
  }

  /**
   * Единый cleanup при завершении stream: скрыть transient UI, убрать недописанный текст.
   */
  private cleanupAfterStreamError() {
    this.hideLoading();
    this.hideThinkingIndicator();
    this.removeStreamingMessage();
  }

  private async consumeStream(response: Response): Promise<void> {
    if (!response.body) {
      throw new Error('Streaming response body is unavailable');
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let streamCompleted = false;

    const processEvent = (rawEvent: string) => {
      if (!rawEvent.trim()) {
        return;
      }

      let eventName = 'message';
      const dataLines: string[] = [];

      for (const line of rawEvent.split('\n')) {
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trimStart());
        }
      }

      if (!dataLines.length) {
        return;
      }

      const payload = (() => {
        try {
          return JSON.parse(dataLines.join('\n')) as
            | StreamEventPayload
            | StreamDoneMeta
            | StreamErrorPayload;
        } catch {
          // Битый frame не рвёт весь stream — отбрасываем
          // событие и читаем дальше; частичный ответ финализируем по `done`.
          console.warn('[Basjoo Widget] Ignoring a malformed SSE event:', rawEvent);
          return null;
        }
      })();
      if (payload === null) {
        return;
      }

      switch (eventName) {
        case 'sources':
          this.currentStreamSources = Array.isArray((payload as StreamEventPayload).sources)
            ? (payload as StreamEventPayload).sources!
            : [];
          break;
        case 'thinking':
          this.showThinkingIndicator(typeof (payload as StreamEventPayload).elapsed === 'number'
            ? (payload as StreamEventPayload).elapsed!
            : 0);
          break;
        case 'thinking_done':
          this.hideThinkingIndicator();
          break;
        case 'content': {
          const contentChunk = (payload as StreamEventPayload).content || '';
          this.appendToStreamingMessage(contentChunk);
          break;
        }
        case 'done': {
          const donePayload = payload as StreamDoneMeta;
          if (donePayload.session_id) {
            this.sessionId = donePayload.session_id;
            this.storage.setItem(this.STORAGE_KEY, donePayload.session_id);
            this.startPolling();
          }
          if (typeof donePayload.message_id === 'number' && donePayload.message_id > this.lastMessageId) {
            this.lastMessageId = donePayload.message_id;
          }
          if (donePayload.taken_over) {
            this.removeStreamingMessage();
            this.setSessionMode('human');
            this.addMessage({
              role: 'assistant',
              content: this.getText('takenOverNotice'),
              timestamp: new Date(),
            });
          } else {
            if (donePayload.mode === 'human') {
              this.setSessionMode('human');
            }
            this.finalizeStreamingMessage(this.currentStreamSources, donePayload);
            /* #60: FAQ по ключу без модели. Дискриминатор — `matched_by`, не `mode`:
             * MISS тоже `scripted`, но текст — `restricted_reply` (извинение).
             * Писать «из FAQ» над извинением — обман посетителя. */
            if (donePayload.mode === 'scripted' && donePayload.matched_by) {
              this.showScriptedNotice();
            }
            if (!this.isOpen) {
              this.startTitleBlink();
            }
          }
          streamCompleted = true;
          break;
        }
        case 'error': {
          const streamErrorPayload = payload as StreamErrorPayload;
          const streamError = new Error(streamErrorPayload.error || 'Stream failed');
          if (streamErrorPayload.code) {
            streamError.name = streamErrorPayload.code;
          }
          throw streamError;
        }
        default:
          break;
      }
    };

    const findEventDelimiter = (): { index: number; length: number } | null => {
      const crlfIndex = buffer.indexOf('\r\n\r\n');
      const lfIndex = buffer.indexOf('\n\n');

      if (crlfIndex === -1 && lfIndex === -1) {
        return null;
      }
      if (crlfIndex === -1) {
        return { index: lfIndex, length: 2 };
      }
      if (lfIndex === -1) {
        return { index: crlfIndex, length: 4 };
      }
      return crlfIndex < lfIndex
        ? { index: crlfIndex, length: 4 }
        : { index: lfIndex, length: 2 };
    };

    const streamReadTimeout = 90_000;

    while (!streamCompleted) {
      // Stream сорвали снаружи (новое сообщение, destroy виджета)?
      if (this.streamAbortController?.signal.aborted) {
        reader.cancel();
        return;
      }

      let timeoutId: number | null = null;
      try {
        const { done, value } = await Promise.race([
          reader.read(),
          new Promise<ReadableStreamReadResult<Uint8Array>>((_, reject) => {
            timeoutId = window.setTimeout(() => reject(new Error('Stream read timeout')), streamReadTimeout);
          }),
        ]);
        buffer += decoder.decode(value || new Uint8Array(), { stream: !done });

        let delimiter = findEventDelimiter();
        while (delimiter) {
          const rawEvent = buffer.slice(0, delimiter.index);
          buffer = buffer.slice(delimiter.index + delimiter.length);
          processEvent(rawEvent.replace(/\r\n/g, '\n'));
          if (streamCompleted) {
            break;
          }
          delimiter = findEventDelimiter();
        }

        if (done) {
          break;
        }
      } finally {
        if (timeoutId !== null) {
          window.clearTimeout(timeoutId);
        }
      }
    }

    if (!streamCompleted) {
      if (buffer.trim()) {
        processEvent(buffer);
      }
      if (!streamCompleted) {
        throw new Error('Stream ended unexpectedly');
      }
    }
  }

  /**
   * Abort активного stream и снять lock reader'а.
   */
  private abortStream() {
    this.streamAbortController?.abort();
    this.streamAbortController = null;
  }

  private async sendMessageWithRetry(message: string): Promise<void> {
    let lastError: unknown = null;

    for (let attempt = 0; attempt <= 1; attempt++) {
      // Abort предыдущего stream перед новой попыткой.
      this.abortStream();
      this.streamAbortController = new AbortController();

      try {
        const userTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone;

        const response = await fetch(`${this.config.apiBase}/api/v1/chat/stream`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'Accept': 'text/event-stream',
          },
          signal: this.streamAbortController.signal,
          body: JSON.stringify({
            agent_id: this.config.agentId,
            message,
            locale: this.getRequestLocale(),
            session_id: this.sessionId || undefined,
            visitor_id: this.visitorId,
            timezone: userTimezone,
            // #40: два слота page-context. Строки как есть; сервер оборачивает
            // в блок с пометкой «не инструкции».
            context_before: BasjooWidget.pageContext.before || undefined,
            context_after: BasjooWidget.pageContext.after || undefined,
            // #71: id с upload route. Лимит frozen schema
            // — 5 файлов в send.
            attachment_ids: this.pendingAttachments.length > 0
              ? this.pendingAttachments.slice(0, ATTACHMENT_MAX_FILES).map((attachment) => attachment.id)
              : undefined,
            // #73: prechat только на ПЕРВОМ ходе.
            prechat: this.pendingPrechat(),          }),
        });

        if (!response.ok) {
          let detail = `HTTP ${response.status}: ${response.statusText}`;
          try {
            const errorPayload = await response.json();
            const raw = errorPayload.message || errorPayload.detail || detail;
            // Pydantic 422: `detail` — список объектов ошибок.
            // Раньше массив уходил в throw и превращался в [object Object];
            // посетитель видел «Send failed» при лимите длины. Собираем строку
            // и сохраняем `type` (например `string_too_long`) в тексте.
            detail = Array.isArray(raw)
              ? raw
                  .map((entry: any) =>
                    [entry?.type, entry?.msg].filter(Boolean).join(': ')
                    || JSON.stringify(entry),
                  )
                  .join('; ')
              : String(raw);
            detail = `HTTP ${response.status}: ${detail}`;
          } catch {
            // ignore non-JSON error bodies
          }
          throw new Error(detail);
        }

        this.hideLoading();
        await this.consumeStream(response);
        return;
      } catch (error: any) {
        lastError = error;
        const errorText = String(error?.message || '');
        const hasPartialContent = this.currentStreamContent.trim().length > 0;
        const isRetryable = !hasPartialContent && (
          error instanceof TypeError
          || errorText.includes('fetch')
          || errorText.includes('Failed to fetch')
          || errorText.includes('Stream ended unexpectedly')
        );

        if (!isRetryable || attempt >= 1) {
          this.cleanupAfterStreamError();
          throw error;
        }

        this.cleanupAfterStreamError();
        console.warn(`[Basjoo Widget] Stream attempt ${attempt + 1} failed, retrying...`);
        await new Promise(resolve => window.setTimeout(resolve, 1000));
        this.showLoading();
      }
    }

    throw lastError;
  }

  private async sendMessage(message: string) {
    if (this.isSending) {
      return;
    }

    this.isSending = true;

    // #71: in-flight upload — id для хода ещё нет,
    // send блокируем. Проверка здесь и в
    // click — Enter и карточка тоже зовут метод.
    if (this.uploadsInFlight > 0) {
      this.isSending = false;
      return;
    }

    // #73: `required` prechat — ворота, не декор. Композер скрыт, но карточка
    // или programmatic send не должны обойти видимый gate — refuse в send
    // до submit формы.
    if (this.prechatMode === 'required' && this.prechatIsOpen()) {
      this.isSending = false;
      return;
    }

    this.addMessage({
      role: 'user',
      content: message,
      timestamp: new Date(),
    });
    // #75: посетитель сказал слово — сессия есть,
    // пункты меню становятся доступны.
    this.realTurnCount += 1;
    this.updateVisitorMenuState();

    this.hideLoading();
    this.hideThinkingIndicator();
    this.removeStreamingMessage();
    this.createStreamingMessage(true);

    try {
      await this.sendMessageWithRetry(message);
    } catch (error: any) {
      console.error('[Basjoo Widget] Error sending message:', error);

      let errorMessage = this.getText('sendFailed');
      let consoleHint = '';
      const errorText = String(error?.message || '');

      if (error instanceof TypeError || errorText.includes('fetch')) {
        errorMessage = this.getText('networkError');
        consoleHint = `Request may be blocked by CORS, network connectivity, or an incorrect apiBase. Current apiBase: ${this.config.apiBase || '(not set)'}`;
      } else if (error?.name === 'ORIGIN_NOT_ALLOWED' || errorText.toLowerCase().includes('widget origin not allowed')) {
        errorMessage = this.getText('sendFailed');
        consoleHint = 'Widget request was blocked because the current page origin is not on the allowed domain list.';
      } else if (error?.name === 'identity_mismatch' || errorText.includes('identity_mismatch')) {
        /* #46: агент подписывает visitors, hash не сошёлся — stale или нет `identify()`.
         * Читаемое предложение, не голый 403. */
        errorMessage = this.getText('identityMismatch');
        consoleHint = 'Signed visitor identity rejected: recompute hmac_sha256(identity_secret, email) for the signed-in visitor and pass it to Basjoo.identify({ email, hash }).';
      } else if (errorText.includes('422') || errorText.includes('string_too_long') || errorText.includes('too_long')) {
        /* Отказ валидации: длина — то, что делает visitor. Кап на клиенте, но paste/старый
         * bundle всё ещё долетает. Назвать причину лучше, чем «Send failed». */
        errorMessage = this.getText('messageTooLong');
        consoleHint = `Request rejected by validation (422 string_too_long): message exceeds MAX_MESSAGE_LENGTH=${MAX_MESSAGE_LENGTH}.`;
      } else if (errorText.includes('401')) {
        consoleHint = 'Authentication failed. Please check the agent configuration and public API access.';
      }

      if (!this.config.apiBase) {
        consoleHint = 'apiBase could not be determined. When embedding the widget from a local file, set apiBase explicitly or load the SDK from the target server.';
      }

      if (consoleHint) {
        console.error('[Basjoo Widget]', consoleHint);
      }

      this.showError(errorMessage);
    } finally {
      this.isSending = false;
      // #73: prechat только на ПЕРВОМ ходе. Успех или нет —
      // успех или нет — уже отдали серверу; pending
      // снова липили бы prechat к каждому следующему сообщению.
      this.prechatPending = false;
      // #71: вложения были в том ходе — повторный send
      // не должен тихо снова прикреплять те же файлы.
      this.clearAttachments();
    }
  }

  /** Полная очистка инстанса (DOM, timers, registry). */
  destroy() {
    BasjooWidget.instances = BasjooWidget.instances.filter((instance) => instance !== this);
    this.stopPolling();
    this.stopTitleBlink();
    this.stopOnlineWatcher();
    this.hideThinkingIndicator();
    this.removeStreamingMessage();

    // Abort any active stream request.
    this.abortStream();

    // Remove tracked event listeners.
    if (this.button && this._buttonClickListener) {
      this.button.removeEventListener('click', this._buttonClickListener);
    }
    const closeBtn = this.chatWindow?.querySelector('.basjoo-close') as HTMLElement | null;
    if (closeBtn && this._closeBtnClickListener) {
      closeBtn.removeEventListener('click', this._closeBtnClickListener);
    }
    const sendBtn = this.chatWindow?.querySelector('.basjoo-send') as HTMLButtonElement | null;
    if (sendBtn && this._sendBtnClickListener) {
      sendBtn.removeEventListener('click', this._sendBtnClickListener);
    }
    const input = this.chatWindow?.querySelector('.basjoo-input') as HTMLInputElement | null;
    if (input && this._inputKeypressListener) {
      input.removeEventListener('keypress', this._inputKeypressListener);
    }

    // #43 handoff affordances.
    if (this.headerHumanButton && this._humanBtnClickListener) {
      this.headerHumanButton.removeEventListener('click', this._humanBtnClickListener);
    }
    const continueButton = this.humanNoticeBar?.querySelector(
      '.basjoo-continue-ai'
    ) as HTMLButtonElement | null;
    if (continueButton && this._continueAiClickListener) {
      continueButton.removeEventListener('click', this._continueAiClickListener);
    }
    this.humanNoticeBar = null;
    this.headerHumanButton = null;

    // #75: панель меню и toggle.
    if (this.headerMenuButton && this._menuBtnClickListener) {
      this.headerMenuButton.removeEventListener('click', this._menuBtnClickListener);
    }
    if (this.newChatButton && this._newChatClickListener) {
      this.newChatButton.removeEventListener('click', this._newChatClickListener);
    }
    if (this.endChatButton && this._endChatClickListener) {
      this.endChatButton.removeEventListener('click', this._endChatClickListener);
    }
    if (this._documentClickListener) {
      document.removeEventListener('click', this._documentClickListener);
      this._documentClickListener = null;
    }
    this.headerMenuButton = null;
    this.headerMenu = null;
    this.newChatButton = null;
    this.endChatButton = null;

    // #71: скрепка и скрытый file input.
    const attachBtn = this.chatWindow?.querySelector('.basjoo-attach') as HTMLButtonElement | null;
    if (attachBtn && this._attachBtnClickListener) {
      attachBtn.removeEventListener('click', this._attachBtnClickListener);
    }
    const fileInput = this.chatWindow?.querySelector('.basjoo-file-input') as HTMLInputElement | null;
    if (fileInput && this._attachInputChangeListener) {
      fileInput.removeEventListener('change', this._attachInputChangeListener);
    }
    this.clearAttachments();

    // #73: форма prechat.
    const prechatForm = this.chatWindow?.querySelector('.basjoo-prechat') as HTMLFormElement | null;
    if (prechatForm && this._prechatSubmitListener) {
      prechatForm.removeEventListener('submit', this._prechatSubmitListener);
    }
    const prechatSkip = this.chatWindow?.querySelector('.basjoo-prechat-skip') as HTMLButtonElement | null;
    if (prechatSkip && this._prechatSkipClickListener) {
      prechatSkip.removeEventListener('click', this._prechatSkipClickListener);
    }

    // #40: строки карточек/стартеров уничтожаются с контейнером, но их
    // closure'ы переживают re-render — обнуляем ссылки явно.
    this._cardActionListeners = [];
    this._starterClickListeners = [];
    this.iframeElement = null;
    this.mountTarget = null;

    this.container?.remove();
    const styles = document.getElementById('basjoo-widget-styles');
    styles?.remove();
  }
}

// Глобальный экспорт без `export default`: виджет грузится как classic script, не ESM.
(window as any).BasjooWidget = BasjooWidget;

/**
 * #40: `window.Basjoo` — API хоста: `setContext`, ручной `init`.
 * Plain object: IIFE без module exports.
 *
 * #46: `identify` — hmac на сервере хоста, в браузер только `{ email, hash }`.
 */
(window as any).Basjoo = {
  Widget: BasjooWidget,
  setContext: (context: { before?: string; after?: string } | null) => BasjooWidget.setContext(context),
  identify: (identity: VisitorIdentity | null | undefined) => {
    // Запомнить для ещё не смонтированного виджета, затем fan-out
    // во все live-инстансы (на странице может быть несколько виджетов).
    BasjooWidget.applyIdentity(identity)
  },
  init: (config: WidgetConfig) => {
    const widget = new BasjooWidget(config)
    void widget.init()
    return widget
  },
};

function getSearchParamValue(searchParams: URLSearchParams, keys: readonly string[]): string | null {
  for (const key of keys) {
    const value = searchParams.get(key)
    if (value && value.trim()) {
      return value.trim()
    }
  }
  return null
}

function findAutoInitScript(): HTMLScriptElement | null {
  if (document.currentScript instanceof HTMLScriptElement) {
    return document.currentScript
  }

  const scripts = Array.from(document.querySelectorAll('script[src]')) as HTMLScriptElement[]
  for (let index = scripts.length - 1; index >= 0; index -= 1) {
    const script = scripts[index]
    const src = script.getAttribute('src') || ''
    if (!src.includes('sdk.js')) {
      continue
    }
    try {
      const url = new URL(src, window.location.href)
      if (getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.agentId)) {
        return script
      }
    } catch {
      continue
    }
  }

  return null
}

function getAutoInitConfig(script: HTMLScriptElement): WidgetConfig | null {
  const src = script.getAttribute('src') || script.src
  if (!src) {
    return null
  }

  let url: URL
  try {
    url = new URL(src, window.location.href)
  } catch {
    return null
  }

  const agentId = getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.agentId)
  if (!agentId) {
    return null
  }

  const config: WidgetConfig = { agentId }

  const apiBase = getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.apiBase)
  if (apiBase) {
    config.apiBase = apiBase
  }

  const themeColor = getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.themeColor)
  if (themeColor) {
    config.themeColor = themeColor
  }

  const welcomeMessage = getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.welcomeMessage)
  if (welcomeMessage) {
    config.welcomeMessage = welcomeMessage
  }

  const language = getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.language)
  if (language) {
    config.language = language
  }

  const position = getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.position)
  if (position === 'left' || position === 'right') {
    config.position = position
  }

  const theme = getSearchParamValue(url.searchParams, AUTO_INIT_SCRIPT_PARAM_MAP.theme)
  if (theme === 'light' || theme === 'dark' || theme === 'auto') {
    config.theme = theme
  }

  return config
}

(function bootstrapBasjooWidget() {
  const globalWindow = window as Window & typeof globalThis & {
    __basjooWidgetAutoInitScheduled?: boolean
  }

  // #40: server-rendered loader без `?agent_id=` — без
  // сканирования script'ов: baked config, автозапуск.
  const embedConfig = readEmbedConfig()
  if (embedConfig && typeof embedConfig.agent_id === 'string' && embedConfig.agent_id) {
    if (globalWindow.__basjooWidgetAutoInitScheduled) {
      return
    }
    globalWindow.__basjooWidgetAutoInitScheduled = true

    const startFromEmbed = () => {
      void new BasjooWidget({ agentId: embedConfig.agent_id! }).init()
    }
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', startFromEmbed, { once: true })
      return
    }
    startFromEmbed()
    return
  }

  const script = findAutoInitScript()
  if (!script) {
    return
  }

  const config = getAutoInitConfig(script)
  if (!config) {
    return
  }

  if (globalWindow.__basjooWidgetAutoInitScheduled) {
    return
  }
  globalWindow.__basjooWidgetAutoInitScheduled = true

  const start = () => {
    void new BasjooWidget(config).init()
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', start, { once: true })
    return
  }

  start()
})()
