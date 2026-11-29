from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from rootcause.core.config import Settings
from rootcause.core.security import MIN_API_KEY_LENGTH, require_api_key, validate_security_settings

STRONG_KEY = "k" * MIN_API_KEY_LENGTH


@pytest.mark.asyncio
async def test_auth_disabled_when_no_key_set():
    with patch("rootcause.core.security.get_settings") as mock:
        mock.return_value.api_secret_key = ""
        # Should not raise when api_secret_key is empty
        await require_api_key(credentials=None)


@pytest.mark.asyncio
async def test_auth_rejects_wrong_key():
    with patch("rootcause.core.security.get_settings") as mock:
        mock.return_value.api_secret_key = "correct-key"
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong-key")
        with pytest.raises(HTTPException) as exc_info:
            await require_api_key(credentials=creds)
        assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_auth_accepts_correct_key():
    with patch("rootcause.core.security.get_settings") as mock:
        mock.return_value.api_secret_key = "correct-key"
        creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="correct-key")
        await require_api_key(credentials=creds)


@pytest.mark.asyncio
async def test_auth_refuses_requests_outside_dev_when_no_key_configured():
    with patch("rootcause.core.security.get_settings") as mock:
        mock.return_value.api_secret_key = ""
        mock.return_value.is_local_dev = False
        with pytest.raises(HTTPException) as exc_info:
            await require_api_key(credentials=None)
        assert exc_info.value.status_code == 503


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_dev_may_run_without_key_or_with_wildcard_cors():
    validate_security_settings(_settings(app_env="development", api_secret_key="", cors_origins="*"))


@pytest.mark.parametrize("env", ["production", "staging", "prod"])
def test_non_dev_requires_api_key(env):
    with pytest.raises(RuntimeError, match="API_SECRET_KEY"):
        validate_security_settings(_settings(app_env=env, api_secret_key="", cors_origins="https://app.example"))


def test_non_dev_rejects_short_api_key():
    with pytest.raises(RuntimeError, match="API_SECRET_KEY"):
        validate_security_settings(
            _settings(app_env="production", api_secret_key="short", cors_origins="https://app.example")
        )


@pytest.mark.parametrize("origins", ["*", "https://app.example,*", ""])
def test_non_dev_rejects_wildcard_or_empty_cors(origins):
    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        validate_security_settings(_settings(app_env="production", api_secret_key=STRONG_KEY, cors_origins=origins))


def test_non_dev_accepts_strong_key_and_explicit_origins():
    validate_security_settings(
        _settings(app_env="production", api_secret_key=STRONG_KEY, cors_origins="https://app.example")
    )


def test_create_app_refuses_to_start_insecure_outside_dev(monkeypatch):
    from rootcause.api.app import create_app
    from rootcause.core.config import get_settings

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("API_SECRET_KEY", "")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="Insecure configuration"):
        create_app()


@pytest.mark.asyncio
async def test_auth_rejects_missing_credentials_when_key_required():
    with patch("rootcause.core.security.get_settings") as mock:
        mock.return_value.api_secret_key = "required-key"
        with pytest.raises(HTTPException) as exc_info:
            await require_api_key(credentials=None)
        assert exc_info.value.status_code == 401


def test_caller_hashes_are_keyed_and_ip_comes_from_cloudfront_only_when_trusted(monkeypatch):
    import types

    from rootcause.core import security
    from rootcause.core.config import Settings

    request = types.SimpleNamespace(
        headers={"CloudFront-Viewer-Address": "203.0.113.9:4444"}, client=types.SimpleNamespace(host="10.0.0.5")
    )
    assert security.client_ip(request, Settings(trust_cloudfront_viewer_address=False)) == "10.0.0.5"
    assert security.client_ip(request, Settings(trust_cloudfront_viewer_address=True)) == "203.0.113.9"
    v6 = types.SimpleNamespace(headers={"CloudFront-Viewer-Address": "[2001:db8::1]:4444"}, client=None)
    assert security.client_ip(v6, Settings(trust_cloudfront_viewer_address=True)) == "2001:db8::1"

    a = security._hash(Settings(api_secret_key="k" * 32), "ip", "203.0.113.9")
    b = security._hash(Settings(api_secret_key="j" * 32), "ip", "203.0.113.9")
    assert a != b and len(a) == 64 and "203" not in a


def test_public_settings_are_validated_outside_development():
    import pytest

    from rootcause.core.config import Settings
    from rootcause.core.security import validate_security_settings

    base = {"app_env": "production", "api_secret_key": "k" * 32, "cors_origins": "https://x.example"}
    with pytest.raises(RuntimeError, match="needs ORIGIN_VERIFY_SECRET"):
        validate_security_settings(Settings(**base, trust_cloudfront_viewer_address=True))
    with pytest.raises(RuntimeError, match="ORIGIN_VERIFY_SECRET must be at least"):
        validate_security_settings(Settings(**base, origin_verify_secret="short"))
    validate_security_settings(Settings(**base, origin_verify_secret="s" * 32, trust_cloudfront_viewer_address=True))
