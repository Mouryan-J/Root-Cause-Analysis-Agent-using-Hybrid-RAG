"""An unreachable Redis must leave get_redis() as None, not a broken client."""
import pytest

from rootcause.db import redis_client


class _FakeRedis:
    def __init__(self, ping_error=None):
        self._ping_error = ping_error
        self.closed = False

    async def ping(self):
        if self._ping_error:
            raise self._ping_error

    async def aclose(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_module_client():
    redis_client._redis = None
    yield
    redis_client._redis = None


@pytest.mark.asyncio
async def test_failed_ping_leaves_no_client(monkeypatch):
    fake = _FakeRedis(ping_error=ConnectionError("refused"))

    async def from_url(url, decode_responses):
        return fake

    monkeypatch.setattr(redis_client.aioredis, "from_url", from_url)

    with pytest.raises(ConnectionError):
        await redis_client.init_redis()
    assert redis_client.get_redis() is None
    assert fake.closed


@pytest.mark.asyncio
async def test_successful_ping_keeps_client(monkeypatch):
    fake = _FakeRedis()

    async def from_url(url, decode_responses):
        return fake

    monkeypatch.setattr(redis_client.aioredis, "from_url", from_url)

    await redis_client.init_redis()
    assert redis_client.get_redis() is fake
