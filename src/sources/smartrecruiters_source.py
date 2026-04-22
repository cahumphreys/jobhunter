"""
SmartRecruiters job board source.

Fetches jobs from SmartRecruiters public API for companies listed
in config/companies.yaml under the 'smartrecruiters' section.

Two-stage fetching:
  Stage 1 (fast): GET /v1/companies/{slug}/postings — titles/metadata only
  Stage 2 (selective): GET /v1/companies/{slug}/postings/{id} — full
    descriptions only for potentially relevant titles (finance/ops)

Note: SmartRecruiters slugs are case-sensitive (e.g. "Visa" not "visa").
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
API_BASE = "https://api.smartrecruiters.com/v1/companies"
REQUEST_TIMEOUT = 5  # reduced from 10 — fail fast
DETAIL_TIMEOUT = 5
RATE_LIMIT_DELAY = 0.5
PAGE_LIMIT = 100
MAX_PAGES = 3  # max pagination pages per company (300 jobs cap)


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
        return config.get("smartrecruiters", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _fetch_detail(slug: str, job_id: str) -> tuple[str, str]:
    """Fetch full job description. Returns (description, posting_url)."""
    url = f"{API_BASE}/{slug}/postings/{job_id}"
    try:
        resp = requests.get(url, timeout=DETAIL_TIMEOUT)
        if resp.status_code == 200:
            data = resp.json()
            posting_url = data.get("postingUrl", "")
            job_ad = data.get("jobAd", {})
            sections = job_ad.get("sections", {})
            parts = []
            for key in ("jobDescription", "qualifications",
                        "additionalInformation", "companyDescription"):
                section = sections.get(key, {})
                html = section.get("text", "")
                if html:
                    parts.append(_strip_html(html))
            return "\n\n".join(parts), posting_url
    except Exception as e:
        logger.debug(f"SmartRecruiters detail fetch failed for {job_id}: {e}")
    return "", ""


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single SmartRecruiters company."""
    slug = company["slug"]
    name = company["name"]
    t_start = time.time()

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    time.sleep(RATE_LIMIT_DELAY)

    # ── Stage 1: Paginate through listings (titles + metadata) ──
    all_listings = []
    offset = 0
    pages = 0
    try:
        while pages < MAX_PAGES:
            url = f"{API_BASE}/{slug}/postings?limit={PAGE_LIMIT}&offset={offset}"
            resp = requests.get(url, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()

            total = data.get("totalFound", 0)
            content = data.get("content", [])
            all_listings.extend(content)
            pages += 1

            if not content or offset + PAGE_LIMIT >= total:
                break
            offset += PAGE_LIMIT
            time.sleep(0.2)

        if not all_listings:
            logger.info(f"  {name}: 0 jobs ({time.time() - t_start:.1f}s)")
            return [], False, name

        # ── Stage 2: Selective detail fetching ──
        jobs = []
        detail_fetched = 0
        detail_skipped = 0
        for listing in all_listings:
            title = listing.get("name", "")
            loc_data = listing.get("location", {})
            loc_parts = [
                loc_data.get("city", ""),
                loc_data.get("region", ""),
            ]
            location = ", ".join(p for p in loc_parts if p)
            if loc_data.get("remote"):
                location = f"{location} (Remote)" if location else "Remote"
            elif loc_data.get("hybrid"):
                location = f"{location} (Hybrid)" if location else "Hybrid"

            description = ""
            posting_url = ""
            job_id = str(listing.get("id", ""))

            if is_potentially_relevant(title):
                time.sleep(0.2)
                description, posting_url = _fetch_detail(slug, job_id)
                detail_fetched += 1
            else:
                detail_skipped += 1

            if not posting_url:
                posting_url = listing.get("ref", "")

            jobs.append(Job(
                title=title,
                company=name,
                location=location,
                description=description,
                url=posting_url,
                source="smartrecruiters",
                posted_date=listing.get("releasedDate"),
                job_id=job_id,
            ))

        elapsed = time.time() - t_start
        logger.info(
            f"  {name}: {len(all_listings)} jobs, {detail_fetched} details fetched, "
            f"{detail_skipped} skipped by title filter ({elapsed:.1f}s)"
        )
        return jobs, False, name

    except requests.Timeout:
        elapsed = time.time() - t_start
        logger.warning(f"SmartRecruiters timeout for {name} (slug={slug!r}) ({elapsed:.1f}s)")
        return [], True, name
    except Exception as e:
        elapsed = time.time() - t_start
        logger.error(f"SmartRecruiters error for {name} (slug={slug!r}): {e} ({elapsed:.1f}s)")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all SmartRecruiters companies (parallel)."""
    companies = _load_companies()
    if not companies:
        logger.warning("No SmartRecruiters companies configured")
        return []

    logger.info(f"SmartRecruiters: checking {len(companies)} companies (parallel)")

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
        f"SmartRecruiters: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
