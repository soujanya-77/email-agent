"""Google REST helpers: MIME building, header safety and Gmail parsing."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from email import message_from_string
from email.header import decode_header, make_header
from typing import Any

import pytest

from inboxpilot.config import Settings
from inboxpilot.gateway.base import WorkspaceError
from inboxpilot.gateway.google import (
    GMAIL_SCOPES,
    GmailRestBackend,
    build_digest_mime,
    build_reply_mime,
    decode_header_value,
    encode_raw,
    html_to_text,
    parse_calendar_event,
    parse_gmail_message,
    sanitize_header,
    validate_email_address,
)


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def test_sanitize_header_collapses_line_breaks():
    assert sanitize_header("Hello\r\nBcc: evil@example.com") == "Hello Bcc: evil@example.com"
    assert sanitize_header("  lots\t\tof   space  ") == "lots of space"
    assert sanitize_header("", "fallback") == "fallback"
    assert len(sanitize_header("x" * 600)) == 500


def test_validate_email_address():
    assert validate_email_address("arjun.mehta@example.com") == "arjun.mehta@example.com"
    for bad in ("", "not-an-email", "Name <a@b.com>", "a@b.com, c@d.com", "a@b.com\r\nBcc: c@d.com"):
        with pytest.raises(WorkspaceError, match="Invalid recipient"):
            validate_email_address(bad)


def test_build_reply_mime_is_plain_text_and_threaded():
    msg = build_reply_mime(
        to_email="arjun@example.com",
        subject="Re: Quick café sync",
        body="Hi Arjun,\n\nWorks for me.\n\nBest,\nSoujanya",
        in_reply_to="<abc123@mail.gmail.com>",
        references="<root@mail.gmail.com> <abc123@mail.gmail.com>",
        from_email="soujanya@example.com",
    )
    parsed = message_from_string(msg.as_string())
    assert parsed["To"] == "arjun@example.com"
    assert parsed["From"] == "soujanya@example.com"
    assert str(make_header(decode_header(parsed["Subject"]))) == "Re: Quick café sync"
    assert parsed["In-Reply-To"] == "<abc123@mail.gmail.com>"
    assert parsed["References"] == "<root@mail.gmail.com> <abc123@mail.gmail.com>"
    assert parsed.get_content_type() == "text/plain"
    assert "Works for me." in parsed.get_payload(decode=True).decode("utf-8")
    assert parsed["Bcc"] is None


def test_build_reply_mime_prevents_header_injection():
    msg = build_reply_mime(
        to_email="arjun@example.com",
        subject="Re: hello\r\nBcc: attacker@example.com",
        body="Body",
    )
    raw = msg.as_string()
    assert "\nBcc: attacker@example.com" not in raw
    parsed = message_from_string(raw)
    assert parsed["Bcc"] is None
    assert "attacker@example.com" in parsed["Subject"]


def test_build_digest_mime_is_multipart_alternative():
    msg = build_digest_mime(
        to_email="soujanya@example.com",
        subject="Morning Digest · Wed, 16 Dec",
        html="<html><body><h1>Good morning</h1></body></html>",
        text="Good morning",
    )
    parsed = message_from_string(msg.as_string())
    assert parsed.get_content_type() == "multipart/alternative"
    parts = {part.get_content_type(): part.get_payload(decode=True).decode("utf-8") for part in parsed.get_payload()}
    assert "Good morning" in parts["text/plain"]
    assert "<h1>Good morning</h1>" in parts["text/html"]


def test_encode_raw_round_trip():
    msg = build_reply_mime(to_email="arjun@example.com", subject="Re: test", body="Hello")
    encoded = encode_raw(msg)
    assert base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)) == msg.as_bytes()


def test_html_to_text_drops_scripts_and_keeps_structure():
    text = html_to_text(
        "<html><head><style>p{color:red}</style><script>alert('x')</script></head>"
        "<body><h1>Hello</h1><p>First&nbsp;line</p><p>Second line</p></body></html>"
    )
    assert "alert" not in text
    assert "color:red" not in text
    assert "Hello" in text
    assert "First\u00a0line" in text or "First line" in text
    assert "Second line" in text


def test_decode_header_value():
    assert decode_header_value("=?UTF-8?B?Q2Fmw6k=?=") == "Café"
    assert decode_header_value("Plain subject") == "Plain subject"


def test_parse_gmail_message_plain_text():
    raw = {
        "id": "msg-1",
        "threadId": "thread-1",
        "snippet": "Hi Soujanya, can we meet?",
        "internalDate": str(int(datetime(2026, 12, 15, 9, 0, tzinfo=timezone.utc).timestamp() * 1000)),
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": "Arjun Mehta <arjun.mehta@example.com>"},
                {"name": "To", "value": "soujanya@example.com"},
                {"name": "Subject", "value": "=?UTF-8?B?UXVpY2sgY2Fmw6kgc3luYz8=?="},
                {"name": "Message-ID", "value": "<msg-1@mail.gmail.com>"},
            ],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64url("Hi Soujanya,\n\nCan we meet tomorrow at 3 PM?")}},
                {"mimeType": "text/html", "body": {"data": _b64url("<p>Hi Soujanya,</p><p>Can we meet tomorrow at 3 PM?</p>")}},
            ],
        },
    }
    email = parse_gmail_message(raw)
    assert email.id == "msg-1"
    assert email.thread_id == "thread-1"
    assert email.sender_name == "Arjun Mehta"
    assert email.sender_email == "arjun.mehta@example.com"
    assert email.recipient == "soujanya@example.com"
    assert email.subject == "Quick café sync?"
    assert email.body == "Hi Soujanya,\n\nCan we meet tomorrow at 3 PM?"
    assert email.source == "gmail"
    assert email.received_at.isoformat() == "2026-12-15T09:00:00+00:00"


def test_parse_gmail_message_html_only_and_missing_headers():
    raw = {
        "id": "msg-2",
        "threadId": "thread-2",
        "snippet": "Snippet fallback",
        "payload": {
            "mimeType": "text/html",
            "headers": [{"name": "From", "value": "billing@example.com"}],
            "body": {"data": _b64url("<div>Hello <b>there</b><script>bad()</script></div>")},
        },
    }
    email = parse_gmail_message(raw)
    assert email.sender_name == "billing"
    assert email.sender_email == "billing@example.com"
    assert email.subject == "(no subject)"
    assert "Hello" in email.body and "there" in email.body
    assert "bad()" not in email.body

    empty = parse_gmail_message({"id": "msg-3", "payload": {}, "snippet": "Only a snippet"})
    assert empty.body == "Only a snippet"
    assert empty.sender_email == "unknown@example.com"
    assert empty.subject == "(no subject)"


def test_parse_skips_attachments_and_truncates_body():
    raw = {
        "id": "msg-3",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [{"name": "From", "value": "Arjun <arjun@example.com>"}],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": _b64url("A" * 200)}},
                {"mimeType": "text/plain", "filename": "notes.txt", "body": {"data": _b64url("ATTACHMENT")}},
            ],
        },
    }
    email = parse_gmail_message(raw, max_body_chars=50)
    assert len(email.body) == 50
    assert "ATTACHMENT" not in email.body


def test_parse_calendar_event_variants():
    timed = parse_calendar_event(
        {
            "id": "evt-1",
            "status": "confirmed",
            "summary": "Team sync",
            "location": "Google Meet",
            "htmlLink": "https://calendar.google.com/event?eid=1",
            "start": {"dateTime": "2026-12-16T10:00:00+05:30"},
            "end": {"dateTime": "2026-12-16T10:30:00+05:30"},
        }
    )
    assert timed == {
        "id": "evt-1",
        "title": "Team sync",
        "start": "2026-12-16T10:00:00+05:30",
        "end": "2026-12-16T10:30:00+05:30",
        "location": "Google Meet",
        "calendar": "primary",
        "all_day": False,
        "status": "confirmed",
        "html_link": "https://calendar.google.com/event?eid=1",
    }

    all_day = parse_calendar_event(
        {"id": "evt-2", "summary": "Holiday", "start": {"date": "2026-12-25"}, "end": {"date": "2026-12-26"}}
    )
    assert all_day["all_day"] is True
    assert all_day["title"] == "Holiday"

    assert parse_calendar_event({"id": "evt-3", "status": "cancelled", "start": {"date": "2026-12-25"}, "end": {"date": "2026-12-26"}}) is None
    assert parse_calendar_event({"id": "evt-4", "start": {}, "end": {}}) is None
    assert parse_calendar_event({"id": "evt-5", "start": {"dateTime": "x"}, "end": {"dateTime": "y"}})["title"] == "(no title)"


class _FakeHttpError(Exception):
    def __init__(self, status: int, message: str = "boom", *, retry_after: str | None = None):
        super().__init__(message)
        self.status_code = status
        self.content = json.dumps({"error": {"message": message}}).encode("utf-8")
        self.resp = {"retry-after": retry_after} if retry_after is not None else {}


def _patch_google(monkeypatch, HttpError=_FakeHttpError, Credentials=object):
    monkeypatch.setattr(
        "inboxpilot.gateway.google._lazy_google",
        lambda: (object, Credentials, object, object, HttpError),
    )


def _fast_settings(tmp_path, **overrides):
    defaults = dict(
        data_dir=tmp_path,
        api_retry_attempts=3,
        api_retry_base_delay=1.0,
        api_retry_max_delay=8.0,
        api_retry_jitter=0.0,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_google_api_call_retries_429_using_retry_after(tmp_path, monkeypatch):
    _patch_google(monkeypatch)
    sleeps: list[float] = []
    monkeypatch.setattr("inboxpilot.gateway.google.time.sleep", sleeps.append)
    backend = GmailRestBackend(_fast_settings(tmp_path))
    attempts = 0

    def flaky():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _FakeHttpError(429, "rate limit exceeded", retry_after="2")
        return {"ok": True}

    assert backend._call("test call", flaky) == {"ok": True}
    assert attempts == 2
    assert sleeps == [2.0]


def test_google_api_call_retries_5xx_and_timeouts_with_backoff(tmp_path, monkeypatch):
    _patch_google(monkeypatch)
    sleeps: list[float] = []
    monkeypatch.setattr("inboxpilot.gateway.google.time.sleep", sleeps.append)
    backend = GmailRestBackend(_fast_settings(tmp_path))
    attempts = 0

    def flaky():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise _FakeHttpError(503, "backend unavailable")
        if attempts == 2:
            raise TimeoutError("read timed out")
        return {"ok": True}

    assert backend._call("test call", flaky) == {"ok": True}
    assert attempts == 3
    assert sleeps == [1.0, 2.0]


def test_google_api_call_does_not_retry_client_errors_and_exhausts_safely(tmp_path, monkeypatch):
    _patch_google(monkeypatch)
    sleeps: list[float] = []
    monkeypatch.setattr("inboxpilot.gateway.google.time.sleep", sleeps.append)
    backend = GmailRestBackend(_fast_settings(tmp_path))

    attempts = 0

    def bad_request():
        nonlocal attempts
        attempts += 1
        raise _FakeHttpError(400, "invalid payload")

    with pytest.raises(WorkspaceError, match="test call: invalid payload"):
        backend._call("test call", bad_request)
    assert attempts == 1
    assert sleeps == []

    attempts = 0

    def always_down():
        nonlocal attempts
        attempts += 1
        raise _FakeHttpError(500, "upstream exploded")

    with pytest.raises(WorkspaceError, match="test call: upstream exploded"):
        backend._call("test call", always_down)
    assert attempts == 3
    assert sleeps == [1.0, 2.0]


def test_send_digest_is_never_automatically_retried(tmp_path, monkeypatch):
    _patch_google(monkeypatch)
    sleeps: list[float] = []
    monkeypatch.setattr("inboxpilot.gateway.google.time.sleep", sleeps.append)
    backend = GmailRestBackend(_fast_settings(tmp_path))
    calls: list[int] = []

    class _Exec:
        def execute(self):
            calls.append(1)
            raise _FakeHttpError(503, "temporarily unavailable")

    class _Messages:
        def send(self, **kwargs):
            return _Exec()

    class _Users:
        def messages(self):
            return _Messages()

    class _Service:
        def users(self):
            return _Users()

    backend._service = _Service()
    monkeypatch.setattr(backend, "get_profile", lambda: {"email": "owner@example.com", "name": "Owner"})
    with pytest.raises(WorkspaceError, match="Gmail digest send: temporarily unavailable"):
        backend.send_digest(subject="Digest", html="<p>Hello</p>", text="Hello")
    assert len(calls) == 1
    assert sleeps == []


class _FakeCredentials:
    calls: list[str] = []

    def __init__(self, info: dict[str, Any]):
        self.info = info
        self.valid = True
        self.expired = False
        self.refresh_token = info.get("refresh_token")
        self.scopes = list(GMAIL_SCOPES)

    @classmethod
    def from_authorized_user_info(cls, info, scopes):
        cls.calls.append("from_authorized_user_info")
        assert scopes == GMAIL_SCOPES
        return cls(dict(info))

    @classmethod
    def from_authorized_user_file(cls, path, scopes):
        cls.calls.append("from_authorized_user_file")
        raise AssertionError("token file should not be read when env token is set")

    def to_json(self) -> str:
        return json.dumps(self.info)


def test_oauth_token_is_loaded_from_environment_without_writing_a_file(tmp_path, monkeypatch):
    _FakeCredentials.calls = []
    _patch_google(monkeypatch, Credentials=_FakeCredentials)
    token_path = tmp_path / "data" / "token.json"
    settings = _fast_settings(
        tmp_path,
        google_token_file=token_path,
        google_oauth_token_json=json.dumps({"refresh_token": "env-refresh", "client_id": "cid"}),
    )
    backend = GmailRestBackend(settings)
    first = backend._load_credentials()
    second = backend._load_credentials()
    assert first is second
    assert first.info["refresh_token"] == "env-refresh"
    assert _FakeCredentials.calls == ["from_authorized_user_info"]
    assert not token_path.exists()

    bad = GmailRestBackend(settings.with_overrides(google_oauth_token_json="{not-json"))
    with pytest.raises(WorkspaceError, match="GOOGLE_OAUTH_TOKEN_JSON"):
        bad._load_credentials()


def test_oauth_refresh_is_retried_on_transient_failure(tmp_path, monkeypatch):
    _patch_google(monkeypatch, Credentials=_FakeCredentials)
    sleeps: list[float] = []
    monkeypatch.setattr("inboxpilot.gateway.google.time.sleep", sleeps.append)

    class _ExpiringCredentials(_FakeCredentials):
        attempts = 0

        def __init__(self, info):
            super().__init__(info)
            self.valid = False
            self.expired = True

        def refresh(self, request):
            type(self).attempts += 1
            if type(self).attempts == 1:
                raise TimeoutError("token endpoint timed out")
            self.valid = True
            self.expired = False

    monkeypatch.setattr(
        "inboxpilot.gateway.google._lazy_google",
        lambda: (object, _ExpiringCredentials, object, object, _FakeHttpError),
    )
    token_path = tmp_path / "data" / "token.json"
    settings = _fast_settings(
        tmp_path,
        google_token_file=token_path,
        google_oauth_token_json=json.dumps({"refresh_token": "r", "client_id": "c"}),
    )
    creds = GmailRestBackend(settings)._load_credentials()
    assert creds.valid is True
    assert _ExpiringCredentials.attempts == 2
    assert sleeps == [1.0]
    assert not token_path.exists()


def test_settings_read_oauth_and_retry_values_from_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_TOKEN_JSON", '{"refresh_token": "env-refresh"}')
    monkeypatch.setenv("GOOGLE_CREDENTIALS_JSON", '{"installed": {"client_id": "cid"}}')
    monkeypatch.setenv("API_RETRY_ATTEMPTS", "5")
    monkeypatch.setenv("API_RETRY_BASE_DELAY", "0.25")
    monkeypatch.setenv("API_RETRY_MAX_DELAY", "4")
    monkeypatch.setenv("API_RETRY_JITTER", "0.1")
    settings = Settings.from_env()
    assert settings.google_oauth_token_json == '{"refresh_token": "env-refresh"}'
    assert settings.google_credentials_json == '{"installed": {"client_id": "cid"}}'
    policy = settings.retry_policy
    assert policy.attempts == 5
    assert policy.base_delay == 0.25
    assert policy.max_delay == 4.0
    assert policy.jitter == 0.1
