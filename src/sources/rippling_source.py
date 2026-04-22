"""
Rippling ATS job board source.

Fetches jobs from Rippling career pages for companies listed
in config/companies.yaml under the 'rippling' section.

The page is a Next.js SSR app with job data embedded in
<script id="__NEXT_DATA__">. Each company's board is at:
  https://ats.rippling.com/en-US/{slug}/jobs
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

from src.blocker import is_blocked
from src.models import Job

logger = logging.getLogger(__name__)

COMPANIES_PATH = Path(__file__).parent.parent.parent / "config" / "companies.yaml"
PAGE_TEMPLATE = "https://ats.rippling.com/en-US/{slug}/jobs"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 1.0  # polite: HTML source
USER_AGENT = "JobHunter/1.0 (personal job search tool)"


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
        return config.get("rippling", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _extract_next_data(html: str) -> dict | None:
    """Extract __NEXT_DATA__ JSON from the HTML page."""
    match = re.search(
        r'<script\s+id="__NEXT_DATA__"\s+type="application/json">(.*?)</script>',
        html, re.DOTALL
    )
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError as e:
        logger.debug(f"Rippling __NEXT_DATA__ parse error: {e}")
        return None


def _extract_jobs_from_next_data(data: dict) -> tuple[list[dict], int]:
    """Extract job items and total count from __NEXT_DATA__ dehydrated queries."""
    try:
        queries = data["props"]["pageProps"]["dehydratedState"]["queries"]
        for query in queries:
            query_key = query.get("queryKey", [])
            if len(query_key) >= 3 and query_key[2] == "job-posts":
                state_data = query.get("state", {}).get("data", {})
                # Direct items (current format)
                items = state_data.get("items", [])
                total = state_data.get("totalItems", len(items))
                if items:
                    return items, total
                # Legacy pages format
                pages = state_data.get("pages", [])
                all_items = []
                for page in pages:
                    all_items.extend(page.get("items", []))
                if all_items:
                    return all_items, total
    except (KeyError, IndexError, TypeError):
        pass
    return [], 0


def _parse_job(raw: dict, company_name: str) -> Job:
    """Convert a Rippling job item into a Job."""
    title = raw.get("name", "")
    job_id = raw.get("id", "")
    url = raw.get("url", "")

    # Location
    locations = raw.get("locations", [])
    loc_parts = []
    workplace_type = ""
    for loc in locations:
        name = loc.get("name", "")
        if name:
            loc_parts.append(name)
        wt = loc.get("workplaceType", "")
        if wt:
            workplace_type = wt

    location = "; ".join(loc_parts)
    if workplace_type == "REMOTE":
        location = f"{location} (Remote)" if location else "Remote"
    elif workplace_type == "HYBRID":
        location = f"{location} (Hybrid)" if location else "Hybrid"

    # Department
    dept = (raw.get("department") or {}).get("name", "")

    return Job(
        title=title,
        company=company_name,
        location=location,
        description="",  # listing doesn't include descriptions
        url=url,
        source="rippling",
        posted_date="",
        job_id=job_id,
    )


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single Rippling company."""
    slug = company["slug"]
    name = company["name"]

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = PAGE_TEMPLATE.format(slug=slug)
    time.sleep(RATE_LIMIT_DELAY)

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT,
                            headers={"User-Agent": USER_AGENT})

        if resp.status_code == 404:
            logger.warning(f"Rippling 404 for {name} (slug={slug!r})")
            return [], True, name

        if resp.status_code == 429:
            logger.warning(f"Rippling rate limited for {name} (slug={slug!r})")
            return [], True, name

        resp.raise_for_status()

        next_data = _extract_next_data(resp.text)
        if not next_data:
            logger.warning(f"Rippling: no __NEXT_DATA__ for {name}")
            return [], True, name

        raw_jobs, total_items = _extract_jobs_from_next_data(next_data)
        if not raw_jobs:
            logger.info(f"  {name}: 0 jobs")
            return [], False, name

        jobs = [_parse_job(raw, name) for raw in raw_jobs]

        # Handle pagination if there are more pages
        if total_items > len(jobs):
            build_id = next_data.get("buildId", "")
            page_num = 1
            while len(jobs) < total_items and build_id:
                time.sleep(0.5)
                data_url = (
                    f"https://ats.rippling.com/_next/data/{build_id}/en-US/{slug}/jobs.json"
                    f"?page={page_num}&pageSize=20&slug={slug}"
                )
                try:
                    page_resp = requests.get(data_url, timeout=REQUEST_TIMEOUT,
                                             headers={"User-Agent": USER_AGENT})
                    if page_resp.status_code != 200:
                        break
                    page_data = page_resp.json()
                    page_queries = page_data.get("pageProps", {}).get("dehydratedState", {}).get("queries", [])
                    new_items = []
                    for pq in page_queries:
                        if len(pq.get("queryKey", [])) >= 3 and pq["queryKey"][2] == "job-posts":
                            state_data = pq.get("state", {}).get("data", {})
                            new_items.extend(state_data.get("items", []))
                    if not new_items:
                        break
                    jobs.extend(_parse_job(item, name) for item in new_items)
                    page_num += 1
                except Exception:
                    break

        logger.info(f"  {name}: {len(jobs)} jobs")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"Rippling timeout for {name} (slug={slug!r})")
        return [], True, name
    except Exception as e:
        logger.error(f"Rippling error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all Rippling companies (parallel, max 3)."""
    if os.getenv("ENABLE_RIPPLING", "true").lower() == "false":
        logger.info("Rippling: disabled via ENABLE_RIPPLING=false")
        return []

    companies = _load_companies()
    if not companies:
        logger.warning("No Rippling companies configured")
        return []

    logger.info(f"Rippling: checking {len(companies)} companies (parallel)")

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
        f"Rippling: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
