"""
API tests for the FastAPI app using TestClient, with databases mocked.

The real-Postgres tests are in test_postgres.py.
"""
import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    """Create a TestClient with all DB dependencies mocked.

    The patches target rootcause.api.app, where the lifespan looks the
    functions up. Patching rootcause.db.* (as before) had no effect, so the
    lifespan tried to reach a real Postgres and every test here errored.
    """
    with (
        patch("rootcause.api.app.init_postgres", new_callable=AsyncMock),
        patch("rootcause.api.app.close_postgres", new_callable=AsyncMock),
        patch("rootcause.api.app._OPTIONAL_DBS", []),
        patch("rootcause.api.app.init_otel"),
    ):
        from rootcause.api.app import create_app
        app = create_app()
        with TestClient(app, raise_server_exceptions=True) as c:
            yield c


def test_health_returns_ok(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "version" in data
    assert "timestamp" in data


def test_health_includes_environment(client):
    resp = client.get("/health")
    assert "environment" in resp.json()


def test_analyze_requires_auth_when_key_set(client):
    with patch("rootcause.core.security.get_settings") as mock:
        mock.return_value.api_secret_key = "secret"
        mock.return_value.public_mode = False
        resp = client.post("/incidents/analyze", json={
            "title": "Test", "description": "test", "service": "svc", "severity": "low",
        })
        assert resp.status_code == 401


def test_analyze_accepts_valid_request(client):
    incident_id = uuid.uuid4()
    mock_incident = MagicMock()
    mock_incident.id = incident_id
    mock_incident.status = "queued"
    mock_incident.created_at = datetime.now(UTC)

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.add = MagicMock()

    with (
        patch("rootcause.core.security.get_settings") as sec_mock,
        patch("rootcause.api.routes.incidents.get_session") as sess_mock,
        patch("rootcause.api.routes.incidents.queue.enqueue", new_callable=AsyncMock) as enqueue,
    ):
        sec_mock.return_value.api_secret_key = ""
        sec_mock.return_value.public_mode = False
        sess_mock.return_value = mock_session

        resp = client.post("/incidents/analyze", json={
            "title": "DB down",
            "description": "Database is not responding",
            "service": "payment-service",
            "severity": "critical",
            "started_at": datetime.now(UTC).isoformat(),
        })
        assert resp.status_code == 202
        assert resp.json()["status"] == "queued"
        mock_session.add.assert_called_once()  # the incident
        enqueue.assert_awaited_once()  # and its job, in the same session (transaction)
        assert enqueue.await_args.args[0] is mock_session


def test_analyze_rejects_logs_over_the_limit(client):
    from rootcause.api.schemas.incident import MAX_LOG_CHARS

    with patch("rootcause.core.security.get_settings") as sec_mock:
        sec_mock.return_value.api_secret_key = ""
        sec_mock.return_value.public_mode = False
        resp = client.post("/incidents/analyze", json={
            "title": "t", "description": "d", "service": "s", "severity": "low",
            "started_at": datetime.now(UTC).isoformat(), "logs": "x" * (MAX_LOG_CHARS + 1),
        })
    assert resp.status_code == 422


def test_document_endpoint_serves_a_runbook(client):
    with patch("rootcause.core.security.get_settings") as sec_mock:
        sec_mock.return_value.api_secret_key = ""
        sec_mock.return_value.public_mode = False
        resp = client.get("/documents/rb-001")
        missing = client.get("/documents/RB-999")
    assert resp.status_code == 200
    body = resp.json()
    assert body["doc_id"] == "RB-001" and body["source"] == "runbook"
    assert "## Remediation" in body["content"]
    assert missing.status_code == 404


def test_samples_endpoint_lists_sample_incidents(client):
    with patch("rootcause.core.security.get_settings") as sec_mock:
        sec_mock.return_value.api_secret_key = ""
        sec_mock.return_value.public_mode = False
        resp = client.get("/samples/")
    assert resp.status_code == 200
    samples = resp.json()
    assert len(samples) >= 3
    assert all(s["title"] and s["service"] and s["description"] for s in samples)


def test_get_incident_returns_404_for_unknown(client):
    unknown_id = uuid.uuid4()

    mock_session = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.get = AsyncMock(return_value=None)

    with (
        patch("rootcause.core.security.get_settings") as sec_mock,
        patch("rootcause.api.routes.incidents.get_session") as sess_mock,
    ):
        sec_mock.return_value.api_secret_key = ""
        sec_mock.return_value.public_mode = False
        sess_mock.return_value = mock_session

        resp = client.get(f"/incidents/{unknown_id}")
        assert resp.status_code == 404
