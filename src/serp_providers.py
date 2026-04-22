"""
Multi-provider SERP abstraction with automatic fallback.

ALL SERP API calls in the application MUST go through this module.
No module should import `from serpapi import GoogleSearch` directly.

Development mode guard:
  When SERPAPI_MODE != "production", ALL API calls are blocked.
  No exceptions, no bypasses. Zero SERP calls in development mode.

Provider priority: SerpAPI -> SearchAPI.io -> Serper.dev
Each provider has independent budget tracking. If the primary provider
is exhausted or fails, we automatically fall through to the next.

Two search modes:
  - search_google_jobs(query)  — Google Jobs engine (serpapi_source, company_serpapi_source)
  - search_web(query)          — Regular Google Search (company_intel, company_discovery)

SearchAPI.io: 100 free searches/month (resets monthly)
Serper.dev:   2,500 free searches (one-time credit, no monthly reset)
SerpAPI:      100 free searches/month (user's existing plan)
"""

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _is_production() -> bool:
    """Check if we're in production mode. Development mode blocks ALL SERP calls."""
    return os.getenv("SERPAPI_MODE", "development").lower() == "production"


def log_serp_mode():
    """Log the current SERP mode clearly on startup."""
    if _is_production():
        logger.info("\U0001f7e2 SERP providers: PRODUCTION MODE (calls enabled)")
    else:
        logger.info("\U0001f512 SERP providers: DEVELOPMENT MODE (all API calls blocked)")

# ── Provider budget limits ──
PROVIDER_LIMITS = {
    "serpapi": {
        "monthly": int(os.getenv("SERPAPI_MONTHLY_BUDGET", "90")),
        "resets_monthly": True,
    },
    "searchapi": {
        "monthly": 100,
        "resets_monthly": True,
    },
    "serper": {
        "lifetime": 2500,
        "resets_monthly": False,
    },
}


@dataclass
class SerpResult:
    """Normalized result from any SERP provider."""
    jobs: list[dict]  # list of job dicts with title, company_name, location, description, etc.
    provider: str     # which provider served this result
    query: str
    raw: dict         # raw API response for caching


@dataclass
class WebSearchResult:
    """Normalized result from a regular web search."""
    organic: list[dict]  # list of {title, link, snippet, displayed_link, ...}
    provider: str
    query: str
    raw: dict


def _month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _month_start() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-01")


# ── Provider usage tracking ──

def get_provider_usage(db, provider: str) -> int:
    """Get current usage count for a provider this month (or lifetime for serper)."""
    cur = db.conn.cursor()
    if provider == "serper":
        # Lifetime usage — count all serper calls ever
        row = cur.execute(
            "SELECT COUNT(*) FROM query_log WHERE source = ?",
            (f"serp_{provider}",),
        ).fetchone()
    else:
        # Monthly usage
        month_start = _month_start()
        row = cur.execute(
            "SELECT COUNT(*) FROM query_log WHERE source = ? AND date >= ?",
            (f"serp_{provider}", month_start),
        ).fetchone()
    return row[0] if row else 0


def get_provider_remaining(db, provider: str) -> int:
    """Get remaining calls for a provider."""
    used = get_provider_usage(db, provider)
    limits = PROVIDER_LIMITS.get(provider, {})
    if provider == "serper":
        cap = limits.get("lifetime", 2500)
    else:
        cap = limits.get("monthly", 0)
    return max(0, cap - used)


def check_provider_budget(db, provider: str) -> tuple[bool, str]:
    """Check if a provider has budget remaining."""
    remaining = get_provider_remaining(db, provider)
    if remaining <= 0:
        limits = PROVIDER_LIMITS.get(provider, {})
        if provider == "serper":
            return False, f"{provider}: lifetime limit exhausted"
        else:
            return False, f"{provider}: monthly limit exhausted"
    return True, f"{provider}: {remaining} remaining"


