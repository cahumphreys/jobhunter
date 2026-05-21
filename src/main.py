"""
JobHunter — daily job search pipeline.

Orchestrates fetching, scoring, filtering, storing, and notifying
for job listings matching the user's profile.

Usage:
    python -m src.main                         # full daily run
    python -m src.main --dry-run               # fetch & score, no notifications
    python -m src.main --test                  # send test notifications
    python -m src.main --stats                 # print database stats
    python -m src.main --sources serpapi        # run specific source(s)
    python -m src.main --sources greenhouse,lever
    python -m src.main --enrich-top            # enrich top companies from DB
    python -m src.main --no-enrich             # skip company intel enrichment
    python -m src.main --discover              # discover new company job boards
    python -m src.main --auto-expand           # discover + auto-add qualifying companies
    python -m src.main --dashboard             # start local web dashboard
    python -m src.main --rescore               # rescore all jobs with semantic matcher
    python -m src.main --backfill-salary       # scrape job pages for missing salary data
"""

import argparse
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import yaml
from dotenv import load_dotenv

from src.database import Database
from src.dedup import deduplicate_jobs
from src.matcher import extract_deadlines, extract_salaries, filter_jobs, init_semantic, score_jobs
from src.models import Job
from src.notifiers import gmail_notifier, macos_notifier, push_notifier
from src.pipeline_timer import PipelineTimer
from src.link_validator import validate_job_links
from src.weekly_report import send_weekly_report
from src.company_discovery import auto_add_companies, discover_companies, run_all_discoveries, print_discovery_report
from src.company_intel import enrich_jobs
from src.sources import (
    ashby_source, breezyhr_source, builtin_source, company_serpapi_source,
    greenhouse_source, icims_source, jazzhr_source, jobvite_source, lever_source,
    pinpoint_source, recruitee_source, rippling_source, serpapi_source,
    smartrecruiters_source, teamtailor_source, themuse_source, workable_source,
)

load_dotenv()

PROJECT_ROOT = Path(__file__).parent.parent
PROFILE_PATH = PROJECT_ROOT / "config" / "profile.yaml"
LOG_PATH = PROJECT_ROOT / "data" / "jobhunter.log"

def _rotate_files(directory: Path, pattern: str, keep: int):
    """Keep only the most recent `keep` files matching pattern."""
    if not directory.exists():
        return
    files = sorted(directory.glob(pattern), key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[keep:]:
        f.unlink()


def _rotate_log(log_path: Path, max_mb: float = 10):
    """Truncate log file if it exceeds max_mb."""
    if not log_path.exists():
        return
    size_mb = log_path.stat().st_size / (1024 * 1024)
    if size_mb > max_mb:
        # Keep last 1000 lines
        lines = log_path.read_text().splitlines()
        log_path.write_text("\n".join(lines[-1000:]) + "\n")


SOURCE_MAP = {
    "serpapi": serpapi_source,
    "serpapi_company": company_serpapi_source,
    "greenhouse": greenhouse_source,
    "lever": lever_source,
    "ashby": ashby_source,
    "pinpoint": pinpoint_source,
    "workable": workable_source,
    "smartrecruiters": smartrecruiters_source,
    "recruitee": recruitee_source,
    "teamtailor": teamtailor_source,
    "rippling": rippling_source,
    "jobvite": jobvite_source,
    "jazzhr": jazzhr_source,
    "breezyhr": breezyhr_source,
    "builtin": builtin_source,
    "themuse": themuse_source,
    "icims": icims_source,
}


def setup_logging():
    """Configure logging to console and file."""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console handler
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)

    # File handler
    file_handler = logging.FileHandler(str(LOG_PATH))
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)


def load_profile() -> dict:
    """Load the search profile from config/profile.yaml."""
    with open(PROFILE_PATH) as f:
        return yaml.safe_load(f)


def _fetch_source(name: str, module, profile: dict) -> tuple[str, list[Job]]:
    """Fetch jobs from a single source (for use in ThreadPoolExecutor)."""
    try:
        jobs = module.fetch_jobs(profile)
        return name, jobs
    except Exception as e:
        logging.getLogger(__name__).error(f"  {name}: failed — {e}")
        return name, []


