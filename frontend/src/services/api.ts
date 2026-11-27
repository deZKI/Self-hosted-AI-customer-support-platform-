/**
 * Клиент API для эндпоинтов v1.
 */
import { API_BASE_URL } from "../lib/env";

export interface ChatRequest {
	agent_id: string;
	message: string;
	locale?: string;
	session_id?: string;
	params?: {
		temperature?: number;
		max_tokens?: number;
	};
	/**
	 * #66: признак «админ тестирует в Playground». Бэкенд учитывает его только
	 * при bearer-токене админа — это подсказка, не право; Playground может
	 * всегда слать. Агент без API-ключа на preview-ходе идёт по keyword,
	 * независимо от `fallback_mode`.
	 */
	preview?: boolean;
}

export interface UsageInfo {
	prompt_tokens: number;
	completion_tokens: number;
	total_tokens: number;
}

export interface ChatResponse {
	reply: string;
	sources: Source[];
	usage?: UsageInfo;
	session_id?: string;
	message_id?: number;
	taken_over?: boolean;
	/**
	 * #43: кто отвечает дальше. `taken_over` ⇒ `human`.
	 * #60: `scripted` — ответ из FAQ по ключевым словам, без модели.
	 * 3a: `rate_limited` — ход отклонён лимитом в минуту;
	 * `reply` — текст лимита, не ответ.
	 */
	mode?: "ai" | "human" | "scripted" | "rate_limited";
	no_answer_reason?: string | null;
	/** #60: что сработало для `scripted` — пока всегда `keyword`. */
	matched_by?: string | null;
}

export interface StreamDoneMeta {
	message_id: number | null;
	session_id?: string;
	usage?: UsageInfo | null;
	taken_over?: boolean;
	/**
	 * #43: кто отвечает дальше. `taken_over` ⇒ `human`.
	 * #60: `scripted` — ответ из FAQ по ключевым словам, без модели.
	 * 3a: `rate_limited` — ход отклонён лимитом в минуту.
	 */
	mode?: "ai" | "human" | "scripted" | "rate_limited";
	/** #43: машинный код, почему бот молчал. */
	no_answer_reason?: string | null;
	/** #60: что сработало для `scripted` — пока всегда `keyword`. */
	matched_by?: string | null;
}

export interface Source {
	/** `qa` — кураторская пара; без url и filename. */
	type: "url" | "file" | "qa";
	title?: string;
	url?: string;
	filename?: string;
	snippet?: string;
	question?: string;
	id?: string;
}

export type ProviderType =
	| "openai"
	| "openai_native"
	| "google"
	| "anthropic"
	| "xai"
	| "openrouter"
	| "zai"
	| "deepseek"
	| "volcengine"
	| "tencentcloud"
	| "moonshot"
	| "aliyun_bailian"
	| "siliconflow"
	| "yandex";

export type EmbeddingProvider =
	| "jina"
	| "siliconflow"
	| "custom"
	| "local";

/**
 * #62/#60 — источник ответа, если модель не справилась. Два значения:
 * fallback-модель (#44) снята, `llm` и `llm_then_keyword` читаются как `off`.
 * Совпадает с `Literal["off", "keyword"]` в `backend/api/v1/schemas.py`
 * (типы `AgentConfig` / `AgentUpdateRequest`).
 */
export type FallbackMode = "off" | "keyword";

/**
 * #73 — политика prechat-формы в настройках агента.
 * `off` — без формы, `optional` — можно пропустить, `required` — композер
 * скрыт до отправки. Совпадает с литералом бэкенда.
 */
export type PrechatMode = "off" | "optional" | "required";

export interface Agent {
	id: string;
	workspace_id?: number;
	name: string;
	description?: string;
	avatar?: string | null;
	system_prompt: string;
	/** Факты оператора важнее извлечённых чанков (#39). */
	fixed_facts?: string | null;
	/** Расписание (#43): `{"timezone": IANA, "schedule": [{"day": 0-6, "start": min, "end": min}]}`. */
	business_hours?: BusinessHoursPayload | null;
	/** Текст виджета вне рабочих часов (#43). */
	away_message?: string | null;
	/**
	 * #60 — что отвечает, если модель не может: `off` (сразу restricted_reply)
	 * или `keyword` (сначала пары Q&A по ключам).
	 * Поле `AgentConfig.fallback_mode` / `AgentUpdateRequest.fallback_mode`.
	 */
	fallback_mode?: FallbackMode;
	/**
	 * #41/#73 — политика prechat виджета. Совпадает с
	 * `Literal["off", "optional", "required"]` в
	 * Поля `AgentConfig.prechat_mode` / `AgentUpdateRequest.prechat_mode`.
	 */
	prechat_mode?: PrechatMode;
	/**
	 * #41/#73 — строка раскрытия ИИ от оператора, виджет показывает дословно
	 * до первой отправки. `null`/пусто — сброс. Поле `ai_disclosure` в схемах.
	 */
	ai_disclosure?: string | null;
	/** #40: regex по `location.pathname`; совпадение — виджет не рендерится. */
	excluded_paths?: string[] | null;
	/** #40: режим — bubble | inline | iframe. */
	display_mode?: "bubble" | "inline" | "iframe" | null;
	/** #40: CSS-селектор монтирования для inline/iframe. */
	inline_container?: string | null;
	/** #40: `[{label, action, value, path}]` — `path` ограничивает стартер страницей. */
	starters?: WidgetStarter[] | null;
	/** #40: карточки входа — `[{logo, heading, text, chat|kb_search|form}]`. */
	widget_cards?: WidgetCard[] | null;
	/** #40: доля посетителей с виджетом (0–100). */
	traffic_percentage?: number | null;
	/** #47: HTTPS-эндпоинт для подписанных событий. */
	webhook_url?: string | null;
	/** #47: только запись — новое значение заменяет сохранённый секрет. */
	webhook_secret?: string;
	/** #47: есть ли сохранённый секрет подписи (сам секрет не отдаётся). */
	webhook_secret_set?: boolean;
	model: string;
	temperature: number;
	max_tokens: number;
	api_format?: "openai" | "openai_compatible" | "anthropic" | "google";
	api_key?: string;
	api_key_set?: boolean;
	api_key_masked?: string;
	api_base?: string;
	provider_type?: ProviderType;
	azure_endpoint?: string;
	azure_deployment_name?: string;
	azure_api_version?: string;
	anthropic_version?: string;
	google_project_id?: string;
	google_region?: string;
	provider_config?: Record<string, string | number | boolean>;
	kb_id?: string | null;
	kb_name?: string | null;
	kb_status?: string | null;
	crawl_max_depth?: number;
	crawl_max_pages?: number;
	top_k: number;
	similarity_threshold: number;
	enable_context: boolean;
	enable_auto_fetch?: boolean;
	url_fetch_interval_days?: number;
	rate_limit_per_minute?: number;
	rate_limit_per_hour?: number;
	restricted_reply?: string;
	last_error_code?: string | null;
	last_error_message?: string | null;
	last_error_at?: string | null;
	persona_type?: string;
	widget_title?: string;
	widget_color?: string;
	welcome_message?: string;
	history_days?: number;
	allowed_widget_origins?: string[] | null;
	is_active: boolean;
	deleted_at?: string | null;
	purge_after?: string | null;
	status?: "active" | "inactive" | "deleted";
	url_count?: number;
	file_count?: number;
	active_session_count?: number;
	/** Уникальные посетители с сессией; нет в старых ответах. */
	visitor_count?: number;
	created_at: string;
	updated_at?: string;
}

