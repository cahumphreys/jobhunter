"""
BuiltIn job board source.

Scrapes job listings from BuiltIn's SF and Remote finance pages.
"""

import logging
import time
from pathlib import Path

import requests
import yaml

from src.models import Job

logger = logging.getLogger(__name__)

URLS = [
    ("San Francisco", "https://builtin.com/jobs/san-francisco/finance"),
    ("Remote", "https://builtin.com/jobs/remote/finance"),
]
REQUEST_TIMEOUT = 15
RATE_LIMIT_DELAY = 1.0
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"


def _parse_page(html: str, default_location: str) -> list[Job]:
    """Parse job cards from BuiltIn HTML."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    jobs = []

    # BuiltIn uses data-id attributes on job cards
    cards = soup.select("[data-id]")
    if not cards:
        # Fallback: look for common job card patterns
        cards = soup.select(".job-bounded-responsive, .job-card, [class*='JobCard']")

    for card in cards:
        try:
            # Title
            title_el = card.select_one("h2 a, h3 a, [class*='title'] a, a[data-job-slug]")
            if not title_el:
                continue
            title = title_el.get_text(strip=True)
            if not title:
                continue

            # URL
            href = title_el.get("href", "")
            url = f"https://builtin.com{href}" if href.startswith("/") else href

            # Company
            company_el = card.select_one("[class*='company'], [data-company], .company-title")
            company = company_el.get_text(strip=True) if company_el else "Unknown"

            # Location
            loc_el = card.select_one("[class*='location'], [data-location]")
            location = loc_el.get_text(strip=True) if loc_el else default_location

            # Description snippet
            desc_el = card.select_one("[class*='description'], [class*='snippet'], p")
            description = desc_el.get_text(strip=True) if desc_el else ""

            jobs.append(Job(
                title=title,
                company=company,
                location=location,
                description=description,
                url=url,
                source="builtin",
            ))
        except Exception as e:
            logger.debug(f"BuiltIn: failed to parse card: {e}")
            continue

    return jobs


def fetch_jobs(profile: dict) -> list[Job]:
    """
    Fetch finance jobs from BuiltIn SF and Remote pages.

    Args:
        profile: Parsed profile.yaml dict (reserved for filtering).

    Returns:
        List of Job objects.
    """
    logger.info(f"BuiltIn: checking {len(URLS)} pages")

    all_jobs = []
    failures = 0
    headers = {"User-Agent": USER_AGENT}

    for i, (label, url) in enumerate(URLS):
        try:
            resp = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)

            if resp.status_code == 403:
                logger.warning(f"BuiltIn 403 for {label} — may be rate limited")
                failures += 1
                continue

            if resp.status_code == 404:
                logger.warning(f"BuiltIn 404 for {label}")
                failures += 1
                continue

            resp.raise_for_status()

            jobs = _parse_page(resp.text, label)
            all_jobs.extend(jobs)
            logger.info(f"  BuiltIn {label}: {len(jobs)} jobs")

        except requests.Timeout:
            logger.warning(f"BuiltIn timeout for {label}")
            failures += 1
        except Exception as e:
            logger.error(f"BuiltIn error for {label}: {e}")
            failures += 1

        if i < len(URLS) - 1:
            time.sleep(RATE_LIMIT_DELAY)

    logger.info(
        f"BuiltIn: {len(all_jobs)} jobs from {len(URLS) - failures} pages "
        f"({failures} failures)"
    )
    return all_jobs
