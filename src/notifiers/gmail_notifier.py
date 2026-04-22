"""
Gmail digest notifier.

Sends a daily HTML email digest of matched jobs via Gmail SMTP.
Requires a Gmail App Password (not your regular password).
"""

import logging
import os
import smtplib
import time
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from dotenv import load_dotenv

from src.company_intel import format_intel
from src.models import Job
from src.salary_parser import extract_salary, format_salary

load_dotenv()
logger = logging.getLogger(__name__)

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def _score_color(score: int) -> str:
    if score >= 75:
        return "#d4edda"  # green
    elif score >= 50:
        return "#fff3cd"  # yellow
    return "#e9ecef"  # light gray


def _is_posted_today(job: Job) -> bool:
    """Check if a job was posted within the last 24 hours."""
    if not job.posted_date:
        return False
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return job.posted_date.startswith(today)


def _build_deadline_section(alerts: list[dict]) -> str:
    """Build the CLOSING SOON section for deadline alerts."""
    if not alerts:
        return ""
    rows = ""
    for a in sorted(alerts, key=lambda x: x.get("deadline_date", "9999")):
        title = a.get("title", "").replace("&", "&amp;").replace("<", "&lt;")
        company = a.get("company", "").replace("&", "&amp;").replace("<", "&lt;")
        dl_date = a.get("deadline_date", "")
        urgency = a.get("urgency", "open")
        # Calculate days remaining
        try:
            dl = datetime.strptime(dl_date, "%Y-%m-%d")
            now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            days = (dl.replace(tzinfo=timezone.utc) - now).days
        except (ValueError, TypeError):
            days = "?"
        color = "#dc3545" if urgency in ("critical", "urgent") else "#856404"
        link = f' — <a href="{a["url"]}" style="color: #0366d6;">Apply</a>' if a.get("url") else ""
        rows += f'<tr><td style="padding:6px 12px;color:{color};font-weight:600;">&#9200; {title} at {company} — closes {dl_date} ({days} days){link}</td></tr>\n'

    return f"""
    <div style="background: #fff3cd; border: 1px solid #ffc107; border-radius: 6px; padding: 12px 16px; margin-bottom: 20px;">
        <h3 style="color: #856404; margin: 0 0 8px; font-size: 15px;">&#9200; CLOSING SOON</h3>
        <table style="width: 100%; font-size: 13px;">
            {rows}
        </table>
    </div>
    """


def _fit_color(score: int | None) -> str:
    if score is None:
        return "#f3f4f6"
    if score >= 85:
        return "#dcfce7"  # green
    if score >= 70:
        return "#dbeafe"  # blue
    if score >= 55:
        return "#fef9c3"  # yellow
    if score >= 40:
        return "#ffedd5"  # orange
    return "#fee2e2"  # red


def _fit_label(score: int | None) -> str:
    if score is None:
        return "—"
    if score >= 85:
        return "Strong"
    if score >= 70:
        return "Good"
    if score >= 55:
        return "Stretch"
    if score >= 40:
        return "Reach"
    return "Long shot"