/** JSON рабочих часов, контракт C6 (#43). */
export interface BusinessHoursPayload {
	timezone: string;
	schedule: Array<{ day: number; start: number; end: number }>;
}

/** #40: чип-стартер. `path` — опциональный regex страницы. */
export interface WidgetStarter {
	label: string;
	action: "message" | "link";
	/** Текст для `message`, URL для `link`. */
	value?: string;
	url?: string;
	path?: string;
}

/** #40: одна карточка входного экрана. */
export interface WidgetCard {
	logo?: string;
	heading?: string;
	text?: string;
	chat?: string;
	kb_search?: string;
	form?: string;
}

/** Жизненный цикл БЗ, как `KnowledgeBase.status`. */
export type KbStatus = "active" | "resetting" | "processing" | "error";

/** Краткая ссылка на агента в деталях БЗ. */
export interface KbAgentRef {
	id: string;
	name: string;
}

/** БЗ воркспейса: конфиг и счётчики документов/чанков. */
export interface KnowledgeBaseDetail {
	id: string;
	name: string;
	workspace_id?: number;
	embedding_provider: EmbeddingProvider;
	embedding_model: string;
	embedding_base_url: string | null;
	embedding_batch_size: number;
	embedding_dimension: number | null;
	chunk_size: number;
	chunk_overlap: number;
	status: KbStatus;
	is_locked: boolean;
	error_message: string | null;
	document_count: number;
	ready_document_count: number;
	total_chunks: number;
	bound_agent: KbAgentRef | null;
	created_at?: string | null;
}

/** Тело `POST /api/v1/knowledge-bases`. Ключ проверяется до сохранения. */
export interface KnowledgeBaseCreateInput {
	name: string;
	embedding_provider: EmbeddingProvider;
	embedding_model: string;
	embedding_base_url?: string | null;
	embedding_api_key: string;
	embedding_batch_size?: number;
	chunk_size?: number;
	chunk_overlap?: number;
}

/** Тело `PATCH .../{id}` — только не-embedding поля. */
export interface KnowledgeBaseUpdateInput {
	name?: string;
	chunk_size?: number;
	chunk_overlap?: number;
}

/** Тело `POST .../{id}/reset`. */
export interface KnowledgeBaseResetInput {
	embedding_provider: EmbeddingProvider;
	embedding_model: string;
	embedding_base_url?: string | null;
	embedding_api_key?: string;
	embedding_batch_size?: number;
}

/** Тело `POST .../test-embedding`. */
export interface EmbeddingTestInput {
	embedding_provider: EmbeddingProvider;
	embedding_model: string;
	embedding_base_url?: string | null;
	embedding_api_key: string;
}

/** Результат проверки провайдера эмбеддингов. */
export interface EmbeddingTestResult {
	success: boolean;
	dimension: number | null;
	message: string;
}

/** Производный статус БЗ для агента. */
export interface KbStatusPayload {
	agent_id: string;
	kb_id: string | null;
	kb_setup_completed: boolean;
	kb: {
		id: string;
		name: string;
		embedding_provider: EmbeddingProvider;
		embedding_model: string;
		status: KbStatus;
	} | null;
}

export interface AgentMember {
	id: number;
	email: string;
	name: string;
	is_active: boolean;
	role: string;
	member_role: "admin" | "support";
}

export interface AgentMemberCreateInput {
	email: string;
	name?: string;
	password?: string;
	role: "admin" | "support";
}

export interface URLSource {
	id: number;
	url: string;
	normalized_url: string;
	status: "pending" | "fetching" | "success" | "failed";
	title?: string;
	last_fetch_at?: string;
	is_indexed: boolean;
	created_at: string;
	updated_at?: string;
	// Диагностика индексации БЗ
	indexing_status?: "pending" | "processing" | "ready" | "error";
	indexing_error?: string;
	last_error?: string;
}

export interface URLListResponse {
	urls: URLSource[];
	total: number;
	quota: { used: number; max: number };
	job_id?: string;
	auto_fetch_queued?: boolean;
	last_fetch_at?: string;
	is_indexed: boolean;
	created_at: string;
	updated_at?: string;
}

/** Ответ `POST .../urls:clear_all` и `files:clear_all`. */
export interface KbClearResponse {
	success?: boolean;
	message?: string;
	deleted_count?: number;
}

/** Ответ `POST .../urls:refetch`. */
export interface KbUrlRefetchResponse {
	job_id: string;
	status: string;
	message: string;
}

/** Ответ `POST .../urls:cancel`. */
export interface KbUrlCancelResponse {
	cancelled: number;
	task_ids: string[];
	message: string;
}

/** Ответ `POST .../urls:crawl_site`. */
export interface KbSiteCrawlResponse {
	job_id: string;
	status: string;
	discovered: number;
	created: number;
	message: string;
}

/** Ответ `POST .../files:upload`. */
export interface KbFileUploadResponse {
	uploaded: number;
	failed: number;
	files: FileItem[];
	errors: string[];
}

/** Ответ `POST .../index:rebuild`. */
export interface KbIndexRebuildResponse {
	job_id: string;
	status: string;
	message: string;
}

/** Ответ `GET .../index:status`. */
export interface KbIndexStatusResponse {
	kb_id: string;
	job_id?: string | null;
	status: string;
	result?: Record<string, unknown> | null;
}

/** Ответ `GET .../sources:summary`. */
export interface KbSourcesSummaryResponse {
	urls: {
		total: number;
		indexed: number;
		pending: number;
		total_size_kb: number;
	};
	files: {
		total: number;
		ready: number;
		processing: number;
		total_size_kb: number;
	};
	has_pending: boolean;
}

export interface FileItem {
	id: string;
	filename: string;
	file_type: string;
	file_size: number;
	status: "ready" | "processing" | "uploading" | "pending" | "failed";
	created_at: string;
	updated_at?: string;
	// Ошибка обработки (локализовано, безопасно для клиента)
	error_message?: string;
	/** #47: исходная причина upstream дословно (`401 Unauthorized from ...`).
	 *  Не переводится; в строке — основная линия, под ней `error_message`. */
	error_detail?: string | null;
	/** #47 двухфазная загрузка: текущая фаза ingest. */
	processing_stage?: string | null;
}

/**
 * Лимиты хранения и злоупотреблений. #62 убрал дневную квоту сообщений:
 * `QuotaInfo` больше не отдаёт `max_messages_per_day`,
 * `used_messages_today`, `remaining_messages_today` — в типах не объявляем.
 */
