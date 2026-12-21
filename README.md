# InboxPilot — Email Triage & Daily Digest AI Agent

InboxPilot reads the latest inbox mail, sorts it into six labels, summarizes each message, checks your calendar before drafting meeting replies, and holds every routine reply for explicit approval in a local dashboard. It also builds a one-page morning digest and can send it on a daily schedule.

It ships with two stdio **Model Context Protocol (MCP)** servers (Gmail and Google Calendar), a FastAPI backend, a SQLite store, and a dependency-free HTML/CSS/JavaScript dashboard. With zero credentials it runs a complete synthetic demo workspace; with Google OAuth and an optional OpenAI-compatible API key it is wired for a real mailbox.

![InboxPilot dashboard](docs/screenshots/02-dashboard.png)

## Highlights

- **Fetch:** pulls the latest 50 inbox messages by default through the MCP stdio gateway.
- **Triage:** labels every message as `Action Needed`, `Meeting`, `Finance`, `Newsletter`, `FYI`, or `Personal`, with a short summary and priority.
- **Safe routine drafts:** drafts replies only for `Meeting` and low-risk acknowledgement-pattern `Action Needed` messages. Sensitive/high-stakes terms block drafting, calendar invitations get no draft, and **nothing is sent automatically**.
- **Calendar-aware replies:** before drafting a `Meeting` reply, the agent reads upcoming events through the Calendar MCP server and records the availability check on the draft.
- **Approval dashboard:** search/filter mail, edit drafts, approve/send, reject, preview the digest, send it once per day, and follow an activity feed.
- **Morning digest:** one-page HTML + plain-text summary of the last 24 hours, with a built-in scheduler (`08:00` local by default), manual preview and send controls, and duplicate-send protection.
- **Two engines:** a deterministic offline heuristic engine (default) and an optional OpenAI-compatible LLM engine with strict schema validation, one corrective retry, needs-review escalation on invalid output, and offline fallback on transport failure.
- **Resilience + audit:** bounded exponential-backoff retries for transient API/MCP failures (never for sends), environment-backed OAuth/MCP secrets, and an append-only JSONL decision audit log.

## Quickstart (zero credentials)

Requires Python 3.11+ (tested on 3.12.10) and Git. No Node.js build step is needed.

```powershell
cd C:\email-agent
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m inboxpilot serve
```

Open <http://127.0.0.1:8000> and click **Run first triage**. The default configuration is `WORKSPACE_MODE=demo`, `WORKSPACE_TRANSPORT=mcp`, and `LLM_PROVIDER=auto`; without `LLM_API_KEY` the offline `heuristic-offline-v1` engine is used. The demo workspace is a synthetic 50-email, 5-day corpus with a matching demo calendar.

Useful first-run commands:

```powershell
python -m inboxpilot reset-demo          # reseed the demo workspace and clear local triage state
python -m inboxpilot pull --limit 50     # read the latest 50 messages, no mutations
python -m inboxpilot triage              # fetch, label, summarize, check calendar, draft
python -m inboxpilot digest              # print a digest preview (does not send)
python -m inboxpilot digest --send       # send today's digest (idempotent unless --force)
python -m inboxpilot mcp-probe           # list tools exposed by both MCP servers
```

On macOS/Linux activate with `source .venv/bin/activate`; the same `python -m inboxpilot ...` commands apply.

## Benchmark (measured on this machine)

The benchmark runs the five most recent weekdays (2026-12-15 through 2026-12-21 in the latest run), 10 synthetic emails per day, in a fresh temporary workspace per day. Each day starts the real MCP gateway over stdio, fetches that day's mail, labels/summarizes it, performs calendar checks for `Meeting` drafts, creates drafts, applies labels, and builds the digest.

| Metric | Result |
|---|---:|
| Test days / emails | 5 weekdays / 50 emails |
| Label accuracy vs. hand-assigned corpus labels | 50/50 (**100.0%**) |
| Routine drafts created | 11 (7 `Meeting`, 4 `Action Needed`) |
| Expected routine drafts / needs human review | 11 / 25 |
| Pipeline time per day | 1.544 s, 1.534 s, 1.524 s, 1.563 s, 1.464 s |
| **Total measured pipeline time (Y)** | **7.63 s = 0.127 min** |
| Manual baseline (X, modeled at 2.0 min/email) | 100.0 min |
| Modeled time saved / speedup | 99.87 min / 786× |
| Engine / transport / mode | `heuristic-offline-v1` / MCP stdio / demo |

