"""
Recruitee job board source.

Fetches jobs from Recruitee public APIs for companies listed
in config/companies.yaml under the 'recruitee' section.

Endpoint: https://{slug}.recruitee.com/api/offers
Returns all offers with full descriptions inline (single request).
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

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
API_TEMPLATE = "https://{slug}.recruitee.com/api/offers"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 0.5


class _HTMLStripper(HTMLParser):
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
    try:
        with open(COMPANIES_PATH) as f:
            config = yaml.safe_load(f)
        return config.get("recruitee", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _parse_job(raw: dict, company_name: str) -> Job:
    """Convert a Recruitee offer into a Job."""
    # Location
    location = raw.get("location", "")
    if not location:
        parts = [raw.get("city", ""), raw.get("country", "")]
        location = ", ".join(p for p in parts if p)

    if raw.get("remote") and "remote" not in location.lower():
        location = f"{location} (Remote)" if location else "Remote"
    elif raw.get("hybrid") and "hybrid" not in location.lower():
        location = f"{location} (Hybrid)" if location else "Hybrid"

    # Description
    desc_parts = []
    for field in ("description", "requirements"):
        html = raw.get(field, "")
        if html:
            desc_parts.append(_strip_html(html))
    description = "\n\n".join(desc_parts)

    return Job(
        title=raw.get("title", ""),
        company=company_name,
        location=location,
        description=description,
        url=raw.get("careers_url", ""),
        source="recruitee",
        posted_date=raw.get("published_at", ""),
        job_id=str(raw.get("id", "")),
    )


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single Recruitee company."""
    slug = company["slug"]
    name = company["name"]

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = API_TEMPLATE.format(slug=slug)
    time.sleep(RATE_LIMIT_DELAY)

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)

        if resp.status_code == 404:
            logger.warning(f"Recruitee 404 for {name} (slug={slug!r})")
            return [], True, name

        resp.raise_for_status()
        data = resp.json()
        offers = data.get("offers", [])

        jobs = [_parse_job(offer, name) for offer in offers]
        logger.info(f"  {name}: {len(offers)} jobs")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"Recruitee timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"Recruitee error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all Recruitee companies (parallel)."""
    companies = _load_companies()
    if not companies:
        logger.warning("No Recruitee companies configured")
        return []

    logger.info(f"Recruitee: checking {len(companies)} companies (parallel)")

    jobs = []
    failures = 0

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(_fetch_one_company, c): c for c in companies}
        for future in as_completed(futures):
            company_jobs, failed, name = future.result()
            jobs.extend(company_jobs)
            if failed:
                failures += 1

    logger.info(
        f"Recruitee: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
