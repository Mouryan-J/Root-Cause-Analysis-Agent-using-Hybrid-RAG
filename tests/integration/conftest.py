"""Fixtures for the real-Postgres tests (skipped unless TEST_DATABASE_URL is set)."""
import os

import httpx
import pytest
from sqlalchemy import text

from rootcause.core.config import get_settings

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "")

INCIDENT = {
    "title": "Checkout requests failing with 500s",
    "description": "checkout-service returns HTTP 500 for 40% of requests since 14:02 UTC.",
    "service": "checkout-service",
    "severity": "high",
    "logs": "14:02:12 FATAL: remaining connection slots are reserved\n14:02:13 INFO retrying",
    "metrics": {"db_connections": 197, "db_max_connections": 200},
    "labels": {"team": "payments"},
}


@pytest.fixture()
async def db(monkeypatch):
    """A fresh schema state: the app's tables, truncated."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    get_settings.cache_clear()
    from rootcause.db import postgres

    await postgres.init_postgres()
    async with postgres._engine.begin() as conn:
        await conn.execute(text("TRUNCATE incidents, analysis_jobs, feedback CASCADE"))
    yield postgres
    await postgres.close_postgres()


@pytest.fixture()
async def api(db):
    """The FastAPI app on the test database, in this test's event loop."""
    from rootcause.api.app import create_app

    transport = httpx.ASGITransport(app=create_app())  # no lifespan: the db fixture set Postgres up
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
