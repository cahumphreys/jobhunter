"""
SerpAPI budget management — centralized quota tracking and dev/prod mode.

All SerpAPI consumers must call check_budget() before making calls
and record_call() after. This module enforces daily and monthly limits
and provides development mode caching.

Budget allocation (90 calls/month):
  Job searches:         60 calls (2/day × 30)
  Company enrichment:   15 calls
  Company discovery:    10 calls
  Buffer:                5 calls
"""

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent
CACHE_DIR = PROJECT_ROOT / "data" / "serpapi_cache"

# ── Budget limits ──

MONTHLY_BUDGET = int(os.getenv("SERPAPI_MONTHLY_BUDGET", "90"))

# Daily limits by query type
DAILY_LIMITS = {
    "job_search": 2,
    "company_search": 2,   # company-targeted job search
    "enrichment": 5,
    "discovery": 10,
}

# Monthly limits by query type
MONTHLY_LIMITS = {
    "job_search": 60,
    "company_search": 60,  # shared pool with job_search
    "enrichment": 15,
    "discovery": 10,
}

# Conservation thresholds
CONSERVATION_THRESHOLD = 20  # reduce activity below this
CRITICAL_THRESHOLD = 10      # minimal activity only


def get_mode() -> str:
    """Return 'production' or 'development'. Defaults to 'development'."""
    return os.getenv("SERPAPI_MODE", "development").lower()


def is_production() -> bool:
    """True only when explicitly set to production mode."""
    return get_mode() == "production"


def _month_start() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-01")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def get_budget_status(db) -> dict:
    """
    Get comprehensive budget status.

    Returns dict with: monthly_used, monthly_remaining, monthly_limit,
    by_type (dict of type -> count), daily_used (dict of type -> count),
    conservation_mode, critical_mode, exhausted.
    """
    cur = db.conn.cursor()
    month_start = _month_start()
    today = _today()

    # Monthly counts by type from query_log
    rows = cur.execute(
        "SELECT source, COUNT(*) as cnt FROM query_log WHERE date >= ? GROUP BY source",
        (month_start,),
    ).fetchall()

    by_type = {}
    monthly_used = 0
    for row in rows:
        source = row["source"]
        cnt = row["cnt"]
        by_type[source] = cnt
        # Only count actual SerpAPI sources
        if source in ("serpapi", "serpapi_company", "enrichment", "discovery"):
            monthly_used += cnt

    # Count company_intel fetches (legacy: before budget system recorded them in query_log)
    # Only count intel rows NOT already reflected in query_log enrichment entries
    intel_count = cur.execute(
        "SELECT COUNT(*) FROM company_intel WHERE fetched_date >= ?",
        (month_start,),
    ).fetchone()[0]
    query_log_enrichment = by_type.get("enrichment", 0)
    # Legacy intel calls = total intel rows minus those already logged in query_log
    legacy_intel = max(0, intel_count - query_log_enrichment)
    if legacy_intel > 0:
        by_type["enrichment"] = intel_count  # show total
        monthly_used += legacy_intel

    remaining = max(0, MONTHLY_BUDGET - monthly_used)

    # Daily counts by type
    daily_rows = cur.execute(
        "SELECT source, COUNT(*) as cnt FROM query_log WHERE date = ? GROUP BY source",
        (today,),
    ).fetchall()
    daily_used = {}
    for row in daily_rows:
        daily_used[row["source"]] = row["cnt"]

    return {
        "monthly_used": monthly_used,
        "monthly_remaining": remaining,
        "monthly_limit": MONTHLY_BUDGET,
        "by_type": by_type,
        "daily_used": daily_used,
        "conservation_mode": remaining <= CONSERVATION_THRESHOLD,
        "critical_mode": remaining <= CRITICAL_THRESHOLD,
        "exhausted": remaining <= 0,
        "mode": get_mode(),
        "month_start": month_start,
    }


