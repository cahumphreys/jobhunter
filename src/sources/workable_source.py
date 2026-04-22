"""
Workable job board source.

Fetches jobs from Workable public APIs for companies listed
in config/companies.yaml under the 'workable' section.

Uses two endpoints:
  1. V3 Search API for listings: POST /api/v3/accounts/{slug}/jobs
  2. V2 Detail API for descriptions: GET /api/v2/accounts/{slug}/jobs/{shortcode}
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
from src.title_filter import is_potentially_relevant as _title_relevant

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
SEARCH_API = "https://apply.workable.com/api/v3/accounts/{slug}/jobs"
DETAIL_API = "https://apply.workable.com/api/v2/accounts/{slug}/jobs/{shortcode}"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 0.5

# Keywords in title/department that suggest a finance-relevant job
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
        return config.get("workable", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _is_potentially_relevant(job_data: dict) -> bool:
    """Quick check if a job might be finance-relevant (to avoid fetching all descriptions)."""
    return _title_relevant(job_data.get("title", ""))


def _fetch_detail(slug: str, shortcode: str) -> str:
    """Fetch full job description from the V2 detail endpoint."""
    url = DETAIL_API.format(slug=slug, shortcode=shortcode)
    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200:
            data = resp.json()
            parts = []
            for field in ("description", "requirements", "benefits"):
                html = data.get(field, "")
                if html:
                    parts.append(_strip_html(html))
            return "\n\n".join(parts)
    except Exception as e:
        logger.debug(f"Workable detail fetch failed for {shortcode}: {e}")
    return ""


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single Workable company."""
    slug = company["slug"]
    name = company["name"]

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = SEARCH_API.format(slug=slug)
    time.sleep(RATE_LIMIT_DELAY)

    try:
        # V3 search API uses POST with a JSON body
        resp = requests.post(
            url,
            json={"query": "", "location": [], "department": [], "worktype": [], "remote": []},
            headers={"Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )

        if resp.status_code == 404:
            logger.warning(f"Workable 404 for {name} (slug={slug!r})")
            return [], True, name

        if resp.status_code == 429:
            logger.warning(f"Workable rate limited for {name} (slug={slug!r})")
            return [], True, name

        resp.raise_for_status()
        data = resp.json()
        raw_jobs = data.get("results", [])
        total = data.get("total", 0)

        if not raw_jobs:
            logger.info(f"  {name}: 0 jobs")
            return [], False, name

        # Paginate if there are more results
        while len(raw_jobs) < total:
            time.sleep(0.3)
            next_token = data.get("nextPage")
            if not next_token:
                break
            resp = requests.post(
                url,
                json={"query": "", "location": [], "department": [], "worktype": [], "remote": [], "token": next_token},
                headers={"Content-Type": "application/json"},
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code != 200:
                break
            data = resp.json()
            page_results = data.get("results", [])
            if not page_results:
                break
            raw_jobs.extend(page_results)

        jobs = []
        detail_fetched = 0
        for raw_job in raw_jobs:
            shortcode = raw_job.get("shortcode", "")
            title = raw_job.get("title", "")
            department = raw_job.get("department", "")

            # Build location
            loc_data = raw_job.get("location", {})
            if isinstance(loc_data, dict):
                loc_parts = [loc_data.get("city", ""), loc_data.get("region", ""), loc_data.get("country", "")]
                location = ", ".join(p for p in loc_parts if p)
            elif isinstance(loc_data, str):
                location = loc_data
            else:
                location = ""

            if raw_job.get("telecommuting"):
                location = f"{location} (Remote)" if location else "Remote"

            # Job URL
            job_url = raw_job.get("url", "")
            if not job_url and shortcode:
                job_url = f"https://apply.workable.com/{slug}/j/{shortcode}/"

            # Fetch description for relevant jobs only
            description = ""
            if _is_potentially_relevant(raw_job):
                time.sleep(0.2)
                description = _fetch_detail(slug, shortcode)
                detail_fetched += 1

            jobs.append(Job(
                title=title,
                company=name,
                location=location,
                description=description,
                url=job_url,
                source="workable",
                posted_date=raw_job.get("published_on"),
                job_id=shortcode,
            ))

        logger.info(f"  {name}: {len(raw_jobs)} jobs ({detail_fetched} details fetched)")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"Workable timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"Workable error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all Workable companies (parallel)."""
    companies = _load_companies()
    if not companies:
        logger.warning("No Workable companies configured")
        return []

    logger.info(f"Workable: checking {len(companies)} companies (parallel)")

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
        f"Workable: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
