#!/usr/bin/env python
"""End-to-end benchmark for InboxPilot on the bundled synthetic corpus.

What is measured
----------------
Five simulated weekdays (the five most recent weekdays ending today). For each
day, a fresh temporary data directory is seeded with that fixture day's 10
synthetic emails and the demo calendar, then the real pipeline runs over the
real MCP stdio transport:

    seed -> start MCP gateway (Gmail + Calendar servers) -> fetch 50/10 emails
         -> analyze/label/summarize -> calendar checks -> drafts -> apply labels
         -> build the morning digest

The wall-clock seconds for those steps are summed into Y. Fixture seeding and
MCP shutdown are excluded from Y. Labels are compared with the hand-assigned
ground truth in `inboxpilot.fixtures` to compute Z.

What is modeled, not measured
-----------------------------
X (manual baseline minutes) is a modeled estimate: 2.0 minutes of reading,
categorizing, summarizing and deciding per email, multiplied by 50 emails.
No human subjects were timed. Y is a real wall-clock measurement of this
software, but on synthetic messages with the deterministic offline engine.

Usage
-----
    python scripts/benchmark.py            # run and write benchmarks/results.json + latest.md
    python scripts/benchmark.py --quiet    # only write the files
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import sys
import tempfile
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from inboxpilot import __version__  # noqa: E402
from inboxpilot.config import Settings  # noqa: E402
from inboxpilot.digest import DigestService  # noqa: E402
from inboxpilot.fixtures import (  # noqa: E402
    build_demo_emails,
    build_demo_events,
    ground_truth_by_email_id,
)
from inboxpilot.gateway.demo import seed_demo_workspace  # noqa: E402
from inboxpilot.gateway.factory import create_gateway  # noqa: E402
from inboxpilot.llm import build_engine  # noqa: E402
from inboxpilot.store import Store  # noqa: E402
from inboxpilot.triage import TriageService  # noqa: E402

TZ_NAME = "Asia/Kolkata"
OWNER_NAME = "Soujanya"
OWNER_EMAIL = "soujanya@example.com"
TOTAL_EMAILS = 50
TEST_DAYS = 5
MANUAL_MINUTES_PER_EMAIL = 2.0  # modeled estimate, see module docstring
# Simulated end-of-day "now" so all of that day's mail has arrived.
SIM_HOUR, SIM_MINUTE = 18, 0

BENCH_DIR = ROOT / "benchmarks"
RESULTS_PATH = BENCH_DIR / "results.json"
LATEST_MD_PATH = BENCH_DIR / "latest.md"


def recent_weekdays(today: date, count: int = TEST_DAYS) -> list[date]:
    """Return the `count` most recent weekdays on or before ``today``."""
    days: list[date] = []
    cursor = today
    while len(days) < count:
        if cursor.weekday() < 5:  # skip Saturday/Sunday anywhere in the window
            days.append(cursor)
        cursor -= timedelta(days=1)
    return sorted(days)


async def run_day(day: date, day_index: int, tz: ZoneInfo) -> dict[str, Any]:
    """Run one simulated day in a fresh workspace and return its measurements."""
    sim_now = datetime.combine(day, dtime(SIM_HOUR, SIM_MINUTE), tzinfo=tz)
    # `build_demo_emails` anchors fixture day 5 on `now`'s date. Offset `now` so
    # the requested fixture day (1..5) lands on the simulated date `day`.
    fixture_now = sim_now + timedelta(days=5 - day_index)

    with tempfile.TemporaryDirectory(prefix="inboxpilot-bench-") as tmp:
        data_dir = Path(tmp) / "data"
        emails = build_demo_emails(
            fixture_now,
            TZ_NAME,
            recipient=OWNER_EMAIL,
            only_days={day_index},
        )
        # Sanity: every seeded email must fall on the simulated day.
        seeded_dates = {datetime.fromisoformat(e["received_at"]).astimezone(tz).date() for e in emails}
        if seeded_dates != {day}:
            raise RuntimeError(f"fixture day {day_index} landed on {seeded_dates}, expected {day}")
        events = build_demo_events(sim_now, TZ_NAME)
        seed_demo_workspace(
            data_dir,
            now=sim_now,
            owner_name=OWNER_NAME,
            owner_email=OWNER_EMAIL,
            tz_name=TZ_NAME,
            force=True,
            emails=emails,
            events=events,
        )

        settings = Settings(
            data_dir=data_dir,
            owner_name=OWNER_NAME,
            owner_email=OWNER_EMAIL,
            timezone=TZ_NAME,
            workspace_mode="demo",
            workspace_transport="mcp",
            llm_provider="heuristic",
            llm_api_key="",
            digest_hour=8,
            digest_minute=0,
            scheduler_enabled=False,
        )

        # ---- timed pipeline: MCP start + fetch/analyze/calendar/draft/labels + digest
        started = time.perf_counter()
        gateway = await create_gateway(settings, start=True)
        try:
            store = Store(settings.db_path)
            engine = build_engine(settings)
            triage = TriageService(
                settings=settings,
                store=store,
                gateway=gateway,
                engine=engine,
                now_fn=lambda: sim_now,
            )
            digest_service = DigestService(
                settings=settings,
                store=store,
                gateway=gateway,
                now_fn=lambda: sim_now,
            )
            result = await triage.run(limit=TOTAL_EMAILS)
            digest_record = await digest_service.build(now=sim_now)
            elapsed = time.perf_counter() - started
            saved_emails = store.list_emails(limit=500)
            saved_drafts = store.list_drafts(limit=500)
            stats = store.stats()
        finally:
            await gateway.close()

    truth = ground_truth_by_email_id()
    mismatches: list[dict[str, Any]] = []
    correct = 0
    routine_correct = 0
    for email in saved_emails:
        expected = truth[email.id]
        label_ok = email.label == expected["label"]
        routine_ok = bool(email.routine) == bool(expected["routine"])
        correct += int(label_ok)
        routine_correct += int(routine_ok)
        # needs_human is derived by policy, not hand-labeled; routine flags are
        # what the ground truth marks, so they are checked alongside labels.
        if not label_ok or not routine_ok:
            mismatches.append(
                {
                    "day": day.isoformat(),
                    "email_id": email.id,
                    "subject": email.subject,
                    "expected_label": expected["label"],
                    "actual_label": email.label,
                    "expected_routine": bool(expected["routine"]),
                    "actual_routine": bool(email.routine),
                }
            )

    meeting_drafts = [d for d in saved_drafts if d.email_label == "Meeting"]
    action_drafts = [d for d in saved_drafts if d.email_label == "Action Needed"]

    return {
        "day_index": day_index,
        "date": day.isoformat(),
        "weekday": day.strftime("%A"),
        "simulated_now": sim_now.isoformat(),
        "emails_seeded": len(emails),
        "emails_processed": len(saved_emails),
        "fetched": result.fetched,
        "newly_processed": result.newly_processed,
        "skipped": result.skipped,
        "labels_correct": correct,
        "label_accuracy_pct": round(100.0 * correct / len(saved_emails), 2) if saved_emails else 0.0,
        "routine_flags_correct": routine_correct,
        "drafts_created": result.drafts_created,
        "drafts_expected": sum(1 for e in saved_emails if truth[e.id]["routine"]),
        "meeting_drafts": len(meeting_drafts),
        "action_needed_drafts": len(action_drafts),
        "drafts_with_calendar_note": sum(1 for d in saved_drafts if d.calendar_note),
        "meeting_drafts_missing_calendar_note": sum(1 for d in meeting_drafts if not d.calendar_note),
        "action_drafts_with_calendar_note": sum(1 for d in action_drafts if d.calendar_note),
        "needs_human": result.needs_human,
        "pending_drafts": stats["pending_drafts"],
        "engine": result.engine,
        "mode": result.mode,
        "transport": result.transport,
        "pipeline_seconds": round(elapsed, 4),
        "triage_reported_seconds": result.duration_seconds,
        "digest": {
            "subject": digest_record.subject,
            "email_count": digest_record.email_count,
            "status": digest_record.status,
        },
        "mismatches": mismatches,
    }


def _md_escape(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown(payload: dict[str, Any]) -> str:
    totals = payload["totals"]
    lines: list[str] = []
    lines.append("# InboxPilot benchmark — latest run")
    lines.append("")
    lines.append(f"Generated {payload['generated_at']} · InboxPilot {payload['environment']['inboxpilot_version']} · "
                 f"Python {payload['environment']['python']} · {payload['environment']['platform']}")
    lines.append("")
    lines.append("## Headline")
    lines.append("")
    lines.append(
        f"- **Baseline (modeled):** {totals['manual_minutes_modeled']:.1f} minutes to triage "
        f"{totals['emails_processed']} emails at {payload['method']['manual_minutes_per_email_modeled']:.1f} min/email. "
        "This is an assumption, **not a timed human study**."
    )
    lines.append(
        f"- **InboxPilot (measured):** {totals['measured_seconds']:.2f} seconds "
        f"({totals['measured_minutes']:.3f} minutes) over {totals['days']} simulated weekdays via real MCP stdio servers."
    )
    lines.append(
        f"- **Label accuracy:** {totals['labels_correct']}/{totals['emails_processed']} "
        f"({totals['label_accuracy_pct']:.1f}%) against the synthetic corpus's hand-assigned labels."
    )
    lines.append(
        f"- **Drafts:** {totals['drafts_created']} routine drafts created "
        f"({totals['meeting_drafts']} Meeting, {totals['action_needed_drafts']} Action Needed); "
        f"{totals['drafts_expected']} expected by ground truth; none sent automatically."
    )
    lines.append("")
    lines.append(
        f"> One-line result: **From {totals['manual_minutes_modeled']:.0f} modeled minutes to "
        f"{totals['measured_minutes']:.2f} measured minutes over {totals['days']} test days, "
        f"with {totals['label_accuracy_pct']:.1f}% labeled correctly** (synthetic emails, offline heuristic engine)."
    )
    lines.append("")
    lines.append("## Per-day results")
    lines.append("")
    lines.append("| Day | Date | Emails | Labeled correctly | Drafts | Need human | Digest emails | Pipeline (s) |")
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for day in payload["days"]:
        lines.append(
            f"| {day['day_index']} | {day['weekday']} {day['date']} | {day['emails_processed']} | "
            f"{day['labels_correct']}/{day['emails_processed']} | {day['drafts_created']} | "
            f"{day['needs_human']} | {day['digest']['email_count']} | {day['pipeline_seconds']:.3f} |"
        )
    lines.append("")
    lines.append(
        f"Timed work is the sum of each day's fresh pipeline run: start MCP gateway (Gmail + Calendar stdio servers), "
        f"fetch the day's 10 emails, analyze/label/summarize, run calendar checks for Meeting drafts, create drafts, "
        f"apply Gmail labels, and build the morning digest. Fixture seeding and gateway shutdown are excluded."
    )
    lines.append("")
    lines.append("## Caveats")
    lines.append("")
    for caveat in payload["caveats"]:
        lines.append(f"- {caveat}")
    lines.append("")
    lines.append("Raw data: `benchmarks/results.json`. Reproduce with `python scripts/benchmark.py`.")
    lines.append("")
    return "\n".join(lines)


def write_outputs(payload: dict[str, Any]) -> None:
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    LATEST_MD_PATH.write_text(render_markdown(payload), encoding="utf-8")


async def async_main(args: argparse.Namespace) -> int:
    tz = ZoneInfo(TZ_NAME)
    today = datetime.now(tz).date()
    weekdays = recent_weekdays(today)

    days: list[dict[str, Any]] = []
    for index, day in enumerate(weekdays, start=1):
        result = await run_day(day, index, tz)
        days.append(result)
        if not args.quiet:
            print(
                f"day {index} {day}: {result['labels_correct']}/{result['emails_processed']} correct, "
                f"{result['drafts_created']} drafts, digest {result['digest']['email_count']} emails, "
                f"{result['pipeline_seconds']:.3f}s"
            )

    emails_processed = sum(d["emails_processed"] for d in days)
    labels_correct = sum(d["labels_correct"] for d in days)
    drafts_created = sum(d["drafts_created"] for d in days)
    drafts_expected = sum(d["drafts_expected"] for d in days)
    routine_correct = sum(d["routine_flags_correct"] for d in days)
    needs_human = sum(d["needs_human"] for d in days)
    measured_seconds = sum(d["pipeline_seconds"] for d in days)
    # Sum of rounded per-day values can differ by <1ms; recompute total from
    # the same rounded values that are printed so the table adds up exactly.
    measured_seconds = round(measured_seconds, 4)
    measured_minutes = measured_seconds / 60.0
    manual_minutes = emails_processed * MANUAL_MINUTES_PER_EMAIL
    mismatches = [m for d in days for m in d["mismatches"]]

    payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "environment": {
            "inboxpilot_version": __version__,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor(),
            "cpu_count": os.cpu_count(),
        },
        "method": {
            "description": (
                "Fresh temp workspace per simulated weekday; seed that fixture day's 10 synthetic emails and demo "
                "calendar; time MCP gateway start + fetch + triage + draft + label + digest build; exclude seeding "
                "and shutdown."
            ),
            "days_count": len(days),
            "emails_processed": emails_processed,
            "timezone": TZ_NAME,
            "manual_minutes_per_email_modeled": MANUAL_MINUTES_PER_EMAIL,
            "manual_baseline_is_modeled": True,
            "manual_baseline_measured": False,
            "synthetic_corpus": True,
            "workspace_mode": "demo",
            "workspace_transport": "mcp",
            "engine": days[0]["engine"] if days else None,
            "human_subjects_timed": 0,
        },
        "totals": {
            "days": len(days),
            "emails_processed": emails_processed,
            "labels_correct": labels_correct,
            "label_accuracy_pct": round(100.0 * labels_correct / emails_processed, 2) if emails_processed else 0.0,
            "routine_flags_correct": routine_correct,
            "drafts_created": drafts_created,
            "drafts_expected": drafts_expected,
            "meeting_drafts": sum(d["meeting_drafts"] for d in days),
            "action_needed_drafts": sum(d["action_needed_drafts"] for d in days),
            "drafts_with_calendar_note": sum(d["drafts_with_calendar_note"] for d in days),
            "meeting_drafts_missing_calendar_note": sum(d["meeting_drafts_missing_calendar_note"] for d in days),
            "action_drafts_with_calendar_note": sum(d["action_drafts_with_calendar_note"] for d in days),
            "needs_human": needs_human,
            "measured_seconds": measured_seconds,
            "measured_minutes": round(measured_minutes, 4),
            "manual_minutes_modeled": manual_minutes,
            "time_saved_minutes_modeled": round(manual_minutes - measured_minutes, 4),
            "speedup_factor_modeled": round(manual_minutes / measured_minutes, 1) if measured_minutes > 0 else None,
        },
        "mismatches": mismatches,
        "days": days,
        "caveats": [
            "X (manual baseline minutes) is modeled at 2.0 minutes per email; it was not measured with human subjects.",
            "Y is measured wall-clock time of the offline heuristic engine on 50 synthetic emails, not real user mail or a hosted LLM.",
            "Z compares engine labels with hand-assigned labels for the same synthetic corpus used to develop the rules, so it is a regression/consistency result, not general inbox accuracy.",
            "The benchmark runs the demo workspace through the real stdio MCP servers; live Gmail and Google Calendar APIs require OAuth credentials and were not exercised here.",
            "Y is a single sequential run on one Windows machine; it excludes fixture seeding and MCP shutdown, and varies with hardware, Python version and OS file cache.",
            "Routine drafts were created but not approved or sent; draft quality is not scored automatically.",
        ],
    }

    write_outputs(payload)
    if not args.quiet:
        totals = payload["totals"]
        print("")
        print(
            f"TOTAL: {totals['labels_correct']}/{totals['emails_processed']} correct "
            f"({totals['label_accuracy_pct']:.1f}%), {totals['measured_seconds']:.2f}s "
            f"({totals['measured_minutes']:.3f} min), drafts {totals['drafts_created']}/{totals['drafts_expected']}, "
            f"modeled baseline {totals['manual_minutes_modeled']:.0f} min"
        )
        print(f"Wrote {RESULTS_PATH.relative_to(ROOT)} and {LATEST_MD_PATH.relative_to(ROOT)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--quiet", action="store_true", help="Suppress progress output.")
    args = parser.parse_args(argv)
    return asyncio.run(async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