def run_daily(profile: dict, sources: list[str] | None = None, dry_run: bool = False, enrich: bool = True):
    """Execute the full daily pipeline."""
    logger = logging.getLogger(__name__)
    timer = PipelineTimer()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    logger.info(f"=== JobHunter daily run — {today} ===")

    # Log SerpAPI budget status
    from src.serpapi_budget import log_budget_status, get_mode
    logger.info(f"SerpAPI mode: {get_mode()}")

    # Determine which sources to run
    if sources:
        active_sources = {k: v for k, v in SOURCE_MAP.items() if k in sources}
    else:
        active_sources = SOURCE_MAP

    logger.info(f"Sources: {', '.join(active_sources.keys())}")

    # ── Phase 1: Fetch from all sources (parallel) ──
    timer.start("Source fetching")

    all_jobs: list[Job] = []
    counts_by_source: dict[str, int] = {}
    job_ids_by_source: dict[str, set[str]] = {}

    # SerpAPI sources run first (separate rate limit)
    serpapi_sources = {k: v for k, v in active_sources.items() if "serpapi" in k}
    parallel_sources = {k: v for k, v in active_sources.items() if "serpapi" not in k}

    if serpapi_sources:
        timer.start("SerpAPI")
        for name, module in serpapi_sources.items():
            try:
                jobs = module.fetch_jobs(profile)
                all_jobs.extend(jobs)
                counts_by_source[name] = len(jobs)
                job_ids_by_source[name] = {j.job_id for j in jobs}
                logger.info(f"  {name}: {len(jobs)} jobs fetched")
            except Exception as e:
                logger.error(f"  {name}: failed — {e}")
                counts_by_source[name] = 0
        timer.stop("SerpAPI")

    # Run remaining sources in parallel
    if parallel_sources:
        timer.start("Board sources (parallel)")
        with ThreadPoolExecutor(max_workers=len(parallel_sources)) as pool:
            futures = {
                pool.submit(_fetch_source, name, module, profile): name
                for name, module in parallel_sources.items()
            }
            for future in as_completed(futures):
                name, jobs = future.result()
                all_jobs.extend(jobs)
                counts_by_source[name] = len(jobs)
                job_ids_by_source[name] = {j.job_id for j in jobs}
                logger.info(f"  {name}: {len(jobs)} jobs fetched")
        timer.stop("Board sources (parallel)")

    timer.stop("Source fetching")

    total_raw = len(all_jobs)
    logger.info(f"Total raw jobs: {total_raw} ({counts_by_source})")

    if not all_jobs:
        logger.info("No jobs fetched from any source — nothing to process")
        if not dry_run:
            with Database() as db:
                stats = db.get_stats()
                gmail_notifier.send_digest([], stats)
                macos_notifier.send_digest([], stats)
                push_notifier.send_digest([], stats)
        logger.info(timer.format())
        return

    # ── Phase 2: Score all jobs (dedup moved to Phase 3 for 60+ only) ──
    timer.start("Database & notifications")

    with Database() as db:
        log_budget_status(db)

        timer.start("Scoring & filtering")

        timer.start("Five-pass scoring")
        scored, salaries, deadlines, gap_fits, scopes = score_jobs(all_jobs, profile, db=db)
        timer.stop()

        timer.start("Filtering")
        filtered = filter_jobs(scored, profile, salaries=salaries, deadlines=deadlines)
        logger.info(f"After filtering: {len(filtered)} jobs")
        timer.stop()

        # ── Phase 3: Dedup (only on 60+ scored jobs) ──
        timer.start("Deduplication (60+ only)")
        dedup_candidates = [job for job, score in filtered if score >= 70]
        _, merge_info, dupes_removed = deduplicate_jobs(dedup_candidates)

        # Remove duplicates from filtered list
        duplicate_ids = set()
        for info in merge_info.values():
            duplicate_ids.update(info.get("duplicate_ids", []))

        if duplicate_ids:
            filtered = [(job, score) for job, score in filtered
                        if job.job_id not in duplicate_ids]
            logger.info(f"Dedup: {dupes_removed} duplicates removed from {len(dedup_candidates)} candidates")

        multi_source_ids = set()
        for job_id, info in merge_info.items():
            if info.get("source_count", 1) >= 2:
                multi_source_ids.add(job_id)

        if multi_source_ids:
            filtered = [(job, min(score + 3, 100)) if job.job_id in multi_source_ids else (job, score)
                        for job, score in filtered]
            logger.info(f"Multi-source boost applied to {len(multi_source_ids)} jobs (+3 pts)")
        timer.stop()

        timer.stop("Scoring & filtering")
        timer.start("DB insert/update")
        new_jobs = db.add_jobs(filtered, salaries=salaries, deadlines=deadlines,
                               gap_fits=gap_fits, merge_info=merge_info, scopes=scopes)
        logger.info(f"New jobs (not seen before): {len(new_jobs)}")
        timer.stop()

        timer.start("Expiration")
        expired_count = db.expire_jobs()
        for src_name in ("greenhouse", "ashby", "lever", "pinpoint", "workable",
                          "smartrecruiters", "recruitee", "teamtailor", "rippling",
                          "jobvite", "jazzhr", "breezyhr"):
            if src_name in job_ids_by_source and job_ids_by_source[src_name]:
                db.mark_missing_from_source(src_name, job_ids_by_source[src_name])
        timer.stop()

        # ── Phase: Link validation (check for dead links on high-scoring jobs) ──
        timer.start("Link validation")
        link_results = {"removed": [], "total_checked": 0, "active": 0, "errors": 0}
        try:
            link_results = validate_job_links(db, min_score=70)
            dead_count = len(link_results["removed"])
            if dead_count > 0:
                logger.warning(
                    f"Link validation: {dead_count} dead links found and marked expired "
                    f"({link_results['total_checked']} checked, {link_results['active']} active)"
                )
                for entry in link_results["removed"]:
                    logger.info(f"  REMOVED: [{entry['score']}] {entry['title']} @ {entry['company']} — {entry['reason']}")
        except Exception as e:
            logger.error(f"Link validation failed: {e}")
        timer.stop()

        company_intel = {}
        if enrich and new_jobs:
            timer.start("Company enrichment")
            try:
                company_intel = enrich_jobs(new_jobs, db)
            except Exception as e:
                logger.error(f"Company enrichment failed: {e}")
            timer.stop()

        # Filter out any jobs that were just marked expired by link validation
        if new_jobs:
            expired_ids = set()
            for entry in (link_results.get("removed", []) + link_results.get("redirect", [])):
                expired_ids.add(entry["job_id"])
            if expired_ids:
                before_count = len(new_jobs)
                new_jobs = [(job, score) for job, score in new_jobs if job.job_id not in expired_ids]
                removed_from_digest = before_count - len(new_jobs)
                if removed_from_digest:
                    logger.info(f"Removed {removed_from_digest} expired jobs from notification digest")

        deadline_alerts = db.get_deadline_alerts(days_ahead=7)
        if deadline_alerts:
            logger.info(f"Deadline alerts: {len(deadline_alerts)} jobs closing within 7 days")

        if dry_run:
            logger.info("DRY RUN — skipping notifications")
            for job, score in new_jobs[:10]:
                logger.info(f"  [{score}] {job.title} @ {job.company} — {job.location}")
            for da in deadline_alerts[:5]:
                logger.info(f"  ⏰ {da['title']} @ {da['company']} — closes {da['deadline_date']}")
        else:
            timer.start("Notifications")
            stats = db.get_stats()

            # Passive-monitoring mode: only notify on Top Target hits
            # (rank ≥ 80 AND gap-fit ≥ 80). See docs/MODE_CHANGE_2026-MAY.md.
            search_mode = (profile.get("career") or {}).get("search_mode", "active")
            digest_jobs = new_jobs
            if search_mode == "passive_monitoring":
                tt_jobs = []
                for job, score in new_jobs:
                    if score < 80:
                        continue
                    gf = (gap_fits.get(job.job_id) or {}).get("gap_fit_score") or 0
                    if gf >= 80:
                        tt_jobs.append((job, score))
                logger.info(
                    f"Passive-monitoring filter: {len(tt_jobs)}/{len(new_jobs)} Top Target jobs "
                    f"(rank≥80 AND fit≥80)"
                )
                digest_jobs = tt_jobs

            if digest_jobs or deadline_alerts:
                gmail_notifier.send_digest(digest_jobs, stats, company_intel=company_intel, deadline_alerts=deadline_alerts, gap_fits=gap_fits)
                macos_notifier.send_digest(digest_jobs, stats, deadline_alerts=deadline_alerts, gap_fits=gap_fits)
                push_notifier.send_digest(digest_jobs, stats, deadline_alerts=deadline_alerts, gap_fits=gap_fits)
                if digest_jobs:
                    db.mark_sent([job.job_id for job, _ in digest_jobs])
            else:
                logger.info("No notification-worthy jobs or deadline alerts")
            timer.stop()

            timer.start("Cleanup")
            db.cleanup_old(days=90)
            # Housekeeping: purge old query log and source health
            db.purge_query_log(days=90)
            db.purge_source_health(days=90)
            # Rotate logs and reports
            _rotate_files(PROJECT_ROOT / "data" / "reports", pattern="weekly_*.html", keep=12)
            _rotate_log(LOG_PATH, max_mb=10)
            timer.stop()

        # Record source health metrics
        timer.start("Source health")
        for src_name, count in counts_by_source.items():
            # Estimate fetch time from timer (approximation)
            fetch_time = 0.0
            for child in timer.root.children:
                if child.name == "Source fetching":
                    fetch_time = child.elapsed / max(len(counts_by_source), 1)
                    break
            anomaly = db.record_source_health(
                source=src_name,
                job_count=count,
                failure_count=0,
                fetch_time_s=round(fetch_time, 1),
            )
            if anomaly:
                logger.warning(f"Source health anomaly for {src_name}: code={anomaly}")
        timer.stop()

    timer.stop("Database & notifications")

    # Print timing breakdown
    logger.info(timer.format())

    elapsed = timer.root.elapsed
    logger.info(
        f"=== Done in {elapsed:.1f}s — "
        f"fetched: {total_raw}, deduped: {dupes_removed}, filtered: {len(filtered)}, "
        f"new: {len(new_jobs)}, sent: {len(new_jobs) if not dry_run else 0} ==="
    )


