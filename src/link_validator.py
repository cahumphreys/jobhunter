"""
Dead link detection for job postings.

Validates that job URLs still point to active postings. Handles
platform-specific quirks (Ashby returns 200 for removed postings,
Greenhouse returns 404, etc.).

Called during each pipeline run for high-scoring jobs (60+) that
haven't been validated recently.
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

VALIDATE_INTERVAL_DAYS = 3   # Don't re-check within this window
RATE_LIMIT_DELAY = 0.5       # seconds between checks
REQUEST_TIMEOUT = 8
USER_AGENT = "JobHunter/1.0 (personal job search tool)"

# Ashby serves a SPA shell (small page) even for removed postings.
# A live Ashby posting page is typically >50KB; a dead one is ~6KB.
ASHBY_MIN_LIVE_SIZE = 20_000  # bytes — below this, posting is likely removed

# Hosts that routinely 302 from the generic ATS URL to a company-branded
# careers subdomain — this is NORMAL behavior, not a dead posting. We
# only mark these as removed on explicit 404/410.
EXPECTED_REDIRECT_HOSTS = {
    "jobs.lever.co",           # Lever → sometimes company's careers.<brand>.com
    "boards.greenhouse.io",    # Greenhouse → job-boards.greenhouse.io
    "job-boards.greenhouse.io",
    "apply.workable.com",      # Workable → company-branded
    "jobs.ashbyhq.com",        # Ashby → sometimes redirects
    "jobs.smartrecruiters.com",
    "jobs.jobvite.com",
}


def _is_expected_redirect_host(url: str) -> bool:
    try:
        return urlparse(url).hostname in EXPECTED_REDIRECT_HOSTS
    except Exception:
        return False


def _check_url(url: str, source: str, title: str) -> tuple[str, str]:
    """
    Check if a job URL is still active.

    Policy: we ONLY mark a posting as removed on evidence the server
    actually says so — 404/410 on the original URL or on the final URL
    after following redirects, or (for Ashby) a SPA-shell response that
    doesn't contain the job title. We do NOT infer removal from the
    shape of the redirect target URL. That heuristic was the source of a
    bug that wrongly expired 12 live Lever jobs because `jobs.lever.co/
    {company}/{uuid}` paths don't contain the substring `/jobs/`.

    Returns:
        (status, reason) where status is one of:
        - "active": URL still works
        - "removed": posting confirmed removed (4xx from origin)
        - "error":   couldn't determine (network error, 5xx, etc.)
    """
    if not url:
        return "error", "no URL"

    try:
        # Ashby is special: removed postings return 200 with a small SPA
        # shell, not 404. We need the full body to tell apart.
        if "ashbyhq.com" in url:
            return _check_ashby(url, title)

        # Everyone else: HEAD with redirects followed. Trust the final
        # status code — 404/410 means gone, 200 means live.
        resp = requests.head(
            url, timeout=REQUEST_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            allow_redirects=True,
        )
        status_code = resp.status_code
        final_url = resp.url if hasattr(resp, "url") else url

        if status_code in (404, 410):
            return "removed", f"HTTP {status_code}"

        if status_code == 200:
            # For expected-redirect ATS hosts (Lever, Greenhouse, etc.),
            # any 200 — whether from the original URL or a branded
            # careers subdomain — is valid. The ATS would have returned
            # 404 if the posting was gone.
            if _is_expected_redirect_host(url):
                return "active", "OK"

            # For non-ATS URLs, still allow 200 but note if the redirect
            # clearly dropped the job path (e.g. redirected to a bare
            # company homepage). We only use this as a softer signal.
            if final_url != url:
                orig_path = urlparse(url).path
                final_path = urlparse(final_url).path
                if (orig_path and len(final_path) < len(orig_path) / 2
                        and final_path in ("", "/", "/careers", "/jobs")):
                    return "removed", f"redirected to homepage: {final_url[:80]}"
            return "active", "OK"

        # 3xx without following, or 5xx, or 429 → transient / unknown.
        # Don't mark as removed.
        return "error", f"HTTP {status_code}"

    except requests.Timeout:
        return "error", "timeout"
    except requests.ConnectionError:
        return "error", "connection error"
    except Exception as e:
        return "error", str(e)[:80]


def _check_ashby(url: str, title: str) -> tuple[str, str]:
    resp = requests.get(
        url, timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": USER_AGENT},
        allow_redirects=True,
    )
    if resp.status_code in (404, 410):
        return "removed", f"HTTP {resp.status_code}"
    if resp.status_code == 200:
        body_len = len(resp.text)
        if body_len < ASHBY_MIN_LIVE_SIZE:
            if title and title[:30].lower() not in resp.text.lower():
                return "removed", f"posting shell only ({body_len}B, title missing)"
        return "active", "OK"
    return "error", f"HTTP {resp.status_code}"


def validate_job_links(db, min_score: int = 60, dry_run: bool = False) -> dict:
    """
    Validate URLs for high-scoring jobs that haven't been checked recently.

    Args:
        db: Database instance.
        min_score: Only check jobs at or above this score.
        dry_run: If True, check but don't update the database.

    Returns:
        Dict with counts and lists of removed jobs.
    """
    cur = db.conn.cursor()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=VALIDATE_INTERVAL_DAYS)).strftime("%Y-%m-%d")

    # Get jobs needing validation:
    # - Score >= min_score
    # - Status is null (new) or 'saved' (not already expired/applied/rejected)
    # - Either never validated OR last validated before cutoff
    # - Has a URL
    rows = cur.execute(
        """SELECT job_id, title, company, url, source, score,
                  last_validated_date, validation_status
           FROM jobs
           WHERE score >= ?
             AND COALESCE(status, 'new') IN ('new', 'saved')
             AND url IS NOT NULL AND url != ''
             AND (last_validated_date IS NULL OR last_validated_date < ?)
             AND duplicate_of IS NULL
           ORDER BY score DESC""",
        (min_score, cutoff),
    ).fetchall()

    logger.info(f"Link validator: {len(rows)} jobs to check (score >= {min_score}, not validated since {cutoff})")

    results = {
        "total_checked": 0,
        "active": 0,
        "removed": [],
        "errors": 0,
        "skipped": 0,
    }

    for row in rows:
        job_id = row["job_id"]
        url = row["url"]
        source = row["source"]
        title = row["title"]
        company = row["company"]
        score = row["score"]

        time.sleep(RATE_LIMIT_DELAY)
        results["total_checked"] += 1

        status, reason = _check_url(url, source, title)

        if status == "active":
            results["active"] += 1
            if not dry_run:
                cur.execute(
                    "UPDATE jobs SET last_validated_date = ?, validation_status = ? WHERE job_id = ?",
                    (today, "active", job_id),
                )

        elif status == "removed":
            entry = {
                "job_id": job_id,
                "title": title,
                "company": company,
                "source": source,
                "score": score,
                "reason": reason,
                "status": status,
            }
            results["removed"].append(entry)

            logger.warning(f"Link validator: REMOVED — {title} @ {company} ({reason})")

            if not dry_run:
                cur.execute(
                    """UPDATE jobs SET
                       last_validated_date = ?,
                       validation_status = ?,
                       status = 'expired',
                       expired_reason = ?
                       WHERE job_id = ?""",
                    (today, status, f"posting removed ({reason})", job_id),
                )

        else:  # error
            results["errors"] += 1
            logger.debug(f"Link validator: error checking {title} @ {company}: {reason}")
            # Don't update validation date on errors — try again next time

        # Log progress every 50 jobs
        if results["total_checked"] % 50 == 0:
            logger.info(
                f"Link validator progress: {results['total_checked']}/{len(rows)} checked, "
                f"{len(results['removed'])} removed, {results['active']} active"
            )

    if not dry_run:
        db.conn.commit()

    dead_total = len(results["removed"])
    logger.info(
        f"Link validator: done — {results['total_checked']} checked, "
        f"{results['active']} active, {dead_total} dead, {results['errors']} errors"
    )

    return results