export interface Quota {
	max_agents: number;
	max_urls: number;
	max_files: number;
	max_total_text_mb: number;
	used_agents: number;
	used_urls: number;
	used_files: number;
	used_total_text_mb: number;
	remaining_urls: number;
	remaining_files: number;
}

export interface AgentCreateInput {
	name: string;
	description?: string;
	system_prompt?: string;
	persona_type?: string;
	widget_title?: string;
	welcome_message?: string;
}

/**
 * Кураторская пара вопрос/ответ (#39). В БЗ и отдельной коллекции;
 * попадание важнее обычного чанка без переиндексации.
 */
export interface QaItem {
	id: string;
	kb_id: string;
	question: string;
	answer: string;
	enabled: boolean;
	hits: number;
	last_hit_at?: string | null;
	/** manual | revise | unanswered — происхождение пары. */
	source: string;
	source_message_id?: number | null;
	/**
	 * #60 — триггеры keyword-fallback без LLM, нормализованы бэкендом.
	 * Пусто — пара доступна только семантически.
	 */
	keywords?: string[];
	created_at?: string | null;
	updated_at?: string | null;
}

export interface QaItemListResponse {
	items: QaItem[];
	total: number;
}

export interface QaItemCreateInput {
	question: string;
	answer: string;
	keywords?: string[];
}

export interface QaItemUpdateInput {
	question?: string;
	answer?: string;
	enabled?: boolean;
	/** Не передавать — не трогать триггеры; `[]` — очистить. */
	keywords?: string[];
}

/** #60 — что отдаст keyword-путь для сообщения (тестер). */
export interface QaMatchResponse {
	matched: QaItem | null;
	score: number | null;
	matched_keywords: string[];
}

export interface QaImportPair {
	question: string;
	answer: string;
}

export interface QaImportResponse {
	created: number;
	skipped: number;
}

export interface ReviseAnswerResponse {
	qa_item: QaItem;
	/** true, если исправлена существующая пара с тем же вопросом. */
	replaced: boolean;
}

export interface QaFromMessageResponse {
	qa_item: QaItem;
}

/**
 * Строка очереди без ответа (#42). `question` — реплика посетителя,
 * `occurrences` — сколько раз тот же нормализованный вопрос помечен без ответа.
 */
export interface UnansweredItem {
	message_id: number;
	session_id: string;
	question: string;
	answer: string;
	/** null — нет сигнала retrieval; показывать тире, не 0%. */
	confidence: number | null;
	created_at?: string | null;
	occurrences: number;
}

export interface UnansweredList {
	items: UnansweredItem[];
	total: number;
}

/**
 * #45: плитка дашборда. `delta_kind` — как читать дельту:
 * `none` — не с чем сравнивать, `new` — метрики раньше не было (не %).
 * `window_label` — окно сравнения словами; плитка не бывает «голым числом».
 */
export type DeltaKind = "none" | "new" | "pct";

export interface AnalyticsTile {
	value: number;
	previous: number;
	delta: number;
	/** null, если дельта не в процентах (`delta_kind` ≠ `pct`). */
	delta_pct: number | null;
	delta_kind: DeltaKind;
	/** Например: "vs previous 7 days" / "к предыдущим 7 дням". */
	window_label: string;
}

export interface AnalyticsWindow {
	from: string;
	to: string;
	previous_from: string;
	previous_to: string;
	days: number;
	label: string;
}

export interface AnalyticsFunnel {
	opens: number;
	conversations: number;
	leads: number;
	conversation_rate: number;
	lead_rate: number;
}

export interface OutcomeSplit {
	resolved: number;
	abandoned: number;
	escalated: number;
	"no-answer": number;
	total: number;
	classified: number;
	unclassified: number;
}

/** Ссылка на очередь триажа #42, не копия. */
export interface TopUnansweredItem {
	/** Группировка нормализатором очереди — согласованность с UI. */
	question: string;
	occurrences: number;
	/** Координаты очереди: deep-link и «добавить в Q&A». */
	message_id: number | null;
	last_seen?: string | null;
}

export interface AnalyticsOverview {
	range: AnalyticsRange;
	window: AnalyticsWindow;
	tiles: Record<AnalyticsTileName, AnalyticsTile>;
	funnel: AnalyticsFunnel;
	outcome_split: OutcomeSplit;
	top_unanswered: TopUnansweredItem[];
}

export type AnalyticsRange = "24h" | "7d" | "30d" | "90d";

export type AnalyticsTileName =
	| "sessions"
	| "messages"
	| "ai_replies"
	| "visitors"
	| "leads"
	| "handoffs"
	| "unanswered"
	| "negative_feedback"
	| "positive_feedback_rate";

export interface AnalyticsQuery {
	range?: AnalyticsRange;
	agent_id?: string;
}

export interface UnansweredQuery {
	/** ISO-8601; по умолчанию бэкенд — 30 дней назад. */
	since?: string;
	agent_id?: string;
	skip?: number;
	limit?: number;
}

/**
 * Шаг процедуры. `requires_action` — возможность канала (`link`, `form`…);
 * если действие недоступно, процедура пропускается — значение должно round-trip.
 */
export interface ProcedureStep {
	text: string;
	requires_action?: string | null;
}

export interface Procedure {
	id: string;
	agent_id: string;
	name: string;
	steps: ProcedureStep[];
	enabled: boolean;
	created_at?: string | null;
	updated_at?: string | null;
}

export interface ProcedureListResponse {
	items: Procedure[];
	total: number;
}

export interface ProcedureCreateInput {
	name: string;
	steps: ProcedureStep[];
	enabled?: boolean;
}

export interface ProcedureUpdateInput {
	name?: string;
	steps?: ProcedureStep[];
	enabled?: boolean;
}

export interface FixedFactsResponse {
	fixed_facts?: string | null;
}

export interface DeleteResult {
	deleted: boolean;
	id: string;
}

/**
 * #46: что удалила one-click очистка посетителя.
 *
 * Консоль показывает оператору счётчики («удалено 2 сессии, 6 сообщений»),
 * а не голое «готово»: при GDPR-запросе главный вопрос — «точно ли стёрлось всё?».
 */
export interface VisitorDeletionCounts {
	sessions: number;
	messages: number;
	leads: number;
	/** Сообщения с оценкой 👍/👎 (#41). */
	feedback: number;
}

export interface VisitorDeletionResult {
	success: boolean;
	visitor_id: string;
	deleted: VisitorDeletionCounts;
	total: number;
}

/**
 * #72 — лид из `GET /api/v1/admin/leads`.
 *
 * Как `LeadPayload` в schemas: опциональные поля действительно опциональны
 * (prechat — имя/email, offline — телефон/сообщение).
 */
export interface Lead {
	id: string;
	agent_id: string;
	/** Публичный session id (не id строки), если лид из чата. */
	session_id?: string | null;
	name?: string | null;
	email?: string | null;
	phone?: string | null;
	message?: string | null;
	/** Источник лида: `offline-form` | `prechat` | `trigger` | `manual`. */
	source: string;
	page_url?: string | null;
	contacted: boolean;
	contacted_at?: string | null;
	created_at?: string | null;
	updated_at?: string | null;
}

