"""Date normalization helpers for posted_date fields.

All sources funnel job posting dates through `normalize_posted_date()`, which
returns a UTC `YYYY-MM-DD` string (or `None`). This guarantees the database
only stores dates SQLite's `julianday()` can parse, and that no posted_date
ever lies in the future.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

_RELATIVE_RE = re.compile(
    r"^\s*(?:posted\s+)?(\d+)\s*\+?\s*(minute|hour|day|week|month|year)s?\s+ago\s*$",
    re.IGNORECASE,
)


def _today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _clamp_future(d: date) -> date:
    today = _today_utc()
    return today if d > today else d


def normalize_posted_date(raw: str | None) -> str | None:
    """Convert a raw posted_date value into a UTC `YYYY-MM-DD` string.

    Accepts:
      - None / empty string             → None
      - "YYYY-MM-DD"                    → unchanged (clamped to today)
      - ISO 8601 with time / TZ         → date portion in UTC
      - "today" / "yesterday"           → relative
      - "N minutes/hours/days/weeks/months/years ago" → relative
      - Unix epoch seconds or ms        → date portion
      - Anything else                   → None (instead of corrupting the DB)

    Future dates are clamped to today (parsing-error guard).
    """
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        try:
            ts = float(raw)
            # Heuristic: > 10^12 means milliseconds
            if ts > 1e12:
                ts = ts / 1000.0
            d = datetime.fromtimestamp(ts, tz=timezone.utc).date()
            return _clamp_future(d).isoformat()
        except (ValueError, OSError, OverflowError):
            return None

    s = str(raw).strip()
    if not s:
        return None

    low = s.lower()
    today = _today_utc()

    if low in ("today", "just posted", "just now"):
        return today.isoformat()
    if low == "yesterday":
        from datetime import timedelta
        return (today - timedelta(days=1)).isoformat()

    m = _RELATIVE_RE.match(s)
    if m:
        from datetime import timedelta
        n = int(m.group(1))
        unit = m.group(2).lower()
        if unit in ("minute", "hour"):
            d = today
        elif unit == "day":
            d = today - timedelta(days=n)
        elif unit == "week":
            d = today - timedelta(weeks=n)
        elif unit == "month":
            d = today - timedelta(days=30 * n)
        elif unit == "year":
            d = today - timedelta(days=365 * n)
        else:
            return None
        return _clamp_future(d).isoformat()

    # ISO 8601 — handles "YYYY-MM-DD", "YYYY-MM-DDTHH:MM:SS", with/without TZ
    iso_candidate = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        d = dt.astimezone(timezone.utc).date()
        return _clamp_future(d).isoformat()
    except ValueError:
        pass

    # Bare "YYYY-MM-DD" already handled above, but try a few common formats
    for fmt in ("%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%Y%m%d"):
        try:
            d = datetime.strptime(s, fmt).date()
            return _clamp_future(d).isoformat()
        except ValueError:
            continue

    return None


def days_since_posted(posted: str | None, fallback: str | None = None) -> int | None:
    """Return non-negative days since a normalized posted_date.

    Falls back to `fallback` (typically first_seen_date) if `posted` is unset.
    Returns None if neither is parseable.
    """
    src = posted or fallback
    if not src:
        return None
    try:
        d = datetime.fromisoformat(src.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        delta = (datetime.now(timezone.utc) - d).days
        return max(0, delta)
    except ValueError:
        return None
