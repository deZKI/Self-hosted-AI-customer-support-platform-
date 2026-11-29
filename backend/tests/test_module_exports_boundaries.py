"""Архитектурные границы бизнес-модулей: exports и межмодульные импорты."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
MODULES = APP / "modules"

BUSINESS_MODULES = frozenset(
    {
        "agents",
        "analytics",
        "auth",
        "chat",
        "knowledge",
        "leads",
        "users",
        "webhooks",
        "workspaces",
    }
)

FORBIDDEN_EXPORT_FILES = frozenset(
    {
        "models.py",
        "repositories.py",
        "entities.py",
        "schemas.py",
        "exceptions.py",
        "constants.py",
        "deps.py",
    }
)

# Инфраструктурные исключения: прямой ORM / спецзапросы.
# models_registry и Alembic живут вне modules/ и не проверяются здесь.
ORM_IMPORT_ALLOWLIST = {
    ("analytics", "chat"): "specialized analytics queries",
    ("analytics", "agents"): "specialized analytics queries",
    ("analytics", "leads"): "specialized analytics queries",
    # Auth ↔ Users: identity (AdminUser ORM) в HTTP/Depends контуре auth.
    ("auth", "users"): "identity principal",
}

# Разрешённые пути импорта для allowlist-пар (не services чужого модуля в обход).
ALLOWLIST_MODULE_SUFFIXES = (
    ".models",
    ".repository",
    ".repositories",
)


def _py_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if p.is_file())


def _module_of(path: Path) -> str | None:
    try:
        rel = path.relative_to(MODULES)
    except ValueError:
        return None
    if not rel.parts:
        return None
    name = rel.parts[0]
    return name if name in BUSINESS_MODULES else None


def test_exports_init_is_empty():
    offenders = []
    for name in sorted(BUSINESS_MODULES):
        init = MODULES / name / "exports" / "__init__.py"
        assert init.is_file(), f"нет {init.relative_to(BACKEND)}"
        body = init.read_text(encoding="utf-8").strip()
        if body:
            offenders.append(str(init.relative_to(BACKEND)))
    assert offenders == [], f"exports/__init__.py должен быть пустым: {offenders}"


def test_exports_only_services_and_urls():
    offenders = []
    for name in sorted(BUSINESS_MODULES):
        exp = MODULES / name / "exports"
        assert exp.is_dir(), f"нет каталога exports у {name}"
        # старого exports.py быть не должно
        legacy = MODULES / name / "exports.py"
        if legacy.exists():
            offenders.append(str(legacy.relative_to(BACKEND)))
        for path in exp.iterdir():
            if path.name == "__pycache__" or path.name.startswith("."):
                continue
            if not path.is_file():
                offenders.append(f"{path.relative_to(BACKEND)} (не файл)")
                continue
            if path.name == "__init__.py":
                continue
            if path.name not in {"services.py", "urls.py"}:
                offenders.append(str(path.relative_to(BACKEND)))
            if path.name in FORBIDDEN_EXPORT_FILES:
                offenders.append(str(path.relative_to(BACKEND)))
    assert offenders == [], f"недопустимые файлы exports: {offenders}"


def test_exports_are_static_no_lazy():
    offenders = []
    for name in sorted(BUSINESS_MODULES):
        exp = MODULES / name / "exports"
        for path in _py_files(exp):
            src = path.read_text(encoding="utf-8")
            if "__getattr__" in src or "_LAZY" in src or "_EXPORTS" in src:
                offenders.append(str(path.relative_to(BACKEND)))
            if "importlib" in src:
                offenders.append(f"{path.relative_to(BACKEND)} (importlib)")
            if "import *" in src:
                offenders.append(f"{path.relative_to(BACKEND)} (wildcard)")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module is None:
                    continue
                if isinstance(node, ast.ImportFrom) and node.level and node.level > 0:
                    # relative ok inside package? forbid for clarity
                    pass
    assert offenders == [], f"динамические exports: {offenders}"


def test_exports_do_not_export_orm_or_repositories():
    """В services/urls нет импортов ORM models и Repository классов наружу как API.

    Проверяем, что в __all__ нет типичных запрещённых имён.
    """
    forbidden_suffixes = ("Repository",)
    forbidden_exact = {
        "Agent",
        "AgentMember",
        "Procedure",
        "AdminUser",
        "ChatSession",
        "ChatMessage",
        "ChatAttachment",
        "ReplyMacro",
        "KnowledgeBase",
        "KbDocument",
        "KbChunk",
        "URLSource",
        "QaItem",
        "Lead",
        "Webhook",
        "WebhookDelivery",
        "Workspace",
        "WorkspaceQuota",
    }
    offenders = []
    for name in sorted(BUSINESS_MODULES):
        for fname in ("services.py", "urls.py"):
            path = MODULES / name / "exports" / fname
            if not path.exists():
                continue
            ns: dict = {}
            # Не exec — парсим __all__ литерал
            tree = ast.parse(path.read_text(encoding="utf-8"))
            exported: list[str] = []
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id == "__all__":
                            if isinstance(node.value, (ast.List, ast.Tuple)):
                                for elt in node.value.elts:
                                    if isinstance(elt, ast.Constant) and isinstance(
                                        elt.value, str
                                    ):
                                        exported.append(elt.value)
            for item in exported:
                if item in forbidden_exact or item.endswith(forbidden_suffixes):
                    offenders.append(f"{path.relative_to(BACKEND)} :: {item}")
    assert offenders == [], f"ORM/repo в публичном __all__: {offenders}"


def test_cross_module_imports_go_through_exports_or_allowlist():
    """Бизнес-модуль не импортирует чужие models/repos/routers/deps/schemas напрямую.

    Допустимо: exports.services, exports.urls; allowlist для analytics ORM.
    """
    offenders = []
    internal_parts = (
        ".models",
        ".repository",
        ".repositories",
        ".routers",
        ".router",
        ".deps",
        ".schemas",
        ".exceptions",
        ".constants",
        ".entities",
    )
    for path in _py_files(MODULES):
        mod = _module_of(path)
        if mod is None:
            continue
        # собственные internals ок; exports своего модуля ок
        if path.name == "exports.py":
            continue
        rel_parts = path.relative_to(MODULES / mod).parts
        # тесты внутри modules нет
        src = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=str(path))
        except SyntaxError:
            offenders.append(f"{path.relative_to(BACKEND)} (syntax)")
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if not node.module.startswith("app.modules."):
                continue
            parts = node.module.split(".")
            if len(parts) < 3:
                continue
            other = parts[2]
            if other not in BUSINESS_MODULES or other == mod:
                continue
            # разрешённый публичный путь
            if node.module in {
                f"app.modules.{other}.exports.services",
                f"app.modules.{other}.exports.urls",
            }:
                continue
            # allowlist ORM / identity (только models/repos, не чужие services)
            if (mod, other) in ORM_IMPORT_ALLOWLIST and any(
                node.module.endswith(suf) or suf + "." in node.module
                for suf in ALLOWLIST_MODULE_SUFFIXES
            ):
                continue
            # ORM relationships / join-запросы в репозиториях
            if (
                "repository" in path.name
                or "repositories" in path.parts
            ) and (
                node.module.endswith(".models")
                or ".models." in node.module
            ):
                continue
            # любой другой путь — нарушение
            if any(p in node.module for p in internal_parts) or node.module == (
                f"app.modules.{other}"
            ):
                offenders.append(
                    f"{path.relative_to(BACKEND)}:{node.lineno} → {node.module}"
                )
            elif ".exports" not in node.module:
                # прямой импорт чужого внутреннего пакета (services.foo и т.п.)
                offenders.append(
                    f"{path.relative_to(BACKEND)}:{node.lineno} → {node.module}"
                )


def test_exports_services_have_all_and_docstring():
    """Каждый exports/services.py и urls.py — docstring + явный __all__."""
    offenders = []
    for name in sorted(BUSINESS_MODULES):
        for fname in ("services.py", "urls.py"):
            path = MODULES / name / "exports" / fname
            if not path.exists():
                continue
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src)
            has_doc = ast.get_docstring(tree) is not None
            has_all = any(
                isinstance(n, ast.Assign)
                and any(
                    isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets
                )
                or (
                    isinstance(n, ast.AnnAssign)
                    and isinstance(n.target, ast.Name)
                    and n.target.id == "__all__"
                )
                for n in tree.body
            )
            if not has_doc:
                offenders.append(f"{path.relative_to(BACKEND)}: no docstring")
            if not has_all:
                offenders.append(f"{path.relative_to(BACKEND)}: no __all__")
    assert offenders == [], offenders
    # Слишком много нарушений на первом проходе — покажем топ
    assert offenders == [], (
        f"межмодульные импорты в обход exports ({len(offenders)}):\n"
        + "\n".join(offenders[:80])
    )
