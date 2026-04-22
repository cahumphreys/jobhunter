"""
Company-targeted SERP source.

Rotates through search-monitored companies (Workday/iCIMS/custom sites)
using Google Jobs queries. Each daily run picks one batch of companies,
cycling through all monitored companies over ~30 days.

Uses the unified SERP provider chain (SerpAPI → SearchAPI.io → Serper.dev)
via src.serp_providers. Respects SERPAPI_MODE and per-provider budget limits.
"""

import logging
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

from src.blocker import is_blocked
from src.date_utils import normalize_posted_date
from src.models import Job
from src.serp_providers import search_google_jobs
from src.serpapi_budget import (
    get_mode,
    is_production,
    load_cache,
    save_cache,
)

load_dotenv()
logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "additional_companies.yaml"

QUERIES_PER_RUN = 2  # 2/day (was 3)

# Query templates — each company gets one of these rotated by day
QUERY_TEMPLATES = [
    "{company} Finance Operations Manager",
    "{company} Finance Manager",
    "{company} Procure to Pay Manager",
]


def _load_monitored() -> list[dict]:
    """Load all search-monitored companies from config."""
    if not CONFIG_PATH.exists():
        logger.warning(f"No additional companies config at {CONFIG_PATH}")
        return []

    with open(CONFIG_PATH) as f:
        config = yaml.safe_load(f)

    companies = []
    search = config.get("search_monitored", {})
    for platform_type in ("workday", "icims", "custom"):
        for entry in search.get(platform_type) or []:
            companies.append({
                "name": entry["name"],
                "careers_url": entry.get("careers_url", ""),
                "platform_type": platform_type,
            })

    return companies


def _select_batch(companies: list[dict], n: int = QUERIES_PER_RUN) -> list[dict]:
    """Pick n companies based on day-of-year rotation."""
    if not companies:
        return []
    day = datetime.now().timetuple().tm_yday
    start = (day * n) % len(companies)
    batch = []
    for i in range(min(n, len(companies))):
        idx = (start + i) % len(companies)
        batch.append(companies[idx])
    return batch


def _build_query(company_name: str) -> str:
    """Build a search query for a company, rotating template by day."""
    day = datetime.now().timetuple().tm_yday
    template = QUERY_TEMPLATES[day % len(QUERY_TEMPLATES)]
    return template.format(company=company_name)


def _parse_job(result: dict, company_name: str) -> Job:
    """Convert a SerpAPI google_jobs result into a Job."""
    return Job(
        title=result.get("title", ""),
        company=result.get("company_name", company_name),
        location=result.get("location", ""),
        description=result.get("description", ""),
        url=result.get("share_link", result.get("link", "")),
        source="serpapi_company",
        posted_date=normalize_posted_date(
            result.get("detected_extensions", {}).get("posted_at")
        ),
    )


def fetch_jobs(profile: dict, db=None) -> list[Job]:
    """
    Fetch jobs for company-targeted SERP queries.

    Uses the unified SERP provider chain (SerpAPI → SearchAPI.io → Serper.dev).
    In development mode: uses cached data only.
    In production mode: real API calls with automatic provider fallback.
    """
    companies = _load_monitored()
    if not companies:
        logger.info("No search-monitored companies configured")
        return []

    batch = _select_batch(companies, QUERIES_PER_RUN)
    mode = get_mode()

    # Development mode: cached data only
    if not is_production():
        logger.info(f"Company SERP [{mode}]: loading cached data for {len(batch)} companies")
        jobs = []
        for company in batch:
            query = _build_query(company["name"])
            cached = load_cache(query, engine="google_jobs")
            if cached:
                job_results = cached.get("jobs_results", [])
                for result in job_results:
                    jobs.append(_parse_job(result, company["name"]))
                logger.info(f"  Cached: {company['name']} -> {len(job_results)} results")
            else:
                logger.info(f"  No cache: {company['name']} -> 0 results")
        logger.info(f"Company SERP [{mode}]: {len(jobs)} jobs from cache")
        return jobs

    # Production mode — use unified provider chain
    logger.info(f"Company SERP [production]: searching {len(batch)} of {len(companies)} companies")

    jobs = []

    for company in batch:
        if is_blocked(company["name"]):
            logger.info(f"  {company['name']}: BLOCKED — skipping")
            continue

        query = _build_query(company["name"])
        logger.info(f"  Company query: {query!r}")

        try:
            result = search_google_jobs(query, db=db)

            if result is None:
                logger.warning(f"  All SERP providers failed for {company['name']}")
                continue

            # Cache raw response for dev mode
            save_cache(query, result.raw, engine="google_jobs")

            job_results = result.jobs
            logger.info(f"  Found {len(job_results)} results for {company['name']} (via {result.provider})")

            for job_result in job_results:
                jobs.append(_parse_job(job_result, company["name"]))

            # Update search monitor in DB
            if db:
                try:
                    db.update_search_monitor(company["name"], len(job_results))
                except Exception:
                    pass

        except Exception as e:
            logger.error(f"  SERP exception for {company['name']}: {e}")
            continue

    logger.info(f"Company SERP [production]: {len(jobs)} total jobs")
    return jobs


def init_search_monitor(db):
    """Initialize the search_monitor table with all monitored companies."""
    companies = _load_monitored()
    if not companies:
        return

    for i, company in enumerate(companies):
        batch_group = i // QUERIES_PER_RUN
        query = _build_query(company["name"])
        db.upsert_search_monitor(company["name"], query, batch_group)

    logger.info(f"Search monitor: initialized {len(companies)} companies in {len(companies) // QUERIES_PER_RUN + 1} batches")
