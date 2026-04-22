"""
Lever job board source.

Fetches jobs from Lever public posting APIs for companies listed
in config/companies.yaml.
"""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path

import requests
import yaml

from src.blocker import is_blocked
from src.models import Job

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
API_BASE = "https://api.lever.co/v0/postings"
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


def _epoch_ms_to_iso(epoch_ms: int) -> str:
    """Convert epoch milliseconds to ISO date string."""
    dt = datetime.fromtimestamp(epoch_ms / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%d")


def _build_description(posting: dict) -> str:
    """
    Build a plain-text description from Lever's posting structure.

    Lever returns description text plus lists of requirements/responsibilities
    in the 'lists' field, each with content items containing HTML text.
    """
    parts = []

    # Main description text
    desc_plain = _strip_html(posting.get("descriptionPlain", ""))
    if desc_plain:
        parts.append(desc_plain)

    # Additional detail (sometimes present)
    additional_plain = _strip_html(posting.get("additionalPlain", ""))
    if additional_plain:
        parts.append(additional_plain)

    # Lists (e.g. "What you'll do", "Requirements")
    for section in posting.get("lists", []):
        header = section.get("text", "")
        if header:
            parts.append(f"\n{header}")
        for item in section.get("content", []):
            plain = _strip_html(item)
            if plain:
                parts.append(f"- {plain}")

    return "\n".join(parts)


def _load_companies() -> list[dict]:
    """Load Lever companies from config/companies.yaml."""
    try:
        with open(COMPANIES_PATH) as f:
            config = yaml.safe_load(f)
        return config.get("lever", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _parse_job(posting: dict, company_name: str) -> Job:
    """Convert a Lever API posting into a Job."""
    categories = posting.get("categories", {})
    location = categories.get("location", "")
    created_at = posting.get("createdAt")
    posted_date = _epoch_ms_to_iso(created_at) if created_at else None

    return Job(
        title=posting.get("text", ""),
        company=company_name,
        location=location,
        description=_build_description(posting),
        url=posting.get("hostedUrl", ""),
        source="lever",
        posted_date=posted_date,
        job_id=posting.get("id", ""),
    )


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single company. Returns (jobs, failed, company_name)."""
    slug = company["slug"]
    name = company["name"]

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = f"{API_BASE}/{slug}"
    time.sleep(RATE_LIMIT_DELAY)  # per-thread rate limit

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)

        if resp.status_code == 404:
            logger.warning(f"Lever 404 for {name} (slug={slug!r}) — wrong slug?")
            return [], True, name

        resp.raise_for_status()
        postings = resp.json()

        if not isinstance(postings, list):
            logger.warning(f"Lever unexpected response for {name}: not a list")
            return [], True, name

        jobs = [_parse_job(posting, name) for posting in postings]
        logger.info(f"  {name}: {len(postings)} postings")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"Lever timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"Lever error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """
    Fetch jobs from all Lever companies (parallel).

    Args:
        profile: Parsed profile.yaml dict (reserved for filtering).

    Returns:
        List of Job objects found across all companies.
    """
    companies = _load_companies()
    if not companies:
        logger.warning("No Lever companies configured")
        return []

    logger.info(f"Lever: checking {len(companies)} companies (parallel)")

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
        f"Lever: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
