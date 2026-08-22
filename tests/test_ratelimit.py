import logging
import threading

import httpx
import pytest
import respx

from ffdraft.data import db, ratelimit


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_burst_is_allowed_without_sleeping():
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1 / 1.5, burst=5, hourly_cap=600,
                                sleep=clock.sleep, clock=clock)
    for _ in range(5):
        lim.acquire()
    assert clock.now == 0.0


def test_sixth_request_waits():
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1 / 1.5, burst=5, hourly_cap=600,
                                sleep=clock.sleep, clock=clock)
    for _ in range(6):
        lim.acquire()
    assert clock.now == pytest.approx(1.5, abs=0.01)


def test_hourly_cap_is_enforced():
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=3,
                                sleep=clock.sleep, clock=clock)
    for _ in range(3):
        lim.acquire()
    lim.acquire()
    assert clock.now > 0


@respx.mock
def test_connection_reset_triggers_backoff_not_immediate_retry():
    """RemoteProtocolError is Yahoo's real throttle symptom -- it must back off."""
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return httpx.Response(200, json={"ok": True})

    respx.get("https://example.test/x").mock(side_effect=responder)

    slept: list[float] = []
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=10_000,
                                sleep=clock.sleep, clock=clock)

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/x",
            limiter=lim, sleep=slept.append,
        )

    assert resp.status_code == 200
    assert calls["n"] == 2
    assert slept and slept[0] > 0


@respx.mock
def test_429_triggers_backoff():
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        return httpx.Response(429 if calls["n"] == 1 else 200, json={})

    respx.get("https://example.test/y").mock(side_effect=responder)
    clock = FakeClock()
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=clock.sleep, clock=clock)

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/y", limiter=lim, sleep=lambda s: None
        )
    assert resp.status_code == 200
    assert calls["n"] == 2


@respx.mock
def test_gives_up_after_max_retries():
    respx.get("https://example.test/z").mock(return_value=httpx.Response(429))
    clock = FakeClock()
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=clock.sleep, clock=clock)

    with httpx.Client() as client:
        with pytest.raises(ratelimit.RateLimitExceeded):
            ratelimit.request_with_backoff(
                client, "GET", "https://example.test/z",
                limiter=lim, max_retries=2, sleep=lambda s: None,
            )


@respx.mock
def test_calls_are_logged(cfg):
    con = db.connect(cfg)
    db.apply_schema(con)
    respx.get("https://example.test/w").mock(return_value=httpx.Response(200, json={}))
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        ratelimit.request_with_backoff(
            client, "GET", "https://example.test/w", limiter=lim, con=con, source="yahoo"
        )

    n = con.execute("SELECT count(*) FROM api_call_log WHERE source = 'yahoo'").fetchone()[0]
    assert n == 1


@respx.mock
def test_no_log_when_con_is_none():
    """con=None means don't log -- must not raise and must not write anything."""
    respx.get("https://example.test/nolog").mock(return_value=httpx.Response(200, json={}))
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/nolog", limiter=lim, con=None,
        )
    assert resp.status_code == 200


@respx.mock
def test_log_rows_record_status_error_kind_and_retry_count(cfg):
    """Each attempt (throttle exception + final success) gets its own row with the
    right status/error_kind/retry_count so throttling is diagnosable after the fact."""
    con = db.connect(cfg)
    db.apply_schema(con)
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.RemoteProtocolError("Server disconnected", request=request)
        return httpx.Response(200, json={"ok": True})

    respx.get("https://example.test/log2").mock(side_effect=responder)
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        ratelimit.request_with_backoff(
            client, "GET", "https://example.test/log2", limiter=lim, con=con, source="yahoo",
            sleep=lambda s: None,
        )

    rows = con.execute(
        "SELECT status_code, error_kind, retry_count FROM api_call_log"
        " WHERE source = 'yahoo' ORDER BY retry_count"
    ).fetchall()
    assert len(rows) == 2
    assert rows[0] == (None, "RemoteProtocolError", 0)
    assert rows[1] == (200, None, 1)


@respx.mock
def test_4xx_non_429_is_not_retried():
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        return httpx.Response(404)

    respx.get("https://example.test/missing").mock(side_effect=responder)
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/missing", limiter=lim,
            max_retries=5, sleep=lambda s: None,
        )

    assert resp.status_code == 404
    assert calls["n"] == 1


@respx.mock
def test_429_honors_retry_after_header():
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json={})

    respx.get("https://example.test/retryafter").mock(side_effect=responder)
    slept: list[float] = []

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/retryafter",
            limiter=ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None),
            sleep=slept.append,
        )

    assert resp.status_code == 200
    assert slept == [7.0]


