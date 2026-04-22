"""
JazzHR job board source.

Fetches jobs from JazzHR public career pages for companies listed
in config/companies.yaml under the 'jazzhr' section.

Board URL: https://{slug}.applytojob.com/apply
No JSON API exists — HTML scraping with BeautifulSoup.
"""

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path

import requests
import yaml
from bs4 import BeautifulSoup

from src.blocker import is_blocked
from src.models import Job
from src.title_filter import is_potentially_relevant as _title_relevant

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
BOARD_TEMPLATE = "https://{slug}.applytojob.com/apply"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 1.0  # polite: HTML scraping source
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
        return config.get("jazzhr", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _is_potentially_relevant(title: str) -> bool:
    """Quick check if a job might be finance-relevant."""
    return _title_relevant(title)


def _fetch_description(job_url: str) -> str:
    """Fetch full job description from individual JazzHR job page."""
    try:
        resp = requests.get(job_url, timeout=REQUEST_TIMEOUT,
                            headers={"User-Agent": USER_AGENT})
        if resp.status_code != 200:
            return ""
        soup = BeautifulSoup(resp.text, "html.parser")
        desc_div = soup.find("div", id="job-description") or soup.find("div", class_="job_description")
        if desc_div:
            return _strip_html(str(desc_div))
    except Exception as e:
        logger.debug(f"JazzHR description fetch failed: {e}")
    return ""


def _extract_job_id(url: str) -> str:
    """Extract job ID from JazzHR URL like /apply/4xDRn3K7Sg/title."""
    match = re.search(r"/apply/([a-zA-Z0-9]+)/", url)
    return match.group(1) if match else ""


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single JazzHR company."""
    slug = company["slug"]
    name = company["name"]

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = BOARD_TEMPLATE.format(slug=slug)
    time.sleep(RATE_LIMIT_DELAY)

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT,
                            headers={"User-Agent": USER_AGENT},
                            allow_redirects=True)

        # JazzHR redirects to info.jazzhr.com for invalid slugs
        if "info.jazzhr.com" in resp.url or resp.status_code == 404:
            logger.warning(f"JazzHR 404/redirect for {name} (slug={slug!r})")
            return [], True, name

        if resp.status_code == 429:
            logger.warning(f"JazzHR rate limited for {name} (slug={slug!r})")
            return [], True, name

        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")

        # Check for "no open positions" message
        no_jobs = soup.find("h2", class_="page-title")
        if no_jobs and "no open positions" in no_jobs.get_text().lower():
            logger.info(f"  {name}: 0 jobs")
            return [], False, name

        # Parse job listings from list-group-items
        job_items = soup.find_all("li", class_="list-group-item")
        if not job_items:
            logger.info(f"  {name}: 0 jobs")
            return [], False, name

        jobs = []
        detail_fetched = 0
        for item in job_items:
            heading = item.find("h3", class_="list-group-item-heading")
            if not heading:
                continue

            link = heading.find("a")
            if not link:
                continue

            title = link.get_text(strip=True)
            job_url = link.get("href", "")
            if job_url and not job_url.startswith("http"):
                job_url = f"https://{slug}.applytojob.com{job_url}"

            job_id = _extract_job_id(job_url)

            # Extract location
            location = ""
            location_icon = item.find("i", class_="fa-map-marker")
            if location_icon and location_icon.parent:
                location = location_icon.parent.get_text(strip=True)

            # Fetch description for relevant jobs
            description = ""
            if _is_potentially_relevant(title) and job_url:
                time.sleep(0.5)
                description = _fetch_description(job_url)
                detail_fetched += 1

            jobs.append(Job(
                title=title,
                company=name,
                location=location,
                description=description,
                url=job_url,
                source="jazzhr",
                posted_date="",
                job_id=job_id,
            ))

        logger.info(f"  {name}: {len(jobs)} jobs ({detail_fetched} details fetched)")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"JazzHR timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"JazzHR error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all JazzHR companies (parallel, max 3)."""
    if os.getenv("ENABLE_JAZZHR", "true").lower() == "false":
        logger.info("JazzHR: disabled via ENABLE_JAZZHR=false")
        return []

    companies = _load_companies()
    if not companies:
        logger.warning("No JazzHR companies configured")
        return []

    logger.info(f"JazzHR: checking {len(companies)} companies (parallel)")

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
        f"JazzHR: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
