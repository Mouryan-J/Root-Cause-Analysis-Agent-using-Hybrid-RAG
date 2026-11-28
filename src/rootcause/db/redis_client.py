import redis.asyncio as aioredis

from rootcause.core.config import get_settings
from rootcause.core.logging import get_logger

log = get_logger(__name__)

_redis: aioredis.Redis | None = None


async def init_redis() -> None:
    """Connect to Redis, or leave get_redis() returning None if it is unreachable.

    The client used to be stored before the ping, so a failed connection left a
    broken client behind and every cache read raised a 500 instead of falling
    back to Postgres.
    """
    global _redis
    _redis = None
    settings = get_settings()
    client = await aioredis.from_url(settings.redis_url, decode_responses=True)
    try:
        await client.ping()
    except Exception:
        await client.aclose()
        raise
    _redis = client
    log.info("redis_ready")


async def close_redis() -> None:
    global _redis
    if _redis:
        await _redis.aclose()
        log.info("redis_closed")
    _redis = None


def get_redis() -> aioredis.Redis | None:
    return _redis
