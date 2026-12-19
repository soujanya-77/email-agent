"""Bundled Gmail and Google Calendar MCP servers (stdio transport).

Both servers use the Model Context Protocol. In demo mode they operate on the
local demo workspace; with WORKSPACE_MODE=google they call the Gmail API and
Google Calendar API using the OAuth token created by `python -m inboxpilot auth`.
"""
