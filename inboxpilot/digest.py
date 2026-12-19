"""Morning digest builder and sender."""

from __future__ import annotations

import html
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .config import Settings
from .gateway.base import WorkspaceError, WorkspaceGateway
from .models import DigestRecord, DraftRecord, EmailMessage
from .scheduling import get_tz, local_day_bounds
from .store import Store
from .taxonomy import LABEL_BY_NAME, LABEL_NAMES

LABEL_CHIP_COLORS: dict[str, tuple[str, str]] = {
    spec.name: (spec.color, spec.tint) for spec in LABEL_BY_NAME.values()
}


def _esc(value: object) -> str:
    return html.escape(str(value or ""), quote=True)


def _short(text: str, limit: int) -> str:
    clean = " ".join((text or "").split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def _fmt_date(local_now: datetime) -> str:
    return f"{local_now.strftime('%A')}, {local_now.day} {local_now.strftime('%B %Y')}"


def _fmt_short_date(local_now: datetime) -> str:
    return f"{local_now.strftime('%a')}, {local_now.day} {local_now.strftime('%b')}"


def _fmt_time(value: str | datetime, tz_name: str) -> str:
    tz = get_tz(tz_name)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return str(value)
    else:
        dt = value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    local = dt.astimezone(tz)
    return local.strftime("%I:%M %p").lstrip("0")


def _event_time(event: dict[str, Any], tz_name: str) -> str:
    if event.get("all_day"):
        return "All day"
    start = _fmt_time(str(event.get("start") or ""), tz_name)
    end = _fmt_time(str(event.get("end") or ""), tz_name)
    return f"{start} – {end}"


class DigestService:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        gateway: WorkspaceGateway,
        now_fn: Callable[[], datetime] | None = None,
    ):
        self.settings = settings
        self.store = store
        self.gateway = gateway
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    @property
    def dashboard_url(self) -> str:
        host = self.settings.host if self.settings.host not in {"0.0.0.0", "::"} else "127.0.0.1"
        return f"http://{host}:{self.settings.port}"

    def _emails_in_window(self, now: datetime) -> list[EmailMessage]:
        start = now - timedelta(hours=self.settings.digest_window_hours)
        # list_emails returns newest first; include everything already processed.
        candidates = self.store.list_emails(limit=500)
        window: list[EmailMessage] = []
        for email in candidates:
            if email.processed_at is None:
                continue
            if start <= email.received_at <= now + timedelta(minutes=1):
                window.append(email)
        return window

    async def build(
        self,
        *,
        now: datetime | None = None,
        events_today: list[dict[str, Any]] | None = None,
    ) -> DigestRecord:
        now = now or self._now()
        tz = get_tz(self.settings.timezone)
        local_now = now.astimezone(tz)
        day_start, day_end = local_day_bounds(local_now, self.settings.timezone)

        if events_today is None:
            events_today = await self.gateway.list_events(day_start.isoformat(), day_end.isoformat())
        events = sorted(events_today, key=lambda e: str(e.get("start") or ""))

        window = self._emails_in_window(now)
        window_ids = {e.id for e in window}
        attention = sorted(
            [e for e in window if e.needs_human],
            key=lambda e: (0 if e.priority == "high" else 1, -e.received_at.timestamp()),
        )
        handled = [e for e in window if e.label and not e.needs_human]
        drafts = self.store.list_drafts(limit=200)
        pending = [d for d in drafts if d.status == "pending"]
        sent_today = [d for d in drafts if d.status == "sent" and d.sent_at is not None and d.sent_at.astimezone(tz).date() == local_now.date()]
        pending_in_window = [d for d in pending if d.email_id in window_ids]

        counts: dict[str, int] = {}
        handled_counts: dict[str, int] = {}
        for email in window:
            if email.label:
                counts[email.label] = counts.get(email.label, 0) + 1
        for email in handled:
            if email.label:
                handled_counts[email.label] = handled_counts.get(email.label, 0) + 1

        for_date = local_now.date().isoformat()
        attention_count = len(attention)
        if attention_count or pending:
            parts = []
            if attention_count:
                parts.append(f"{attention_count} need{'s' if attention_count == 1 else ''} you")
            if pending:
                parts.append(f"{len(pending)} draft{'s' if len(pending) != 1 else ''} ready")
            subject = f"Morning Digest · {_fmt_short_date(local_now)} · " + ", ".join(parts)
        else:
            subject = f"Morning Digest · {_fmt_short_date(local_now)} · inbox under control"

        context = {
            "local_now": local_now,
            "for_date": for_date,
            "window_hours": self.settings.digest_window_hours,
            "window": window,
            "attention": attention,
            "handled": handled,
            "pending": pending,
            "pending_in_window": pending_in_window,
            "sent_today": sent_today,
            "events": events,
            "counts": counts,
            "handled_counts": handled_counts,
            "attention_count": attention_count,
            "owner_name": self.settings.owner_name,
            "dashboard_url": self.dashboard_url,
        }
        html_body = self._render_html(subject=subject, **context)
        text_body = self._render_text(subject=subject, **context)
        return DigestRecord(
            id=f"digest-{for_date}-{uuid.uuid4().hex[:8]}",
            for_date=for_date,
            subject=subject,
            html=html_body,
            text=text_body,
            status="preview",
            created_at=now,
            email_count=len(window),
        )

    # ------------------------------------------------------------------ send
    async def send(self, *, force: bool = False, now: datetime | None = None) -> tuple[DigestRecord, bool]:
        """Send today's digest to the owner. Returns (record, sent_now)."""
        now = now or self._now()
        tz = get_tz(self.settings.timezone)
        for_date = now.astimezone(tz).date().isoformat()
        existing = self.store.get_sent_digest_for_date(for_date)
        if existing is not None and not force:
            return existing, False

        record = await self.build(now=now)
        try:
            provider_message_id = await self.gateway.send_digest(
                subject=record.subject, html=record.html, text=record.text
            )
        except WorkspaceError as exc:
            failed = record.model_copy(update={"status": "failed", "error": str(exc)[:500]})
            self.store.save_digest(failed)
            self.store.add_activity(
                "digest_failed",
                f"Morning digest could not be sent: {_short(str(exc), 110)}",
                ref_id=failed.id,
                at=now,
            )
            raise

        sent = record.model_copy(
            update={
                "status": "sent",
                "sent_at": now,
                "provider_message_id": provider_message_id,
                "error": None,
            }
        )
        self.store.save_digest(sent)
        pending_count = len(self.store.list_drafts(status="pending", limit=500))
        self.store.add_activity(
            "digest_sent",
            f"Morning digest sent to {self.settings.owner_email} — {sent.email_count} emails summarized, "
            f"{pending_count} drafts waiting for approval.",
            ref_id=sent.id,
            at=now,
        )
        return sent, True

    # ------------------------------------------------------------------ HTML
    def _render_html(self, **ctx: Any) -> str:
        cfg = self.settings
        local_now: datetime = ctx["local_now"]
        window: list[EmailMessage] = ctx["window"]
        attention: list[EmailMessage] = ctx["attention"]
        handled: list[EmailMessage] = ctx["handled"]
        pending: list[DraftRecord] = ctx["pending"]
        events: list[dict[str, Any]] = ctx["events"]
        handled_counts: dict[str, int] = ctx["handled_counts"]
        owner = _esc(ctx["owner_name"])
        dashboard_url = _esc(ctx["dashboard_url"])
        subject = _esc(ctx["subject"])
        tz_name = cfg.timezone

        ink = "#172A3A"
        muted = "#62717F"
        line = "#E4DED2"
        cream = "#F6F3EC"
        accent = "#C2412D"
        teal = "#1B7A58"
        serif = "Georgia, 'Times New Roman', serif"
        sans = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"

        def chip(label: str) -> str:
            color, tint = LABEL_CHIP_COLORS.get(label, ("#526174", "#EBEFF4"))
            return (
                f'<span style="display:inline-block;padding:3px 9px;border-radius:999px;'
                f'background:{tint};color:{color};font:600 11px/1.4 {sans};letter-spacing:.02em;'
                f'white-space:nowrap;">{_esc(label)}</span>'
            )

        parts: list[str] = []
        parts.append(
            f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{subject}</title></head>"
            f'<body style="margin:0;padding:0;background:{cream};color:{ink};font-family:{sans};">'
            f'<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{_esc(ctx["subject"])} — {_esc(_short(", ".join(e.subject for e in attention[:3]) or "Your inbox at a glance", 120))}</div>'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{cream};padding:24px 12px;">'
            f'<tr><td align="center"><table role="presentation" width="640" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:640px;background:#FFFFFF;border:1px solid {line};border-radius:18px;overflow:hidden;">'
        )
        # Header
        parts.append(
            f'<tr><td style="background:{ink};padding:26px 30px 24px 30px;">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
            f'<td style="font:700 13px/1 {sans};color:#F6F3EC;letter-spacing:.16em;text-transform:uppercase;">InboxPilot</td>'
            f'<td align="right" style="font:500 12px/1 {sans};color:#B9C7D2;">{_esc(_fmt_short_date(local_now))}</td>'
            f"</tr></table>"
            f'<div style="margin-top:18px;font:400 31px/1.12 {serif};color:#FFFFFF;letter-spacing:-.01em;">Good morning, {owner}.</div>'
            f'<div style="margin-top:8px;font:400 14px/1.55 {sans};color:#C7D2DB;">Here is what arrived in the last {int(ctx["window_hours"])} hours and what is on your calendar today.</div>'
            f"</td></tr>"
        )
        # Stats strip
        stat_cells = [
            (str(len(window)), "emails reviewed"),
            (str(len(attention)), "need your attention"),
            (str(len(pending)), "drafts awaiting approval"),
            (str(len(events)), "events today"),
        ]
        parts.append(f'<tr><td style="padding:18px 22px 6px 22px;background:#FCFAF6;border-bottom:1px solid {line};">')
        parts.append(f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>')
        for index, (number, caption) in enumerate(stat_cells):
            pad = "0 8px" if index else "0 8px 0 4px"
            parts.append(
                f'<td width="25%" valign="top" style="padding:{pad};">'
                f'<div style="font:700 25px/1.1 {serif};color:{ink};">{_esc(number)}</div>'
                f'<div style="margin-top:4px;font:600 10px/1.35 {sans};color:{muted};text-transform:uppercase;letter-spacing:.07em;">{_esc(caption)}</div>'
                f"</td>"
            )
        parts.append("</tr></table></td></tr>")

        # Needs attention
        parts.append(f'<tr><td style="padding:24px 30px 4px 30px;">')
        parts.append(self._section_title("Needs your attention", str(len(attention)), accent))
        if attention:
            for email in attention[:8]:
                label = email.label or "Action Needed"
                priority_flag = (
                    f'<span style="display:inline-block;margin-left:6px;padding:2px 7px;border-radius:4px;background:#FBEAE5;color:{accent};font:700 10px/1.4 {sans};letter-spacing:.04em;text-transform:uppercase;">High</span>'
                    if email.priority == "high"
                    else ""
                )
                parts.append(
                    f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 12px 0;border-bottom:1px solid #F0ECE4;"><tr><td style="padding:0 0 12px 0;">'
                    f'<div style="margin-bottom:5px;">{chip(label)}{priority_flag}'
                    f'<span style="font:500 12px/1.4 {sans};color:{muted};">&nbsp; {_esc(_short(email.sender_name or email.sender_email, 34))}</span></div>'
                    f'<div style="font:700 15px/1.4 {sans};color:{ink};">{_esc(_short(email.subject, 96))}</div>'
                    f'<div style="margin-top:3px;font:400 13px/1.55 {sans};color:#435362;">{_esc(_short(email.summary or email.snippet, 185))}</div>'
                    f"</td></tr></table>"
                )
            if len(attention) > 8:
                parts.append(f'<div style="margin:2px 0 10px 0;font:500 12px/1.4 {sans};color:{muted};">+ {len(attention) - 8} more waiting in the dashboard.</div>')
        else:
            parts.append(f'<div style="padding:4px 0 10px 0;font:400 14px/1.55 {sans};color:{muted};">Nothing needs your attention from this batch. Enjoy the calm.</div>')
        parts.append("</td></tr>")

        # Drafts awaiting approval
        parts.append(f'<tr><td style="padding:14px 30px 4px 30px;">')
        parts.append(self._section_title("Drafts ready for your approval", str(len(pending)), teal))
        if pending:
            for draft in pending[:8]:
                note = f" · {_esc(_short(draft.calendar_note, 72))}" if draft.calendar_note else ""
                parts.append(
                    f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 10px 0;"><tr>'
                    f'<td width="24" valign="top" style="padding:2px 0 10px 0;font:700 13px/1.5 {sans};color:{teal};">&#9998;</td>'
                    f'<td style="padding:0 0 10px 0;border-bottom:1px solid #F0ECE4;">'
                    f'<div style="font:700 14px/1.45 {sans};color:{ink};">To {_esc(draft.to_name or draft.to_email)}: {_esc(_short(draft.subject, 76))}</div>'
                    f'<div style="margin-top:2px;font:400 12.5px/1.5 {sans};color:#435362;">{_esc(_short(draft.body, 142))}</div>'
                    f'<div style="margin-top:4px;font:500 11.5px/1.4 {sans};color:{muted};">{_esc(draft.calendar_note or "Ready to review")}</div>'
                    f"</td></tr></table>"
                )
            if len(pending) > 8:
                parts.append(f'<div style="margin:0 0 8px 0;font:500 12px/1.4 {sans};color:{muted};">+ {len(pending) - 8} more drafts in the dashboard.</div>')
            parts.append(
                f'<div style="margin:6px 0 12px 0;"><a href="{dashboard_url}" style="display:inline-block;padding:10px 18px;border-radius:10px;background:{ink};color:#FFFFFF;text-decoration:none;font:600 13px/1 {sans};">Review &amp; approve drafts &rarr;</a></div>'
            )
        else:
            parts.append(f'<div style="padding:4px 0 10px 0;font:400 14px/1.55 {sans};color:{muted};">No replies are waiting for approval.</div>')
        parts.append("</td></tr>")

        # Calendar
        parts.append(f'<tr><td style="padding:14px 30px 4px 30px;">')
        parts.append(self._section_title("On your calendar today", str(len(events)), "#2457C5"))
        if events:
            parts.append(f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 8px 0;">')
            for event in events[:8]:
                is_all_day = bool(event.get("all_day"))
                when = "All day" if is_all_day else _event_time(event, tz_name)
                parts.append(
                    f'<tr><td width="152" valign="top" style="padding:7px 10px 7px 0;border-bottom:1px solid #F0ECE4;font:600 12.5px/1.45 {sans};color:#2457C5;white-space:nowrap;">{_esc(when)}</td>'
                    f'<td style="padding:7px 0;border-bottom:1px solid #F0ECE4;font:500 13.5px/1.45 {sans};color:{ink};">{_esc(event.get("title") or "(no title)")}'
                    + (f'<span style="font:400 12px/1.45 {sans};color:{muted};"> · {_esc(_short(event.get("location") or "", 40))}</span>' if event.get("location") else "")
                    + "</td></tr>"
                )
            parts.append("</table>")
        else:
            parts.append(f'<div style="padding:4px 0 10px 0;font:400 14px/1.55 {sans};color:{muted};">No events on the calendar today.</div>')
        parts.append("</td></tr>")

        # Handled automatically
        parts.append(f'<tr><td style="padding:14px 30px 22px 30px;">')
        parts.append(self._section_title("Sorted for you", str(len(handled)), muted))
        if handled:
            label_order = [name for name in LABEL_NAMES if handled_counts.get(name)]
            summary_chips = " ".join(
                f'<span style="display:inline-block;margin:0 6px 6px 0;padding:4px 9px;border-radius:7px;background:#F6F3EC;color:{ink};font:600 11.5px/1.4 {sans};">{_esc(name)} × {handled_counts[name]}</span>'
                for name in label_order
            )
            parts.append(f'<div style="margin:2px 0 10px 0;">{summary_chips}</div>')
            for email in handled[:8]:
                parts.append(
                    f'<div style="padding:6px 0;border-bottom:1px solid #F0ECE4;font:400 12.5px/1.5 {sans};color:#435362;">'
                    f'{chip(email.label or "FYI")} <span style="color:{ink};font-weight:600;">{_esc(_short(email.subject, 72))}</span>'
                    f' <span style="color:{muted};">— {_esc(_short(email.summary or email.snippet, 96))}</span></div>'
                )
            if len(handled) > 8:
                parts.append(f'<div style="margin-top:8px;font:500 12px/1.4 {sans};color:{muted};">+ {len(handled) - 8} more already labeled and filed in your dashboard.</div>')
        else:
            parts.append(f'<div style="padding:4px 0 10px 0;font:400 14px/1.55 {sans};color:{muted};">No newsletters, receipts or automated notices in this batch.</div>')
        parts.append("</td></tr>")

        # Footer
        parts.append(
            f'<tr><td style="padding:16px 30px;background:#FCFAF6;border-top:1px solid {line};">'
            f'<div style="font:400 11.5px/1.6 {sans};color:{muted};">InboxPilot labels and summarizes mail, checks your calendar for meeting replies, and holds every draft for your approval. Labels and drafts were applied by the agent; no routine reply is sent without you.</div>'
            f'<div style="margin-top:6px;font:500 11px/1.5 {sans};color:#8B97A3;">{_esc(ctx["subject"])} · <a href="{dashboard_url}" style="color:{muted};text-decoration:underline;">Open dashboard</a></div>'
            f"</td></tr>"
        )
        parts.append("</table></td></tr></table></body></html>")
        return "".join(parts)

    @staticmethod
    def _section_title(title: str, count: str, accent: str) -> str:
        sans = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
        return (
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 10px 0;"><tr>'
            f'<td style="font:700 11.5px/1.4 {sans};color:{accent};letter-spacing:.1em;text-transform:uppercase;">{_esc(title)}</td>'
            f'<td align="right" style="font:600 11.5px/1.4 {sans};color:#8B97A3;">{_esc(count)}</td>'
            f"</tr></table>"
        )

    # ------------------------------------------------------------------ text
    def _render_text(self, **ctx: Any) -> str:
        local_now: datetime = ctx["local_now"]
        window: list[EmailMessage] = ctx["window"]
        attention: list[EmailMessage] = ctx["attention"]
        handled: list[EmailMessage] = ctx["handled"]
        pending: list[DraftRecord] = ctx["pending"]
        events: list[dict[str, Any]] = ctx["events"]
        tz_name = self.settings.timezone
        divider = "-" * 58

        lines: list[str] = []
        lines.append(f"MORNING DIGEST — {_fmt_date(local_now).upper()}")
        lines.append("")
        lines.append(f"Good morning, {ctx['owner_name']}.")
        lines.append(f"{len(window)} emails reviewed in the last {int(ctx['window_hours'])} hours.")
        lines.append("")
        lines.append(divider)
        lines.append(f"NEEDS YOUR ATTENTION ({len(attention)})")
        lines.append(divider)
        if attention:
            for email in attention[:8]:
                flag = " [HIGH]" if email.priority == "high" else ""
                lines.append(f"- [{email.label}]{flag} {email.sender_name or email.sender_email}: {email.subject}")
                lines.append(f"  {_short(email.summary or email.snippet, 190)}")
            if len(attention) > 8:
                lines.append(f"  + {len(attention) - 8} more in the dashboard")
        else:
            lines.append("Nothing needs your attention from this batch.")
        lines.append("")
        lines.append(divider)
        lines.append(f"DRAFTS READY FOR APPROVAL ({len(pending)})")
        lines.append(divider)
        if pending:
            for draft in pending[:8]:
                lines.append(f"- To {draft.to_name or draft.to_email}: {draft.subject}")
                lines.append(f"  {_short(draft.body, 150)}")
                if draft.calendar_note:
                    lines.append(f"  Calendar: {draft.calendar_note}")
            if len(pending) > 8:
                lines.append(f"  + {len(pending) - 8} more drafts")
            lines.append("")
            lines.append(f"Review and approve: {ctx['dashboard_url']}")
        else:
            lines.append("No drafts waiting for approval.")
        lines.append("")
        lines.append(divider)
        lines.append(f"ON YOUR CALENDAR TODAY ({len(events)})")
        lines.append(divider)
        if events:
            for event in events[:8]:
                when = "All day" if event.get("all_day") else _event_time(event, tz_name)
                place = f" — {event.get('location')}" if event.get("location") else ""
                lines.append(f"- {when}: {event.get('title') or '(no title)'}{place}")
        else:
            lines.append("No events today.")
        lines.append("")
        lines.append(divider)
        lines.append(f"SORTED FOR YOU ({len(handled)})")
        lines.append(divider)
        if handled:
            handled_counts: dict[str, int] = ctx["handled_counts"]
            lines.append(" · ".join(f"{name}: {handled_counts[name]}" for name in LABEL_NAMES if handled_counts.get(name)))
            for email in handled[:8]:
                lines.append(f"- [{email.label}] {email.subject} — {_short(email.summary or email.snippet, 120)}")
            if len(handled) > 8:
                lines.append(f"  + {len(handled) - 8} more already labeled in the dashboard")
        else:
            lines.append("Nothing else in this batch.")
        lines.append("")
        lines.append(divider)
        lines.append("InboxPilot labels and summarizes mail, checks your calendar for meeting replies,")
        lines.append("and holds every draft for your approval. No routine reply is sent without you.")
        lines.append(f"Dashboard: {ctx['dashboard_url']}")
        return "\n".join(lines) + "\n"
