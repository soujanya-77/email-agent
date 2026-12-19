"""MCP client gateway: the agent fetches mail and checks availability via MCP.

By default InboxPilot launches its own two stdio MCP servers:
  * `python -m inboxpilot.mcp_servers.gmail_server`
  * `python -m inboxpilot.mcp_servers.calendar_server`

A `config/mcp_servers.json` file can override the command/args/env for either
server (for example to use a different Gmail MCP implementation that follows
the same tool contract). Tool names can be remapped with `tools`.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ..config import BASE_DIR, Settings
from ..models import EmailMessage
from .base import WorkspaceError, WorkspaceGateway

REQUIRED_GMAIL_TOOLS = (
    "get_profile",
    "list_messages",
    "apply_label",
    "create_draft",
    "update_draft",
    "send_draft",
    "delete_draft",
    "send_digest",
)
REQUIRED_CALENDAR_TOOLS = ("list_events",)


@dataclass(slots=True)
class MCPServerSpec:
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = str(BASE_DIR)
    tools: dict[str, str] = field(default_factory=dict)


def _runtime_env(settings: Settings) -> dict[str, str]:
    env = dict(os.environ)
    settings.ensure_dirs()
    env.update(
        {
            "INBOXPILOT_DATA_DIR": str(settings.data_dir.resolve()),
            "WORKSPACE_MODE": settings.workspace_mode,
            "OWNER_NAME": settings.owner_name,
            "OWNER_EMAIL": settings.owner_email,
            "TIMEZONE": settings.timezone,
            "GOOGLE_CREDENTIALS_FILE": str(settings.google_credentials_file.resolve()),
            "GOOGLE_TOKEN_FILE": str(settings.google_token_file.resolve()),
            "GOOGLE_CALENDAR_ID": settings.google_calendar_id,
            "GMAIL_LABEL_PREFIX": settings.gmail_label_prefix,
            "GMAIL_FETCH_LIMIT": str(settings.gmail_fetch_limit),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8": "1",
        }
    )
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(BASE_DIR) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    return env


def load_server_specs(settings: Settings) -> dict[str, MCPServerSpec]:
    """Build server launch specs, merging an optional config/mcp_servers.json."""
    base_env = _runtime_env(settings)
    specs: dict[str, MCPServerSpec] = {
        "gmail": MCPServerSpec(
            name="gmail",
            command=sys.executable,
            args=["-m", "inboxpilot.mcp_servers.gmail_server"],
            env=base_env,
        ),
        "calendar": MCPServerSpec(
            name="calendar",
            command=sys.executable,
            args=["-m", "inboxpilot.mcp_servers.calendar_server"],
            env=base_env,
        ),
    }
    config_path = Path(settings.mcp_config_path)
    if config_path.exists():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise WorkspaceError(f"Could not read MCP config at {config_path}: {exc}") from exc
        for name in ("gmail", "calendar"):
            override = raw.get(name)
            if not override:
                continue
            if not isinstance(override, dict):
                raise WorkspaceError(f"MCP config entry '{name}' must be an object.")
            if override.get("command"):
                specs[name].command = str(override["command"])
                specs[name].args = [str(a) for a in override.get("args", [])]
                specs[name].cwd = str(override.get("cwd") or BASE_DIR)
                # A custom command needs an explicit environment, not our -m layout.
                merged = dict(override.get("env") or {})
                merged.setdefault("INBOXPILOT_DATA_DIR", base_env["INBOXPILOT_DATA_DIR"])
                merged.setdefault("WORKSPACE_MODE", base_env["WORKSPACE_MODE"])
                merged.setdefault("OWNER_NAME", base_env["OWNER_NAME"])
                merged.setdefault("OWNER_EMAIL", base_env["OWNER_EMAIL"])
                merged.setdefault("TIMEZONE", base_env["TIMEZONE"])
                merged.setdefault("PYTHONIOENCODING", "utf-8")
                specs[name].env = {str(k): str(v) for k, v in merged.items()}
            else:
                env = dict(base_env)
                env.update({str(k): str(v) for k, v in (override.get("env") or {}).items()})
                specs[name].env = env
            if override.get("tools"):
                specs[name].tools = {str(k): str(v) for k, v in override["tools"].items()}
    return specs


def _flatten_error(exc: BaseException) -> str:
    """Turn anyio ExceptionGroups into a readable one-line message."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {exc}"


def _content_text(result: Any) -> str:
    chunks: list[str] = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text is not None:
            chunks.append(str(text))
    return "\n".join(chunks).strip()


