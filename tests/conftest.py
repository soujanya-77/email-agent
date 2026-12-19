"""Shared fixtures for InboxPilot tests."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from inboxpilot.config import Settings
from inboxpilot.gateway.demo import seed_demo_workspace
from inboxpilot.models import EmailMessage

TZ = "Asia/Kolkata"
# A Wednesday morning, so "tomorrow" and weekday parsing land on working days.
SIM_NOW = datetime(2026, 12, 16, 9, 0, tzinfo=ZoneInfo(TZ))


@pytest.fixture
def sim_now() -> datetime:
    return SIM_NOW


@pytest.fixture
def settings(tmp_path: Path, sim_now: datetime) -> Settings:
    seeded = tmp_path / "data"
    seed_demo_workspace(
        seeded,
        now=sim_now,
        owner_name="Soujanya",
        owner_email="soujanya@example.com",
        tz_name=TZ,
        force=True,
    )
    return Settings(
        data_dir=seeded,
        owner_name="Soujanya",
        owner_email="soujanya@example.com",
        timezone=TZ,
        workspace_mode="demo",
        workspace_transport="rest",
        llm_provider="heuristic",
        digest_hour=8,
        digest_minute=0,
        scheduler_enabled=False,
    )


def make_email(
    *,
    sender_name: str = "Arjun Mehta",
    sender_email: str = "arjun.mehta@example.com",
    subject: str = "Quick coffee chat?",
    body: str = "Hi Soujanya,\n\nAre you free tomorrow at 3:00 PM for a 30-minute chat?",
    email_id: str = "test-email-1",
    received_at: datetime | None = None,
) -> EmailMessage:
    return EmailMessage(
        id=email_id,
        thread_id=f"thread-{email_id}",
        sender_name=sender_name,
        sender_email=sender_email,
        recipient="soujanya@example.com",
        subject=subject,
        body=body,
        snippet=" ".join(body.split())[:160],
        received_at=received_at or SIM_NOW,
    )