/** `GET /api/v1/admin/leads` — тело и счётчик очереди в заголовке. */
export interface LeadListResponse {
	items: Lead[];
	total: number;
	/** Строки в том же scope без обработки (`contacted === false`). */
	uncontacted: number;
}

/**
 * #74 — макрос из `/api/v1/admin/macros`. Как `MacroPayload` в schemas.
 */
export interface Macro {
	id: string;
	workspace_id?: number | null;
	name: string;
	body: string;
	created_by?: number | null;
	created_at?: string | null;
	updated_at?: string | null;
}

/** Ответ `GET /api/v1/admin/macros`. */
export interface MacroListResponse {
	items: Macro[];
	total: number;
}

/** Тело `POST /api/v1/admin/macros` (оба поля обязательны). */
export interface MacroCreateInput {
	name: string;
	body: string;
}

/** Тело `PATCH .../{id}` — меняются только переданные поля. */
export interface MacroUpdateInput {
	name?: string;
	body?: string;
}

/**
 * Лимиты макросов из `MACRO_*_MAX_LENGTH` в schemas. API — 422 при превышении;
 * консоль обрезает ввод на клиенте теми же числами.
 */
export const MACRO_NAME_MAX_LENGTH = 200;
export const MACRO_BODY_MAX_LENGTH = 2500;

/**
 * #74 — контекст подстановки макроса на момент вставки. Все поля опциональны:
 * без контакта посетителя `{{visitor.name}}` не заполнится.
 */
export interface MacroVariableContext {
	visitorName?: string | null;
	visitorEmail?: string | null;
	operatorName?: string | null;
	sessionId?: string | null;
}

/**
 * `{{name}}` или `{{name | fallback}}`. Fallback после `|` — дословно (без крайних пробелов).
 */
const MACRO_VARIABLE_PATTERN =
	/\{\{\s*([a-zA-Z0-9_.]+)\s*(?:\|\s*([^}]*?)\s*)?\}\}/g;

/**
 * #74 — подстановка в тело макроса **при вставке**.
 *
 * Контракт (#74 UI), переменные:
 *   - шаблоны `{{visitor.name}}`, `{{visitor.email}}`, `{{operator.name}}`,
 *     `{{session.id}}` — из `context`;
 *   - `{{x | fallback}}` — fallback, если `x` пуст;
 *   - без значения и fallback остаётся `{{x}}` — оператор видит незаполненное;
 *   - остальное без изменений.
 *
 * Результат — plain text в композер, не chip.
 */
export function substituteMacroVariables(
	body: string,
	context: MacroVariableContext,
): string {
	if (!body) return "";
	const values: Record<string, string> = {
		"visitor.name": (context.visitorName ?? "").trim(),
		"visitor.email": (context.visitorEmail ?? "").trim(),
		"operator.name": (context.operatorName ?? "").trim(),
		"session.id": (context.sessionId ?? "").trim(),
	};

	return body.replace(
		MACRO_VARIABLE_PATTERN,
		(match: string, name: string, fallback?: string): string => {
			const value = values[name];
			if (value) return value;
			if (fallback !== undefined) return fallback;
			// Нечего подставить — оставляем литерал для оператора.
			return match;
		},
	);
}

export async function parseErrorResponse(response: Response): Promise<string> {
	const contentType = (
		response.headers.get("content-type") || ""
	).toLowerCase();

	if (contentType.includes("application/json")) {
		const data = await response.json().catch(() => null);
		if (data?.detail) {
			if (typeof data.detail === "string") return data.detail;
			if (Array.isArray(data.detail)) {
				const messages = data.detail
					.map((e: { msg?: string; message?: string }) => e.msg || e.message)
					.filter(Boolean);
				if (messages.length) return messages.join("; ");
			}
			return JSON.stringify(data.detail);
		}
		if (data?.message) return data.message;
	}

	const text = await response.text().catch(() => "");
	const statusLabel = `${response.status} ${response.statusText || "Request failed"}`;
	if (text.trim()) {
		return `${statusLabel}: ${text.trim().slice(0, 500)}`;
	}
	return statusLabel;
}

class APIService {
	private baseUrl: string;
	private selectedAgentStorageKey = "basjoo_selected_agent_id";

	constructor(baseUrl: string = API_BASE_URL) {
		this.baseUrl = baseUrl;
	}

	private getLocale(): string {
		const stored = localStorage.getItem("basjoo_locale");
		if (stored === "en-US" || stored === "ru-RU") {
			return stored;
		}
		return "ru-RU";
	}

	private getStreamBaseUrl(): string {
		if (this.baseUrl) {
			return this.baseUrl;
		}

		if (typeof window === "undefined") {
			return this.baseUrl;
		}

		const { protocol, hostname, port } = window.location;
		const isFrontendDevPort = port === "3000";

		if ((protocol === "http:" || protocol === "https:") && isFrontendDevPort) {
			return `${protocol}//${hostname}:8000`;
		}

		return this.baseUrl;
	}

	getSelectedAgentId(): string | null {
		if (typeof window === "undefined") return null;
		return localStorage.getItem(this.selectedAgentStorageKey);
	}

	setSelectedAgentId(agentId: string) {
		if (typeof window === "undefined") return;
		localStorage.setItem(this.selectedAgentStorageKey, agentId);
		window.dispatchEvent(
			new CustomEvent("basjoo-agent-changed", { detail: { agentId } }),
		);
	}

	clearSelectedAgentId() {
		if (typeof window === "undefined") return;
		localStorage.removeItem(this.selectedAgentStorageKey);
		window.dispatchEvent(
			new CustomEvent("basjoo-agent-changed", { detail: { agentId: null } }),
		);
	}

	private async request<T>(
		endpoint: string,
		options: RequestInit = {},
	): Promise<T> {
		// Параметр locale в URL
		const url = new URL(`${this.baseUrl}${endpoint}`, window.location.origin);
		url.searchParams.set("locale", this.getLocale());

		const token = localStorage.getItem("token");

		const response = await fetch(url.toString(), {
			...options,
			headers: {
				"Content-Type": "application/json",
				...(token ? { Authorization: `Bearer ${token}` } : {}),
				...options.headers,
			},
		});

		if (!response.ok) {
			const errorMessage = await parseErrorResponse(response);
			console.error(`API Error: ${errorMessage}`, {
				status: response.status,
				endpoint,
				url,
			});
			throw new Error(errorMessage);
		}

		// Ответ 204 без тела
		if (response.status === 204) {
			return undefined as T;
		}

		const contentType = (
			response.headers.get("content-type") || ""
		).toLowerCase();
		if (!contentType.includes("application/json")) {
			throw new Error(
				`Expected JSON response but received ${contentType || "unknown content type"}`,
			);
		}

		return response.json();
	}

