'use client';

/**
 * #72 — inbox лидов.
 *
 * `GET /api/v1/admin/leads` (`leads_endpoints.py`): контакты посетителей,
 * новые сверху, `uncontacted` в шапке, PATCH `{contacted}` по строке.
 *
 * UI только по payload:
 *
 *   items[] — поля лида; total — scope воркспейса;
 *   uncontacted — ждут оператора.
 *
 * `session_id` — публичный id чата → `/agents/:agentId/sessions`.
 *
 * `/leads` — сводка super_admin; `/agents/:agentId/leads` — тот же экран,
 * фильтр `?agent_id=` на сервере, не на клиенте.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import AdminLayout from '../components/AdminLayout';
import { Icon } from '../components/Icon';
import { isRowControl } from '../components/RowMenu';
import { useIsMobile } from '../hooks/useMediaQuery';
import { formatDateTime } from '../lib/formatDate';
import { api } from '../services/api';
import type { Lead } from '../services/api';

/**
 * Источники из `lead_service.py` — `LEAD_SOURCES`.
 * Фильтр по контракту, не по текущему экрану.
 */
const LEAD_SOURCES = ['offline-form', 'prechat', 'trigger', 'manual'] as const;

type LeadSourceFilter = 'all' | (typeof LEAD_SOURCES)[number];

/** ISO-дата → локальное краткое время; пусто — «—». */
function formatCreated(
	value: string | null | undefined,
	locale?: string | null,
): string {
	return formatDateTime(value, locale) || '—';
}

