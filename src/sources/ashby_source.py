"""
Ashby job board source.

Fetches jobs from Ashby public posting APIs for companies listed
in config/companies.yaml.

Ashby returns all jobs with descriptions inline in a single call,
so we use the title pre-filter to skip extracting descriptions for
irrelevant jobs (saves description processing and memory, though
not API calls).
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
from urllib.parse import quote

import requests
import yaml

from src.blocker import is_blocked
from src.models import Job
from src.title_filter import is_potentially_relevant

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
API_BASE = "https://api.ashbyhq.com/posting-api/job-board"
REQUEST_TIMEOUT = 10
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
    if not html:
        return ""
    stripper = _HTMLStripper()
    stripper.feed(html)
    return stripper.get_text()


def _load_companies() -> list[dict]:
    """Load Ashby companies from config/companies.yaml."""
    try:
        with open(COMPANIES_PATH) as f:
            config = yaml.safe_load(f)
        return config.get("ashby", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single company. Returns (jobs, failed, company_name)."""
    slug = company["slug"]
    name = company["name"]
    t_start = time.time()

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = f"{API_BASE}/{quote(slug)}"
    time.sleep(RATE_LIMIT_DELAY)  # per-thread rate limit

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)

        if resp.status_code == 404:
            logger.warning(f"Ashby 404 for {name} (slug={slug!r}) — wrong slug?")
            return [], True, name

        resp.raise_for_status()
        data = resp.json()
        company_jobs = data.get("jobs", [])

        jobs = []
        detail_fetched = 0
        detail_skipped = 0

        for raw_job in company_jobs:
            if not raw_job.get("isListed", True):
                continue

            title = raw_job.get("title", "")
            location = raw_job.get("location", "")
            if raw_job.get("isRemote"):
                location = f"{location} (Remote)" if location else "Remote"

            # Only extract description for potentially relevant titles
            description = ""
            if is_potentially_relevant(title):
                description = raw_job.get("descriptionPlain", "") or _strip_html(raw_job.get("descriptionHtml", ""))
                detail_fetched += 1
            else:
                detail_skipped += 1

            jobs.append(Job(
                title=title,
                company=name,
                location=location,
                description=description,
                url=raw_job.get("jobUrl", ""),
                source="ashby",
                posted_date=raw_job.get("publishedAt"),
                job_id=raw_job.get("id", ""),
            ))

        elapsed = time.time() - t_start
        logger.info(
            f"  {name}: {len(company_jobs)} jobs, {detail_fetched} relevant, "
            f"{detail_skipped} skipped ({elapsed:.1f}s)"
        )
        return jobs, False, name

    except requests.Timeout:
        elapsed = time.time() - t_start
        logger.warning(f"Ashby timeout for {name} (slug={slug!r}) ({elapsed:.1f}s)")
        return [], True, name
    except Exception as e:
        elapsed = time.time() - t_start
        logger.error(f"Ashby error for {name} (slug={slug!r}): {e} ({elapsed:.1f}s)")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """
    Fetch jobs from all Ashby companies (parallel).

    Args:
        profile: Parsed profile.yaml dict (reserved for filtering).

    Returns:
        List of Job objects found across all companies.
    """
    companies = _load_companies()
    if not companies:
        logger.warning("No Ashby companies configured")
        return []

    logger.info(f"Ashby: checking {len(companies)} companies (parallel)")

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
        f"Ashby: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