def record_provider_call(db, provider: str, query: str, results_count: int):
    """Record a SERP provider call in query_log."""
    db.log_query(query, f"serp_{provider}", results_count)


def get_all_provider_status(db) -> dict:
    """Get status for all SERP providers."""
    status = {}
    for provider in ("serpapi", "searchapi", "serper"):
        used = get_provider_usage(db, provider)
        remaining = get_provider_remaining(db, provider)
        limits = PROVIDER_LIMITS.get(provider, {})

        if provider == "serper":
            cap = limits.get("lifetime", 2500)
            reset_info = "one-time credit (no reset)"
        else:
            cap = limits.get("monthly", 0)
            # Next month reset
            now = datetime.now(timezone.utc)
            if now.month == 12:
                reset_date = f"{now.year + 1}-01-01"
            else:
                reset_date = f"{now.year}-{now.month + 1:02d}-01"
            reset_info = f"resets {reset_date}"

        has_key = bool(_get_api_key(provider))
        status[provider] = {
            "used": used,
            "remaining": remaining,
            "limit": cap,
            "reset_info": reset_info,
            "has_key": has_key,
            "available": has_key and remaining > 0,
        }
    return status


# ── API key helpers ──

def _get_api_key(provider: str) -> str:
    """Get the API key for a provider from environment."""
    key_map = {
        "serpapi": "SERPAPI_KEY",
        "searchapi": "SEARCHAPI_KEY",
        "serper": "SERPER_KEY",
    }
    key = os.getenv(key_map.get(provider, ""), "")
    if key and key.lower() in ("your_key_here", ""):
        return ""
    return key


# ── Provider implementations ──

def _search_serpapi(query: str, api_key: str) -> dict:
    """Call SerpAPI Google Jobs engine."""
    from serpapi import GoogleSearch
    search = GoogleSearch({
        "engine": "google_jobs",
        "q": query,
        "api_key": api_key,
    })
    return search.get_dict()


