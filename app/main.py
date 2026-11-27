"""Main FastAPI application entry point."""

import asyncio
import os
import socket
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import User, current_user
from app.database import engine, get_db
from app.logging_setup import API_PREFIX, log_database_failure, logger, setup_logging
from app.logging_setup import install as install_logging
from app.metrics import Metrics
from app.routers import agenda, attendance, commissions, deputies, sessions

APP_VERSION = "0.8.0"

# Идентификатор экземпляра: при нескольких копиях за балансировщиком (ЛР4)
# видно, какой экземпляр обработал запрос. В контейнере hostname = id контейнера.
INSTANCE_ID = os.getenv("INSTANCE_ID") or socket.gethostname()

setup_logging()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("City Duma started: version=%s instance=%s", APP_VERSION, INSTANCE_ID)
    yield
    # корректное завершение по SIGTERM: uvicorn перестаёт принимать запросы,
    # дожидается текущих, затем закрываются соединения с БД
    logger.info("Graceful shutdown: closing database connections (instance=%s)", INSTANCE_ID)
    await engine.dispose()


app = FastAPI(
    title="Городская Дума",
    description="Система учёта депутатов, комиссий, заседаний и посещаемости",
    version=APP_VERSION,
    lifespan=lifespan,
)
metrics = Metrics()
install_logging(app, metrics.observe)


@app.middleware("http")
async def add_instance_header(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Instance-ID"] = INSTANCE_ID
    return response


# ─── Routers ──────────────────────────────────────────────────────────────────
app.include_router(deputies.router, prefix=API_PREFIX)
app.include_router(commissions.router, prefix=API_PREFIX)
app.include_router(sessions.router, prefix=API_PREFIX)
app.include_router(attendance.router, prefix=API_PREFIX)
app.include_router(agenda.router, prefix=API_PREFIX)

# ─── Templates ────────────────────────────────────────────────────────────────
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))


# ─── Health check ─────────────────────────────────────────────────────────────
@app.get("/health", tags=["system"])
async def health(request: Request, db: AsyncSession = Depends(get_db)):
    """Service health check — проверяет соединение с БД."""
    db_status = "ok"
    try:
        async with asyncio.timeout(3):
            await db.execute(text("SELECT 1"))
    except Exception as exc:  # health должен отвечать даже при недоступной БД
        log_database_failure(request, exc)
        db_status = "error"
    return {
        "status": "ok",
        "database": db_status,
        "version": APP_VERSION,
        "instance": INSTANCE_ID,
    }


@app.get("/metrics", include_in_schema=False)
async def prometheus_metrics(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    return await metrics.response(request, db)


# ─── Авторизация ──────────────────────────────────────────────────────────────
@app.get("/api/v1/auth/me", tags=["auth"])
async def who_am_i(user: User = Depends(current_user)):
    """Проверка учётных данных: возвращает логин и роль текущего пользователя."""
    return {"username": user.username, "role": user.role}


# ─── Версия работающего релиза (ЛР6) ─────────────────────────────────────────
@app.get("/version", tags=["system"])
async def version():
    """Какая версия работает: версия кода, коммит и время сборки образа.

    APP_COMMIT и APP_BUILD_TIME задаются при сборке образа (Dockerfile, ARG → ENV);
    по ним проверка после развёртывания убеждается, что запущен нужный тег.
    """
    return {
        "version": APP_VERSION,
        "commit": os.getenv("APP_COMMIT", "unknown"),
        "build_time": os.getenv("APP_BUILD_TIME", "unknown"),
        "environment": os.getenv("APP_ENV", "development"),
        "instance": INSTANCE_ID,
    }


# ─── Web UI routes ────────────────────────────────────────────────────────────
@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(request=request, name="index.html")


@app.get("/ui/deputies", response_class=HTMLResponse)
async def ui_deputies(request: Request):
    return templates.TemplateResponse(request=request, name="deputies.html")


@app.get("/ui/commissions", response_class=HTMLResponse)
async def ui_commissions(request: Request):
    return templates.TemplateResponse(request=request, name="commissions.html")


@app.get("/ui/sessions", response_class=HTMLResponse)
async def ui_sessions(request: Request):
    return templates.TemplateResponse(request=request, name="sessions.html")


@app.get("/ui/attendance", response_class=HTMLResponse)
async def ui_attendance(request: Request):
    return templates.TemplateResponse(request=request, name="attendance.html")
