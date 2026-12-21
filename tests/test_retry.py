"""Retry/backoff policy helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from inboxpilot.retry import (
    RetryPolicy,
    http_status,
    is_retryable_status,
    is_transient_error,
    retry_after_from_error,
    retry_after_seconds,
)


def test_retry_policy_exponential_backoff_is_capped_and_jittered():
    policy = RetryPolicy(attempts=4, base_delay=0.5, max_delay=3.0, jitter=0.0)
    assert policy.attempts == 4
    assert [policy.delay(attempt) for attempt in (1, 2, 3, 4)] == [0.5, 1.0, 2.0, 3.0]

    jittered = RetryPolicy(attempts=2, base_delay=1.0, max_delay=10.0, jitter=0.25)
    assert jittered.delay(1) == 1.25
    assert jittered.delay(2) == 2.5

    # Retry-After overrides the exponential schedule, but is still capped.
    assert policy.delay(1, retry_after=1.5) == 1.5
    assert policy.delay(1, retry_after=100.0) == 3.0
    assert policy.delay(1, retry_after=0.0) == 0.0


def test_retry_policy_clamps_invalid_values():
    policy = RetryPolicy(attempts=0, base_delay=-1, max_delay=-2, jitter=-0.5)
    assert policy.attempts == 1
    assert policy.base_delay == 0.0
    assert policy.max_delay == 0.0
    assert policy.jitter == 0.0
    assert policy.delay(1) == 0.0


def test_retry_after_accepts_seconds_and_http_dates():
    assert retry_after_seconds({"Retry-After": "2.5"}) == 2.5
    assert retry_after_seconds({"retry-after": " 0 "}) == 0.0
    assert retry_after_seconds({"Retry-After": ""}) is None
    assert retry_after_seconds({}) is None

    future = datetime.now(timezone.utc) + timedelta(seconds=30)
    parsed = retry_after_seconds({"Retry-After": future.strftime("%a, %d %b %Y %H:%M:%S GMT")})
    assert parsed is not None
    assert 20.0 <= parsed <= 31.0


def test_status_and_transient_error_helpers():
    for status in (408, 425, 429, 500, 502, 503, 504):
        assert is_retryable_status(status)
    for status in (400, 401, 403, 404, 409, 422, None):
        assert not is_retryable_status(status)

    class FakeHttpError(Exception):
        def __init__(self, status: int, retry_after: str | None = None):
            super().__init__("boom")
            self.status_code = status
            self.resp = {"retry-after": retry_after} if retry_after is not None else {}

    assert http_status(FakeHttpError(429)) == 429
    assert retry_after_from_error(FakeHttpError(429, "4")) == 4.0
    assert retry_after_from_error(RuntimeError("plain")) is None
    assert is_transient_error(TimeoutError("slow"))
    assert is_transient_error(ConnectionResetError("reset"))
    assert not is_transient_error(ValueError("bad"))
