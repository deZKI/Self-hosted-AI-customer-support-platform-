# Платформа AI-консультантов

Self-hosted платформа AI-консультантов для бизнеса: настраиваемые агенты, базы знаний с RAG, встраиваемый виджет и внешние интеграции. Данные приложения хранятся локально (SQLite). Вызовы языковых моделей и эмбеддингов уходят к выбранному провайдеру.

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
| API | Python 3.11, FastAPI, SQLAlchemy, SQLite |
| Очереди и лимиты | Redis |
| Векторы | Qdrant, эмбеддинги через OpenAI-совместимый API или локальный TEI |
| Загрузка страниц | Отдельный сервис на crawl4ai, запасной путь curl_cffi / readability |
| Консоль | React 18, Vite, react-router 7 |
| Виджет | TypeScript, esbuild |
| Публикация | Docker Compose, nginx |

## Архитектура

Консоль и виджет ходят в FastAPI. Публичный чат (`POST /api/v1/chat/stream`) сначала коротко читает базу, затем стримит ответ модели без удержания соединения с SQLite. Текст базы знаний режется на чанки, эмбеддится и пишется в отдельную коллекцию Qdrant на каждую базу. Один агент связан с одной базой через `agents.kb_id`.

В production nginx принимает HTTP/HTTPS и проксирует консоль и API. В dev Vite на порту 3000 проксирует `/api` на backend.

## Структура

| Путь | Назначение |
|---|---|
| `backend/` | FastAPI: маршруты, сервисы, модели, миграции SQLite, тесты |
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
docker compose --profile dev up -d
```

- Консоль: http://localhost:3000
- API: http://localhost:8000 (`GET /health`)
- Qdrant: `127.0.0.1:6333`
- Redis: `127.0.0.1:6379`

Первый администратор создаётся через форму регистрации. Пока в системе нет администратора, открыта только первичная регистрация.

Без Docker backend можно поднять отдельно, если Redis и Qdrant уже доступны:

```bash
cd backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python3 main.py
```

```bash
cd frontend && npm install && npm run dev
cd widget && npm install && npm run dev
```

`bootstrap-env.sh` создаёт недостающие значения в `.env` через `backend/env_bootstrap.py`. Тот же шаг выполняет `deploy.sh` перед запуском стека.

## Тесты

```bash
cd backend && source venv/bin/activate && pytest
cd frontend && npm run build && npm run typecheck && npm run test
cd widget && npm run build && npm test
npm run typecheck:e2e
npm run test:e2e
```

`npm run test:e2e` поднимает dev-стек и гоняет smoke-набор Playwright. `npm run test:e2e:prod` требует уже запущенный `docker compose --profile prod`. Подробности режимов — в [tests/README.md](tests/README.md).

После изменений виджета: `npm run sync-widget`. Команда пересобирает бандл и копирует его в `backend/static/sdk.js`. Этот файл отдаётся backend и должен совпадать с `widget/dist/basjoo-widget.min.js`.

Часть тестов retrieval обращается к Qdrant. Без запущенного Qdrant они завершаются ошибкой соединения, остальные тесты backend от внешнего Qdrant не зависят. Для asyncio SQLAlchemy нужен пакет `greenlet` (на части платформ он не ставится как жёсткая зависимость SQLAlchemy 2.0.35).

## Production

На Ubuntu или Debian из корня репозитория:

```bash
sudo sh install-deploy.sh
```

Скрипт ставит Docker, синхронизирует дерево и вызывает `deploy.sh`. Либо только запуск уже собранного дерева:

```bash
sh deploy.sh
```

`deploy.sh` включает профиль `prod`: backend, консоль, nginx, Redis, Qdrant, сервис загрузки страниц. Nginx публикует порт 80 и порт 443, если в `./ssl` лежат сертификат и ключ. Тома `backend-data`, `redis-data`, `qdrant-data` и `local-embed-cache` при повторном деплое сохраняются. `docker compose down -v` их удаляет.

`install-deploy.sh`, запущенный не из копии репозитория, по умолчанию клонирует `https://github.com/haoyiyin/basjoo`. Для этого форка задайте `BASJOO_REPO_URL`.

## Переменные окружения

Шаблон без секретов — `.env.example`. Пустые `SECRET_KEY` и `ENCRYPTION_KEY` приложение генерирует и сохраняет в `/app/data`.

| Переменная | Назначение |
|---|---|
| `DATABASE_URL` | SQLite. В Compose: `sqlite:////app/data/basjoo.db` |
| `REDIS_URL` | Лимиты и кэш |
| `QDRANT_URL` | Векторное хранилище |
| `SECRET_KEY`, `ENCRYPTION_KEY` | JWT и шифрование ключей провайдеров |
| `DEFAULT_AGENT_ID` | Стабильный id агента для уже выданных вставок виджета |
| `PUBLIC_BASE_URL` | Внешний адрес, из которого собирается код вставки |
| `ALLOWED_ORIGINS` | CORS. В production сузьте список |
| `TRUSTED_PROXY_IPS` | Кто имеет право задавать `X-Forwarded-For`. В Compose по умолчанию `172.16.0.0/12` |
| `SSRF_PROTECTION_ENABLED` | `false` по умолчанию. Включает запрет частных адресов при загрузке URL |
| `DEEPSEEK_API_KEY` и ключи других провайдеров | Ключи LLM. Рабочие ключи задаются в консоли и хранятся зашифрованными |
| `LOCAL_EMBEDDING_BASE_URL`, `LOCAL_EMBEDDING_MODEL` | Локальный провайдер эмбеддингов |
| `REQUIRE_SECRET_KEY` | В production-сервисе Compose — отказ стартовать со сгенерированным секретом |
| `SERVER_DOMAIN` | Канонический host для nginx |
| `SCRAPLING_SERVICE_URL` | Адрес сервиса загрузки страниц |

Не коммитьте `.env`.

## Виджет

В консоли код вставки — один тег. Origin берётся из `PUBLIC_BASE_URL` или из заголовков прокси:

```html
<script src="https://your-host/api/v1/agents/AGENT_ID/embed.js" async></script>
```

Локальная страница разработчика виджета: `widget/example/index.html` (`cd widget && npm run dev`). Backend также отдаёт страницу проверки по маршруту `/widget-demo`.

## Лицензия

MIT. Copyright (c) 2026 haoyiyin. Текст лицензии — в [LICENSE](LICENSE). Уведомление об авторских правах нужно сохранять в копиях проекта.
