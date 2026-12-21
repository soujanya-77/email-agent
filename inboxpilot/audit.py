"""Append-only JSONL audit trail for triage and approval decisions.

Each line records the decision input hash, label, confidence, action taken and
outcome. The file is only ever opened in append mode so prior entries cannot
be rewritten by the application.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import DraftRecord, EmailMessage

logger = logging.getLogger("inboxpilot.audit")


def email_input_hash(email: EmailMessage) -> str:
    """Stable SHA-256 hash of the triage input (sender, subject, body)."""
    material = "\n".join(
        [
            "email-v1",
            (email.sender_email or "").strip().lower(),
            (email.subject or "").strip(),
            (email.body or "").strip(),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def draft_input_hash(draft: DraftRecord) -> str:
    """Stable SHA-256 hash of the draft content a human approves/rejects."""
    material = "\n".join(
        [
            "draft-v1",
            draft.email_id or "",
            (draft.to_email or "").strip().lower(),
            (draft.subject or "").strip(),
            (draft.body or "").strip(),
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _timestamp(value: datetime | None) -> str:
    when = value or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).isoformat()


class DecisionAudit:
    """Append decision entries to a JSONL file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(
        self,
        *,
        action: str,
        input_hash: str,
        label: str,
        confidence: float,
        outcome: str,
        email_id: str | None = None,
        draft_id: str | None = None,
        reason: str = "",
        actor: str = "agent",
        details: dict[str, Any] | None = None,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "timestamp": _timestamp(at),
            "input_hash": str(input_hash),
            "label": str(label),
            "confidence": round(max(0.0, min(1.0, float(confidence))), 4),
            "action": str(action),
            "outcome": str(outcome),
            "actor": str(actor),
            "email_id": email_id,
            "draft_id": draft_id,
            "reason": str(reason or "")[:300],
        }
        if details:
            entry["details"] = details
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
        logger.info("decision %s %s hash=%s", action, outcome, input_hash[:12])
        return entry

    def entries(self) -> list[dict[str, Any]]:
        """Read back recorded entries (used by tests and audit tooling)."""
        if not self.path.exists():
            return []
        result: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    result.append(parsed)
        return result
