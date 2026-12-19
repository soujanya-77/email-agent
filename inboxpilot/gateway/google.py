"""Live Google integrations: Gmail API and Google Calendar API.

OAuth is handled once by `authenticate(settings)`. After that the backend
refreshes its own token and is safe to use from the REST gateway or from the
bundled Gmail / Calendar MCP servers (WORKSPACE_MODE=google).
"""

from __future__ import annotations

import asyncio
import base64
import html as html_lib
import re
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.message import EmailMessage as MimeEmailMessage
from email.utils import formatdate, getaddresses, make_msgid, parseaddr
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from ..models import EmailMessage
from ..taxonomy import LABEL_NAMES
from .base import WorkspaceError, WorkspaceGateway

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/userinfo.email",
]

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


# ---------------------------------------------------------------------------
# Small, unit-testable helpers
# ---------------------------------------------------------------------------


def _lazy_google():
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError
    except ImportError as exc:  # pragma: no cover - requirements install these
        raise WorkspaceError(
            "Google API libraries are not installed. Run `pip install -r requirements.txt`."
        ) from exc
    return Request, Credentials, InstalledAppFlow, build, HttpError


def sanitize_header(value: str, fallback: str = "") -> str:
    """Remove CR/LF and collapse whitespace so user text cannot inject headers."""
    cleaned = re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    return cleaned[:500] if cleaned else fallback


def validate_email_address(address: str) -> str:
    cleaned = sanitize_header(address)
    _, parsed = parseaddr(cleaned)
    if not parsed or not _EMAIL_RE.match(parsed) or parsed != cleaned:
        raise WorkspaceError(f"Invalid recipient email address: {address!r}")
    return parsed


def encode_raw(message: MimeEmailMessage) -> str:
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def _utf8_subject(subject: str) -> str:
    cleaned = sanitize_header(subject, "(no subject)")
    try:
        cleaned.encode("ascii")
        return cleaned
    except UnicodeEncodeError:
        from email.header import Header

        return Header(cleaned, "utf-8").encode()


def build_reply_mime(
    *,
    to_email: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    references: str | None = None,
    from_email: str | None = None,
) -> MimeEmailMessage:
    """Build a plain-text reply that threads correctly in Gmail."""
    recipient = validate_email_address(to_email)
    msg = MimeEmailMessage()
    if from_email:
        msg["From"] = validate_email_address(from_email)
    msg["To"] = recipient
    msg["Subject"] = _utf8_subject(subject)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="inboxpilot.local")
    if in_reply_to:
        clean_id = sanitize_header(in_reply_to)
        msg["In-Reply-To"] = clean_id
        msg["References"] = sanitize_header(references or clean_id)
    msg.set_content(str(body or "").strip() + "\n", subtype="plain", charset="utf-8")
    return msg


def build_digest_mime(
    *,
    to_email: str,
    subject: str,
    html: str,
    text: str,
    from_email: str | None = None,
) -> MimeEmailMessage:
    recipient = validate_email_address(to_email)
    msg = MimeEmailMessage()
    if from_email:
        msg["From"] = validate_email_address(from_email)
    msg["To"] = recipient
    msg["Subject"] = _utf8_subject(subject)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="inboxpilot.local")
    msg.set_content(str(text or "").strip() + "\n", subtype="plain", charset="utf-8")
    msg.add_alternative(str(html or ""), subtype="html", charset="utf-8")
    return msg