def _unwrap_tool_result(result: Any) -> Any:
    if getattr(result, "is_error", False):
        message = _content_text(result) or "tool returned an error"
        raise WorkspaceError(message)
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        if isinstance(structured, dict) and set(structured.keys()) == {"result"}:
            return structured["result"]
        return structured
    text = _content_text(result)
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


class _MCPConnection:
    """One long-lived stdio MCP session with its own log file."""

    def __init__(self, spec: MCPServerSpec, log_path: Path):
        self.spec = spec
        self.log_path = log_path
        self._stack: AsyncExitStack | None = None
        self._log_file: Any = None
        self.session: ClientSession | None = None
        self.tool_names: list[str] = []

    async def __aenter__(self) -> "_MCPConnection":
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_file = open(self.log_path, "a", encoding="utf-8", buffering=1)
        self._stack = AsyncExitStack()
        try:
            params = StdioServerParameters(
                command=self.spec.command,
                args=list(self.spec.args),
                env=dict(self.spec.env),
                cwd=self.spec.cwd,
                encoding="utf-8",
                encoding_error_handler="replace",
            )
            read_stream, write_stream = await self._stack.enter_async_context(
                stdio_client(params, errlog=self._log_file)
            )
            self.session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
            await self.session.initialize()
            listed = await self.session.list_tools()
            self.tool_names = [tool.name for tool in listed.tools]
        except BaseException as exc:
            await self._cleanup()
            raise WorkspaceError(
                f"Could not start the {self.spec.name} MCP server ({_flatten_error(exc)}). "
                f"Check {self.log_path}."
            ) from exc
        return self

    async def _cleanup(self) -> None:
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except BaseException:
                pass
            self._stack = None
        if self._log_file is not None:
            try:
                self._log_file.close()
            except Exception:
                pass
            self._log_file = None

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self._cleanup()

    def resolve_tool(self, logical_name: str) -> str:
        mapped = self.spec.tools.get(logical_name, logical_name)
        if mapped not in self.tool_names:
            raise WorkspaceError(
                f"{self.spec.name} MCP server does not expose tool '{mapped}'. "
                f"Available tools: {', '.join(self.tool_names) or 'none'}."
            )
        return mapped

    async def call(self, logical_name: str, arguments: dict[str, Any]) -> Any:
        if self.session is None:
            raise WorkspaceError(f"{self.spec.name} MCP session is not connected.")
        tool = self.resolve_tool(logical_name)
        try:
            result = await self.session.call_tool(tool, arguments)
        except WorkspaceError:
            raise
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, GeneratorExit):
                raise
            raise WorkspaceError(f"{self.spec.name}.{tool} failed: {_flatten_error(exc)}") from exc
        try:
            return _unwrap_tool_result(result)
        except WorkspaceError as exc:
            raise WorkspaceError(f"{self.spec.name}.{tool} failed: {exc}") from exc


