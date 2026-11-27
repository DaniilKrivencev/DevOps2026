"""Проверка телеметрии и деградации при недоступности БД."""

import json

import pytest
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import update

from app.database import get_db
from app.logging_setup import JsonFormatter
from app.main import app
from app.models import Session, SessionStatus

pytestmark = pytest.mark.integration


def samples(body, name):
    return [
        sample.value
        for family in text_string_to_metric_families(body)
        for sample in family.samples
        if sample.name == name and sample.labels.get("status", "5xx") == "5xx"
    ]


async def test_metrics_follow_request_and_database(client, db_session, make_session):
    session = await make_session()
    initial = await client.get("/metrics")
    assert initial.status_code == 200
    assert samples(initial.text, "cityduma_database_up") == [1]
    assert samples(initial.text, "cityduma_held_sessions") == [0]
    await db_session.execute(
        update(Session).where(Session.id == session["id"]).values(status=SessionStatus.held)
    )
    await db_session.commit()
    await client.get("/version")
    final = await client.get("/metrics")
    assert samples(final.text, "cityduma_held_sessions") == [1]
    assert samples(final.text, "cityduma_http_request_duration_seconds_count") == [
        samples(initial.text, "cityduma_http_request_duration_seconds_count")[0] + 1
    ]


async def test_database_failure_keeps_metrics_and_sanitizes_diagnostics(
    client, caplog, monkeypatch
):
    before = await client.get("/metrics")

    class UnavailableDatabase:
        async def execute(self, *_args):
            raise ConnectionError("db-password-marker")

        scalar = execute

    async def unavailable_db():
        yield UnavailableDatabase()

    monkeypatch.setitem(app.dependency_overrides, get_db, unavailable_db)
    health = await client.get("/health")
    assert health.json()["database"] == "error"
    failed = await client.get("/api/v1/deputies/")
    assert failed.status_code == 500
    after = await client.get("/metrics")
    assert after.status_code == 200
    assert samples(after.text, "cityduma_database_up") == [0]
    assert samples(after.text, "cityduma_held_sessions") == []
    assert samples(after.text, "cityduma_http_requests_total") == [
        samples(before.text, "cityduma_http_requests_total")[0] + 1
    ]
    records = [r for r in caplog.records if getattr(r, "event", "") == "database_unavailable"]
    assert {r.operation for r in records} == {"/health", "/metrics"}
    assert {r.request_id for r in records} == {
        health.headers["X-Request-ID"],
        after.headers["X-Request-ID"],
    }
    for record in records:
        data = JsonFormatter().format(record)
        assert json.loads(data)["error_type"] == "ConnectionError"
        assert "db-password-marker" not in data