def run_test():
    """Send test notifications with dummy data."""
    logger = logging.getLogger(__name__)
    logger.info("Sending test notifications...")

    fake_jobs = [
        (Job(
            title="Senior Manager Finance Operations",
            company="Anthropic",
            location="San Francisco, CA",
            description="Lead finance operations and P2P transformation for a high-growth AI company.",
            url="https://boards.greenhouse.io/anthropic",
            source="greenhouse",
            posted_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        ), 82),
        (Job(
            title="Manager Finance Transformation",
            company="Stripe",
            location="San Francisco, CA (Hybrid)",
            description="Drive automation and process optimization across global finance.",
            url="https://boards.greenhouse.io/stripe",
            source="greenhouse",
            posted_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        ), 68),
        (Job(
            title="Finance Operations Manager",
            company="Databricks",
            location="Remote — US",
            description="Own procure-to-pay and accounts payable operations at scale.",
            url="https://boards.greenhouse.io/databricks",
            source="greenhouse",
            posted_date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        ), 55),
    ]

    fake_stats = {
        "total_jobs": 142,
        "new_today": 3,
        "sent_total": 47,
        "by_source": {"greenhouse": 98, "lever": 27, "google_jobs": 17},
        "average_score": 41.3,
        "top_companies": [
            {"company": "Stripe", "count": 12},
            {"company": "Anthropic", "count": 8},
        ],
    }

    gmail_notifier.send_digest(fake_jobs, fake_stats)
    macos_notifier.send_digest(fake_jobs, fake_stats)
    push_notifier.send_digest(fake_jobs, fake_stats)
    logger.info("Test notifications sent (check inbox, macOS banners, and phone)")


