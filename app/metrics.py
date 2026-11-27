"""Метрики одного процесса приложения в формате Prometheus."""

import asyncio

from fastapi import Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.logging_setup import log_database_failure
from app.models import Session, SessionStatus


class Metrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "cityduma_http_requests_total", "HTTP requests", ["status"], registry=self.registry
        )
        self.duration = Histogram(
            "cityduma_http_request_duration_seconds", "HTTP latency", registry=self.registry
        )
        self.requests.labels("5xx")

    def observe(self, status: int, duration: float) -> None:
        self.requests.labels(f"{status // 100}xx").inc()
        self.duration.observe(duration)

    async def response(self, request: Request, db: AsyncSession) -> Response:
        held = None
        try:
            async with asyncio.timeout(3):
                held = await db.scalar(
                    select(func.count())
                    .select_from(Session)
                    .where(Session.status == SessionStatus.held)
                )
        except Exception as exc:
            log_database_failure(request, exc)

        # Состояние и предметная метрика относятся к текущему scrape.
        # При потере БД значение количества заседаний неизвестно.
        database = GaugeMetricFamily(
            "cityduma_database_up", "Database query succeeded", value=int(held is not None)
        )
        sessions = GaugeMetricFamily(
            "cityduma_held_sessions", "Held sessions in the shared database"
        )
        if held is not None:
            sessions.add_metric([], held)
        payload = generate_latest(self.registry)
        return Response(
            payload + render_gauges(database, sessions),
            headers={"Content-Type": CONTENT_TYPE_LATEST},
        )


def render_gauges(*gauges: GaugeMetricFamily) -> bytes:
    class Snapshot:
        def collect(self):
            yield from gauges

    registry = CollectorRegistry()
    registry.register(Snapshot())
    return generate_latest(registry)
