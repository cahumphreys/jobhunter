"""
Salary/compensation extraction from job description text.

Handles standard formats, K-suffixed, hourly rates, HTML-embedded salary data
(Greenhouse/Ashby pay-range divs), OTE, and California pay transparency formats.
Converts hourly rates to annual assuming 2080 hours/year.
"""

import html
import re

HOURS_PER_YEAR = 2080

# Patterns that indicate the dollar amount IS the non-salary item
# (not just mentioned nearby). "excluding equity" means the salary follows.
_SKIP_CONTEXTS = re.compile(
    r'(?:(?:in|of|worth|vest)\s+(?:RSU|equity|stock)|'
    r'(?:RSU|equity|stock\s+option)s?\s+(?:worth|of|valued)|'
    r'signing\s+bonus\s+of|sign.on\s+bonus\s+of|'
    r'relocation\s+(?:bonus|package|stipend)|'
    r'(?:\d+[MB])\s+ARR|ARR\s+of|revenue\s+of|'
    r'valuation|funding|raised|Series\s+[A-Z]|'
    r'market\s+cap|AUM\s+of|'
    r'reimbursement|stipend\s+of|401k\s+match|'
    r'billion|million\s+(?:in|of))',
    re.IGNORECASE,
)

# ── Cleaning helpers ─────────────────────────────────────────

def _clean_text(text: str) -> str:
    """Strip HTML tags and decode entities so regex can match across them."""
    # Decode HTML entities (&mdash; &amp; &nbsp; &#36; &dollar; etc.)
    cleaned = html.unescape(text)
    # Replace HTML tags with a single space
    cleaned = re.sub(r'<[^>]+>', ' ', cleaned)
    # Collapse whitespace
    cleaned = re.sub(r'\s+', ' ', cleaned)
    # Fix double-dollar typos like "$$195,000"
    cleaned = cleaned.replace('$$', '$')
    return cleaned


def _parse_amount(raw: str, has_k: bool = False) -> float:
    """Parse a numeric string into a dollar amount. Handles K suffix."""
    cleaned = raw.replace(",", "").strip()
    val = float(cleaned)
    if has_k or (val < 1000 and val > 0):
        val *= 1000
    return val


def _is_salary_context(text: str, match_start: int) -> bool:
    """Check that the dollar amount isn't an equity/bonus/revenue figure."""
    # Look backwards from match but stop at sentence boundaries
    window_start = max(0, match_start - 80)
    prefix = text[window_start:match_start]
    # Only keep the last sentence fragment (after the last period/newline)
    for sep in ['. ', '.\n', '\n']:
        idx = prefix.rfind(sep)
        if idx != -1:
            prefix = prefix[idx + len(sep):]
            break
    return not _SKIP_CONTEXTS.search(prefix)


# ── Regex patterns (ordered most-specific first) ─────────────

# Hourly range: "$72/hr - $95/hr" or "$72.00 - $95.00/hour" or "$72 - $95 per hour"
_HOURLY_RANGE = re.compile(
    r'\$\s*(\d[\d,]*\.?\d*)\s*(?:/\s*(?:hr|hour))?\s*'
    r'[-–—]\s*'
    r'\$?\s*(\d[\d,]*\.?\d*)\s*'
    r'(?:/\s*(?:hr|hour)|per\s+hour|hourly)',
    re.IGNORECASE,
)

# Single hourly: "$72/hr" or "$72 per hour" or "$72.00/hour"
_HOURLY_SINGLE = re.compile(
    r'\$\s*(\d[\d,]*\.?\d*)\s*(?:/\s*(?:hr|hour)|per\s+hour|hourly)',
    re.IGNORECASE,
)

# Salary range with both dollar signs: "$150,000 - $200,000"
_RANGE_FULL = re.compile(
    r'\$\s*(\d[\d,]*\.?\d*)\s*([kK])?\s*'
    r'(?:/\s*(?:yr|year)\s*)?'
    r'[-–—]\s*'
    r'\$\s*(\d[\d,]*\.?\d*)\s*([kK])?\s*'
    r'(?:/\s*(?:yr|year))?'
    r'(?:\s*(?:USD|per\s+year|per\s+annum|annually|annual|a\s+year))?',
    re.IGNORECASE,
)

# Range with "and up to": "$141,000 and up to $195,000"
_RANGE_UP_TO = re.compile(
    r'\$\s*(\d[\d,]*\.?\d*)\s*([kK])?\s*'
    r'(?:and\s+)?up\s+to\s+'
    r'\$?\s*(\d[\d,]*\.?\d*)\s*([kK])?',
    re.IGNORECASE,
)

# Salary range with "to": "$150,000 to $200,000"
_RANGE_TO = re.compile(
    r'\$\s*(\d[\d,]*\.?\d*)\s*([kK])?\s*'
    r'(?:/\s*(?:yr|year)\s*)?'
    r'\s+to\s+'
    r'\$?\s*(\d[\d,]*\.?\d*)\s*([kK])?\s*'
    r'(?:/\s*(?:yr|year))?'
    r'(?:\s*(?:USD|per\s+year|per\s+annum|annually|annual|a\s+year))?',
    re.IGNORECASE,
)

# Compact range: "$150-200K" or "$150-$200k" (both numbers under 1000)
_RANGE_COMPACT = re.compile(
    r'\$\s*(\d{2,3})\s*[kK]?\s*'
    r'[-–—]\s*'
    r'\$?\s*(\d{2,3})\s*[kK]',
    re.IGNORECASE,
)

