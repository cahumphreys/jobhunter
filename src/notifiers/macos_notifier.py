"""
macOS native notification digest.

Uses osascript to display notification banners for new job matches.
"""

import logging
import subprocess
import time

from src.models import Job
from src.salary_parser import extract_salary, format_salary

logger = logging.getLogger(__name__)

NOTIFICATION_DELAY = 2  # seconds between notifications
HIGH_SCORE_THRESHOLD = 75
TOP_JOBS_LIMIT = 3
TOP_JOBS_MIN_SCORE = 65


def _notify(title: str, body: str, subtitle: str = "", sound: str = "") -> bool:
    """Send a macOS notification via osascript. Returns True on success."""
    # Escape double quotes for AppleScript
    title = title.replace('"', '\\"')
    body = body.replace('"', '\\"')
    subtitle = subtitle.replace('"', '\\"')

    script = f'display notification "{body}" with title "{title}"'
    if subtitle:
        script += f' subtitle "{subtitle}"'
    if sound:
        script += f' sound name "{sound}"'

    try:
        subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, timeout=10, check=True,
        )
        return True
    except subprocess.CalledProcessError as e:
        logger.warning(f"macOS notification failed: {e.stderr.decode().strip()}")
        return False
    except FileNotFoundError:
        logger.warning("osascript not found — not running on macOS?")
        return False
    except subprocess.TimeoutExpired:
        logger.warning("osascript timed out")
        return False


def send_digest(jobs: list[tuple[Job, int]], stats: dict, deadline_alerts: list | None = None, **kwargs):
    """
    Send macOS notification banners for new job matches.

    Args:
        jobs: List of (Job, score) tuples.
        stats: Database stats dict (unused but kept for interface consistency).
        deadline_alerts: Optional list of jobs with approaching deadlines.
    """
    # Send critical deadline alerts first with urgent sound
    for da in (deadline_alerts or []):
        if da.get("urgency") not in ("critical", "urgent"):
            continue
        _notify(
            title=f"\u23f0 Deadline: {da['title']}",
            subtitle=f"{da['company']} \u2014 closes {da.get('deadline_date', '?')}",
            body=f"Score: {da.get('score', '?')}/100",
            sound="Basso",
        )
        time.sleep(NOTIFICATION_DELAY)

    if not jobs:
        _notify(
            title="JobHunter \u2014 No new matches",
            body="No new matching jobs found today",
        )
        logger.info("macOS notification sent (no new jobs)")
        return

    sorted_jobs = sorted(jobs, key=lambda x: x[1], reverse=True)
    scores = [s for _, s in sorted_jobs]
    count = len(sorted_jobs)
    top_job, top_score = sorted_jobs[0]

    # Summary notification
    _notify(
        title=f"JobHunter \u2014 {count} new match{'es' if count != 1 else ''}",
        body=f"Top match: {top_job.title} at {top_job.company} (Score: {top_score})",
        subtitle=f"Scores range from {min(scores)} to {max(scores)}",
    )

    # Individual notifications for top jobs
    top_jobs = [(j, s) for j, s in sorted_jobs if s >= TOP_JOBS_MIN_SCORE][:TOP_JOBS_LIMIT]

    for job, score in top_jobs:
        time.sleep(NOTIFICATION_DELAY)

        location = job.location or "Location not listed"
        salary = format_salary(extract_salary(job.description))

        sound = "Glass" if score >= HIGH_SCORE_THRESHOLD else ""

        _notify(
            title=job.title,
            subtitle=f"{job.company} \u2014 Score: {score}/100",
            body=f"\U0001f4cd {location} | \U0001f4b0 {salary}",
            sound=sound,
        )

    logger.info(f"macOS notifications sent ({count} jobs, {len(top_jobs)} individual)")
