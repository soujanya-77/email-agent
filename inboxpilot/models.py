"""Shared data models."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Priority = Literal["high", "normal", "low"]
DraftStatus = Literal["pending", "sent", "rejected"]
DigestStatus = Literal["preview", "sent", "failed"]
AllowedLabel = Literal["Action Needed", "Meeting", "Finance", "Newsletter", "FYI", "Personal"]


class EmailMessage(BaseModel):
    id: str
    thread_id: str = ""
    sender_name: str = ""
    sender_email: str
    recipient: str = ""
    subject: str = ""
    body: str = ""
    snippet: str = ""
    received_at: datetime
    source: str = "demo"
    # Triage output (populated after processing)
    label: str | None = None
    summary: str | None = None
    confidence: float | None = None
    priority: Priority | None = None
    needs_reply: bool = False
    routine: bool = False
    needs_human: bool = False
    reason: str = ""
    calendar_note: str | None = None
    draft_id: str | None = None
    draft_status: str | None = None
    processed_at: datetime | None = None

    @field_validator("subject", "body", "snippet", "sender_name", mode="before")
    @classmethod
    def _clean_text(cls, value: object) -> str:
        if value is None:
            return ""
        return str(value).replace("\x00", "").strip()

    def short_sender(self) -> str:
        if self.sender_name:
            return self.sender_name
        return self.sender_email.split("@")[0] if self.sender_email else "Unknown"


class Analysis(BaseModel):
    """Structured result of the triage step for one email."""

    label: str
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    summary: str = ""
    needs_reply: bool = False
    routine: bool = False
    priority: Priority = "normal"
    reason: str = ""
    # Internal safety flag: the model output was unusable even after one
    # corrective retry, so the item must be reviewed by a human.
    needs_review: bool = False


class AnalysisPayload(BaseModel):
    """Strict schema for one LLM triage response.

    Extra keys, missing keys, non-boolean flags, out-of-range confidence, and
    labels outside the six-label taxonomy are rejected. The LLM engine retries
    once with correction feedback and otherwise marks the item for human review.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    label: AllowedLabel
    confidence: float = Field(ge=0.0, le=1.0)
    summary: str = Field(min_length=1, max_length=260)
    needs_reply: bool
    routine: bool
    priority: Priority
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("summary", "reason", mode="before")
    @classmethod
    def _non_blank(cls, value: object) -> object:
        if isinstance(value, str):
            value = " ".join(value.split())
            if not value:
                raise ValueError("must not be blank")
        return value


class DraftPayload(BaseModel):
    """Strict schema for one LLM draft response."""

    model_config = ConfigDict(extra="forbid", strict=True)

    subject: str = Field(min_length=1, max_length=300)
    body: str = Field(min_length=20, max_length=4000)

    @field_validator("subject", "body", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value


class TimeSlot(BaseModel):
    start: datetime
    end: datetime


class ReplyContext(BaseModel):
    """Calendar context handed to the draft writer."""

    owner_name: str
    timezone: str
    proposed_time: datetime | None = None
    proposed_status: Literal["free", "busy", "outside_hours", "none"] = "none"
    conflict_title: str | None = None
    slots: list[TimeSlot] = Field(default_factory=list)

    def note(self) -> str:
        tz_abbr = self.timezone.split("/")[-1].replace("_", " ")
        if self.proposed_time and self.proposed_status == "free":
            return f"Proposed time is free on your calendar ({tz_abbr})."
        if self.proposed_time and self.proposed_status == "busy":
            conflict = f" ({self.conflict_title})" if self.conflict_title else ""
            alt = self._format_slot(0)
            return f"Proposed time conflicts with an event{conflict}. Suggested alternative: {alt}."
        if self.proposed_time and self.proposed_status == "outside_hours":
            alt = self._format_slot(0)
            return f"Proposed time is outside working hours. Suggested alternative: {alt}."
        if self.slots:
            return f"No specific time proposed. Next free slots checked against your calendar: {self._format_slot(0)}, {self._format_slot(1)}."
        return "No free slot found in the next five working days; reply may need a manual time suggestion."

    def _format_slot(self, index: int) -> str:
        if index >= len(self.slots):
            return "—"
        return format_slot(self.slots[index], self.timezone)


def format_slot(slot: TimeSlot, tz_name: str) -> str:
    from zoneinfo import ZoneInfo

    local = slot.start.astimezone(ZoneInfo(tz_name))
    return local.strftime("%a, %d %b · %I:%M %p").replace(" 0", " ")


class DraftContent(BaseModel):
    subject: str
    body: str


class DraftRecord(BaseModel):
    id: str
    email_id: str
    provider_draft_id: str | None = None
    to_name: str = ""
    to_email: str
    subject: str
    body: str
    status: DraftStatus = "pending"
    calendar_note: str | None = None
    edited_by_user: bool = False
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None = None
    provider_message_id: str | None = None
    error: str | None = None
    # Joined context for the dashboard
    email_subject: str = ""
    email_summary: str = ""
    email_from: str = ""
    email_label: str = ""
    email_received_at: datetime | None = None


class DigestRecord(BaseModel):
    id: str
    for_date: str
    subject: str
    html: str
    text: str
    status: DigestStatus = "preview"
    provider_message_id: str | None = None
    created_at: datetime
    sent_at: datetime | None = None
    error: str | None = None
    email_count: int = 0


class RunResult(BaseModel):
    fetched: int = 0
    newly_processed: int = 0
    skipped: int = 0
    drafts_created: int = 0
    needs_human: int = 0
    labels: dict[str, int] = Field(default_factory=dict)
    duration_seconds: float = 0.0
    engine: str = ""
    transport: str = ""
    mode: str = ""


# ---------------------------------------------------------------------------
# API request bodies
# ---------------------------------------------------------------------------


class RunRequest(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)


class DraftUpdateRequest(BaseModel):
    subject: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, max_length=12000)


class DigestSendRequest(BaseModel):
    force: bool = False
