"""
Company blocking utility.

Provides functions to check, add, and remove blocked companies
from config/profile.yaml. Used by sources to skip blocked companies
and by the matcher to filter them out.
"""

import logging
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

PROFILE_PATH = Path(__file__).parent.parent / "config" / "profile.yaml"

_blocked_cache: dict[str, str] | None = None


def _load_blocked() -> dict[str, str]:
    """Load blocked companies from profile.yaml. Returns {lowercase_name: reason}."""
    global _blocked_cache
    if _blocked_cache is not None:
        return _blocked_cache

    try:
        with open(PROFILE_PATH) as f:
            profile = yaml.safe_load(f) or {}
        blocked = profile.get("blocked_companies", []) or []
        _blocked_cache = {
            entry["name"].lower(): entry.get("reason", "")
            for entry in blocked
            if isinstance(entry, dict) and "name" in entry
        }
    except Exception as e:
        logger.warning(f"Failed to load blocked companies: {e}")
        _blocked_cache = {}

    return _blocked_cache


def clear_cache():
    """Clear the in-memory cache (call after modifying profile.yaml)."""
    global _blocked_cache
    _blocked_cache = None


def is_blocked(company_name: str) -> bool:
    """Check if a company is blocked (fuzzy: substring match both directions)."""
    blocked = _load_blocked()
    name_lower = company_name.lower().strip()

    for blocked_name in blocked:
        # Exact match
        if name_lower == blocked_name:
            return True
        # Fuzzy: "Palantir Technologies" matches "Palantir"
        if blocked_name in name_lower or name_lower in blocked_name:
            return True

    return False


def get_blocked() -> list[dict]:
    """Return list of blocked companies with reasons."""
    try:
        with open(PROFILE_PATH) as f:
            profile = yaml.safe_load(f) or {}
        return profile.get("blocked_companies", []) or []
    except Exception:
        return []


def add_blocked(company_name: str, reason: str = ""):
    """Add a company to the blocked list in profile.yaml."""
    clear_cache()

    with open(PROFILE_PATH) as f:
        profile = yaml.safe_load(f) or {}

    blocked = profile.get("blocked_companies", []) or []

    # Check if already blocked
    for entry in blocked:
        if entry.get("name", "").lower() == company_name.lower():
            logger.info(f"Company '{company_name}' is already blocked")
            return

    entry = {"name": company_name}
    if reason:
        entry["reason"] = reason
    blocked.append(entry)
    profile["blocked_companies"] = blocked

    with open(PROFILE_PATH, "w") as f:
        yaml.dump(profile, f, default_flow_style=False, sort_keys=False, allow_unicode=True)

    logger.info(f"Blocked company: {company_name}" + (f" ({reason})" if reason else ""))


def remove_blocked(company_name: str) -> bool:
    """Remove a company from the blocked list. Returns True if found and removed."""
    clear_cache()

    with open(PROFILE_PATH) as f:
        profile = yaml.safe_load(f) or {}

    blocked = profile.get("blocked_companies", []) or []
    original_len = len(blocked)
    blocked = [e for e in blocked if e.get("name", "").lower() != company_name.lower()]

    if len(blocked) == original_len:
        logger.info(f"Company '{company_name}' was not in blocked list")
        return False

    profile["blocked_companies"] = blocked

    with open(PROFILE_PATH, "w") as f:
        yaml.dump(profile, f, default_flow_style=False, sort_keys=False, allow_unicode=True)

    logger.info(f"Unblocked company: {company_name}")
    return True
