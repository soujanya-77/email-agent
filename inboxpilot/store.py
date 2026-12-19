"""SQLite persistence for emails, drafts, digests and the activity feed."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import DigestRecord, DraftRecord, EmailMessage

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    sender_email TEXT NOT NULL,
    recipient TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    snippet TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'demo',
    label TEXT,
    summary TEXT,
    confidence REAL,
    priority TEXT,
    needs_reply INTEGER NOT NULL DEFAULT 0,
    routine INTEGER NOT NULL DEFAULT 0,
    needs_human INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    calendar_note TEXT,
    draft_id TEXT,
    processed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_emails_received ON emails(received_at DESC);
CREATE INDEX IF NOT EXISTS idx_emails_label ON emails(label);

CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    email_id TEXT NOT NULL,
    provider_draft_id TEXT,
    to_name TEXT NOT NULL DEFAULT '',
    to_email TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    calendar_note TEXT,
    edited_by_user INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    sent_at TEXT,
    provider_message_id TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_drafts_status ON drafts(status);
CREATE INDEX IF NOT EXISTS idx_drafts_email ON drafts(email_id);

CREATE TABLE IF NOT EXISTS digests (
    id TEXT PRIMARY KEY,
    for_date TEXT NOT NULL,
    subject TEXT NOT NULL,
    html TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'preview',
    provider_message_id TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    error TEXT,
    email_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_digests_date ON digests(for_date);

CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    message TEXT NOT NULL,
    ref_id TEXT,
    created_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class Store:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection that is committed/rolled back and closed on exit.

        `sqlite3.Connection`'s own context manager only commits/rolls back; it
        does not close the handle, which would leak connections and keep the
        database file locked on Windows.
        """
        conn = sqlite3.connect(self.db_path, timeout=15)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            conn.commit()

    def clear_all(self) -> None:
        with self._connect() as conn:
            for table in ("emails", "drafts", "digests", "activity"):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'activity'")
            conn.commit()

    # ------------------------------------------------------------------ emails
    def upsert_email(self, email: EmailMessage) -> None:
        row = email.model_dump()
        row["received_at"] = _iso(email.received_at)
        row["processed_at"] = _iso(email.processed_at)
        for key in ("needs_reply", "routine", "needs_human"):
            row[key] = int(bool(row[key]))
        columns = [
            "id",
            "thread_id",
            "sender_name",
            "sender_email",
            "recipient",
            "subject",
            "body",
            "snippet",
            "received_at",
            "source",
            "label",
            "summary",
            "confidence",
            "priority",
            "needs_reply",
            "routine",
            "needs_human",
            "reason",
            "calendar_note",
            "draft_id",
            "processed_at",
        ]
        placeholders = ", ".join("?" for _ in columns)
        updates = ", ".join(f"{col}=excluded.{col}" for col in columns if col != "id")
        sql = (
            f"INSERT INTO emails ({', '.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT(id) DO UPDATE SET {updates}"
        )
        with self._connect() as conn:
            conn.execute(sql, [row.get(col) for col in columns])
            conn.commit()

    @staticmethod
    def _row_to_email(row: sqlite3.Row) -> EmailMessage:
        data = dict(row)
        data["received_at"] = _dt(data.get("received_at")) or datetime.now(timezone.utc)
        data["processed_at"] = _dt(data.get("processed_at"))
        data["needs_reply"] = bool(data.get("needs_reply"))
        data["routine"] = bool(data.get("routine"))
        data["needs_human"] = bool(data.get("needs_human"))
        return EmailMessage.model_validate(data)

    def get_email(self, email_id: str) -> EmailMessage | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT e.*, d.status AS draft_status FROM emails e "
                "LEFT JOIN drafts d ON d.id = e.draft_id WHERE e.id = ?",
                (email_id,),
            ).fetchone()
        return self._row_to_email(row) if row else None

    def list_emails(
        self,
        *,
        limit: int = 50,
        label: str | None = None,
        needs_human: bool | None = None,
        search: str | None = None,
    ) -> list[EmailMessage]:
        clauses: list[str] = []
        params: list[Any] = []
        if label:
            clauses.append("e.label = ?")
            params.append(label)
        if needs_human is not None:
            clauses.append("e.needs_human = ?")
            params.append(int(needs_human))
        if search:
            like = f"%{search.strip()}%"
            clauses.append(
                "(e.subject LIKE ? OR e.sender_name LIKE ? OR e.sender_email LIKE ? "
                "OR COALESCE(e.summary, '') LIKE ? OR COALESCE(e.body, '') LIKE ?)"
            )
            params.extend([like] * 5)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(limit, 500)))
        sql = (
            "SELECT e.*, d.status AS draft_status FROM emails e "
            "LEFT JOIN drafts d ON d.id = e.draft_id "
            f"{where} ORDER BY e.received_at DESC LIMIT ?"
        )
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_email(row) for row in rows]

    def email_count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0])

    def label_counts(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT label, COUNT(*) AS n FROM emails WHERE label IS NOT NULL GROUP BY label ORDER BY n DESC"
            ).fetchall()
        return {str(row["label"]): int(row["n"]) for row in rows}

    # ------------------------------------------------------------------ drafts
    @staticmethod
    def _row_to_draft(row: sqlite3.Row) -> DraftRecord:
        data = dict(row)
        for key in ("created_at", "updated_at", "sent_at", "email_received_at"):
            data[key] = _dt(data.get(key))
        data["edited_by_user"] = bool(data.get("edited_by_user"))
        if data.get("email_received_at") is None:
            data.pop("email_received_at", None)
        allowed = set(DraftRecord.model_fields)
        return DraftRecord.model_validate({k: v for k, v in data.items() if k in allowed})

    def create_draft(self, draft: DraftRecord) -> DraftRecord:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO drafts (id, email_id, provider_draft_id, to_name, to_email, subject, body,
                       status, calendar_note, edited_by_user, created_at, updated_at, sent_at,
                       provider_message_id, error)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    draft.id,
                    draft.email_id,
                    draft.provider_draft_id,
                    draft.to_name,
                    draft.to_email,
                    draft.subject,
                    draft.body,
                    draft.status,
                    draft.calendar_note,
                    int(draft.edited_by_user),
                    _iso(draft.created_at),
                    _iso(draft.updated_at),
                    _iso(draft.sent_at),
                    draft.provider_message_id,
                    draft.error,
                ),
            )
            conn.execute("UPDATE emails SET draft_id = ? WHERE id = ?", (draft.id, draft.email_id))
            conn.commit()
        return self.get_draft(draft.id) or draft

    _DRAFT_JOIN = (
        "SELECT d.*, e.subject AS email_subject, COALESCE(e.summary, '') AS email_summary, "
        "e.sender_name AS email_from, COALESCE(e.label, '') AS email_label, "
        "e.received_at AS email_received_at "
        "FROM drafts d LEFT JOIN emails e ON e.id = d.email_id "
    )

    def get_draft(self, draft_id: str) -> DraftRecord | None:
        with self._connect() as conn:
            row = conn.execute(self._DRAFT_JOIN + "WHERE d.id = ?", (draft_id,)).fetchone()
        return self._row_to_draft(row) if row else None

    def list_drafts(self, *, status: str | None = None, limit: int = 100) -> list[DraftRecord]:
        sql = self._DRAFT_JOIN
        params: list[Any] = []
        if status:
            sql += "WHERE d.status = ? "
            params.append(status)
        sql += (
            "ORDER BY CASE d.status WHEN 'pending' THEN 0 WHEN 'sent' THEN 1 ELSE 2 END, "
            "d.created_at DESC LIMIT ?"
        )
        params.append(max(1, min(limit, 500)))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_draft(row) for row in rows]

    def update_draft(self, draft_id: str, **fields: Any) -> DraftRecord | None:
        allowed = {
            "provider_draft_id",
            "subject",
            "body",
            "status",
            "edited_by_user",
            "updated_at",
            "sent_at",
            "provider_message_id",
            "error",
        }
        clean: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in {"updated_at", "sent_at"}:
                value = _iso(value) if isinstance(value, datetime) else value
            elif key == "edited_by_user":
                value = int(bool(value))
            clean[key] = value
        if not clean:
            return self.get_draft(draft_id)
        assignments = ", ".join(f"{key} = ?" for key in clean)
        params = list(clean.values()) + [draft_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE drafts SET {assignments} WHERE id = ?", params)
            conn.commit()
        return self.get_draft(draft_id)

    # ----------------------------------------------------------------- digests
    @staticmethod
    def _row_to_digest(row: sqlite3.Row) -> DigestRecord:
        data = dict(row)
        data["created_at"] = _dt(data.get("created_at")) or datetime.now(timezone.utc)
        data["sent_at"] = _dt(data.get("sent_at"))
        allowed = set(DigestRecord.model_fields)
        return DigestRecord.model_validate({k: v for k, v in data.items() if k in allowed})

    def save_digest(self, digest: DigestRecord) -> DigestRecord:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO digests (id, for_date, subject, html, text, status, provider_message_id,
                       created_at, sent_at, error, email_count)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                       subject=excluded.subject, html=excluded.html, text=excluded.text,
                       status=excluded.status, provider_message_id=excluded.provider_message_id,
                       sent_at=excluded.sent_at, error=excluded.error, email_count=excluded.email_count""",
                (
                    digest.id,
                    digest.for_date,
                    digest.subject,
                    digest.html,
                    digest.text,
                    digest.status,
                    digest.provider_message_id,
                    _iso(digest.created_at),
                    _iso(digest.sent_at),
                    digest.error,
                    digest.email_count,
                ),
            )
            conn.commit()
        return digest

    def get_digest(self, digest_id: str) -> DigestRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM digests WHERE id = ?", (digest_id,)).fetchone()
        return self._row_to_digest(row) if row else None

    def get_sent_digest_for_date(self, for_date: str) -> DigestRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM digests WHERE for_date = ? AND status = 'sent' ORDER BY sent_at DESC, created_at DESC, rowid DESC LIMIT 1",
                (for_date,),
            ).fetchone()
        return self._row_to_digest(row) if row else None

    def latest_sent_digest(self) -> DigestRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM digests WHERE status = 'sent' ORDER BY sent_at DESC, created_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        return self._row_to_digest(row) if row else None

    def latest_digest(self) -> DigestRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM digests ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
        return self._row_to_digest(row) if row else None

    # ---------------------------------------------------------------- activity
    def add_activity(self, kind: str, message: str, ref_id: str | None = None, at: datetime | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO activity (type, message, ref_id, created_at) VALUES (?, ?, ?, ?)",
                (kind, message, ref_id, _iso(at or datetime.now(timezone.utc))),
            )
            conn.commit()

    def list_activity(self, limit: int = 12) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, type, message, ref_id, created_at FROM activity ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["created_at"] = _iso(_dt(item["created_at"]))
            result.append(item)
        return result

    # ------------------------------------------------------------------- stats
    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            email_row = conn.execute(
                """SELECT COUNT(*) AS total,
                          COALESCE(SUM(needs_human), 0) AS needs_attention,
                          COALESCE(SUM(routine), 0) AS routine,
                          COALESCE(SUM(CASE WHEN label IS NOT NULL THEN 1 ELSE 0 END), 0) AS labeled
                   FROM emails"""
            ).fetchone()
            draft_rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM drafts GROUP BY status"
            ).fetchall()
        draft_counts = {str(row["status"]): int(row["n"]) for row in draft_rows}
        return {
            "total": int(email_row["total"]),
            "labeled": int(email_row["labeled"]),
            "needs_attention": int(email_row["needs_attention"]),
            "routine": int(email_row["routine"]),
            "pending_drafts": draft_counts.get("pending", 0),
            "sent_drafts": draft_counts.get("sent", 0),
            "rejected_drafts": draft_counts.get("rejected", 0),
        }