def run_stats():
    """Print database statistics."""
    with Database() as db:
        stats = db.get_stats()

    print("\n╔══════════════════════════════════╗")
    print("║     JobHunter Database Stats     ║")
    print("╠══════════════════════════════════╣")
    print(f"║  Total jobs:    {stats['total_jobs']:<16} ║")
    print(f"║  New today:     {stats['new_today']:<16} ║")
    print(f"║  Sent total:    {stats['sent_total']:<16} ║")
    print(f"║  Avg score:     {stats['average_score']:<16} ║")
    print("╠══════════════════════════════════╣")
    print("║  By Source:                      ║")
    for source, count in stats.get("by_source", {}).items():
        print(f"║    {source:<14} {count:<14} ║")
    if not stats.get("by_source"):
        print("║    (none yet)                    ║")
    print("╠══════════════════════════════════╣")
    print("║  Top Companies:                  ║")
    for entry in stats.get("top_companies", [])[:5]:
        name = entry["company"][:18]
        print(f"║    {name:<18} {entry['count']:<10} ║")
    if not stats.get("top_companies"):
        print("║    (none yet)                    ║")
    print("╚══════════════════════════════════╝\n")


def run_salary_stats():
    """Print salary statistics from the database."""
    with Database() as db:
        stats = db.get_salary_stats()

    with_sal = stats["with_salary"]
    without_sal = stats["without_salary"]
    total = stats["total_jobs"]
    pct = (with_sal / total * 100) if total else 0

    print("\n╔═══════════════════════════════════════╗")
    print("║       JobHunter Salary Stats          ║")
    print("╠═══════════════════════════════════════╣")
    print(f"║  Total jobs:        {total:<17} ║")
    print(f"║  With salary:       {with_sal:<5} ({pct:.0f}%)          ║")
    print(f"║  Without salary:    {without_sal:<17} ║")
    print("╠═══════════════════════════════════════╣")
    if with_sal:
        print(f"║  Avg min salary:    ${stats['avg_min']:>8,}          ║")
        print(f"║  Avg max salary:    ${stats['avg_max']:>8,}          ║")
    else:
        print("║  No salary data yet                   ║")
    print("╠═══════════════════════════════════════╣")
    print("║  By Score Tier:                       ║")
    for tier, data in stats.get("by_score_tier", {}).items():
        if data["count"]:
            print(f"║    {tier}: {data['count']} jobs  ${data['avg_min']:,}-${data['avg_max']:,}  ║")
        else:
            print(f"║    {tier}: no salary data              ║")
    print("╚═══════════════════════════════════════╝\n")