@respx.mock
def test_backoff_escalates_across_successive_failures():
    respx.get("https://example.test/escalate").mock(return_value=httpx.Response(429))
    slept: list[float] = []

    # Force deterministic backoff by stubbing jitter to a fixed multiplier of 1.0.
    import ffdraft.data.ratelimit as rl_module
    original_random = rl_module.random.random
    rl_module.random.random = lambda: 1.0
    try:
        with httpx.Client() as client:
            with pytest.raises(ratelimit.RateLimitExceeded):
                ratelimit.request_with_backoff(
                    client, "GET", "https://example.test/escalate",
                    limiter=ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None),
                    max_retries=4,
                    sleep=slept.append,
                )
    finally:
        rl_module.random.random = original_random

    assert len(slept) == 4
    for earlier, later in zip(slept, slept[1:]):
        assert later > earlier


@respx.mock
def test_successful_first_attempt_sleeps_only_for_bucket_not_backoff():
    respx.get("https://example.test/firsttry").mock(return_value=httpx.Response(200, json={}))
    slept: list[float] = []

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/firsttry",
            limiter=ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None),
            sleep=slept.append,
        )

    assert resp.status_code == 200
    assert slept == []


def _raising_sleep(seconds):
    """Mirrors real time.sleep: raises on negative input."""
    if seconds < 0:
        raise ValueError("sleep length must be non-negative")
    return None


@respx.mock
def test_negative_retry_after_never_reaches_sleep():
    """A malicious/buggy Retry-After of -5 must never be passed to sleep() raw."""
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "-5"})
        return httpx.Response(200, json={})

    respx.get("https://example.test/negretry").mock(side_effect=responder)
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/negretry",
            limiter=lim, sleep=_raising_sleep,
        )

    assert resp.status_code == 200


@respx.mock
def test_retry_after_above_ceiling_is_clamped():
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "86400"})
        return httpx.Response(200, json={})

    respx.get("https://example.test/hugeretry").mock(side_effect=responder)
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)
    slept: list[float] = []

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/hugeretry",
            limiter=lim, sleep=slept.append,
        )

    assert resp.status_code == 200
    assert slept == [ratelimit.MAX_RETRY_AFTER]
    assert ratelimit.MAX_RETRY_AFTER < 86400


@respx.mock
def test_retry_after_clamp_emits_observable_warning(caplog):
    """A server asking for far more than MAX_RETRY_AFTER must not clamp
    silently -- the hourly-cap path already warns when IT clamps
    (test_hourly_cap_wait_emits_observable_warning); this is the same
    observability for the Retry-After path."""
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "86400"})
        return httpx.Response(200, json={})

    respx.get("https://example.test/loudretry").mock(side_effect=responder)
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        with caplog.at_level(logging.WARNING, logger="ffdraft.data.ratelimit"):
            resp = ratelimit.request_with_backoff(
                client, "GET", "https://example.test/loudretry",
                limiter=lim, sleep=lambda s: None,
            )

    assert resp.status_code == 200
    assert any("retry-after" in rec.message.lower() for rec in caplog.records)


@respx.mock
def test_bad_hostname_connect_error_fails_fast():
    """A DNS/connection failure to a typo'd host is a config error, not throttling --
    it must NOT burn through max_retries with escalating sleeps."""
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        raise httpx.ConnectError("Name or service not known", request=request)

    respx.get("https://nonexistent.invalid.example/x").mock(side_effect=responder)
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)
    slept: list[float] = []

    with httpx.Client() as client:
        with pytest.raises(httpx.ConnectError):
            ratelimit.request_with_backoff(
                client, "GET", "https://nonexistent.invalid.example/x",
                limiter=lim, max_retries=5, sleep=slept.append,
            )

    assert calls["n"] == 1
    assert slept == []


@respx.mock
def test_connect_timeout_still_backs_off_as_throttle_symptom():
    calls = {"n": 0}

    def responder(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("timed out", request=request)
        return httpx.Response(200, json={"ok": True})

    respx.get("https://example.test/slowconnect").mock(side_effect=responder)
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)
    slept: list[float] = []

    with httpx.Client() as client:
        resp = ratelimit.request_with_backoff(
            client, "GET", "https://example.test/slowconnect",
            limiter=lim, sleep=slept.append,
        )

    assert resp.status_code == 200
    assert calls["n"] == 2
    assert slept and slept[0] > 0


