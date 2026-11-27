"""Точка входа FastAPI (modular monolith)."""

from contextlib import asynccontextmanager
import logging
import os
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from app.core.config import settings
from app.core.logging import (
    clear_context,
    log_event,
    new_request_id,
    reset_request_id,
    safe_error_message,
    set_request_id,
    setup_logging,
)

# Логирование до импортов модулей, которые пишут startup-сообщения.
setup_logging()
logger = logging.getLogger(__name__)

import app.core.database as database
from app.core.constants import DEFAULT_BODY_SIZE_LIMIT, FILE_UPLOAD_BODY_LIMIT
from app.core.database import init_db
from app.integrations.redis.service import close_redis, get_redis
from app.middleware import RateLimitMiddleware, apply_cors_headers
from app.middleware.rate_limit import apply_cors_headers as apply_early_cors_headers
from app.modules.agents.router import router as agents_router
from app.modules.analytics.router import router as analytics_router
from app.modules.auth.router import router as auth_router
from app.modules.chat.attachments_router import router as attachments_router
from app.modules.chat.macros_router import router as macros_router
from app.modules.chat.router import router as chat_router
from app.modules.knowledge.qa_router import router as qa_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.knowledge.scheduler import (
    agent_purge_scheduler,
    document_processing_scheduler,
    history_cleanup_scheduler,
    outcome_classifier_scheduler,
    session_auto_close_scheduler,
    url_fetch_scheduler,
    webhook_delivery_scheduler,
)
from app.modules.leads.router import router as leads_router
from app.i18n.core import I18nMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI):
    test_mode = os.getenv("BASJOO_TEST_MODE") == "1"

    log_event(
        logger,
        logging.INFO,
        "Инициализация базы данных…",
        event="app.database.init.start",
    )
    await init_db()
    log_event(
        logger,
        logging.INFO,
        "Инициализация базы данных завершена",
        event="app.database.init.completed",
    )

    if not test_mode:
        log_event(
            logger,
            logging.INFO,
            "Подключение к Redis…",
            event="app.redis.connect.start",
        )
        try:
            redis = await get_redis()
            if await redis.health_check():
                log_event(
                    logger,
                    logging.INFO,
                    "Подключение к Redis успешно",
                    event="app.redis.connect.ok",
                )
            else:
                log_event(
                    logger,
                    logging.WARNING,
                    "Проверка Redis не пройдена, используется in-memory лимитер",
                    event="app.redis.connect.degraded",
                )
        except Exception as e:
            log_event(
                logger,
                logging.WARNING,
                "Не удалось инициализировать Redis, используется in-memory лимитер: %s",
                safe_error_message(e),
                event="app.redis.connect.failed",
            )

        log_event(logger, logging.INFO, "Запуск планировщиков…", event="app.scheduler.start")
        url_fetch_scheduler.start()
        history_cleanup_scheduler.start()
        session_auto_close_scheduler.start()
        await agent_purge_scheduler.purge_expired_agents()
        agent_purge_scheduler.start()
        document_processing_scheduler.start()
        webhook_delivery_scheduler.start()
        outcome_classifier_scheduler.start()
        log_event(
            logger,
            logging.INFO,
            "Планировщики запущены",
            event="app.scheduler.started",
        )
    else:
        log_event(
            logger,
            logging.INFO,
            "Тестовый режим: Redis и планировщики не запускаются",
            event="app.test_mode",
        )

    yield

    if not test_mode:
        log_event(logger, logging.INFO, "Остановка планировщиков…", event="app.scheduler.stop")
        url_fetch_scheduler.stop()
        history_cleanup_scheduler.stop()
        session_auto_close_scheduler.stop()
        agent_purge_scheduler.stop()
        document_processing_scheduler.stop()
        webhook_delivery_scheduler.stop()
        outcome_classifier_scheduler.stop()
        log_event(
            logger,
            logging.INFO,
            "Закрытие соединения с Redis…",
            event="app.redis.close",
        )
        await close_redis()
        await database.engine.dispose()

    log_event(logger, logging.INFO, "Приложение остановлено", event="app.shutdown")
    clear_context()


app = FastAPI(
    title=settings.app_name,
    description="Платформа AI-ассистентов",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=False,
    allow_methods=settings.cors_methods_list,
    allow_headers=settings.cors_headers_list,
)


@app.middleware("http")
async def cors_for_file_protocol(request, call_next):
    """Та же early-response CORS-политика и для обычных ответов."""
    response = await call_next(request)
    return apply_early_cors_headers(request, response)


app.add_middleware(I18nMiddleware)

app.add_middleware(
    RateLimitMiddleware,
    requests_per_minute=settings.rate_limit_per_minute,
    burst_size=settings.rate_limit_burst_size,
)


