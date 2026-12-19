"""FastAPI server for the InboxPilot dashboard and JSON API."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .config import WEB_DIR, Settings
from .digest import DigestService
from .gateway.base import WorkspaceError, WorkspaceGateway
from .gateway.factory import create_gateway
from .llm import TriageEngine, build_engine
from .models import (
    DigestRecord,
    DigestSendRequest,
    DraftUpdateRequest,
    RunRequest,
)
from .scheduler import DigestScheduler
from .scheduling import get_tz, local_day_bounds
from .store import Store
from .taxonomy import LABEL_BY_NAME, LABEL_NAMES
from .triage import DraftStateError, TriageService

logger = logging.getLogger("inboxpilot.server")


@dataclass
class AppContext:
    settings: Settings
    store: Store
    gateway: WorkspaceGateway
    engine: TriageEngine
    triage: TriageService
    digest: DigestService
    scheduler: DigestScheduler
    now_fn: Callable[[], datetime]
    action_lock: asyncio.Lock
    scheduler_task: asyncio.Task[None] | None = None


def _digest_payload(record: DigestRecord, *, sent: bool) -> dict[str, Any]:
    return {
        "id": record.id,
        "for_date": record.for_date,
        "subject": record.subject,
        "html": record.html,
        "text": record.text,
        "status": record.status,
        "sent": sent,
        "sent_at": record.sent_at.isoformat() if record.sent_at else None,
        "created_at": record.created_at.isoformat(),
        "email_count": record.email_count,
        "provider_message_id": record.provider_message_id,
    }


async def build_dashboard(ctx: AppContext) -> dict[str, Any]:
    settings = ctx.settings
    now = ctx.now_fn()
    tz = get_tz(settings.timezone)
    local_now = now.astimezone(tz)
    day_start, day_end = local_day_bounds(now, settings.timezone)
    today = local_now.date().isoformat()

    events = await ctx.gateway.list_events(day_start.isoformat(), day_end.isoformat())
    emails = ctx.store.list_emails(limit=50)
    drafts = ctx.store.list_drafts(limit=200)
    stats = ctx.store.stats()
    profile = await ctx.gateway.profile() if hasattr(ctx.gateway, "profile") else {}
    existing = ctx.store.get_sent_digest_for_date(today)
    if existing is not None:
        digest = _digest_payload(existing, sent=True)
    else:
        preview = await ctx.digest.build(now=now, events_today=events)
        digest = _digest_payload(preview, sent=False)

    label_counts = ctx.store.label_counts()
    labels = [
        {
            "name": spec.name,
            "description": spec.description,
            "color": spec.color,
            "tint": spec.tint,
            "count": label_counts.get(spec.name, 0),
        }
        for spec in (LABEL_BY_NAME[name] for name in LABEL_NAMES)
    ]

    if hasattr(ctx.gateway, "describe_connections"):
        connections = ctx.gateway.describe_connections()  # type: ignore[attr-defined]
    else:
        connections = {
            "gmail": {"label": "Gmail", "connected": True, "tools": []},
            "calendar": {"label": "Google Calendar", "connected": True, "tools": []},
        }

    return {
        "workspace": {
            "mode": settings.workspace_mode,
            "transport": settings.workspace_transport,
            "mode_label": ctx.gateway.mode_label,
            "transport_label": ctx.gateway.transport_label,
            "owner_name": settings.owner_name,
            "owner_email": str(profile.get("email") or settings.owner_email),
            "timezone": settings.timezone,
            "engine": ctx.engine.name,
            "llm_mode": settings.resolved_llm_provider,
            "now": now.isoformat(),
            "local_date": today,
            "date_label": f"{local_now.strftime('%A')}, {local_now.day} {local_now.strftime('%B %Y')}",
            "app_version": __version__,
            "scheduler": {
                "enabled": settings.scheduler_enabled,
                "hour": settings.digest_hour,
                "minute": settings.digest_minute,
            },
            "digest_window_hours": settings.digest_window_hours,
        },
        "stats": stats,
        "labels": labels,
        "emails": [email.model_dump(mode="json") for email in emails],
        "drafts": [draft.model_dump(mode="json") for draft in drafts],
        "digest": digest,
        "calendar": {
            "date": today,
            "timezone": settings.timezone,
            "events": events,
        },
        "activity": ctx.store.list_activity(limit=12),
        "connections": connections,
    }


def create_app(
    settings: Settings | None = None,
    *,
    gateway: WorkspaceGateway | None = None,
    engine: TriageEngine | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    now_fn = now_fn or (lambda: datetime.now(timezone.utc))

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        settings.ensure_dirs()
        store = Store(settings.db_path)
        active_gateway = gateway if gateway is not None else await create_gateway(settings, start=False)
        try:
            await active_gateway.start()
        except Exception:
            await active_gateway.close()
            raise
        active_engine = engine or build_engine(settings)
        triage = TriageService(
            settings=settings,
            store=store,
            gateway=active_gateway,
            engine=active_engine,
            now_fn=now_fn,
        )
        digest = DigestService(
            settings=settings,
            store=store,
            gateway=active_gateway,
            now_fn=now_fn,
        )
        scheduler = DigestScheduler(
            settings=settings,
            digest_service=digest,
            store=store,
            now_fn=now_fn,
        )
        ctx = AppContext(
            settings=settings,
            store=store,
            gateway=active_gateway,
            engine=active_engine,
            triage=triage,
            digest=digest,
            scheduler=scheduler,
            now_fn=now_fn,
            action_lock=asyncio.Lock(),
        )
        application.state.ctx = ctx
        if settings.scheduler_enabled:
            ctx.scheduler_task = asyncio.create_task(scheduler.run_forever(), name="inboxpilot-digest-scheduler")
        try:
            yield
        finally:
            if ctx.scheduler_task is not None:
                ctx.scheduler_task.cancel()
                try:
                    await ctx.scheduler_task
                except (asyncio.CancelledError, Exception):
                    pass
            await active_gateway.close()

    app = FastAPI(
        title="InboxPilot",
        version=__version__,
        description="Email triage, routine reply drafts and morning digest with Gmail + Calendar MCP servers.",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def dashboard_request_guard(request: Request, call_next: Any) -> Any:
        # Mutating API calls must carry a custom header. Cross-site HTML forms
        # cannot add it, and cross-origin fetch would need a CORS preflight
        # that this local-only server never grants.
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path.startswith("/api/"):
            if request.headers.get("x-inboxpilot-request") != "1":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Missing X-InboxPilot-Request header."},
                )
        return await call_next(request)

    @app.exception_handler(WorkspaceError)
    async def workspace_error_handler(request: Request, exc: WorkspaceError) -> JSONResponse:
        logger.warning("Workspace error on %s: %s", request.url.path, exc)
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(DraftStateError)
    async def draft_state_handler(request: Request, exc: DraftStateError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(LookupError)
    async def not_found_handler(request: Request, exc: LookupError) -> JSONResponse:
        message = str(exc) or "Not found."
        if isinstance(exc, KeyError):
            message = "Not found."
        return JSONResponse(status_code=404, content={"detail": message})

    @app.exception_handler(ValueError)
    async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {"msg": "Invalid request."}
        location = ".".join(str(part) for part in first.get("loc", []) if part not in {"body", "query"})
        detail = f"{location}: {first.get('msg', 'Invalid value')}" if location else str(first.get("msg", "Invalid request."))
        return JSONResponse(status_code=422, content={"detail": detail})

    def ctx_of(request: Request) -> AppContext:
        ctx = getattr(request.app.state, "ctx", None)
        if ctx is None:  # pragma: no cover - lifespan should always have run
            raise HTTPException(status_code=503, detail="InboxPilot is still starting.")
        return ctx

    # ------------------------------------------------------------------ pages
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> FileResponse:
        return FileResponse(WEB_DIR / "favicon.svg", media_type="image/svg+xml")

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    # -------------------------------------------------------------------- API
    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        ctx = ctx_of(request)
        return {
            "status": "ok",
            "version": __version__,
            "workspace_mode": ctx.settings.workspace_mode,
            "workspace_transport": ctx.settings.workspace_transport,
            "engine": ctx.engine.name,
        }

    @app.get("/api/dashboard")
    async def dashboard(request: Request) -> dict[str, Any]:
        ctx = ctx_of(request)
        return await build_dashboard(ctx)

    @app.post("/api/triage/run")
    async def triage_run(request: Request, body: RunRequest | None = None) -> dict[str, Any]:
        ctx = ctx_of(request)
        limit = body.limit if body is not None else ctx.settings.gmail_fetch_limit
        async with ctx.action_lock:
            result = await ctx.triage.run(limit=limit)
            dashboard_payload = await build_dashboard(ctx)
        return {
            "ok": True,
            "result": result.model_dump(mode="json"),
            "dashboard": dashboard_payload,
        }

    @app.get("/api/emails")
    async def list_emails(
        request: Request,
        label: str | None = Query(default=None),
        needs_human: bool | None = Query(default=None),
        search: str | None = Query(default=None, max_length=120),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        ctx = ctx_of(request)
        if label and label not in LABEL_NAMES:
            raise HTTPException(status_code=422, detail=f"Unknown label: {label}")
        emails = ctx.store.list_emails(limit=limit, label=label, needs_human=needs_human, search=search)
        return {"emails": [email.model_dump(mode="json") for email in emails]}

    @app.get("/api/drafts")
    async def list_drafts(
        request: Request,
        status: str = Query(default="all", pattern="^(all|pending|sent|rejected)$"),
    ) -> dict[str, Any]:
        ctx = ctx_of(request)
        drafts = ctx.store.list_drafts(status=None if status == "all" else status, limit=200)
        return {"drafts": [draft.model_dump(mode="json") for draft in drafts]}

    @app.get("/api/drafts/{draft_id}")
    async def get_draft(request: Request, draft_id: str) -> dict[str, Any]:
        ctx = ctx_of(request)
        draft = ctx.store.get_draft(draft_id)
        if draft is None:
            raise LookupError("Draft not found.")
        return {"draft": draft.model_dump(mode="json")}

    @app.patch("/api/drafts/{draft_id}")
    async def edit_draft(request: Request, draft_id: str, body: DraftUpdateRequest) -> dict[str, Any]:
        ctx = ctx_of(request)
        if body.subject is None and body.body is None:
            raise ValueError("Provide a subject and/or body to update.")
        async with ctx.action_lock:
            updated = await ctx.triage.update_draft(draft_id, subject=body.subject, body=body.body)
            dashboard_payload = await build_dashboard(ctx)
        return {
            "ok": True,
            "draft": updated.model_dump(mode="json"),
            "dashboard": dashboard_payload,
        }

    @app.post("/api/drafts/{draft_id}/approve")
    async def approve_draft(request: Request, draft_id: str) -> dict[str, Any]:
        ctx = ctx_of(request)
        async with ctx.action_lock:
            updated = await ctx.triage.approve_draft(draft_id)
            dashboard_payload = await build_dashboard(ctx)
        return {
            "ok": True,
            "sent": True,
            "draft": updated.model_dump(mode="json"),
            "dashboard": dashboard_payload,
        }

    @app.post("/api/drafts/{draft_id}/reject")
    async def reject_draft(request: Request, draft_id: str) -> dict[str, Any]:
        ctx = ctx_of(request)
        async with ctx.action_lock:
            updated = await ctx.triage.reject_draft(draft_id)
            dashboard_payload = await build_dashboard(ctx)
        return {
            "ok": True,
            "draft": updated.model_dump(mode="json"),
            "dashboard": dashboard_payload,
        }

    @app.post("/api/digest/send")
    async def send_digest(request: Request, body: DigestSendRequest | None = None) -> dict[str, Any]:
        ctx = ctx_of(request)
        force = bool(body.force) if body is not None else False
        async with ctx.action_lock:
            record, sent_now = await ctx.digest.send(force=force)
            dashboard_payload = await build_dashboard(ctx)
        return {
            "ok": True,
            "sent": sent_now,
            "already_sent": not sent_now,
            "digest": {
                "id": record.id,
                "subject": record.subject,
                "for_date": record.for_date,
                "sent_at": record.sent_at.isoformat() if record.sent_at else None,
                "email_count": record.email_count,
            },
            "dashboard": dashboard_payload,
        }

    @app.get("/api/digest/latest")
    async def latest_digest(request: Request) -> dict[str, Any]:
        ctx = ctx_of(request)
        record = ctx.store.latest_sent_digest()
        if record is None:
            raise LookupError("No digest has been sent yet.")
        return {"digest": _digest_payload(record, sent=True)}

    return app


app = create_app()
