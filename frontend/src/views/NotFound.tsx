import type { ReactElement } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

/**
 * Страница для URL без маршрута.
 *
 * Раньше неизвестный путь давал пустую SPA. Без собственного layout — один
 * компонент и в auth-, и в dashboard-группе.
 */
export default function NotFound(): ReactElement {
	const { t } = useTranslation("common");

	return (
		<div className="admin-page" data-testid="not-found-page">
			<header className="page-header">
				<h1 className="page-title">{t("notFound.title")}</h1>
			</header>
			<div className="empty">
				<p className="empty-description">{t("notFound.body")}</p>
				<div className="empty-actions">
					<Link to="/" className="btn btn-primary">
						{t("notFound.back")}
					</Link>
				</div>
			</div>
		</div>
	);
}