**Result line:** 100 minutes to 0.13 minutes over 5 test days, with 100.0% labeled correctly.

> Read the caveats before quoting that line. X is a **modeled** baseline, not a timed human study; Y and Z are measured on **synthetic** emails using the deterministic **offline** engine. This is a reproducible software benchmark, not evidence of real-inbox accuracy or live Google API latency.

### What is and is not measured

- **Measured (Y):** wall-clock time from starting the MCP gateway through fetch, analysis, drafting, labeling, and digest build. Fixture seeding and gateway shutdown are excluded. The run is sequential on one Windows 11 machine (Python 3.12.10, 14 logical CPUs). A single run is recorded.
- **Modeled (X):** 2.0 minutes per email × 50 emails = 100 minutes. No humans were timed.
- **Measured (Z):** 50/50 labels match `ground_truth_by_email_id()` in `inboxpilot/fixtures.py`. The synthetic corpus and its hand-assigned labels are also what the heuristic rules were developed against, so this is a consistency/regression result, not generalization accuracy.
- **Not tested:** real Gmail/Google Calendar API calls, OAuth against a live Google account, and hosted LLM calls. All of those paths require credentials that were not available in this environment; their request/response logic is covered with mocks and unit tests.
- Draft quality, user satisfaction, and approval time are not scored. Drafts are created but never sent by the benchmark.

Reproduce:

```powershell
python scripts/benchmark.py
```

It rewrites [`benchmarks/results.json`](benchmarks/results.json) (raw data, per-day breakdown, environment, mismatches) and [`benchmarks/latest.md`](benchmarks/latest.md). Results vary slightly with hardware and OS cache state. For a read-only pull helper, see `scripts/pull_last_50_gmail.py` (`python scripts/pull_last_50_gmail.py --limit 50`, with `--mode google` for a real account).

## How it works

```text
Browser dashboard (HTML/CSS/JS, localhost)
        │  JSON API + X-InboxPilot-Request header on mutations
        ▼
FastAPI server ──► TriageService ──► LLM engine (heuristic or OpenAI-compatible)
        │               │
        │               ├──► safety policy (labels, routine guard, risk terms)
        │               └──► DigestService / DigestScheduler
        ▼
MCP gateway (stdio client) ──► Gmail MCP server ──────► demo JSON workspace  (demo)
        │                  └──► Calendar MCP server ──► Gmail + Calendar APIs (google)
        ▼
SQLite (emails, drafts, digests, activity) + demo_workspace.json (provider-side demo state)
```

1. **Fetch:** `list_messages(limit=50)` through the Gmail MCP server. In Google mode this reads the `INBOX` label via Gmail API. Already-processed message IDs are skipped on re-runs.
2. **Analyze:** the engine proposes a label, summary, priority, reply need, and routine flag. Unknown labels are routed to `FYI` for safety.
3. **Apply policy:** the deterministic guard only narrows what the engine proposes. Drafting is limited to `Meeting` and low-risk acknowledgement patterns in `Action Needed`; risk terms (finance, legal, credentials, medical, deadlines, etc.) block drafting. Calendar invitations/updates never get an email reply draft.
4. **Check availability when needed:** `Meeting` drafts call `list_events` for the next 10 days through the Calendar MCP server and attach a calendar note. Low-risk `Action Needed` acknowledgements do not query the calendar.
5. **Label and draft:** apply `InboxPilot/<Label>` in Gmail (or the demo store) and create a provider-side reply draft. The local draft stays `pending`; approval is a separate, explicit action that sends it, and rejection deletes the provider draft. Empty draft bodies are escalated to human review instead of being created.
6. **Summarize the day:** the digest collects processed mail in the configured window, drafts, needs-attention items, calendar events, and already-handled mail into one HTML + text email.

## Configuration

Copy `.env.example` to `.env` if you want to override defaults. `.env` is gitignored.