@respx.mock
def test_rate_limit_exceeded_chains_original_exception():
    respx.get("https://example.test/chained").mock(
        side_effect=httpx.RemoteProtocolError("Server disconnected")
    )
    lim = ratelimit.RateLimiter(1000, 1000, 10_000, sleep=lambda s: None)

    with httpx.Client() as client:
        with pytest.raises(ratelimit.RateLimitExceeded) as excinfo:
            ratelimit.request_with_backoff(
                client, "GET", "https://example.test/chained",
                limiter=lim, max_retries=1, sleep=lambda s: None,
            )

    assert excinfo.value.__cause__ is not None
    assert isinstance(excinfo.value.__cause__, httpx.RemoteProtocolError)


def test_hourly_cap_wait_emits_observable_warning(caplog):
    clock = FakeClock()
    lim = ratelimit.RateLimiter(rate_per_sec=1000, burst=1000, hourly_cap=3,
                                sleep=clock.sleep, clock=clock)
    for _ in range(3):
        lim.acquire()

    with caplog.at_level(logging.WARNING, logger="ffdraft.data.ratelimit"):
        lim.acquire()

    assert clock.now > 0
    assert any("hourly" in rec.message.lower() for rec in caplog.records)


def test_concurrent_acquires_do_not_exceed_configured_rate():
    """N threads sharing one limiter with burst=1 must be serialized by the
    token bucket: only one thread may see a fresh token before it is
    consumed. A racy check-then-act lets multiple threads pass the
    `tokens < 1.0` check before either decrements, over-granting acquires.

    The clock never advances (rate_per_sec is irrelevant here since sleep
    is a barrier, not a real wait), so every thread after the first must
    be forced through the wait path and NONE may slip through early --
    a broken implementation lets more than 1 thread acquire before any
    thread reaches the barrier.
    """
    # burst=1 grants exactly 1 caller a free token with no wait; the other
    # 5 must each go through the wait path, so the barrier is sized for 5.
    barrier = threading.Barrier(5, timeout=5)
    entered_wait = {"n": 0}
    entered_lock = threading.Lock()
    max_concurrent_pre_decrement = {"n": 0}

    def barrier_sleep(seconds):
        # Every thread that needs to wait announces itself, then all
        # rendezvous here together -- this forces maximum overlap in the
        # check-then-act window if the implementation is unsynchronized.
        with entered_lock:
            entered_wait["n"] += 1
            max_concurrent_pre_decrement["n"] = max(
                max_concurrent_pre_decrement["n"], entered_wait["n"]
            )
        barrier.wait()

    lim = ratelimit.RateLimiter(
        rate_per_sec=1 / 1.5, burst=1, hourly_cap=10_000, sleep=barrier_sleep,
    )

    acquired_count = {"n": 0}
    count_lock = threading.Lock()

    def worker():
        lim.acquire()
        with count_lock:
            acquired_count["n"] += 1

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not any(t.is_alive() for t in threads)
    assert acquired_count["n"] == 6
    # burst=1 means exactly 1 acquire is free; the other 5 must each have
    # gone through the wait-for-a-token path. If the token decrement is
    # racy, fewer than 5 threads would reach the sleep barrier because
    # more than 1 thread incorrectly took the "fast path" fast, and the
    # barrier (sized for exactly 5 waiters) would deadlock/timeout instead.
    assert entered_wait["n"] == 5


@pytest.mark.parametrize("raw", ["nan", "NaN", "-nan"])
def test_nan_retry_after_never_reaches_sleep(raw):
    """NaN defeats both clamp guards and crashes real time.sleep.

    `nan < 0` is False and `min(nan, cap)` returns nan, so a NaN header slipped
    past the negative-clamp and the ceiling alike -- reaching sleep() and raising
    the very ValueError the clamping exists to prevent. float("nan") does not
    raise, so the parse try/except never saw it either.
    """
    assert ratelimit._parse_retry_after(raw) is None


def test_nan_retry_after_does_not_crash_the_request_path():
    def _raising_sleep(seconds):
        # Mirror real time.sleep, which rejects NaN and negatives.
        if seconds != seconds:
            raise ValueError("Invalid value NaN (not a number)")
        if seconds < 0:
            raise ValueError("sleep length must be non-negative")

    limiter = ratelimit.RateLimiter(rate_per_sec=1000, burst=1000,
                                    hourly_cap=10_000, sleep=lambda s: None)
    with respx.mock:
        respx.get("https://x.test/nan").mock(
            return_value=httpx.Response(429, headers={"Retry-After": "nan"})
        )
        with httpx.Client() as client:
            with pytest.raises(ratelimit.RateLimitExceeded):
                ratelimit.request_with_backoff(
                    client, "GET", "https://x.test/nan",
                    limiter=limiter, max_retries=1, sleep=_raising_sleep,
                )
