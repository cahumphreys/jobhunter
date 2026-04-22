"""
Pinpoint ATS job board source.

Fetches jobs from Pinpoint public JSON APIs for companies listed
in config/companies.yaml under the 'pinpoint' section.

Pinpoint boards expose a JSON endpoint at:
  https://{slug}.pinpointhq.com/postings
returning {"data": [...]} with all job postings including full descriptions.
"""

import logging
import re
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
API_TEMPLATE = "https://{slug}.pinpointhq.com/postings"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 1.0  # be polite — 1s between requests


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
    # Remove <!--block--> comments that Pinpoint inserts
    html = re.sub(r"<!--.*?-->", "", html)
    stripper = _HTMLStripper()
    stripper.feed(html)
    return stripper.get_text()


def _load_companies() -> list[dict]:
    """Load Pinpoint companies from config/companies.yaml."""
    try:
        with open(COMPANIES_PATH) as f:
            config = yaml.safe_load(f)
        return config.get("pinpoint", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _parse_job(raw: dict, company_name: str) -> Job:
    """Convert a Pinpoint JSON posting into a Job."""
    # Build location string from nested location object + workplace type
    loc_obj = raw.get("location") or {}
    loc_parts = []
    if loc_obj.get("city"):
        loc_parts.append(loc_obj["city"])
    if loc_obj.get("name"):
        loc_parts.append(loc_obj["name"])
    location = ", ".join(loc_parts) if loc_parts else ""

    workplace = raw.get("workplace_type_text", "")
    if workplace and workplace.lower() in ("remote", "hybrid"):
        location = f"{location} ({workplace})" if location else workplace

    # Combine description sections — only for potentially relevant titles
    description = ""
    if is_potentially_relevant(raw.get("title", "")):
        desc_parts = []
        for field in ("description", "key_responsibilities",
                      "skills_knowledge_expertise", "benefits"):
            html = raw.get(field, "")
            if html:
                desc_parts.append(_strip_html(html))
        description = "\n\n".join(desc_parts)

    # Extract posted date from deadline or use None
    posted_date = raw.get("deadline_at")

    return Job(
        title=raw.get("title", ""),
        company=company_name,
        location=location,
        description=description,
        url=raw.get("url", ""),
        source="pinpoint",
        posted_date=posted_date,
        job_id=raw.get("id", ""),
    )


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single Pinpoint company. Returns (jobs, failed, name)."""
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
            logger.warning(f"Pinpoint 404 for {name} (slug={slug!r}) — wrong slug?")
            return [], True, name

        resp.raise_for_status()
        data = resp.json()
        postings = data.get("data", [])

        jobs = []
        for raw_job in postings:
            jobs.append(_parse_job(raw_job, name))

        logger.info(f"  {name}: {len(postings)} jobs")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"Pinpoint timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"Pinpoint error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """
    Fetch jobs from all Pinpoint companies (parallel).

    Args:
        profile: Parsed profile.yaml dict (reserved for filtering).

    Returns:
        List of Job objects found across all companies.
    """
    companies = _load_companies()
    if not companies:
        logger.warning("No Pinpoint companies configured")
        return []

    logger.info(f"Pinpoint: checking {len(companies)} companies (parallel)")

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
        f"Pinpoint: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
