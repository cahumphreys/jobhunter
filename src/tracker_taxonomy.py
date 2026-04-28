"""Application tracker status + reason taxonomy.

Single source of truth for the kanban states the dashboard exposes,
the reason codes attached to closed states, and helpers used by both
the API layer and the templates.
"""

from __future__ import annotations

# ── Active pipeline (left → right, what gets shown in default kanban view) ──
ACTIVE_STATUSES = (
    "saved",
    "applied",
    "screening",
    "interviewing",
    "offer",
    "accepted",
)

# ── Closed by user (Chris's choice — captured with a reason) ──
CLOSED_USER_STATUSES = ("withdrew",)

# ── Closed by company (rejection) ──
CLOSED_COMPANY_STATUSES = ("rejected",)

# ── Passive ──
PASSIVE_STATUSES = ("monitoring", "not_interested")

# ── System-managed (set by pipeline / link validator, not the kanban) ──
SYSTEM_STATUSES = ("new", "expired", "skipped")

ALL_STATUSES = (
    ACTIVE_STATUSES
    + CLOSED_USER_STATUSES
    + CLOSED_COMPANY_STATUSES
    + PASSIVE_STATUSES
    + SYSTEM_STATUSES
)

# Backward compatibility — the old code used "offered" instead of "offer".
# We accept both as input but normalize to "offer".
STATUS_ALIASES = {"offered": "offer"}


def normalize_status(status: str | None) -> str:
    """Apply STATUS_ALIASES so old data keeps working."""
    if not status:
        return "new"
    s = status.strip().lower()
    return STATUS_ALIASES.get(s, s)


# ── Reason codes ──
# Each closed status carries a controlled vocabulary of "why" so we can
# do pattern analysis (3 of last 5 withdrawals were comp → flag).

WITHDREW_REASONS = {
    "comp_too_low": "Compensation below threshold",
    "location_mismatch": "Relocation/remote constraint",
    "culture_concern": "Red flags during process",
    "better_offer": "Took another role",
    "role_scope_mismatch": "Scope not the right fit",
    "timing": "Not ready to move",
    "ethics": "Values/mission misalignment",
    "other": "Other",
}

REJECTED_REASONS = {
    "no_response": "Ghosted / no update",
    "after_application": "Rejected without interview",
    "after_screen": "Rejected after recruiter screen",
    "after_interview": "Rejected after later round",
    "role_paused": "Company paused/canceled the role",
    "internal_hire": "Filled internally",
    "other": "Other",
}

# Status → its valid reason vocabulary. Other statuses don't take reasons.
STATUS_REASONS: dict[str, dict[str, str]] = {
    "withdrew": WITHDREW_REASONS,
    "rejected": REJECTED_REASONS,
}


def is_valid_status(status: str) -> bool:
    return normalize_status(status) in ALL_STATUSES


def is_valid_reason(status: str, reason: str | None) -> bool:
    """A reason is valid if (a) the status takes one and the code is in
    that vocabulary, OR (b) the status doesn't take reasons and reason
    is None/empty.
    """
    s = normalize_status(status)
    if s not in STATUS_REASONS:
        return not reason  # statuses without reasons must not carry one
    return bool(reason) and reason in STATUS_REASONS[s]


def reason_label(status: str, reason: str | None) -> str | None:
    """Return the human-readable label for a (status, reason) pair, or
    None if the pair is invalid or empty."""
    if not reason:
        return None
    s = normalize_status(status)
    vocab = STATUS_REASONS.get(s, {})
    return vocab.get(reason)


# ── Display helpers ──

# Order shown in the kanban / accordion. System statuses are not shown.
KANBAN_ACTIVE_COLUMNS = list(ACTIVE_STATUSES)
KANBAN_CLOSED_COLUMNS = list(CLOSED_USER_STATUSES + CLOSED_COMPANY_STATUSES)
KANBAN_PASSIVE_COLUMNS = list(PASSIVE_STATUSES)


def is_closed_status(status: str) -> bool:
    s = normalize_status(status)
    return s in CLOSED_USER_STATUSES + CLOSED_COMPANY_STATUSES + PASSIVE_STATUSES


def is_active_status(status: str) -> bool:
    return normalize_status(status) in ACTIVE_STATUSES


# Pretty labels for column headers (kanban shows these instead of the raw key)
STATUS_LABELS = {
    "saved": "Saved",
    "applied": "Applied",
    "screening": "Screening",
    "interviewing": "Interviewing",
    "offer": "Offer",
    "accepted": "Accepted",
    "withdrew": "Withdrawn",
    "rejected": "Rejected",
    "monitoring": "Monitoring",
    "not_interested": "Not interested",
    "new": "New",
    "expired": "Expired",
    "skipped": "Skipped",
}
