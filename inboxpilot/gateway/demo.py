"""Bundled demo workspace backed by a local JSON file.

The same two backend classes power:
  * the in-process demo gateway (WORKSPACE_TRANSPORT=rest), and
  * the bundled Gmail / Calendar MCP servers (WORKSPACE_TRANSPORT=mcp).

That way the MCP path is exercised end-to-end without real credentials.
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..fixtures import build_demo_emails, build_demo_events
from ..models import EmailMessage
from ..scheduling import get_tz
from ..taxonomy import LABEL_NAMES
from .base import WorkspaceError, WorkspaceGateway

_LOCK = threading.RLock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _workspace_path(data_dir: Path) -> Path:
    return Path(data_dir) / "demo_workspace.json"


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise WorkspaceError("Demo workspace is not seeded yet. Run `python -m inboxpilot reset-demo`.")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WorkspaceError(f"Could not read the demo workspace: {exc}") from exc


def seed_demo_workspace(
    data_dir: Path,
    *,
    now: datetime | None = None,
    owner_name: str = "Soujanya",
    owner_email: str = "soujanya@example.com",
    tz_name: str = "Asia/Kolkata",
    force: bool = False,
    emails: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
) -> Path:
    """Create the demo workspace if missing (or always when force=True)."""
    path = _workspace_path(data_dir)
    with _LOCK:
        if path.exists() and not force:
            return path
        now = now or datetime.now(get_tz(tz_name))
        local_now = now.astimezone(get_tz(tz_name))
        inbox = emails if emails is not None else build_demo_emails(
            local_now, tz_name, recipient=owner_email
        )
        calendar = events if events is not None else build_demo_events(local_now, tz_name)
        state = {
            "version": 1,
            "seeded_at": _utc_now_iso(),
            "owner_name": owner_name,
            "owner_email": owner_email,
            "emails": inbox,
            "events": calendar,
            "labels_applied": {},
            "drafts": {},
            "outbox": [],
            "counters": {"draft": 0, "sent": 0},
        }
        _write_json_atomic(path, state)
    return path


class DemoGmailBackend:
    """JSON-backed implementation of the Gmail MCP tool contract."""

    def __init__(self, data_dir: Path):
        self.path = _workspace_path(data_dir)

    def get_profile(self) -> dict[str, str]:
        with _LOCK:
            state = _read_json(self.path)
        return {"email": state.get("owner_email", ""), "name": state.get("owner_name", "")}

    def list_messages(self, limit: int = 50) -> list[dict[str, Any]]:
        with _LOCK:
            state = _read_json(self.path)
        applied = state.get("labels_applied", {}) or {}
        messages: list[dict[str, Any]] = []
        for raw in state.get("emails", []):
            item = dict(raw)
            label = applied.get(str(item.get("id", "")))
            if label:
                item["label"] = label
            messages.append(item)
        messages.sort(key=lambda m: str(m.get("received_at", "")), reverse=True)
        return messages[: max(1, min(int(limit), 500))]

    def apply_label(self, message_id: str, label: str) -> dict[str, Any]:
        if label not in LABEL_NAMES:
            raise WorkspaceError(f"Unknown label: {label}")
        with _LOCK:
            state = _read_json(self.path)
            if not any(str(m.get("id")) == message_id for m in state.get("emails", [])):
                raise WorkspaceError(f"Message not found: {message_id}")
            state.setdefault("labels_applied", {})[message_id] = label
            _write_json_atomic(self.path, state)
        return {"message_id": message_id, "label": label, "applied": True}

    def create_draft(
        self,
        *,
        message_id: str,
        thread_id: str,
        to_email: str,
        subject: str,
        body: str,
    ) -> str:
        with _LOCK:
            state = _read_json(self.path)
            if not any(str(m.get("id")) == message_id for m in state.get("emails", [])):
                raise WorkspaceError(f"Message not found: {message_id}")
            counter = int(state.setdefault("counters", {}).get("draft", 0)) + 1
            state["counters"]["draft"] = counter
            draft_id = f"demo-draft-{counter:04d}-{uuid.uuid4().hex[:6]}"
            state.setdefault("drafts", {})[draft_id] = {
                "draft_id": draft_id,
                "message_id": message_id,
                "thread_id": thread_id,
                "to": to_email,
                "subject": subject,
                "body": body,
                "created_at": _utc_now_iso(),
            }
            _write_json_atomic(self.path, state)
        return draft_id

    def update_draft(
        self,
        *,
        draft_id: str,
        message_id: str,
        thread_id: str,
        to_email: str,
        subject: str,
        body: str,
    ) -> dict[str, Any]:
        with _LOCK:
            state = _read_json(self.path)
            draft = state.setdefault("drafts", {}).get(draft_id)
            if draft is None:
                raise WorkspaceError(f"Draft not found: {draft_id}")
            draft.update(
                {
                    "message_id": message_id,
                    "thread_id": thread_id,
                    "to": to_email,
                    "subject": subject,
                    "body": body,
                    "updated_at": _utc_now_iso(),
                }
            )
            _write_json_atomic(self.path, state)
        return {"draft_id": draft_id, "updated": True}

    def send_draft(
        self,
        *,
        draft_id: str,
        message_id: str,
        thread_id: str,
        to_email: str,
        subject: str,
        body: str,
    ) -> dict[str, str]:
        with _LOCK:
            state = _read_json(self.path)
            if draft_id not in state.setdefault("drafts", {}):
                raise WorkspaceError(f"Draft not found: {draft_id}")
            # Sync any dashboard edits before recording the send.
            state["drafts"][draft_id].update(
                {
                    "to": to_email,
                    "subject": subject,
                    "body": body,
                    "updated_at": _utc_now_iso(),
                }
            )
            counter = int(state.setdefault("counters", {}).get("sent", 0)) + 1
            state["counters"]["sent"] = counter
            sent_id = f"demo-sent-{counter:04d}"
            state.setdefault("outbox", []).append(
                {
                    "id": sent_id,
                    "kind": "email",
                    "draft_id": draft_id,
                    "in_reply_to": message_id,
                    "thread_id": thread_id,
                    "to": to_email,
                    "from": state.get("owner_email", ""),
                    "subject": subject,
                    "body": body,
                    "sent_at": _utc_now_iso(),
                }
            )
            _write_json_atomic(self.path, state)
        return {"id": sent_id, "threadId": thread_id}

    def send_digest(self, *, subject: str, html: str, text: str) -> dict[str, str]:
        with _LOCK:
            state = _read_json(self.path)
            counter = int(state.setdefault("counters", {}).get("sent", 0)) + 1
            state["counters"]["sent"] = counter
            sent_id = f"demo-digest-{counter:04d}"
            state.setdefault("outbox", []).append(
                {
                    "id": sent_id,
                    "kind": "digest",
                    "to": state.get("owner_email", ""),
                    "from": state.get("owner_email", ""),
                    "subject": subject,
                    "html": html,
                    "text": text,
                    "sent_at": _utc_now_iso(),
                }
            )
            _write_json_atomic(self.path, state)
        return {"id": sent_id, "threadId": sent_id}

    def delete_draft(self, draft_id: str) -> dict[str, Any]:
        with _LOCK:
            state = _read_json(self.path)
            removed = state.setdefault("drafts", {}).pop(draft_id, None) is not None
            _write_json_atomic(self.path, state)
        return {"draft_id": draft_id, "deleted": removed}


class DemoCalendarBackend:
    """JSON-backed implementation of the Calendar MCP tool contract."""

    def __init__(self, data_dir: Path):
        self.path = _workspace_path(data_dir)

    def list_events(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        try:
            start = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
            end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        except ValueError as exc:
            raise WorkspaceError(f"Invalid calendar window: {exc}") from exc
        with _LOCK:
            state = _read_json(self.path)
        events: list[dict[str, Any]] = []
        for event in state.get("events", []):
            try:
                ev_start = datetime.fromisoformat(str(event.get("start", "")).replace("Z", "+00:00"))
                ev_end = datetime.fromisoformat(str(event.get("end", "")).replace("Z", "+00:00"))
            except ValueError:
                continue
            if ev_start.tzinfo is None or ev_end.tzinfo is None:
                continue
            if ev_start < end and start < ev_end:
                events.append(event)
        events.sort(key=lambda e: str(e.get("start", "")))
        return events


class DemoWorkspaceGateway(WorkspaceGateway):
    """In-process gateway over the demo JSON workspace."""

    mode_label = "Demo workspace"
    transport_label = "REST (in-process demo)"

    def __init__(
        self,
        data_dir: Path,
        *,
        owner_name: str = "Soujanya",
        owner_email: str = "soujanya@example.com",
        tz_name: str = "Asia/Kolkata",
    ):
        self.data_dir = Path(data_dir)
        self.owner_name = owner_name
        self.owner_email = owner_email
        self.tz_name = tz_name
        self.gmail = DemoGmailBackend(self.data_dir)
        self.calendar = DemoCalendarBackend(self.data_dir)

    async def start(self) -> None:
        seed_demo_workspace(
            self.data_dir,
            owner_name=self.owner_name,
            owner_email=self.owner_email,
            tz_name=self.tz_name,
        )

    async def fetch_emails(self, limit: int = 50) -> list[EmailMessage]:
        raw = self.gmail.list_messages(limit)
        return [EmailMessage.model_validate(item) for item in raw]

    async def apply_label(self, message_id: str, label: str) -> None:
        self.gmail.apply_label(message_id, label)

    async def create_draft(self, *, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> str:
        return self.gmail.create_draft(
            message_id=message_id,
            thread_id=thread_id,
            to_email=to_email,
            subject=subject,
            body=body,
        )

    async def update_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> None:
        self.gmail.update_draft(
            draft_id=draft_id,
            message_id=message_id,
            thread_id=thread_id,
            to_email=to_email,
            subject=subject,
            body=body,
        )

    async def send_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> str:
        result = self.gmail.send_draft(
            draft_id=draft_id,
            message_id=message_id,
            thread_id=thread_id,
            to_email=to_email,
            subject=subject,
            body=body,
        )
        return str(result["id"])

    async def delete_draft(self, draft_id: str) -> None:
        self.gmail.delete_draft(draft_id)

    async def send_digest(self, *, subject: str, html: str, text: str) -> str:
        result = self.gmail.send_digest(subject=subject, html=html, text=text)
        return str(result["id"])

    async def list_events(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        return self.calendar.list_events(start_iso, end_iso)

    async def profile(self) -> dict[str, str]:
        return self.gmail.get_profile()