class McpWorkspaceGateway(WorkspaceGateway):
    """WorkspaceGateway that talks to Gmail and Calendar MCP servers over stdio."""

    transport_label = "MCP (Gmail + Calendar stdio servers)"

    def __init__(self, settings: Settings):
        self.settings = settings
        self.mode_label = "Demo workspace" if settings.workspace_mode == "demo" else "Google account"
        self.specs = load_server_specs(settings)
        self.log_path = settings.data_dir / "logs" / "mcp.log"
        self._gmail: _MCPConnection | None = None
        self._calendar: _MCPConnection | None = None
        self._gmail_lock = asyncio.Lock()
        self._calendar_lock = asyncio.Lock()
        self._profile: dict[str, str] | None = None

    async def start(self) -> None:
        self.settings.ensure_dirs()
        self._gmail = _MCPConnection(self.specs["gmail"], self.log_path)
        self._calendar = _MCPConnection(self.specs["calendar"], self.log_path)
        try:
            await self._gmail.__aenter__()
            await self._calendar.__aenter__()
            self._validate_tools()
            self._profile = await self._gmail_call("get_profile", {})
        except BaseException:
            await self.close()
            raise

    def _validate_tools(self) -> None:
        assert self._gmail is not None and self._calendar is not None
        missing: list[str] = []
        for logical in REQUIRED_GMAIL_TOOLS:
            if self._gmail.spec.tools.get(logical, logical) not in self._gmail.tool_names:
                missing.append(f"gmail.{self._gmail.spec.tools.get(logical, logical)}")
        for logical in REQUIRED_CALENDAR_TOOLS:
            if self._calendar.spec.tools.get(logical, logical) not in self._calendar.tool_names:
                missing.append(f"calendar.{self._calendar.spec.tools.get(logical, logical)}")
        if missing:
            raise WorkspaceError(
                "MCP servers are missing required tools: " + ", ".join(missing)
            )

    async def close(self) -> None:
        for conn in (self._calendar, self._gmail):
            if conn is not None:
                await conn.__aexit__(None, None, None)
        self._calendar = None
        self._gmail = None

    async def _gmail_call(self, logical_name: str, arguments: dict[str, Any]) -> Any:
        if self._gmail is None:
            raise WorkspaceError("Gmail MCP server is not connected.")
        async with self._gmail_lock:
            return await self._gmail.call(logical_name, arguments)

    async def _calendar_call(self, logical_name: str, arguments: dict[str, Any]) -> Any:
        if self._calendar is None:
            raise WorkspaceError("Calendar MCP server is not connected.")
        async with self._calendar_lock:
            return await self._calendar.call(logical_name, arguments)

    async def fetch_emails(self, limit: int = 50) -> list[EmailMessage]:
        raw = await self._gmail_call("list_messages", {"limit": limit})
        if not isinstance(raw, list):
            raise WorkspaceError("Gmail MCP list_messages returned an unexpected payload.")
        emails = [EmailMessage.model_validate(item) for item in raw]
        emails.sort(key=lambda e: e.received_at, reverse=True)
        return emails[:limit]

    async def apply_label(self, message_id: str, label: str) -> None:
        await self._gmail_call("apply_label", {"message_id": message_id, "label": label})

    async def create_draft(self, *, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> str:
        result = await self._gmail_call(
            "create_draft",
            {
                "message_id": message_id,
                "thread_id": thread_id,
                "to_email": to_email,
                "subject": subject,
                "body": body,
            },
        )
        if isinstance(result, dict) and result.get("draft_id"):
            return str(result["draft_id"])
        if isinstance(result, str) and result:
            return result
        raise WorkspaceError("Gmail MCP create_draft did not return a draft id.")

    async def update_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> None:
        await self._gmail_call(
            "update_draft",
            {
                "draft_id": draft_id,
                "message_id": message_id,
                "thread_id": thread_id,
                "to_email": to_email,
                "subject": subject,
                "body": body,
            },
        )

    async def send_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> str:
        result = await self._gmail_call(
            "send_draft",
            {
                "draft_id": draft_id,
                "message_id": message_id,
                "thread_id": thread_id,
                "to_email": to_email,
                "subject": subject,
                "body": body,
            },
        )
        if isinstance(result, dict) and result.get("id"):
            return str(result["id"])
        raise WorkspaceError("Gmail MCP send_draft did not return a message id.")

    async def delete_draft(self, draft_id: str) -> None:
        await self._gmail_call("delete_draft", {"draft_id": draft_id})

    async def send_digest(self, *, subject: str, html: str, text: str) -> str:
        result = await self._gmail_call("send_digest", {"subject": subject, "html": html, "text": text})
        if isinstance(result, dict) and result.get("id"):
            return str(result["id"])
        raise WorkspaceError("Gmail MCP send_digest did not return a message id.")

    async def list_events(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        raw = await self._calendar_call("list_events", {"start_iso": start_iso, "end_iso": end_iso})
        if not isinstance(raw, list):
            raise WorkspaceError("Calendar MCP list_events returned an unexpected payload.")
        return raw

    async def profile(self) -> dict[str, str]:
        if self._profile is None:
            self._profile = await self._gmail_call("get_profile", {})
        return dict(self._profile)

    def describe_connections(self) -> dict[str, Any]:
        return {
            "gmail": {
                "label": "Gmail MCP",
                "command": self.specs["gmail"].command,
                "tools": list(self._gmail.tool_names) if self._gmail else [],
                "connected": self._gmail is not None,
            },
            "calendar": {
                "label": "Google Calendar MCP",
                "command": self.specs["calendar"].command,
                "tools": list(self._calendar.tool_names) if self._calendar else [],
                "connected": self._calendar is not None,
            },
        }


async def probe_mcp_servers(settings: Settings) -> dict[str, Any]:
    """Connect briefly to both MCP servers and describe their tools."""
    specs = load_server_specs(settings)
    log_path = settings.data_dir / "logs" / "mcp.log"
    report: dict[str, Any] = {}
    for name, spec in specs.items():
        conn = _MCPConnection(spec, log_path)
        async with conn:
            listed = await conn.session.list_tools() if conn.session else None
            tools = []
            for tool in (listed.tools if listed else []):
                tools.append(
                    {
                        "name": tool.name,
                        "description": tool.description or "",
                        "input_schema": getattr(tool, "input_schema", None),
                    }
                )
            report[name] = {
                "transport": "stdio",
                "command": spec.command,
                "args": spec.args,
                "cwd": spec.cwd,
                "tools": tools,
            }
    return report
