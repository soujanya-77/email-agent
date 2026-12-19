"""Offline triage engine, deterministic drafts and LLM adapter tests."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from inboxpilot.config import Settings
from inboxpilot.fixtures import build_demo_emails, ground_truth_by_email_id
from inboxpilot.llm import (
    HeuristicEngine,
    LLMError,
    OpenAICompatibleEngine,
    ResilientEngine,
    _display_sender_name,
    build_engine,
    heuristic_draft,
    reply_subject,
)
from inboxpilot.models import Analysis, EmailMessage, ReplyContext, TimeSlot
from inboxpilot.taxonomy import LABEL_NAMES

from conftest import SIM_NOW, TZ, make_email


async def test_heuristic_engine_matches_all_fixture_labels(sim_now):
    engine = HeuristicEngine()
    emails = build_demo_emails(sim_now, TZ)
    truth = ground_truth_by_email_id()
    assert len(emails) == 50
    mismatches = []
    for raw in emails:
        email = EmailMessage.model_validate(raw)
        analysis = await engine.analyze(email, now=sim_now, tz_name=TZ)
        if analysis.label != truth[email.id]["label"]:
            mismatches.append((email.id, analysis.label, truth[email.id]["label"]))
        assert analysis.label in LABEL_NAMES
        assert 0.0 <= analysis.confidence <= 1.0
        assert analysis.summary
    assert mismatches == []


async def test_heuristic_engine_handles_generic_messages(sim_now):
    engine = HeuristicEngine()
    email = make_email(
        subject="Hello",
        body="Just checking in with no particular request or question.",
    )
    analysis = await engine.analyze(email, now=sim_now, tz_name=TZ)
    assert analysis.label in LABEL_NAMES
    assert analysis.summary


def test_display_sender_name_greetings():
    def sender(name: str) -> str:
        return _display_sender_name(make_email(sender_name=name))

    assert sender("Arjun Mehta") == "Arjun"
    assert sender("Nikhil — Lab Office") == "Nikhil"
    assert sender("Dr. Priya Sharma") == "Dr. Priya"
    assert sender("Exam Cell") == "there"
    assert sender("Placement Office") == "there"
    assert sender("Support Team") == "there"
    assert sender("") == "there"


def test_reply_subject_prefixes_once():
    assert reply_subject("Quick sync") == "Re: Quick sync"
    assert reply_subject("Re: Quick sync") == "Re: Quick sync"
    assert reply_subject("RE: Quick sync") == "RE: Quick sync"
    assert reply_subject("") == "Re: your email"


def test_action_needed_acknowledgement_draft_is_polite():
    email = make_email(
        sender_name="Exam Cell",
        sender_email="examcell@cambridge-inst.edu",
        subject="Please confirm receipt of your NPTEL exam hall ticket",
        body="Your NPTEL exam hall ticket has been emailed to you. Kindly confirm receipt so we can update the exam records.",
    )
    analysis = Analysis(label="Action Needed", routine=True, needs_reply=True, summary="Confirm receipt")
    context = ReplyContext(owner_name="Soujanya", timezone=TZ)
    draft = heuristic_draft(email, analysis, context)
    assert draft.subject == "Re: Please confirm receipt of your NPTEL exam hall ticket"
    assert draft.body.startswith("Hi there,")
    assert "confirm" in draft.body.lower()
    assert "Best,\nSoujanya" in draft.body


def test_meeting_draft_uses_calendar_context():
    tz = ZoneInfo(TZ)
    start = datetime(2026, 12, 17, 15, 0, tzinfo=tz)
    context = ReplyContext(
        owner_name="Soujanya",
        timezone=TZ,
        proposed_time=start,
        proposed_status="free",
        slots=[TimeSlot(start=start, end=start.replace(minute=30))],
    )
    email = make_email(subject="Quick sync?", body="Are you free tomorrow at 3:00 PM?")
    analysis = Analysis(label="Meeting", routine=True, needs_reply=True, summary="Meeting request")
    draft = heuristic_draft(email, analysis, context)
    assert draft.body.startswith("Hi Arjun,")
    assert "Thu, 17 Dec · 3:00 PM works for me" in draft.body


def test_meeting_draft_offers_alternatives_when_busy():
    tz = ZoneInfo(TZ)
    start = datetime(2026, 12, 17, 15, 0, tzinfo=tz)
    alt1 = datetime(2026, 12, 17, 16, 0, tzinfo=tz)
    alt2 = datetime(2026, 12, 18, 10, 0, tzinfo=tz)
    context = ReplyContext(
        owner_name="Soujanya",
        timezone=TZ,
        proposed_time=start,
        proposed_status="busy",
        conflict_title="Portfolio review",
        slots=[
            TimeSlot(start=alt1, end=alt1.replace(minute=30)),
            TimeSlot(start=alt2, end=alt2.replace(minute=30)),
        ],
    )
    email = make_email(subject="Quick sync?", body="Are you free tomorrow at 3:00 PM?")
    analysis = Analysis(label="Meeting", routine=True, needs_reply=True, summary="Meeting request")
    draft = heuristic_draft(email, analysis, context)
    assert "Thu, 17 Dec · 4:00 PM" in draft.body
    assert "Fri, 18 Dec · 10:00 AM" in draft.body
    assert "works for me" not in draft.body


def _mock_engine(handler, **kwargs) -> OpenAICompatibleEngine:
    return OpenAICompatibleEngine(
        api_key="test-key",
        base_url="https://llm.test/v1",
        model="test-model",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


async def test_openai_engine_analyzes_and_drafts(sim_now):
    seen: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append((str(request.url), body))
        if "Classify this email" in body["messages"][1]["content"]:
            content = {
                "label": "Meeting",
                "confidence": 0.91,
                "summary": "Arjun asks for a 30-minute chat tomorrow.",
                "needs_reply": True,
                "routine": True,
                "priority": "normal",
                "reason": "Clear meeting request.",
            }
        else:
            content = {"subject": "Re: Coffee chat", "body": "Hi Arjun,\n\nTomorrow at 3:00 PM works for me. Please send an invite.\n\nBest,\nSoujanya"}
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": json.dumps(content)}}]},
        )

    engine = _mock_engine(handler)
    email = make_email()
    analysis = await engine.analyze(email, now=sim_now, tz_name=TZ)
    assert analysis.label == "Meeting"
    assert analysis.confidence == 0.91
    assert analysis.routine is True
    assert analysis.reason == "Clear meeting request."

    start = datetime(2026, 12, 17, 15, 0, tzinfo=ZoneInfo(TZ))
    context = ReplyContext(
        owner_name="Soujanya",
        timezone=TZ,
        proposed_status="free",
        proposed_time=start,
        slots=[TimeSlot(start=start, end=start.replace(minute=30))],
    )
    draft = await engine.draft_reply(email, analysis, context)
    assert draft.subject == "Re: Coffee chat"
    assert draft.body.startswith("Hi Arjun,")

    assert len(seen) == 2
    assert all(url == "https://llm.test/v1/chat/completions" for url, _ in seen)
    assert all(body["model"] == "test-model" for _, body in seen)
    first = seen[0][1]
    assert first["response_format"] == {"type": "json_object"}
    assert "Arjun Mehta" in first["messages"][1]["content"]


async def test_openai_engine_tolerates_fenced_json_and_retries_without_response_format(sim_now):
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        calls.append(body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "response_format is not supported"}})
        fenced = "```json\n" + json.dumps({"label": "FYI", "confidence": 0.8, "summary": "A note."}) + "\n```"
        return httpx.Response(200, json={"choices": [{"message": {"content": fenced}}]})

    engine = _mock_engine(handler)
    analysis = await engine.analyze(make_email(), now=sim_now, tz_name=TZ)
    assert analysis.label == "FYI"
    assert len(calls) == 2
    assert "response_format" in calls[0]
    assert "response_format" not in calls[1]


async def test_openai_engine_errors_are_llm_errors(sim_now):
    def bad_status(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="upstream exploded")

    engine = _mock_engine(bad_status)
    with pytest.raises(LLMError, match="LLM request failed \\(500\\)"):
        await engine.analyze(make_email(), now=sim_now, tz_name=TZ)

    def unknown_label(request: httpx.Request) -> httpx.Response:
        content = json.dumps({"label": "Definitely Not A Label", "summary": "x"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    with pytest.raises(LLMError, match="unknown label"):
        await _mock_engine(unknown_label).analyze(make_email(), now=sim_now, tz_name=TZ)

    def malformed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    with pytest.raises(LLMError, match="missing choices"):
        await _mock_engine(malformed).analyze(make_email(), now=sim_now, tz_name=TZ)

    no_key = OpenAICompatibleEngine(api_key="")
    with pytest.raises(LLMError, match="LLM_API_KEY is not configured"):
        await no_key.analyze(make_email(), now=sim_now, tz_name=TZ)


async def test_resilient_engine_falls_back_when_primary_fails(sim_now):
    class Broken:
        name = "llm:broken"

        async def analyze(self, email, *, now, tz_name):
            raise LLMError("boom")

        async def draft_reply(self, email, analysis, context):
            raise LLMError("boom")

    engine = ResilientEngine(Broken(), HeuristicEngine())
    analysis = await engine.analyze(make_email(), now=sim_now, tz_name=TZ)
    assert analysis.label in LABEL_NAMES
    draft = await engine.draft_reply(
        make_email(),
        Analysis(label="Meeting", routine=True, needs_reply=True, summary="x"),
        ReplyContext(owner_name="Soujanya", timezone=TZ),
    )
    assert draft.subject.startswith("Re:")
    assert draft.body.strip()


def test_build_engine_selects_provider(tmp_path):
    offline = build_engine(Settings(data_dir=tmp_path, llm_provider="auto", llm_api_key=""))
    assert isinstance(offline, HeuristicEngine)

    online = build_engine(Settings(data_dir=tmp_path, llm_provider="auto", llm_api_key="sk-test"))
    assert isinstance(online, ResilientEngine)
    assert online.name == "llm:gpt-4o-mini"
