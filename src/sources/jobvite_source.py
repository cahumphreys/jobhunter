"""
Jobvite job board source.

Fetches jobs from Jobvite career pages for companies listed
in config/companies.yaml under the 'jobvite' section.

Board URL: https://jobs.jobvite.com/{slug}
Job listings are in HTML tables. Individual job pages have
schema.org LD+JSON with full descriptions.
"""

import json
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
BOARD_TEMPLATE = "https://jobs.jobvite.com/{slug}"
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
        return config.get("jobvite", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _is_potentially_relevant(title: str) -> bool:
    return _title_relevant(title)


def _fetch_description(job_url: str) -> str:
    """Fetch full description from individual Jobvite job page via LD+JSON."""
    try:
        resp = requests.get(job_url, timeout=REQUEST_TIMEOUT,
                            headers={"User-Agent": USER_AGENT})
        if resp.status_code != 200:
            return ""
        soup = BeautifulSoup(resp.text, "html.parser")
        ld_json = soup.find("script", type="application/ld+json")
        if ld_json:
            data = json.loads(ld_json.string)
            desc = data.get("description", "")
            return _strip_html(desc)
    except Exception as e:
        logger.debug(f"Jobvite description fetch failed: {e}")
    return ""


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single Jobvite company."""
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

        # Jobvite redirects to support page for invalid slugs
        if "jobvite.com/support" in resp.url or "invalid=1" in resp.url:
            logger.warning(f"Jobvite invalid slug for {name} (slug={slug!r})")
            return [], True, name

        if resp.status_code == 404:
            logger.warning(f"Jobvite 404 for {name} (slug={slug!r})")
            return [], True, name

        if resp.status_code == 429:
            logger.warning(f"Jobvite rate limited for {name} (slug={slug!r})")
            return [], True, name

        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")

        # Parse job listings from table rows
        job_rows = soup.find_all("tr", class_=re.compile(r"jv-job-list"))
        if not job_rows:
            # Try alternate: look for td with jv-job-list-name class
            name_cells = soup.find_all("td", class_="jv-job-list-name")
            if not name_cells:
                logger.info(f"  {name}: 0 jobs")
                return [], False, name

            jobs = []
            detail_fetched = 0
            for cell in name_cells:
                link = cell.find("a")
                if not link:
                    continue
                title = link.get_text(strip=True)
                job_href = link.get("href", "")
                job_url = f"https://jobs.jobvite.com{job_href}" if job_href.startswith("/") else job_href
                job_id = re.search(r"/job/([a-zA-Z0-9]+)", job_href)
                job_id = job_id.group(1) if job_id else ""

                # Location from sibling td
                location = ""
                row = cell.parent
                if row:
                    loc_cell = row.find("td", class_="jv-job-list-location")
                    if loc_cell:
                        location = loc_cell.get_text(strip=True)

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
                    source="jobvite",
                    posted_date="",
                    job_id=job_id,
                ))

            logger.info(f"  {name}: {len(jobs)} jobs ({detail_fetched} details fetched)")
            return jobs, False, name

        # Standard table row parsing
        jobs = []
        detail_fetched = 0
        for row in job_rows:
            name_cell = row.find("td", class_="jv-job-list-name")
            if not name_cell:
                continue

            link = name_cell.find("a")
            if not link:
                continue

            title = link.get_text(strip=True)
            job_href = link.get("href", "")
            job_url = f"https://jobs.jobvite.com{job_href}" if job_href.startswith("/") else job_href
            job_id_match = re.search(r"/job/([a-zA-Z0-9]+)", job_href)
            job_id = job_id_match.group(1) if job_id_match else ""

            loc_cell = row.find("td", class_="jv-job-list-location")
            location = loc_cell.get_text(strip=True) if loc_cell else ""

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
                source="jobvite",
                posted_date="",
                job_id=job_id,
            ))

        logger.info(f"  {name}: {len(jobs)} jobs ({detail_fetched} details fetched)")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"Jobvite timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"Jobvite error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all Jobvite companies (parallel, max 3)."""
    if os.getenv("ENABLE_JOBVITE", "true").lower() == "false":
        logger.info("Jobvite: disabled via ENABLE_JOBVITE=false")
        return []

    companies = _load_companies()
    if not companies:
        logger.warning("No Jobvite companies configured")
        return []

    logger.info(f"Jobvite: checking {len(companies)} companies (parallel)")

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
        f"Jobvite: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
