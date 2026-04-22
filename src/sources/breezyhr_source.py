"""
BreezyHR job board source.

Fetches jobs from BreezyHR JSON API for companies listed
in config/companies.yaml under the 'breezyhr' section.

Endpoint: https://{slug}.breezy.hr/json
Returns JSON array of job objects with title, location, department, URL.
Descriptions require a second fetch to individual job pages.
"""

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path

import requests
import yaml

from src.blocker import is_blocked
from src.models import Job
from src.title_filter import is_potentially_relevant as _title_relevant

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
API_TEMPLATE = "https://{slug}.breezy.hr/json"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 1.0  # polite: scraping-adjacent source
USER_AGENT = "JobHunter/1.0 (personal job search tool)"

_RELEVANT_KEYWORDS = {
    "finance", "accounting", "payroll", "procurement", "operations",
    "controller", "treasury", "audit", "compliance", "tax",
    "accounts payable", "accounts receivable", "fp&a", "billing",
    "manager", "director", "lead", "head", "senior", "program",
}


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
        return config.get("breezyhr", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _is_potentially_relevant(job_data: dict) -> bool:
    """Quick check if a job might be finance-relevant."""
    return _title_relevant(job_data.get("name", ""))


def _fetch_description(job_url: str) -> str:
    """Fetch job description from individual BreezyHR job page."""
    try:
        resp = requests.get(job_url, timeout=REQUEST_TIMEOUT,
                            headers={"User-Agent": USER_AGENT})
        if resp.status_code != 200:
            return ""
        # Extract description from og:description meta tag
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(resp.text, "html.parser")
        # Try the main description div
        desc_div = soup.find("div", class_="description")
        if desc_div:
            return _strip_html(str(desc_div))
        # Fallback to og:description
        og_desc = soup.find("meta", property="og:description")
        if og_desc and og_desc.get("content"):
            return og_desc["content"]
    except Exception as e:
        logger.debug(f"BreezyHR description fetch failed: {e}")
    return ""


def _parse_job(raw: dict, company_name: str) -> Job:
    """Convert a BreezyHR JSON job into a Job."""
    loc_data = raw.get("location", {}) or {}
    location = loc_data.get("name", "")

    if loc_data.get("is_remote"):
        remote_details = (loc_data.get("remote_details") or {}).get("value", "")
        if remote_details == "remote":
            location = f"{location} (Remote)" if location else "Remote"
        elif remote_details == "hybrid":
            location = f"{location} (Hybrid)" if location else "Hybrid"
        elif not location:
            location = "Remote"

    return Job(
        title=raw.get("name", ""),
        company=company_name,
        location=location,
        description="",  # filled later for relevant jobs
        url=raw.get("url", ""),
        source="breezyhr",
        posted_date=raw.get("published_date", ""),
        job_id=raw.get("id", ""),
    )


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single BreezyHR company."""
    slug = company["slug"]
    name = company["name"]

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = API_TEMPLATE.format(slug=slug)
    time.sleep(RATE_LIMIT_DELAY)

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT,
                            headers={"User-Agent": USER_AGENT})

        if resp.status_code == 404:
            logger.warning(f"BreezyHR 404 for {name} (slug={slug!r})")
            return [], True, name

        if resp.status_code == 429:
            logger.warning(f"BreezyHR rate limited for {name} (slug={slug!r})")
            return [], True, name

        resp.raise_for_status()
        raw_jobs = resp.json()

        if not isinstance(raw_jobs, list):
            logger.warning(f"BreezyHR unexpected response for {name}")
            return [], True, name

        if not raw_jobs:
            logger.info(f"  {name}: 0 jobs")
            return [], False, name

        jobs = []
        detail_fetched = 0
        for raw in raw_jobs:
            job = _parse_job(raw, name)

            if _is_potentially_relevant(raw):
                time.sleep(0.5)
                job.description = _fetch_description(job.url)
                detail_fetched += 1

            jobs.append(job)

        logger.info(f"  {name}: {len(raw_jobs)} jobs ({detail_fetched} details fetched)")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"BreezyHR timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"BreezyHR error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all BreezyHR companies (parallel, max 3)."""
    if os.getenv("ENABLE_BREEZYHR", "true").lower() == "false":
        logger.info("BreezyHR: disabled via ENABLE_BREEZYHR=false")
        return []

    companies = _load_companies()
    if not companies:
        logger.warning("No BreezyHR companies configured")
        return []

    logger.info(f"BreezyHR: checking {len(companies)} companies (parallel)")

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
        f"BreezyHR: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
