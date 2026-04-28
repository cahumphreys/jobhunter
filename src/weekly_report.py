"""
Weekly summary report — HTML generation, email, and Slack notification.

Generates a comprehensive HTML report from the last 7 days of job data,
sends it via Gmail, posts a summary to Slack, and saves a local copy.
"""

import json
import logging
import os
import smtplib
import time
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import requests
from dotenv import load_dotenv

from src.company_discovery import auto_add_companies, discover_companies, get_discovery_summary
from src.database import Database

load_dotenv()
logger = logging.getLogger(__name__)

REPORTS_DIR = Path(__file__).parent.parent / "data" / "reports"


def _esc(text: str) -> str:
    """HTML-escape a string."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _score_color(score: int) -> str:
    if score >= 75:
        return "#d4edda"
    elif score >= 50:
        return "#fff3cd"
    return "#e9ecef"


def _fmt_salary(sal_min, sal_max) -> str:
    if not sal_min:
        return "Not listed"
    min_k = sal_min / 1000
    max_k = sal_max / 1000
    if sal_min == sal_max:
        return f"${min_k:.0f}K"
    return f"${min_k:.0f}K-${max_k:.0f}K"


def generate_weekly_report(db: Database) -> str:
    """Generate an HTML weekly report from the last 7 days of data."""
    data = db.get_weekly_data()

    date_from = data["date_from"]
    date_to = data["date_to"]

    # ── Key Metrics Cards ──
    metrics_html = f"""
    <div style="display: flex; gap: 16px; margin: 20px 0; flex-wrap: wrap;">
        <div style="flex: 1; min-width: 140px; background: #f0f7ff; border-radius: 8px; padding: 16px; text-align: center;">
            <div style="font-size: 28px; font-weight: 700; color: #0366d6;">{data['total_new']}</div>
            <div style="font-size: 13px; color: #586069; margin-top: 4px;">New Jobs Found</div>
        </div>
        <div style="flex: 1; min-width: 140px; background: #f0fff4; border-radius: 8px; padding: 16px; text-align: center;">
            <div style="font-size: 28px; font-weight: 700; color: #28a745;">{data['avg_score']}</div>
            <div style="font-size: 13px; color: #586069; margin-top: 4px;">Avg Match Score</div>
        </div>
        <div style="flex: 1; min-width: 140px; background: #fff8f0; border-radius: 8px; padding: 16px; text-align: center;">
            <div style="font-size: 28px; font-weight: 700; color: #e36209;">{data['high_salary_count']}</div>
            <div style="font-size: 13px; color: #586069; margin-top: 4px;">Salary &gt; $150K</div>
        </div>
        <div style="flex: 1; min-width: 140px; background: #f5f0ff; border-radius: 8px; padding: 16px; text-align: center;">
            <div style="font-size: 28px; font-weight: 700; color: #6f42c1;">{data['top_score']}</div>
            <div style="font-size: 13px; color: #586069; margin-top: 4px;">Top Score</div>
        </div>
        <div style="flex: 1; min-width: 140px; background: #f8f8f8; border-radius: 8px; padding: 16px; text-align: center;">
            <div style="font-size: 28px; font-weight: 700; color: #6b7280;">{data.get('expired_this_week', 0)}</div>
            <div style="font-size: 13px; color: #586069; margin-top: 4px;">Expired This Week</div>
        </div>
    </div>
    """

    # ── Top 10 Matches ──
    top_rows = ""
    for job in data["top_jobs"]:
        color = _score_color(job["score"])
        sal = _fmt_salary(job.get("salary_min"), job.get("salary_max"))
        sal_style = "color: #28a745; font-weight: 600;" if sal != "Not listed" else "color: #999;"
        link = f'<a href="{job["url"]}" style="color: #0366d6; text-decoration: none;">Apply &rarr;</a>' if job.get("url") else "—"
        top_rows += f"""
        <tr>
            <td style="padding: 8px 10px; text-align: center; background: {color}; font-weight: 600;">{job['score']}</td>
            <td style="padding: 8px 10px;">{_esc(job['title'])}</td>
            <td style="padding: 8px 10px;">{_esc(job['company'])}</td>
            <td style="padding: 8px 10px;">{_esc(job['location'])}</td>
            <td style="padding: 8px 10px; {sal_style}">{sal}</td>
            <td style="padding: 8px 10px; text-align: center;">{link}</td>
        </tr>"""

    top_table = f"""
    <h3 style="color: #24292e; margin-top: 32px;">Top 10 Matches This Week</h3>
    <table style="width: 100%; border-collapse: collapse; font-size: 13px; margin: 12px 0;">
        <thead>
            <tr style="background: #f8f9fa; border-bottom: 2px solid #dee2e6;">
                <th style="padding: 8px 10px; text-align: center; width: 50px;">Score</th>
                <th style="padding: 8px 10px; text-align: left;">Title</th>
                <th style="padding: 8px 10px; text-align: left;">Company</th>
                <th style="padding: 8px 10px; text-align: left;">Location</th>
                <th style="padding: 8px 10px; text-align: left;">Salary</th>
                <th style="padding: 8px 10px; text-align: center; width: 60px;">Link</th>
            </tr>
        </thead>
        <tbody style="border-bottom: 1px solid #dee2e6;">
            {top_rows}
        </tbody>
    </table>
    """

    # ── Daily Bar Chart ──
    daily = data["daily_counts"]
    max_daily = max(daily.values()) if daily else 1
    bars_html = ""
    for date, count in sorted(daily.items()):
        pct = (count / max_daily * 100) if max_daily else 0
        short_date = date[5:]  # MM-DD
        bars_html += f"""
        <div style="display: flex; align-items: center; margin: 4px 0;">
            <span style="width: 50px; font-size: 12px; color: #586069;">{short_date}</span>
            <div style="background: #0366d6; height: 18px; width: {pct:.0f}%; min-width: 2px; border-radius: 3px;"></div>
            <span style="margin-left: 8px; font-size: 12px; color: #24292e; font-weight: 600;">{count}</span>
        </div>"""

    daily_chart = f"""
    <h3 style="color: #24292e; margin-top: 32px;">Jobs Found Per Day</h3>
    <div style="margin: 12px 0; padding: 12px; background: #f8f9fa; border-radius: 8px;">
        {bars_html if bars_html else '<p style="color: #999;">No data this week</p>'}
    </div>
    """

    # ── Score Distribution ──
    score_dist = data["score_distribution"]
    max_score_count = max(score_dist.values()) if score_dist else 1
    score_bars = ""
    score_colors = {"25-49": "#6c757d", "50-74": "#ffc107", "75-100": "#28a745"}
    for bucket, count in score_dist.items():
        pct = (count / max_score_count * 100) if max_score_count else 0
        color = score_colors.get(bucket, "#6c757d")
        score_bars += f"""
        <div style="display: flex; align-items: center; margin: 4px 0;">
            <span style="width: 55px; font-size: 12px; color: #586069;">{bucket}</span>
            <div style="background: {color}; height: 18px; width: {pct:.0f}%; min-width: 2px; border-radius: 3px;"></div>
            <span style="margin-left: 8px; font-size: 12px; font-weight: 600;">{count}</span>
        </div>"""

    score_chart = f"""
    <h3 style="color: #24292e; margin-top: 32px;">Score Distribution</h3>
    <div style="margin: 12px 0; padding: 12px; background: #f8f9fa; border-radius: 8px;">
        {score_bars}
    </div>
    """

    # ── Top Companies ──
    companies_rows = ""
    for entry in data["top_companies"]:
        companies_rows += f"""
        <tr>
            <td style="padding: 6px 10px;">{_esc(entry['company'])}</td>
            <td style="padding: 6px 10px; text-align: center; font-weight: 600;">{entry['count']}</td>
        </tr>"""

    companies_table = f"""
    <h3 style="color: #24292e; margin-top: 32px;">Top Companies by Matching Jobs</h3>
    <table style="width: auto; border-collapse: collapse; font-size: 13px; margin: 12px 0;">
        <thead>
            <tr style="background: #f8f9fa; border-bottom: 2px solid #dee2e6;">
                <th style="padding: 6px 10px; text-align: left;">Company</th>
                <th style="padding: 6px 10px; text-align: center;">Jobs</th>
            </tr>
        </thead>
        <tbody style="border-bottom: 1px solid #dee2e6;">
            {companies_rows}
        </tbody>
    </table>
    """

    # ── Source Breakdown ──
    source_rows = ""
    for source, count in data["by_source"].items():
        source_rows += f"""
        <tr>
            <td style="padding: 6px 10px;">{_esc(source)}</td>
            <td style="padding: 6px 10px; text-align: center; font-weight: 600;">{count}</td>
        </tr>"""

    source_table = f"""
    <h3 style="color: #24292e; margin-top: 32px;">Source Breakdown</h3>
    <table style="width: auto; border-collapse: collapse; font-size: 13px; margin: 12px 0;">
        <thead>
            <tr style="background: #f8f9fa; border-bottom: 2px solid #dee2e6;">
                <th style="padding: 6px 10px; text-align: left;">Source</th>
                <th style="padding: 6px 10px; text-align: center;">Jobs</th>
            </tr>
        </thead>
        <tbody style="border-bottom: 1px solid #dee2e6;">
            {source_rows}
        </tbody>
    </table>
    """

    # ── Salary Market Update ──
    salary_html = ""
    if data["salary_count"]:
        # Compute market rate from all salary data
        try:
            from src.salary_intel import analyze_salary_market
            import yaml as _yaml
            _profile_path = Path(__file__).parent / "config" / "profile.yaml"
            try:
                with open(_profile_path) as _f:
                    _profile = _yaml.safe_load(_f)
            except Exception:
                _profile = {}
            market = analyze_salary_market(db, _profile)
            positioning = market.get("positioning", {})
            market_rate_html = ""
            if positioning.get("target_min"):
                market_rate_html = f"""
                <div style="margin: 12px 0; padding: 16px; background: #e8f4fd; border-radius: 8px; text-align: center;">
                    <div style="font-size: 12px; color: #586069; text-transform: uppercase; letter-spacing: 1px;">Your Market Rate</div>
                    <div style="font-size: 24px; font-weight: 700; color: #0366d6; margin: 4px 0;">
                        ${positioning['target_min'] // 1000}K &ndash; ${positioning['target_max'] // 1000}K
                    </div>
                    <div style="font-size: 12px; color: #586069;">Based on {positioning.get('job_count', 0)} matching jobs with salary data</div>
                </div>
                """
        except Exception:
            market_rate_html = ""

        highest_rows = ""
        for job in data["highest_paying"]:
            sal = _fmt_salary(job.get("salary_min"), job.get("salary_max"))
            link = f'<a href="{job["url"]}" style="color: #0366d6; text-decoration: none;">View</a>' if job.get("url") else "—"
            highest_rows += f"""
            <tr>
                <td style="padding: 6px 10px;">{_esc(job['title'])}</td>
                <td style="padding: 6px 10px;">{_esc(job['company'])}</td>
                <td style="padding: 6px 10px; color: #28a745; font-weight: 600;">{sal}</td>
                <td style="padding: 6px 10px; text-align: center;">{link}</td>
            </tr>"""

        salary_html = f"""
        <h3 style="color: #24292e; margin-top: 32px;">Salary Market Update</h3>
        {market_rate_html}
        <div style="margin: 12px 0; padding: 16px; background: #f0fff4; border-radius: 8px;">
            <p style="margin: 4px 0; font-size: 14px;">
                This week: <strong>{data['salary_count']}</strong> jobs with salary &mdash;
                Average range: <strong>${data['salary_avg_min']:,} &ndash; ${data['salary_avg_max']:,}</strong>
            </p>
        </div>
        <h4 style="color: #24292e; margin-top: 16px;">Highest Paying New Matches</h4>
        <table style="width: auto; border-collapse: collapse; font-size: 13px; margin: 8px 0;">
            <thead>
                <tr style="background: #f8f9fa; border-bottom: 2px solid #dee2e6;">
                    <th style="padding: 6px 10px; text-align: left;">Title</th>
                    <th style="padding: 6px 10px; text-align: left;">Company</th>
                    <th style="padding: 6px 10px; text-align: left;">Salary</th>
                    <th style="padding: 6px 10px; text-align: center;">Link</th>
                </tr>
            </thead>
            <tbody style="border-bottom: 1px solid #dee2e6;">
                {highest_rows}
            </tbody>
        </table>
        """
    else:
        salary_html = """
        <h3 style="color: #24292e; margin-top: 32px;">Salary Market Update</h3>
        <p style="color: #999;">No salary data extracted this week.</p>
        """

    # ── Company Spotlight ──
    spotlight_html = ""
    try:
        spotlight_data = db.get_top_companies_intel(limit=5)
        if any(row.get("funding_stage") or row.get("employee_count") or row.get("company_size_category") for row in spotlight_data):
            spotlight_rows = ""
            for entry in spotlight_data:
                funding = _esc(entry["funding_stage"]) if entry["funding_stage"] else "—"
                valuation = _esc(entry["valuation_or_market_cap"]) if entry["valuation_or_market_cap"] else "—"
                hq = _esc(entry["headquarters"]) if entry["headquarters"] else "—"
                # Company size with raw count
                size_cat = entry.get("company_size_category", "")
                raw_count = entry.get("employee_count_raw", "")
                if size_cat:
                    size_label = size_cat.split(" (")[0]
                    size_text = f"{size_label}"
                    if raw_count:
                        size_text += f" ({_esc(raw_count)})"
                elif entry["employee_count"]:
                    size_text = _esc(entry["employee_count"])
                else:
                    size_text = "—"
                category = _esc(entry.get("category", "")) if entry.get("category") else "—"
                spotlight_rows += f"""
                <tr>
                    <td style="padding: 6px 10px; font-weight: 600;">{_esc(entry['company'])}</td>
                    <td style="padding: 6px 10px;">{category}</td>
                    <td style="padding: 6px 10px; text-align: center;">{entry['job_count']}</td>
                    <td style="padding: 6px 10px;">{funding}</td>
                    <td style="padding: 6px 10px; text-align: center;">{size_text}</td>
                    <td style="padding: 6px 10px;">{hq}</td>
                </tr>"""

            spotlight_html = f"""
            <h3 style="color: #24292e; margin-top: 32px;">&#127970; Company Spotlight</h3>
            <table style="width: 100%; border-collapse: collapse; font-size: 13px; margin: 12px 0;">
                <thead>
                    <tr style="background: #f8f9fa; border-bottom: 2px solid #dee2e6;">
                        <th style="padding: 6px 10px; text-align: left;">Company</th>
                        <th style="padding: 6px 10px; text-align: left;">Category</th>
                        <th style="padding: 6px 10px; text-align: center;">Jobs</th>
                        <th style="padding: 6px 10px; text-align: left;">Funding</th>
                        <th style="padding: 6px 10px; text-align: center;">Size</th>
                        <th style="padding: 6px 10px; text-align: left;">HQ</th>
                    </tr>
                </thead>
                <tbody style="border-bottom: 1px solid #dee2e6;">
                    {spotlight_rows}
                </tbody>
            </table>
            """
    except Exception as e:
        logger.debug(f"Company spotlight skipped: {e}")

    # ── Company Discovery ──
    discovery_html = ""
    try:
        disc = get_discovery_summary(db)
        if disc["total_checked"] > 0:
            disc_rows = ""
            for entry in disc["recent_discoveries"]:
                disc_rows += f"""
                <tr>
                    <td style="padding: 6px 10px;">{_esc(entry['company_name'])}</td>
                    <td style="padding: 6px 10px;">{_esc(entry['platform'] or '—')}</td>
                    <td style="padding: 6px 10px; font-family: monospace; font-size: 12px;">{_esc(entry['slug'] or '—')}</td>
                    <td style="padding: 6px 10px; font-size: 12px;">{_esc(entry['source_job_title'] or '—')}</td>
                </tr>"""

            discovery_html = f"""
            <h3 style="color: #24292e; margin-top: 32px;">&#128270; Company Discovery</h3>
            <div style="margin: 12px 0; padding: 16px; background: #f0f7ff; border-radius: 8px;">
                <p style="margin: 4px 0; font-size: 14px;">
                    <strong>{disc['total_checked']}</strong> companies checked &mdash;
                    <strong>{disc['with_board']}</strong> boards found &mdash;
                    <strong>{disc['auto_added']}</strong> auto-added to config
                </p>
            </div>
            """
            if disc["recent_discoveries"]:
                discovery_html += f"""
            <table style="width: 100%; border-collapse: collapse; font-size: 13px; margin: 12px 0;">
                <thead>
                    <tr style="background: #f8f9fa; border-bottom: 2px solid #dee2e6;">
                        <th style="padding: 6px 10px; text-align: left;">Company</th>
                        <th style="padding: 6px 10px; text-align: left;">Platform</th>
                        <th style="padding: 6px 10px; text-align: left;">Slug</th>
                        <th style="padding: 6px 10px; text-align: left;">Source Job</th>
                    </tr>
                </thead>
                <tbody style="border-bottom: 1px solid #dee2e6;">
                    {disc_rows}
                </tbody>
            </table>
            """
    except Exception as e:
        logger.debug(f"Discovery section skipped: {e}")

    # ── Tracker section ──
    tracker_html = _build_tracker_section(db)

    # ── Assemble Full Report ──
    html = f"""
    <html>
    <body style="font-family: -apple-system, 'Segoe UI', Arial, sans-serif; color: #24292e; max-width: 800px; margin: 0 auto; padding: 24px; background: #fff;">
        <h2 style="color: #1a1a1a; margin-bottom: 4px;">JobHunter Weekly Report</h2>
        <p style="color: #586069; margin-top: 0; font-size: 14px;">{date_from} &mdash; {date_to}</p>

        {metrics_html}
        {tracker_html}
        {top_table}
        {daily_chart}

        <div style="display: flex; gap: 32px; flex-wrap: wrap;">
            <div style="flex: 1; min-width: 250px;">{score_chart}</div>
            <div style="flex: 1; min-width: 250px;">{companies_table}</div>
        </div>

        {source_table}
        {spotlight_html}
        {discovery_html}
        {salary_html}

        <hr style="border: none; border-top: 1px solid #e1e4e8; margin: 32px 0 16px;">
        <p style="font-size: 12px; color: #999;">Generated by JobHunter on {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}</p>
    </body>
    </html>
    """

    return html


def _build_tracker_section(db: Database) -> str:
    """Pipeline summary + closed-this-week + pattern alerts."""
    from collections import Counter
    from src.tracker_taxonomy import (
        ACTIVE_STATUSES, STATUS_LABELS, WITHDREW_REASONS, REJECTED_REASONS,
    )

    groups = db.get_jobs_by_status()
    pipeline_parts = []
    for s in ACTIVE_STATUSES:
        n = len(groups.get(s, []))
        if n:
            pipeline_parts.append(f"{n} {STATUS_LABELS[s].lower()}")
    pipeline_line = ", ".join(pipeline_parts) if pipeline_parts else "no active applications"

    recent = db.get_recent_status_changes(days=7)
    by_status = Counter(r["status"] for r in recent)
    closed_buckets = []
    for s in ("withdrew", "rejected", "offer", "accepted"):
        n = by_status.get(s, 0)
        if n:
            closed_buckets.append((s, n))

    # Per-reason breakdown for the week
    weekly_withdraw_reasons = Counter(
        r["tracker_reason"] for r in recent
        if r["status"] == "withdrew" and r.get("tracker_reason")
    )
    weekly_reject_reasons = Counter(
        r["tracker_reason"] for r in recent
        if r["status"] == "rejected" and r.get("tracker_reason")
    )

    closed_summary_parts = []
    for s, n in closed_buckets:
        if s == "withdrew" and weekly_withdraw_reasons:
            top_codes = weekly_withdraw_reasons.most_common(2)
            detail = ", ".join(WITHDREW_REASONS.get(c, c).lower() for c, _ in top_codes)
            closed_summary_parts.append(f"{n} withdrew ({detail})")
        elif s == "rejected" and weekly_reject_reasons:
            top_codes = weekly_reject_reasons.most_common(2)
            detail = ", ".join(REJECTED_REASONS.get(c, c).lower() for c, _ in top_codes)
            closed_summary_parts.append(f"{n} rejected ({detail})")
        else:
            closed_summary_parts.append(f"{n} {s}")
    closed_line = ", ".join(closed_summary_parts) if closed_summary_parts else "no movement"

    # Pattern alert — last 5 withdrawals
    last_5_withdrawals = [r for r in recent if r["status"] == "withdrew"][:5]
    alert_html = ""
    if len(last_5_withdrawals) >= 3:
        codes = Counter(r["tracker_reason"] for r in last_5_withdrawals if r.get("tracker_reason"))
        if codes:
            top_code, top_n = codes.most_common(1)[0]
            if top_n >= 3:
                label = WITHDREW_REASONS.get(top_code, top_code)
                hint = ""
                if top_code == "comp_too_low":
                    hint = " — consider raising target company tier or revisiting comp expectations."
                elif top_code == "role_scope_mismatch":
                    hint = " — consider tightening domain signals in profile.yaml."
                alert_html = f"""
                <div style="margin: 12px 0; padding: 10px 12px; background: #fef3c7; border-left: 3px solid #d97706; border-radius: 4px; font-size: 13px; color: #92400e;">
                    <strong>Pattern alert:</strong> {top_n} of last {len(last_5_withdrawals)} withdrawals were "{_esc(label)}"{hint}
                </div>"""

    return f"""
    <h3 style="color: #24292e; margin-top: 32px;">Pipeline status</h3>
    <div style="margin: 12px 0; padding: 12px 16px; background: #f8f9fa; border-radius: 8px; font-size: 14px;">
        <div><strong>Active pipeline:</strong> {_esc(pipeline_line)}</div>
        <div style="margin-top: 6px;"><strong>Closed this week:</strong> {_esc(closed_line)}</div>
    </div>
    {alert_html}
    """


def _save_report(html: str, date_to: str) -> Path:
    """Save the HTML report to data/reports/."""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"weekly_{date_to}.html"
    path = REPORTS_DIR / filename
    path.write_text(html)
    logger.info(f"Weekly report saved to {path}")
    return path


def _send_email(html: str, date_from: str, date_to: str):
    """Send the weekly report via Gmail."""
    address = os.getenv("GMAIL_ADDRESS")
    password = os.getenv("GMAIL_APP_PASSWORD")

    if not address or not password or password == "your_16_char_app_password":
        logger.warning("Gmail credentials not configured — skipping weekly report email")
        return

    subject = f"JobHunter Weekly Report — {date_from} to {date_to}"

    msg = MIMEMultipart("alternative")
    msg["From"] = address
    msg["To"] = address
    msg["Subject"] = subject
    msg.attach(MIMEText(html, "html"))

    for attempt in range(2):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
                server.login(address, password)
                server.send_message(msg)
            logger.info(f"Weekly report email sent to {address}")
            return
        except (smtplib.SMTPException, ConnectionError, OSError) as e:
            if attempt == 0:
                logger.warning(f"Weekly report email failed, retrying: {e}")
                time.sleep(5)
            else:
                logger.error(f"Weekly report email failed after retry: {e}")


def _send_slack_summary(data: dict):
    """Post a short weekly summary to Slack."""
    webhook_url = os.getenv("SLACK_WEBHOOK_URL")
    if not webhook_url or "XXX/YYY/ZZZ" in webhook_url:
        logger.warning("SLACK_WEBHOOK_URL not configured — skipping weekly Slack summary")
        return

    top_jobs_text = ""
    for job in data["top_jobs"][:5]:
        sal = _fmt_salary(job.get("salary_min"), job.get("salary_max"))
        sal_part = f"  |  {sal}" if sal != "Not listed" else ""
        link = f"<{job['url']}|Apply>" if job.get("url") else ""
        top_jobs_text += f"\n*{job['title']}* at *{job['company']}* — {job['score']}/100{sal_part}  {link}"

    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"\U0001f4ca JobHunter Weekly Report — {data['date_from']} to {data['date_to']}"}
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": (
                f"*{data['total_new']}* new jobs  |  "
                f"Avg score: *{data['avg_score']}*  |  "
                f"Top score: *{data['top_score']}*  |  "
                f"Salary >$150K: *{data['high_salary_count']}*"
            )}
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Top Matches:*{top_jobs_text}"}
        },
        {"type": "divider"},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": (
                f"Sources: {' | '.join(f'{s}: {c}' for s, c in data['by_source'].items())}"
            )}]
        },
    ]

    payload = {"blocks": blocks}
    for attempt in range(2):
        try:
            resp = requests.post(
                webhook_url,
                data=json.dumps(payload),
                headers={"Content-Type": "application/json"},
                timeout=10,
            )
            resp.raise_for_status()
            logger.info("Weekly Slack summary sent")
            return
        except (requests.ConnectionError, requests.Timeout, OSError) as e:
            if attempt == 0:
                logger.warning(f"Weekly Slack send failed, retrying: {e}")
                time.sleep(5)
            else:
                logger.error(f"Weekly Slack send failed after retry: {e}")


def send_weekly_report(db: Database):
    """Generate and distribute the weekly report, including company discovery."""
    logger.info("Generating weekly report...")

    # Run company discovery + auto-expand as part of weekly pipeline
    try:
        discoveries = discover_companies(db)
        if discoveries:
            logger.info(f"Weekly discovery: found {len(discoveries)} new company boards")
        added = auto_add_companies(db)
        if added:
            logger.info(f"Weekly auto-expand: added {len(added)} companies")
    except Exception as e:
        logger.error(f"Weekly discovery failed: {e}")

    data = db.get_weekly_data()
    html = generate_weekly_report(db)

    # Save local copy
    _save_report(html, data["date_to"])

    # Send via email and Slack
    _send_email(html, data["date_from"], data["date_to"])
    _send_slack_summary(data)

    logger.info(
        f"Weekly report complete: {data['total_new']} jobs, "
        f"top score {data['top_score']}, avg {data['avg_score']}"
    )
