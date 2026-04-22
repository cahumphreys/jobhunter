"""
Greenhouse job board source.

Two-stage fetching for performance:
  Stage 1 (fast): GET /v1/boards/{slug}/jobs (no content param)
    Returns titles + metadata only. ~13x smaller than content=true.
  Stage 2 (selective): GET /v1/boards/{slug}/jobs/{id}
    Full descriptions only for potentially relevant titles.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path

import requests
import yaml

from src.blocker import is_blocked
from src.models import Job
from src.title_filter import is_potentially_relevant

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
API_BASE = "https://boards-api.greenhouse.io/v1/boards"
REQUEST_TIMEOUT = 8
DETAIL_TIMEOUT = 5
RATE_LIMIT_DELAY = 0.5


class _HTMLStripper(HTMLParser):
    """Simple HTML tag stripper."""

    def __init__(self):
        super().__init__()
        self.result = StringIO()

    def handle_data(self, data):
        self.result.write(data)

    def get_text(self):
        return self.result.getvalue()


def _strip_html(html: str) -> str:
    """Remove HTML tags, returning plain text."""
    if not html:
        return ""
    stripper = _HTMLStripper()
    stripper.feed(html)
    return stripper.get_text()


def _load_companies() -> list[dict]:
    """Load Greenhouse companies from config/companies.yaml."""
    try:
        with open(COMPANIES_PATH) as f:
            config = yaml.safe_load(f)
        return config.get("greenhouse", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _fetch_detail(slug: str, job_id: str) -> str:
    """Fetch full job description from per-job endpoint."""
    url = f"{API_BASE}/{slug}/jobs/{job_id}"
    try:
        resp = requests.get(url, timeout=DETAIL_TIMEOUT)
        if resp.status_code == 200:
            return _strip_html(resp.json().get("content", ""))
    except Exception as e:
        logger.debug(f"Greenhouse detail fetch failed for {slug}/{job_id}: {e}")
    return ""


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single company with two-stage approach."""
    slug = company["slug"]
    name = company["name"]
    t_start = time.time()

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    # Stage 1: Fetch listings without content (fast, small payload)
    url = f"{API_BASE}/{slug}/jobs"
    time.sleep(RATE_LIMIT_DELAY)  # per-thread rate limit

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)

        if resp.status_code == 404:
            logger.warning(f"Greenhouse 404 for {name} (slug={slug!r}) — wrong slug?")
            return [], True, name

        resp.raise_for_status()
        data = resp.json()
        company_jobs = data.get("jobs", [])

        if not company_jobs:
            elapsed = time.time() - t_start
            logger.info(f"  {name}: 0 jobs ({elapsed:.1f}s)")
            return [], False, name

        # Stage 2: Selective detail fetching
        jobs = []
        detail_fetched = 0
        detail_skipped = 0

        for raw_job in company_jobs:
            title = raw_job.get("title", "")
            location = raw_job.get("location", {}).get("name", "")
            job_id = str(raw_job.get("id", ""))
            job_url = raw_job.get("absolute_url", "")

            description = ""
            if is_potentially_relevant(title):
                time.sleep(0.15)  # light rate limit for detail calls
                description = _fetch_detail(slug, job_id)
                detail_fetched += 1
            else:
                detail_skipped += 1

            jobs.append(Job(
                title=title,
                company=name,
                location=location,
                description=description,
                url=job_url,
                source="greenhouse",
                posted_date=raw_job.get("updated_at"),
                job_id=job_id,
            ))

        elapsed = time.time() - t_start
        logger.info(
            f"  {name}: {len(company_jobs)} jobs, {detail_fetched} details, "
            f"{detail_skipped} skipped ({elapsed:.1f}s)"
        )
        return jobs, False, name

    except requests.Timeout:
        elapsed = time.time() - t_start
        logger.warning(f"Greenhouse timeout for {name} (slug={slug!r}) ({elapsed:.1f}s)")
        return [], True, name
    except Exception as e:
        elapsed = time.time() - t_start
        logger.error(f"Greenhouse error for {name} (slug={slug!r}): {e} ({elapsed:.1f}s)")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """
    Fetch jobs from all Greenhouse companies (parallel).

    Args:
        profile: Parsed profile.yaml dict (unused currently, reserved for filtering).

    Returns:
        List of Job objects found across all companies.
    """
    companies = _load_companies()
    if not companies:
        logger.warning("No Greenhouse companies configured")
        return []

    logger.info(f"Greenhouse: checking {len(companies)} companies (parallel)")

    jobs = []
    failures = 0

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {pool.submit(_fetch_one_company, c): c for c in companies}
        for future in as_completed(futures):
            company_jobs, failed, name = future.result()
            jobs.extend(company_jobs)
            if failed:
                failures += 1

    logger.info(
        f"Greenhouse: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