def parse_args():
    parser = argparse.ArgumentParser(description="JobHunter — automated job search pipeline")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and score but don't send notifications")
    parser.add_argument("--test", action="store_true", help="Send test notifications with dummy data")
    parser.add_argument("--stats", action="store_true", help="Print database statistics")
    parser.add_argument("--sources", type=str, default=None, help="Comma-separated sources: serpapi,greenhouse,lever,ashby")
    parser.add_argument("--rebuild-profile", action="store_true", help="Force recompute the semantic profile embedding")
    parser.add_argument("--no-semantic", action="store_true", help="Disable semantic matching (keyword-only scoring)")
    parser.add_argument("--salary-stats", action="store_true", help="Print salary statistics")
    parser.add_argument("--weekly-report", action="store_true", help="Generate and send weekly report")
    parser.add_argument("--enrich-top", action="store_true", help="Enrich top companies from existing DB (manual run)")
    parser.add_argument("--no-enrich", action="store_true", help="Skip company intel enrichment")
    parser.add_argument("--discover", action="store_true", help="Discover new company job boards (strategies A+B, zero API calls)")
    parser.add_argument("--discover-all", action="store_true", help="Run all 5 discovery strategies (A-E)")
    parser.add_argument("--discover-builtin", action="store_true", help="Run BuiltIn scraping discovery (strategy C)")
    parser.add_argument("--discover-vcs", action="store_true", help="Run VC portfolio mining discovery (strategy E)")
    parser.add_argument("--discovery-report", action="store_true", help="Print discovery report")
    parser.add_argument("--auto-expand", action="store_true", help="Discover + auto-add qualifying companies to config")
    parser.add_argument("--dashboard", action="store_true", help="Start the local web dashboard on http://localhost:8050")
    parser.add_argument("--rescore", action="store_true", help="Rescore all jobs with current matcher (semantic + keyword)")
    parser.add_argument("--backfill-salary", action="store_true", help="Scrape job pages for missing salary (JSON-LD)")
    parser.add_argument("--optimize-db", action="store_true", help="Optimize database: slim low-score records, expire stale, vacuum")
    parser.add_argument("--block", type=str, default=None, metavar="COMPANY", help="Block a company from all sources")
    parser.add_argument("--unblock", type=str, default=None, metavar="COMPANY", help="Unblock a previously blocked company")
    parser.add_argument("--reason", type=str, default="", help="Reason for blocking (used with --block)")
    parser.add_argument("--api-budget", action="store_true", help="Show SerpAPI budget report")
    parser.add_argument("--production", action="store_true", help="Explicitly opt into production mode (real SERP API calls)")
    return parser.parse_args()


def run_api_budget():
    """Print SERP API budget report for all providers, with live sync."""
    from src.serpapi_budget import get_budget_status, get_mode
    from src.serp_providers import (
        get_all_provider_status, PROVIDER_ORDER,
        sync_all_providers, sync_serpapi_account, sync_serper_account,
    )

    # ── Live sync from provider APIs ──
    print("\nSyncing with provider APIs...")
    with Database() as db:
        sync_results = sync_all_providers(db=db)
        # Re-read status after any backfill
        status = get_budget_status(db)
        provider_status = get_all_provider_status(db)

    now = datetime.now(timezone.utc)
    month_name = now.strftime("%B %Y")

    # ── Legacy SerpAPI budget (for backward compat) ──
    used = status["monthly_used"]
    limit = status["monthly_limit"]
    remaining = status["monthly_remaining"]

    # Determine status emoji
    if status["exhausted"]:
        status_str = "\U0001f6a8 EXHAUSTED"
    elif status["critical_mode"]:
        status_str = "\U0001f6a8 Critical"
    elif status["conservation_mode"]:
        status_str = "\u26a0\ufe0f  Conservation"
    else:
        status_str = "\u2705 Normal"

    by_type = status["by_type"]
    daily = status["daily_used"]

    # ── SERP Provider Summary ──
    print(f"\nSERP Provider Budget Report \u2014 {month_name}")
    print("\u2500" * 55)

    total_remaining = 0
    active_provider = None
    for p in PROVIDER_ORDER:
        s = provider_status[p]
        key_icon = "\u2705" if s["has_key"] else "\u274c"
        if s["available"] and active_provider is None:
            active_provider = p
            active_icon = " \u25c0 ACTIVE"
        else:
            active_icon = ""

        if p == "serper":
            limit_label = f"{s['used']}/{s['limit']} lifetime"
        else:
            limit_label = f"{s['used']}/{s['limit']} this month"

        print(f"  {key_icon} {p:12s} {limit_label:24s} ({s['remaining']} remaining){active_icon}")

        # Show sync info if available
        sr = sync_results.get(p, {})
        if sr.get("synced"):
            if p == "serpapi":
                actual = sr["actual_used"]
                tracked = sr["tracked_used"]
                gap = sr["gap"]
                if gap > 0:
                    print(f"     \u2514\u2500 synced from API: {actual}/{sr['plan_total']} used "
                          f"[internal tracked {tracked} \u2014 backfilled gap of {gap}]")
                else:
                    print(f"     \u2514\u2500 synced from API: {actual}/{sr['plan_total']} used (tracking accurate)")
            elif p == "searchapi" and sr.get("remaining_credits") is not None:
                print(f"     \u2514\u2500 synced from API: {sr['remaining_credits']} credits remaining")
            elif p == "serper" and sr.get("credits_remaining") is not None:
                gap = sr.get("gap", 0)
                if gap > 0:
                    print(f"     \u2514\u2500 synced from API: {sr['credits_used']}/2500 used "
                          f"({sr['credits_remaining']} remaining) "
                          f"[backfilled {gap}]")
                else:
                    print(f"     \u2514\u2500 synced from API: {sr['credits_remaining']} credits remaining")
        elif sr.get("reason"):
            print(f"     \u2514\u2500 sync: {sr['reason']}")

        total_remaining += s["remaining"]

    print(f"\n  Total remaining:      {total_remaining} calls across all providers")

    # ── Fallback chain status ──
    chain_parts = []
    for p in PROVIDER_ORDER:
        s = provider_status[p]
        if s["has_key"]:
            if s["remaining"] > 0:
                chain_parts.append(f"{p} ({s['remaining']})")
            else:
                chain_parts.append(f"{p} (exhausted)")
    print(f"  Fallback chain:       {' \u2192 '.join(chain_parts) or 'NO PROVIDERS'}")

    # ── Breakdown by type ──
    print()
    print("  Usage by type:")
    print(f"    Job searches:         {by_type.get('serpapi', 0)} calls")
    print(f"    Company searches:     {by_type.get('serpapi_company', 0)} calls")
    print(f"    Company enrichment:   {by_type.get('enrichment', 0)} calls")
    print(f"    Company discovery:    {by_type.get('discovery', 0)} calls")
    print()
    print("  Today's usage:")
    print(f"    Job searches:         {daily.get('serpapi', 0)}/2")
    print(f"    Company searches:     {daily.get('serpapi_company', 0)}/2")
    print(f"    Enrichment:           {daily.get('enrichment', 0)}/5")
    print(f"    Discovery:            {daily.get('discovery', 0)}/10")
    print()
    print(f"  Mode:                 {get_mode()}")
    print(f"  Status:               {status_str}")
    print(f"  Last synced:          just now (live from provider APIs)")
    print()


