"""Real MCP stdio integration: the gateway launches the bundled Gmail/Calendar servers."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from inboxpilot.gateway.base import WorkspaceError
from inboxpilot.gateway.mcp import (
    REQUIRED_CALENDAR_TOOLS,
    REQUIRED_GMAIL_TOOLS,
    McpWorkspaceGateway,
    RetryableMCPError,
    load_server_specs,
    probe_mcp_servers,
)

from conftest import SIM_NOW


async def test_mcp_gateway_round_trip_through_both_servers(settings, sim_now):
    mcp_settings = settings.with_overrides(workspace_transport="mcp")
    gateway = McpWorkspaceGateway(mcp_settings)
    await gateway.start()
    try:
        profile = await gateway.profile()
        assert profile["email"] == "soujanya@example.com"

        connections = gateway.describe_connections()
        assert connections["gmail"]["label"] == "Gmail MCP"
        assert connections["calendar"]["label"] == "Google Calendar MCP"
        assert connections["gmail"]["connected"] is True
        assert connections["calendar"]["connected"] is True
        assert set(connections["gmail"]["tools"]) == set(REQUIRED_GMAIL_TOOLS)
        assert set(connections["calendar"]["tools"]) == set(REQUIRED_CALENDAR_TOOLS)
        assert connections["calendar"]["tools"] == ["list_events"]

        emails = await gateway.fetch_emails(50)
        assert len(emails) == 50
        assert [e.received_at for e in emails] == sorted((e.received_at for e in emails), reverse=True)
        first = emails[0]
        assert first.id == "demo-d5-10"

        # Labels persist through the Gmail MCP tool.
        await gateway.apply_label(first.id, "FYI")
        saved = (await gateway.fetch_emails(50))[0]
        assert saved.label == "FYI"
        with pytest.raises(WorkspaceError, match="Unknown label"):
            await gateway.apply_label(first.id, "Not A Label")

        # Draft create -> update -> send.
        draft_id = await gateway.create_draft(
            message_id=first.id,
            thread_id=first.thread_id,
            to_email=first.sender_email,
            subject="Re: MCP integration test",
            body="First version of the body.",
        )
        assert draft_id.startswith("demo-draft-")
        await gateway.update_draft(
            draft_id=draft_id,
            message_id=first.id,
            thread_id=first.thread_id,
            to_email=first.sender_email,
            subject="Re: MCP integration test (edited)",
            body="Updated body sent through the MCP server.",
        )
        sent_id = await gateway.send_draft(
            draft_id=draft_id,
            message_id=first.id,
            thread_id=first.thread_id,
            to_email=first.sender_email,
            subject="Re: MCP integration test (edited)",
            body="Updated body sent through the MCP server.",
        )
        assert sent_id.startswith("demo-sent-")

        # Delete a second draft.
        other = emails[1]
        second_draft = await gateway.create_draft(
            message_id=other.id,
            thread_id=other.thread_id,
            to_email=other.sender_email,
            subject="Re: to be deleted",
            body="This draft will be discarded.",
        )
        await gateway.delete_draft(second_draft)

        # Digest delivery through the Gmail MCP tool.
        digest_id = await gateway.send_digest(
            subject="Morning Digest · MCP test",
            html="<html><body><p>Hello from MCP</p></body></html>",
            text="Hello from MCP",
        )
        assert digest_id.startswith("demo-digest-")

        # Calendar events via the Calendar MCP tool.
        start = sim_now - timedelta(hours=1)
        end = sim_now + timedelta(days=1)
        events = await gateway.list_events(start.isoformat(), end.isoformat())
        titles = [event["title"] for event in events]
        assert "Daily standup" in titles
        assert "InboxPilot project sync" in titles
        assert "Mentor check-in" in titles
        with pytest.raises(WorkspaceError, match="Invalid calendar window"):
            await gateway.list_events("not-a-date", end.isoformat())
    finally:
        await gateway.close()

    # After close, calls fail cleanly instead of hanging.
    with pytest.raises(WorkspaceError, match="not connected"):
        await gateway.fetch_emails(5)


async def test_probe_lists_tools_on_both_servers(settings):
    mcp_settings = settings.with_overrides(workspace_transport="mcp")
    report = await probe_mcp_servers(mcp_settings)
    assert set(report) == {"gmail", "calendar"}
    gmail_tools = {tool["name"] for tool in report["gmail"]["tools"]}
    calendar_tools = {tool["name"] for tool in report["calendar"]["tools"]}
    assert set(REQUIRED_GMAIL_TOOLS) <= gmail_tools
    assert set(REQUIRED_CALENDAR_TOOLS) <= calendar_tools
    assert report["gmail"]["transport"] == "stdio"
    for tool in report["gmail"]["tools"]:
        assert tool["description"]
        assert "input_schema" in tool


async def test_mcp_gateway_retries_transient_reads_only(settings):
    fast = settings.with_overrides(
        workspace_transport="mcp",
        api_retry_attempts=3,
        api_retry_base_delay=0.0,
        api_retry_max_delay=0.0,
        api_retry_jitter=0.0,
    )
    gateway = McpWorkspaceGateway(fast)

    class _FakeConnection:
        def __init__(self):
            self.spec = SimpleNamespace(name="gmail")
            self.calls: list[str] = []

        async def call(self, logical_name, arguments):
            self.calls.append(logical_name)
            attempt = self.calls.count(logical_name)
            if logical_name == "list_messages":
                if attempt == 1:
                    raise RetryableMCPError("gmail.list_messages failed: HTTP 503 unavailable")
                return {"ok": True}
            if logical_name == "apply_label":
                raise WorkspaceError("gmail.apply_label failed: Unknown label: Nope")
            if logical_name == "send_draft":
                raise RetryableMCPError("gmail.send_draft failed: HTTP 503 after send")
            return None

    conn = _FakeConnection()
    gateway._gmail = conn  # type: ignore[assignment]

    assert await gateway._gmail_call("list_messages", {"limit": 1}) == {"ok": True}
    assert conn.calls.count("list_messages") == 2

    with pytest.raises(WorkspaceError, match="Unknown label"):
        await gateway._gmail_call("apply_label", {"message_id": "m1", "label": "Nope"})
    assert conn.calls.count("apply_label") == 1

    with pytest.raises(RetryableMCPError, match="HTTP 503"):
        await gateway._gmail_call("send_draft", {})
    assert conn.calls.count("send_draft") == 1


def test_mcp_specs_expand_env_refs_and_pass_oauth_env_without_inline_secrets(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("MY_MCP_TOKEN", "super-secret-token-value")
    config_path = tmp_path / "mcp_servers.json"
    config_path.write_text(
        json.dumps(
            {
                "gmail": {
                    "command": "python",
                    "args": ["-m", "custom_gmail_mcp", "--token", "${MY_MCP_TOKEN}"],
                    "env": {"MY_SERVER_TOKEN": "${MY_MCP_TOKEN}", "STATIC": "1"},
                },
                "calendar": {"env": {"EXTRA_FLAG": "1"}},
            }
        ),
        encoding="utf-8",
    )
    oauth_json = json.dumps({"refresh_token": "env-refresh-token", "client_id": "cid"})
    configured = settings.with_overrides(
        mcp_config_path=config_path,
        google_oauth_token_json=oauth_json,
    )
    specs = load_server_specs(configured)

    gmail = specs["gmail"]
    assert gmail.command == "python"
    assert gmail.args[-1] == "super-secret-token-value"
    assert gmail.env["MY_SERVER_TOKEN"] == "super-secret-token-value"
    assert gmail.env["STATIC"] == "1"
    assert gmail.env["GOOGLE_OAUTH_TOKEN_JSON"] == oauth_json
    assert specs["calendar"].env["EXTRA_FLAG"] == "1"
    assert specs["calendar"].env["GOOGLE_OAUTH_TOKEN_JSON"] == oauth_json
    # The config file holds only ${VAR} references, never the secret value.
    assert "super-secret-token-value" not in config_path.read_text(encoding="utf-8")

    monkeypatch.delenv("MY_MCP_TOKEN")
    with pytest.raises(WorkspaceError, match="MY_MCP_TOKEN"):
        load_server_specs(configured)
