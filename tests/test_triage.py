"""Triage orchestration, safety policy, approval workflow and idempotency."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from inboxpilot.fixtures import build_demo_emails, build_demo_events, ground_truth_by_email_id
from inboxpilot.gateway.base import WorkspaceError, WorkspaceGateway
from inboxpilot.llm import HeuristicEngine
from inboxpilot.models import Analysis, DraftContent, EmailMessage
from inboxpilot.store import Store
from inboxpilot.triage import DraftStateError, TriageService

from conftest import SIM_NOW, TZ, make_email


class FakeGateway(WorkspaceGateway):
    mode_label = "Demo workspace"
    transport_label = "Fake transport"

    def __init__(self, emails: list[EmailMessage], events: list[dict[str, Any]] | None = None):
        self.emails = list(emails)
        self.events = list(events or [])
        self.labels: dict[str, str] = {}
        self.drafts: dict[str, dict[str, Any]] = {}
        self.sent: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.digests: list[dict[str, Any]] = []
        self.calendar_calls = 0
        self.fail_send = False
        self._counter = 0

    async def fetch_emails(self, limit: int = 50) -> list[EmailMessage]:
        return sorted(self.emails, key=lambda e: e.received_at, reverse=True)[:limit]

    async def apply_label(self, message_id: str, label: str) -> None:
        self.labels[message_id] = label

    async def create_draft(self, *, message_id, thread_id, to_email, subject, body) -> str:
        self._counter += 1
        provider_id = f"provider-draft-{self._counter}"
        self.drafts[provider_id] = {
            "message_id": message_id,
            "thread_id": thread_id,
            "to_email": to_email,
            "subject": subject,
            "body": body,
        }
        return provider_id

    async def update_draft(self, *, draft_id, message_id, thread_id, to_email, subject, body) -> None:
        self.drafts[draft_id] = {
            "message_id": message_id,
            "thread_id": thread_id,
            "to_email": to_email,
            "subject": subject,
            "body": body,
        }

    async def send_draft(self, *, draft_id, message_id, thread_id, to_email, subject, body) -> str:
        if self.fail_send:
            raise WorkspaceError("Mailbox temporarily unavailable")
        self._counter += 1
        message_id_out = f"sent-{self._counter}"
        self.sent.append(
            {
                "draft_id": draft_id,
                "message_id": message_id,
                "thread_id": thread_id,
                "to_email": to_email,
                "subject": subject,
                "body": body,
                "id": message_id_out,
            }
        )
        return message_id_out

    async def delete_draft(self, draft_id: str) -> None:
        self.deleted.append(draft_id)
        self.drafts.pop(draft_id, None)

    async def send_digest(self, *, subject, html, text) -> str:
        self.digests.append({"subject": subject, "html": html, "text": text})
        return f"digest-{len(self.digests)}"

    async def list_events(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        self.calendar_calls += 1
        return list(self.events)

    async def profile(self) -> dict[str, str]:
        return {"email": "soujanya@example.com", "name": "Soujanya"}


def _fixture_gateway(sim_now=SIM_NOW) -> FakeGateway:
    emails = [EmailMessage.model_validate(raw) for raw in build_demo_emails(sim_now, TZ)]
    events = build_demo_events(sim_now, TZ)
    return FakeGateway(emails, events)


def _service(tmp_path: Path, gateway: FakeGateway, engine=None) -> TriageService:
    store = Store(tmp_path / "triage.db")
    return TriageService(
        settings=_settings_for_tests(tmp_path),
        store=store,
        gateway=gateway,
        engine=engine or HeuristicEngine(),
        now_fn=lambda: SIM_NOW,
    )


def _settings_for_tests(tmp_path: Path):
    from inboxpilot.config import Settings

    return Settings(data_dir=tmp_path, timezone=TZ, workspace_transport="rest", scheduler_enabled=False)


async def test_full_run_matches_ground_truth_and_is_idempotent(tmp_path):
    gateway = _fixture_gateway()
    service = _service(tmp_path, gateway)

    first = await service.run(limit=50)
    assert first.fetched == 50
    assert first.newly_processed == 50
    assert first.skipped == 0
    assert first.engine == "heuristic-offline-v1"
    assert first.transport == "rest"
    assert first.mode == "demo"
    assert sum(first.labels.values()) == 50
    assert first.drafts_created == 11
    assert first.needs_human == 25
    assert set(gateway.labels) == {e.id for e in gateway.emails}

    truth = ground_truth_by_email_id()
    emails = service.store.list_emails(limit=50)
    assert len(emails) == 50
    assert len(service.store.list_drafts(limit=200)) == 11

    for email in emails:
        expected = truth[email.id]
        assert email.label == expected["label"], email.id
        assert email.summary, email.id
        assert email.processed_at is not None, email.id
        assert email.routine == expected["routine"], email.id
        if expected["routine"]:
            assert email.needs_human is False
            assert email.draft_id
            assert email.draft_status == "pending"
        else:
            assert email.draft_id is None

    by_label: dict[str, int] = {}
    for email in emails:
        by_label[email.label] = by_label.get(email.label, 0) + 1
    assert by_label == {
        "Action Needed": 10,
        "Meeting": 10,
        "Finance": 6,
        "Newsletter": 6,
        "FYI": 9,
        "Personal": 9,
    }

    second = await service.run(limit=50)
    assert second.newly_processed == 0
    assert second.skipped == 50
    assert second.drafts_created == 0
    assert len(gateway.labels) == 50  # no new label calls
    assert len(service.store.list_drafts(limit=200)) == 11


async def test_only_meeting_drafts_consult_calendar(tmp_path):
    gateway = _fixture_gateway()
    service = _service(tmp_path, gateway)
    await service.run(limit=50)

    drafts = service.store.list_drafts(limit=200)
    meeting = [d for d in drafts if d.email_label == "Meeting"]
    action = [d for d in drafts if d.email_label == "Action Needed"]
    assert len(meeting) == 7
    assert len(action) == 4
    # Exactly one calendar lookup per routine Meeting draft, none for acknowledgements.
    assert gateway.calendar_calls == 7
    for draft in meeting:
        assert draft.calendar_note
    for draft in action:
        assert draft.calendar_note is None
        assert draft.body.startswith("Hi ")


class _StaticEngine:
    name = "test-engine"

    def __init__(self, analysis: Analysis, draft: DraftContent | None = None):
        self.analysis = analysis
        self.draft = draft
        self.draft_calls = 0

    async def analyze(self, email, *, now, tz_name):
        return self.analysis.model_copy(deep=True)

    async def draft_reply(self, email, analysis, context):
        self.draft_calls += 1
        return self.draft or DraftContent(subject="Re: test", body="Hi there,\n\nThanks.\n\nBest,\nSoujanya")


async def test_finalize_blocks_risky_or_unknown_llm_output():
    gateway = FakeGateway([])
    service = TriageService(
        settings=_settings_for_tests(Path(".")),
        store=None,  # type: ignore[arg-type]  -- _finalize is pure
        gateway=gateway,
        engine=HeuristicEngine(),
    )
    email = make_email(subject="Invoice overdue", body="Please confirm receipt and sign the contract now.")

    risky, routine, needs_human = service._finalize(
        email,
        Analysis(label="Action Needed", summary="Confirm", needs_reply=True, routine=True, priority="high"),
    )
    assert risky.label == "Action Needed"
    assert routine is False
    assert needs_human is True
    assert "Routine draft blocked" in risky.reason
    assert risky.needs_reply is True  # still needs a human reply, just not an automatic draft

    unknown, routine, needs_human = service._finalize(
        email,
        Analysis(label="Something Else", summary="", needs_reply=True, routine=True),
    )
    assert unknown.label == "FYI"
    assert routine is False
    assert unknown.summary
    assert unknown.needs_reply is False


async def test_finalize_unknown_label_routes_to_fyi_safely():
    service = TriageService(
        settings=_settings_for_tests(Path(".")),
        store=None,  # type: ignore[arg-type]
        gateway=FakeGateway([]),
        engine=HeuristicEngine(),
    )
    email = make_email(subject="Just checking in", body="No action needed, just saying hello.")
    result, routine, needs_human = service._finalize(
        email, Analysis(label="???", summary="", needs_reply=True, routine=True, priority="normal")
    )
    assert result.label == "FYI"
    assert routine is False
    assert needs_human is False
    assert "Routine draft blocked" in result.reason
    assert result.needs_reply is False


async def test_calendar_notice_never_gets_a_routine_draft(tmp_path):
    email = make_email(
        sender_name="Google Calendar",
        sender_email="calendar-notification@google.com",
        subject="Invitation: Team sync @ Thu Dec 17, 10am",
        body="You have been invited to the following event.",
    )
    gateway = FakeGateway([email])
    engine = _StaticEngine(
        Analysis(label="Meeting", summary="Calendar invite", needs_reply=True, routine=True, priority="normal")
    )
    service = _service(tmp_path, gateway, engine)
    result = await service.run(limit=50)
    assert result.drafts_created == 0
    saved = service.store.get_email(email.id)
    assert saved.label == "Meeting"
    assert saved.needs_reply is False
    assert saved.routine is False
    assert saved.needs_human is False  # nothing to draft and nothing to review
    assert "Calendar invitation" in saved.reason
    assert gateway.calendar_calls == 0


async def test_empty_draft_escalates_instead_of_creating_draft(tmp_path):
    gateway = FakeGateway([make_email()])
    engine = _StaticEngine(
        Analysis(label="Meeting", summary="Quick chat", needs_reply=True, routine=True, priority="normal"),
        draft=DraftContent(subject="Re: Quick coffee chat?", body="   "),
    )
    service = _service(tmp_path, gateway, engine)
    result = await service.run(limit=50)
    assert result.drafts_created == 0
    saved = service.store.get_email("test-email-1")
    assert saved.routine is False
    assert saved.needs_human is True
    assert "empty" in saved.reason.lower()
    assert gateway.drafts == {}


async def test_edit_approve_and_reject_draft_lifecycle(tmp_path):
    gateway = FakeGateway(_fixture_gateway().emails)
    service = _service(tmp_path, gateway)
    await service.run(limit=50)
    drafts = service.store.list_drafts(status="pending", limit=200)
    assert len(drafts) == 11

    first, second, third = drafts[0], drafts[1], drafts[2]

    # Edit validation and success.
    with pytest.raises(ValueError, match="Subject cannot be empty"):
        await service.update_draft(first.id, subject="   ")
    with pytest.raises(ValueError, match="body cannot be empty"):
        await service.update_draft(first.id, body="  \n ")
    with pytest.raises(LookupError):
        await service.update_draft("draft-missing", subject="Re: nope")
    updated = await service.update_draft(first.id, subject="Re: Updated subject", body="Hi,\n\nUpdated body.\n\nBest,\nSoujanya")
    assert updated.edited_by_user is True
    assert updated.subject == "Re: Updated subject"
    assert updated.status == "pending"

    # Approve sends exactly the edited content, once.
    sent = await service.approve_draft(first.id)
    assert sent.status == "sent"
    assert sent.sent_at is not None
    assert sent.provider_message_id
    assert len(gateway.sent) == 1
    assert gateway.sent[0]["subject"] == "Re: Updated subject"
    assert "Updated body." in gateway.sent[0]["body"]
    assert gateway.sent[0]["to_email"] == first.to_email
    with pytest.raises(DraftStateError, match="already sent"):
        await service.approve_draft(first.id)
    with pytest.raises(DraftStateError, match="already sent"):
        await service.reject_draft(first.id)
    with pytest.raises(DraftStateError, match="Only pending drafts"):
        await service.update_draft(first.id, subject="Re: too late")

    # Reject deletes the provider draft and never sends.
    rejected = await service.reject_draft(second.id)
    assert rejected.status == "rejected"
    assert second.provider_draft_id in gateway.deleted
    assert len(gateway.sent) == 1
    with pytest.raises(DraftStateError, match="already rejected"):
        await service.reject_draft(second.id)
    with pytest.raises(DraftStateError, match="already rejected"):
        await service.approve_draft(second.id)

    # Third draft is untouched and still pending.
    still = service.store.get_draft(third.id)
    assert still.status == "pending"
    assert still.edited_by_user is False

    stats = service.store.stats()
    assert stats["pending_drafts"] == 9
    assert stats["sent_drafts"] == 1
    assert stats["rejected_drafts"] == 1


async def test_failed_send_keeps_draft_pending_and_records_error(tmp_path):
    gateway = FakeGateway(_fixture_gateway().emails)
    service = _service(tmp_path, gateway)
    await service.run(limit=50)
    draft = service.store.list_drafts(status="pending", limit=1)[0]
    gateway.fail_send = True
    with pytest.raises(WorkspaceError, match="temporarily unavailable"):
        await service.approve_draft(draft.id)
    after = service.store.get_draft(draft.id)
    assert after.status == "pending"
    assert after.error and "temporarily unavailable" in after.error
    assert gateway.sent == []

    # Retry succeeds and clears the error.
    gateway.fail_send = False
    sent = await service.approve_draft(draft.id)
    assert sent.status == "sent"
    assert sent.error is None
    assert sent.sent_at is not None


async def test_triage_can_run_again_after_drafts_are_handled(tmp_path):
    gateway = FakeGateway(_fixture_gateway().emails)
    service = _service(tmp_path, gateway)
    await service.run(limit=50)
    draft = service.store.list_drafts(status="pending", limit=1)[0]
    await service.approve_draft(draft.id)
    rerun = await service.run(limit=50)
    assert rerun.newly_processed == 0
    assert len(gateway.sent) == 1
    assert len(service.store.list_drafts(limit=200)) == 11