class _TextExtractor(HTMLParser):
    _BLOCK_TAGS = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "head"}:
            self._skip_depth += 1
        elif tag in self._BLOCK_TAGS and not self._skip_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "head"} and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self._BLOCK_TAGS and not self._skip_depth:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(value: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(value or "")
        parser.close()
    except Exception:
        return html_lib.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def _decode_b64(data: str) -> bytes:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def decode_header_value(value: str) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _collect_bodies(payload: dict[str, Any]) -> tuple[list[str], list[str]]:
    plain: list[str] = []
    html: list[str] = []
    if not payload:
        return plain, html
    mime = str(payload.get("mimeType") or "")
    filename = str(payload.get("filename") or "")
    body = payload.get("body") or {}
    data = body.get("data")
    if data and not filename:
        try:
            raw = _decode_b64(data)
            charset = "utf-8"
            for header in payload.get("headers") or []:
                if str(header.get("name", "")).lower() == "content-type":
                    match = re.search(r"charset=\"?([A-Za-z0-9_\-]+)", str(header.get("value", "")))
                    if match:
                        charset = match.group(1)
            text = raw.decode(charset, errors="replace")
            if mime == "text/plain":
                plain.append(text)
            elif mime == "text/html":
                html.append(text)
        except Exception:
            pass
    for part in payload.get("parts") or []:
        sub_plain, sub_html = _collect_bodies(part)
        plain.extend(sub_plain)
        html.extend(sub_html)
    return plain, html


def parse_gmail_message(raw: dict[str, Any], *, max_body_chars: int = 12000) -> EmailMessage:
    """Convert a Gmail `users.messages.get(format=full)` payload into EmailMessage."""
    payload = raw.get("payload") or {}
    headers: dict[str, str] = {}
    for header in payload.get("headers") or []:
        name = str(header.get("name", "")).lower()
        if name and name not in headers:
            headers[name] = str(header.get("value", ""))

    from_name, from_email = parseaddr(headers.get("from", ""))
    from_name = decode_header_value(from_name).strip()
    if not from_email:
        from_email = "unknown@example.com"
    if not from_name:
        from_name = from_email.split("@")[0]

    subject = decode_header_value(headers.get("subject", "")).strip() or "(no subject)"
    plain_parts, html_parts = _collect_bodies(payload)
    body = "\n".join(part.strip() for part in plain_parts if part.strip())
    if not body and html_parts:
        body = html_to_text("\n".join(html_parts))
    if not body:
        body = str(raw.get("snippet") or "").strip()
    body = re.sub(r"\n{3,}", "\n\n", body)[:max_body_chars].strip()

    message_id_header = headers.get("message-id", "").strip()
    try:
        received = datetime.fromtimestamp(int(raw.get("internalDate", 0)) / 1000, tz=timezone.utc)
    except (ValueError, TypeError, OSError):
        received = datetime.now(timezone.utc)

    return EmailMessage(
        id=str(raw.get("id") or ""),
        thread_id=str(raw.get("threadId") or ""),
        sender_name=from_name,
        sender_email=from_email.strip().lower(),
        recipient=headers.get("to", "").strip(),
        subject=subject,
        body=body,
        snippet=str(raw.get("snippet") or body[:160]).strip(),
        received_at=received,
        source="gmail",
    )


def parse_calendar_event(item: dict[str, Any]) -> dict[str, Any] | None:
    if str(item.get("status") or "confirmed") == "cancelled":
        return None
    start_raw = item.get("start") or {}
    end_raw = item.get("end") or {}
    start = start_raw.get("dateTime") or start_raw.get("date")
    end = end_raw.get("dateTime") or end_raw.get("date")
    if not start or not end:
        return None
    return {
        "id": str(item.get("id") or ""),
        "title": str(item.get("summary") or "(no title)"),
        "start": str(start),
        "end": str(end),
        "location": str(item.get("location") or ""),
        "calendar": "primary",
        "all_day": "date" in start_raw and "dateTime" not in start_raw,
        "status": str(item.get("status") or "confirmed"),
        "html_link": str(item.get("htmlLink") or ""),
    }


# ---------------------------------------------------------------------------
# OAuth + raw API backends
# ---------------------------------------------------------------------------


def authenticate(settings: Any) -> dict[str, Any]:
    """Run the installed-app OAuth flow and save the refresh token."""
    Request, Credentials, InstalledAppFlow, build, HttpError = _lazy_google()
    creds_path = Path(settings.google_credentials_file)
    token_path = Path(settings.google_token_file)
    if not creds_path.exists():
        raise WorkspaceError(
            f"Google OAuth client file not found at {creds_path}. Download a Desktop app "
            "OAuth client JSON from Google Cloud Console and save it there."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), GMAIL_SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(creds.to_json(), encoding="utf-8")
    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    profile = service.users().getProfile(userId="me").execute()
    return {"email": profile.get("emailAddress", ""), "name": settings.owner_name}


class _GoogleBase:
    def __init__(self, settings: Any):
        self.settings = settings
        self._credentials: Any = None
        self._service: Any = None

    def _load_credentials(self) -> Any:
        Request, Credentials, InstalledAppFlow, build, HttpError = _lazy_google()
        if self._credentials is not None and self._credentials.valid:
            return self._credentials
        token_path = Path(self.settings.google_token_file)
        creds = None
        if token_path.exists():
            try:
                creds = Credentials.from_authorized_user_file(str(token_path), GMAIL_SCOPES)
            except Exception:
                creds = None
        if creds is not None:
            granted = set(getattr(creds, "scopes", None) or [])
            missing = [scope for scope in GMAIL_SCOPES if scope not in granted]
            if missing:
                creds = None
        if creds is not None and not creds.valid:
            if creds.expired and creds.refresh_token:
                try:
                    creds.refresh(Request())
                except Exception as exc:
                    raise WorkspaceError(
                        f"Google OAuth token refresh failed ({exc}). Re-run `python -m inboxpilot auth`."
                    ) from exc
            else:
                creds = None
        if creds is None or not creds.valid:
            raise WorkspaceError(
                "Google account is not connected. Run `python -m inboxpilot auth` first."
            )
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(creds.to_json(), encoding="utf-8")
        self._credentials = creds
        return creds

    def _save_credentials(self) -> None:
        if self._credentials is not None:
            Path(self.settings.google_token_file).write_text(self._credentials.to_json(), encoding="utf-8")


def _http_error_message(exc: Exception) -> str:
    content = getattr(exc, "content", b"")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")
    text = str(content or exc)
    try:
        import json

        data = json.loads(text)
        error = data.get("error", data)
        if isinstance(error, dict):
            return str(error.get("message") or error)
    except Exception:
        pass
    return re.sub(r"\s+", " ", text)[:300]


class GmailRestBackend(_GoogleBase):
    def _get_service(self) -> Any:
        if self._service is None:
            _, _, _, build, _ = _lazy_google()
            self._service = build("gmail", "v1", credentials=self._load_credentials(), cache_discovery=False)
        return self._service

    def _call(self, context: str, fn: Any) -> Any:
        _, _, _, _, HttpError = _lazy_google()
        try:
            return fn()
        except HttpError as exc:
            raise WorkspaceError(f"{context}: {_http_error_message(exc)}") from exc
        except WorkspaceError:
            raise
        except Exception as exc:
            raise WorkspaceError(f"{context}: {exc}") from exc

    def get_profile(self) -> dict[str, str]:
        service = self._get_service()
        data = self._call("Gmail profile", lambda: service.users().getProfile(userId="me").execute())
        return {"email": str(data.get("emailAddress") or ""), "name": self.settings.owner_name}

    def list_messages(self, limit: int = 50) -> list[dict[str, Any]]:
        service = self._get_service()
        count = max(1, min(int(limit), 500))
        listing = self._call(
            "Gmail message list",
            lambda: service.users().messages().list(userId="me", labelIds=["INBOX"], maxResults=count).execute(),
        )
        result: list[dict[str, Any]] = []
        for item in listing.get("messages") or []:
            message_id = item.get("id")
            if not message_id:
                continue
            raw = self._call(
                "Gmail message fetch",
                lambda mid=message_id: service.users().messages().get(userId="me", id=mid, format="full").execute(),
            )
            result.append(parse_gmail_message(raw, max_body_chars=self.settings.max_body_chars).model_dump(mode="json"))
        return result

    def _label_id(self, label: str) -> str:
        service = self._get_service()
        full_name = f"{self.settings.gmail_label_prefix}/{label}" if self.settings.gmail_label_prefix else label
        current = self._call(
            "Gmail label list",
            lambda: service.users().labels().list(userId="me").execute(),
        )
        for item in current.get("labels") or []:
            if item.get("name") == full_name:
                return str(item["id"])
        created = self._call(
            "Gmail label create",
            lambda: service.users()
            .labels()
            .create(
                userId="me",
                body={
                    "name": full_name,
                    "labelListVisibility": "labelShow",
                    "messageListVisibility": "show",
                    "type": "user",
                },
            )
            .execute(),
        )
        return str(created["id"])

    def apply_label(self, message_id: str, label: str) -> None:
        if label not in LABEL_NAMES:
            raise WorkspaceError(f"Unknown label: {label}")
        service = self._get_service()
        label_id = self._label_id(label)
        self._call(
            "Gmail label apply",
            lambda: service.users()
            .messages()
            .modify(userId="me", id=message_id, body={"addLabelIds": [label_id]})
            .execute(),
        )

    def create_draft(self, *, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> str:
        service = self._get_service()
        mime = build_reply_mime(to_email=to_email, subject=subject, body=body, in_reply_to=message_id)
        payload: dict[str, Any] = {"message": {"raw": encode_raw(mime)}}
        if thread_id:
            payload["message"]["threadId"] = thread_id
        result = self._call("Gmail draft create", lambda: service.users().drafts().create(userId="me", body=payload).execute())
        draft_id = str(result.get("id") or "")
        if not draft_id:
            raise WorkspaceError("Gmail did not return a draft id.")
        return draft_id

    def update_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> None:
        service = self._get_service()
        mime = build_reply_mime(to_email=to_email, subject=subject, body=body, in_reply_to=message_id)
        message: dict[str, Any] = {"raw": encode_raw(mime)}
        if thread_id:
            message["threadId"] = thread_id
        self._call(
            "Gmail draft update",
            lambda: service.users().drafts().update(userId="me", draftId=draft_id, body={"message": message}).execute(),
        )

    def send_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> dict[str, Any]:
        service = self._get_service()
        _, _, _, _, HttpError = _lazy_google()
        mime = build_reply_mime(to_email=to_email, subject=subject, body=body, in_reply_to=message_id)
        raw = encode_raw(mime)
        # Sync dashboard edits into the provider draft, then send that draft.
        try:
            message: dict[str, Any] = {"raw": raw}
            if thread_id:
                message["threadId"] = thread_id
            service.users().drafts().update(userId="me", draftId=draft_id, body={"message": message}).execute()
            result = service.users().drafts().send(userId="me", body={"id": draft_id}).execute()
            return result
        except HttpError as exc:
            if getattr(exc, "status_code", None) not in {404, 400} and "not found" not in str(exc).lower():
                raise WorkspaceError(f"Gmail draft send: {_http_error_message(exc)}") from exc
        # The provider draft may have been deleted from Gmail; send directly in-thread.
        payload: dict[str, Any] = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        result = self._call("Gmail send", lambda: service.users().messages().send(userId="me", body=payload).execute())
        return result

    def delete_draft(self, draft_id: str) -> None:
        service = self._get_service()
        _, _, _, _, HttpError = _lazy_google()
        try:
            service.users().drafts().delete(userId="me", id=draft_id).execute()
        except HttpError as exc:
            if getattr(exc, "status_code", None) == 404:
                return
            raise WorkspaceError(f"Gmail draft delete: {_http_error_message(exc)}") from exc

    def send_digest(self, *, subject: str, html: str, text: str) -> dict[str, Any]:
        service = self._get_service()
        profile = self.get_profile()
        mime = build_digest_mime(to_email=profile["email"], subject=subject, html=html, text=text)
        return self._call(
            "Gmail digest send",
            lambda: service.users().messages().send(userId="me", body={"raw": encode_raw(mime)}).execute(),
        )


class CalendarRestBackend(_GoogleBase):
    def _get_service(self) -> Any:
        if self._service is None:
            _, _, _, build, _ = _lazy_google()
            self._service = build(
                "calendar", "v3", credentials=self._load_credentials(), cache_discovery=False
            )
        return self._service

    def list_events(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        service = self._get_service()
        _, _, _, _, HttpError = _lazy_google()
        try:
            start = datetime.fromisoformat(start_iso.replace("Z", "+00:00")).astimezone(timezone.utc)
            end = datetime.fromisoformat(end_iso.replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError as exc:
            raise WorkspaceError(f"Invalid calendar window: {exc}") from exc
        try:
            response = (
                service.events()
                .list(
                    calendarId=self.settings.google_calendar_id,
                    timeMin=start.isoformat().replace("+00:00", "Z"),
                    timeMax=end.isoformat().replace("+00:00", "Z"),
                    singleEvents=True,
                    orderBy="startTime",
                    maxResults=250,
                )
                .execute()
            )
        except HttpError as exc:
            raise WorkspaceError(f"Calendar event list: {_http_error_message(exc)}") from exc
        events: list[dict[str, Any]] = []
        for item in response.get("items") or []:
            parsed = parse_calendar_event(item)
            if parsed is not None:
                events.append(parsed)
        return events


class GoogleWorkspaceGateway(WorkspaceGateway):
    """In-process gateway that calls the Gmail and Calendar REST backends."""

    mode_label = "Google account"
    transport_label = "REST (Gmail API + Calendar API)"

    def __init__(self, settings: Any):
        self.settings = settings
        self.gmail = GmailRestBackend(settings)
        self.calendar = CalendarRestBackend(settings)
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        # Fail at startup with an actionable message when OAuth is missing.
        await asyncio.to_thread(self.gmail.get_profile)

    async def fetch_emails(self, limit: int = 50) -> list[EmailMessage]:
        async with self._lock:
            raw = await asyncio.to_thread(self.gmail.list_messages, limit)
        return [EmailMessage.model_validate(item) for item in raw]

    async def apply_label(self, message_id: str, label: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self.gmail.apply_label, message_id, label)

    async def create_draft(self, *, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> str:
        async with self._lock:
            return await asyncio.to_thread(
                self.gmail.create_draft,
                message_id=message_id,
                thread_id=thread_id,
                to_email=to_email,
                subject=subject,
                body=body,
            )

    async def update_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> None:
        async with self._lock:
            await asyncio.to_thread(
                self.gmail.update_draft,
                draft_id=draft_id,
                message_id=message_id,
                thread_id=thread_id,
                to_email=to_email,
                subject=subject,
                body=body,
            )

    async def send_draft(self, *, draft_id: str, message_id: str, thread_id: str, to_email: str, subject: str, body: str) -> str:
        async with self._lock:
            result = await asyncio.to_thread(
                self.gmail.send_draft,
                draft_id=draft_id,
                message_id=message_id,
                thread_id=thread_id,
                to_email=to_email,
                subject=subject,
                body=body,
            )
        return str(result.get("id") or "")

    async def delete_draft(self, draft_id: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self.gmail.delete_draft, draft_id)

    async def send_digest(self, *, subject: str, html: str, text: str) -> str:
        async with self._lock:
            result = await asyncio.to_thread(self.gmail.send_digest, subject=subject, html=html, text=text)
        return str(result.get("id") or "")

    async def list_events(self, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
        async with self._lock:
            return await asyncio.to_thread(self.calendar.list_events, start_iso, end_iso)

    async def profile(self) -> dict[str, str]:
        async with self._lock:
            return await asyncio.to_thread(self.gmail.get_profile)
