"""Label taxonomy and the safety policy for routine reply drafting."""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LabelSpec:
    name: str
    description: str
    color: str
    tint: str
    drafts_allowed: bool = False


LABELS: tuple[LabelSpec, ...] = (
    LabelSpec(
        name="Action Needed",
        description=(
            "The sender asks the recipient to do, decide, submit, review, approve, "
            "sign or respond to something."
        ),
        color="#C2412D",
        tint="#FBEAE5",
        drafts_allowed=True,
    ),
    LabelSpec(
        name="Meeting",
        description=(
            "A request to meet, call, schedule, reschedule or confirm a time. "
            "Calendar invitations and updates also belong here."
        ),
        color="#2457C5",
        tint="#E8EFFC",
        drafts_allowed=True,
    ),
    LabelSpec(
        name="Finance",
        description=(
            "Invoices, payments, receipts, billing, subscriptions, bank updates, "
            "refunds, reimbursements and financial statements."
        ),
        color="#9A6700",
        tint="#FBF1D9",
    ),
    LabelSpec(
        name="Newsletter",
        description=(
            "Bulk or subscription content: newsletters, digests, product updates, "
            "promotions and marketing emails."
        ),
        color="#6E46B8",
        tint="#F0EAFB",
    ),
    LabelSpec(
        name="FYI",
        description=(
            "Automated notifications and informational updates that need no reply: "
            "order updates, alerts, verification codes, application acknowledgements and system notices."
        ),
        color="#526174",
        tint="#EBEFF4",
    ),
    LabelSpec(
        name="Personal",
        description=(
            "Personal correspondence from friends, family or classmates: invitations, "
            "catch-ups, photos, wishes and personal notes."
        ),
        color="#1B7A58",
        tint="#E4F3EC",
    ),
)

LABEL_NAMES: tuple[str, ...] = tuple(spec.name for spec in LABELS)
LABEL_BY_NAME: dict[str, LabelSpec] = {spec.name: spec for spec in LABELS}

_LABEL_ALIASES: dict[str, str] = {
    "action required": "Action Needed",
    "action needed": "Action Needed",
    "action": "Action Needed",
    "to do": "Action Needed",
    "todo": "Action Needed",
    "meeting": "Meeting",
    "calendar": "Meeting",
    "scheduling": "Meeting",
    "finance": "Finance",
    "financial": "Finance",
    "billing": "Finance",
    "invoice": "Finance",
    "newsletter": "Newsletter",
    "promotion": "Newsletter",
    "marketing": "Newsletter",
    "fyi": "FYI",
    "notification": "FYI",
    "notifications": "FYI",
    "informational": "FYI",
    "personal": "Personal",
}


def normalize_label(raw: str | None) -> str | None:
    """Map a model's label to one of the six labels, or None if unknown."""
    if not raw:
        return None
    key = re.sub(r"[_\-]+", " ", raw.strip().lower())
    key = re.sub(r"\s+", " ", key)
    if key in _LABEL_ALIASES:
        return _LABEL_ALIASES[key]
    for name in LABEL_NAMES:
        if name.lower() == key:
            return name
    # Tolerate a label such as "Action Needed - ..." from a chatty model.
    for alias, canonical in _LABEL_ALIASES.items():
        if key.startswith(alias + " "):
            return canonical
    return None


def label_prompt_catalog() -> str:
    lines = []
    for spec in LABELS:
        lines.append(f"- {spec.name}: {spec.description}")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Routine reply policy
# --------------------------------------------------------------------------
# Routine replies are drafts only — nothing is ever auto-sent. Even so, the
# policy deliberately narrows what can be drafted so the approval queue stays
# small and low-risk.

ROUTINE_ALLOWED_LABELS = frozenset({"Meeting", "Action Needed"})

# If any of these appear, the message is treated as sensitive / non-routine.
RISK_TERMS: tuple[str, ...] = (
    "invoice",
    "payment",
    "bank",
    "account number",
    "ifsc",
    "upi",
    "refund",
    "wire transfer",
    "salary",
    "payslip",
    "compensation",
    "offer letter",
    "offer acceptance",
    "acceptance form",
    "resignation",
    "termination",
    "contract",
    "agreement",
    "legal",
    "lawsuit",
    "nda",
    "confidential",
    "password",
    "otp",
    "verification code",
    "one-time code",
    "passport",
    "aadhaar",
    "pan card",
    "medical",
    "prescription",
    "diagnosis",
    "interview",
    "final notice",
    "overdue",
    "penalty",
    "tax",
    "complaint",
    "grievance",
    "urgent",
    "immediately",
    "asap",
    "deadline",
    "signature",
    "sign the",
    "e-sign",
    "reimbursement",
)

# A routine Action Needed message must contain an explicit low-risk cue.
ACTION_ROUTINE_CUES: tuple[str, ...] = (
    r"confirm (?:that )?(?:you )?(?:have )?received",
    r"confirm (?:the )?receipt",
    r"confirm receipt",
    r"acknowledge (?:the )?receipt",
    r"acknowledge (?:that )?you (?:have )?received",
    r"let me know (?:once |when |that )?you (?:have )?received",
    r"let (?:me|us) know you(?:'ve| have)? received",
    r"confirm your attendance",
    r"rsvp",
    r"share your availability",
    r"send your availability",
)

_CUE_RE = re.compile("|".join(f"(?:{cue})" for cue in ACTION_ROUTINE_CUES), re.IGNORECASE)
_RISK_RE = re.compile(
    "|".join(rf"\b{re.escape(term)}\b" for term in RISK_TERMS), re.IGNORECASE
)


def has_risk_signal(*texts: str) -> bool:
    haystack = " ".join(t for t in texts if t)
    return bool(_RISK_RE.search(haystack))


def has_action_routine_cue(*texts: str) -> bool:
    haystack = " ".join(t for t in texts if t)
    return bool(_CUE_RE.search(haystack))


def routine_guard(label: str, subject: str, body: str, proposed_routine: bool) -> tuple[bool, str]:
    """Return (allowed, reason). The guard can only turn routine off, never on."""
    if not proposed_routine:
        return False, "Not marked routine."
    if label not in ROUTINE_ALLOWED_LABELS:
        return False, f"{label} messages always go to a human."
    if has_risk_signal(subject, body):
        return False, "Contains a sensitive or high-stakes term; needs human review."
    if label == "Meeting":
        return True, "Meeting logistics are safe to draft once availability is checked."
    if has_action_routine_cue(subject, body):
        return True, "Simple acknowledgement request with no risk signals."
    return False, "Action Needed message does not match a low-risk acknowledgement pattern."


def is_calendar_notice(sender_email: str, subject: str, body: str = "") -> bool:
    """Detect calendar invitations / updates that should not get an email reply."""
    sender = sender_email.lower()
    subject_l = subject.lower()
    if "calendar-notification@" in sender or "calendar-notification" in sender:
        return True
    if sender in {"calendar@google.com", "calendar-notification@google.com"}:
        return True
    invite_prefixes = (
        "invitation:",
        "updated invitation:",
        "accepted:",
        "declined:",
        "tentative:",
        "canceled event:",
        "cancelled event:",
        "new event:",
        "reminder:",
    )
    return any(subject_l.startswith(prefix) for prefix in invite_prefixes)
