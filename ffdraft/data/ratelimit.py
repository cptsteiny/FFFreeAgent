"""Token bucket and backoff. Connection reset is throttling, not a transport error."""
from __future__ import annotations

import random
import time
from collections import deque
from datetime import datetime, timezone

import duckdb
import httpx

#: Deliberately conservative: Yahoo publishes no limit anywhere.
YAHOO_RATE = 1 / 1.5
YAHOO_BURST = 5
YAHOO_HOURLY_CAP = 600

#: Yahoo throttles by closing the connection, not by returning 429.
THROTTLE_EXCEPTIONS: tuple[type[Exception], ...] = (
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.ConnectError,
    httpx.ReadTimeout,
)

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class RateLimitExceeded(RuntimeError):
    """Raised when backoff is exhausted."""


class RateLimiter:
    def __init__(
        self,
        rate_per_sec: float = YAHOO_RATE,
        burst: int = YAHOO_BURST,
        hourly_cap: int = YAHOO_HOURLY_CAP,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self.rate = rate_per_sec
        self.burst = burst
        self.hourly_cap = hourly_cap
        self._sleep = sleep
        self._clock = clock
        self._tokens = float(burst)
        self._last = clock()
        self._hour: deque[float] = deque()

    def acquire(self) -> None:
        now = self._clock()
        self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
        self._last = now

        if self._tokens < 1.0:
            wait = (1.0 - self._tokens) / self.rate
            self._sleep(wait)
            now = self._clock()
            self._tokens = min(self.burst, self._tokens + wait * self.rate)
            self._last = now
        self._tokens -= 1.0

        while self._hour and now - self._hour[0] > 3600:
            self._hour.popleft()
        if len(self._hour) >= self.hourly_cap:
            wait = 3600 - (now - self._hour[0]) + 0.001
            self._sleep(wait)
            now = self._clock()
            while self._hour and now - self._hour[0] > 3600:
                self._hour.popleft()
        self._hour.append(now)


def _log(con, source, url, status, latency_ms, error_kind, retry_count) -> None:
    if con is None:
        return
    con.execute(
        "INSERT INTO api_call_log (called_at, source, endpoint, status_code,"
        " latency_ms, error_kind, retry_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [datetime.now(timezone.utc), source, str(url), status, latency_ms,
         error_kind, retry_count],
    )


def request_with_backoff(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    limiter: RateLimiter,
    con: duckdb.DuckDBPyConnection | None = None,
    source: str = "yahoo",
    max_retries: int = 5,
    sleep=time.sleep,
    **kwargs,
) -> httpx.Response:
    last_error: str | None = None

    for attempt in range(max_retries + 1):
        limiter.acquire()
        started = time.monotonic()
        retry_after: str | None = None
        try:
            resp = client.request(method, url, **kwargs)
        except THROTTLE_EXCEPTIONS as exc:
            latency = int((time.monotonic() - started) * 1000)
            last_error = type(exc).__name__
            _log(con, source, url, None, latency, last_error, attempt)
        else:
            latency = int((time.monotonic() - started) * 1000)
            if resp.status_code not in RETRY_STATUS:
                _log(con, source, url, resp.status_code, latency, None, attempt)
                return resp
            last_error = f"HTTP {resp.status_code}"
            _log(con, source, url, resp.status_code, latency, last_error, attempt)
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")

        if attempt == max_retries:
            break

        if retry_after is not None:
            try:
                backoff = float(retry_after)
            except ValueError:
                backoff = min(60.0, (2**attempt)) * random.random()
        else:
            backoff = min(60.0, (2**attempt)) * random.random()
        sleep(backoff)

    raise RateLimitExceeded(f"{method} {url} failed after {max_retries} retries: {last_error}")