def _enforce_mode(args) -> None:
    """
    Enforce SERP mode based on CLI flags.

    Development mode (zero API calls) for:
      --dry-run, --test, --discover (without --production),
      --enrich-top (without --production), --test-sources,
      --health, --api-budget, --rescore, --rebuild-profile,
      --optimize-db, --dashboard, --stats, --salary-stats,
      --block, --unblock, --discovery-report, --backfill-salary

    Production mode only for:
      Full daily run (no flags), --weekly-report, --sources,
      --discover --production, --enrich-top --production
    """
    import os as _os

    # Flags that NEVER need SERP calls
    no_serp_flags = (
        "test", "dashboard", "api_budget", "stats", "salary_stats",
        "optimize_db", "rescore", "rebuild_profile", "block", "unblock",
        "discovery_report", "backfill_salary",
    )
    for flag in no_serp_flags:
        if getattr(args, flag, False) or (flag == "block" and args.block) or (flag == "unblock" and args.unblock):
            _os.environ["SERPAPI_MODE"] = "development"
            return

    # Flags that default to development but can be overridden with --production
    dev_default_flags = (
        "dry_run", "discover", "discover_all", "discover_builtin",
        "discover_vcs", "auto_expand", "enrich_top",
    )
    for flag in dev_default_flags:
        if getattr(args, flag, False):
            if args.production:
                # Explicit production override
                _os.environ["SERPAPI_MODE"] = "production"
                return
            else:
                _os.environ["SERPAPI_MODE"] = "development"
                return

    # Full daily run, --weekly-report, --sources: respect .env setting
    # (defaults to development if not set, which is correct)


