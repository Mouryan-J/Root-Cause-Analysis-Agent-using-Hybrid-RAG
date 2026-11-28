import secrets

from fastapi import HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from rootcause.core.config import Settings, get_settings

_bearer = HTTPBearer(auto_error=False)

# Roughly what `python -c "import secrets; print(secrets.token_urlsafe(32))"` gives.
MIN_API_KEY_LENGTH = 32


def validate_security_settings(settings: Settings) -> None:
    """Refuse to start an insecure server outside local development.

    Outside APP_ENV=development the API must have a strong API_SECRET_KEY and
    an explicit CORS allowlist. Failing at startup is louder than serving an
    open API by accident.
    """
    if settings.is_local_dev:
        return
    problems = []
    if len(settings.api_secret_key) < MIN_API_KEY_LENGTH:
        problems.append(
            f"API_SECRET_KEY must be at least {MIN_API_KEY_LENGTH} characters "
            f"when APP_ENV={settings.app_env!r}"
        )
    origins = settings.cors_origin_list
    if not origins or "*" in origins:
        problems.append(
            "CORS_ORIGINS must list the exact frontend origin(s), not '*', "
            f"when APP_ENV={settings.app_env!r}"
        )
    if problems:
        raise RuntimeError("Insecure configuration: " + "; ".join(problems))


async def require_api_key(
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> None:
    """FastAPI dependency that validates the Bearer token against API_SECRET_KEY.

    Auth may only be off (empty API_SECRET_KEY) in local development.
    """
    settings = get_settings()
    if not settings.api_secret_key:
        if settings.is_local_dev:
            return  # auth disabled in local development only
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server misconfigured: API key auth is required outside development",
        )
    supplied = credentials.credentials if credentials else ""
    if not secrets.compare_digest(supplied.encode(), settings.api_secret_key.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
