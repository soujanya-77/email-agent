"""Morning digest content, escaping, delivery and scheduler tests."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from inboxpilot.config import Settings
from inboxpilot.digest import DigestService
from inboxpilot.gateway.base import WorkspaceError, WorkspaceGateway
from inboxpilot.llm import HeuristicEngine
from inboxpilot.models import Analysis, DraftContent, EmailMessage
from inboxpilot.scheduler import DigestScheduler
from inboxpilot.store import Store
from inboxpilot.triage import TriageService

TZ = "Asia/Kolkata"


def _local(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, second, tzinfo=ZoneInfo(TZ))


class _DigestGateway(WorkspaceGateway):
    def __init__(self, events: list[dict[str, Any]] | None = None):
        self.events = events or []
        self.sent: list[dict[str, Any]] = []
        self.fail = False

    async def fetch_emails(self, limit: int = 50) -> list[EmailMessage]:
        return []

    async def apply_label(self, message_id: str, label: str) -> None:
        return None

    async def create_draft(self, **kwargs: Any) -> str:  # pragma: no cover - not used here
        raise NotImplementedError

    async def update_draft(self, **kwargs: Any) -> None:  # pragma: no cover - not used here
        raise NotImplementedError

    async def send_draft(self, **kwargs: Any) -> str:  # pragma: no cover - not used here
        raise NotImplementedError

    async def delete_draft(self, draft_id: str) -> None:  # pragma: no cover - not used here
        return None

    async def profile(self) -> dict[str, str]:
        return {"email": "soujanya@example.com", "name": "Soujanya"}

    async def send_digest(self, *, subject, html, text) -> str:
        if self.fail:
            raise WorkspaceError("Gmail send limit reached")
        self.sent.append({"subject": subject, "html": html, "text": text})
        return f"digest-msg-{len(self.sent)}"

    async def list_events(self, start_iso, end_iso):
        return list(self.events)


class _ScriptEngine:
    name = "scripted"

    async def analyze(self, email, *, now, tz_name):
        return Analysis(
            label="Action Needed",
            summary="<script>alert('summary')</script> Review the <b>proposal</b> & reply.",
            needs_reply=True,
            routine=False,
            priority="high",
            reason="<script>alert('reason')</script>",
        )

    async def draft_reply(self, email, analysis, context):
        return DraftContent(subject="Re: x", body="body")


async def _processed_store(tmp_path: Path) -> tuple[Store, _DigestGateway, Settings]:
    settings = Settings(data_dir=tmp_path, timezone=TZ, scheduler_enabled=False)
    store = Store(settings.db_path)
    gateway = _DigestGateway(
        events=[
            {
                "id": "evt-1",
                "title": "Design <review> & sync",
                "start": _local(16, 10, 0).isoformat(),
                "end": _local(16, 10, 30).isoformat(),
                "location": "Room <b>2</b>",
                "all_day": False,
            }
        ]
    )
    triage = TriageService(
        settings=settings,
        store=store,
        gateway=gateway,
        engine=_ScriptEngine(),
        now_fn=lambda: _local(16, 9, 0),
    )
    # Two recent processed emails plus an old one that falls outside the 24h window.
    old = EmailMessage(
        id="old",
        sender_email="old@example.com",
        sender_name="Old Sender",
        subject="Old news",
        body="Old body",
        received_at=_local(14, 10, 0),
    )
    recent = EmailMessage(
        id="recent-1",
        sender_email="evil@example.com",
        sender_name="<img src=x onerror=alert(1)>",
        subject="<script>alert('subject')</script> Proposal & budget",
        body="Please review <script>alert('body')</script> the proposal.",
        received_at=_local(16, 8, 30),
    )
    recent2 = EmailMessage(
        id="recent-2",
        sender_email="calendar-notification@google.com",
        sender_name="Google Calendar",
        subject="Invitation: Team <sync>",
        body="You have been invited.",
        received_at=_local(16, 8, 45),
    )
    for email in (old, recent, recent2):
        saved, _ = await triage._process_one(email, _local(16, 9, 0))
        assert saved.processed_at is not None
    return store, gateway, settings


async def test_digest_escapes_untrusted_content_and_formats_html_and_text(tmp_path):
    store, gateway, settings = await _processed_store(tmp_path)
    service = DigestService(settings=settings, store=store, gateway=gateway, now_fn=lambda: _local(16, 9, 0))
    record = await service.build(now=_local(16, 9, 0))

    assert record.for_date == "2026-12-16"
    assert record.email_count == 2  # old email outside the 24h window
    assert "2 need you" in record.subject
    assert record.subject.startswith("Morning Digest · Wed, 16 Dec")

    html = record.html
    # Raw script tags and event handlers from email content must never reach the digest.
    assert "<script>alert" not in html
    assert "<img src=x" not in html
    assert "<b>proposal</b>" not in html
    assert "<review>" not in html
    assert "&lt;script&gt;alert(&#x27;subject&#x27;)&lt;/script&gt;" in html or "&lt;script&gt;" in html
    assert "Design &lt;review&gt; &amp; sync" in html
    assert "Room &lt;b&gt;2&lt;/b&gt;" in html
    assert "Good morning" in html
    assert "InboxPilot" in html

    text = record.text
    assert "MORNING DIGEST" in text
    assert "Proposal & budget" in text
    assert "Old news" not in text
    assert record.status == "preview"
    assert gateway.sent == []  # building a preview never sends

    # Sending records the digest and logs an activity entry.
    sent, sent_now = await service.send(now=_local(16, 9, 5))
    assert sent_now is True
    assert sent.status == "sent"
    assert sent.sent_at == _local(16, 9, 5)
    assert len(gateway.sent) == 1
    assert gateway.sent[0]["html"] == record.html

    again, sent_now = await service.send(now=_local(16, 9, 6))
    assert sent_now is False
    assert again.id == sent.id
    assert len(gateway.sent) == 1

    forced, sent_now = await service.send(force=True, now=_local(16, 9, 7))
    assert sent_now is True
    assert forced.id != sent.id
    assert len(gateway.sent) == 2

    activity = store.list_activity(limit=50)
    assert any(item["type"] == "digest_sent" for item in activity)


async def test_failed_digest_send_is_recorded(tmp_path):
    store, gateway, settings = await _processed_store(tmp_path)
    gateway.fail = True
    service = DigestService(settings=settings, store=store, gateway=gateway, now_fn=lambda: _local(16, 9, 0))
    failure = None
    try:
        await service.send(now=_local(16, 9, 0))
    except WorkspaceError as exc:
        failure = exc
    assert failure is not None and "send limit" in str(failure)
    assert store.get_sent_digest_for_date("2026-12-16") is None
    activity = store.list_activity(limit=50)
    assert any(item["type"] == "digest_failed" for item in activity)


async def test_scheduler_window_grace_and_retry(tmp_path):
    store, gateway, settings = await _processed_store(tmp_path)
    settings = settings.with_overrides(digest_hour=8, digest_minute=0)
    service = DigestService(settings=settings, store=store, gateway=gateway, now_fn=lambda: _local(16, 8, 0))
    scheduler = DigestScheduler(settings=settings, digest_service=service, store=store, now_fn=lambda: _local(16, 8, 0))

    assert scheduler.is_due(_local(16, 7, 59)) is False
    assert scheduler.is_due(_local(16, 8, 0)) is True
    assert scheduler.is_due(_local(16, 8, 29)) is True
    assert scheduler.is_due(_local(16, 8, 30)) is False  # outside the 30-minute grace window
    assert scheduler.is_due(_local(16, 15, 0)) is False

    assert await scheduler.tick(_local(16, 7, 0)) is False
    assert gateway.sent == []

    # Failure: no send, recorded, and retried at most once a minute.
    gateway.fail = True
    assert await scheduler.tick(_local(16, 8, 5)) is False
    assert await scheduler.tick(_local(16, 8, 5, 30)) is False  # throttled (< 60 seconds)
    gateway.fail = False
    assert await scheduler.tick(_local(16, 8, 6, 10)) is True
    assert len(gateway.sent) == 1

    # Once today's digest exists, the scheduler stays quiet.
    assert scheduler.is_due(_local(16, 8, 10)) is False
    assert await scheduler.tick(_local(16, 8, 10)) is False
    assert len(gateway.sent) == 1

    # Next day at the scheduled minute is due again.
    assert scheduler.is_due(_local(17, 8, 0)) is True
    assert await scheduler.tick(_local(17, 8, 0)) is True
    assert len(gateway.sent) == 2
