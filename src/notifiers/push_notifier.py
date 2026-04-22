# SETUP:
# 1. Install the ntfy app on your iPhone (free on App Store)
# 2. Open the app and subscribe to your topic (e.g. "jobhunter-chris-abc123")
# 3. Add NTFY_TOPIC=jobhunter-chris-abc123 to your .env file
# 4. That's it — push notifications will arrive on your phone
# Use a unique topic name so only you receive notifications

"""
Mobile push notifications via ntfy.sh.

Free, open-source push notification service — no account or API key needed.
Publishes messages to a topic via HTTP POST; any phone with the ntfy app
subscribed to that topic receives a push notification.
"""

import logging
import os

import requests
from dotenv import load_dotenv

from datetime import datetime, timezone

from src.models import Job
from src.salary_parser import extract_salary, format_salary

load_dotenv()
logger = logging.getLogger(__name__)

NTFY_BASE = "https://ntfy.sh"
MAX_NOTIFICATIONS = 5
REQUEST_TIMEOUT = 10
HIGH_SCORE_INDIVIDUAL = 80


def _publish(topic: str, body: str, **headers) -> bool:
    """Publish a message to an ntfy topic. Returns True on success."""
    try:
        resp = requests.post(
            f"{NTFY_BASE}/{topic}",
            data=body.encode("utf-8"),
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        return True
    except Exception as e:
        logger.warning(f"ntfy push failed: {e}")
        return False


def send_digest(jobs: list[tuple[Job, int]], stats: dict, deadline_alerts: list | None = None, **kwargs):
    """
    Send push notifications for new job matches via ntfy.sh.

    Args:
        jobs: List of (Job, score) tuples.
        stats: Database stats dict (unused but kept for interface consistency).
        deadline_alerts: Optional list of jobs with approaching deadlines.
    """
    topic = os.getenv("NTFY_TOPIC", "").strip()
    if not topic:
        logger.info("NTFY_TOPIC not configured — skipping push notifications")
        return

    # Send urgent deadline notifications first (closes within 2 days)
    dl_sent = 0
    for da in (deadline_alerts or []):
        if da.get("urgency") not in ("critical",):
            continue
        _publish(
            topic,
            f"Closes {da.get('deadline_date', '?')}\nScore: {da.get('score', '?')}/100\n\U0001f4cd {da.get('location', 'Unknown')}",
            Title=f"\u23f0 Deadline: {da['title']} at {da['company']}",
            Priority="urgent",
            Tags="warning,clock",
            Click=da.get("url", ""),
        )
        dl_sent += 1
        if dl_sent >= 3:
            break
    if dl_sent:
        logger.info(f"Push deadline alerts sent ({dl_sent})")

    if not jobs:
        _publish(
            topic,
            "No new matching jobs found today",
            Title="JobHunter - No new matches",
            Priority="low",
            Tags="mag",
        )
        logger.info("Push notification sent (no new jobs)")
        return

    sorted_jobs = sorted(jobs, key=lambda x: x[1], reverse=True)
    top_job, top_score = sorted_jobs[0]
    count = len(sorted_jobs)
    has_high = top_score >= 75

    # Summary notification
    location = top_job.location or "Location not listed"
    salary = format_salary(extract_salary(top_job.description))

    gap_fits = kwargs.get("gap_fits") or {}
    top_gf = gap_fits.get(top_job.job_id, {})
    top_fit = top_gf.get("gap_fit_score")
    fit_text = f" | Fit: {top_fit}" if top_fit is not None else ""
    top_target = "\U0001f3af TOP TARGET\n" if (top_score >= 75 and top_fit is not None and top_fit >= 85) else ""

    body_lines = [
        f"{top_target}Top: {top_job.title} at {top_job.company} (Score: {top_score}{fit_text})",
        f"\U0001f4cd {location}",
        f"\U0001f4b0 {salary}",
    ]
    if count > 1:
        body_lines.append(f"\n+{count - 1} more match{'es' if count - 1 != 1 else ''}")

    _publish(
        topic,
        "\n".join(body_lines),
        Title=f"JobHunter - {count} new match{'es' if count != 1 else ''}",
        Priority="high" if has_high else "default",
        Tags="briefcase,fire" if has_high else "briefcase",
        Click=top_job.url or "",
    )

    # Individual notifications for 80+ scores (up to MAX_NOTIFICATIONS - 1)
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sent = 1
    for job, score in sorted_jobs:
        if sent >= MAX_NOTIFICATIONS:
            break
        if score < HIGH_SCORE_INDIVIDUAL:
            break

        location = job.location or "Location not listed"
        salary = format_salary(extract_salary(job.description))
        posted_note = " — posted today!" if (job.posted_date and job.posted_date.startswith(today_str)) else ""

        _publish(
            topic,
            f"Score: {score}/100\n\U0001f4cd {location}\n\U0001f4b0 {salary}\nThis is a strong match for your profile.{posted_note}",
            Title=f"{job.title} at {job.company}",
            Priority="urgent",
            Tags="fire",
            Click=job.url or "",
        )
        sent += 1

    logger.info(f"Push notifications sent ({sent} total, {count} jobs)")
