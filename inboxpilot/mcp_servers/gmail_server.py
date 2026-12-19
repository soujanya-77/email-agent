"""InboxPilot Gmail MCP server.

Run directly:  python -m inboxpilot.mcp_servers.gmail_server
Transport:     stdio (spawned by the InboxPilot MCP gateway)

Tools
-----
get_profile() -> {email, name}
list_messages(limit=50) -> [EmailMessage dict, ...]
apply_label(message_id, label) -> {message_id, label, applied}
create_draft(message_id, thread_id, to_email, subject, body) -> {draft_id, thread_id}
update_draft(draft_id, message_id, thread_id, to_email, subject, body) -> {draft_id, updated}
send_draft(draft_id, message_id, thread_id, to_email, subject, body) -> {id, threadId}
delete_draft(draft_id) -> {draft_id, deleted}
send_digest(subject, html, text) -> {id, threadId}
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any

from mcp.server.mcpserver import MCPServer

from ..config import Settings
from ..gateway.demo import DemoGmailBackend, seed_demo_workspace
from ..gateway.google import GmailRestBackend
from ._errors import tool_errors

mcp = MCPServer(
    "InboxPilot Gmail",
    instructions=(
        "Gmail tools for InboxPilot. list_messages returns the most recent inbox messages. "
        "apply_label adds one InboxPilot/* label. Drafts are never sent unless send_draft is called. "
        "send_digest sends email to the authenticated account itself."
    ),
)


@lru_cache(maxsize=1)
def _settings() -> Settings:
    return Settings.from_env()


@lru_cache(maxsize=1)
def _backend() -> Any:
    settings = _settings()
    settings.ensure_dirs()
    if settings.workspace_mode == "google":
        return GmailRestBackend(settings)
    seed_demo_workspace(
        settings.data_dir,
        owner_name=settings.owner_name,
        owner_email=settings.owner_email,
        tz_name=settings.timezone,
    )
    return DemoGmailBackend(settings.data_dir)


@mcp.tool()
async def get_profile() -> dict[str, str]:
    """Return the connected mailbox's email address and display name."""
    with tool_errors():
        return await asyncio.to_thread(_backend().get_profile)


@mcp.tool()
async def list_messages(limit: int = 50) -> list[dict[str, Any]]:
    """List the most recent inbox messages, newest first (default 50)."""
    with tool_errors():
        return await asyncio.to_thread(_backend().list_messages, limit)


@mcp.tool()
async def apply_label(message_id: str, label: str) -> dict[str, Any]:
    """Apply one InboxPilot label to a message."""
    with tool_errors():
        return await asyncio.to_thread(_backend().apply_label, message_id, label)


@mcp.tool()
async def create_draft(
    message_id: str,
    thread_id: str,
    to_email: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    """Create a reply draft threaded to the original message. Does not send it."""
    with tool_errors():
        draft_id = await asyncio.to_thread(
            _backend().create_draft,
            message_id=message_id,
            thread_id=thread_id,
            to_email=to_email,
            subject=subject,
            body=body,
        )
    return {"draft_id": draft_id, "thread_id": thread_id}


@mcp.tool()
async def update_draft(
    draft_id: str,
    message_id: str,
    thread_id: str,
    to_email: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    """Replace a provider-side draft's recipient, subject and body."""
    with tool_errors():
        return await asyncio.to_thread(
            _backend().update_draft,
            draft_id=draft_id,
            message_id=message_id,
            thread_id=thread_id,
            to_email=to_email,
            subject=subject,
            body=body,
        )


@mcp.tool()
async def send_draft(
    draft_id: str,
    message_id: str,
    thread_id: str,
    to_email: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    """Send an approved draft, syncing any edits first. Call only after explicit approval."""
    with tool_errors():
        return await asyncio.to_thread(
            _backend().send_draft,
            draft_id=draft_id,
            message_id=message_id,
            thread_id=thread_id,
            to_email=to_email,
            subject=subject,
            body=body,
        )


@mcp.tool()
async def delete_draft(draft_id: str) -> dict[str, Any]:
    """Delete a rejected draft from the mailbox."""
    with tool_errors():
        return await asyncio.to_thread(_backend().delete_draft, draft_id)


@mcp.tool()
async def send_digest(subject: str, html: str, text: str) -> dict[str, Any]:
    """Send the morning digest to the authenticated account's own email address."""
    with tool_errors():
        return await asyncio.to_thread(_backend().send_digest, subject=subject, html=html, text=text)


if __name__ == "__main__":
    mcp.run()
