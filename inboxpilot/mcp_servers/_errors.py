"""Translate expected backend errors into MCP tool errors.

`ToolError` is the one exception the MCP server forwards to clients verbatim;
unexpected exceptions are redacted to a generic "Error executing tool" message.
Our bundled backends raise `WorkspaceError` for anticipated problems (unknown
label, bad calendar window, missing message), so those should reach the agent.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError

from ..gateway.base import WorkspaceError


@contextmanager
def tool_errors() -> Iterator[None]:
    try:
        yield
    except WorkspaceError as exc:
        raise ToolError(str(exc)) from exc
