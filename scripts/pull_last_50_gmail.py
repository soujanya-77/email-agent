#!/usr/bin/env python
"""Pull the latest 50 inbox emails.

By default this uses whatever `.env` / environment configures:
  * WORKSPACE_MODE=google -> real Gmail API via the Gmail backend or MCP gateway
  * WORKSPACE_MODE=demo   -> the bundled synthetic demo workspace

Examples
--------
    python scripts/pull_last_50_gmail.py
    python scripts/pull_last_50_gmail.py --mode google --limit 50 --json > last50.json
    python scripts/pull_last_50_gmail.py --data-dir data --transport mcp

The script only reads. It does not label, draft or send anything.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from inboxpilot.config import Settings  # noqa: E402
from inboxpilot.gateway.base import WorkspaceError  # noqa: E402
from inboxpilot.gateway.factory import create_gateway  # noqa: E402


def _short(value: str, limit: int) -> str:
    clean = " ".join(str(value or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


async def _pull(settings: Settings, limit: int) -> list[dict[str, Any]]:
    gateway = await create_gateway(settings, start=True)
    try:
        emails = await gateway.fetch_emails(limit)
    finally:
        await gateway.close()
    return [email.model_dump(mode="json") for email in emails]


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="Pull the latest inbox emails without modifying them.")
    parser.add_argument("--limit", type=int, default=50, help="How many recent messages to pull (1-500, default 50).")
    parser.add_argument("--mode", choices=["demo", "google"], help="Override WORKSPACE_MODE.")
    parser.add_argument("--transport", choices=["mcp", "rest"], help="Override WORKSPACE_TRANSPORT.")
    parser.add_argument("--data-dir", help="Override INBOXPILOT_DATA_DIR.")
    parser.add_argument("--json", action="store_true", help="Print raw JSON instead of a table.")
    parser.add_argument("--out", help="Also write the JSON payload to this file.")
    args = parser.parse_args(argv)

    if not 1 <= args.limit <= 500:
        parser.error("--limit must be between 1 and 500")

    settings = Settings.from_env()
    changes: dict[str, Any] = {}
    if args.mode:
        changes["workspace_mode"] = args.mode
    if args.transport:
        changes["workspace_transport"] = args.transport
    if args.data_dir:
        changes["data_dir"] = Path(args.data_dir).expanduser().resolve()
    if changes:
        settings = settings.with_overrides(**changes)

    try:
        emails = asyncio.run(_pull(settings, args.limit))
    except WorkspaceError as exc:
        print(f"Pull failed: {exc}", file=sys.stderr)
        if settings.workspace_mode == "google":
            print(
                "Google mode needs OAuth: put your OAuth client in data/credentials.json and run "
                "`python -m inboxpilot auth` first.",
                file=sys.stderr,
            )
        return 1

    if args.out:
        out_path = Path(args.out).expanduser().resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(emails, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(emails, indent=2, ensure_ascii=False))
        return 0

    print(
        f"Pulled {len(emails)} email(s) via {settings.workspace_mode}/{settings.workspace_transport} "
        f"(limit {args.limit})."
    )
    if not emails:
        return 0
    print(f"{'#':>2}  {'Received':20}  {'From':24}  {'Label':15}  Subject")
    print("-" * 110)
    for i, raw in enumerate(emails, start=1):
        received = datetime.fromisoformat(raw["received_at"]).astimezone().strftime("%d %b %Y %H:%M")
        sender = raw.get("sender_name") or raw.get("sender_email") or ""
        print(
            f"{i:>2}  {received:20}  {_short(sender, 24):24}  {raw.get('label') or '—':15}  "
            f"{_short(raw.get('subject') or '(no subject)', 52)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
