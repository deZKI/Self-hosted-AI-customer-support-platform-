# Платформа AI-консультантов

Self-hosted платформа AI-консультантов для бизнеса: настраиваемые агенты, базы знаний с RAG, встраиваемый виджет и внешние интеграции. Реляционные данные хранятся в PostgreSQL. Вызовы языковых моделей и эмбеддингов уходят к выбранному провайдеру.

Проект основан на [Basjoo](https://github.com/haoyiyin/basjoo), снимок upstream `448f833a2a56a8bf67b867443509d517b20770e6` (6 ноября 2026, `fix: harden chat attachments and admin UI (#78)`). Лицензия исходного кода — MIT, см. [LICENSE](LICENSE).

## Возможности

- Агенты с настройкой промпта, провайдера LLM и порога поиска.
- Базы знаний: загрузка файлов, источники URL, чанки и векторный поиск в Qdrant.
- Ответы по ключевым словам без вызова модели (`fallback_mode=keyword`).
- Встраиваемый виджет: потоковый чат (SSE), вложения, предварительная форма, оценка ответа, передача оператору.
- Сессии оператора: перехват диалога, макросы ответов, закрытие сессии посетителем.
- Заявки, вебхуки и аналитика по рабочему пространству.
- Ограничение частоты запросов, шифрование ключей провайдеров и проверка origin виджета.

Регистрация создаёт рабочее пространство и администратора. Демонстрационный агент и демонстрационная база знаний при входе не создаются.

## Стек

| Часть | Технологии |
|---|---|
| API | Python 3.11–3.12, FastAPI, SQLAlchemy 2 Async, PostgreSQL, Alembic |
| Очереди и лимиты | Redis |
| Векторы | Qdrant, эмбеддинги через OpenAI-совместимый API или локальный TEI |
| Загрузка страниц | Отдельный сервис на crawl4ai, запасной путь curl_cffi / readability |
| Консоль | React 18, Vite, react-router 7 |
| Виджет | TypeScript, esbuild |
| Публикация | Docker Compose, nginx |

## Архитектура

Консоль и виджет ходят в FastAPI. Backend — модульный монолит: бизнес-модули в `backend/app/modules/`, внешние адаптеры в `backend/app/integrations/`, общая инфраструктура в `backend/app/core/`. Публичный чат (`POST /api/v1/chat/stream`) сначала коротко читает базу, затем стримит ответ модели, не удерживая соединение с PostgreSQL на время генерации. Текст базы знаний режется на чанки, эмбеддится и пишется в отдельную коллекцию Qdrant на каждую базу. Один агент связан с одной базой через `agents.kb_id`. Схему PostgreSQL меняет только Alembic, до старта процесса.

В production nginx принимает HTTP/HTTPS и проксирует консоль и API. В dev Vite на порту 3000 проксирует `/api` на backend.

### Backend-модули

| Модуль | Ответственность |
|---|---|
| `auth` | JWT, логин, первичная регистрация, FastAPI dependencies |
| `users` | ORM пользователей (`AdminUser`) |
| `workspaces` | Рабочие пространства, квоты, граница изоляции клиентов |
| `agents` | AI-консультанты, виджет, процедуры, привязка KB, доступ |
| `knowledge` | KnowledgeBase, документы, URL, индексация, retrieval, Q&A |
| `chat` | Сессии, сообщения, streaming, handoff, вложения, макросы |
| `leads` | Заявки посетителей |
| `analytics` | Read-oriented метрики и экспорт |
| `webhooks` | Outbox, подпись и доставка исходящих событий |

Интеграции (`llm`, `embeddings`, `qdrant`, `crawler`, `redis`) не содержат бизнес-решений о workspace/agent/kb. Модули зависят друг от друга через сервисы и ORM; routers чужих модулей не импортируются.

Зависимости между модулями направлены так: `chat` → `agents` / `knowledge` / `leads` / `webhooks`; `agents` → `knowledge`; `analytics` читает нужные таблицы. Обратных циклов быть не должно.

Точка входа: `uvicorn app.main:app`. ORM-модели регистрируются через `app.models_registry` (только для metadata/Alembic; бизнес-код импортирует модели из модулей-владельцев).

### Новая ORM-модель и миграции

1. Добавьте класс в `backend/app/modules/<module>/models.py` на общем `Base` из `app.core.database`.
2. Импортируйте модель в `app.models_registry`.
3. `make migration message="описание"` → проверьте diff → `make migration-check`.
4. Не создавайте миграцию только из-за перемещения Python-файлов.

## Структура

| Путь | Назначение |
|---|---|
| `backend/app/` | Единственный исходный код приложения (`modules`, `integrations`, `core`, `i18n`, `main`) |
| `backend/alembic/` | Миграции PostgreSQL |
| `backend/scripts/` | Утилиты (`compile_mo`, `generate_encryption_key`) |
| `backend/tests/` | Pytest |
| `backend/static/` | `sdk.js` и статика виджета |
| `frontend/` | Консоль администратора (Vite) |
| `widget/` | Исходники виджета и локальный пример |
| `scrapling-service/` | Сервис загрузки страниц |
| `nginx/` | Конфигурация reverse proxy для профиля `prod` |
| `tests/e2e/` | Playwright |
| `scripts/` | Сборка виджета в `backend/static/sdk.js`, ручная проверка стенда |
| `docker-compose.yml` | Профили `dev` и `prod` |
| `install-deploy.sh`, `deploy.sh` | Установка и запуск production-стека |

Имя проекта Compose зафиксировано как `basjoo`, чтобы второй каталог не создал пустой набор томов.

## Локальный запуск

Нужны Docker и Docker Compose.

```bash
cp .env.example .env
python3 backend/env_bootstrap.py
docker compose --profile dev up -d
```

`env_bootstrap.py` записывает пароль PostgreSQL в `.env`, если его ещё нет. Compose не публикует базу на `0.0.0.0`: в dev порт доступен только на `127.0.0.1:5432`, в prod порт наружу не открывается. Одноразовый сервис `migrate` выполняет `alembic upgrade head` и завершается; backend стартует после него и схему сам не меняет.

- Консоль: http://localhost:3000
- API: http://localhost:8000 (`GET /health`)
- PostgreSQL: `127.0.0.1:5432` (только dev)
- Qdrant: `127.0.0.1:6333`
- Redis: `127.0.0.1:6379`

Первый администратор создаётся через форму регистрации. Пока в системе нет администратора, открыта только первичная регистрация.

Без Docker backend можно поднять отдельно, если PostgreSQL, Redis и Qdrant уже доступны:

```bash
cd backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Новая ревизия: `make migration message="описание"`. Проверка, что ORM совпадает со схемой: `make migration-check`. Текущая ревизия: `make db-current`.

`requirements-dev.txt` ставит runtime-зависимости и инструменты разработки. Для образа production достаточно `pip install -r requirements.txt`. Поддерживаются Python 3.11 и 3.12. Команды из корня репозитория собраны в `Makefile` (`make install`, `make dev`, `make test`).

```bash
cd frontend && npm install && npm run dev
cd widget && npm install && npm run dev
```

`bootstrap-env.sh` создаёт недостающие значения в `.env` через `backend/env_bootstrap.py`. Тот же шаг выполняет `deploy.sh` перед запуском стека.

## Тесты

```bash
make test-unit          # без PostgreSQL, Redis, Qdrant и LLM
make test-backend       # PostgreSQL, база с именем *_test
make test-integration   # PostgreSQL и Qdrant на localhost:6333
make test-e2e           # нужен Docker
```

`make test` запускает backend, frontend и widget. Backend-тесты с маркером `database` ходят в отдельную базу `basjoo_test` и отказываются работать с базой, имя которой не кончается на `_test`. Маркер `integration` дополнительно создаёт коллекцию в Qdrant. Подробности — в [tests/README.md](tests/README.md).

Резервная копия PostgreSQL:

```bash
docker compose --profile dev exec postgres pg_dump -U basjoo basjoo > basjoo.sql
```

Восстановление в пустую базу того же имени:

```bash
docker compose --profile dev exec -T postgres psql -U basjoo -d basjoo < basjoo.sql
```

Каталог `backend/data` и том `backend-data` по-прежнему хранят ключ шифрования и загруженные файлы. Коллекции Qdrant лежат в томе `qdrant-data`. Эти три части нужно копировать вместе со снимком PostgreSQL, иначе ключи и векторы разъедутся с строками.

После изменений виджета: `npm run sync-widget`. Команда пересобирает бандл и копирует его в `backend/static/sdk.js`. Этот файл отдаётся backend и должен совпадать с `widget/dist/basjoo-widget.min.js`.

Backend gettext-каталоги: `backend/app/i18n/locales/*/LC_MESSAGES/messages.po`. Скомпилированные `.mo` **коммитятся** в репозиторий (в runtime-образе нет `msgfmt`). Обновление: `python3 backend/scripts/compile_mo.py`. Поддерживаемые локали API: `ru-RU` (по умолчанию) и `en-US`.

## Production

На Ubuntu или Debian из корня репозитория:

```bash
sudo sh install-deploy.sh
```

Скрипт ставит Docker, синхронизирует дерево и вызывает `deploy.sh`. Либо только запуск уже собранного дерева:

```bash
sh deploy.sh
```

`deploy.sh` включает профиль `prod`: PostgreSQL без внешнего порта, миграцию, backend, консоль, nginx, Redis, Qdrant и сервис загрузки страниц. Nginx публикует порт 80 и порт 443, если в `./ssl` лежат сертификат и ключ. Тома `postgres-data`, `backend-data`, `redis-data`, `qdrant-data` и `local-embed-cache` при повторном деплое сохраняются. `docker compose down -v` их удаляет.

`install-deploy.sh`, запущенный **из копии репозитория**, использует текущий checkout и не клонирует remote. Запущенный **не из репозитория**, скрипт **не** клонирует upstream Basjoo по умолчанию: задайте `BASJOO_REPO_URL` или `REPO_URL` (git URL этого форка), иначе установка завершится с ошибкой.

## Переменные окружения

Шаблон без секретов — `.env.example`. Пустые `SECRET_KEY` и `ENCRYPTION_KEY` приложение генерирует и сохраняет в `/app/data`.

| Переменная | Назначение |
|---|---|
| `DATABASE_URL` | Необязательный `postgresql+asyncpg://...`. Пустое значение собирается из `POSTGRES_*` |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT` | Подключение к PostgreSQL. В production пароль задаёт `env_bootstrap.py`, значение по умолчанию не используется |
| `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT` | Пул SQLAlchemy |
| `REDIS_URL` | Лимиты и кэш |
| `QDRANT_URL` | Векторное хранилище |
| `SECRET_KEY`, `ENCRYPTION_KEY` | JWT и шифрование ключей провайдеров |
| `DEFAULT_AGENT_ID` | Стабильный id агента для уже выданных вставок виджета |
| `PUBLIC_BASE_URL` | Внешний адрес, из которого собирается код вставки |
| `ALLOWED_ORIGINS` | CORS. В production сузьте список |
| `TRUSTED_PROXY_IPS` | Кто имеет право задавать `X-Forwarded-For`. В Compose по умолчанию `172.16.0.0/12` |
| `SSRF_PROTECTION_ENABLED` | `false` по умолчанию. Включает запрет частных адресов при загрузке URL и (вместе с доверенными хостами) для LLM `api_base` |
| `LLM_TRUSTED_BASE_URL_HOSTS` | Список hostnames через запятую, которым разрешён LLM Base URL (локальные Ollama/vLLM), например `localhost,host.docker.internal` |
| `DEEPSEEK_API_KEY` и ключи других провайдеров | Необязательные bootstrap-ключи. Рабочие ключи агентов задаются в консоли и хранятся зашифрованными |
| `LOCAL_EMBEDDING_BASE_URL`, `LOCAL_EMBEDDING_MODEL` | Локальный провайдер эмбеддингов |
| `REQUIRE_SECRET_KEY` | В production-сервисе Compose — отказ стартовать со сгенерированным секретом |
| `SERVER_DOMAIN` | Канонический host для nginx |
| `SCRAPLING_SERVICE_URL` | Адрес сервиса загрузки страниц |

Не коммитьте `.env`.

## Подключение LLM (YandexGPT и OpenAI Compatible)

Ключи и параметры модели хранятся **на агенте** (Fernet), не в публичном конфиге виджета.

### YandexGPT (Yandex Cloud AI Studio)

1. В [Yandex Cloud](https://console.yandex.cloud/) создайте каталог и сервисный аккаунт с ролью `ai.languageModels.user`.
2. Создайте API-ключ сервисного аккаунта. Скопируйте **Folder ID** каталога.
3. В консоли агента выберите провайдер **YandexGPT** и заполните:

| Поле | Пример |
|---|---|
| API Key | ключ сервисного аккаунта |
| Folder ID | `b1g…` |
| API Base URL | `https://ai.api.cloud.yandex.net/v1` |
| Model | `yandexgpt/latest` (или полный URI `gpt://<folder_id>/yandexgpt/latest`) |
| Temperature / Max tokens | по необходимости |

Платформа отправляет запросы через OpenAI-совместимый `/v1/chat/completions`, добавляет `project` / `x-folder-id` и по умолчанию `x-data-logging-enabled: false` (запрос не логировать промпты на стороне Yandex; это **не** гарантия отсутствия обработки данных).

Нажмите сохранение — при указании нового ключа выполняется **Test Connection**.

### Универсальный OpenAI Compatible

Выберите **OpenAI Compatible** и укажите Base URL, API Key и имя модели (DeepSeek, OpenRouter, локальный прокси, vLLM и т.п.). Отдельный класс на каждого поставщика не нужен: отличаются только URL и модель.

Локальные LLM на `localhost` разрешены только если hostname указан в `LLM_TRUSTED_BASE_URL_HOSTS`.

### Ручной live smoke test (платный вызов)

Только с вашим ключом, без персональных данных:

```bash
export YANDEX_API_KEY=...
export YANDEX_FOLDER_ID=...
curl -sS https://ai.api.cloud.yandex.net/v1/chat/completions \
  -H "Authorization: Bearer $YANDEX_API_KEY" \
  -H "x-folder-id: $YANDEX_FOLDER_ID" \
  -H "Content-Type: application/json" \
  -d "{\"model\":\"gpt://$YANDEX_FOLDER_ID/yandexgpt/latest\",\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}],\"max_tokens\":16}"
```

### Известные ограничения

- Tool Calling / Skills пока не реализованы.
- Учёт токенов берётся из ответа провайдера; если usage нет — данные не подставляются нулями.
- Отключение логирования на стороне Yandex не означает полное отсутствие хранения/обработки на инфраструктуре провайдера.

## Виджет

В консоли код вставки — один тег. Origin берётся из `PUBLIC_BASE_URL` или из заголовков прокси:

```html
<script src="https://your-host/api/v1/agents/AGENT_ID/embed.js" async></script>
```

Локальная страница разработчика виджета: `widget/example/index.html` (`cd widget && npm run dev`). Backend также отдаёт страницу проверки по маршруту `/widget-demo`.

## Лицензия

MIT. Copyright (c) 2026 haoyiyin. Текст лицензии — в [LICENSE](LICENSE). Уведомление об авторских правах нужно сохранять в копиях проекта.
