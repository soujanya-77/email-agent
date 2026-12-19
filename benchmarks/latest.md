# InboxPilot benchmark — latest run

Generated 2026-12-19T09:34:54+00:00 · InboxPilot 1.0.0 · Python 3.12.10 · Windows-11-10.0.26300-SP0

## Headline

- **Baseline (modeled):** 100.0 minutes to triage 50 emails at 2.0 min/email. This is an assumption, **not a timed human study**.
- **InboxPilot (measured):** 10.37 seconds (0.173 minutes) over 5 simulated weekdays via real MCP stdio servers.
- **Label accuracy:** 50/50 (100.0%) against the synthetic corpus's hand-assigned labels.
- **Drafts:** 11 routine drafts created (7 Meeting, 4 Action Needed); 11 expected by ground truth; none sent automatically.

> One-line result: **From 100 modeled minutes to 0.17 measured minutes over 5 test days, with 100.0% labeled correctly** (synthetic emails, offline heuristic engine).

## Per-day results

| Day | Date | Emails | Labeled correctly | Drafts | Need human | Digest emails | Pipeline (s) |
|---|---|---:|---:|---:|---:|---:|---:|
| 1 | Monday 2026-12-14 | 10 | 10/10 | 2 | 6 | 10 | 2.002 |
| 2 | Tuesday 2026-12-15 | 10 | 10/10 | 2 | 5 | 10 | 2.055 |
| 3 | Wednesday 2026-12-16 | 10 | 10/10 | 2 | 5 | 10 | 2.017 |
| 4 | Thursday 2026-12-17 | 10 | 10/10 | 3 | 5 | 10 | 2.115 |
| 5 | Friday 2026-12-18 | 10 | 10/10 | 2 | 4 | 10 | 2.183 |

Timed work is the sum of each day's fresh pipeline run: start MCP gateway (Gmail + Calendar stdio servers), fetch the day's 10 emails, analyze/label/summarize, run calendar checks for Meeting drafts, create drafts, apply Gmail labels, and build the morning digest. Fixture seeding and gateway shutdown are excluded.

## Caveats

- X (manual baseline minutes) is modeled at 2.0 minutes per email; it was not measured with human subjects.
- Y is measured wall-clock time of the offline heuristic engine on 50 synthetic emails, not real user mail or a hosted LLM.
- Z compares engine labels with hand-assigned labels for the same synthetic corpus used to develop the rules, so it is a regression/consistency result, not general inbox accuracy.
- The benchmark runs the demo workspace through the real stdio MCP servers; live Gmail and Google Calendar APIs require OAuth credentials and were not exercised here.
- Y is a single sequential run on one Windows machine; it excludes fixture seeding and MCP shutdown, and varies with hardware, Python version and OS file cache.
- Routine drafts were created but not approved or sent; draft quality is not scored automatically.

Raw data: `benchmarks/results.json`. Reproduce with `python scripts/benchmark.py`.
