"""
Teamtailor job board source.

Fetches jobs from Teamtailor RSS feeds for companies listed
in config/companies.yaml under the 'teamtailor' section.

Endpoint: https://{slug}.teamtailor.com/jobs.rss
Returns RSS 2.0 with tt: namespace (title, description, location, department).
"""

import logging
import os
import re
import time
import xml.etree.ElementTree as ET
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
RSS_TEMPLATE = "https://{slug}.teamtailor.com/jobs.rss"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 1.0  # polite: HTML/RSS source
USER_AGENT = "JobHunter/1.0 (personal job search tool)"

TT_NS = {"tt": "https://www.teamtailor.com/xml/rss"}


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
        return config.get("teamtailor", [])
    except Exception as e:
        logger.error(f"Failed to load companies config: {e}")
        return []


def _extract_job_id(url: str) -> str:
    """Extract numeric job ID from Teamtailor URL like /jobs/1234567-title."""
    match = re.search(r"/jobs/(\d+)", url)
    return match.group(1) if match else ""


def _parse_rss_item(item: ET.Element, company_name: str) -> Job:
    """Parse a single RSS item into a Job."""
    title = (item.findtext("title") or "").strip()
    link = (item.findtext("link") or "").strip()
    description_html = item.findtext("description") or ""
    pub_date = (item.findtext("pubDate") or "").strip()
    remote_status = (item.findtext("remoteStatus") or "").strip()
    department = (item.findtext("tt:department", namespaces=TT_NS) or "").strip()

    # Location from tt:locations
    location_parts = []
    locations_el = item.find("tt:locations", namespaces=TT_NS)
    if locations_el is not None:
        for loc in locations_el.findall("tt:location", namespaces=TT_NS):
            city = (loc.findtext("tt:city", namespaces=TT_NS) or "").strip()
            country = (loc.findtext("tt:country", namespaces=TT_NS) or "").strip()
            if city and country:
                location_parts.append(f"{city}, {country}")
            elif city:
                location_parts.append(city)
            elif country:
                location_parts.append(country)

    location = "; ".join(location_parts) if location_parts else ""

    if remote_status == "fully":
        location = f"{location} (Remote)" if location else "Remote"
    elif remote_status == "hybrid":
        location = f"{location} (Hybrid)" if location else "Hybrid"

    description = _strip_html(description_html) if is_potentially_relevant(title) else ""
    job_id = _extract_job_id(link)

    return Job(
        title=title,
        company=company_name,
        location=location,
        description=description,
        url=link,
        source="teamtailor",
        posted_date=pub_date,
        job_id=job_id,
    )


def _fetch_one_company(company: dict) -> tuple[list[Job], bool, str]:
    """Fetch jobs for a single Teamtailor company via RSS."""
    slug = company["slug"]
    name = company["name"]

    if is_blocked(name):
        logger.info(f"  {name}: BLOCKED — skipping")
        return [], False, name

    url = RSS_TEMPLATE.format(slug=slug)
    time.sleep(RATE_LIMIT_DELAY)

    try:
        resp = requests.get(url, timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT},
                            allow_redirects=True)

        if resp.status_code == 404:
            logger.warning(f"Teamtailor 404 for {name} (slug={slug!r})")
            return [], True, name

        if resp.status_code == 429:
            logger.warning(f"Teamtailor rate limited for {name} (slug={slug!r})")
            return [], True, name

        resp.raise_for_status()

        # Parse RSS XML
        root = ET.fromstring(resp.content)
        channel = root.find("channel")
        if channel is None:
            logger.warning(f"Teamtailor: no channel in RSS for {name}")
            return [], True, name

        items = channel.findall("item")
        if not items:
            logger.info(f"  {name}: 0 jobs")
            return [], False, name

        jobs = [_parse_rss_item(item, name) for item in items]
        logger.info(f"  {name}: {len(jobs)} jobs")
        return jobs, False, name

    except requests.Timeout:
        logger.warning(f"Teamtailor timeout for {name} (slug={slug!r})")
        return [], True, name
    except ET.ParseError as e:
        logger.warning(f"Teamtailor XML parse error for {name}: {e}")
        return [], True, name
    except Exception as e:
        logger.error(f"Teamtailor error for {name} (slug={slug!r}): {e}")
        return [], True, name


def fetch_jobs(profile: dict) -> list[Job]:
    """Fetch jobs from all Teamtailor companies (parallel, max 3)."""
    if os.getenv("ENABLE_TEAMTAILOR", "true").lower() == "false":
        logger.info("Teamtailor: disabled via ENABLE_TEAMTAILOR=false")
        return []

    companies = _load_companies()
    if not companies:
        logger.warning("No Teamtailor companies configured")
        return []

    logger.info(f"Teamtailor: checking {len(companies)} companies (parallel)")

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
        f"Teamtailor: {len(jobs)} jobs from {len(companies) - failures} companies "
        f"({failures} failures)"
    )
    return jobs
