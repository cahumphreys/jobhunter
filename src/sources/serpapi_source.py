"""
SerpAPI Google Jobs source (with multi-provider fallback).

Fetches job listings via Google Jobs, rotating through search queries
from the profile to stay within free-tier limits.

Provider priority: SerpAPI -> SearchAPI.io -> Serper.dev
Respects SERPAPI_MODE (development/production) and budget limits.
"""

import logging
import os
from datetime import datetime

from dotenv import load_dotenv

from src.date_utils import normalize_posted_date
from src.models import Job
from src.serpapi_budget import (
    check_budget,
    get_mode,
    is_production,
    load_cache,
    record_call,
    save_cache,
)
from src.serp_providers import (
    log_provider_status,
    search_google_jobs,
)

load_dotenv()
logger = logging.getLogger(__name__)

QUERIES_PER_RUN = 2  # 2/day × 30 = 60/month (was 3)


def _select_queries(queries: list[str], n: int = QUERIES_PER_RUN) -> list[str]:
    """Pick n queries based on day-of-year rotation."""
    if not queries:
        return []
    day = datetime.now().timetuple().tm_yday
    start = (day * n) % len(queries)
    selected = []
    for i in range(n):
        idx = (start + i) % len(queries)
        selected.append(queries[idx])
    return selected


def _parse_job(result: dict) -> Job:
    """Convert a SerpAPI/SearchAPI/Serper result into a Job."""
    return Job(
        title=result.get("title", ""),
        company=result.get("company_name", ""),
        location=result.get("location", ""),
        description=result.get("description", ""),
        url=result.get("share_link", result.get("link", "")),
        source="google_jobs",
        # SerpAPI returns relative strings ("12 days ago"); normalize to ISO
        # so SQLite julianday() and the dashboard can render them.
        posted_date=normalize_posted_date(
            result.get("detected_extensions", {}).get("posted_at")
        ),
    )


def fetch_jobs(profile: dict, db=None) -> list[Job]:
    """
    Fetch jobs from Google Jobs via multi-provider SERP fallback.

    In development mode: uses cached results (no API calls).
    In production mode: tries SerpAPI -> SearchAPI.io -> Serper.dev.
    """
    # Check if at least one SERP key is configured
    has_any_key = any(
        os.getenv(k) and os.getenv(k) != "your_key_here"
        for k in ("SERPAPI_KEY", "SEARCHAPI_KEY", "SERPER_KEY")
    )
    if not has_any_key:
        logger.warning("No SERP API keys configured — skipping Google Jobs")
        return []

    all_queries = profile.get("search_queries", [])
    if not all_queries:
        logger.warning("No search_queries in profile — skipping Google Jobs")
        return []

    selected = _select_queries(all_queries)
    mode = get_mode()

    # Log provider status if we have a db
    if db:
        log_provider_status(db)

    # Development mode: use cached data only
    if not is_production():
        logger.info(f"SerpAPI [{mode}]: loading cached data for {len(selected)} queries")
        jobs = []
        for query in selected:
            cached = load_cache(query, engine="google_jobs")
            if cached:
                job_results = cached.get("jobs_results", [])
                for result in job_results:
                    jobs.append(_parse_job(result))
                logger.info(f"  Cached: {query!r} -> {len(job_results)} results")
            else:
                logger.info(f"  No cache: {query!r} -> 0 results")
        if not jobs:
            logger.info(
                "SerpAPI in development mode — using cached data (0 results). "
                "Run with SERPAPI_MODE=production for live data."
            )
        else:
            logger.info(f"SerpAPI [{mode}]: {len(jobs)} jobs from cache")
        return jobs

    # Production mode: use multi-provider fallback
    logger.info(f"SERP [production]: running {len(selected)} of {len(all_queries)} queries today")

    jobs = []
    providers_used = set()

    for query in selected:
        # Legacy budget check for SerpAPI-specific limits (daily rotation etc.)
        # The provider fallback handles per-provider budget internally
        result = search_google_jobs(query, db=db)

        if result is None:
            logger.warning(f"SERP: all providers failed for {query!r}")
            continue

        providers_used.add(result.provider)

        # Cache raw results for development mode
        save_cache(query, result.raw, engine="google_jobs")

        for job_data in result.jobs:
            jobs.append(_parse_job(job_data))

        logger.info(f"  {query!r}: {len(result.jobs)} results via {result.provider}")

    providers_str = ", ".join(sorted(providers_used)) if providers_used else "none"
    logger.info(f"SERP [production]: {len(jobs)} total jobs (providers used: {providers_str})")
    return jobs