def _search_searchapi(query: str, api_key: str) -> dict:
    """
    Call SearchAPI.io Google Jobs engine.
    GET https://www.searchapi.io/api/v1/search?engine=google_jobs&q={query}&api_key={key}
    Response format is nearly identical to SerpAPI.
    """
    resp = requests.get(
        "https://www.searchapi.io/api/v1/search",
        params={
            "engine": "google_jobs",
            "q": query,
            "api_key": api_key,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def _search_serper(query: str, api_key: str) -> dict:
    """
    Call Serper.dev search.

    Serper free tier does NOT have a dedicated Jobs endpoint (/job → 404).
    We use the regular search endpoint and extract job listings from organic
    results. This is a last-resort fallback — results are job aggregator
    pages (Indeed, LinkedIn) rather than individual postings.
    """
    resp = requests.post(
        "https://google.serper.dev/search",
        headers={
            "X-API-KEY": api_key,
            "Content-Type": "application/json",
        },
        json={
            "q": f"{query} jobs",
            "gl": "us",
            "num": 20,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def _normalize_serper_results(raw: dict) -> list[dict]:
    """
    Normalize Serper.dev response into SerpAPI-compatible job dicts.

    Serper free tier returns organic web results pointing to job aggregator
    pages (Indeed, LinkedIn, etc.), not individual job postings. We extract
    what we can — these are lower quality than SerpAPI/SearchAPI but still
    useful as a fallback signal.
    """
    jobs = []

    # Check for structured job data first (in case Serper adds it later)
    for job in raw.get("jobs", raw.get("jobPack", [])):
        jobs.append({
            "title": job.get("title", ""),
            "company_name": job.get("companyName", job.get("company", "")),
            "location": job.get("location", ""),
            "description": job.get("description", job.get("snippet", "")),
            "share_link": job.get("link", ""),
            "detected_extensions": {
                "posted_at": job.get("date", ""),
            },
        })

    # Organic results — extract job-relevant links
    if not jobs:
        for result in raw.get("organic", []):
            link = result.get("link", "")
            title = result.get("title", "")
            snippet = result.get("snippet", "")

            # Skip aggregator index pages — only useful individual listings
            # e.g. skip "701 Finance Manager jobs in San Francisco"
            if any(agg in link for agg in (
                "/jobs.html", "/q-", "/jobs?", "/search?", "/results?"
            )):
                continue

            jobs.append({
                "title": title,
                "company_name": "",
                "location": "",
                "description": snippet,
                "share_link": link,
                "detected_extensions": {
                    "posted_at": result.get("date", ""),
                },
            })

    return jobs


# ── Web search implementations (regular Google Search, not Jobs) ──

def _web_search_serpapi(query: str, api_key: str, num: int = 10) -> dict:
    """Regular Google Search via SerpAPI."""
    from serpapi import GoogleSearch
    search = GoogleSearch({
        "q": query,
        "api_key": api_key,
        "num": num,
    })
    return search.get_dict()


def _web_search_searchapi(query: str, api_key: str, num: int = 10) -> dict:
    """Regular Google Search via SearchAPI.io."""
    resp = requests.get(
        "https://www.searchapi.io/api/v1/search",
        params={
            "engine": "google",
            "q": query,
            "api_key": api_key,
            "num": num,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def _web_search_serper(query: str, api_key: str, num: int = 10) -> dict:
    """Regular Google Search via Serper.dev."""
    resp = requests.post(
        "https://google.serper.dev/search",
        headers={
            "X-API-KEY": api_key,
            "Content-Type": "application/json",
        },
        json={
            "q": query,
            "gl": "us",
            "num": num,
        },
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()


def _normalize_serper_organic(raw: dict) -> list[dict]:
    """Normalize Serper.dev organic results to SerpAPI format."""
    results = []
    for r in raw.get("organic", []):
        results.append({
            "title": r.get("title", ""),
            "link": r.get("link", ""),
            "snippet": r.get("snippet", ""),
            "displayed_link": r.get("link", ""),
        })
    return results


# ── Main fallback search functions ──

# Provider priority order
PROVIDER_ORDER = ("serpapi", "searchapi", "serper")


def search_google_jobs(query: str, db=None) -> SerpResult | None:
    """
    Search Google Jobs using the first available provider.

    BLOCKED in development mode — returns None (zero API calls).

    Tries providers in priority order: SerpAPI -> SearchAPI.io -> Serper.dev.
    Each provider is skipped if:
      - No API key configured
      - Budget exhausted
      - API call fails

    Args:
        query: Search query string.
        db: Database instance for budget tracking (optional).

    Returns:
        SerpResult with normalized jobs, or None if all providers failed.
    """
    if not _is_production():
        logger.info(f"\U0001f512 SERP blocked (development mode): job search {query!r}")
        return None

    errors = []

    for provider in PROVIDER_ORDER:
        api_key = _get_api_key(provider)
        if not api_key:
            logger.debug(f"SERP fallback: {provider} — no API key")
            continue

        # Budget check
        if db:
            allowed, reason = check_provider_budget(db, provider)
            if not allowed:
                logger.info(f"SERP fallback: {provider} — {reason}")
                errors.append(f"{provider}: {reason}")
                continue

        # Make the API call
        try:
            logger.info(f"SERP provider: using {provider} for query {query!r}")

            if provider == "serpapi":
                raw = _search_serpapi(query, api_key)
                if "error" in raw:
                    raise RuntimeError(raw["error"])
                job_results = raw.get("jobs_results", [])

            elif provider == "searchapi":
                raw = _search_searchapi(query, api_key)
                if "error" in raw:
                    raise RuntimeError(raw.get("error", "SearchAPI error"))
                # SearchAPI.io uses "jobs" key (not "jobs_results") and
                # "sharing_link" (not "share_link")
                raw_jobs = raw.get("jobs", raw.get("jobs_results", []))
                job_results = []
                for j in raw_jobs:
                    # Normalize sharing_link -> share_link for downstream compat
                    if "sharing_link" in j and "share_link" not in j:
                        j["share_link"] = j["sharing_link"]
                    job_results.append(j)

            elif provider == "serper":
                raw = _search_serper(query, api_key)
                job_results = _normalize_serper_results(raw)

            else:
                continue

            # Record the call BEFORE returning results (never silently skip)
            if db:
                try:
                    record_provider_call(db, provider, query, len(job_results))
                except Exception as log_err:
                    logger.error(f"Failed to log SERP call (results still returned): {log_err}")

            logger.info(f"SERP provider: {provider} returned {len(job_results)} results")
            return SerpResult(
                jobs=job_results,
                provider=provider,
                query=query,
                raw=raw,
            )

        except Exception as e:
            logger.warning(f"SERP provider: {provider} failed for {query!r}: {e}")
            errors.append(f"{provider}: {e}")
            continue

    # All providers failed
    if errors:
        logger.error(f"All SERP providers failed for {query!r}: {'; '.join(errors)}")
    else:
        logger.error(f"No SERP providers configured — cannot search for {query!r}")
    return None


def search_web(query: str, db=None, num: int = 10, query_type: str = "enrichment") -> WebSearchResult | None:
    """
    Regular Google Search using the first available provider.

    BLOCKED in development mode — returns None (zero API calls).

    Used by company_intel.py (enrichment) and company_discovery.py (discovery).
    Same fallback chain as search_google_jobs but uses the regular search engine.

    Args:
        query: Search query string.
        db: Database instance for budget tracking (optional).
        num: Number of results to request.
        query_type: For budget logging — "enrichment" or "discovery".

    Returns:
        WebSearchResult with organic results, or None if all providers failed.
    """
    if not _is_production():
        logger.info(f"\U0001f512 SERP blocked (development mode): web search {query!r}")
        return None

    errors = []

    for provider in PROVIDER_ORDER:
        api_key = _get_api_key(provider)
        if not api_key:
            continue

        if db:
            allowed, reason = check_provider_budget(db, provider)
            if not allowed:
                logger.info(f"SERP web fallback: {provider} — {reason}")
                errors.append(f"{provider}: {reason}")
                continue

        try:
            logger.info(f"SERP web search via {provider}: {query!r}")

            if provider == "serpapi":
                raw = _web_search_serpapi(query, api_key, num)
                if "error" in raw:
                    raise RuntimeError(raw["error"])
                organic = raw.get("organic_results", [])

            elif provider == "searchapi":
                raw = _web_search_searchapi(query, api_key, num)
                if "error" in raw:
                    raise RuntimeError(raw.get("error", "SearchAPI error"))
                # SearchAPI.io uses "organic_results" like SerpAPI
                organic = raw.get("organic_results", [])

            elif provider == "serper":
                raw = _web_search_serper(query, api_key, num)
                organic = _normalize_serper_organic(raw)

            else:
                continue

            # Record the call BEFORE returning results (never silently skip)
            if db:
                try:
                    record_provider_call(db, provider, query, len(organic))
                except Exception as log_err:
                    logger.error(f"Failed to log SERP web call (results still returned): {log_err}")

            logger.info(f"SERP web search: {provider} returned {len(organic)} results")
            return WebSearchResult(
                organic=organic,
                provider=provider,
                query=query,
                raw=raw,
            )

        except Exception as e:
            logger.warning(f"SERP web search: {provider} failed for {query!r}: {e}")
            errors.append(f"{provider}: {e}")
            continue

    if errors:
        logger.error(f"All SERP providers failed for web search {query!r}: {'; '.join(errors)}")
    else:
        logger.error(f"No SERP providers configured — cannot web search {query!r}")
    return None


def log_provider_status(db):
    """Log status of all SERP providers."""
    log_serp_mode()
    status = get_all_provider_status(db)
    lines = ["SERP provider status:"]
    for provider, info in status.items():
        key_status = "configured" if info["has_key"] else "NOT configured"
        lines.append(
            f"  {provider}: {info['used']}/{info['limit']} used "
            f"({info['remaining']} remaining, {info['reset_info']}) "
            f"[key: {key_status}]"
        )

    # Determine active provider
    active = None
    for p in PROVIDER_ORDER:
        if status[p]["available"]:
            active = p
            break

    if active:
        lines.append(f"  Active provider: {active}")
    else:
        lines.append("  WARNING: No SERP providers available!")

    msg = "\n".join(lines)
    if active:
        logger.info(msg)
    else:
        logger.warning(msg)


# ── Account sync — fetch actual usage from provider APIs ──

def sync_serpapi_account(api_key: str | None = None) -> dict | None:
    """
    Fetch actual SerpAPI account info (FREE — does not count as a search).

    GET https://serpapi.com/account.json?api_key={key}

    Returns dict with: plan_searches_left, total_searches_left,
    searches_per_month, this_month_usage, etc. Or None on failure.
    """
    key = api_key or _get_api_key("serpapi")
    if not key:
        return None
    try:
        resp = requests.get(
            "https://serpapi.com/account.json",
            params={"api_key": key},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "plan": data.get("plan", "unknown"),
            "searches_per_month": data.get("searches_per_month", 0),
            "plan_searches_left": data.get("plan_searches_left", 0),
            "total_searches_left": data.get("total_searches_left", 0),
            "this_month_usage": data.get("this_month_usage", 0),
            "account_email": data.get("account_email", ""),
        }
    except Exception as e:
        logger.warning(f"SerpAPI account sync failed: {e}")
        return None


def sync_searchapi_account(api_key: str | None = None) -> dict | None:
    """
    Fetch SearchAPI.io account info.

    GET https://www.searchapi.io/api/v1/account?api_key={key}

    Returns dict with usage info, or None on failure.
    """
    key = api_key or _get_api_key("searchapi")
    if not key:
        return None
    try:
        resp = requests.get(
            "https://www.searchapi.io/api/v1/account",
            params={"api_key": key},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "plan": data.get("plan", "unknown"),
            "remaining_credits": data.get("remaining_credits", data.get("searches_remaining", None)),
            "total_credits": data.get("total_credits", data.get("total_searches", None)),
            "raw": data,
        }
    except Exception as e:
        logger.debug(f"SearchAPI.io account sync failed: {e}")
        return None


def sync_serper_account(api_key: str | None = None) -> dict | None:
    """
    Fetch Serper.dev account info.

    GET https://google.serper.dev/account with X-API-KEY header.

    Response format: {"balance": 2497, "rateLimit": 5}
    where balance = remaining credits out of initial 2500.

    Returns dict with usage info, or None on failure.
    """
    key = api_key or _get_api_key("serper")
    if not key:
        return None
    try:
        resp = requests.get(
            "https://google.serper.dev/account",
            headers={"X-API-KEY": key},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        balance = data.get("balance")
        credits_remaining = balance if balance is not None else None
        credits_used = (2500 - balance) if balance is not None else None
        return {
            "credits_used": credits_used,
            "credits_remaining": credits_remaining,
            "raw": data,
        }
    except Exception as e:
        logger.debug(f"Serper.dev account sync failed: {e}")
        return None


def sync_all_providers(db=None) -> dict:
    """
    Sync actual usage from all provider account APIs.

    This fetches real usage data from provider dashboards (FREE calls)
    and reconciles with our internal tracking.

    Args:
        db: Database instance. If provided, backfills tracking gaps.

    Returns:
        Dict with sync results per provider.
    """
    results = {}

    # ── SerpAPI ──
    serpapi_info = sync_serpapi_account()
    if serpapi_info:
        plan_total = serpapi_info["searches_per_month"] or 100
        actual_used = serpapi_info.get("this_month_usage", 0)
        # If this_month_usage isn't in the response, derive from remaining
        if not actual_used and serpapi_info["plan_searches_left"] is not None:
            actual_used = plan_total - serpapi_info["plan_searches_left"]
        actual_remaining = serpapi_info["plan_searches_left"]

        tracked_used = 0
        if db:
            tracked_used = get_provider_usage(db, "serpapi")

        gap = max(0, actual_used - tracked_used)

        results["serpapi"] = {
            "synced": True,
            "plan": serpapi_info["plan"],
            "plan_total": plan_total,
            "actual_used": actual_used,
            "actual_remaining": actual_remaining,
            "tracked_used": tracked_used,
            "gap": gap,
        }

        if gap > 0 and db:
            _backfill_gap(db, "serpapi", gap)
            logger.warning(
                f"\u26a0\ufe0f SerpAPI usage mismatch: tracked {tracked_used}, actual {actual_used}. "
                f"Backfilled {gap} untracked calls."
            )
        else:
            logger.info(
                f"SerpAPI sync: {actual_used}/{plan_total} used "
                f"({actual_remaining} remaining)"
            )
    else:
        results["serpapi"] = {"synced": False, "reason": "no key or API error"}

    # ── SearchAPI.io ──
    searchapi_info = sync_searchapi_account()
    if searchapi_info:
        results["searchapi"] = {
            "synced": True,
            "remaining_credits": searchapi_info.get("remaining_credits"),
            "total_credits": searchapi_info.get("total_credits"),
            "raw": searchapi_info.get("raw", {}),
        }
        logger.info(f"SearchAPI.io sync: {searchapi_info}")
    else:
        results["searchapi"] = {"synced": False, "reason": "no key or API error"}

    # ── Serper.dev ──
    serper_info = sync_serper_account()
    if serper_info and serper_info.get("credits_remaining") is not None:
        actual_remaining = serper_info["credits_remaining"]
        actual_used = serper_info.get("credits_used", 0)

        tracked_used = 0
        if db:
            tracked_used = get_provider_usage(db, "serper")

        gap = max(0, actual_used - tracked_used)

        results["serper"] = {
            "synced": True,
            "credits_used": actual_used,
            "credits_remaining": actual_remaining,
            "tracked_used": tracked_used,
            "gap": gap,
            "raw": serper_info.get("raw", {}),
        }

        if gap > 0 and db:
            _backfill_gap(db, "serper", gap)
            logger.warning(
                f"\u26a0\ufe0f Serper.dev usage mismatch: tracked {tracked_used}, actual {actual_used}. "
                f"Backfilled {gap} untracked calls."
            )
        else:
            logger.info(
                f"Serper.dev sync: {actual_used}/2500 used "
                f"({actual_remaining} remaining)"
            )
    else:
        results["serper"] = {"synced": False, "reason": "no key or API error"}

    return results


def _backfill_gap(db, provider: str, gap: int):
    """
    Insert a single historical record to account for untracked API calls.

    This keeps query_log accurate without inventing fake data.
    """
    source = f"serp_{provider}"
    cur = db.conn.cursor()
    # Insert one record per untracked call (so COUNT(*) works correctly)
    # But use a single bulk insert for efficiency
    cur.execute(
        "INSERT INTO query_log (query_text, source, date, results_count) VALUES (?, ?, ?, ?)",
        (f"[historical — pre-tracking, {gap} calls]", source, "2026-04-02", 0),
    )
    # Insert (gap-1) more records to make the count accurate
    if gap > 1:
        cur.executemany(
            "INSERT INTO query_log (query_text, source, date, results_count) VALUES (?, ?, ?, ?)",
            [("[historical — pre-tracking]", source, "2026-04-02", 0)] * (gap - 1),
        )
    db.conn.commit()
    logger.info(f"Backfilled {gap} historical {provider} calls in query_log")