| Variable | Default | Purpose |
|---|---|---|
| `INBOXPILOT_DATA_DIR` | `data` | SQLite DB, demo state, logs, decision audit log |
| `OWNER_NAME` / `OWNER_EMAIL` | `Soujanya` / `soujanya@example.com` | Digest recipient/owner and demo greeting seed |
| `TIMEZONE` | `Asia/Kolkata` | Schedule, calendar, and digest day calculations |
| `WORKSPACE_MODE` | `demo` | `demo` synthetic workspace or `google` real Gmail/Calendar |
| `WORKSPACE_TRANSPORT` | `mcp` | `mcp` via MCP stdio gateway, or `rest` direct Google gateway |
| `LLM_PROVIDER` | `auto` | `auto` (LLM when key present), `heuristic`, or `openai` |
| `LLM_API_KEY` | empty | API key for an OpenAI-compatible chat completions endpoint |
| `LLM_BASE_URL` / `LLM_MODEL` | `https://api.openai.com/v1` / `gpt-4o-mini` | Compatible endpoint and model |
| `LLM_TIMEOUT_SECONDS` | `30` | Per-request timeout; transient failures retry, then fall back safely |
| `API_RETRY_ATTEMPTS` | `3` | Maximum attempts for retryable LLM, Gmail/Calendar, and MCP calls |
| `API_RETRY_BASE_DELAY` / `API_RETRY_MAX_DELAY` | `0.5` / `8.0` | Exponential-backoff base and cap in seconds (honors `Retry-After`) |
| `API_RETRY_JITTER` | `0.15` | Bounded jitter multiplier applied to backoff delays |
| `DIGEST_HOUR` / `DIGEST_MINUTE` | `8` / `0` | Local digest send time |
| `DIGEST_WINDOW_HOURS` | `24` | Lookback window for digest emails |
| `SCHEDULER_ENABLED` | `true` | In-process daily digest scheduler |
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Dashboard bind address; keep it on localhost |
| `GOOGLE_CREDENTIALS_JSON` | empty | Preferred: Desktop-app OAuth client JSON supplied via the environment |
| `GOOGLE_OAUTH_TOKEN_JSON` | empty | Preferred: authorized-user token JSON supplied via the environment (never written to disk when set) |
| `GOOGLE_CREDENTIALS_FILE` | `data/credentials.json` | Local file fallback when `GOOGLE_CREDENTIALS_JSON` is empty (gitignored) |
| `GOOGLE_TOKEN_FILE` | `data/token.json` | Local file fallback when `GOOGLE_OAUTH_TOKEN_JSON` is empty (gitignored) |
| `GOOGLE_CALENDAR_ID` | `primary` | Calendar to read for availability and digest events |
| `GMAIL_LABEL_PREFIX` | `InboxPilot` | Gmail labels are created/read as `InboxPilot/<Label>` |
| `GMAIL_FETCH_LIMIT` | `50` | Default fetch limit (1–500) |

## Connect a real Google account

The Google path is implemented but **was not live-tested here** because no OAuth credentials were available. The steps below are the intended setup.

1. In Google Cloud Console, create (or select) a project and enable **Gmail API** and **Google Calendar API**.
2. Configure the OAuth consent screen. For a personal/testing app, add your Google account as a test user.
3. Create an OAuth client ID of type **Desktop app**, download the JSON, and either set `GOOGLE_CREDENTIALS_JSON` in your environment or save it as `data/credentials.json` (gitignored).
4. Set in `.env` / your environment:

   ```ini
   WORKSPACE_MODE=google
   WORKSPACE_TRANSPORT=mcp
   OWNER_NAME=Your Name
   OWNER_EMAIL=you@gmail.com
   TIMEZONE=Asia/Kolkata
   ```

5. Run the local OAuth flow and verify both integrations:

   ```powershell
   python -m inboxpilot auth
   python -m inboxpilot mcp-probe
   python -m inboxpilot pull --limit 50
   ```

   `auth` opens a local browser/loopback flow and requests the scopes below. If `GOOGLE_OAUTH_TOKEN_JSON` is set, the token is kept in memory and not written to disk; update that env var if Google rotated the refresh token. Otherwise the refresh token is written to the gitignored `data/token.json`. For environment-only storage, copy the token JSON from `data/token.json` into `GOOGLE_OAUTH_TOKEN_JSON` (single-line JSON) and delete the file. Secrets are never committed to code or `.env.example`. Use the dashboard's **Run triage** button only after the account is connected.

