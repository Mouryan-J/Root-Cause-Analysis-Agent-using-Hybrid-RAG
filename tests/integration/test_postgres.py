"""
API integration tests against a real PostgreSQL.

Set TEST_DATABASE_URL (postgresql+asyncpg://...) to run them. CI starts a
postgres service and sets it. Only the LLM pipeline (run_analysis) is
stubbed, so no paid API is called; the HTTP layer, the background task, the
SQLAlchemy models and the database are all real.
"""
import os
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from rootcause.core.config import get_settings

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set: real-Postgres tests skipped"
)

INCIDENT = {
    "title": "Checkout requests failing with 500s",
    "description": "checkout-service returns HTTP 500 for 40% of requests since 14:02 UTC.",
    "service": "checkout-service",
    "severity": "high",
    "logs": "14:02:12 FATAL: remaining connection slots are reserved",
    "metrics": {"db_connections": 197, "db_max_connections": 200},
    "labels": {"team": "payments"},
}

FINAL_STATE = {
    "root_causes": [
        {
            "description": "Postgres connection exhaustion",
            "confidence": 0.9,
            "evidence": ["FATAL: remaining connection slots are reserved"],
        }
    ],
    "contributing_factors": ["150 idle-in-transaction connections"],
    "remediation_steps": ["Terminate idle connections older than 10 minutes"],
    "summary": "The pool ran out of connections.",
    "runbooks_referenced": ["RB-001"],
    "model_used": "claude-haiku-4-5-20251001",
}


class _BrokenRedis:
    """A Redis that is down: every call raises."""

    async def get(self, key):
        raise ConnectionError("redis down")

    async def setex(self, key, ttl, value):
        raise ConnectionError("redis down")


@pytest.fixture()
def make_client(monkeypatch):
    """Build a TestClient on the real database with a stubbed pipeline.

    Returns a factory: make_client(pipeline=..., redis=None).
    """
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    get_settings.cache_clear()

    from rootcause.api import app as app_module
    from rootcause.api.routes import incidents as incidents_module

    monkeypatch.setattr(app_module, "_OPTIONAL_DBS", [])  # no Redis/Qdrant/Neo4j startup
    monkeypatch.setattr(app_module, "init_otel", lambda env: None)

    clients = []

    def _make(pipeline, redis=None):
        monkeypatch.setattr(incidents_module, "run_analysis", pipeline)
        monkeypatch.setattr(incidents_module, "get_redis", lambda: redis)
        client = TestClient(app_module.create_app())
        client.__enter__()  # runs the lifespan: real init_postgres + create_all
        clients.append(client)
        return client

    yield _make
    for client in clients:
        client.__exit__(None, None, None)


async def _succeeding_pipeline(**kwargs):
    return FINAL_STATE


async def _failing_pipeline(**kwargs):
    raise RuntimeError("LLM pipeline exploded")


def _submit(client) -> str:
    body = {**INCIDENT, "started_at": datetime.now(UTC).isoformat()}
    resp = client.post("/incidents/analyze", json=body)
    assert resp.status_code == 202, resp.text
    assert resp.json()["status"] == "queued"
    return resp.json()["incident_id"]


def test_analysis_is_persisted_and_readable(make_client):
    client = make_client(_succeeding_pipeline)
    incident_id = _submit(client)  # TestClient runs the background task before returning

    result = client.get(f"/incidents/{incident_id}").json()

    assert result["status"] == "complete"
    assert result["model_used"] == "claude-haiku-4-5-20251001"
    assert result["service"] == "checkout-service"
    assert result["root_causes"][0]["description"] == "Postgres connection exhaustion"
    assert result["root_causes"][0]["evidence"] == ["FATAL: remaining connection slots are reserved"]
    assert result["remediation_steps"] == ["Terminate idle connections older than 10 minutes"]
    assert result["runbooks_referenced"] == ["RB-001"]
    assert result["completed_at"] is not None


def test_new_incident_appears_in_history(make_client):
    client = make_client(_succeeding_pipeline)
    incident_id = _submit(client)

    items = client.get("/incidents/?limit=100").json()

    match = [i for i in items if i["incident_id"] == incident_id]
    assert len(match) == 1
    assert match[0]["status"] == "complete"
    assert match[0]["severity"] == "high"


def test_pipeline_error_marks_incident_failed(make_client):
    client = make_client(_failing_pipeline)
    incident_id = _submit(client)

    result = client.get(f"/incidents/{incident_id}").json()

    assert result["status"] == "failed"
    assert result["completed_at"] is not None
    assert result["root_causes"] == []


def test_unknown_incident_is_404(make_client):
    client = make_client(_succeeding_pipeline)
    assert client.get(f"/incidents/{uuid.uuid4()}").status_code == 404


def test_redis_outage_does_not_break_analysis_or_reads(make_client):
    """With Redis down, reads used to 500 and the cache write after a finished
    analysis could mark it failed. The cache is now best-effort."""
    client = make_client(_succeeding_pipeline, redis=_BrokenRedis())
    incident_id = _submit(client)

    resp = client.get(f"/incidents/{incident_id}")

    assert resp.status_code == 200
    assert resp.json()["status"] == "complete"