# Single salary: "$150,000" or "$150K" (standalone, not part of a range)
_SINGLE = re.compile(
    r'\$\s*(\d[\d,]*\.?\d*)\s*([kK])?'
    r'(?:\s*(?:USD|per\s+year|per\s+annum|annually|annual|/\s*(?:yr|year)|a\s+year))',
    re.IGNORECASE,
)


def _try_extract_range(text: str) -> dict | None:
    """Try all range patterns against cleaned text. Returns first valid match."""

    # 1. Hourly range
    for m in _HOURLY_RANGE.finditer(text):
        if not _is_salary_context(text, m.start()):
            continue
        low = float(m.group(1).replace(",", ""))
        high = float(m.group(2).replace(",", ""))
        if low > high:
            low, high = high, low
        if low < 10 or high > 500:
            continue
        return {
            "min": int(low * HOURS_PER_YEAR),
            "max": int(high * HOURS_PER_YEAR),
            "raw": m.group(0).strip(),
            "type": "hourly_converted",
        }

    # 2. Full range with dash: $X - $Y
    for m in _RANGE_FULL.finditer(text):
        if not _is_salary_context(text, m.start()):
            continue
        low = _parse_amount(m.group(1), has_k=bool(m.group(2)))
        high = _parse_amount(m.group(3), has_k=bool(m.group(4)))
        if low > high:
            low, high = high, low
        if low < 10_000 or high > 1_000_000:
            continue
        sal_type = "ote" if _is_ote_context(text, m.start()) else "base"
        return {"min": int(low), "max": int(high), "raw": m.group(0).strip(), "type": sal_type}

    # 3. Range with "up to": $X and up to $Y
    for m in _RANGE_UP_TO.finditer(text):
        if not _is_salary_context(text, m.start()):
            continue
        low = _parse_amount(m.group(1), has_k=bool(m.group(2)))
        high = _parse_amount(m.group(3), has_k=bool(m.group(4)))
        if low > high:
            low, high = high, low
        if low < 10_000 or high > 1_000_000:
            continue
        sal_type = "ote" if _is_ote_context(text, m.start()) else "base"
        return {"min": int(low), "max": int(high), "raw": m.group(0).strip(), "type": sal_type}

    # 4. Range with "to": $X to $Y
    for m in _RANGE_TO.finditer(text):
        if not _is_salary_context(text, m.start()):
            continue
        low = _parse_amount(m.group(1), has_k=bool(m.group(2)))
        high = _parse_amount(m.group(3), has_k=bool(m.group(4)))
        if low > high:
            low, high = high, low
        if low < 10_000 or high > 1_000_000:
            continue
        sal_type = "ote" if _is_ote_context(text, m.start()) else "base"
        return {"min": int(low), "max": int(high), "raw": m.group(0).strip(), "type": sal_type}

    # 4. Compact range: $150-200K
    for m in _RANGE_COMPACT.finditer(text):
        if not _is_salary_context(text, m.start()):
            continue
        low = float(m.group(1)) * 1000
        high = float(m.group(2)) * 1000
        if low > high:
            low, high = high, low
        if low < 10_000 or high > 1_000_000:
            continue
        sal_type = "ote" if _is_ote_context(text, m.start()) else "base"
        return {"min": int(low), "max": int(high), "raw": m.group(0).strip(), "type": sal_type}

    # 5. Single hourly
    for m in _HOURLY_SINGLE.finditer(text):
        if not _is_salary_context(text, m.start()):
            continue
        rate = float(m.group(1).replace(",", ""))
        if rate < 10 or rate > 500:
            continue
        annual = int(rate * HOURS_PER_YEAR)
        return {"min": annual, "max": annual, "raw": m.group(0).strip(), "type": "hourly_converted"}

    # 6. Single salary with annual indicator
    for m in _SINGLE.finditer(text):
        if not _is_salary_context(text, m.start()):
            continue
        val = _parse_amount(m.group(1), has_k=bool(m.group(2)))
        if val < 10_000 or val > 1_000_000:
            continue
        sal_type = "ote" if _is_ote_context(text, m.start()) else "base"
        return {"min": int(val), "max": int(val), "raw": m.group(0).strip(), "type": sal_type}

    return None


def _is_ote_context(text: str, pos: int) -> bool:
    """Check if a salary match is preceded by OTE/total comp language."""
    window = text[max(0, pos - 60):pos + 10].lower()
    return bool(re.search(r'(?:ote|on.target|total\s+comp)', window))


def extract_salary(text: str) -> dict | None:
    """
    Extract salary range from job description text.

    Returns {"min": int, "max": int, "raw": str, "type": "base"|"ote"|"hourly_converted"}
    or None if not found.
    """
    if not text:
        return None

    cleaned = _clean_text(text)
    return _try_extract_range(cleaned)


def format_salary(salary: dict | None) -> str:
    """Format salary dict for display. Returns 'Not listed' if None."""
    if not salary:
        return "Not listed"

    min_k = salary["min"] / 1000
    max_k = salary["max"] / 1000

    suffix = ""
    if salary.get("type") == "ote":
        suffix = " OTE"
    elif salary.get("type") == "hourly_converted":
        suffix = " (hourly)"

    if salary["min"] == salary["max"]:
        return f"${min_k:.0f}K{suffix}"

    return f"${min_k:.0f}K-${max_k:.0f}K{suffix}"
