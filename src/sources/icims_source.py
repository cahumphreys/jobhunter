"""
iCIMS job board source.

Fetches jobs from iCIMS career pages via their hidden JSON API.
iCIMS renders career pages client-side (JS), so BeautifulSoup cannot
parse them. However, the `/api/jobs` endpoint returns clean paginated
JSON with full descriptions.

API pattern:
    https://{careers_domain}/api/jobs?limit=100&page={n}

Response structure:
    {"jobs": [{"data": {"title", "description", "slug", "city", "state",
               "location_name", "categories", "apply_url", "posted_date"}}],
     "totalCount": 678}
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
REQUEST_TIMEOUT = 15
RATE_LIMIT_DELAY = 1.5
PAGE_SIZE = 100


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
    """Load iCIMS companies from config/companies.yaml."""
    try:
        with open(COMPANIES_PATH) as f:
            config = yaml.safe_load(f)
        return config.get("icims", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single iCIMS company. Returns (jobs, failed, company_name)."""
    careers_domain = company["careers_domain"]
    name = company["name"]
    # Some iCIMS sites have a different public domain for job URLs
    public_domain = company.get("public_domain", careers_domain)
    t_start = time.time()

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    api_base = f"https://{careers_domain}/api/jobs"
    ua = {"User-Agent": "JobHunter/1.0 (personal job search tool)"}

    jobs = []
    page = 1
    total_count = None
    detail_fetched = 0
    detail_skipped = 0

    try:
        while True:
            time.sleep(RATE_LIMIT_DELAY)
            params = {"limit": PAGE_SIZE, "page": page}
            resp = requests.get(api_base, params=params, headers=ua, timeout=REQUEST_TIMEOUT)

            if resp.status_code == 404:
                logger.warning(f"iCIMS 404 for {name} ({careers_domain}) — wrong domain?")
                return [], True, name

            resp.raise_for_status()
            data = resp.json()

            if total_count is None:
                total_count = data.get("totalCount", 0)
                logger.info(f"  {name}: {total_count} total jobs on iCIMS")

            page_jobs = data.get("jobs", [])
            if not page_jobs:
                break

            for raw_job in page_jobs:
                jd = raw_job.get("data", raw_job)

                title = jd.get("title", "")
                city = jd.get("city", "")
                state = jd.get("state", "")
                location_name = jd.get("location_name", "")
                location = location_name or f"{city}, {state}".strip(", ")

                slug = jd.get("slug", "")
                # Build the public-facing job URL
                apply_url = jd.get("apply_url", "")
                job_url = apply_url or f"https://{public_domain}/jobs/{slug}"

                # Only extract description for potentially relevant titles
                description = ""
                if is_potentially_relevant(title):
                    raw_desc = jd.get("description", "")
                    description = _strip_html(raw_desc) if "<" in raw_desc else raw_desc
                    detail_fetched += 1
                else:
                    detail_skipped += 1

                posted = jd.get("posted_date", jd.get("postedDate", ""))

                jobs.append(Job(
                    title=title,
                    company=name,
                    location=location,
                    description=description,
                    url=job_url,
                    source="icims",
                    posted_date=posted,
                    job_id=f"icims-{careers_domain}-{slug}" if slug else "",
                ))

            # Pagination: stop if we've fetched all pages
            fetched_so_far = page * PAGE_SIZE
            if fetched_so_far >= total_count or len(page_jobs) < PAGE_SIZE:
                break
            page += 1

        elapsed = time.time() - t_start
        logger.info(
            f"  {name}: {len(jobs)} jobs fetched ({detail_fetched} relevant, "
            f"{detail_skipped} skipped) in {page} page(s) ({elapsed:.1f}s)"
        )
        return jobs, False, name

    except requests.Timeout:
        elapsed = time.time() - t_start
        logger.warning(f"iCIMS timeout for {name} ({careers_domain}) ({elapsed:.1f}s)")
        return [], True, name
    except Exception as e:
        elapsed = time.time() - t_start
        logger.error(f"iCIMS error for {name} ({careers_domain}): {e} ({elapsed:.1f}s)")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """
    Fetch jobs from all iCIMS companies (parallel).

    Args:
        profile: Parsed profile.yaml dict (reserved for filtering).

    Returns:
        List of Job objects found across all companies.
    """
    companies = _load_companies()
    if not companies:
        logger.warning("No iCIMS companies configured")
        return []

    logger.info(f"iCIMS: checking {len(companies)} companies (parallel)")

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
        f"iCIMS: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
