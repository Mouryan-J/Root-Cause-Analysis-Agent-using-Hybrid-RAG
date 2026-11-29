import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

from fastapi import HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from rootcause.core.config import Settings, get_settings

_bearer = HTTPBearer(auto_error=False)

# Roughly what `python -c "import secrets; print(secrets.token_urlsafe(32))"` gives.
MIN_API_KEY_LENGTH = 32
MIN_ORIGIN_SECRET_LENGTH = 24

VISITOR_HEADER = "X-Visitor-Id"
ORIGIN_HEADER = "X-Origin-Verify"
VIEWER_ADDRESS_HEADER = "CloudFront-Viewer-Address"
_VISITOR_ID = re.compile(r"^[A-Za-z0-9-]{16,64}$")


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
    if settings.origin_verify_secret and len(settings.origin_verify_secret) < MIN_ORIGIN_SECRET_LENGTH:
        problems.append(f"ORIGIN_VERIFY_SECRET must be at least {MIN_ORIGIN_SECRET_LENGTH} characters")
    if settings.trust_cloudfront_viewer_address and not settings.origin_verify_secret:
        problems.append(
            "TRUST_CLOUDFRONT_VIEWER_ADDRESS needs ORIGIN_VERIFY_SECRET, or anyone could fake their IP"
        )
    if problems:
        raise RuntimeError("Insecure configuration: " + "; ".join(problems))


def _key_matches(credentials: HTTPAuthorizationCredentials | None, settings: Settings) -> bool:
    supplied = credentials.credentials if credentials else ""
    return bool(settings.api_secret_key) and secrets.compare_digest(
        supplied.encode(), settings.api_secret_key.encode()
    )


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
    if not _key_matches(credentials, settings):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )


@dataclass(frozen=True)
class Caller:
    """Who is calling. ``is_owner``: has the API key (or auth is off locally),
    so no limits and full access. Otherwise a public visitor, identified only
    by keyed hashes of their browser's visitor ID and their IP."""

    is_owner: bool
    visitor_hash: str | None = None
    ip_hash: str | None = None


def _hash(settings: Settings, kind: str, value: str) -> str:
    # Keyed, so the stored hashes cannot be reversed or matched without the server's key.
    key = (settings.api_secret_key or "rootcause-dev").encode()
    return hmac.new(key, f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def client_ip(request: Request, settings: Settings) -> str:
    if settings.trust_cloudfront_viewer_address:
        viewer = request.headers.get(VIEWER_ADDRESS_HEADER, "")
        if viewer:
            # "203.0.113.7:46532" or "[2001:db8::1]:46532": drop the port.
            return viewer.rsplit(":", 1)[0].strip("[]")
    return request.client.host if request.client else "unknown"


async def get_caller(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Security(_bearer),
) -> Caller:
    """The owner (valid API key) or, in public mode, an anonymous visitor.
    Outside public mode this is the same check as require_api_key."""
    settings = get_settings()
    if not settings.public_mode:
        await require_api_key(credentials)
        return Caller(is_owner=True)
    if _key_matches(credentials, settings):
        return Caller(is_owner=True)
    if credentials is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    visitor = request.headers.get(VISITOR_HEADER, "")
    if not _VISITOR_ID.match(visitor):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Missing or malformed {VISITOR_HEADER}")
    return Caller(
        is_owner=False,
        visitor_hash=_hash(settings, "visitor", visitor),
        ip_hash=_hash(settings, "ip", client_ip(request, settings)),
    )


async def require_owner(caller: Caller = Security(get_caller)) -> Caller:
    if not caller.is_owner:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the owner can do this")
    return caller


def origin_check_failed(request: Request, settings: Settings) -> bool:
    """True if ORIGIN_VERIFY_SECRET is set and this request did not come through
    CloudFront (which adds the header). /health stays open for health checks."""
    if not settings.origin_verify_secret or request.url.path == "/health":
        return False
    supplied = request.headers.get(ORIGIN_HEADER, "")
    return not secrets.compare_digest(supplied.encode(), settings.origin_verify_secret.encode())
