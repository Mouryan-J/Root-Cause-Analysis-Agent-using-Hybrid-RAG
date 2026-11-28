"""Deployment config must match what the app actually reads.

docker-compose.yml used to set QDRANT_HOST/QDRANT_PORT, which Settings ignores
(it reads QDRANT_URL), so vector search silently never ran under Compose.
"""
import re
from pathlib import Path

import yaml

from rootcause.core.config import Settings

ROOT = Path(__file__).parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
SETTINGS_VARS = {name.upper() for name in Settings.model_fields}
# Read by docker-compose.yml itself, not by the app.
COMPOSE_ONLY_VARS = {"NEO4J_LOCAL_PASSWORD"}


def _env_example_vars() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))


def test_every_env_example_var_is_read_by_the_app_or_compose():
    unknown = _env_example_vars() - SETTINGS_VARS - COMPOSE_ONLY_VARS
    assert not unknown, f".env.example sets variables nothing reads: {sorted(unknown)}"


def test_every_api_container_var_is_read_by_the_app():
    api_env = set(COMPOSE["services"]["api"]["environment"])
    unknown = api_env - SETTINGS_VARS
    assert not unknown, f"docker-compose api sets variables the app ignores: {sorted(unknown)}"


def test_compose_points_api_at_the_qdrant_container():
    api_env = COMPOSE["services"]["api"]["environment"]
    assert api_env["QDRANT_URL"] == "http://qdrant:6333"
    assert "QDRANT_HOST" not in api_env and "QDRANT_PORT" not in api_env


def test_neo4j_password_is_not_hardcoded():
    neo4j_auth = COMPOSE["services"]["neo4j"]["environment"]["NEO4J_AUTH"]
    api_password = COMPOSE["services"]["api"]["environment"]["NEO4J_PASSWORD"]
    for value in (neo4j_auth, api_password):
        assert "${NEO4J_LOCAL_PASSWORD:?" in value, value
    assert neo4j_auth != "neo4j/password"


def test_compose_ports_are_bound_to_localhost_only():
    for name, service in COMPOSE["services"].items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port} on all interfaces"
