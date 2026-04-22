"""
Deadline detection and staleness computation for job postings.

Parses job descriptions for explicit application deadlines and computes
staleness based on posting age when no deadline is found.
"""

import re
from datetime import datetime, timezone


# ── Date Parsing ──

# Remove ordinal suffixes (1st, 2nd, 3rd, 4th, etc.)
_ORDINAL_RE = re.compile(r"(\d+)(?:st|nd|rd|th)\b")

_DATE_FORMATS = [
    "%B %d, %Y",       # March 15, 2026
    "%b %d, %Y",       # Mar 15, 2026
    "%d %B %Y",         # 15 March 2026
    "%d %b %Y",         # 15 Mar 2026
    "%m/%d/%Y",         # 3/15/2026 or 03/15/2026
    "%Y-%m-%d",         # 2026-03-15
    "%B %d %Y",         # March 15 2026 (no comma)
    "%b %d %Y",         # Mar 15 2026 (no comma)
]


def _parse_date(text: str) -> str | None:
    """Try to parse a date string into ISO format. Returns 'YYYY-MM-DD' or None."""
    text = _ORDINAL_RE.sub(r"\1", text.strip())
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(text, fmt)
            return dt.strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


# ── Deadline Detection Patterns ──

# Date-like pattern to capture the actual date part
# Matches: "March 15, 2026", "15 March 2026", "3/15/2026", "2026-03-15"
_DATE_CAPTURE = r"(\d{1,2}\s+\w+\s+\d{4}|\w+\s+\d+(?:st|nd|rd|th)?,?\s*\d{4}|\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})"

_DEADLINE_PATTERNS = [
    re.compile(r"application\s+deadline\s*[:\-–—]\s*" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"applications?\s+clos(?:e|es|ing)\s+(?:on\s+)?" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"closing\s+date\s*[:\-–—]\s*" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"apply\s+by\s+" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"apply\s+before\s+" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"position\s+closes?\s+(?:on\s+)?" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"open\s+until\s+" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"accepting\s+applications?\s+through\s+" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"(?:this\s+)?posting\s+will\s+close\s+(?:on\s+)?" + _DATE_CAPTURE, re.IGNORECASE),
    re.compile(r"last\s+date\s+to\s+apply\s*[:\-–—]\s*" + _DATE_CAPTURE, re.IGNORECASE),
]

_NO_DEADLINE_PATTERNS = [
    re.compile(r"rolling\s+basis", re.IGNORECASE),
    re.compile(r"open\s+until\s+filled", re.IGNORECASE),
]


def _compute_urgency(deadline_date: str) -> tuple[int, str]:
    """Compute days remaining and urgency level from an ISO deadline date."""
    try:
        dl = datetime.strptime(deadline_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        days = (dl - now).days

        if days < 0:
            return days, "expired"
        elif days <= 2:
            return days, "critical"
        elif days <= 7:
            return days, "urgent"
        elif days <= 14:
            return days, "upcoming"
        else:
            return days, "open"
    except (ValueError, TypeError):
        return -1, "open"


def extract_deadline(text: str) -> dict | None:
    """
    Parse a job description for application deadline info.

    Returns dict with deadline_date, deadline_raw, days_remaining, urgency
    or None if no deadline found.
    """
    if not text:
        return None

    # Check for no-deadline patterns first
    for pat in _NO_DEADLINE_PATTERNS:
        if pat.search(text):
            return {
                "deadline_date": None,
                "deadline_raw": "Open until filled",
                "days_remaining": None,
                "urgency": "open",
            }

    # Try each deadline pattern
    for pat in _DEADLINE_PATTERNS:
        m = pat.search(text)
        if m:
            raw = m.group(1).strip()
            iso_date = _parse_date(raw)
            if iso_date:
                days, urgency = _compute_urgency(iso_date)
                return {
                    "deadline_date": iso_date,
                    "deadline_raw": raw,
                    "days_remaining": days,
                    "urgency": urgency,
                }

    return None


# ── Staleness Computation ──

def compute_staleness(posted_date: str | None, first_seen_date: str | None) -> str:
    """
    Compute staleness level based on how old a job posting is.

    Uses posted_date if available, otherwise first_seen_date.
    Returns: 'fresh', 'recent', 'aging', 'stale', or 'old'.
    """
    ref = posted_date or first_seen_date
    if not ref:
        return "old"

    try:
        dt = datetime.strptime(ref[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        days = (now - dt).days

        if days <= 3:
            return "fresh"
        elif days <= 7:
            return "recent"
        elif days <= 14:
            return "aging"
        elif days <= 30:
            return "stale"
        else:
            return "old"
    except (ValueError, TypeError):
        return "old"
