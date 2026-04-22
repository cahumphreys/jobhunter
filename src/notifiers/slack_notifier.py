"""
Slack webhook digest notifier.

Sends a daily digest of matched jobs to a Slack channel
via an incoming webhook using Block Kit formatting.
"""

import json
import logging
import os
import time
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

from src.company_intel import format_intel
from src.models import Job
from src.salary_parser import extract_salary, format_salary

load_dotenv()
logger = logging.getLogger(__name__)

MAX_JOBS_DEFAULT = 15
MAX_JOBS_TRUNCATED = 10


def _build_blocks(jobs: list[tuple[Job, int]], stats: dict, max_jobs: int = MAX_JOBS_DEFAULT,
                  company_intel: dict | None = None, gap_fits: dict | None = None) -> list[dict]:
    """Build Slack Block Kit blocks for the digest."""
    today = datetime.now(timezone.utc).strftime("%B %d, %Y")
    count = len(jobs)
    blocks = []

    # Header
    blocks.append({
        "type": "header",
        "text": {"type": "plain_text", "text": f"\U0001f50d JobHunter Daily Digest \u2014 {today}"}
    })

    if not jobs:
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": "No new matches today. The search continues tomorrow."}
        })
        blocks.append({"type": "divider"})
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"\U0001f4ca {stats.get('total_jobs', 0)} jobs tracked total"}]
        })
        return blocks

    # Count context
    blocks.append({
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"{count} new match{'es' if count != 1 else ''} found today"}]
    })
    blocks.append({"type": "divider"})

    # Job listings
    sorted_jobs = sorted(jobs, key=lambda x: x[1], reverse=True)
    display_jobs = sorted_jobs[:max_jobs]
    truncated = len(sorted_jobs) > max_jobs

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    company_intel = company_intel or {}
    gap_fits = gap_fits or {}
    for job, score in display_jobs:
        location = job.location or "Location not specified"
        link = f"<{job.url}|Apply \u2192>" if job.url else "No link"
        salary_text = format_salary(extract_salary(job.description))
        salary_part = f"  |  {salary_text}" if salary_text != "Not listed" else ""

        # NEW prefix for jobs posted today
        new_prefix = "\U0001f195 " if (job.posted_date and job.posted_date.startswith(today_str)) else ""

        # Company intel line for high-scoring jobs
        intel_line = ""
        if score >= 65 and job.company in company_intel:
            intel_text = format_intel(company_intel[job.company])
            if intel_text:
                intel_line = f"\n\U0001f3e2 {intel_text}"

        gf = gap_fits.get(job.job_id, {})
        gf_score = gf.get("gap_fit_score")
        fit_part = f" | Fit: {gf_score}" if gf_score is not None else ""
        top_target = "\U0001f3af TOP TARGET " if (score >= 75 and gf_score is not None and gf_score >= 85) else ""
        text = f"{top_target}{new_prefix}*{job.title}* at *{job.company}*  \u2014  Score: {score}{fit_part}\n\U0001f4cd {location}{salary_part}  |  {link}{intel_line}"
        blocks.append({
            "type": "section",
            "text": {"type": "mrkdwn", "text": text}
        })

    if truncated:
        remaining = len(sorted_jobs) - max_jobs
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"_...and {remaining} more. Check your email for the full list._"}]
        })

    # Footer stats
    blocks.append({"type": "divider"})
    by_source = stats.get("by_source", {})
    source_parts = [f"{src}: {cnt}" for src, cnt in by_source.items()]
    sources_text = " | ".join(source_parts) if source_parts else "\u2014"
    stats_text = (
        f"\U0001f4ca {stats.get('total_jobs', 0)} jobs scanned | "
        f"{stats.get('new_today', 0)} new today | "
        f"Sources: {sources_text}"
    )
    blocks.append({
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": stats_text}]
    })

    return blocks


def _post_webhook(webhook_url: str, blocks: list[dict]):
    """Post blocks to Slack webhook."""
    payload = {"blocks": blocks}
    resp = requests.post(
        webhook_url,
        data=json.dumps(payload),
        headers={"Content-Type": "application/json"},
        timeout=10,
    )
    resp.raise_for_status()


def _build_deadline_blocks(alerts: list[dict]) -> list[dict]:
    """Build Slack blocks for deadline alerts."""
    if not alerts:
        return []

    # Only send separate alert for jobs closing within 3 days
    critical = [a for a in alerts if a.get("urgency") in ("critical", "urgent")]
    if not critical:
        return []

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "\U0001f6a8 Deadline Alert"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"{len(critical)} job{'s' if len(critical) != 1 else ''} closing within 3 days:"}]},
        {"type": "divider"},
    ]

    for a in sorted(critical, key=lambda x: x.get("deadline_date", "")):
        link = f"<{a['url']}|Apply \u2192>" if a.get("url") else ""
        text = f"\u23f0 *{a['title']}* at *{a['company']}* \u2014 closes {a['deadline_date']}  {link}"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})

    return blocks


def send_digest(jobs: list[tuple[Job, int]], stats: dict, company_intel: dict | None = None,
                deadline_alerts: list | None = None, gap_fits: dict | None = None):
    """
    Send the daily digest to Slack.

    Args:
        jobs: List of (Job, score) tuples to include.
        stats: Database stats dict for the summary section.
        company_intel: Optional dict mapping company_name -> intel dict.
        deadline_alerts: Optional list of jobs with approaching deadlines.
    """
    webhook_url = os.getenv("SLACK_WEBHOOK_URL")
    if not webhook_url or "XXX/YYY/ZZZ" in webhook_url:
        logger.warning("SLACK_WEBHOOK_URL not configured \u2014 skipping Slack digest")
        return

    # Send deadline alert as separate urgent message first
    dl_blocks = _build_deadline_blocks(deadline_alerts or [])
    if dl_blocks:
        try:
            _post_webhook(webhook_url, dl_blocks)
            logger.info(f"Slack deadline alert sent ({len(deadline_alerts)} jobs)")
        except Exception as e:
            logger.warning(f"Slack deadline alert failed: {e}")

    if not jobs:
        return

    blocks = _build_blocks(jobs, stats, company_intel=company_intel, gap_fits=gap_fits)

    for attempt in range(2):
        try:
            _post_webhook(webhook_url, blocks)
            logger.info(f"Slack digest sent ({len(jobs)} jobs)")
            return
        except requests.exceptions.HTTPError as e:
            # If payload too large, retry with fewer jobs
            if e.response is not None and e.response.status_code == 400 and attempt == 0:
                logger.warning("Slack payload too large, truncating to top 10")
                blocks = _build_blocks(jobs, stats, max_jobs=MAX_JOBS_TRUNCATED, company_intel=company_intel, gap_fits=gap_fits)
                continue
            logger.error(f"Slack send failed: {e}")
            return
        except (requests.ConnectionError, requests.Timeout, OSError) as e:
            if attempt == 0:
                logger.warning(f"Slack send failed, retrying in 5s: {e}")
                time.sleep(5)
            else:
                logger.error(f"Slack send failed after retry: {e}")
