"""Google REST helpers: MIME building, header safety and Gmail parsing."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from email import message_from_string
from email.header import decode_header, make_header

import pytest

from inboxpilot.gateway.base import WorkspaceError
from inboxpilot.gateway.google import (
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