def main():
    setup_logging()
    logger = logging.getLogger(__name__)

    try:
        args = parse_args()

        # ── Enforce SERP mode based on CLI flags ──
        _enforce_mode(args)

        from src.serp_providers import log_serp_mode
        log_serp_mode()

        # Handle --production override warning
        if args.production:
            from src.serpapi_budget import is_production
            if is_production():
                logger.warning("\u26a0\ufe0f Production mode override — SERP API calls will be made")

        if args.test:
            run_test()
            sys.exit(0)

        if args.dashboard:
            from src.dashboard.app import run_dashboard
            run_dashboard()
            sys.exit(0)

        if args.api_budget:
            run_api_budget()
            sys.exit(0)

        if args.block:
            from src.blocker import add_blocked, get_blocked
            add_blocked(args.block, args.reason)
            logger.info(f"Blocked: {args.block}" + (f" — {args.reason}" if args.reason else ""))
            blocked = get_blocked()
            logger.info(f"Currently blocked ({len(blocked)}): {', '.join(b['name'] for b in blocked)}")
            sys.exit(0)

        if args.unblock:
            from src.blocker import remove_blocked
            removed = remove_blocked(args.unblock)
            if removed:
                logger.info(f"Unblocked: {args.unblock}")
            else:
                logger.warning(f"Company not found in blocked list: {args.unblock}")
            sys.exit(0)

        if args.stats:
            run_stats()
            sys.exit(0)

        if args.salary_stats:
            run_salary_stats()
            sys.exit(0)

        if args.weekly_report:
            with Database() as db:
                send_weekly_report(db)
            sys.exit(0)

        if args.optimize_db:
            logger.info("Optimizing database...")
            with Database() as db:
                # First run expiration
                expired = db.expire_jobs()
                # Then optimize (slim + cleanup + vacuum)
                stats = db.optimize_database()

            print("\n╔══════════════════════════════════════╗")
            print("║     Database Optimization Results    ║")
            print("╠══════════════════════════════════════╣")
            print(f"║  Records optimized (slimmed): {stats['records_optimized']:<6} ║")
            print(f"║  Expired slimmed (>90d):      {stats['slimmed_expired']:<6} ║")
            print(f"║  Deleted minimal (>30d):      {stats['deleted_minimal']:<6} ║")
            print(f"║  Deleted expired (>120d):     {stats['deleted_expired']:<6} ║")
            print(f"║  Jobs expired this run:       {expired:<6} ║")
            print("╠══════════════════════════════════════╣")
            print(f"║  DB size before:   {stats['db_size_before_mb']:>6.1f} MB        ║")
            print(f"║  DB size after:    {stats['db_size_after_mb']:>6.1f} MB        ║")
            print(f"║  Space freed:      {stats['freed_mb']:>6.1f} MB        ║")
            print("╚══════════════════════════════════════╝\n")
            sys.exit(0)

        if args.enrich_top:
            logger.info("Enriching top companies from existing database...")
            with Database() as db:
                # Get unsent high-scoring jobs to enrich
                top_jobs = db.get_unsent_jobs(min_score=65)
                if not top_jobs:
                    # Fall back to all 65+ jobs
                    cur = db.conn.cursor()
                    rows = cur.execute(
                        "SELECT DISTINCT company FROM jobs WHERE score >= 65"
                    ).fetchall()
                    companies = [row["company"] for row in rows]
                    logger.info(f"Found {len(companies)} companies with 65+ jobs")
                    from src.company_intel import enrich_company
                    for company in companies:
                        cached = db.get_company_intel(company)
                        if cached:
                            logger.info(f"  {company}: cached")
                            continue
                        monthly = db.get_serpapi_monthly_count()
                        if monthly >= 90:
                            logger.warning("SerpAPI budget exhausted")
                            break
                        intel = enrich_company(company, db=db)
                        if intel:
                            db.save_company_intel(company, intel)
                            logger.info(f"  {company}: enriched")
                else:
                    intel = enrich_jobs(top_jobs, db)
                    logger.info(f"Enriched {len(intel)} companies")
            sys.exit(0)

        if args.rescore:
            logger.info("Rescoring all jobs with current matcher...")
            init_semantic(rebuild=False)
            profile = load_profile()

            with Database() as db:
                # Get before stats
                cur = db.conn.cursor()
                before = cur.execute(
                    "SELECT COUNT(*) as cnt, AVG(score) as avg, MAX(score) as top FROM jobs"
                ).fetchone()
                before_avg = round(before["avg"], 1) if before["avg"] else 0
                before_top = before["top"] or 0
                total = before["cnt"]

                logger.info(f"Before: {total} jobs, avg score {before_avg}, top score {before_top}")

                # Fetch all jobs
                rows = cur.execute(
                    """SELECT job_id, title, company, location, description, url,
                              source, score, posted_date
                       FROM jobs"""
                ).fetchall()

                all_jobs = []
                old_scores = {}
                for row in rows:
                    job = Job(
                        title=row["title"],
                        company=row["company"],
                        location=row["location"],
                        description=row["description"],
                        url=row["url"],
                        source=row["source"],
                        posted_date=row["posted_date"],
                        job_id=row["job_id"],
                    )
                    all_jobs.append(job)
                    old_scores[row["job_id"]] = row["score"]

                # Rescore and extract deadlines + gap-fit
                scored, _, _, _, scopes = score_jobs(all_jobs, profile)
                dl_data = extract_deadlines(all_jobs)

                # Compute gap-fit for all jobs with descriptions
                from src.gap_fit import calculate_gap_fit
                import json as _json
                gf_data = {}
                for job, _ in scored:
                    if job.description:
                        gf_data[job.job_id] = calculate_gap_fit(job.title, job.description, job.company)

                # Update DB and track changes
                went_up = 0
                went_down = 0
                unchanged = 0
                for job, new_score in scored:
                    old_score = old_scores.get(job.job_id, 0)
                    if new_score > old_score:
                        went_up += 1
                    elif new_score < old_score:
                        went_down += 1
                    else:
                        unchanged += 1
                    dl = dl_data.get(job.job_id, {})
                    gf = gf_data.get(job.job_id)
                    gf_score = gf["gap_fit_score"] if gf else None
                    gf_json = _json.dumps(gf) if gf else None
                    sc = scopes.get(job.job_id)
                    sc_type = sc["scope_type"] if sc else None
                    sc_conf = sc["scope_confidence"] if sc else None
                    sc_json = _json.dumps(sc) if sc else None
                    cur.execute(
                        """UPDATE jobs SET score = ?,
                           deadline_date = COALESCE(?, deadline_date),
                           deadline_raw = COALESCE(?, deadline_raw),
                           urgency = COALESCE(?, urgency),
                           staleness = COALESCE(?, staleness),
                           gap_fit_score = COALESCE(?, gap_fit_score),
                           gap_fit_data = COALESCE(?, gap_fit_data),
                           scope_type = ?,
                           scope_confidence = ?,
                           scope_data = ?
                           WHERE job_id = ?""",
                        (new_score,
                         dl.get("deadline_date"), dl.get("deadline_raw"),
                         dl.get("urgency"), dl.get("staleness"),
                         gf_score, gf_json,
                         sc_type, sc_conf, sc_json,
                         job.job_id),
                    )
                db.conn.commit()

                # Get after stats
                after = cur.execute(
                    "SELECT AVG(score) as avg, MAX(score) as top FROM jobs"
                ).fetchone()
                after_avg = round(after["avg"], 1) if after["avg"] else 0
                after_top = after["top"] or 0

                logger.info(f"Rescored {total} jobs:")
                logger.info(f"  Score went UP:   {went_up}")
                logger.info(f"  Score went DOWN: {went_down}")
                logger.info(f"  Unchanged:       {unchanged}")
                logger.info(f"  Avg score: {before_avg} -> {after_avg}")
                logger.info(f"  Top score: {before_top} -> {after_top}")

            sys.exit(0)

        if args.backfill_salary:
            from src.salary_scraper import backfill_salaries
            with Database() as db:
                cur = db.conn.cursor()
                before = cur.execute(
                    "SELECT COUNT(*) FROM jobs WHERE salary_min IS NOT NULL AND salary_min > 0"
                ).fetchone()[0]
                total = cur.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
                logger.info(f"Before: {before}/{total} jobs with salary ({before/total*100:.1f}%)")

                stats = backfill_salaries(db)

                after = cur.execute(
                    "SELECT COUNT(*) FROM jobs WHERE salary_min IS NOT NULL AND salary_min > 0"
                ).fetchone()[0]
                logger.info(f"After:  {after}/{total} jobs with salary ({after/total*100:.1f}%)")
                logger.info(f"New from scraping: {stats['found']}")
            sys.exit(0)

        if args.discovery_report:
            with Database() as db:
                print_discovery_report(db)
            sys.exit(0)

        if args.discover or args.discover_all or args.discover_builtin or args.discover_vcs or args.auto_expand:
            with Database() as db:
                if args.discover_all:
                    result = run_all_discoveries(db)
                elif args.discover_builtin:
                    result = run_all_discoveries(db, strategies=["c"])
                elif args.discover_vcs:
                    result = run_all_discoveries(db, strategies=["e"])
                else:
                    result = run_all_discoveries(db, strategies=["a", "b", "d", "g", "h"])

                total = result["total_discovered"]
                if total:
                    logger.info(f"Discovered {total} companies with job boards:")
                    for key, data in result["strategies"].items():
                        for d in data.get("discoveries", []):
                            logger.info(f"  [{key.upper()}] {d['company']} -> {d['platform']}/{d['slug']}")
                else:
                    logger.info("No new company boards discovered")

                if args.auto_expand:
                    added = auto_add_companies(db)
                    if added:
                        logger.info(f"Auto-added {len(added)} companies to companies.yaml:")
                        for a in added:
                            logger.info(f"  {a['company']} -> {a['platform']}/{a['slug']}")
                    else:
                        logger.info("No companies qualified for auto-add")

                print_discovery_report(db)
            sys.exit(0)

        # Note: dev mode already enforced by _enforce_mode() for --dry-run

        # ── Sync provider usage on production runs ──
        if not args.dry_run:
            from src.serp_providers import sync_all_providers, _is_production
            if _is_production():
                try:
                    with Database() as db:
                        sync_all_providers(db=db)
                except Exception as e:
                    logger.warning(f"Provider usage sync failed: {e}")

        # Initialize semantic matching (unless disabled)
        if args.rebuild_profile:
            logger.info("Rebuilding semantic profile embedding...")
            init_semantic(rebuild=True)
            if not args.dry_run and not args.sources:
                logger.info("Profile embedding rebuilt. Run again to use it, or continue with --dry-run.")
                sys.exit(0)
        elif not args.no_semantic:
            init_semantic(rebuild=False)

        profile = load_profile()

        sources = None
        if args.sources:
            sources = [s.strip() for s in args.sources.split(",")]
            invalid = [s for s in sources if s not in SOURCE_MAP]
            if invalid:
                logger.error(f"Unknown sources: {invalid}. Valid: {list(SOURCE_MAP.keys())}")
                sys.exit(1)

        run_daily(profile, sources=sources, dry_run=args.dry_run, enrich=not args.no_enrich)

    except KeyboardInterrupt:
        logger.info("Interrupted by user")
        sys.exit(130)
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
