"""Имя compose-проекта должно быть зафиксировано в файле, а не выводиться из $PWD.

`docker compose` по умолчанию берёт имя проекта из каталога checkout. Запуск
того же файла из другого checkout — worktree, tarball — даст другой префикс томов
(`basjoo-ui_backend-data`): пустая БД и «пропавшие» admin-аккаунты.

Только `name:` это предотвращает; удаление — регрессия, хотя приложение
поле не импортирует.
"""

from pathlib import Path

import yaml

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"
EXPECTED = "basjoo"


def test_compose_pins_the_project_name():
    config = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert config.get("name") == EXPECTED, (
        "docker-compose.yml must pin `name:`. Without it compose derives the "
        "project from the directory, so a second checkout silently starts on an "
        "empty set of volumes."
    )


def test_named_volumes_are_plain_so_compose_prefixes_them_consistently():
    """Ключи volume без префикса; префикс задаёт зафиксированное имя проекта."""
    config = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    volumes = config.get("volumes") or {}
    assert "backend-data" in volumes
    for key, spec in volumes.items():
        external = (spec or {}).get("name") if spec else None
        assert external is None, (
            f"volume {key!r} hard-codes name={external!r}; the project prefix is "
            "what keeps an existing stack's data attached, so leave it implicit."
        )
