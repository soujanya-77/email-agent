"""Command-line interface for InboxPilot."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

from .config import Settings
from .digest import DigestService
from .gateway.base import WorkspaceError
from .gateway.demo import seed_demo_workspace
from .gateway.factory import create_gateway
from .gateway.google import authenticate
from .gateway.mcp import probe_mcp_servers
from .llm import build_engine
from .models import DraftRecord, EmailMessage
from .scheduling import get_tz
from .server import AppContext, create_app
from .store import Store
from .triage import TriageService


def _truncate(value: str, limit: int) -> str:
    clean = " ".join(str(value or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _settings_for(args: argparse.Namespace) -> Settings:
    settings = Settings.from_env()
    changes: dict[str, Any] = {}
    if getattr(args, "data_dir", None):
        changes["data_dir"] = Path(args.data_dir).expanduser().resolve()
    if getattr(args, "mode", None):
        changes["workspace_mode"] = args.mode
    if getattr(args, "transport", None):
        changes["workspace_transport"] = args.transport
    return settings.with_overrides(**changes) if changes else settings


@asynccontextmanager
async def open_runtime(settings: Settings) -> AsyncIterator[AppContext]:
    """Open store, gateway, engine, triage and digest services for CLI use."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    gateway = await create_gateway(settings, start=True)
    try:
        engine = build_engine(settings)
        triage = TriageService(settings=settings, store=store, gateway=gateway, engine=engine)
        digest = DigestService(settings=settings, store=store, gateway=gateway)
        from .scheduler import DigestScheduler

        scheduler = DigestScheduler(settings=settings, digest_service=digest, store=store)
        yield AppContext(
            settings=settings,
            store=store,
            gateway=gateway,
            engine=engine,
            triage=triage,
            digest=digest,
            scheduler=scheduler,
            now_fn=lambda: datetime.now().astimezone(),
            action_lock=asyncio.Lock(),
        )
    finally:
        await gateway.close()


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    settings = _settings_for(args)
    if args.no_scheduler:
        settings = settings.with_overrides(scheduler_enabled=False)
    if args.host:
        settings = settings.with_overrides(host=args.host)
    if args.port:
        settings = settings.with_overrides(port=args.port)
    app = create_app(settings)
    url_host = "127.0.0.1" if settings.host in {"0.0.0.0", "::"} else settings.host
    tz_label = settings.timezone
    print(f"InboxPilot {settings.workspace_mode} workspace · {settings.workspace_transport.upper()} transport")
    print(f"Dashboard: http://{url_host}:{settings.port}")
    print(f"Triage engine: {settings.resolved_llm_provider} · Digest: {settings.digest_hour:02d}:{settings.digest_minute:02d} {tz_label}")
    print("Press Ctrl+C to stop.")
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    settings = _settings_for(args)
    try:
        profile = authenticate(settings)
    except WorkspaceError as exc:
        print(f"Authentication failed: {exc}", file=sys.stderr)
        return 1
    print(f"Connected Google account: {profile.get('email', '(unknown)')}")
    if profile.get("token_storage") == "env":
        print("GOOGLE_OAUTH_TOKEN_JSON is set; token was not written to disk.")
        print("If Google rotated the refresh token, update GOOGLE_OAUTH_TOKEN_JSON in your environment.")
    else:
        print(f"Token saved to {settings.google_token_file} (gitignored).")
        print("For environment-only storage, put that JSON into GOOGLE_OAUTH_TOKEN_JSON and delete the file.")
    print("Next: set WORKSPACE_MODE=google in .env and restart the dashboard.")
    return 0


