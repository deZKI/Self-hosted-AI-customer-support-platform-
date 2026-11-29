"""Архитектурные инварианты модуля Chat (и границы соседних слоёв).

Расширяет дисциплину ``test_kb_data_layer``: routers/services не пишут SQL,
репозитории не commit/rollback, common не тянет бизнес-модули, модели не
ходят в repositories.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
CHAT = APP / "modules" / "chat"
COMMON = APP / "common"


def _py_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if p.is_file())


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _imports_sqlalchemy_query_builders(source: str) -> bool:
    """Импорт query-builders SQLAlchemy (select/delete/update/…) — сигнал SQL в routers."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if not node.module or not node.module.startswith("sqlalchemy"):
            continue
        # sqlalchemy.ext.asyncio.AsyncSession — ок; select/delete — нет.
        names = {alias.name for alias in (node.names or [])}
        if names & {"select", "delete", "update", "insert", "func", "and_", "or_"}:
            return True
    return False


def test_chat_routers_do_not_build_sql():
    routers = CHAT / "routers"
    offenders = []
    for path in _py_files(routers):
        src = _source(path)
        if _imports_sqlalchemy_query_builders(src):
            offenders.append(str(path.relative_to(BACKEND)))
        # Прямой вызов select(…) без импорта тоже запрещён.
        if "select(Chat" in src or "select(Agent" in src:
            offenders.append(str(path.relative_to(BACKEND)))
    assert offenders == [], f"SQL в routers: {offenders}"


def test_chat_repositories_do_not_commit_or_rollback():
    repos = CHAT / "repositories"
    offenders = []
    for path in _py_files(repos):
        src = _source(path)
        if ".commit(" in src or ".rollback(" in src:
            offenders.append(str(path.relative_to(BACKEND)))
    assert offenders == [], f"commit/rollback в repositories: {offenders}"


def test_chat_models_do_not_import_repositories():
    models = CHAT / "models"
    offenders = []
    for path in _py_files(models):
        src = _source(path)
        if "repositories" in src or "Repository" in src:
            offenders.append(str(path.relative_to(BACKEND)))
    assert offenders == [], f"модели тянут repositories: {offenders}"


def test_common_does_not_import_business_modules():
    offenders = []
    for path in _py_files(COMMON):
        tree = ast.parse(_source(path), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith("app.modules."):
                    offenders.append(
                        f"{path.relative_to(BACKEND)} → {node.module}"
                    )
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("app.modules."):
                        offenders.append(
                            f"{path.relative_to(BACKEND)} → {alias.name}"
                        )
    assert offenders == [], f"common зависит от business: {offenders}"


def test_chat_exports_do_not_reexport_foreign_business():
    """keyword_match / business_hours живут в knowledge / agents, не в chat.exports."""
    exports = _source(CHAT / "exports" / "services.py")
    forbidden = (
        "keyword_match",
        "business_hours",
        "away_message",
        "is_online",
        "config_payload",
        "next_transition",
        "match_for_kb",
        "MIN_KEYWORD_LENGTH",
        "KeywordHit",
        "keyword_mode_enabled",
    )
    hits = [name for name in forbidden if name in exports]
    assert hits == [], f"чужие re-export в chat.exports: {hits}"


def test_modules_do_not_import_foreign_routers():
    """Бизнес-модули не импортируют routers соседних модулей напрямую."""
    modules_root = APP / "modules"
    offenders = []
    for mod_dir in sorted(p for p in modules_root.iterdir() if p.is_dir()):
        for path in _py_files(mod_dir):
            if "routers" in path.parts or path.name in {"router.py", "exports.py"}:
                # router и exports могут wire'ить собственные routers
                if path.name == "exports.py" or "routers" in path.parts or path.name == "router.py":
                    if path.name == "exports.py":
                        # exports своего модуля — ок; чужие routers — нет
                        src = _source(path)
                        for other in modules_root.iterdir():
                            if not other.is_dir() or other.name == mod_dir.name:
                                continue
                            needle = f"app.modules.{other.name}.router"
                            needle2 = f"app.modules.{other.name}.routers"
                            if needle in src or needle2 in src:
                                offenders.append(
                                    f"{path.relative_to(BACKEND)} → {other.name}.router(s)"
                                )
                    continue
            src = _source(path)
            for other in modules_root.iterdir():
                if not other.is_dir() or other.name == mod_dir.name:
                    continue
                if (
                    f"app.modules.{other.name}.router" in src
                    or f"app.modules.{other.name}.routers" in src
                ):
                    offenders.append(
                        f"{path.relative_to(BACKEND)} → {other.name}.router(s)"
                    )
    assert offenders == [], f"чужие routers: {offenders}"


@pytest.mark.parametrize(
    "service_rel",
    [
        "services/spam_check.py",
        "services/outcome_classifier.py",
    ],
)
def test_key_chat_services_avoid_raw_select(service_rel: str):
    """Ключевые сервисы без прямого select (данные — через repositories)."""
    path = CHAT / service_rel
    src = _source(path)
    assert "select(" not in src, f"{service_rel} всё ещё строит select()"
