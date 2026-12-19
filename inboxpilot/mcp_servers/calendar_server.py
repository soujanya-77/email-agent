"""InboxPilot Google Calendar MCP server.

Run directly:  python -m inboxpilot.mcp_servers.calendar_server
Transport:     stdio (spawned by the InboxPilot MCP gateway)

Tools
-----
list_events(start_iso, end_iso) -> [CalendarEvent dict, ...]
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
from typing import Any

from mcp.server.mcpserver import MCPServer

from ..config import Settings
from ..gateway.demo import DemoCalendarBackend, seed_demo_workspace
from ..gateway.google import CalendarRestBackend
from ._errors import tool_errors

mcp = MCPServer(
    "InboxPilot Google Calendar",
    instructions=(
        "Read-only Google Calendar access for InboxPilot. list_events returns events overlapping "
        "the requested ISO-8601 window. Use it to check availability before drafting meeting replies."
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
        return CalendarRestBackend(settings)
    seed_demo_workspace(
        settings.data_dir,
        owner_name=settings.owner_name,
        owner_email=settings.owner_email,
        tz_name=settings.timezone,
    )
    return DemoCalendarBackend(settings.data_dir)


@mcp.tool()
async def list_events(start_iso: str, end_iso: str) -> list[dict[str, Any]]:
    """List calendar events overlapping [start_iso, end_iso), ordered by start time."""
    with tool_errors():
        return await asyncio.to_thread(_backend().list_events, start_iso, end_iso)


if __name__ == "__main__":
    mcp.run()
