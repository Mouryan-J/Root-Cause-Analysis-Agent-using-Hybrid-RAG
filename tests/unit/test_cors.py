"""CORS must only allow the configured frontend origin(s), never '*' by default."""
import pytest
from fastapi.testclient import TestClient

from rootcause.core.config import get_settings

ALLOWED = "http://localhost:3000"
EVIL = "https://evil.example"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", ALLOWED)
    get_settings.cache_clear()
    from rootcause.api.app import create_app

    # No `with`: the lifespan (database startup) is not needed for these checks.
    return TestClient(create_app())


def _preflight(client, origin):
    return client.options(
        "/incidents/analyze",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )


def test_preflight_from_allowed_origin_succeeds(client):
    resp = _preflight(client, ALLOWED)
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ALLOWED


def test_preflight_from_other_origin_is_rejected(client):
    resp = _preflight(client, EVIL)
    assert resp.status_code == 400
    assert "access-control-allow-origin" not in resp.headers


def test_simple_request_from_other_origin_gets_no_cors_header(client):
    resp = client.get("/health", headers={"Origin": EVIL})
    assert resp.status_code == 200  # CORS is enforced by the browser, not the server
    assert "access-control-allow-origin" not in resp.headers


def test_simple_request_from_allowed_origin_gets_cors_header(client):
    resp = client.get("/health", headers={"Origin": ALLOWED})
    assert resp.headers["access-control-allow-origin"] == ALLOWED


def test_default_origins_are_localhost_only():
    from rootcause.core.config import Settings

    origins = Settings(_env_file=None).cors_origin_list
    assert "*" not in origins
    assert all(o.startswith(("http://localhost", "http://127.0.0.1")) for o in origins)