Requested scopes: `gmail.modify` (read, label, draft management), `gmail.send` (send approved replies and the digest), `calendar.readonly` (availability and today's events), and `userinfo.email` (account check). The calendar integration is read-only. Note that `gmail.modify` is a broad scope; use a test account or restrict the OAuth app appropriately. OAuth tokens and the SQLite database stay local; with `GOOGLE_OAUTH_TOKEN_JSON` / `GOOGLE_CREDENTIALS_JSON` the tokens live only in the process environment. The server has no multi-user authentication, so do not expose it beyond localhost.

With `WORKSPACE_TRANSPORT=mcp` in Google mode, the bundled MCP servers run locally over stdio and call Gmail/Calendar APIs behind the tool contract. Setting `WORKSPACE_TRANSPORT=rest` bypasses the MCP servers and uses the direct gateway (`inboxpilot/gateway/google.py`).

### Optional LLM engine

Set `LLM_API_KEY` (and optionally `LLM_BASE_URL`, `LLM_MODEL`, `LLM_PROVIDER=openai`) to use an OpenAI-compatible `/chat/completions` endpoint with JSON-mode prompts. The model response is validated against a strict schema (`AnalysisPayload` / `DraftPayload` in `inboxpilot/models.py`): exactly the required fields, no extras, labels limited to the six-label taxonomy, booleans as booleans, and confidence within `0.0–1.0`. Invalid JSON, schema errors, or an unknown label trigger one corrective retry with the validation error appended to the prompt. If the second response is still invalid, analysis becomes **needs review** (`FYI`, `needs_human=true`, confidence `0.0`, no draft) and an invalid draft escalates to human review instead of being created. Transport failures after bounded retries fall back to the deterministic offline engine. LLM cost, latency, and real-hosted-model label accuracy were not measured here; the benchmark uses the offline heuristic engine.

## MCP servers and gateway

Both servers use the `mcp` Python SDK and stdio transport and can be run directly or inspected with `python -m inboxpilot mcp-probe --json`.

| Server | Module | Tools |
|---|---|---|
| Gmail | `inboxpilot.mcp_servers.gmail_server` | `get_profile`, `list_messages`, `apply_label`, `create_draft`, `update_draft`, `send_draft`, `delete_draft`, `send_digest` |
| Calendar | `inboxpilot.mcp_servers.calendar_server` | `list_events(start_iso, end_iso)` |

Design details:

- Tools return structured JSON content. Expected domain failures are raised as MCP `ToolError`, so the gateway receives useful messages such as `Unknown label: Bogus` or `Invalid calendar window`.
- The gateway (`inboxpilot/gateway/mcp.py`) validates the required tool set at startup and wraps failures as `WorkspaceError`.
- `send_digest` always sends to the authenticated account's own address, never an arbitrary recipient. Approved replies go to the original sender's address; email addresses are validated and header values sanitized.
- Only `Meeting` replies call the calendar; `Action Needed` drafts use a default `ReplyContext` with no calendar note. Greetings for group senders (e.g. "Exam Cell") use a neutral `Hi there,`.

Optional `config/mcp_servers.json` (gitignored) can override the launch command, args, cwd, env, and tool-name mapping for either server:

```json
{
  "gmail": {
    "command": "python",
    "args": ["-m", "my_gmail_mcp_server"],
    "cwd": "C:/path/to/server",
    "env": {"MY_SERVER_TOKEN": "${MY_SERVER_TOKEN}"},
    "tools": {"list_messages": "gmail_list_messages"}
  },
  "calendar": {
    "env": {"EXTRA_FLAG": "1"}
  }
}
```

If `command` is supplied, the entry is launched as a custom server; if only `env` is supplied, it is merged into the bundled server's environment. `tools` maps the logical names above to the server's actual tool names. Environment values (and args/cwd/command) may reference `${VAR}`; the value is read from the process environment at launch and a missing variable fails with a clear error. Put tokens and OAuth JSON in environment variables—or reference them with `${VAR}` here—rather than writing secret literals into `config/mcp_servers.json` (which is gitignored anyway). `GOOGLE_OAUTH_TOKEN_JSON` / `GOOGLE_CREDENTIALS_JSON` from settings are forwarded to the MCP server processes automatically.

## Dashboard

The UI is vanilla HTML, CSS, and JavaScript served at `/` and `/static/*`; there is no bundler or Node dependency. It starts empty on a fresh workspace and asks you to run the first triage instead of mutating the mailbox on page load.

| | |
|---|---|
| ![Empty state](docs/screenshots/01-empty-state.png) | ![Approval confirmation](docs/screenshots/03-approval-confirm.png) |
| Empty state with first-run CTA | Inline confirmation before a draft is sent |
| ![Draft editor](docs/screenshots/04-draft-edit.png) | ![Digest preview](docs/screenshots/05-digest-preview.png) |
| Editing a pending draft | Digest HTML preview before sending |

On mobile (390 px), the layout collapses to a single column with no horizontal overflow (see `docs/screenshots/06-mobile.png`).

- **Stats and hero:** reviewed count, label accuracy, items needing attention, drafts awaiting approval, replies sent.
- **Draft queue:** tabs for Pending / Sent / Rejected; edit subject/body, save, approve with a confirmation bar, reject with confirmation; shows calendar availability note for meeting drafts and error text if a send fails.
- **Email feed:** all processed emails with search, label filter, "needs attention" toggle, expandable summary/reason and calendar note.
- **Digest card:** subject, status, plain-text/HTML preview, send/resend controls; already-sent protection is enforced server-side.
- **Today's calendar:** today's events with current/past styling.
- **System card:** workspace mode, transport, MCP server status, and connected services, plus an activity feed.
- **Accessibility/UX:** keyboard-focusable skip link, semantic buttons, live regions for toasts, reduced-motion support, and focus management after actions.

The dashboard and API smoke tests were done with Playwright driving system Chrome. The UI test scripts were local verification tools and are not part of the automated pytest suite.

## Local HTTP API

All endpoints are under `http://127.0.0.1:8000` by default. There is no CORS grant and no authentication layer; keep the bind address on `127.0.0.1`. **Every `POST`, `PATCH`, `PUT`, or `DELETE` to `/api/*` must send `X-InboxPilot-Request: 1`**, otherwise the server returns 403 (blocks cross-site HTML form submissions).

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Version, workspace mode/transport, engine name |
| GET | `/api/dashboard` | Full dashboard payload (stats, mail, drafts, digest, calendar, activity, system info) |
| POST | `/api/triage/run` | Run triage; optional body `{"limit": 50}` |
| GET | `/api/emails?label=&needs_human=&search=&limit=` | Query processed emails |
| GET | `/api/drafts?status=all\|pending\|sent\|rejected` | List drafts |
| GET | `/api/drafts/{draft_id}` | One draft |
| PATCH | `/api/drafts/{draft_id}` | Edit pending draft subject/body |
| POST | `/api/drafts/{draft_id}/approve` | Send a pending draft |
| POST | `/api/drafts/{draft_id}/reject` | Discard a pending draft and delete provider draft |
| POST | `/api/digest/send` | Send today's digest; optional body `{"force": true}` |
| GET | `/api/digest/latest` | Latest sent digest |

Domain errors use JSON `{"detail": "..."}`: 422 for validation/policy input errors, 404 for missing records, 409 for invalid draft transitions (e.g. sending an already-sent draft), and 502 for Gmail/Calendar/MCP workspace failures.

## Digest scheduling

The FastAPI lifespan starts an in-process scheduler unless `SCHEDULER_ENABLED=false` or `python -m inboxpilot serve --no-scheduler` is used. It checks every 20 seconds and attempts a send only during the 30-minute window starting at `DIGEST_HOUR:DIGEST_MINUTE` in `TIMEZONE`, only if no sent digest exists for that local date. Failed attempts are logged and surfaced in activity; they are retried at most once a minute. Starting the server long after the window waits for the next day rather than sending a stale morning digest.

The digest is local-day aware (default lookback 24 hours), includes processed emails, highlights items needing attention, routine drafts held for approval, today's calendar events, and a compact "already handled" section. `POST /api/digest/send` and `python -m inboxpilot digest --send` are idempotent per local day unless `force`/`--force` is passed.

## Failure modes and resilience

InboxPilot keeps the **human approval boundary unchanged**: triage can label messages and create provider drafts held as `pending`, but the only code path that sends a reply is an explicit `POST /api/drafts/{id}/approve` (or `TriageService.approve_draft`). Sends are never auto-sent or automatically retried.

| Failure mode | How InboxPilot handles it |
|---|---|
| HTTP `408`/`425`/`429`/`5xx` or timeouts from the LLM | `OpenAICompatibleEngine` retries up to `API_RETRY_ATTEMPTS` with exponential backoff plus bounded jitter (`API_RETRY_BASE_DELAY`, `API_RETRY_MAX_DELAY`). `Retry-After` is parsed (seconds or HTTP date) and capped by the max delay. If all attempts fail, `ResilientEngine` falls back to the offline heuristic engine. |
| LLM returns invalid JSON, missing/extra fields, wrong types, confidence outside `0.0–1.0`, or an unknown label | Output is validated with strict Pydantic schemas limited to the six labels. The engine retries **once** with the validation error appended to the prompt. If still invalid, triage records a **needs-review** result (`FYI`, `needs_human=true`, confidence `0.0`, no draft, `fallback_needs_review` audit entry) rather than trusting the model. |
| LLM returns an unusable draft | Strict draft schema validation (`subject` non-empty, `body` 20–4000 chars) retries once, then raises `LLMOutputError`. Triage converts that into a human-review item and creates **no** provider draft. An empty draft from any engine is also escalated, never created. |
| Gmail/Calendar REST rate limit, transient 5xx, or connection timeout | Reads and idempotent writes (`get_profile`, list/fetch messages, label list/create/apply, draft update/delete, calendar list, token refresh for transient errors) retry with the same backoff policy; REST `429` honors `Retry-After`. Non-idempotent operations are deliberately narrower: `create_draft` retries only on explicit `408`/`429` (safe because the API rejected the request before acting), and `drafts.send`, `messages.send`, and digest send are **never** automatically retried so a timeout cannot deliver a message twice. |
| A pending draft fails to send | `approve_draft` catches `WorkspaceError`, keeps the draft `pending` with the error stored and surfaced in the dashboard/activity feed, and writes a `send_approved` audit entry with `outcome="failed"`. Re-approving after the user checks is safe. A rejected draft deletes the provider draft best-effort; deletion failure is logged and recorded in the reject audit entry, and the message is still marked rejected (never sent). |
| MCP server fails to start, is missing a required tool, or drops a call | Startup validates all required Gmail and Calendar tools and returns a clear `WorkspaceError` pointing at `data/logs/mcp.log`. At call time, transient MCP transport failures (`RetryableMCPError`) on read/idempotent tools are retried with the shared backoff policy. Domain `ToolError`s (for example `Unknown label`, `Invalid calendar window`) are not retried. `create_draft`, `send_draft`, and `send_digest` are never retried automatically. Exhausted failures surface as HTTP `502` JSON errors with the activity log intact. |
| OAuth credentials or token are missing, invalid, or the refresh fails | `GOOGLE_OAUTH_TOKEN_JSON` / `GOOGLE_CREDENTIALS_JSON` take precedence over local files; env-sourced tokens are never written to disk. Missing/invalid token JSON raises an actionable `WorkspaceError` instead of crashing the process. Transient refresh failures are retried with backoff; permanent failures ask the user to re-run `python -m inboxpilot auth`. Tokens are never logged or echoed. |
| Digest send fails or is requested twice | Failed digest attempts are recorded with status `failed` and retried at most once a minute in the local digest window. Sending is idempotent per local day unless `force` is passed, and digest sends are not auto-retried at the gateway level. |
| Malformed or unexpected provider payload | Provider payloads (MCP tool results, Gmail/Calendar JSON, LLM envelopes) are validated/parsed with clear `WorkspaceError`/`LLMError` messages when they have the wrong shape. |

### Decision audit log

Every triage, edit, approval, rejection, and send outcome appends one JSON object per line to `data/logs/decisions.jsonl` (`DecisionAudit` in `inboxpilot/audit.py`). The file is opened only in append mode. Each entry includes:

- `timestamp` (UTC ISO-8601)
- `input_hash` (SHA-256 of the triage email input, or of the draft content for edit/approve/reject decisions)
- `label` and `confidence`
- `action` (`draft_created`, `needs_human_review`, `fallback_needs_review`, `labeled`, `draft_edited`, `send_approved`, `send_rejected`) and `outcome` (`pending_approval`, `queued_for_review`, `no_reply_needed`, `sent`, `failed`, `rejected`)
- `email_id`, `draft_id`, `actor` (`triage` or `human`), `reason`, and optional `details`

The log is local and append-only by convention, not tamper-proof; protect/rotate it like any other local audit file. Audit writes are synchronous, so a non-writable data directory surfaces an error rather than silently skipping the record.

## Project structure

```text
inboxpilot/
  config.py            environment settings + retry policy
  models.py            Pydantic models + strict LLM response schemas
  retry.py             exponential-backoff policy, Retry-After parsing
  audit.py             append-only JSONL decision audit log
  taxonomy.py          six labels + routine/risk policy + calendar-notice detection
  scheduling.py        timezone, working-hours, availability helpers
  store.py             SQLite persistence (emails, drafts, digests, activity)
  triage.py            fetch → analyze → policy → calendar → draft → label + audit
  llm.py               heuristic, validated OpenAI-compatible, resilient engines
  digest.py            HTML/text digest builder and sender
  scheduler.py         daily digest scheduler
  server.py            FastAPI app, dashboard payload, API routes, CSRF header guard
  cli.py               serve, auth, reset-demo, mcp-probe, pull, triage, digest
  fixtures.py          synthetic 50-email corpus, hand labels, demo calendar
  gateway/
    base.py            WorkspaceGateway interface + WorkspaceError
    mcp.py             stdio MCP client gateway, config overrides, tool validation
    demo.py            JSON-backed demo Gmail/Calendar backends
    google.py          Gmail REST, Calendar REST, OAuth, parsing, MIME builders
    factory.py         picks gateway from settings
  mcp_servers/
    gmail_server.py    stdio MCP server exposing Gmail tools
    calendar_server.py stdio MCP server exposing Calendar tools
    _errors.py         converts domain errors into MCP ToolError
  web/
    index.html, styles.css, app.js, favicon.svg
scripts/
  benchmark.py         five-day synthetic end-to-end benchmark
  pull_last_50_gmail.py read-only latest-N pull helper
tests/                 pytest suite (see below)
benchmarks/            results.json + latest.md
docs/screenshots/      dashboard captures
.github/workflows/ci.yml
```

## Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
```

The suite covers scheduling/time zones, taxonomy and policy, LLM strict-schema validation/retry-once/needs-review fallback, retry/backoff and API timeout handling, mocked LLM responses, triage lifecycle and send failures, audit-log entries for triage/approval/rejection decisions, digest/scheduler edge cases, API/CSRF behavior, MCP stdio gateway and error propagation, env-only OAuth/MCP token handling, and mocked Google OAuth/REST parsing. Last local run: **107 passed** on Python 3.12.10 (Windows). CI runs the same pytest command on Python 3.12 on Ubuntu.

## Known limitations

- Live Google OAuth, Gmail, and Google Calendar calls, and real hosted-LLM calls, have not been exercised against live services in this environment; only mocks/unit tests and the bundled demo workspace were run. Rate-limit/backoff behavior is therefore verified with mocked responses (429/5xx/timeouts/`Retry-After`), not against production quotas.
- Retry/backoff caps total attempts and delay (`API_RETRY_*`); sends are intentionally never auto-retried, so a timed-out send remains for the human to inspect and retry from the dashboard.
- The decision audit log (`data/logs/decisions.jsonl`) is local, append-only JSONL without signing, rotation, or tamper protection.
- The benchmark uses a synthetic corpus, the offline heuristic engine, a modeled manual baseline, and a single machine/run. See [Benchmark caveats](#what-is-and-is-not-measured).
- The app is a single-user local tool: localhost binding only, no login/multi-user isolation. Do not expose it publicly.
- Attachments are not downloaded or processed; message bodies are reduced to plain text, with HTML converted to text and the result capped at 12,000 characters.
- The demo workspace dates its simulated calendar relative to the current date, so "tomorrow"-style requests seeded on a weekend can resolve outside working hours in the demo; the benchmark simulates weekdays to exercise weekday conflicts.
