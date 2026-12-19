"""Workspace gateway interface shared by MCP, REST and demo transports."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import EmailMessage


class WorkspaceError(RuntimeError):
    """A Gmail / Calendar / MCP operation failed."""


class WorkspaceGateway(ABC):
    mode_label: str = "Workspace"
    transport_label: str = ""

    async def start(self) -> None:  # pragma: no cover - default no-op
        return None

    async def close(self) -> None:  # pragma: no cover - default no-op
        return None

    @abstractmethod
    async def fetch_emails(self, limit: int = 50) -> list[EmailMessage]:
        """Fetch the most recent `limit` inbox messages, newest first."""

    @abstractmethod
    async def apply_label(self, message_id: str, label: str) -> None:
        """Apply one InboxPilot label to a message."""

    @abstractmethod
    async def create_draft(
        self,
        *,
        message_id: str,
        thread_id: str,
        to_email: str,
        subject: str,
        body: str,
    ) -> str:
        """Create a provider-side reply draft and return its id."""

    @abstractmethod
    async def update_draft(
        self,
        *,
        draft_id: str,
        message_id: str,
        thread_id: str,
        to_email: str,
        subject: str,
        body: str,
    ) -> None:
        """Replace a provider-side draft's contents."""

    @abstractmethod
    async def send_draft(
        self,
        *,
        draft_id: str,
        message_id: str,
        thread_id: str,
        to_email: str,
        subject: str,
        body: str,
    ) -> str:
        """Send an approved draft and return the provider message id."""

    @abstractmethod
    async def delete_draft(self, draft_id: str) -> None:
        """Best-effort removal of a rejected provider-side draft."""

    @abstractmethod
    async def send_digest(self, *, subject: str, html: str, text: str) -> str:
        """Send the digest to the workspace owner and return a message id."""

    @abstractmethod
    async def list_events(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        """List calendar events overlapping the [start, end) window."""

    @abstractmethod
    async def profile(self) -> dict[str, str]:
        """Return the connected account's email and display name."""
