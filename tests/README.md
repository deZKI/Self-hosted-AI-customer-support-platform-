# Тесты

Команды из корня репозитория описаны в `Makefile`.

## Backend

`make test-unit` не открывает PostgreSQL, Redis, Qdrant и LLM.

`make test-backend` требует PostgreSQL. Фикстуры создают базу `basjoo_test` (или имя из `TEST_DATABASE_URL`, если оно кончается на `_test`) и применяют Alembic. Перед каждым тестом таблицы очищаются. База приложения не используется: фикстура завершает процесс, если имя не кончается на `_test`.

```bash
POSTGRES_PASSWORD=... POSTGRES_HOST=127.0.0.1 make test-backend
# то же самое:
cd backend && POSTGRES_PASSWORD=... ./venv/bin/python -m pytest -m "not integration"
```

Фикстуры `client` и `public_client` подменяют LLM на `MockLLMService`. Redis при отсутствии процесса не используется: лимитер падает в память.

Один файл или один тест:

```bash
cd backend && ./venv/bin/python -m pytest tests/test_api.py
cd backend && ./venv/bin/python -m pytest tests/test_api.py::test_register_first_admin
```

Полезные флаги pytest: `-v`, `-x`, `--tb=short`, `-k "pattern"`.

Маркер `integration` стоит на тестах, которые создают коллекцию в настоящем Qdrant (`KbService.create_knowledge_base` или `POST /knowledge-bases`). Им также нужна тестовая PostgreSQL. Поиск в этих тестах по-прежнему проверяется через подмену, но создание базы ходит в Qdrant. Их не заменяют моком.

```bash
docker compose --profile dev up -d postgres qdrant
make test-integration
```

`QDRANT_URL` по умолчанию `http://localhost:6333`. Без Qdrant эти 15 тестов падают с ошибкой соединения.

Каталог `backend/tests/integration/` не равен маркеру `integration`: файлы внутри него остаются в `make test-backend`, если сами не помечены маркером.

`backend/pytest.ini` и `backend/tests/conftest.py`:

- `BASJOO_TEST_MODE=1`
- отдельный SQLite на тест в `backend/.pytest_dbs/`
- `client` — запросы администратора, `public_client` — публичные маршруты

Настоящие ключи провайдеров тестам не нужны.

## Frontend и widget

```bash
make test-frontend
make test-widget
make build
```

Frontend: `npm run typecheck` и `npm test` в `frontend/`. Widget: `npm run typecheck`, `npm test` и `npm run build` в `widget/`.

## E2E

Playwright лежит в `tests/e2e/`. Smoke сам вызывает `docker compose --profile dev up -d`, если демон запущен.

| Режим | Команда | Куда ходит |
|---|---|---|
| smoke | `make test-e2e` или `npm run test:e2e` | консоль `http://localhost:3000` |
| prod-like | `npm run test:e2e:prod` | nginx `http://localhost`. Стек `docker compose --profile prod up -d` нужно поднять заранее |
| widget cross-origin | `npm run test:e2e:widget` | страницы `allowed.local` и `blocked.local` |
| все проекты | `npm run test:e2e:all` | |

Для cross-origin в `/etc/hosts`:

```
127.0.0.1 allowed.local
127.0.0.1 blocked.local
```

```bash
docker compose --profile dev up -d allowed-host blocked-host
export HOST_ALLOWED_URL=http://allowed.local:8080
export HOST_BLOCKED_URL=http://blocked.local:8081
npm run test:e2e:widget
```

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `BASE_URL` | адрес консоли | `http://localhost:3000` |
| `API_BASE_URL` | адрес API | `http://localhost:8000` |
| `ADMIN_EMAIL` | учётка smoke-теста | `test@example.com` |
| `ADMIN_PASSWORD` | пароль smoke-теста | `testpassword123` |
| `E2E_ENV` | `prod` включает prod-like | пусто |
| `HOST_ALLOWED_URL` | страница, с которой виджет разрешён | — |
| `HOST_BLOCKED_URL` | страница, с которой виджет запрещён | — |
| `QDRANT_URL` | Qdrant для маркера `integration` | `http://localhost:6333` |