	async checkHealth(): Promise<{ status: string }> {
		try {
			const result = await this.request<{ status: string }>("/health");
			return result;
		} catch (error) {
			console.error("Health check failed:", error);
			throw new Error(
				"Backend service is not accessible. Please check if the backend is running.",
			);
		}
	}

	// Чат
	async chat(request: ChatRequest): Promise<ChatResponse> {
		// locale в теле, не перезаписываем, если уже задан
		const chatRequest = {
			...request,
			locale: request.locale || this.getLocale(),
		};
		return this.request<ChatResponse>("/api/v1/chat", {
			method: "POST",
			body: JSON.stringify(chatRequest),
		});
	}

	async streamChat(
		request: ChatRequest,
		callbacks: {
			onSources: (sources: Source[]) => void;
			onContent: (chunk: string) => void;
			onDone: (meta: StreamDoneMeta) => void;
			onError: (error: string) => void;
			onThinking?: (elapsed: number) => void;
			onThinkingDone?: () => void;
		},
		options?: {
			signal?: AbortSignal;
		},
	): Promise<void> {
		const chatRequest = {
			...request,
			locale: request.locale || this.getLocale(),
		};

		const streamBaseUrl = this.getStreamBaseUrl();
		const url = new URL(
			`${streamBaseUrl}/api/v1/chat/stream`,
			window.location.origin,
		);
		url.searchParams.set("locale", this.getLocale());

		const token = localStorage.getItem("token");

		const response = await fetch(url.toString(), {
			method: "POST",
			headers: {
				"Content-Type": "application/json",
				Accept: "text/event-stream",
				...(token ? { Authorization: `Bearer ${token}` } : {}),
			},
			body: JSON.stringify(chatRequest),
			signal: options?.signal,
		});

		if (!response.ok) {
			const message = await parseErrorResponse(response);
			throw new Error(message || "Stream request failed");
		}

		if (!response.body) {
			throw new Error("Streaming response body is unavailable");
		}

		const reader = response.body.getReader();
		const decoder = new TextDecoder();
		let buffer = "";
		let streamEnded = false;

		const processEvent = async (rawEvent: string) => {
			if (!rawEvent.trim()) {
				return;
			}

			let eventName = "message";
			const dataLines: string[] = [];

			for (const line of rawEvent.split("\n")) {
				if (line.startsWith("event:")) {
					eventName = line.slice(6).trim();
				} else if (line.startsWith("data:")) {
					dataLines.push(line.slice(5).trimStart());
				}
			}

			if (dataLines.length === 0) {
				return;
			}

			const payload = JSON.parse(dataLines.join("\n"));

			switch (eventName) {
				case "sources":
					callbacks.onSources(
						Array.isArray(payload.sources) ? payload.sources : [],
					);
					break;
				case "thinking":
					callbacks.onThinking?.(
						typeof payload.elapsed === "number" ? payload.elapsed : 0,
					);
					break;
				case "thinking_done":
					callbacks.onThinkingDone?.();
					break;
				case "content":
					callbacks.onContent(
						typeof payload.content === "string" ? payload.content : "",
					);
					break;
				case "done":
					streamEnded = true;
					callbacks.onDone(payload as StreamDoneMeta);
					break;
				case "error":
					streamEnded = true;
					callbacks.onError(
						typeof payload.error === "string" ? payload.error : "Stream failed",
					);
					break;
				default:
					break;
			}
		};

		const findEventDelimiter = (): { index: number; length: number } | null => {
			const crlfIndex = buffer.indexOf("\r\n\r\n");
			const lfIndex = buffer.indexOf("\n\n");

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

		try {
			while (!streamEnded) {
				let timeoutId: number | null = null;
				const { done, value } = await Promise.race([
					reader.read(),
					new Promise<ReadableStreamReadResult<Uint8Array>>((_, reject) => {
						timeoutId = window.setTimeout(
							() => reject(new Error("Stream read timeout")),
							streamReadTimeout,
						);
					}),
				]);
				if (timeoutId !== null) clearTimeout(timeoutId as number);

				buffer += decoder.decode(value || new Uint8Array(), { stream: !done });

				let delimiter = findEventDelimiter();
				while (delimiter) {
					const rawEvent = buffer.slice(0, delimiter.index);
					buffer = buffer.slice(delimiter.index + delimiter.length);
					await processEvent(rawEvent.replace(/\r\n/g, "\n"));
					if (streamEnded) {
						break;
					}
					delimiter = findEventDelimiter();
				}

				if (done) {
					break;
				}
			}

			if (!streamEnded) {
				if (buffer.trim()) {
					await processEvent(buffer);
				}
				if (!streamEnded) {
					throw new Error("Stream ended unexpectedly");
				}
			}
		} finally {
			reader.releaseLock();
		}
	}

	// Агенты
	async listAgents(): Promise<{ agents: Agent[]; total: number }> {
		return this.request<{ agents: Agent[]; total: number }>("/api/v1/agents");
	}

	async createAgent(input: AgentCreateInput): Promise<Agent> {
		const agent = await this.request<Agent>("/api/v1/agents", {
			method: "POST",
			body: JSON.stringify(input),
		});
		this.setSelectedAgentId(agent.id);
		return agent;
	}

	async deleteAgent(
		agentId: string,
	): Promise<{ success: boolean; deleted_at?: string; purge_after?: string }> {
		const result = await this.request<{
			success: boolean;
			deleted_at?: string;
			purge_after?: string;
		}>(`/api/v1/agents/${agentId}`, {
			method: "DELETE",
		});

		if (this.getSelectedAgentId() === agentId) {
			this.clearSelectedAgentId();
		}

		return result;
	}

	async pauseAgent(agentId: string): Promise<Agent> {
		return this.request<Agent>(`/api/v1/agents/${agentId}:pause`, {
			method: "POST",
		});
	}

	async resumeAgent(agentId: string): Promise<Agent> {
		return this.request<Agent>(`/api/v1/agents/${agentId}:resume`, {
			method: "POST",
		});
	}

	async restoreAgent(agentId: string): Promise<Agent> {
		const agent = await this.request<Agent>(
			`/api/v1/agents/${agentId}:restore`,
			{
				method: "POST",
			},
		);
		this.setSelectedAgentId(agent.id);
		return agent;
	}

	async listAgentMembers(
		agentId: string,
	): Promise<{ members: AgentMember[]; total: number }> {
		return this.request<{ members: AgentMember[]; total: number }>(
			`/api/v1/agents/${agentId}/members`,
		);
	}

	async createAgentMember(
		agentId: string,
		input: AgentMemberCreateInput,
	): Promise<AgentMember> {
		return this.request<AgentMember>(`/api/v1/agents/${agentId}/members`, {
			method: "POST",
			body: JSON.stringify(input),
		});
	}

	async deleteAgentMember(
		agentId: string,
		adminId: number,
	): Promise<{ success: boolean }> {
		return this.request<{ success: boolean }>(
			`/api/v1/agents/${agentId}/members/${adminId}`,
			{
				method: "DELETE",
			},
		);
	}

	async getDefaultAgent(): Promise<Agent> {
		const selectedAgentId = this.getSelectedAgentId();
		if (selectedAgentId) {
			try {
				return await this.getAgent(selectedAgentId);
			} catch (error) {
				this.clearSelectedAgentId();
			}
		}
		return this.request<Agent>("/api/v1/agent:default");
	}

	async getAgent(agentId: string): Promise<Agent> {
		return this.request<Agent>(`/api/v1/agent?agent_id=${agentId}`);
	}

	async updateAgent(agentId: string, updates: Partial<Agent>): Promise<Agent> {
		return this.request<Agent>(`/api/v1/agent?agent_id=${agentId}`, {
			method: "PUT",
			body: JSON.stringify(updates),
		});
	}

	async clearAgentError(agentId: string): Promise<{ success: boolean }> {
		return this.request<{ success: boolean }>(
			`/api/v1/agent:clear-error?agent_id=${agentId}`,
			{
				method: "POST",
			},
		);
	}

	async getQuota(agentId: string): Promise<Quota> {
		return this.request<Quota>(`/api/v1/quota?agent_id=${agentId}`);
	}

	/**
	 * #40: публичный адрес сервера.
	 *
	 * Snippet нельзя собирать из `window.location.origin` — с localhost
	 * уйдёт localhost. API отдаёт forwarded host, тег корректен везде.
	 */
	async getPublicOrigin(agentId: string): Promise<string | null> {
		try {
			const payload = await this.request<{ api_base?: string }>(
				`/api/v1/config:public?agent_id=${encodeURIComponent(agentId)}`,
			);
			const origin = payload?.api_base?.trim();
			return origin ? origin.replace(/\/$/, "") : null;
		} catch {
			return null;
		}
	}

	// Базы знаний (воркспейс, без привязки к агенту в пути)
	async kbStatus(agentId: string): Promise<KbStatusPayload> {
		return this.request<KbStatusPayload>(
			`/api/v1/agent:kb-status?agent_id=${agentId}`,
		);
	}

	async listKnowledgeBases(): Promise<{
		knowledge_bases: KnowledgeBaseDetail[];
		total: number;
	}> {
		return this.request<{
			knowledge_bases: KnowledgeBaseDetail[];
			total: number;
		}>("/api/v1/knowledge-bases");
	}

	async createKnowledgeBase(
		input: KnowledgeBaseCreateInput,
	): Promise<KnowledgeBaseDetail> {
		return this.request<KnowledgeBaseDetail>("/api/v1/knowledge-bases", {
			method: "POST",
			body: JSON.stringify(input),
		});
	}

	async getKnowledgeBase(kbId: string): Promise<KnowledgeBaseDetail> {
		return this.request<KnowledgeBaseDetail>(
			`/api/v1/knowledge-bases/${kbId}`,
		);
	}

	async updateKnowledgeBase(
		kbId: string,
		input: KnowledgeBaseUpdateInput,
	): Promise<KnowledgeBaseDetail> {
		return this.request<KnowledgeBaseDetail>(
			`/api/v1/knowledge-bases/${kbId}`,
			{
				method: "PATCH",
				body: JSON.stringify(input),
			},
		);
	}

	async resetKnowledgeBase(
		kbId: string,
		input: KnowledgeBaseResetInput,
	): Promise<{
		status: string;
		kb_id: string;
		requeued_documents: number;
		doc_ids: string[];
	}> {
		return this.request<{
			status: string;
			kb_id: string;
			requeued_documents: number;
			doc_ids: string[];
		}>(`/api/v1/knowledge-bases/${kbId}/reset`, {
			method: "POST",
			body: JSON.stringify(input),
		});
	}

	async deleteKnowledgeBase(kbId: string): Promise<{ deleted: boolean }> {
		return this.request<{ deleted: boolean }>(
			`/api/v1/knowledge-bases/${kbId}`,
			{
				method: "DELETE",
			},
		);
	}

	async bindAgentKnowledgeBase(
		agentId: string,
		kbId: string | null,
	): Promise<{ agent: Agent; knowledge_base: KnowledgeBaseDetail | null }> {
		return this.request<{
			agent: Agent;
			knowledge_base: KnowledgeBaseDetail | null;
		}>(`/api/v1/agents/${agentId}/knowledge-base`, {
			method: "PUT",
			body: JSON.stringify({ kb_id: kbId }),
		});
	}

	async testEmbeddingConfig(
		input: EmbeddingTestInput,
	): Promise<EmbeddingTestResult> {
		return this.request<EmbeddingTestResult>(
			"/api/v1/knowledge-bases/test-embedding",
			{
				method: "POST",
				body: JSON.stringify(input),
			},
		);
	}

	// Источники БЗ (канонические маршруты без agent в пути).
	// Страница БЗ объединяет URL и файлы — хелперы принимают `kbId`.

	private kbBase(kbId: string): string {
		return `/api/v1/knowledge-bases/${encodeURIComponent(kbId)}`;
	}

	async listKbUrls(
		kbId: string,
		skip = 0,
		limit = 100,
	): Promise<URLListResponse> {
		return this.request<URLListResponse>(
			`${this.kbBase(kbId)}/urls:list?skip=${skip}&limit=${limit}`,
		);
	}

	async createKbUrls(
		kbId: string,
		urls: string[],
	): Promise<URLListResponse> {
		return this.request<URLListResponse>(`${this.kbBase(kbId)}/urls:create`, {
			method: "POST",
			body: JSON.stringify({ urls }),
		});
	}

	async deleteKbUrl(kbId: string, urlId: number): Promise<void> {
		await this.request(`${this.kbBase(kbId)}/urls:delete?url_id=${urlId}`, {
			method: "DELETE",
		});
	}

	async clearKbUrls(kbId: string): Promise<KbClearResponse> {
		return this.request<KbClearResponse>(
			`${this.kbBase(kbId)}/urls:clear_all`,
			{ method: "POST" },
		);
	}

	async refetchKbUrls(
		kbId: string,
		urlIds?: number[],
		force = false,
	): Promise<KbUrlRefetchResponse> {
		return this.request<KbUrlRefetchResponse>(
			`${this.kbBase(kbId)}/urls:refetch`,
			{
				method: "POST",
				body: JSON.stringify({ url_ids: urlIds ?? null, force }),
			},
		);
	}

	async cancelKbUrlTasks(kbId: string): Promise<KbUrlCancelResponse> {
		return this.request<KbUrlCancelResponse>(
			`${this.kbBase(kbId)}/urls:cancel`,
			{ method: "POST" },
		);
	}

	async crawlKbSite(
		kbId: string,
		url: string,
		maxDepth = 2,
		maxPages = 20,
	): Promise<KbSiteCrawlResponse> {
		return this.request<KbSiteCrawlResponse>(
			`${this.kbBase(kbId)}/urls:crawl_site`,
			{
				method: "POST",
				body: JSON.stringify({
					url,
					max_depth: maxDepth,
					max_pages: maxPages,
				}),
			},
		);
	}

	async discoverKbUrls(
		kbId: string,
		url: string,
		maxDepth = 1,
		maxPages = 10,
	): Promise<{ discovered: number; created: number; message: string }> {
		const query = `url=${encodeURIComponent(url)}&max_depth=${maxDepth}&max_pages=${maxPages}`;
		return this.request(`${this.kbBase(kbId)}/urls:discover?${query}`, {
			method: "POST",
		});
	}

	async listKbFiles(
		kbId: string,
		skip = 0,
		limit = 100,
	): Promise<{ files: FileItem[]; total: number; quota: { used: number; max: number } }> {
		return this.request(
			`${this.kbBase(kbId)}/files:list?skip=${skip}&limit=${limit}`,
		);
	}

	async uploadKbFiles(
		kbId: string,
		files: File[],
	): Promise<KbFileUploadResponse> {
		const formData = new FormData();
		for (const file of files) {
			formData.append("files", file);
		}
		const token = localStorage.getItem("token");
		const url = new URL(
			`${this.baseUrl}${this.kbBase(kbId)}/files:upload`,
			window.location.origin,
		);
		url.searchParams.set("locale", this.getLocale());

		const response = await fetch(url.toString(), {
			method: "POST",
			headers: {
				...(token ? { Authorization: `Bearer ${token}` } : {}),
			},
			body: formData,
		});

		if (!response.ok) {
			throw new Error(await parseErrorResponse(response));
		}

		return response.json();
	}

	async deleteKbFile(kbId: string, fileId: string): Promise<void> {
		await this.request(
			`${this.kbBase(kbId)}/files:delete?file_id=${encodeURIComponent(fileId)}`,
			{ method: "DELETE" },
		);
	}

	async clearKbFiles(kbId: string): Promise<KbClearResponse> {
		return this.request<KbClearResponse>(
			`${this.kbBase(kbId)}/files:clear_all`,
			{ method: "POST" },
		);
	}

	async rebuildKbIndex(
		kbId: string,
		force = false,
	): Promise<KbIndexRebuildResponse> {
		return this.request<KbIndexRebuildResponse>(
			`${this.kbBase(kbId)}/index:rebuild`,
			{ method: "POST", body: JSON.stringify({ force }) },
		);
	}

	async getKbIndexStatus(kbId: string): Promise<KbIndexStatusResponse> {
		return this.request<KbIndexStatusResponse>(
			`${this.kbBase(kbId)}/index:status`,
		);
	}

	async getKbSourcesSummary(kbId: string): Promise<KbSourcesSummaryResponse> {
		return this.request<KbSourcesSummaryResponse>(
			`${this.kbBase(kbId)}/sources:summary`,
		);
	}

	// Модели
	async listModels(params: {
		provider_type: "openai_native" | "google";
		api_key?: string;
		agent_id?: string;
	}): Promise<string[]> {
		const result = await this.request<{ models: string[] }>(
			"/api/v1/models:list",
			{
				method: "POST",
				body: JSON.stringify(params),
			},
		);
		return result.models;
	}

	// Проверка API
	async testAIApi(
		agentId: string,
		overrides?: Partial<Agent>,
	): Promise<{ success: boolean; message: string }> {
		return this.request(`/api/v1/agent:test-ai-api?agent_id=${agentId}`, {
			method: "POST",
			body: JSON.stringify(overrides ?? {}),
		});
	}

	// Админ API
	async getAdminSessions(params?: {
		agent_id?: string;
		visitor_id?: string;
		keyword?: string;
	}): Promise<any[]> {
		let url = "/api/v1/admin/sessions?";
		if (params?.agent_id) {
			url += `agent_id=${params.agent_id}`;
		}
		if (params?.visitor_id) {
			url += `${url.endsWith("?") ? "" : "&"}visitor_id=${params.visitor_id}`;
		} else if (params?.keyword) {
			url += `${url.endsWith("?") ? "" : "&"}keyword=${params.keyword}`;
		}
		return this.request(url);
	}

	async getAdminSessionMessages(sessionId: string): Promise<any[]> {
		return this.request(`/api/v1/admin/sessions/${sessionId}/messages`);
	}

	// ---------------------------------------------------------------- Q&A (#39)

	async listQaItems(
		kbId: string,
		skip = 0,
		limit = 100,
	): Promise<QaItemListResponse> {
		return this.request<QaItemListResponse>(
			`${this.kbBase(kbId)}/qa-items?skip=${skip}&limit=${limit}`,
		);
	}

	async createQaItem(kbId: string, input: QaItemCreateInput): Promise<QaItem> {
		return this.request<QaItem>(`${this.kbBase(kbId)}/qa-items`, {
			method: "POST",
			body: JSON.stringify(input),
		});
	}

	async updateQaItem(
		kbId: string,
		qaId: string,
		input: QaItemUpdateInput,
	): Promise<QaItem> {
		return this.request<QaItem>(
			`${this.kbBase(kbId)}/qa-items/${encodeURIComponent(qaId)}`,
			{ method: "PUT", body: JSON.stringify(input) },
		);
	}

	async deleteQaItem(kbId: string, qaId: string): Promise<void> {
		await this.request(
			`${this.kbBase(kbId)}/qa-items/${encodeURIComponent(qaId)}`,
			{ method: "DELETE" },
		);
	}

	async importQaItems(
		kbId: string,
		items: QaImportPair[],
	): Promise<QaImportResponse> {
		return this.request<QaImportResponse>(
			`${this.kbBase(kbId)}/qa-items:import`,
			{ method: "POST", body: JSON.stringify({ items }) },
		);
	}

	/**
	 * #60 — что отдаст keyword-путь без LLM для одного сообщения.
	 * Только чтение, без embedding — как при падении LLM.
	 */
	async testQaMatch(kbId: string, message: string): Promise<QaMatchResponse> {
		return this.request<QaMatchResponse>(
			`${this.kbBase(kbId)}/qa-items:match`,
			{ method: "POST", body: JSON.stringify({ message }) },
		);
	}

	/**
	 * Исправить последний ответ ассистента; пара попадает в БЗ агента
	 * и действует со следующего сообщения.
	 */
	async reviseAnswer(
		sessionId: string,
		answer: string,
	): Promise<ReviseAnswerResponse> {
		return this.request<ReviseAnswerResponse>(
			`/api/v1/admin/sessions/${encodeURIComponent(sessionId)}/revise-answer`,
			{ method: "POST", body: JSON.stringify({ answer }) },
		);
	}

	/** Добавить реплику ассистента в БЗ агента как кураторскую пару. */
	async addQaFromMessage(
		messageId: number,
	): Promise<QaFromMessageResponse> {
		return this.request<QaFromMessageResponse>(
			`/api/v1/admin/qa/from-message/${messageId}`,
			{ method: "POST" },
		);
	}

	// --- без ответа (#42) ---

	/** Очередь триажа: ответы, которые не ответили. */
	async getUnanswered(
		query: UnansweredQuery = {},
	): Promise<UnansweredList> {
		const params = new URLSearchParams();
		if (query.since) params.set("since", query.since);
		if (query.agent_id) params.set("agent_id", query.agent_id);
		if (typeof query.skip === "number") params.set("skip", String(query.skip));
		if (typeof query.limit === "number")
			params.set("limit", String(query.limit));
		const suffix = params.toString();
		return this.request<UnansweredList>(
			`/api/v1/admin/sessions/unanswered${suffix ? `?${suffix}` : ""}`,
		);
	}

	// --- аналитика (#45) ---

	/**
	 * Полный payload дашборда: плитки с дельтами и окном словами,
	 * split исходов и топ без ответа.
	 *
	 * Один запрос вместо пяти — единое окно для плиток, воронки и экспорта.
	 */
	async getAnalyticsOverview(
		query: AnalyticsQuery = {},
	): Promise<AnalyticsOverview> {
		const params = new URLSearchParams();
		if (query.range) params.set("range", query.range);
		if (query.agent_id) params.set("agent_id", query.agent_id);
		const suffix = params.toString();
		return this.request<AnalyticsOverview>(
			`/api/v1/admin/stats/overview${suffix ? `?${suffix}` : ""}`,
		);
	}

	/**
	 * CSV с теми же фильтрами, что на дашборде.
	 *
	 * Возвращаем байты, не скачивание здесь — caller владеет object URL
	 * и может revoke (утечка blob URL в долгой сессии).
	 */
	async exportStatsCsv(
		query: AnalyticsQuery = {},
	): Promise<{ blob: Blob; filename: string }> {
		const params = new URLSearchParams();
		if (query.range) params.set("range", query.range);
		if (query.agent_id) params.set("agent_id", query.agent_id);
		// locale задаёт подпись окна в файле — заголовок CSV на языке консоли.
		params.set("locale", this.getLocale());
		const url = new URL(
			`${this.baseUrl}/api/v1/admin/stats/export.csv?${params.toString()}`,
			window.location.origin,
		);
		const token = localStorage.getItem("token");
		const response = await fetch(url.toString(), {
			headers: token ? { Authorization: `Bearer ${token}` } : {},
		});
		if (!response.ok) {
			throw new Error(await parseErrorResponse(response));
		}
		const disposition = response.headers.get("content-disposition") ?? "";
		const match = /filename="?([^";]+)"?/.exec(disposition);
		return {
			blob: await response.blob(),
			filename: match?.[1] ?? "basjoo-stats.csv",
		};
	}

	/**
	 * Убрать строку из очереди. Сообщение в транскрипте;
	 * сбрасывается только `is_unanswered`.
	 */
	async dismissUnanswered(messageId: number): Promise<{ dismissed: boolean }> {
		return this.request<{ dismissed: boolean }>(
			`/api/v1/admin/sessions/unanswered/${messageId}:dismiss`,
			{ method: "POST" },
		);
	}

	/**
	 * #46: удалить данные посетителя одной транзакцией.
	 *
	 * Admin + scope воркспейса: чужой воркспейс — 404, как у handoff.
	 * `visitor_id` в URL encode (`email:hash`).
	 */
	async deleteVisitor(visitorId: string): Promise<VisitorDeletionResult> {
		return this.request<VisitorDeletionResult>(
			`/api/v1/admin/visitors/${encodeURIComponent(visitorId)}`,
			{ method: "DELETE" },
		);
	}

	// --- лиды (#72) ---

	/** Входящие лидов воркспейса, новые сверху. `agentId` — фильтр по агенту. */
	async listLeads(
		options: { agentId?: string; contacted?: boolean } = {},
	): Promise<LeadListResponse> {
		const params: string[] = [];
		if (options.agentId) {
			params.push(`agent_id=${encodeURIComponent(options.agentId)}`);
		}
		if (typeof options.contacted === "boolean") {
			params.push(`contacted=${options.contacted ? "true" : "false"}`);
		}
		const query = params.length > 0 ? `?${params.join("&")}` : "";
		return this.request<LeadListResponse>(`/api/v1/admin/leads${query}`);
	}

	/**
	 * #72 — переключить «contacted». Идемпотентно; ответ — обновлённая строка для списка.
	 */
	async setLeadContacted(leadId: string, contacted: boolean): Promise<Lead> {
		return this.request<Lead>(
			`/api/v1/admin/leads/${encodeURIComponent(leadId)}`,
			{ method: "PATCH", body: JSON.stringify({ contacted }) },
		);
	}

	// --- макросы (#74) ---

	async listMacros(): Promise<MacroListResponse> {
		return this.request<MacroListResponse>("/api/v1/admin/macros");
	}

	async createMacro(input: MacroCreateInput): Promise<Macro> {
		return this.request<Macro>("/api/v1/admin/macros", {
			method: "POST",
			body: JSON.stringify(input),
		});
	}

	async updateMacro(macroId: string, input: MacroUpdateInput): Promise<Macro> {
		return this.request<Macro>(
			`/api/v1/admin/macros/${encodeURIComponent(macroId)}`,
			{ method: "PATCH", body: JSON.stringify(input) },
		);
	}

	async deleteMacro(macroId: string): Promise<DeleteResult> {
		return this.request<DeleteResult>(
			`/api/v1/admin/macros/${encodeURIComponent(macroId)}`,
			{ method: "DELETE" },
		);
	}

	// --- процедуры (#39) ---

	async listProcedures(agentId: string): Promise<ProcedureListResponse> {
		return this.request<ProcedureListResponse>(
			`/api/v1/agents/${encodeURIComponent(agentId)}/procedures`,
		);
	}

	async createProcedure(
		agentId: string,
		input: ProcedureCreateInput,
	): Promise<Procedure> {
		return this.request<Procedure>(
			`/api/v1/agents/${encodeURIComponent(agentId)}/procedures`,
			{ method: "POST", body: JSON.stringify(input) },
		);
	}

	async updateProcedure(
		agentId: string,
		procedureId: string,
		input: ProcedureUpdateInput,
	): Promise<Procedure> {
		return this.request<Procedure>(
			`/api/v1/agents/${encodeURIComponent(agentId)}/procedures/${encodeURIComponent(procedureId)}`,
			{ method: "PUT", body: JSON.stringify(input) },
		);
	}

	async deleteProcedure(
		agentId: string,
		procedureId: string,
	): Promise<DeleteResult> {
		return this.request<DeleteResult>(
			`/api/v1/agents/${encodeURIComponent(agentId)}/procedures/${encodeURIComponent(procedureId)}`,
			{ method: "DELETE" },
		);
	}

	async updateFixedFacts(
		agentId: string,
		fixedFacts: string | null,
	): Promise<FixedFactsResponse> {
		return this.request<FixedFactsResponse>(
			`/api/v1/agents/${encodeURIComponent(agentId)}/fixed-facts`,
			{ method: "PUT", body: JSON.stringify({ fixed_facts: fixedFacts }) },
		);
	}
}

export const api = new APIService();
