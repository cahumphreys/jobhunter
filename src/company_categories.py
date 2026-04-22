"""
Company → category resolver.

Loads category mapping from both companies.yaml (scraped platforms) and
additional_companies.yaml (SerpAPI-monitored companies). Cached at module
level with mtime invalidation so the dashboard can call it on every request
without paying repeated YAML parsing cost.
"""

from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).parent.parent
COMPANIES_PATH = PROJECT_ROOT / "config" / "companies.yaml"
ADDITIONAL_PATH = PROJECT_ROOT / "config" / "additional_companies.yaml"

# Cache: (companies_mtime, additional_mtime) -> {category: set[company_name_lower]}
_cache: dict[tuple[float, float], dict[str, set[str]]] = {}


def _build_index() -> dict[str, set[str]]:
    """Return {category: set of company names (lowercased)}."""
    index: dict[str, set[str]] = {}

    # companies.yaml — every platform section is a list of {name, category, ...}
    if COMPANIES_PATH.exists():
        with open(COMPANIES_PATH) as f:
            data = yaml.safe_load(f) or {}
        for platform, entries in data.items():
            for entry in entries or []:
                name = (entry.get("name") or "").strip()
                cat = (entry.get("category") or "").strip()
                if name and cat:
                    index.setdefault(cat, set()).add(name.lower())

    # additional_companies.yaml — search_monitored.{workday,icims,custom}
    if ADDITIONAL_PATH.exists():
        with open(ADDITIONAL_PATH) as f:
            data = yaml.safe_load(f) or {}
        search = (data.get("search_monitored") or {})
        for platform_type in ("workday", "icims", "custom"):
            for entry in search.get(platform_type) or []:
                name = (entry.get("name") or "").strip()
                cat = (entry.get("category") or "").strip()
                if name and cat:
                    index.setdefault(cat, set()).add(name.lower())

    return index


def _get_index() -> dict[str, set[str]]:
    key = (
        COMPANIES_PATH.stat().st_mtime if COMPANIES_PATH.exists() else 0,
        ADDITIONAL_PATH.stat().st_mtime if ADDITIONAL_PATH.exists() else 0,
    )
    if key not in _cache:
        _cache.clear()
        _cache[key] = _build_index()
    return _cache[key]


def get_companies_in_category(category: str) -> set[str]:
    """Return set of company names (lowercased) tagged with the given category."""
    if not category:
        return set()
    return _get_index().get(category, set())


def list_categories() -> list[str]:
    """Return sorted list of all categories in use across both YAML files."""
    return sorted(_get_index().keys())
