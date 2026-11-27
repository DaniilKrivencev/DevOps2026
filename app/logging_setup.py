"""Журналирование приложения (ЛР1, п. 5).

- уровень задаётся LOG_LEVEL (по умолчанию INFO), формат — LOG_FORMAT=text|json;
- каждый HTTP-запрос журналируется: метод, путь, код ответа, длительность, request id;
- необработанные исключения журналируются по типу, клиент получает 500
  и request id, по которому ошибку можно найти в журнале (journalctl / docker logs).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("cityduma")
access_logger = logging.getLogger("cityduma.access")

TEXT_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
API_PREFIX = "/api/v1"
HTTP_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}


class JsonFormatter(logging.Formatter):
    """Одна строка JSON на событие — удобно для сбора журналов из контейнеров."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "event": getattr(record, "event", "application"),
            "operation": getattr(record, "operation", None),
            "result": getattr(record, "result", None),
            "request_id": getattr(record, "request_id", None),
        }
        for key in ("method", "status", "duration_ms", "error_type"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging() -> None:
    level = os.getenv("LOG_LEVEL", "INFO").upper()
    handler = logging.StreamHandler(sys.stdout)
    if os.getenv("LOG_FORMAT", "json").lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(TEXT_FORMAT))
    root = logging.getLogger("cityduma")
    root.handlers[:] = [handler]
    root.setLevel(level if level in logging.getLevelNamesMapping() else "INFO")
    root.propagate = True


def operation(request: Request) -> str:
    # Шаблон маршрута содержит имена параметров, без пользовательских значений.
    route = getattr(request.scope.get("route"), "path", None)
    if route is None:
        return "<unmatched>"
    if request.url.path.startswith(API_PREFIX + "/") and not route.startswith(API_PREFIX + "/"):
        return API_PREFIX + route
    return route


def log_database_failure(request: Request, exc: Exception) -> None:
    logger.error(
        "database unavailable rid=%s type=%s",
        request.state.request_id,
        type(exc).__name__,
        extra={
            "event": "database_unavailable",
            "operation": operation(request),
            "result": "error",
            "request_id": request.state.request_id,
            "error_type": type(exc).__name__,
        },
    )


def install(app: FastAPI, observe: Callable[[int, float], None] | None = None) -> None:
    """Подключает журналирование запросов и обработчик необработанных ошибок."""

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        request_id = uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            error_type = type(exc).__name__
            response = JSONResponse(
                status_code=500,
                content={"detail": "Internal server error", "request_id": request_id},
            )
        else:
            error_type = None
        duration = time.perf_counter() - started
        status = response.status_code
        method = request.method if request.method in HTTP_METHODS else "OTHER"
        route = operation(request)
        if observe is not None and route not in {"/health", "/metrics"}:
            observe(status, duration)
        if status >= 500:
            level = logging.ERROR
        elif status >= 400:
            level = logging.WARNING
        elif route in {"/health", "/metrics"}:
            level = logging.DEBUG
        else:
            level = logging.INFO
        access_logger.log(
            level,
            "rid=%s %s %s -> %s (%.1f ms)",
            request_id,
            method,
            route,
            status,
            duration * 1000,
            extra={
                "event": "http_request",
                "operation": route,
                "result": "error" if status >= 400 else "ok",
                "request_id": request_id,
                "method": method,
                "status": status,
                "duration_ms": round(duration * 1000, 3),
                "error_type": error_type,
            },
        )
        response.headers["X-Request-ID"] = request_id
        return response
