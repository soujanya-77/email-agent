"""Label taxonomy and routine-draft safety guard tests."""

from __future__ import annotations

import pytest

from inboxpilot.taxonomy import (
    LABEL_NAMES,
    has_action_routine_cue,
    has_risk_signal,
    is_calendar_notice,
    normalize_label,
    routine_guard,
)


def test_six_labels_in_expected_order():
    assert LABEL_NAMES == (
        "Action Needed",
        "Meeting",
        "Finance",
        "Newsletter",
        "FYI",
        "Personal",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Action Needed", "Action Needed"),
        ("action-needed", "Action Needed"),
        ("action_needed", "Action Needed"),
        ("ACTION REQUIRED", "Action Needed"),
        ("meeting", "Meeting"),
        ("calendar", "Meeting"),
        ("finance", "Finance"),
        ("invoice", "Finance"),
        ("newsletter", "Newsletter"),
        ("marketing", "Newsletter"),
        ("fyi", "FYI"),
        ("personal", "Personal"),
        ("Action Needed - urgent", "Action Needed"),
        ("", None),
        ("something else", None),
    ],
)
def test_normalize_label_maps_aliases(raw, expected):
    assert normalize_label(raw) == expected


def test_routine_guard_allows_only_meeting_and_low_risk_acknowledgement():
    assert routine_guard("Meeting", "Quick call?", "Are you free at 3 PM?", True) == (
        True,
        "Meeting logistics are safe to draft once availability is checked.",
    )
    ok, reason = routine_guard("Action Needed", "Confirm receipt", "Please confirm receipt of the lab kit.", True)
    assert ok is True
    assert "acknowledgement" in reason

    for label in ("Finance", "Newsletter", "FYI", "Personal"):
        allowed, reason = routine_guard(label, "Hello", "Please confirm receipt.", True)
        assert allowed is False
        assert "always go to a human" in reason

    # The guard never turns routine on.
    assert routine_guard("Meeting", "Quick call?", "Free at 3?", False)[0] is False


@pytest.mark.parametrize(
    "text",
    [
        "Please confirm receipt of the invoice.",
        "Can you sign the agreement before Friday?",
        "Your OTP is 4821.",
        "This is urgent, please reply immediately.",
        "Your account number changed.",
    ],
)
def test_routine_guard_blocks_sensitive_or_high_stakes_terms(text):
    allowed, reason = routine_guard("Action Needed", "Quick note", text, True)
    assert allowed is False
    assert "sensitive" in reason or "acknowledgement" in reason


def test_action_needed_routine_requires_acknowledgement_cue():
    allowed, reason = routine_guard("Action Needed", "Please approve budget", "Can you approve the budget?", True)
    assert allowed is False
    assert "acknowledgement" in reason
    assert has_action_routine_cue("Please confirm you received the parcel.") is True
    assert has_action_routine_cue("Can you approve the budget?") is False


def test_risk_terms_are_word_bounded():
    assert has_risk_signal("Please pay the invoice") is True
    assert has_risk_signal("The invoices are attached") is False  # plural is not the listed word
    assert has_risk_signal("Normal text") is False


def test_calendar_notice_detection():
    assert is_calendar_notice("calendar-notification@google.com", "Anything") is True
    assert is_calendar_notice("someone@example.com", "Invitation: Team sync") is True
    assert is_calendar_notice("someone@example.com", "Updated invitation: Sprint review") is True
    assert is_calendar_notice("arjun@example.com", "Quick sync tomorrow?") is False
