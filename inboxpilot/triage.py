"""Triage orchestration: analyze, label, check calendar, draft, hold for approval."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .audit import DecisionAudit, draft_input_hash, email_input_hash
from .config import Settings
from .gateway.base import WorkspaceError, WorkspaceGateway
from .llm import LLMError, LLMOutputError, TriageEngine
from .models import (
    Analysis,
    DraftContent,
    DraftRecord,
    EmailMessage,
    ReplyContext,
    RunResult,
)
from .scheduling import compute_reply_context, get_tz
from .store import Store
from .taxonomy import LABEL_NAMES, is_calendar_notice, normalize_label, routine_guard

logger = logging.getLogger("inboxpilot.triage")


class DraftStateError(ValueError):
    """The draft is not in a state that allows the requested action."""


def _short(text: str, limit: int = 64) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


class TriageService:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        gateway: WorkspaceGateway,
        engine: TriageEngine,
        now_fn: Callable[[], datetime] | None = None,
        audit: DecisionAudit | None = None,
    ):
        self.settings = settings
        self.store = store
        self.gateway = gateway
        self.engine = engine
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self.audit = audit or DecisionAudit(settings.decision_log_path)
        self._run_lock = asyncio.Lock()

    # ------------------------------------------------------------- analysis
    def _finalize(self, email: EmailMessage, analysis: Analysis) -> tuple[Analysis, bool, bool]:
        """Apply the deterministic safety policy on top of any engine's output."""
        label = normalize_label(analysis.label)
        if label is None:
            label = "FYI"
            analysis.reason = "Unknown label from model; routed to FYI for safety."
        needs_review = bool(analysis.needs_review)
        if needs_review:
            # Strict model validation failed even after one corrective retry:
            # never draft or rely on a model-proposed label; route to a human.
            label = "FYI"
            analysis.needs_review = True
            analysis.routine = False
            if not analysis.reason.strip():
                analysis.reason = "Needs human review: model output could not be validated."
        analysis.label = label
        analysis.confidence = max(0.0, min(1.0, float(analysis.confidence)))
        analysis.summary = _short(analysis.summary, 240) if len(analysis.summary) > 240 else analysis.summary
        if not analysis.summary.strip():
            analysis.summary = _short(" ".join(email.body.split()), 200) or email.subject

        calendar_notice = is_calendar_notice(email.sender_email, email.subject, email.body)
        if calendar_notice:
            analysis.needs_reply = False

        # Calendar invitations/updates never need an email reply draft, even
        # when an engine (or the heuristic) proposed a routine Meeting draft.
        allowed, guard_reason = routine_guard(
            label, email.subject, email.body, bool(analysis.routine) and not calendar_notice
        )
        routine = allowed
        if calendar_notice and not needs_review:
            analysis.reason = "Calendar invitation or update — no reply draft needed."
        elif analysis.routine and not allowed:
            analysis.reason = f"Routine draft blocked — {guard_reason}"

        needs_reply = bool(analysis.needs_reply)
        if label in {"Newsletter", "FYI"} or calendar_notice:
            needs_reply = False
        if routine:
            needs_reply = True

        priority = analysis.priority if analysis.priority in {"high", "normal", "low"} else "normal"
        if label == "Newsletter":
            priority = "low"

        if routine:
            needs_human = False
        elif label == "Action Needed":
            needs_human = True
        elif label == "Finance":
            needs_human = needs_reply or priority == "high"
        elif label == "Personal":
            needs_human = needs_reply or priority == "high"
        elif label == "FYI":
            needs_human = priority == "high"
        elif label == "Meeting":
            needs_human = needs_reply or priority == "high"
        else:
            needs_human = True

        if needs_review:
            needs_human = True
            needs_reply = False

        analysis.needs_reply = needs_reply
        analysis.routine = routine
        analysis.priority = priority  # type: ignore[assignment]
        return analysis, routine, needs_human

    async def _reply_context(self, email: EmailMessage, now: datetime) -> ReplyContext:
        tz_name = self.settings.timezone
        local_now = now.astimezone(get_tz(tz_name))
        start_iso = now.astimezone(timezone.utc).isoformat()
        end_iso = (now + timedelta(days=10)).astimezone(timezone.utc).isoformat()
        events = await self.gateway.list_events(start_iso, end_iso)
        return compute_reply_context(
            events,
            text=f"{email.subject}\n{email.body}",
            owner_name=self.settings.owner_name,
            now=local_now,
            tz_name=tz_name,
        )

    def _draft_context(self, draft: DraftRecord) -> tuple[EmailMessage | None, str, float]:
        """Look up the original email label/confidence for a draft decision."""
        email = self.store.get_email(draft.email_id) if self.store is not None else None
        label = email.label if email is not None and email.label else "FYI"
        confidence = float(email.confidence) if email is not None and email.confidence is not None else 0.0
        return email, label, confidence

    async def _process_one(self, email: EmailMessage, now: datetime) -> tuple[EmailMessage, DraftRecord | None]:
        analysis = await self.engine.analyze(email, now=now, tz_name=self.settings.timezone)
        analysis, routine, needs_human = self._finalize(email, analysis)

        draft: DraftRecord | None = None
        draft_content: DraftContent | None = None
        reply_context: ReplyContext | None = None
        calendar_note: str | None = None

        if routine:
            if analysis.label == "Meeting":
                # Only meeting replies need the calendar; acknowledgements do not.
                reply_context = await self._reply_context(email, now)
                calendar_note = reply_context.note()
            else:
                reply_context = ReplyContext(
                    owner_name=self.settings.owner_name, timezone=self.settings.timezone
                )
            try:
                draft_content = await self.engine.draft_reply(email, analysis, reply_context)
            except LLMError as exc:
                logger.warning("Draft generation failed for %s (%s); escalating to human review", email.id, exc)
                routine = False
                needs_human = True
                analysis.routine = False
                draft_content = None
                if isinstance(exc, LLMOutputError):
                    analysis.reason = "LLM draft output failed validation; escalated for human review."
                else:
                    analysis.reason = "Draft generation failed; escalated for human review."
            if draft_content is not None and not draft_content.body.strip():
                # Never create an empty draft; fall back to human review.
                routine = False
                needs_human = True
                analysis.routine = False
                analysis.reason = "Draft was empty; escalated for manual review."

        await self.gateway.apply_label(email.id, analysis.label)

        provider_draft_id: str | None = None
        if routine and draft_content is not None and reply_context is not None:
            provider_draft_id = await self.gateway.create_draft(
                message_id=email.id,
                thread_id=email.thread_id,
                to_email=email.sender_email,
                subject=draft_content.subject,
                body=draft_content.body,
            )

        processed = email.model_copy(
            update={
                "label": analysis.label,
                "summary": analysis.summary,
                "confidence": analysis.confidence,
                "priority": analysis.priority,
                "needs_reply": analysis.needs_reply,
                "routine": routine,
                "needs_human": needs_human,
                "reason": analysis.reason,
                "calendar_note": calendar_note,
                "processed_at": now,
            }
        )

        if routine and draft_content is not None and provider_draft_id and reply_context is not None:
            draft = DraftRecord(
                id=f"draft-{uuid.uuid4().hex[:12]}",
                email_id=email.id,
                provider_draft_id=provider_draft_id,
                to_name=email.sender_name or email.sender_email,
                to_email=email.sender_email,
                subject=draft_content.subject,
                body=draft_content.body,
                status="pending",
                calendar_note=calendar_note,
                created_at=now,
                updated_at=now,
            )
            processed = processed.model_copy(update={"draft_id": draft.id})
            self.store.upsert_email(processed)
            draft = self.store.create_draft(draft)
        else:
            self.store.upsert_email(processed)

        saved = self.store.get_email(email.id) or processed
        if analysis.needs_review:
            action, outcome = "fallback_needs_review", "queued_for_review"
        elif draft is not None:
            action, outcome = "draft_created", "pending_approval"
        elif needs_human:
            action, outcome = "needs_human_review", "queued_for_review"
        else:
            action, outcome = "labeled", "no_reply_needed"
        self.audit.record(
            action=action,
            input_hash=email_input_hash(email),
            label=saved.label or analysis.label,
            confidence=analysis.confidence,
            outcome=outcome,
            email_id=email.id,
            draft_id=draft.id if draft is not None else None,
            reason=analysis.reason,
            actor="triage",
            details={
                "priority": saved.priority or "normal",
                "needs_reply": bool(saved.needs_reply),
                "routine": bool(saved.routine),
                "needs_human": bool(saved.needs_human),
                "needs_review": bool(analysis.needs_review),
                "engine": self.engine.name,
            },
            at=now,
        )
        return saved, draft

    # ------------------------------------------------------------------ run
    async def run(self, limit: int = 50) -> RunResult:
        """Fetch the latest inbox messages, triage new ones, and prepare drafts."""
        async with self._run_lock:
            started = time.perf_counter()
            now = self._now()
            fetched = await self.gateway.fetch_emails(limit)
            result = RunResult(
                fetched=len(fetched),
                engine=self.engine.name,
                mode=self.settings.workspace_mode,
                transport=self.settings.workspace_transport,
            )

            for email in reversed(fetched):  # process oldest first
                existing = self.store.get_email(email.id)
                if existing is not None and existing.processed_at is not None:
                    result.skipped += 1
                    continue
                saved, draft = await self._process_one(email, now)
                result.newly_processed += 1
                if saved.label:
                    result.labels[saved.label] = result.labels.get(saved.label, 0) + 1
                if draft is not None:
                    result.drafts_created += 1
                    self.store.add_activity(
                        "draft_created",
                        f"Drafted a reply to {_short(saved.sender_name or saved.sender_email, 32)}: “{_short(saved.subject)}”.",
                        ref_id=draft.id,
                        at=now,
                    )
                if saved.needs_human:
                    result.needs_human += 1

            result.duration_seconds = round(time.perf_counter() - started, 4)
            if result.newly_processed:
                self.store.add_activity(
                    "run",
                    f"Triaged {result.newly_processed} new email(s): {result.drafts_created} routine draft(s) ready, "
                    f"{result.needs_human} need your review.",
                    at=now,
                )
            else:
                self.store.add_activity(
                    "run",
                    f"Checked the latest {result.fetched} email(s); nothing new to triage.",
                    at=now,
                )
            return result

    # --------------------------------------------------------------- drafts
    async def update_draft(self, draft_id: str, *, subject: str | None = None, body: str | None = None) -> DraftRecord:
        draft = self.store.get_draft(draft_id)
        if draft is None:
            raise LookupError("Draft not found.")
        if draft.status != "pending":
            raise DraftStateError(f"Only pending drafts can be edited (this one is {draft.status}).")
        changes: dict[str, Any] = {}
        # Imported lazily to avoid a circular import at module load.
        from .gateway.google import sanitize_header

        if subject is not None:
            clean_subject = sanitize_header(subject)
            if not clean_subject:
                raise ValueError("Subject cannot be empty.")
            changes["subject"] = clean_subject[:300]
        if body is not None:
            clean_body = (body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
            if not clean_body:
                raise ValueError("Draft body cannot be empty.")
            if len(clean_body) > 12000:
                raise ValueError("Draft body is too long (12,000 characters max).")
            changes["body"] = clean_body
        if not changes:
            return draft
        now = self._now()
        changes.update({"edited_by_user": True, "updated_at": now})
        updated = self.store.update_draft(draft_id, **changes)
        if updated is None:
            raise LookupError("Draft not found.")
        self.store.add_activity(
            "draft_edited",
            f"Edited the draft to {_short(updated.to_name or updated.to_email, 32)} before sending.",
            ref_id=draft_id,
            at=now,
        )
        _email, label, confidence = self._draft_context(updated)
        self.audit.record(
            action="draft_edited",
            input_hash=draft_input_hash(updated),
            label=label,
            confidence=confidence,
            outcome="pending_approval",
            email_id=updated.email_id,
            draft_id=draft_id,
            reason="Draft edited before sending.",
            actor="human",
            details={"edited_by_user": True},
            at=now,
        )
        return updated

    async def approve_draft(self, draft_id: str) -> DraftRecord:
        """Send a pending draft. This is the only path that sends a reply."""
        draft = self.store.get_draft(draft_id)
        if draft is None:
            raise LookupError("Draft not found.")
        if draft.status != "pending":
            raise DraftStateError(f"This draft is already {draft.status}.")
        if not draft.body.strip():
            raise ValueError("Cannot send an empty draft.")
        if not draft.provider_draft_id:
            raise DraftStateError("Draft has no provider draft id; re-run triage to recreate it.")
        email = self.store.get_email(draft.email_id)
        if email is None:
            raise LookupError("The original email for this draft is no longer available.")

        now = self._now()
        _email, label, confidence = self._draft_context(draft)
        approval_hash = draft_input_hash(draft)
        try:
            provider_message_id = await self.gateway.send_draft(
                draft_id=draft.provider_draft_id,
                message_id=email.id,
                thread_id=email.thread_id,
                to_email=draft.to_email,
                subject=draft.subject,
                body=draft.body,
            )
        except WorkspaceError as exc:
            self.store.update_draft(draft_id, error=str(exc)[:500], updated_at=now)
            self.store.add_activity(
                "send_failed",
                f"Could not send the draft to {_short(draft.to_name or draft.to_email, 32)}: {_short(str(exc), 90)}",
                ref_id=draft_id,
                at=now,
            )
            self.audit.record(
                action="send_approved",
                input_hash=approval_hash,
                label=label,
                confidence=confidence,
                outcome="failed",
                email_id=draft.email_id,
                draft_id=draft_id,
                reason=str(exc),
                actor="human",
                details={"error": str(exc)[:300]},
                at=now,
            )
            raise

        updated = self.store.update_draft(
            draft_id,
            status="sent",
            sent_at=now,
            updated_at=now,
            provider_message_id=provider_message_id,
            error=None,
        )
        self.store.add_activity(
            "draft_sent",
            f"Sent the approved reply to {_short(draft.to_name or draft.to_email, 32)}: “{_short(draft.subject)}”.",
            ref_id=draft_id,
            at=now,
        )
        self.audit.record(
            action="send_approved",
            input_hash=approval_hash,
            label=label,
            confidence=confidence,
            outcome="sent",
            email_id=draft.email_id,
            draft_id=draft_id,
            reason="Human approved the draft; sent via the workspace gateway.",
            actor="human",
            details={
                "provider_message_id": provider_message_id,
                "edited_by_user": bool(draft.edited_by_user),
            },
            at=now,
        )
        if updated is None:
            raise LookupError("Draft disappeared after sending.")
        return updated

    async def reject_draft(self, draft_id: str) -> DraftRecord:
        draft = self.store.get_draft(draft_id)
        if draft is None:
            raise LookupError("Draft not found.")
        if draft.status != "pending":
            raise DraftStateError(f"This draft is already {draft.status}.")
        now = self._now()
        _email, label, confidence = self._draft_context(draft)
        reject_hash = draft_input_hash(draft)
        updated = self.store.update_draft(draft_id, status="rejected", updated_at=now, error=None)
        if updated is None:
            raise LookupError("Draft not found.")
        # Rejected drafts should not linger in Gmail's drafts folder.
        delete_error: str | None = None
        if draft.provider_draft_id:
            try:
                await self.gateway.delete_draft(draft.provider_draft_id)
            except WorkspaceError as exc:
                delete_error = str(exc)
                logger.warning("Could not delete provider draft %s: %s", draft.provider_draft_id, exc)
        self.store.add_activity(
            "draft_rejected",
            f"Discarded the draft to {_short(draft.to_name or draft.to_email, 32)}: “{_short(draft.subject)}”.",
            ref_id=draft_id,
            at=now,
        )
        self.audit.record(
            action="send_rejected",
            input_hash=reject_hash,
            label=label,
            confidence=confidence,
            outcome="rejected",
            email_id=draft.email_id,
            draft_id=draft_id,
            reason=(
                "Human rejected the draft; provider draft deleted."
                if delete_error is None
                else f"Human rejected the draft; provider delete failed: {delete_error}"
            ),
            actor="human",
            details={
                "provider_draft_deleted": delete_error is None,
                "delete_error": delete_error[:200] if delete_error else None,
            },
            at=now,
        )
        return updated

    def available_labels(self) -> tuple[str, ...]:
        return LABEL_NAMES
