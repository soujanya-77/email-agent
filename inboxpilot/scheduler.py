"""In-process scheduler that sends the morning digest once per day."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from .config import Settings
from .digest import DigestService
from .scheduling import get_tz
from .store import Store

logger = logging.getLogger("inboxpilot.scheduler")

# If the app starts inside this window after the scheduled time, send today's
# digest; if it starts much later, wait for tomorrow instead of mailing a stale
# "morning" digest in the evening.
DIGEST_GRACE_MINUTES = 30
CHECK_INTERVAL_SECONDS = 20


class DigestScheduler:
    def __init__(
        self,
        *,
        settings: Settings,
        digest_service: DigestService,
        store: Store,
        now_fn: Callable[[], datetime] | None = None,
    ):
        self.settings = settings
        self.digest_service = digest_service
        self.store = store
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self._last_attempt_date: str | None = None
        self._last_attempt_at: datetime | None = None

    def is_due(self, now: datetime | None = None) -> bool:
        now = now or self._now()
        local_now = now.astimezone(get_tz(self.settings.timezone))
        scheduled = local_now.replace(
            hour=self.settings.digest_hour,
            minute=self.settings.digest_minute,
            second=0,
            microsecond=0,
        )
        if not (scheduled <= local_now < scheduled + timedelta(minutes=DIGEST_GRACE_MINUTES)):
            return False
        for_date = local_now.date().isoformat()
        if self.store.get_sent_digest_for_date(for_date) is not None:
            return False
        if self._last_attempt_at is not None and self._last_attempt_date == for_date:
            # Do not hammer a failing provider; retry at most once a minute.
            if (now - self._last_attempt_at).total_seconds() < 60:
                return False
        return True

    async def tick(self, now: datetime | None = None) -> bool:
        """Send the digest if it is due. Returns True when a send was attempted."""
        now = now or self._now()
        if not self.is_due(now):
            return False
        local_now = now.astimezone(get_tz(self.settings.timezone))
        self._last_attempt_date = local_now.date().isoformat()
        self._last_attempt_at = now
        try:
            record, sent_now = await self.digest_service.send(now=now)
            if sent_now:
                logger.info("Morning digest sent (%s emails).", record.email_count)
            return sent_now
        except Exception as exc:  # keep the scheduler alive; activity log records the failure
            logger.warning("Morning digest attempt failed: %s", exc)
            return False

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        stop_event = stop_event or asyncio.Event()
        while not stop_event.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Digest scheduler loop error: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=CHECK_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                continue
