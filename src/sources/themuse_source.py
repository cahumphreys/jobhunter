"""
The Muse job board source.

Fetches jobs from The Muse's free public API (no key required).
"""

import logging
import time

import requests

from src.models import Job

logger = logging.getLogger(__name__)

API_BASE = "https://www.themuse.com/api/public/jobs"
REQUEST_TIMEOUT = 10
RATE_LIMIT_DELAY = 0.5
MAX_PAGES = 3

# Queries to run: (category, location)
QUERIES = [
    ("Finance", "San Francisco, CA"),
    ("Finance", "Flexible / Remote"),
    ("Operations", "San Francisco, CA"),
    ("Operations", "Flexible / Remote"),
]


def _parse_job(raw: dict) -> Job:
    """Convert a Muse API job object into a Job."""
    title = raw.get("name", "")
    company = raw.get("company", {}).get("name", "")

    # Location: join multiple locations
    locations = raw.get("locations", [])
    location = ", ".join(loc.get("name", "") for loc in locations) if locations else ""

    # Description: Muse returns HTML in contents
    description = raw.get("contents", "")
    # Strip HTML tags simply
    import re
    description = re.sub(r"<[^>]+>", " ", description)
    description = re.sub(r"\s+", " ", description).strip()

    url = raw.get("refs", {}).get("landing_page", "")

    # Publication date
    posted_date = raw.get("publication_date")
    if posted_date and "T" in posted_date:
        posted_date = posted_date[:10]  # Just the date part

    return Job(
        title=title,
        company=company,
        location=location,
        description=description,
        url=url,
        source="themuse",
        posted_date=posted_date,
    )


def fetch_jobs(profile: dict) -> list[Job]:
    """
    Fetch jobs from The Muse public API.

    Args:
        profile: Parsed profile.yaml dict (reserved for filtering).

    Returns:
        List of Job objects.
    """
    logger.info(f"The Muse: running {len(QUERIES)} queries (up to {MAX_PAGES} pages each)")

    all_jobs = []
    seen_ids = set()
    failures = 0

    for query_idx, (category, location) in enumerate(QUERIES):
        for page in range(MAX_PAGES):
            params = {
                "category": category,
                "location": location,
                "page": page,
            }

            try:
                resp = requests.get(
                    API_BASE, params=params, timeout=REQUEST_TIMEOUT
                )

                if resp.status_code == 404:
                    break  # No more pages

                resp.raise_for_status()
                data = resp.json()

                results = data.get("results", [])
                if not results:
                    break  # No more results

                page_count = 0
                for raw in results:
                    job_id = str(raw.get("id", ""))
                    if job_id in seen_ids:
                        continue
                    seen_ids.add(job_id)

                    job = _parse_job(raw)
                    if job.title:
                        all_jobs.append(job)
                        page_count += 1

                logger.info(
                    f"  Muse [{category}/{location}] page {page}: {page_count} jobs"
                )

                # Check if there are more pages
                if page >= data.get("page_count", 0) - 1:
                    break

            except requests.Timeout:
                logger.warning(f"Muse timeout for {category}/{location} page {page}")
                failures += 1
                break
            except Exception as e:
                logger.error(f"Muse error for {category}/{location} page {page}: {e}")
                failures += 1
                break

            time.sleep(RATE_LIMIT_DELAY)

        # Small delay between different queries
        if query_idx < len(QUERIES) - 1:
            time.sleep(RATE_LIMIT_DELAY)

    logger.info(f"The Muse: {len(all_jobs)} total jobs ({failures} failures)")
    return all_jobs