export default function Leads() {
	const { t, i18n } = useTranslation('common');
	const isMobile = useIsMobile();
	// Только на `/agents/:agentId/leads`; на `/leads` нет.
	const { agentId } = useParams<{ agentId?: string }>();

	const [leads, setLeads] = useState<Lead[]>([]);
	const [total, setTotal] = useState(0);
	const [uncontacted, setUncontacted] = useState(0);
	const [sourceFilter, setSourceFilter] = useState<LeadSourceFilter>('all');
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState<string | null>(null);
	const [selectedId, setSelectedId] = useState<string | null>(null);
	// Один PATCH на строку; чекбокс disabled — без гонки двойного клика.
	const [togglingId, setTogglingId] = useState<string | null>(null);
	const [toggleError, setToggleError] = useState<string | null>(null);

	const loadLeads = useCallback(async () => {
		setLoading(true);
		setError(null);
		try {
			const payload = await api.listLeads(agentId ? { agentId } : {});
			setLeads(Array.isArray(payload.items) ? payload.items : []);
			setTotal(typeof payload.total === 'number' ? payload.total : 0);
			setUncontacted(
				typeof payload.uncontacted === 'number' ? payload.uncontacted : 0,
			);
		} catch (err) {
			setError(err instanceof Error ? err.message : t('leads.errors.loadFailed'));
		} finally {
			setLoading(false);
		}
	}, [t, agentId]);

	useEffect(() => {
		void loadLeads();
	}, [loadLeads]);

	const visibleLeads = useMemo(
		() =>
			sourceFilter === 'all'
				? leads
				: leads.filter((lead) => lead.source === sourceFilter),
		[leads, sourceFilter],
	);

	const selectedLead = useMemo(
		() => visibleLeads.find((lead) => lead.id === selectedId) ?? null,
		[visibleLeads, selectedId],
	);

	/** Счётчик `uncontacted` с сервера; локально не пересчитываем очередь воркспейса. */
	const handleToggleContacted = async (lead: Lead) => {
		if (togglingId) return;
		const next = !lead.contacted;
		setTogglingId(lead.id);
		setToggleError(null);
		try {
			const updated = await api.setLeadContacted(lead.id, next);
			setLeads((current) =>
				current.map((row) => (row.id === lead.id ? { ...row, ...updated } : row)),
			);
			// Оптимистично сдвигаем uncontacted на ±1 после PATCH.
			setUncontacted((current) => Math.max(0, next ? current - 1 : current + 1));
		} catch (err) {
			setToggleError(
				err instanceof Error ? err.message : t('leads.errors.updateFailed'),
			);
		} finally {
			setTogglingId(null);
		}
	};

	const sourceLabel = (source: string): string => {
		if ((LEAD_SOURCES as readonly string[]).includes(source)) {
			return t(`leads.sources.${source}`);
		}
		return source;
	};

	return (
		<AdminLayout>
			<div className="admin-page" data-testid="leads-page">
				<header className="page-header">
					<div style={{ minWidth: 0 }}>
						<h1 className="page-title">{t('leads.title')}</h1>
						<p className="page-subtitle">{t('leads.subtitle')}</p>
					</div>
					<div className="page-actions">
						<button
							type="button"
							className="btn btn-secondary"
							data-testid="leads-reload"
							aria-label={t('leads.reload')}
							title={t('leads.reload')}
							onClick={() => void loadLeads()}
							disabled={loading}
						>
							<Icon name="refresh" size={16} />
							{t('leads.reload')}
						</button>
					</div>
				</header>

				{/* Размер очереди: сколько лидов ещё ждут оператора. */}
				<div
					data-testid="leads-uncontacted-count"
					style={{
						display: 'flex',
						alignItems: 'center',
						gap: 'var(--space-2)',
						flexWrap: 'wrap',
						marginBottom: 'var(--space-4)',
						fontSize: 'var(--text-sm)',
						color: 'var(--fg-dim)',
					}}
				>
					<span
						className={
							uncontacted > 0 ? 'badge badge-warning' : 'badge badge-success'
						}
					>
						{t('leads.uncontactedCount', { count: uncontacted })}
					</span>
					<span>{t('leads.totalCount', { count: total })}</span>
				</div>

				{toggleError && (
					<p
						role="alert"
						className="field-error"
						data-testid="leads-action-error"
					>
						{toggleError}
					</p>
				)}

				<div className="field" style={{ maxWidth: isMobile ? '100%' : '280px' }}>
					<label className="field-label" htmlFor="leads-source-filter">
						{t('leads.filterLabel')}
					</label>
					<select
						id="leads-source-filter"
						className="select"
						value={sourceFilter}
						onChange={(event) =>
							setSourceFilter(event.target.value as LeadSourceFilter)
						}
					>
						<option value="all">{t('leads.sources.all')}</option>
						{LEAD_SOURCES.map((source) => (
							<option key={source} value={source}>
								{t(`leads.sources.${source}`)}
							</option>
						))}
					</select>
				</div>

				{loading ? (
					<div className="list" aria-busy="true" data-testid="leads-loading">
						{[0, 1, 2].map((index) => (
							<div key={index} className="list-row">
								<div
									className="skeleton skeleton-text"
									style={{ width: '100%' }}
								/>
							</div>
						))}
					</div>
				) : error ? (
					<div className="empty" data-testid="leads-error">
						<p className="empty-title" role="alert">
							{error}
						</p>
					</div>
				) : visibleLeads.length === 0 ? (
					<div className="empty" data-testid="leads-empty">
						<p className="empty-title">{t('leads.emptyTitle')}</p>
						<p className="empty-description">{t('leads.emptyDescription')}</p>
					</div>
				) : (
					<>
						{/* Заголовки колонок ВНЕ <ul> — не phantom list item (как у БЗ). */}
						<div
							className="list-header list-grid list-grid--leads"
							data-testid="leads-list-header"
						>
							<span className="list-header-cell">{t('leads.columns.name')}</span>
							<span className="list-header-cell">{t('leads.columns.email')}</span>
							<span className="list-header-cell">{t('leads.columns.phone')}</span>
							<span className="list-header-cell">{t('leads.columns.source')}</span>
							<span className="list-header-cell">{t('leads.columns.page')}</span>
							<span className="list-header-cell">{t('leads.columns.created')}</span>
							<span className="list-header-cell">
								{t('leads.columns.contacted')}
							</span>
						</div>
						<ul className="list" data-testid="leads-list">
							{visibleLeads.map((lead) => {
								const isSelected = selectedId === lead.id;
								return (
									<li
										key={lead.id}
										className={
											isSelected
												? 'list-row list-grid list-grid--leads is-selected'
												: 'list-row list-grid list-grid--leads'
										}
										data-testid={`lead-row-${lead.id}`}
										onClick={(event) => {
											if (isRowControl(event.target)) return;
											setSelectedId(isSelected ? null : lead.id);
										}}
									>
										<span className="list-cell" data-testid={`lead-name-${lead.id}`}>
											{/* Имя — единственный keyboard affordance: клик по строке
											 * для указателя; панель открывается и с кнопки. */}
											<button
												type="button"
												className="list-cell-value list-row-affordance"
												data-testid={`lead-name-button-${lead.id}`}
												aria-expanded={isSelected}
												onClick={() => setSelectedId(isSelected ? null : lead.id)}
											>
												{lead.name || t('leads.unknownName')}
											</button>
										</span>
										<span className="list-cell">{lead.email || '—'}</span>
										<span className="list-cell">{lead.phone || '—'}</span>
										<span className="list-cell">
											<span className="badge badge-neutral">
												{sourceLabel(lead.source)}
											</span>
										</span>
										<span
											className="list-cell"
											style={{
												overflow: 'hidden',
												textOverflow: 'ellipsis',
												whiteSpace: 'nowrap',
											}}
											title={lead.page_url ?? undefined}
										>
											{lead.page_url || '—'}
										</span>
										<span className="list-cell">{formatCreated(lead.created_at, i18n?.language)}</span>
										<span className="list-cell">
											<label className="field-inline">
												<input
													type="checkbox"
													data-testid={`lead-contacted-${lead.id}`}
													aria-label={t('leads.contactedToggle', {
														name: lead.name || t('leads.unknownName'),
													})}
													checked={lead.contacted}
													disabled={togglingId === lead.id}
													onChange={() => void handleToggleContacted(lead)}
												/>
												<span>
													{lead.contacted
														? t('leads.contacted')
														: t('leads.notContacted')}
												</span>
											</label>
										</span>
									</li>
								);
							})}
						</ul>
					</>
				)}

				{/* Деталь строки: то, что не влезло в строку, и путь
				 * обратно в чат, где поймали лида. */}
				{selectedLead && (
					<section
						className="card"
						data-testid="lead-detail"
						style={{ marginTop: 'var(--space-4)' }}
					>
						<div className="card-header">
							<h2 className="card-title">
								{selectedLead.name || t('leads.unknownName')}
							</h2>
							<div className="page-actions">
								<button
									type="button"
									className="btn btn-ghost btn-icon"
									aria-label={t('leads.closeDetail')}
									title={t('leads.closeDetail')}
									onClick={() => setSelectedId(null)}
								>
									<Icon name="close" size={16} />
								</button>
							</div>
						</div>

						<dl
							style={{
								display: 'grid',
								gap: 'var(--space-3)',
								margin: 0,
								minWidth: 0,
							}}
						>
							<DetailRow label={t('leads.columns.email')} value={selectedLead.email} />
							<DetailRow label={t('leads.columns.phone')} value={selectedLead.phone} />
							<DetailRow
								label={t('leads.columns.source')}
								value={sourceLabel(selectedLead.source)}
							/>
							<DetailRow
								label={t('leads.columns.created')}
								value={formatCreated(selectedLead.created_at, i18n?.language)}
							/>
							<DetailRow label={t('leads.message')} value={selectedLead.message} />
							<DetailRow
								label={t('leads.columns.page')}
								value={selectedLead.page_url}
							/>
						</dl>

						{/* Лид из чата ведёт в центр сессий агента.
						 * У offline-form нет `session_id` — без мёртвой ссылки. */}
						{selectedLead.session_id && (
							<div style={{ marginTop: 'var(--space-4)' }}>
								<Link
									className="btn btn-secondary"
									data-testid="lead-session-link"
									to={`/agents/${encodeURIComponent(selectedLead.agent_id)}/sessions`}
								>
									{t('leads.openSession')}
									<span className="mono" style={{ marginLeft: 'var(--space-2)' }}>
										{selectedLead.session_id}
									</span>
								</Link>
							</div>
						)}
					</section>
				)}
			</div>
		</AdminLayout>
	);
}

/**
 * Inbox на `.list-grid--leads` из `index.css` — на 375px колонки схлопываются в одну.
 */
interface DetailRowProps {
	label: string;
	value: string | null | undefined;
}

function DetailRow({ label, value }: DetailRowProps) {
	return (
		<div style={{ minWidth: 0 }}>
			<dt className="field-label">{label}</dt>
			<dd
				style={{
					margin: 0,
					fontSize: 'var(--text-base)',
					color: 'var(--color-text-primary)',
					wordBreak: 'break-word',
				}}
			>
				{value || '—'}
			</dd>
		</div>
	);
}