def cmd_reset_demo(args: argparse.Namespace) -> int:
    settings = _settings_for(args)
    if settings.workspace_mode != "demo":
        print("reset-demo only runs when WORKSPACE_MODE=demo.", file=sys.stderr)
        return 1
    settings.ensure_dirs()
    now = datetime.now(get_tz(settings.timezone))
    seed_demo_workspace(
        settings.data_dir,
        now=now,
        owner_name=settings.owner_name,
        owner_email=settings.owner_email,
        tz_name=settings.timezone,
        force=True,
    )
    store = Store(settings.db_path)
    store.clear_all()
    store.add_activity("demo_reset", "Demo workspace reset with 50 fresh emails and calendar events.")
    print(f"Demo workspace reset at {settings.demo_workspace_path}")
    print("Start the dashboard with `python -m inboxpilot serve` and click Run triage.")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    settings = _settings_for(args)
    try:
        report = asyncio.run(probe_mcp_servers(settings))
    except WorkspaceError as exc:
        print(f"MCP probe failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    print("MCP stdio servers")
    for name, server in report.items():
        print(f"\n[{name}] {server['command']} {' '.join(server['args'])}")
        for tool in server["tools"]:
            schema = tool.get("input_schema") or {}
            props = schema.get("properties") or {}
            required = set(schema.get("required") or [])
            signature_parts = []
            for prop, spec in props.items():
                marker = "" if prop in required else "?"
                signature_parts.append(f"{prop}{marker}: {spec.get('type', 'any')}")
            print(f"  - {tool['name']}({', '.join(signature_parts)})")
            if tool.get("description"):
                print(f"      {_truncate(tool['description'], 110)}")
    return 0


def _print_email_table(emails: list[EmailMessage]) -> None:
    if not emails:
        print("No emails returned.")
        return
    print(f"{'#':>2}  {'Received':16}  {'From':22}  {'Subject':52}  Label")
    print("-" * 112)
    for i, email in enumerate(emails, 1):
        received = email.received_at.astimezone().strftime("%d %b %H:%M")
        print(
            f"{i:>2}  {received:16}  {_truncate(email.sender_name or email.sender_email, 22):22}  "
            f"{_truncate(email.subject, 52):52}  {email.label or '—'}"
        )


def cmd_pull(args: argparse.Namespace) -> int:
    settings = _settings_for(args)

    async def run() -> list[EmailMessage]:
        gateway = await create_gateway(settings, start=True)
        try:
            return await gateway.fetch_emails(args.limit)
        finally:
            await gateway.close()

    try:
        emails = asyncio.run(run())
    except WorkspaceError as exc:
        print(f"Pull failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps([e.model_dump(mode="json") for e in emails], indent=2, ensure_ascii=False))
    else:
        print(f"Latest {len(emails)} inbox messages via {settings.workspace_mode}/{settings.workspace_transport}:")
        _print_email_table(emails)
    return 0


def cmd_triage(args: argparse.Namespace) -> int:
    settings = _settings_for(args)

    async def run() -> dict[str, Any]:
        async with open_runtime(settings) as ctx:
            result = await ctx.triage.run(limit=args.limit)
            stats = ctx.store.stats()
            return {"result": result.model_dump(mode="json"), "stats": stats}

    try:
        payload = asyncio.run(run())
    except WorkspaceError as exc:
        print(f"Triage failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    result = payload["result"]
    stats = payload["stats"]
    print(f"Triage run complete via {settings.workspace_mode}/{settings.workspace_transport} in {result['duration_seconds']:.2f}s")
    print(f"  Fetched: {result['fetched']} · new: {result['newly_processed']} · skipped: {result['skipped']}")
    print(f"  Labels: " + (", ".join(f"{k} {v}" for k, v in sorted(result["labels"].items())) or "none"))
    print(f"  Drafts awaiting approval: {result['drafts_created']} new / {stats['pending_drafts']} pending")
    print(f"  Need your review: {result['needs_human']}")
    print(f"  Engine: {result['engine']}")
    print("Next: `python -m inboxpilot serve` to review drafts, or `python -m inboxpilot digest --send`.")
    return 0


def cmd_digest(args: argparse.Namespace) -> int:
    settings = _settings_for(args)

    async def run() -> tuple[str, Any]:
        async with open_runtime(settings) as ctx:
            if args.send:
                record, sent_now = await ctx.digest.send(force=args.force)
                return ("sent" if sent_now else "already_sent"), record
            record = await ctx.digest.build()
            return "preview", record

    try:
        action, record = asyncio.run(run())
    except WorkspaceError as exc:
        print(f"Digest failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"action": action, "digest": record.model_dump(mode="json")}, indent=2, ensure_ascii=False))
        return 0
    if action == "preview":
        print("DIGEST PREVIEW (not sent)\n")
    elif action == "already_sent":
        print("TODAY'S DIGEST WAS ALREADY SENT — showing the sent copy\n")
    else:
        print(f"DIGEST SENT to {settings.owner_email} at {record.sent_at}\n")
    print(f"Subject: {record.subject}\n")
    print(record.text)
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-dir", help="Override INBOXPILOT_DATA_DIR for this command.")
    common.add_argument("--mode", choices=["demo", "google"], help="Override WORKSPACE_MODE.")
    common.add_argument("--transport", choices=["mcp", "rest"], help="Override WORKSPACE_TRANSPORT.")

    parser = argparse.ArgumentParser(
        prog="inboxpilot",
        description="InboxPilot — email triage, routine reply drafts and a morning digest.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", parents=[common], help="Run the dashboard + API server (and digest scheduler).")
    p_serve.add_argument("--host", help="Bind address (default 127.0.0.1; keep it local).")
    p_serve.add_argument("--port", type=int, help="Port (default 8000).")
    p_serve.add_argument("--no-scheduler", action="store_true", help="Disable the built-in morning digest scheduler.")
    p_serve.set_defaults(func=cmd_serve)

    p_auth = sub.add_parser("auth", parents=[common], help="Connect a Google account for Gmail + Calendar (OAuth).")
    p_auth.set_defaults(func=cmd_auth)

    p_reset = sub.add_parser("reset-demo", parents=[common], help="Reseed the demo workspace and clear local triage data.")
    p_reset.set_defaults(func=cmd_reset_demo)

    p_probe = sub.add_parser("mcp-probe", parents=[common], help="Connect to both MCP servers and list their tools.")
    p_probe.add_argument("--json", action="store_true", help="Print raw JSON.")
    p_probe.set_defaults(func=cmd_probe)

    p_pull = sub.add_parser("pull", parents=[common], help="Fetch the latest emails without triaging.")
    p_pull.add_argument("--limit", type=int, default=50, help="How many recent messages to fetch (max 500).")
    p_pull.add_argument("--json", action="store_true", help="Print raw JSON.")
    p_pull.set_defaults(func=cmd_pull)

    p_triage = sub.add_parser("triage", parents=[common], help="Fetch, label, summarize and draft replies.")
    p_triage.add_argument("--limit", type=int, default=None, help="How many recent messages to fetch (default: GMAIL_FETCH_LIMIT or 50).")
    p_triage.add_argument("--json", action="store_true", help="Print raw JSON.")
    p_triage.set_defaults(func=cmd_triage)

    p_digest = sub.add_parser("digest", parents=[common], help="Preview or send the morning digest.")
    p_digest.add_argument("--send", action="store_true", help="Send (or show today's already-sent digest).")
    p_digest.add_argument("--force", action="store_true", help="With --send, send another copy even if already sent today.")
    p_digest.add_argument("--json", action="store_true", help="Print raw JSON.")
    p_digest.set_defaults(func=cmd_digest)

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "limit", 0) is not None and getattr(args, "limit", 0) > 500:
        parser.error("--limit cannot exceed 500")
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
