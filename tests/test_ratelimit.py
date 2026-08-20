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
