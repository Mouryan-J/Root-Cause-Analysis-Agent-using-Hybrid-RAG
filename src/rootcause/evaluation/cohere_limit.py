"""Keep eval runs inside Cohere's rate limit instead of silently degrading.

A Cohere Trial key allows 40 API calls a minute. Above that, embed and rerank
return 429; the retriever then falls back (BM25-only, or the unreranked
order), which would quietly change what a benchmark measures. Eval scripts
call install() first: every embed/rerank call takes a slot in a shared
sliding-window limiter, and a 429 is retried after a wait.

Eval-only. The API keeps its fast-fail behaviour, where waiting a minute would
be worse than a logged fallback.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

log = logging.getLogger(__name__)

TRIAL_LIMIT_PER_MINUTE = 40


class SlidingWindowLimiter:
    def __init__(self, max_calls: int, window_s: float = 60.0, clock=time.monotonic, sleep=time.sleep):
        self.max_calls = max_calls
        self.window_s = window_s
        self._clock = clock
        self._sleep = sleep
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._clock()
                while self._calls and now - self._calls[0] >= self.window_s:
                    self._calls.popleft()
                if len(self._calls) < self.max_calls:
                    self._calls.append(now)
                    return
                wait = self.window_s - (now - self._calls[0]) + 0.05
            self._sleep(wait)


def _is_rate_limited(exc: Exception) -> bool:
    return getattr(exc, "status_code", None) == 429 or "429" in type(exc).__name__ or "TooManyRequests" in type(exc).__name__


def _wrap(method, limiter: SlidingWindowLimiter, retries: int, retry_wait_s: float, sleep):
    def wrapped(*args, **kwargs):
        for attempt in range(retries + 1):
            limiter.acquire()
            try:
                return method(*args, **kwargs)
            except Exception as exc:
                if not _is_rate_limited(exc) or attempt == retries:
                    raise
                log.warning("Cohere 429; waiting %.0fs before retry %d/%d", retry_wait_s, attempt + 1, retries)
                sleep(retry_wait_s)

    wrapped.__wrapped__ = method
    return wrapped


_installed = False


def install(calls_per_minute: int = TRIAL_LIMIT_PER_MINUTE - 4, retries: int = 4, retry_wait_s: float = 20.0) -> None:
    """Rate-limit cohere.Client.embed and .rerank for this process (idempotent)."""
    global _installed
    if _installed:
        return
    import cohere

    limiter = SlidingWindowLimiter(calls_per_minute)
    for name in ("embed", "rerank"):
        setattr(cohere.Client, name, _wrap(getattr(cohere.Client, name), limiter, retries, retry_wait_s, time.sleep))
    _installed = True
    log.info("Cohere calls limited to %d per minute for this eval run", calls_per_minute)
