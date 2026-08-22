"""Token bucket and backoff. Connection reset is throttling, not a transport error."""
from __future__ import annotations

import logging
import math
import random
import threading
import time
from collections import deque
from datetime import datetime, timezone

import duckdb
import httpx

logger = logging.getLogger(__name__)

#: Deliberately conservative: Yahoo publishes no limit anywhere.
YAHOO_RATE = 1 / 1.5
YAHOO_BURST = 5
YAHOO_HOURLY_CAP = 600

#: Ceiling for a server-supplied Retry-After header. Long enough to genuinely
#: respect a real throttle window (well above our own max exponential backoff
#: of 60s), short enough that a draft-day caller is never hung indefinitely
#: on a single wait. A server asking for longer than this is asking for more
#: patience than a live-draft caller can give it -- we clamp rather than
#: silently honor it in full.
MAX_RETRY_AFTER = 120.0

#: Yahoo throttles by closing/timing-out the connection, not by returning 429.
#: These are transport-level symptoms of a server under load or actively
#: throttling us: it accepted (or almost accepted) the connection but then
#: misbehaved. ConnectError is deliberately excluded -- see below.
THROTTLE_EXCEPTIONS: tuple[type[Exception], ...] = (
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.ReadTimeout,
    httpx.ConnectTimeout,
    httpx.WriteError,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
)

#: httpx.ConnectError (DNS failure, connection refused, TCP-level failure to
#: even establish a connection) is deliberately NOT in THROTTLE_EXCEPTIONS.
#: A typo'd hostname or an unreachable host is a configuration error, not a
#: throttle symptom -- it should fail fast and loud rather than burn
#: max_retries with escalating sleeps. Contrast with ConnectTimeout (the
#: server exists and TCP is reachable, but is too slow/busy to accept in
#: time), which IS a plausible throttle symptom and stays in the set above.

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
        # Guards _tokens, _last, and _hour. Never held across self._sleep():
        # each waiter computes how long *it* needs to wait, releases the
        # lock, sleeps, then re-acquires to redo bookkeeping and recheck
        # (another thread may have changed state while we were unlocked).
        # This keeps the token bucket/hourly-window correct under concurrent
        # callers without serializing every waiter's actual sleep into a
        # convoy behind a single held lock.
        self._lock = threading.Lock()

    def acquire(self) -> None:
        # Reserve this caller's token/slot atomically under the lock (a
        # "virtual scheduling" token bucket): every waiter leaves with a
        # wait duration that already accounts for every other thread that
        # reserved before it, so there is exactly one lock-protected
        # decision per call and no re-check/re-spin loop is needed -- which
        # matters because a re-check loop can busy-spin if `sleep()` ever
        # returns without the clock advancing by the requested amount
        # (e.g. an interrupted sleep, or a test fake). The lock itself is
        # never held across the sleep, so concurrent waiters still sleep in
        # parallel rather than forming a convoy.
        with self._lock:
            now = self._clock()
            self._tokens = min(
                self.burst, self._tokens + (now - self._last) * self.rate
            )
            self._last = now

            if self._tokens >= 1.0:
                self._tokens -= 1.0
                wait = 0.0
            else:
                wait = (1.0 - self._tokens) / self.rate
                # Reserve the token now so the next concurrent caller sees
                # an accurate (possibly negative) balance and queues behind
                # us instead of computing the same wait independently.
                self._tokens -= 1.0

        if wait > 0.0:
            self._sleep(wait)

        # Token acquired (or its wait already served). Now enforce the
        # hourly cap under its own lock-protected read-modify-write, with
        # the same release-before-sleep discipline.
        self._enforce_hourly_cap()

    def _enforce_hourly_cap(self) -> None:
        # Bounded retry rather than an unconditional `while True`: this is a
        # sliding window (not a simple counter we can pre-reserve), so we do
        # need to recheck after waking. The bound just protects against
        # livelock if `sleep()` ever returns without the clock advancing far
        # enough (e.g. an injected fake in a test) -- in real operation one
        # iteration always suffices since real time.sleep blocks for real.
        for _ in range(1000):
            with self._lock:
                now = self._clock()
                while self._hour and now - self._hour[0] > 3600:
                    self._hour.popleft()
                if len(self._hour) < self.hourly_cap:
                    self._hour.append(now)
                    return
                wait = 3600 - (now - self._hour[0]) + 0.001

            logger.warning(
                "Hourly API call cap (%d) reached; waiting %.1fs before the "
                "next request.",
                self.hourly_cap,
                wait,
            )
            self._sleep(wait)
            # Loop back and recheck under the lock -- don't assume our slot
            # is still open after waking.
        raise RuntimeError(
            "RateLimiter: hourly cap wait did not resolve after repeated "
            "attempts; the injected clock/sleep may not be advancing time."
        )


def _log(con, source, url, status, latency_ms, error_kind, retry_count) -> None:
    if con is None:
        return
    con.execute(
        "INSERT INTO api_call_log (called_at, source, endpoint, status_code,"
        " latency_ms, error_kind, retry_count) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [datetime.now(timezone.utc), source, str(url), status, latency_ms,
         error_kind, retry_count],
    )


def _parse_retry_after(raw: str | None) -> float | None:
    """Parse a Retry-After header value (delay-seconds form only; the
    HTTP-date form from RFC 9110 is not implemented -- see task report).
    Clamps to [0, MAX_RETRY_AFTER]. Returns None if unparseable."""
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    # NaN defeats both guards below: `nan < 0` is False and `min(nan, cap)` returns
    # nan, so it would reach sleep() and raise the same ValueError the clamp exists
    # to prevent. float("nan") does not raise, so the try block does not catch it.
    if math.isnan(seconds):
        return None
    if seconds < 0:
        seconds = 0.0
    if seconds > MAX_RETRY_AFTER:
        logger.warning(
            "Server-requested Retry-After (%.1fs) exceeds the %.1fs ceiling;"
            " clamping.",
            seconds,
            MAX_RETRY_AFTER,
        )
    return min(seconds, MAX_RETRY_AFTER)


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
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        limiter.acquire()
        started = time.monotonic()
        retry_after: str | None = None
        try:
            resp = client.request(method, url, **kwargs)
        except THROTTLE_EXCEPTIONS as exc:
            latency = int((time.monotonic() - started) * 1000)
            last_error = type(exc).__name__
            last_exc = exc
            _log(con, source, url, None, latency, last_error, attempt)
        else:
            latency = int((time.monotonic() - started) * 1000)
            if resp.status_code not in RETRY_STATUS:
                _log(con, source, url, resp.status_code, latency, None, attempt)
                return resp
            last_error = f"HTTP {resp.status_code}"
            last_exc = None
            _log(con, source, url, resp.status_code, latency, last_error, attempt)
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")

        if attempt == max_retries:
            break

        backoff = _parse_retry_after(retry_after)
        if backoff is None:
            backoff = min(60.0, (2**attempt)) * random.random()
        sleep(backoff)

    raise RateLimitExceeded(
        f"{method} {url} failed after {max_retries} retries: {last_error}"
    ) from last_exc