def _build_html(jobs: list[tuple[Job, int]], stats: dict, company_intel: dict | None = None,
                deadline_alerts: list | None = None, gap_fits: dict | None = None) -> str:
    """Build the HTML email body."""
    today = datetime.now(timezone.utc).strftime("%B %d, %Y")
    deadline_alerts = deadline_alerts or []
    gap_fits = gap_fits or {}

    if not jobs and not deadline_alerts:
        return f"""
        <html><body style="font-family: -apple-system, Arial, sans-serif; color: #333; max-width: 600px; margin: 0 auto;">
        <h2 style="color: #555;">JobHunter Daily Digest — {today}</h2>
        <p>No new matches today. The search continues tomorrow.</p>
        <hr style="border: none; border-top: 1px solid #ddd;">
        <p style="font-size: 13px; color: #888;">Total jobs tracked: {stats.get('total_jobs', 0)}</p>
        </body></html>
        """

    company_intel = company_intel or {}
    rows = ""
    for job, score in sorted(jobs, key=lambda x: x[1], reverse=True):
        title_escaped = job.title.replace("&", "&amp;").replace("<", "&lt;")
        company_escaped = job.company.replace("&", "&amp;").replace("<", "&lt;")
        location_escaped = job.location.replace("&", "&amp;").replace("<", "&lt;")
        salary_text = format_salary(extract_salary(job.description))
        color = _score_color(score)
        link = f'<a href="{job.url}" style="color: #0366d6; text-decoration: none;">Apply &rarr;</a>' if job.url else "—"
        salary_style = "color: #28a745; font-weight: 600;" if salary_text != "Not listed" else "color: #999;"

        # NEW badge for recently posted jobs
        new_badge = ""
        if _is_posted_today(job):
            new_badge = ' <span style="background: #4f6df5; color: #fff; font-size: 10px; font-weight: 700; padding: 1px 5px; border-radius: 3px; vertical-align: middle;">&#x1f195; NEW</span>'

        # Company intel row for high-scoring jobs
        intel_html = ""
        if score >= 65 and job.company in company_intel:
            intel_text = format_intel(company_intel[job.company])
            if intel_text:
                intel_escaped = intel_text.replace("&", "&amp;").replace("<", "&lt;")
                intel_html = f'<br><span style="font-size: 11px; color: #586069;">&#127970; {intel_escaped}</span>'

        gf = gap_fits.get(job.job_id, {})
        gf_score = gf.get("gap_fit_score")
        gf_label = _fit_label(gf_score)
        gf_color = _fit_color(gf_score)
        fit_text = f"{gf_score} {gf_label}" if gf_score is not None else "—"
        top_target = ""
        if score >= 75 and gf_score is not None and gf_score >= 85:
            top_target = ' <span style="background: #7c3aed; color: #fff; font-size: 10px; font-weight: 700; padding: 1px 5px; border-radius: 3px;">&#127919; TOP TARGET</span>'

        rows += f"""
        <tr>
            <td style="padding: 10px 12px; text-align: center; background: {color}; font-weight: 600;">{score}</td>
            <td style="padding: 10px 12px; text-align: center; background: {gf_color}; font-weight: 600; font-size: 12px;">{fit_text}</td>
            <td style="padding: 10px 12px;">{title_escaped}{new_badge}{top_target}{intel_html}</td>
            <td style="padding: 10px 12px;">{company_escaped}</td>
            <td style="padding: 10px 12px;">{location_escaped}</td>
            <td style="padding: 10px 12px; {salary_style}">{salary_text}</td>
            <td style="padding: 10px 12px; text-align: center;">{link}</td>
        </tr>"""

    by_source = stats.get("by_source", {})
    source_parts = [f"{src}: {cnt}" for src, cnt in by_source.items()]
    sources_text = " | ".join(source_parts) if source_parts else "—"

    deadline_html = _build_deadline_section(deadline_alerts)
    job_count_text = f"{len(jobs)} new match{'es' if len(jobs) != 1 else ''}" if jobs else "No new matches"

    return f"""
    <html><body style="font-family: -apple-system, Arial, sans-serif; color: #333; max-width: 800px; margin: 0 auto; padding: 20px;">
    <h2 style="color: #1a1a1a; margin-bottom: 4px;">JobHunter Daily Digest</h2>
    <p style="color: #666; margin-top: 0;">{today} — {job_count_text}</p>

    {deadline_html}

    <table style="width: 100%; border-collapse: collapse; font-size: 14px; margin: 20px 0;">
        <thead>
            <tr style="background: #f8f9fa; border-bottom: 2px solid #dee2e6;">
                <th style="padding: 10px 12px; text-align: center; width: 60px;">Score</th>
                <th style="padding: 10px 12px; text-align: center; width: 70px;">Fit</th>
                <th style="padding: 10px 12px; text-align: left;">Title</th>
                <th style="padding: 10px 12px; text-align: left;">Company</th>
                <th style="padding: 10px 12px; text-align: left;">Location</th>
                <th style="padding: 10px 12px; text-align: left;">Salary</th>
                <th style="padding: 10px 12px; text-align: center; width: 70px;">Link</th>
            </tr>
        </thead>
        <tbody style="border-bottom: 1px solid #dee2e6;">
            {rows}
        </tbody>
    </table>

    <hr style="border: none; border-top: 1px solid #ddd; margin: 24px 0;">
    <table style="font-size: 13px; color: #666;">
        <tr><td style="padding: 2px 12px 2px 0; font-weight: 600;">Total tracked:</td><td>{stats.get('total_jobs', 0)}</td></tr>
        <tr><td style="padding: 2px 12px 2px 0; font-weight: 600;">New today:</td><td>{stats.get('new_today', 0)}</td></tr>
        <tr><td style="padding: 2px 12px 2px 0; font-weight: 600;">Sources:</td><td>{sources_text}</td></tr>
        <tr><td style="padding: 2px 12px 2px 0; font-weight: 600;">Avg score:</td><td>{stats.get('average_score', 0)}</td></tr>
    </table>

    <p style="font-size: 12px; color: #aaa; margin-top: 24px;">Sent by JobHunter</p>
    </body></html>
    """


def _send_email(address: str, password: str, subject: str, html: str):
    """Send an HTML email via Gmail SMTP SSL."""
    msg = MIMEMultipart("alternative")
    msg["From"] = address
    msg["To"] = address
    msg["Subject"] = subject
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT) as server:
        server.login(address, password)
        server.send_message(msg)


def send_digest(jobs: list[tuple[Job, int]], stats: dict, company_intel: dict | None = None,
                deadline_alerts: list | None = None, gap_fits: dict | None = None):
    """
    Send the daily digest email.

    Args:
        jobs: List of (Job, score) tuples to include.
        stats: Database stats dict for the summary section.
        company_intel: Optional dict mapping company_name -> intel dict.
        deadline_alerts: Optional list of jobs with approaching deadlines.
    """
    address = os.getenv("GMAIL_ADDRESS")
    password = os.getenv("GMAIL_APP_PASSWORD")

    if not address or not password or password == "your_16_char_app_password":
        logger.warning("Gmail credentials not configured — skipping email digest")
        return

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    count = len(jobs)
    dl_count = len(deadline_alerts or [])

    if count:
        subject = f"JobHunter Daily Digest — {today} — {count} new match{'es' if count != 1 else ''}"
    elif dl_count:
        subject = f"JobHunter Daily Digest — {today} — {dl_count} deadline alert{'s' if dl_count != 1 else ''}"
    else:
        subject = f"JobHunter Daily Digest — {today} — No new matches"

    html = _build_html(jobs, stats, company_intel=company_intel, deadline_alerts=deadline_alerts, gap_fits=gap_fits)

    for attempt in range(2):
        try:
            _send_email(address, password, subject, html)
            logger.info(f"Digest email sent to {address} ({count} jobs)")
            return
        except (smtplib.SMTPException, ConnectionError, OSError) as e:
            if attempt == 0:
                logger.warning(f"Email send failed, retrying in 5s: {e}")
                time.sleep(5)
            else:
                logger.error(f"Email send failed after retry: {e}")