@app.middleware("http")
async def request_context_and_logging(request, call_next):
    """request_id, лимит размера тела, логирование значимых исходов запроса."""
    incoming = request.headers.get("x-request-id") or request.headers.get("X-Request-ID")
    request_id = (incoming or "").strip() or new_request_id()
    token = set_request_id(request_id)
    started = time.monotonic()

    content_length = request.headers.get("content-length")
    if content_length:
        content_length = int(content_length)
        path = request.url.path

        if path.endswith("/files:upload"):
            max_size = FILE_UPLOAD_BODY_LIMIT
        else:
            max_size = DEFAULT_BODY_SIZE_LIMIT
        if content_length > max_size:
            log_event(
                logger,
                logging.WARNING,
                "Тело запроса слишком большое: %s байт",
                content_length,
                event="http.request.too_large",
                method=request.method,
                path=path,
                status_code=413,
            )
            response = JSONResponse(
                status_code=413,
                content={
                    "detail": f"Тело запроса слишком большое, максимум {max_size // (1024 * 1024)} МБ"
                },
            )
            response.headers["X-Request-ID"] = request_id
            reset_request_id(token)
            return apply_cors_headers(request, response)

    logger.debug(
        "HTTP-запрос: %s %s",
        request.method,
        request.url.path,
        extra={"event": "http.request.start", "method": request.method, "path": request.url.path},
    )
    try:
        response = await call_next(request)
        duration_ms = int((time.monotonic() - started) * 1000)
        if response.status_code >= 400:
            level = logging.INFO if response.status_code < 500 else logging.ERROR
            log_event(
                logger,
                level,
                "HTTP-ответ: %s %s → %s",
                request.method,
                request.url.path,
                response.status_code,
                event="http.request.completed",
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                duration_ms=duration_ms,
            )
        else:
            logger.debug(
                "HTTP-ответ: %s %s → %s (%s мс)",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
                extra={
                    "event": "http.request.completed",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
        response.headers["X-Request-ID"] = request_id
        return response
    except Exception as e:
        log_event(
            logger,
            logging.ERROR,
            "Ошибка обработки запроса %s %s: %s",
            request.method,
            request.url.path,
            safe_error_message(e),
            event="http.request.failed",
            method=request.method,
            path=request.url.path,
        )
        logger.exception("Необработанное исключение HTTP")
        raise
    finally:
        reset_request_id(token)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request, exc):
    """JSON для необработанных исключений вместо plain-text 500."""
    log_event(
        logging.getLogger("app.main"),
        logging.ERROR,
        "Необработанное исключение: %s %s: %s",
        request.method,
        request.url.path,
        safe_error_message(exc),
        event="http.unhandled_exception",
        method=request.method,
        path=request.url.path,
    )
    logging.getLogger("app.main").exception("Трассировка необработанного исключения")
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )


# Auth API (логин/регистрация фронта)
app.include_router(auth_router, prefix="/api/admin", tags=["auth"])

# v1 API — порядок важен: static/dynamic пути могут конфликтовать
app.include_router(agents_router, tags=["v1"])
app.include_router(chat_router, tags=["v1"])
app.include_router(knowledge_router, tags=["knowledge-bases"])
app.include_router(qa_router, tags=["qa"])
app.include_router(leads_router, tags=["leads"])
app.include_router(analytics_router, tags=["analytics"])
app.include_router(attachments_router, tags=["attachments"])
app.include_router(macros_router, tags=["macros"])


_STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")


@app.get("/sdk.js")
async def get_sdk_js():
    """Отдаёт собранный бандл виджета (`sdk.js`)."""
    sdk_path = os.path.join(_STATIC_DIR, "sdk.js")
    if os.path.exists(sdk_path):
        return FileResponse(sdk_path, media_type="application/javascript")
    return {"error": "SDK not found"}


@app.get("/basjoo-logo.png")
async def get_logo():
    """Отдаёт логотип виджета (имя файла сохранено для совместимости embed)."""
    logo_path = os.path.join(_STATIC_DIR, "basjoo-logo.png")
    if os.path.exists(logo_path):
        return FileResponse(logo_path, media_type="image/png")
    return {"error": "Logo not found"}


@app.get("/widget-demo", response_class=HTMLResponse)
async def get_widget_demo():
    """Демо-страница встраивания виджета для ручной проверки."""
    demo_path = os.path.join(_STATIC_DIR, "widget-demo.html")
    if os.path.exists(demo_path):
        with open(demo_path, "r", encoding="utf-8") as f:
            return f.read()
    return "<h1>Error: Demo page not found</h1>"


@app.get("/health")
async def health_check():
    """Проверка живости процесса (без проверки зависимостей)."""
    return {"status": "healthy"}


@app.get("/")
async def root():
    """Краткая информация об API для ручного открытия корня."""
    return {
        "message": f"Welcome to {settings.app_name} API",
        "version": "1.0.0",
        "docs": "/docs",
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=settings.app_port,
        reload=True,
        log_level=settings.log_level,
    )
