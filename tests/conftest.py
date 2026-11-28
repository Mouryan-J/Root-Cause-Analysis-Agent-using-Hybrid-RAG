"""Keep every test hermetic: no real credentials, no paid API calls.

pydantic-settings reads the developer's .env file, so without this a test
could silently pick up real API keys. Environment variables take precedence
over .env, so blanking them here wins.
"""
import pytest

from rootcause.core.config import get_settings

_BLANKED = [
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "COHERE_API_KEY",
    "QDRANT_URL",
    "QDRANT_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "API_SECRET_KEY",
    "NEO4J_URI",
]


@pytest.fixture(autouse=True)
def _hermetic_settings(monkeypatch):
    for name in _BLANKED:
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
