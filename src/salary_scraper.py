"""
Secondary salary scraper — fetches compensation from job page structured data.

Some ATS platforms (Ashby, Greenhouse) include salary in structured data
(schema.org/JobPosting JSON-LD or pay-range HTML) on the rendered page but
NOT in their API responses. This module fetches those pages and extracts salary.

Prioritises US-located jobs (most likely to have pay transparency data).
"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from bs4 import BeautifulSoup

from src.database import Database
from src.salary_parser import extract_salary

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 12
RATE_LIMIT_DELAY = 0.15  # seconds between requests
MAX_WORKERS = 6  # parallel fetches
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"

_session = None


def _get_session() -> requests.Session:
    global _session
    if _session is None:
        _session = requests.Session()
        _session.headers["User-Agent"] = USER_AGENT
    return _session


def _extract_jsonld_salary(soup: BeautifulSoup) -> dict | None:
    """Extract salary from JSON-LD structured data."""
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
        except (json.JSONDecodeError, TypeError):
            continue

        items = data if isinstance(data, list) else [data]

        for item in items:
            if item.get("@type") != "JobPosting":
                continue

            salary = item.get("baseSalary")
            if not salary:
                continue

            value = salary.get("value", {})
            min_val = value.get("minValue")
            max_val = value.get("maxValue")
            unit = value.get("unitText", "YEAR")
            currency = salary.get("currency", "USD")

            if currency != "USD" or not min_val:
                continue

            min_val = float(min_val)
            max_val = float(max_val) if max_val else min_val

            if unit == "HOUR":
                min_val *= 2080
                max_val *= 2080
                sal_type = "hourly_converted"
            else:
                sal_type = "base"

            if min_val < 10_000 or max_val > 1_500_000:
                continue

            return {
                "min": int(min_val),
                "max": int(max_val),
                "raw": f"${min_val:,.0f}-${max_val:,.0f}",
                "type": sal_type,
            }
    return None


def _extract_payrange_html(soup: BeautifulSoup) -> dict | None:
    """Extract salary from Greenhouse pay-range divs."""
    divs = soup.find_all("div", class_="pay-range")
    if not divs:
        return None
    # Get the text from the first pay-range div and run it through the parser
    text = divs[0].get_text(" ", strip=True)
    return extract_salary(text)


def _fetch_page_salary(url: str) -> dict | None:
    """Fetch a job page and extract salary from structured data."""
    try:
        resp = _get_session().get(url, timeout=REQUEST_TIMEOUT)
        if resp.status_code != 200:
            return None
        soup = BeautifulSoup(resp.text, "html.parser")
        # Try JSON-LD first (most reliable), then HTML pay-range divs
        return _extract_jsonld_salary(soup) or _extract_payrange_html(soup)
    except Exception as e:
        logger.debug(f"Failed to fetch {url}: {e}")
        return None


def _fetch_batch(urls: list[tuple[str, str]]) -> dict[str, dict]:
    """Fetch a batch of URLs in parallel, return {job_id: salary_dict}."""
    results = {}

    def _worker(job_id: str, url: str):
        sal = _fetch_page_salary(url)
        return job_id, sal

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {
            pool.submit(_worker, jid, url): jid
            for jid, url in urls
        }
        for future in as_completed(futures):
            job_id, sal = future.result()
            if sal:
                results[job_id] = sal

    return results


def backfill_salaries(db: Database, batch_size: int = 0) -> dict:
    """
    Backfill salary data by scraping job pages for structured compensation.

    Prioritises US-located jobs (California pay transparency).

    Args:
        db: Open Database connection.
        batch_size: Max jobs to process (0 = unlimited).

    Returns:
        Stats dict with counts.
    """
    cur = db.conn.cursor()

    # Find jobs missing salary — prioritise US locations
    query = """
        SELECT job_id, url, company, title FROM jobs
        WHERE (salary_min IS NULL OR salary_min = 0)
        AND (url LIKE '%ashbyhq.com%'
             OR url LIKE '%greenhouse.io%'
             OR url LIKE '%lever.co%')
        ORDER BY
            CASE
                WHEN location LIKE '%United States%' OR location LIKE '%US%'
                     OR location LIKE '%Remote%' OR location LIKE '%California%'
                     OR location LIKE '%San Francisco%' OR location LIKE '%New York%'
                     OR location LIKE '%Seattle%' OR location LIKE '%Austin%'
                THEN 0 ELSE 1
            END,
            score DESC
    """
    if batch_size > 0:
        query += f" LIMIT {batch_size}"

    rows = cur.execute(query).fetchall()
    total = len(rows)

    if total == 0:
        logger.info("Salary backfill: no jobs to process")
        return {"total": 0, "found": 0, "failed": 0, "examples": []}

    logger.info(f"Salary backfill: processing {total} jobs in parallel (workers={MAX_WORKERS})")

    found = 0
    failed = 0
    examples = []
    BATCH = 50

    for batch_start in range(0, total, BATCH):
        batch_rows = rows[batch_start : batch_start + BATCH]
        url_pairs = [(r["job_id"], r["url"]) for r in batch_rows]

        results = _fetch_batch(url_pairs)

        # Update DB
        for row in batch_rows:
            sal = results.get(row["job_id"])
            if sal:
                cur.execute(
                    "UPDATE jobs SET salary_min = ?, salary_max = ? WHERE job_id = ?",
                    (sal["min"], sal["max"], row["job_id"]),
                )
                found += 1
                if len(examples) < 8:
                    examples.append(
                        f"  {row['company']:20s} | {row['title'][:40]:40s} | "
                        f"${sal['min']:>9,}-${sal['max']:>9,}"
                    )
            else:
                failed += 1

        db.conn.commit()
        processed = min(batch_start + BATCH, total)
        logger.info(f"  Progress: {processed}/{total} — {found} found, {failed} no salary")

        # Brief pause between batches
        time.sleep(RATE_LIMIT_DELAY)

    logger.info(
        f"Salary backfill complete: {found}/{total} jobs got salary "
        f"({failed} had no structured data)"
    )
    if examples:
        logger.info("Sample extractions:")
        for ex in examples:
            logger.info(ex)

    return {"total": total, "found": found, "failed": failed, "examples": examples}
