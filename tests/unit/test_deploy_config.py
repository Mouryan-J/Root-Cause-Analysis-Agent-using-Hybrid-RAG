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
SERVICES = COMPOSE["services"]
SETTINGS_VARS = {name.upper() for name in Settings.model_fields}
# Read by docker-compose.yml itself, not by the app.
COMPOSE_ONLY_VARS = {"NEO4J_LOCAL_PASSWORD", "POSTGRES_LOCAL_PASSWORD"}
APP_SERVICES = ("api", "worker", "graph-seed")


def _env_example_vars() -> set[str]:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)=", text, re.MULTILINE))


def test_every_env_example_var_is_read_by_the_app_or_compose():
    unknown = _env_example_vars() - SETTINGS_VARS - COMPOSE_ONLY_VARS
    assert not unknown, f".env.example sets variables nothing reads: {sorted(unknown)}"


def test_every_app_container_var_is_read_by_the_app():
    for name in APP_SERVICES:
        unknown = set(SERVICES[name]["environment"]) - SETTINGS_VARS
        assert not unknown, f"docker-compose {name} sets variables the app ignores: {sorted(unknown)}"


def test_compose_keeps_vectors_in_postgres_and_has_no_redis_or_qdrant():
    assert SERVICES["postgres"]["image"].startswith("pgvector/pgvector:")
    assert SERVICES["worker"]["environment"]["VECTOR_STORE"] == "pgvector"
    assert not {"redis", "qdrant"} & set(SERVICES)
    for name in APP_SERVICES:
        env = SERVICES[name]["environment"]
        assert not [k for k in env if k.startswith(("REDIS", "QDRANT"))], name


def test_worker_runs_the_job_queue_and_shares_the_api_database():
    worker = SERVICES["worker"]
    assert worker["command"] == ["python", "-m", "rootcause.worker"]
    assert worker["environment"]["DATABASE_URL"] == SERVICES["api"]["environment"]["DATABASE_URL"]
    assert worker["depends_on"]["graph-seed"]["condition"] == "service_completed_successfully"


def test_passwords_are_not_hardcoded():
    neo4j_auth = SERVICES["neo4j"]["environment"]["NEO4J_AUTH"]
    assert "${NEO4J_LOCAL_PASSWORD:?" in neo4j_auth and neo4j_auth != "neo4j/password"
    assert "${POSTGRES_LOCAL_PASSWORD:?" in SERVICES["postgres"]["environment"]["POSTGRES_PASSWORD"]
    for name in APP_SERVICES:
        env = SERVICES[name]["environment"]
        assert "${NEO4J_LOCAL_PASSWORD:?" in env["NEO4J_PASSWORD"], name
        assert "${POSTGRES_LOCAL_PASSWORD:?" in env["DATABASE_URL"], name


def test_compose_ports_are_bound_to_localhost_only():
    for name, service in SERVICES.items():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port} on all interfaces"


def test_images_do_not_ship_secrets_or_eval_data():
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in ignored and "data/eval" in ignored
    assert ".env*" in (ROOT / "frontend" / ".dockerignore").read_text(encoding="utf-8").splitlines()
