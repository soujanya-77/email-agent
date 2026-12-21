"""Shared retry/backoff helpers for external API calls.

The policy is deliberately small: exponential backoff with optional jitter,
capped delays, and support for HTTP ``Retry-After``. Callers decide whether an
operation is safe to retry; sending mail must never be retried blindly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Mapping

RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Exponential backoff configuration for one external dependency."""

    attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    jitter: float = 0.15

    def __post_init__(self) -> None:
        object.__setattr__(self, "attempts", max(1, int(self.attempts)))
        object.__setattr__(self, "base_delay", max(0.0, float(self.base_delay)))
        object.__setattr__(self, "max_delay", max(self.base_delay, float(self.max_delay)))
        object.__setattr__(self, "jitter", max(0.0, float(self.jitter)))

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        """Return the delay before retry number ``attempt`` (1-based)."""
        if retry_after is not None and retry_after >= 0:
            return min(float(retry_after), self.max_delay)
        base = min(self.max_delay, self.base_delay * (2 ** max(0, attempt - 1)))
        if base <= 0:
            return 0.0
        # Jitter is bounded and only ever lengthens the wait slightly, which
        # avoids synchronized retries without making tests unpredictable when
        # jitter is set to zero.
        return min(self.max_delay, base + (base * self.jitter))


def is_retryable_status(status_code: int | None) -> bool:
    return status_code in RETRYABLE_STATUS_CODES


def retry_after_seconds(headers: Mapping[str, str] | None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP date)."""
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def http_status(exc: BaseException) -> int | None:
    """Best-effort status extraction for googleapiclient/httpx-style errors."""
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None) or getattr(exc, "resp", None)
        status = getattr(response, "status_code", None) or getattr(response, "status", None)
    if status is None:
        resp = getattr(exc, "resp", None)
        status = getattr(resp, "status", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def is_transient_error(exc: BaseException) -> bool:
    """True for timeouts/connection failures that are generally safe to retry."""
    return isinstance(exc, (TimeoutError, ConnectionError, OSError))


def retry_after_from_error(exc: BaseException) -> float | None:
    """Read ``Retry-After`` from an httpx-style or googleapiclient error."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is not None:
        seconds = retry_after_seconds(headers)
        if seconds is not None:
            return seconds
    resp = getattr(exc, "resp", None)
    if resp is None:
        return None
    raw = None
    getheader = getattr(resp, "getheader", None)
    if callable(getheader):
        try:
            raw = getheader("retry-after")
        except Exception:
            raw = None
    if raw is None and isinstance(resp, Mapping):
        raw = resp.get("retry-after") or resp.get("Retry-After")
    if raw is None:
        return None
    return retry_after_seconds({"Retry-After": str(raw)})
