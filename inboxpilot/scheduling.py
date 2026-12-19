"""Calendar-aware scheduling helpers: parse proposed times and find free slots."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .models import ReplyContext, TimeSlot

WORK_START = time(9, 30)
WORK_END = time(17, 0)
SLOT_MINUTES = 30
MEETING_MINUTES = 30
MIN_LEAD = timedelta(minutes=30)

_WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_WEEKDAY_PATTERN = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
_MONTH_PATTERN = "|".join(sorted(_MONTHS, key=len, reverse=True))
_TIME_PATTERN = r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>a\.?m\.?|p\.?m\.?)?"
_AT_TIME = rf"(?:\bat\s+|\bat\s*,\s*|,\s*|\s+){_TIME_PATTERN}"

_ISO_RE = re.compile(
    r"\b(?P<year>20\d{2})-(?P<month>\d{2})-(?P<day>\d{2})(?:[t\s]+(?:at\s+)?)(?P<hour>\d{1,2}):(?P<minute>\d{2})\b",
    re.IGNORECASE,
)
_REL_DAY_RE = re.compile(rf"\b(?P<rel>today|tomorrow)\b(?:[^.\n]{{0,30}}?){_AT_TIME}", re.IGNORECASE)
_WEEKDAY_RE = re.compile(
    rf"\b(?P<mod>next|this|coming|on)?\s*(?P<weekday>{_WEEKDAY_PATTERN})\b(?:[^.\n]{{0,30}}?){_AT_TIME}",
    re.IGNORECASE,
)
_DMY_RE = re.compile(
    rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<month>{_MONTH_PATTERN})\.?(?:,?\s+(?P<year>20\d{{2}}))?(?:[^.\n]{{0,12}}?){_AT_TIME}",
    re.IGNORECASE,
)
_MDY_RE = re.compile(
    rf"\b(?P<month>{_MONTH_PATTERN})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(?P<year>20\d{{2}}))?(?:[^.\n]{{0,12}}?){_AT_TIME}",
    re.IGNORECASE,
)


def get_tz(tz_name: str) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(tz_name)
    except Exception:  # pragma: no cover - invalid config fallback
        return timezone.utc


def _build_time(hour_s: str, minute_s: str | None, ampm: str | None) -> time | None:
    hour = int(hour_s)
    minute = int(minute_s) if minute_s is not None else 0
    marker = (ampm or "").lower().replace(".", "")
    if marker == "pm" and hour < 12:
        hour += 12
    elif marker == "am" and hour == 12:
        hour = 0
    elif not marker and 1 <= hour <= 7:
        # "at 3" in a meeting email almost always means 3 PM.
        hour += 12
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def _at_local(day: date, at: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, at, tzinfo=tz)


def parse_proposed_time(text: str, now: datetime, tz_name: str) -> datetime | None:
    """Extract a proposed meeting start time from free text, if present.

    Supports ISO datetimes, today/tomorrow, weekdays, and day-month / month-day
    phrases. Returns a timezone-aware datetime, or None when nothing is found.
    """
    if not text:
        return None
    tz = get_tz(tz_name)
    local_now = now.astimezone(tz)
    haystack = re.sub(r"\s+", " ", text)

    candidates: list[tuple[int, datetime]] = []

    for match in _ISO_RE.finditer(haystack):
        try:
            dt = datetime(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
                int(match.group("hour")),
                int(match.group("minute")),
                tzinfo=tz,
            )
        except ValueError:
            continue
        candidates.append((match.start(), dt))

    for match in _REL_DAY_RE.finditer(haystack):
        at = _build_time(match.group("hour"), match.group("minute"), match.group("ampm"))
        if at is None:
            continue
        day = local_now.date() + (timedelta(days=1) if match.group("rel").lower() == "tomorrow" else timedelta())
        dt = _at_local(day, at, tz)
        candidates.append((match.start(), dt))

    for match in _WEEKDAY_RE.finditer(haystack):
        at = _build_time(match.group("hour"), match.group("minute"), match.group("ampm"))
        if at is None:
            continue
        target = _WEEKDAYS[match.group("weekday").lower()]
        delta = (target - local_now.weekday()) % 7
        modifier = (match.group("mod") or "").lower()
        if modifier == "next" and delta == 0:
            delta = 7
        dt = _at_local(local_now.date() + timedelta(days=delta), at, tz)
        if dt <= local_now:
            dt += timedelta(days=7)
        # "next Tuesday" when today is Monday: delta=1 is this week, so for
        # "next" nudge into the following week unless the weekday is already past.
        if modifier == "next" and 0 < delta < 7 and target > local_now.weekday():
            # Keep the nearest upcoming weekday for "next Tuesday" if it is
            # within the same week; this matches how most people write email.
            pass
        candidates.append((match.start(), dt))

    for match in _DMY_RE.finditer(haystack):
        at = _build_time(match.group("hour"), match.group("minute"), match.group("ampm"))
        if at is None:
            continue
        month = _MONTHS[match.group("month").lower()]
        day_num = int(match.group("day"))
        year = int(match.group("year")) if match.group("year") else local_now.year
        try:
            day_date = date(year, month, day_num)
        except ValueError:
            continue
        if not match.group("year") and day_date < local_now.date():
            day_date = date(year + 1, month, day_num)
        candidates.append((match.start(), _at_local(day_date, at, tz)))

    for match in _MDY_RE.finditer(haystack):
        at = _build_time(match.group("hour"), match.group("minute"), match.group("ampm"))
        if at is None:
            continue
        month = _MONTHS[match.group("month").lower()]
        day_num = int(match.group("day"))
        year = int(match.group("year")) if match.group("year") else local_now.year
        try:
            day_date = date(year, month, day_num)
        except ValueError:
            continue
        if not match.group("year") and day_date < local_now.date():
            day_date = date(year + 1, month, day_num)
        candidates.append((match.start(), _at_local(day_date, at, tz)))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


# ---------------------------------------------------------------------------
# Calendar events and availability
# ---------------------------------------------------------------------------


def _event_bounds(event: dict[str, Any], tz: ZoneInfo) -> tuple[datetime, datetime] | None:
    if event.get("all_day"):
        return None
    start_raw = event.get("start")
    end_raw = event.get("end")
    if not start_raw or not end_raw:
        return None
    try:
        start = datetime.fromisoformat(str(start_raw).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(end_raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=tz)
    if end.tzinfo is None:
        end = end.replace(tzinfo=tz)
    return start.astimezone(tz), end.astimezone(tz)


def _overlap(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


def _is_work_start_candidate(dt: datetime) -> bool:
    if dt.weekday() >= 5:
        return False
    local_time = dt.timetz().replace(tzinfo=None)
    return WORK_START <= local_time < WORK_END


def find_free_slots(
    events: Iterable[dict[str, Any]],
    now: datetime,
    tz_name: str,
    *,
    start_at: datetime | None = None,
    days: int = 7,
    limit: int = 3,
    duration_minutes: int = MEETING_MINUTES,
) -> list[TimeSlot]:
    """Find up to `limit` free working-hour slots, avoiding calendar events."""
    tz = get_tz(tz_name)
    local_now = now.astimezone(tz)
    duration = timedelta(minutes=duration_minutes)

    busy: list[tuple[datetime, datetime]] = []
    for event in events:
        bounds = _event_bounds(event, tz)
        if bounds:
            busy.append(bounds)

    if start_at is not None:
        cursor = start_at.astimezone(tz)
    else:
        cursor = local_now + MIN_LEAD
    # Round up to the next 30-minute boundary.
    cursor = cursor.replace(second=0, microsecond=0)
    remainder = cursor.minute % SLOT_MINUTES
    if remainder:
        cursor += timedelta(minutes=SLOT_MINUTES - remainder)
    if cursor.minute % SLOT_MINUTES == 0 and cursor.second == 0 and cursor < local_now + MIN_LEAD:
        cursor += timedelta(minutes=SLOT_MINUTES)

    end_search = (local_now + timedelta(days=max(days, 1))).date()
    slots: list[TimeSlot] = []
    guard = 0
    while len(slots) < limit and cursor.date() <= end_search and guard < 2000:
        guard += 1
        local_time = cursor.timetz().replace(tzinfo=None)
        day_end = datetime.combine(cursor.date(), WORK_END, tzinfo=tz)
        day_start = datetime.combine(cursor.date(), WORK_START, tzinfo=tz)
        if cursor.weekday() >= 5 or local_time >= WORK_END or cursor + duration > day_end:
            cursor = datetime.combine(cursor.date() + timedelta(days=1), WORK_START, tzinfo=tz)
            continue
        if cursor < day_start:
            cursor = day_start
            continue
        if cursor < local_now + MIN_LEAD:
            cursor += timedelta(minutes=SLOT_MINUTES)
            continue
        conflict = any(_overlap(cursor, cursor + duration, b_start, b_end) for b_start, b_end in busy)
        if conflict:
            cursor += timedelta(minutes=SLOT_MINUTES)
            continue
        slots.append(TimeSlot(start=cursor, end=cursor + duration))
        cursor += duration
    return slots


def compute_reply_context(
    events: Iterable[dict[str, Any]],
    *,
    text: str,
    owner_name: str,
    now: datetime,
    tz_name: str,
) -> ReplyContext:
    """Combine a proposed time from the email with the user's calendar."""
    tz = get_tz(tz_name)
    local_now = now.astimezone(tz)
    event_list = list(events)
    proposed = parse_proposed_time(text, local_now, tz_name)
    base = ReplyContext(owner_name=owner_name, timezone=tz_name)

    if proposed is None:
        base.slots = find_free_slots(event_list, local_now, tz_name)
        return base

    proposed = proposed.astimezone(tz)
    base.proposed_time = proposed
    end = proposed + timedelta(minutes=MEETING_MINUTES)
    local_time = proposed.timetz().replace(tzinfo=None)

    if proposed <= local_now:
        # The time mentioned has already passed; treat it as no proposal.
        base.proposed_time = None
        base.proposed_status = "none"
        base.slots = find_free_slots(event_list, local_now, tz_name)
        return base

    if proposed.weekday() >= 5 or not (WORK_START <= local_time and end <= datetime.combine(proposed.date(), WORK_END, tzinfo=tz)):
        base.proposed_status = "outside_hours"
        next_day = datetime.combine(proposed.date() + timedelta(days=1), WORK_START, tzinfo=tz)
        base.slots = find_free_slots(event_list, local_now, tz_name, start_at=next_day)
        return base

    conflict_title: str | None = None
    for event in event_list:
        bounds = _event_bounds(event, tz)
        if bounds and _overlap(proposed, end, bounds[0], bounds[1]):
            conflict_title = str(event.get("title") or "another event")
            break
    if conflict_title is not None:
        base.proposed_status = "busy"
        base.conflict_title = conflict_title
        base.slots = find_free_slots(event_list, local_now, tz_name, start_at=proposed + timedelta(minutes=SLOT_MINUTES))
        return base

    base.proposed_status = "free"
    base.slots = [TimeSlot(start=proposed, end=end)]
    return base


def local_day_bounds(now: datetime, tz_name: str) -> tuple[datetime, datetime]:
    tz = get_tz(tz_name)
    local_now = now.astimezone(tz)
    start = datetime.combine(local_now.date(), time(0, 0), tzinfo=tz)
    return start, start + timedelta(days=1)