def check_budget(db, query_type: str) -> tuple[bool, str]:
    """
    Check if a SerpAPI call is allowed for the given query_type.

    Args:
        db: Database instance
        query_type: One of "job_search", "company_search", "enrichment", "discovery"

    Returns:
        (allowed: bool, reason: str)
    """
    status = get_budget_status(db)

    # Monthly hard cap
    if status["exhausted"]:
        return False, f"Monthly limit reached ({status['monthly_used']}/{MONTHLY_BUDGET})"

    # Map query_type to source names used in query_log
    source_map = {
        "job_search": "serpapi",
        "company_search": "serpapi_company",
        "enrichment": "enrichment",
        "discovery": "discovery",
    }
    source = source_map.get(query_type, query_type)

    # Daily limit check
    daily_limit = DAILY_LIMITS.get(query_type)
    if daily_limit:
        daily_count = status["daily_used"].get(source, 0)
        if daily_count >= daily_limit:
            return False, f"Daily {query_type} limit reached ({daily_count}/{daily_limit})"

    # Monthly per-type limit
    monthly_limit = MONTHLY_LIMITS.get(query_type)
    if monthly_limit:
        type_count = status["by_type"].get(source, 0)
        if type_count >= monthly_limit:
            return False, f"Monthly {query_type} limit reached ({type_count}/{monthly_limit})"

    # Conservation mode: reduce non-essential calls
    if status["conservation_mode"]:
        if query_type == "enrichment":
            return False, f"Conservation mode ({status['monthly_remaining']} remaining) — enrichment paused"
        if query_type == "discovery":
            return False, f"Conservation mode ({status['monthly_remaining']} remaining) — discovery paused"
        # Reduce job search to 1/day in critical mode
        if status["critical_mode"] and query_type in ("job_search", "company_search"):
            daily_count = status["daily_used"].get(source, 0)
            if daily_count >= 1:
                return False, f"Critical mode ({status['monthly_remaining']} remaining) — max 1 search/day"

    return True, "OK"


def record_call(db, query_text: str, query_type: str, results_count: int = 0):
    """Record a SerpAPI call in the query_log."""
    source_map = {
        "job_search": "serpapi",
        "company_search": "serpapi_company",
        "enrichment": "enrichment",
        "discovery": "discovery",
    }
    source = source_map.get(query_type, query_type)
    db.log_query(query_text, source, results_count)


def log_budget_status(db):
    """Log current budget status at INFO level."""
    status = get_budget_status(db)
    remaining = status["monthly_remaining"]
    used = status["monthly_used"]
    limit = status["monthly_limit"]

    # Next month reset date
    now = datetime.now(timezone.utc)
    if now.month == 12:
        reset = f"{now.year + 1}-01-01"
    else:
        reset = f"{now.year}-{now.month + 1:02d}-01"

    msg = f"SerpAPI budget: {used}/{limit} used this month ({remaining} remaining, resets {reset})"

    if status["exhausted"]:
        logger.warning(f"SerpAPI monthly limit reached. Source disabled until {reset}.")
    elif status["critical_mode"]:
        logger.warning(f"SerpAPI critically low: {remaining} calls remaining. Only essential searches running.")
    elif status["conservation_mode"]:
        logger.warning(f"SerpAPI budget conservation mode: {remaining} calls remaining")
    else:
        logger.info(msg)


# ── Cache helpers for development mode ──


def _cache_key(query: str, engine: str = "google_jobs") -> str:
    """Generate a cache filename from a query."""
    h = hashlib.md5(f"{engine}:{query}".encode()).hexdigest()[:12]
    safe_q = "".join(c if c.isalnum() or c in " -_" else "" for c in query)[:50].strip()
    safe_q = safe_q.replace(" ", "_")
    return f"{safe_q}_{h}"


def save_cache(query: str, results: dict, engine: str = "google_jobs"):
    """Save raw SerpAPI results to cache (called in production mode)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = _cache_key(query, engine)
    today = _today()
    path = CACHE_DIR / f"{key}_{today}.json"
    try:
        with open(path, "w") as f:
            json.dump({"query": query, "engine": engine, "date": today, "results": results}, f)
    except Exception as e:
        logger.warning(f"Failed to cache SerpAPI results: {e}")


def load_cache(query: str, engine: str = "google_jobs") -> dict | None:
    """Load most recent cached results for a query. Returns None if no cache."""
    if not CACHE_DIR.exists():
        return None
    key = _cache_key(query, engine)
    # Find most recent cache file for this query
    matches = sorted(CACHE_DIR.glob(f"{key}_*.json"), reverse=True)
    if not matches:
        return None
    try:
        with open(matches[0]) as f:
            data = json.load(f)
        logger.debug(f"Loaded cached SerpAPI results from {matches[0].name}")
        return data.get("results", {})
    except Exception:
        return None
