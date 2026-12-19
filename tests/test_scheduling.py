"""Calendar parsing and free-slot tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from inboxpilot.models import format_slot
from inboxpilot.scheduling import (
    compute_reply_context,
    find_free_slots,
    get_tz,
    parse_proposed_time,
)

TZ = "Asia/Kolkata"


def _local(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(TZ))


def _event(title: str, start: datetime, end: datetime) -> dict:
    return {
        "id": title.lower().replace(" ", "-"),
        "title": title,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "all_day": False,
    }


def test_parse_iso_and_relative_times(sim_now):
    assert parse_proposed_time("Can we meet on 2026-12-17 at 15:30?", sim_now, TZ) == _local(2026, 12, 17, 15, 30)
    assert parse_proposed_time("Are you free tomorrow at 3:00 PM?", sim_now, TZ) == _local(2026, 12, 17, 15, 0)
    assert parse_proposed_time("Could we do today at 4pm?", sim_now, TZ) == _local(2026, 12, 16, 16, 0)


def test_parse_weekday_and_named_dates(sim_now):
    # sim_now is Wednesday 16 Dec 2026.
    assert parse_proposed_time("How about Friday at 11:00 AM?", sim_now, TZ) == _local(2026, 12, 18, 11, 0)
    assert parse_proposed_time("Can we meet on 21 Dec at 10:00 AM?", sim_now, TZ) == _local(2026, 12, 21, 10, 0)
    assert parse_proposed_time("Does December 22, 2:30 PM work?", sim_now, TZ) == _local(2026, 12, 22, 14, 30)


def test_parse_returns_none_without_a_time(sim_now):
    assert parse_proposed_time("Let me know when you have time.", sim_now, TZ) is None
    assert parse_proposed_time("", sim_now, TZ) is None


def test_free_proposed_time_when_calendar_is_open(sim_now):
    events = [_event("Morning sync", _local(2026, 12, 17, 11, 0), _local(2026, 12, 17, 12, 0))]
    ctx = compute_reply_context(
        events,
        text="Can we meet tomorrow at 3:00 PM?",
        owner_name="Soujanya",
        now=sim_now,
        tz_name=TZ,
    )
    assert ctx.proposed_status == "free"
    assert ctx.proposed_time == _local(2026, 12, 17, 15, 0)
    assert ctx.note() == "Proposed time is free on your calendar (Kolkata)."
    assert len(ctx.slots) == 1


def test_busy_proposed_time_gets_suggested_alternative(sim_now):
    events = [_event("Portfolio review", _local(2026, 12, 17, 15, 0), _local(2026, 12, 17, 15, 45))]
    ctx = compute_reply_context(
        events,
        text="Can we meet tomorrow at 3:00 PM?",
        owner_name="Soujanya",
        now=sim_now,
        tz_name=TZ,
    )
    assert ctx.proposed_status == "busy"
    assert ctx.conflict_title == "Portfolio review"
    assert ctx.slots, "a busy slot should produce an alternative"
    # 15:00-15:45 is busy, so the next free 30-minute slot starts at 16:00.
    assert ctx.slots[0].start == _local(2026, 12, 17, 16, 0)
    assert "conflicts with an event (Portfolio review)" in ctx.note()
    assert "Suggested alternative" in ctx.note()


def test_outside_hours_and_weekend_are_flagged(sim_now):
    evening = compute_reply_context(
        [], text="Can we talk today at 7:00 PM?", owner_name="Soujanya", now=sim_now, tz_name=TZ
    )
    assert evening.proposed_status == "outside_hours"
    assert "outside working hours" in evening.note()
    assert evening.slots[0].start == _local(2026, 12, 17, 9, 30)

    weekend = compute_reply_context(
        [], text="Could we meet on Saturday at 11:00 AM?", owner_name="Soujanya", now=sim_now, tz_name=TZ
    )
    assert weekend.proposed_status == "outside_hours"
    # Next working day after Saturday 19 Dec is Monday 21 Dec at 9:30.
    assert weekend.slots[0].start == _local(2026, 12, 21, 9, 30)


def test_past_proposed_time_falls_back_to_free_slots(sim_now):
    ctx = compute_reply_context(
        [], text="Can we meet today at 8:00 AM?", owner_name="Soujanya", now=sim_now, tz_name=TZ
    )
    assert ctx.proposed_time is None
    assert ctx.proposed_status == "none"
    assert "No specific time proposed" in ctx.note()
    assert len(ctx.slots) >= 2


def test_find_free_slots_skips_busy_periods_and_honours_lead_time(sim_now):
    events = [
        _event("Standup", _local(2026, 12, 16, 9, 30), _local(2026, 12, 16, 10, 0)),
        _event("Sync", _local(2026, 12, 16, 11, 0), _local(2026, 12, 16, 12, 0)),
    ]
    slots = find_free_slots(events, sim_now, TZ, limit=3)
    starts = [slot.start for slot in slots]
    assert starts == [
        _local(2026, 12, 16, 10, 0),
        _local(2026, 12, 16, 10, 30),
        _local(2026, 12, 16, 12, 0),
    ]
    # Nothing should start in the past or inside an event.
    for slot in slots:
        assert slot.start >= sim_now + timedelta(minutes=30)
        assert slot.end - slot.start == timedelta(minutes=30)


def test_find_free_slots_no_time_skips_weekend():
    # Saturday morning -> first slots are Monday 21 Dec during working hours.
    saturday = _local(2026, 12, 19, 10, 0)
    slots = find_free_slots([], saturday, TZ, limit=2)
    assert slots[0].start == _local(2026, 12, 21, 9, 30)
    assert slots[1].start == _local(2026, 12, 21, 10, 0)


def test_format_slot_is_readable():
    from inboxpilot.models import TimeSlot

    slot = TimeSlot(start=_local(2026, 12, 17, 15, 0), end=_local(2026, 12, 17, 15, 30))
    assert format_slot(slot, TZ) == "Thu, 17 Dec · 3:00 PM"


def test_get_tz_falls_back_to_utc_for_unknown_zone():
    assert get_tz("Not/AZone") is timezone.utc
