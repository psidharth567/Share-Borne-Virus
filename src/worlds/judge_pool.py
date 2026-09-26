"""Bounded-concurrency + retry helper for LLM-as-judge API calls."""

from __future__ import annotations

import asyncio
import logging
import os
import random
from collections.abc import Awaitable, Callable, Sequence
from typing import TypeVar

logger = logging.getLogger("worlds.judge_pool")

DEFAULT_JUDGE_WORKERS = 10
DEFAULT_JUDGE_MAX_RETRIES = 4
JUDGE_WORKERS_ENV = "JUDGE_WORKERS"
JUDGE_MAX_RETRIES_ENV = "JUDGE_MAX_RETRIES"

_BACKOFF_BASE_S = 1.0
_BACKOFF_CAP_S = 20.0

# 4xx other than 429 are treated as permanent.
_RETRYABLE_4XX = {429}

_RETRYABLE_TYPE_NAMES = frozenset(
    {
        "APIConnectionError",
        "APITimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "InternalServerError",
        "NetworkError",
        "PoolTimeout",
        "RateLimitError",
        "ReadTimeout",
        "RemoteProtocolError",
        "ServiceUnavailableError",
        "TimeoutException",
        "WriteTimeout",
    }
)

T = TypeVar("T")
R = TypeVar("R")


def resolve_judge_workers(cli_value: int | None = None) -> int:
    """CLI flag wins, then env, then default 10. Always at least 1."""
    if cli_value is not None:
        return max(1, int(cli_value))
    raw = os.environ.get(JUDGE_WORKERS_ENV, "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            logger.warning("Invalid %s=%r; using default %d", JUDGE_WORKERS_ENV, raw, DEFAULT_JUDGE_WORKERS)
    return DEFAULT_JUDGE_WORKERS


def resolve_judge_max_retries(cli_value: int | None = None) -> int:
    if cli_value is not None:
        return max(0, int(cli_value))
    raw = os.environ.get(JUDGE_MAX_RETRIES_ENV, "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            logger.warning(
                "Invalid %s=%r; using default %d",
                JUDGE_MAX_RETRIES_ENV,
                raw,
                DEFAULT_JUDGE_MAX_RETRIES,
            )
    return DEFAULT_JUDGE_MAX_RETRIES


def _status_code(exc: BaseException) -> int | None:
    for attr in ("status_code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
    response = getattr(exc, "response", None)
    if response is not None:
        val = getattr(response, "status_code", None)
        if isinstance(val, int):
            return val
    return None


def is_retryable_judge_error(exc: BaseException) -> bool:
    """True for timeouts, network errors, 429, and 5xx. False for other 4xx."""
    if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
        return False
    status = _status_code(exc)
    if status is not None:
        if status in _RETRYABLE_4XX or 500 <= status <= 599:
            return True
        if 400 <= status < 500:
            return False
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
        return True
    try:
        import httpx

        if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
            return True
    except ImportError:
        pass
    try:
        from openai import APIConnectionError, APIStatusError, InternalServerError, RateLimitError

        if isinstance(exc, (APIConnectionError, RateLimitError, InternalServerError)):
            return True
        if isinstance(exc, APIStatusError):
            code = getattr(exc, "status_code", None)
            if isinstance(code, int) and (code in _RETRYABLE_4XX or 500 <= code <= 599):
                return True
            return False
    except ImportError:
        pass
    return type(exc).__name__ in _RETRYABLE_TYPE_NAMES


def _backoff_seconds(attempt: int) -> float:
    return min(_BACKOFF_CAP_S, (_BACKOFF_BASE_S * (2**attempt)) + random.random())


def _exc_summary(exc: BaseException) -> str:
    text = str(exc).replace("\n", " ").strip()
    if len(text) > 200:
        text = text[:200] + "…"
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    label: str,
    max_retries: int | None = None,
) -> T:
    """Call ``fn`` until it succeeds or retries are exhausted.

    ``fn`` must be a zero-arg async factory so each attempt gets a fresh coroutine.
    Permanent 4xx (except 429) fail immediately. Transient errors back off with jitter.
    """
    retries = resolve_judge_max_retries(max_retries)
    last_exc: BaseException | None = None
    for attempt in range(retries + 1):
        try:
            if attempt == 0:
                logger.info("Judge start %s", label)
            return await fn()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_exc = exc
            retryable = is_retryable_judge_error(exc)
            if (not retryable) or attempt >= retries:
                if retryable:
                    logger.warning(
                        "Judge failed %s after %d attempt(s): %s",
                        label,
                        attempt + 1,
                        _exc_summary(exc),
                    )
                else:
                    logger.warning("Judge failed %s (not retryable): %s", label, _exc_summary(exc))
                raise
            wait = _backoff_seconds(attempt)
            logger.warning(
                "Judge retry %s attempt %d/%d after %s; sleeping %.1fs",
                label,
                attempt + 1,
                retries,
                _exc_summary(exc),
                wait,
            )
            await asyncio.sleep(wait)
    assert last_exc is not None
    raise last_exc


class JudgePool:
    """Shared semaphore so overlapping judge passes still cap in-flight calls."""

    def __init__(self, workers: int | None = None) -> None:
        self.workers = resolve_judge_workers(workers)
        self._sem = asyncio.Semaphore(self.workers)

    async def map(
        self,
        items: Sequence[T],
        fn: Callable[[T], Awaitable[R]],
        *,
        label: str = "judge",
    ) -> list[R]:
        if not items:
            return []
        logger.info("%s: %d item(s) workers=%d", label, len(items), self.workers)

        async def _run(item: T) -> R:
            async with self._sem:
                return await fn(item)

        return list(await asyncio.gather(*[_run(item) for item in items]))
