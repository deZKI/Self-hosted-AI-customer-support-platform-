"use client";

import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import AdminLayout from "../components/AdminLayout";
import { api } from "../services/api";

/**
 * Резолвит базу знаний агента для agent-scoped knowledge-маршрутов (spec §13).
 * Один компонент обслуживает три маршрута:
 *
 *  - `/agents/:agentId/knowledge` — пункт «База знаний» в сайдбаре. Привязана:
 *    форвард на `/knowledge-bases/:kbId` (источники). Не привязана: inline
 *    bind-промпт, primary action ведёт на
 *    `/knowledge-bases?bindAgent=<id>` и открывает bind sheet для этого
 *    агента (см. `KnowledgeBases.tsx`). Нельзя молча кидать оператора
 *    на список KB.
 *  - `/agents/:agentId/urls` и `/agents/:agentId/files` — legacy-закладки,
 *    не навигация. Оба оставляют простой редирект, с привязкой или без.
 */
export default function KnowledgeBaseSetup() {
	const { t } = useTranslation("common");
	const navigate = useNavigate();
	const location = useLocation();
	const { agentId } = useParams<{ agentId?: string }>();
	const [error, setError] = useState<string | null>(null);
	const [needsBinding, setNeedsBinding] = useState(false);

	// Промпт только на `.../knowledge`; legacy-маршруты источников —
	// только редирект, чтобы старые закладки вели себя по-старому.
	const isPromptRoute = /\/knowledge\/?$/.test(location.pathname);

	useEffect(() => {
		let cancelled = false;

		const resolve = async () => {
			if (!agentId) {
				navigate("/knowledge-bases", { replace: true });
				return;
			}
			try {
				const status = await api.kbStatus(agentId);
				if (cancelled) return;
				if (status.kb_id) {
					navigate(`/knowledge-bases/${status.kb_id}`, { replace: true });
				} else if (isPromptRoute) {
					setNeedsBinding(true);
				} else {
					navigate(
						`/knowledge-bases?bindAgent=${encodeURIComponent(agentId)}`,
						{ replace: true },
					);
				}
			} catch (err) {
				if (cancelled) return;
				setError(
					err instanceof Error
						? err.message
						: t("knowledgeBases.errors.loadFailed"),
				);
			}
		};

		void resolve();
		return () => {
			cancelled = true;
		};
	}, [agentId, isPromptRoute, navigate, t]);

	const bindHref = agentId
		? `/knowledge-bases?bindAgent=${encodeURIComponent(agentId)}`
		: "/knowledge-bases";

	return (
		<AdminLayout>
			<div className="admin-page" data-testid="kb-setup-page">
				<header className="page-header">
					<h1 className="page-title">{t("navigation.knowledge")}</h1>
				</header>

				{error ? (
					<div className="empty" role="alert">
						<p className="empty-description" style={{ color: "var(--color-error)" }}>
							{error}
						</p>
						<div className="empty-actions">
							<button
								type="button"
								className="btn btn-secondary"
								onClick={() => {
									setError(null);
									setNeedsBinding(false);
									navigate("/knowledge-bases", { replace: true });
								}}
							>
								{t("knowledgeBases.title")}
							</button>
						</div>
					</div>
				) : needsBinding ? (
					<div className="empty" data-testid="kb-bind-prompt">
						<h2 className="empty-title">{t("kb.bindPromptTitle")}</h2>
						<p className="empty-description">{t("kb.bindPromptDescription")}</p>
						<div className="empty-actions">
							<Link
								to={bindHref}
								className="btn btn-primary"
								data-testid="kb-bind-prompt-action"
							>
								{t("kb.bindPromptAction")}
							</Link>
						</div>
					</div>
				) : (
					<div
						data-testid="kb-setup-loading"
						style={{ display: "grid", gap: "var(--space-3)" }}
					>
						<div className="skeleton" style={{ height: 96 }} />
						<div className="skeleton skeleton-text" style={{ width: "60%" }} />
					</div>
				)}
			</div>
		</AdminLayout>
	);
}
