# Development commands. Targets call the existing pip, npm, pytest, and Compose
# entry points. `format` is never a dependency of `test`.

.PHONY: install dev stop lint format test test-unit test-backend test-frontend test-widget test-integration test-e2e build migrate migration migration-check db-current

VENV := backend/venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
RUFF := $(VENV)/bin/ruff

install:
	python3 -m venv $(VENV)
	$(PIP) install -r backend/requirements-dev.txt
	npm install --prefix frontend --legacy-peer-deps
	npm install --prefix widget
	npm install

dev:
	python3 backend/env_bootstrap.py
	docker compose --profile dev up -d

stop:
	docker compose --profile dev stop

migrate:
	cd backend && ./venv/bin/alembic upgrade head

migration:
	cd backend && ./venv/bin/alembic revision --autogenerate -m "$(message)"

migration-check:
	cd backend && ./venv/bin/alembic check

db-current:
	cd backend && ./venv/bin/alembic current

lint:
	$(RUFF) check backend

format:
	$(RUFF) format backend

test: test-backend test-frontend test-widget

test-unit:
	cd backend && ./venv/bin/python -m pytest -m "not database and not integration"

test-backend:
	cd backend && ./venv/bin/python -m pytest -m "not integration"

test-frontend:
	npm test --prefix frontend

test-widget:
	npm test --prefix widget

# Requires PostgreSQL and Qdrant (QDRANT_URL, default http://localhost:6333).
# docker compose --profile dev up -d postgres qdrant
test-integration:
	cd backend && ./venv/bin/python -m pytest -m integration

# Requires the Docker dev stack. Playwright starts it when the daemon is up.
test-e2e:
	npm run test:e2e

build:
	npm run build --prefix frontend
	npm run build --prefix widget
