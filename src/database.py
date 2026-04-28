"""
SQLite database for tracking jobs, digests, query history, and company intel.
"""

import json
import logging
import os
import sqlite3
from calendar import monthrange
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.models import Job

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "jobhunter.db"


class Database:
    """SQLite database manager for jobhunter."""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self.conn = None

    def __enter__(self):
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._create_tables()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.conn:
            self.conn.close()
            self.conn = None

    def _create_tables(self):
        cur = self.conn.cursor()
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY,
                job_id TEXT UNIQUE,
                title TEXT,
                company TEXT,
                location TEXT,
                description TEXT,
                url TEXT,
                source TEXT,
                score INTEGER,
                posted_date TEXT,
                first_seen_date TEXT,
                last_seen_date TEXT,
                sent BOOLEAN DEFAULT 0,
                salary_min INTEGER,
                salary_max INTEGER
            );
            CREATE TABLE IF NOT EXISTS digest_history (
                id INTEGER PRIMARY KEY,
                date TEXT,
                job_count INTEGER,
                job_ids TEXT
            );
            CREATE TABLE IF NOT EXISTS query_log (
                id INTEGER PRIMARY KEY,
                query_text TEXT,
                source TEXT,
                date TEXT,
                results_count INTEGER
            );
            CREATE TABLE IF NOT EXISTS discovered_companies (
                id INTEGER PRIMARY KEY,
                company_name TEXT UNIQUE,
                slug TEXT,
                platform TEXT,
                discovered_date TEXT,
                added_to_config BOOLEAN DEFAULT 0,
                source_job_title TEXT
            );
            CREATE TABLE IF NOT EXISTS company_intel (
                id INTEGER PRIMARY KEY,
                company_name TEXT UNIQUE,
                funding_stage TEXT,
                valuation_or_market_cap TEXT,
                employee_count TEXT,
                recent_news TEXT,
                headquarters TEXT,
                fetched_date TEXT
            );
        """)
        self.conn.commit()

        # Migrate: add salary columns to existing databases
        try:
            cur.execute("ALTER TABLE jobs ADD COLUMN salary_min INTEGER")
            cur.execute("ALTER TABLE jobs ADD COLUMN salary_max INTEGER")
            self.conn.commit()
            logger.info("Database: migrated — added salary columns")
        except sqlite3.OperationalError:
            pass  # columns already exist

        # Migrate: add status column for application tracking
        try:
            cur.execute("ALTER TABLE jobs ADD COLUMN status TEXT")
            self.conn.commit()
            logger.info("Database: migrated — added status column")
        except sqlite3.OperationalError:
            pass  # column already exists

        # Migrate: add ethics columns to company_intel
        for col in ("mission_statement", "glassdoor_rating", "controversies", "dei_rating", "user_note"):
            try:
                cur.execute(f"ALTER TABLE company_intel ADD COLUMN {col} TEXT")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Migrate: add company size columns to company_intel
        size_cols = [
            ("employee_count_raw", "TEXT"),
            ("employee_count_num", "INTEGER"),
            ("company_size_category", "TEXT"),
        ]
        for col_name, col_type in size_cols:
            try:
                cur.execute(f"ALTER TABLE company_intel ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Migrate: add category column to company_intel
        try:
            cur.execute("ALTER TABLE company_intel ADD COLUMN category TEXT")
            self.conn.commit()
        except sqlite3.OperationalError:
            pass  # column already exists

        # Migrate: add deadline/staleness columns to jobs
        for col_name, col_type in [
            ("deadline_date", "TEXT"),
            ("deadline_raw", "TEXT"),
            ("urgency", "TEXT"),
            ("staleness", "TEXT"),
        ]:
            try:
                cur.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Migrate: add link validation columns to jobs
        for col_name, col_type in [
            ("last_validated_date", "TEXT"),
            ("validation_status", "TEXT"),
            ("expired_reason", "TEXT"),
        ]:
            try:
                cur.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass

        # Migrate: add dedup columns to jobs
        for col_name, col_type in [
            ("alt_urls", "TEXT"),
            ("found_on_sources", "TEXT"),
            ("duplicate_of", "TEXT"),
        ]:
            try:
                cur.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Migrate: add tracker reason / notes / timestamp columns
        for col_name, col_type in [
            ("tracker_reason", "TEXT"),
            ("tracker_notes", "TEXT"),
            ("status_updated_date", "TEXT"),
        ]:
            try:
                cur.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Search monitoring table for company-targeted SerpAPI rotation
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS search_monitor (
                id INTEGER PRIMARY KEY,
                company_name TEXT UNIQUE,
                query_text TEXT,
                last_searched TEXT,
                results_found INTEGER DEFAULT 0,
                batch_group INTEGER DEFAULT 0
            );
        """)
        self.conn.commit()

        # Migrate: add semantic score caching and pre-semantic columns
        for col_name, col_type in [
            ("description_hash", "TEXT"),
            ("semantic_score", "REAL"),
            ("semantic_scored_date", "TEXT"),
            ("pre_semantic_score", "INTEGER"),
        ]:
            try:
                cur.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Source health monitoring table
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS source_health (
                id INTEGER PRIMARY KEY,
                source TEXT,
                date TEXT,
                job_count INTEGER,
                failure_count INTEGER DEFAULT 0,
                fetch_time_s REAL,
                avg_7d REAL,
                anomaly INTEGER DEFAULT 0,
                UNIQUE(source, date)
            );
        """)
        self.conn.commit()

        # Slug cache table for discovery (avoid re-probing)
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS slug_cache (
                id INTEGER PRIMARY KEY,
                company_name TEXT,
                slug_tried TEXT,
                platform TEXT,
                result TEXT,
                checked_date TEXT,
                UNIQUE(company_name, slug_tried, platform)
            );
            CREATE TABLE IF NOT EXISTS discovery_effectiveness (
                id INTEGER PRIMARY KEY,
                strategy TEXT NOT NULL,
                run_date TEXT NOT NULL,
                companies_scanned INTEGER DEFAULT 0,
                new_companies_found INTEGER DEFAULT 0,
                boards_detected INTEGER DEFAULT 0,
                relevant_roles_found INTEGER DEFAULT 0,
                auto_added_count INTEGER DEFAULT 0,
                serp_calls_used INTEGER DEFAULT 0,
                run_time_seconds REAL DEFAULT 0.0
            );
        """)
        self.conn.commit()

        # Migrate discovered_companies: add new columns
        for col_name, col_type, default in [
            ("discovery_source", "TEXT", "''"),
            ("slug_detection_method", "TEXT", "''"),
            ("relevant_job_count", "INTEGER", "0"),
            ("status", "TEXT", "'monitoring'"),
            ("auto_added_date", "TEXT", "NULL"),
            ("last_checked_date", "TEXT", "NULL"),
        ]:
            try:
                cur.execute(f"ALTER TABLE discovered_companies ADD COLUMN {col_name} {col_type} DEFAULT {default}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass

        # Migrate: add scope columns to jobs
        for col_name, col_type in [
            ("scope_type", "TEXT"),
            ("scope_confidence", "REAL"),
            ("scope_data", "TEXT"),
        ]:
            try:
                cur.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Migrate: add gap-fit columns to jobs
        for col_name, col_type in [
            ("gap_fit_score", "INTEGER"),
            ("gap_fit_data", "TEXT"),
        ]:
            try:
                cur.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_type}")
                self.conn.commit()
            except sqlite3.OperationalError:
                pass  # column already exists

        # Enable WAL mode for better concurrent performance
        cur.execute("PRAGMA journal_mode=WAL")
        self.conn.commit()

        # Performance indexes
        cur.executescript("""
            CREATE INDEX IF NOT EXISTS idx_jobs_job_id ON jobs(job_id);
            CREATE INDEX IF NOT EXISTS idx_jobs_score ON jobs(score);
            CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company);
            CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source);
            CREATE INDEX IF NOT EXISTS idx_jobs_first_seen ON jobs(first_seen_date);
            CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
            CREATE INDEX IF NOT EXISTS idx_jobs_duplicate_of ON jobs(duplicate_of);
        """)
        self.conn.commit()

        logger.debug("Database tables initialized")

    def _today(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    # Threshold for full vs minimal storage
    SLIM_THRESHOLD = 60

    def add_jobs(self, scored_jobs: list[tuple[Job, int]], salaries: dict | None = None,
                 deadlines: dict | None = None, gap_fits: dict | None = None,
                 merge_info: dict | None = None, scopes: dict | None = None) -> list[tuple[Job, int]]:
        """
        Insert new jobs and update last_seen_date for existing ones.

        Two-tier storage:
        - Score >= 60: full record with description, url, location, etc.
        - Score < 60: minimal record (job_id, title, company, score, source, first_seen_date)

        Returns only NEW jobs (not previously in the database).
        """
        cur = self.conn.cursor()
        today = self._today()
        salaries = salaries or {}
        deadlines = deadlines or {}
        gap_fits = gap_fits or {}
        merge_info = merge_info or {}
        scopes = scopes or {}
        new_jobs = []

        for job, score in scored_jobs:
            sal = salaries.get(job.job_id)
            sal_min = sal["min"] if sal else None
            sal_max = sal["max"] if sal else None
            dl = deadlines.get(job.job_id, {})
            gf = gap_fits.get(job.job_id)
            gf_score = gf["gap_fit_score"] if gf else None
            gf_data = json.dumps(gf) if gf else None
            sc = scopes.get(job.job_id)
            sc_type = sc["scope_type"] if sc else None
            sc_conf = sc["scope_confidence"] if sc else None
            sc_data = json.dumps(sc) if sc else None
            mi = merge_info.get(job.job_id, {})
            alt_urls = json.dumps(mi["alt_urls"]) if mi.get("alt_urls") else None
            found_on = mi.get("found_on_sources") or None

            # Normalize posted_date so SQLite julianday() can parse it and
            # we never store relative strings ("12 days ago") or future dates.
            from src.date_utils import normalize_posted_date
            job.posted_date = normalize_posted_date(job.posted_date)

            existing = cur.execute(
                "SELECT job_id, score FROM jobs WHERE job_id = ?", (job.job_id,)
            ).fetchone()

            if existing:
                old_score = existing["score"] or 0
                cur.execute(
                    """UPDATE jobs SET last_seen_date = ?, score = ?,
                       salary_min = COALESCE(?, salary_min),
                       salary_max = COALESCE(?, salary_max),
                       deadline_date = COALESCE(?, deadline_date),
                       deadline_raw = COALESCE(?, deadline_raw),
                       urgency = COALESCE(?, urgency),
                       staleness = COALESCE(?, staleness),
                       gap_fit_score = COALESCE(?, gap_fit_score),
                       gap_fit_data = COALESCE(?, gap_fit_data),
                       scope_type = COALESCE(?, scope_type),
                       scope_confidence = COALESCE(?, scope_confidence),
                       scope_data = COALESCE(?, scope_data),
                       alt_urls = COALESCE(?, alt_urls),
                       found_on_sources = COALESCE(?, found_on_sources)
                       WHERE job_id = ?""",
                    (today, score, sal_min, sal_max,
                     dl.get("deadline_date"), dl.get("deadline_raw"),
                     dl.get("urgency"), dl.get("staleness"),
                     gf_score, gf_data,
                     sc_type, sc_conf, sc_data,
                     alt_urls, found_on,
                     job.job_id),
                )
                # If score dropped below threshold, slim it down
                if score < self.SLIM_THRESHOLD and old_score >= self.SLIM_THRESHOLD:
                    self.slim_record(job.job_id)
                # If score rose above threshold and we have data, backfill
                elif score >= self.SLIM_THRESHOLD and old_score < self.SLIM_THRESHOLD:
                    cur.execute(
                        """UPDATE jobs SET
                           description = COALESCE(description, ?),
                           url = COALESCE(url, ?),
                           location = COALESCE(location, ?)
                           WHERE job_id = ?""",
                        (job.description, job.url, job.location, job.job_id),
                    )
            else:
                if score >= self.SLIM_THRESHOLD:
                    # TIER 1: full record
                    cur.execute(
                        """INSERT INTO jobs
                           (job_id, title, company, location, description, url,
                            source, score, posted_date, first_seen_date, last_seen_date,
                            salary_min, salary_max,
                            deadline_date, deadline_raw, urgency, staleness,
                            gap_fit_score, gap_fit_data,
                            scope_type, scope_confidence, scope_data,
                            alt_urls, found_on_sources)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            job.job_id, job.title, job.company, job.location,
                            job.description, job.url, job.source, score,
                            job.posted_date, today, today, sal_min, sal_max,
                            dl.get("deadline_date"), dl.get("deadline_raw"),
                            dl.get("urgency"), dl.get("staleness"),
                            gf_score, gf_data,
                            sc_type, sc_conf, sc_data,
                            alt_urls, found_on,
                        ),
                    )
                else:
                    # TIER 2: minimal record — just enough for dedup
                    cur.execute(
                        """INSERT INTO jobs
                           (job_id, title, company, source, score,
                            first_seen_date, last_seen_date)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (job.job_id, job.title, job.company, job.source, score,
                         today, today),
                    )
                new_jobs.append((job, score))

        # Mark duplicate job_ids as hidden
        for primary_id, info in merge_info.items():
            for dup_id in info.get("duplicate_ids", []):
                cur.execute(
                    "UPDATE jobs SET duplicate_of = ? WHERE job_id = ? AND duplicate_of IS NULL",
                    (primary_id, dup_id),
                )

        self.conn.commit()
        logger.info(f"Database: {len(new_jobs)} new, {len(scored_jobs) - len(new_jobs)} updated")
        return new_jobs

    def get_unsent_jobs(self, min_score: int = 25) -> list[tuple[Job, int]]:
        """Return jobs not yet sent in a digest, above min_score."""
        cur = self.conn.cursor()
        rows = cur.execute(
            """SELECT * FROM jobs
               WHERE sent = 0 AND score >= ?
               AND COALESCE(status, 'new') != 'expired'
               ORDER BY score DESC""",
            (min_score,),
        ).fetchall()

        results = []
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
            results.append((job, row["score"]))

        logger.info(f"Database: {len(results)} unsent jobs above score {min_score}")
        return results

    def mark_sent(self, job_ids: list[str], date: str = None):
        """Mark jobs as sent and record in digest_history."""
        if not job_ids:
            return

        date = date or self._today()
        cur = self.conn.cursor()

        for jid in job_ids:
            cur.execute("UPDATE jobs SET sent = 1 WHERE job_id = ?", (jid,))

        cur.execute(
            "INSERT INTO digest_history (date, job_count, job_ids) VALUES (?, ?, ?)",
            (date, len(job_ids), json.dumps(job_ids)),
        )

        self.conn.commit()
        logger.info(f"Database: marked {len(job_ids)} jobs as sent for {date}")

    def log_query(self, query: str, source: str, count: int):
        """Log a search query and its result count."""
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO query_log (query_text, source, date, results_count) VALUES (?, ?, ?, ?)",
            (query, source, self._today(), count),
        )
        self.conn.commit()
        logger.debug(f"Logged query: {source}/{query!r} -> {count} results")

    def log_queries(self, queries: list[str], source: str):
        """Log multiple queries (convenience method for sources)."""
        for q in queries:
            self.log_query(q, source, 0)

    def get_stats(self) -> dict:
        """Return summary statistics about the database."""
        cur = self.conn.cursor()
        today = self._today()

        total = cur.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        new_today = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE first_seen_date = ?", (today,)
        ).fetchone()[0]
        sent_total = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE sent = 1"
        ).fetchone()[0]

        by_source = {}
        for row in cur.execute(
            "SELECT source, COUNT(*) as cnt FROM jobs GROUP BY source"
        ):
            by_source[row["source"]] = row["cnt"]

        avg_row = cur.execute("SELECT AVG(score) FROM jobs").fetchone()
        avg_score = round(avg_row[0], 1) if avg_row[0] is not None else 0

        top_companies = []
        for row in cur.execute(
            """SELECT company, COUNT(*) as cnt FROM jobs
               GROUP BY company ORDER BY cnt DESC LIMIT 10"""
        ):
            top_companies.append({"company": row["company"], "count": row["cnt"]})

        stats = {
            "total_jobs": total,
            "new_today": new_today,
            "sent_total": sent_total,
            "by_source": by_source,
            "average_score": avg_score,
            "top_companies": top_companies,
        }
        logger.info(f"Stats: {total} total, {new_today} new today, {sent_total} sent")
        return stats

    def get_salary_stats(self) -> dict:
        """Return salary statistics across stored jobs."""
        cur = self.conn.cursor()

        total = cur.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        with_salary = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE salary_min IS NOT NULL"
        ).fetchone()[0]

        avg_row = cur.execute(
            "SELECT AVG(salary_min), AVG(salary_max) FROM jobs WHERE salary_min IS NOT NULL"
        ).fetchone()
        avg_min = round(avg_row[0]) if avg_row[0] else 0
        avg_max = round(avg_row[1]) if avg_row[1] else 0

        # Salary by score tier
        tiers = {}
        for label, low, high in [("75-100", 75, 100), ("50-74", 50, 74), ("25-49", 25, 49)]:
            row = cur.execute(
                """SELECT COUNT(*) as cnt, AVG(salary_min), AVG(salary_max)
                   FROM jobs WHERE salary_min IS NOT NULL AND score BETWEEN ? AND ?""",
                (low, high),
            ).fetchone()
            tiers[label] = {
                "count": row[0],
                "avg_min": round(row[1]) if row[1] else 0,
                "avg_max": round(row[2]) if row[2] else 0,
            }

        return {
            "total_jobs": total,
            "with_salary": with_salary,
            "without_salary": total - with_salary,
            "avg_min": avg_min,
            "avg_max": avg_max,
            "by_score_tier": tiers,
        }

    def get_weekly_data(self) -> dict:
        """Return data for the weekly report (last 7 days)."""
        cur = self.conn.cursor()
        today = datetime.now(timezone.utc)
        week_ago = (today - timedelta(days=7)).strftime("%Y-%m-%d")
        today_str = today.strftime("%Y-%m-%d")

        # Total new this week
        total_new = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE first_seen_date >= ?", (week_ago,)
        ).fetchone()[0]

        # Average score this week
        avg_row = cur.execute(
            "SELECT AVG(score) FROM jobs WHERE first_seen_date >= ?", (week_ago,)
        ).fetchone()
        avg_score = round(avg_row[0], 1) if avg_row[0] else 0

        # Top score this week
        top_row = cur.execute(
            "SELECT MAX(score) FROM jobs WHERE first_seen_date >= ?", (week_ago,)
        ).fetchone()
        top_score = top_row[0] if top_row[0] else 0

        # Jobs with salary > $150K
        high_salary = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE first_seen_date >= ? AND salary_max >= 150000",
            (week_ago,),
        ).fetchone()[0]

        # Top 10 matches this week
        top_jobs = []
        for row in cur.execute(
            """SELECT job_id, title, company, location, url, score, source,
                      salary_min, salary_max, posted_date
               FROM jobs WHERE first_seen_date >= ?
               ORDER BY score DESC LIMIT 10""",
            (week_ago,),
        ):
            top_jobs.append(dict(row))

        # Jobs per day
        daily_counts = {}
        for row in cur.execute(
            """SELECT first_seen_date, COUNT(*) as cnt
               FROM jobs WHERE first_seen_date >= ?
               GROUP BY first_seen_date ORDER BY first_seen_date""",
            (week_ago,),
        ):
            daily_counts[row["first_seen_date"]] = row["cnt"]

        # Score distribution this week
        score_dist = {"25-49": 0, "50-74": 0, "75-100": 0}
        for row in cur.execute(
            """SELECT
                 SUM(CASE WHEN score BETWEEN 25 AND 49 THEN 1 ELSE 0 END) as t1,
                 SUM(CASE WHEN score BETWEEN 50 AND 74 THEN 1 ELSE 0 END) as t2,
                 SUM(CASE WHEN score >= 75 THEN 1 ELSE 0 END) as t3
               FROM jobs WHERE first_seen_date >= ?""",
            (week_ago,),
        ):
            score_dist["25-49"] = row["t1"] or 0
            score_dist["50-74"] = row["t2"] or 0
            score_dist["75-100"] = row["t3"] or 0

        # Top companies this week
        top_companies = []
        for row in cur.execute(
            """SELECT company, COUNT(*) as cnt FROM jobs
               WHERE first_seen_date >= ?
               GROUP BY company ORDER BY cnt DESC LIMIT 10""",
            (week_ago,),
        ):
            top_companies.append({"company": row["company"], "count": row["cnt"]})

        # Source breakdown this week
        by_source = {}
        for row in cur.execute(
            """SELECT source, COUNT(*) as cnt FROM jobs
               WHERE first_seen_date >= ?
               GROUP BY source""",
            (week_ago,),
        ):
            by_source[row["source"]] = row["cnt"]

        # Salary insights this week
        sal_row = cur.execute(
            """SELECT AVG(salary_min), AVG(salary_max), COUNT(*)
               FROM jobs WHERE first_seen_date >= ? AND salary_min IS NOT NULL""",
            (week_ago,),
        ).fetchone()
        salary_avg_min = round(sal_row[0]) if sal_row[0] else 0
        salary_avg_max = round(sal_row[1]) if sal_row[1] else 0
        salary_count = sal_row[2]

        highest_paying = []
        for row in cur.execute(
            """SELECT title, company, salary_min, salary_max, score, url
               FROM jobs WHERE first_seen_date >= ? AND salary_max IS NOT NULL
               ORDER BY salary_max DESC LIMIT 5""",
            (week_ago,),
        ):
            highest_paying.append(dict(row))

        # Expired this week
        expired_this_week = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE status = 'expired' AND last_seen_date >= ?",
            (week_ago,),
        ).fetchone()[0]

        return {
            "date_from": week_ago,
            "date_to": today_str,
            "total_new": total_new,
            "avg_score": avg_score,
            "top_score": top_score,
            "high_salary_count": high_salary,
            "top_jobs": top_jobs,
            "daily_counts": daily_counts,
            "score_distribution": score_dist,
            "top_companies": top_companies,
            "by_source": by_source,
            "salary_avg_min": salary_avg_min,
            "salary_avg_max": salary_avg_max,
            "salary_count": salary_count,
            "highest_paying": highest_paying,
            "expired_this_week": expired_this_week,
        }

    def get_company_intel(self, company_name: str) -> dict | None:
        """Return cached company intel if fresh (within 30 days), else None."""
        cur = self.conn.cursor()
        row = cur.execute(
            "SELECT * FROM company_intel WHERE company_name = ?", (company_name,)
        ).fetchone()

        if not row:
            return None

        # Check freshness (30-day cache)
        fetched = row["fetched_date"]
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
        if fetched < cutoff:
            logger.debug(f"Company intel cache expired for {company_name}")
            return None

        return {
            "funding_stage": row["funding_stage"] or "",
            "valuation_or_market_cap": row["valuation_or_market_cap"] or "",
            "employee_count": row["employee_count"] or "",
            "recent_news": row["recent_news"] or "",
            "headquarters": row["headquarters"] or "",
            "mission_statement": row["mission_statement"] or "",
            "glassdoor_rating": row["glassdoor_rating"] or "",
            "controversies": row["controversies"] or "",
            "dei_rating": row["dei_rating"] or "",
            "user_note": row["user_note"] or "",
            "employee_count_raw": row["employee_count_raw"] or "",
            "employee_count_num": row["employee_count_num"] or 0,
            "company_size_category": row["company_size_category"] or "",
            "category": row["category"] or "",
        }

    def save_company_intel(self, company_name: str, intel: dict):
        """Insert or update company intel in the cache."""
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO company_intel
               (company_name, funding_stage, valuation_or_market_cap,
                employee_count, recent_news, headquarters,
                mission_statement, glassdoor_rating, controversies, dei_rating,
                employee_count_raw, employee_count_num, company_size_category,
                category, fetched_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(company_name) DO UPDATE SET
                 funding_stage = excluded.funding_stage,
                 valuation_or_market_cap = excluded.valuation_or_market_cap,
                 employee_count = excluded.employee_count,
                 recent_news = excluded.recent_news,
                 headquarters = excluded.headquarters,
                 mission_statement = excluded.mission_statement,
                 glassdoor_rating = excluded.glassdoor_rating,
                 controversies = excluded.controversies,
                 dei_rating = excluded.dei_rating,
                 employee_count_raw = excluded.employee_count_raw,
                 employee_count_num = excluded.employee_count_num,
                 company_size_category = excluded.company_size_category,
                 category = COALESCE(NULLIF(excluded.category, ''), category),
                 fetched_date = excluded.fetched_date""",
            (
                company_name,
                intel.get("funding_stage", ""),
                intel.get("valuation_or_market_cap", ""),
                intel.get("employee_count", ""),
                intel.get("recent_news", ""),
                intel.get("headquarters", ""),
                intel.get("mission_statement", ""),
                intel.get("glassdoor_rating", ""),
                intel.get("controversies", ""),
                intel.get("dei_rating", ""),
                intel.get("employee_count_raw", ""),
                intel.get("employee_count_num", 0),
                intel.get("company_size_category", ""),
                intel.get("category", ""),
                self._today(),
            ),
        )
        self.conn.commit()
        logger.debug(f"Saved company intel for {company_name}")

    def save_company_user_note(self, company_name: str, note: str):
        """Save a user note for a company."""
        cur = self.conn.cursor()
        cur.execute(
            """UPDATE company_intel SET user_note = ? WHERE company_name = ?""",
            (note, company_name),
        )
        if cur.rowcount == 0:
            # Create a minimal record if none exists
            cur.execute(
                """INSERT INTO company_intel (company_name, user_note, fetched_date)
                   VALUES (?, ?, ?)""",
                (company_name, note, self._today()),
            )
        self.conn.commit()

    def get_serpapi_monthly_count(self) -> int:
        """Count SerpAPI queries used this calendar month (job searches + intel)."""
        cur = self.conn.cursor()
        now = datetime.now(timezone.utc)
        month_start = now.strftime("%Y-%m-01")

        # Count from query_log (serpapi job searches)
        job_queries = cur.execute(
            "SELECT COUNT(*) FROM query_log WHERE source = 'serpapi' AND date >= ?",
            (month_start,),
        ).fetchone()[0]

        # Count from company_intel (each fetch = 1 SerpAPI call)
        intel_queries = cur.execute(
            "SELECT COUNT(*) FROM company_intel WHERE fetched_date >= ?",
            (month_start,),
        ).fetchone()[0]

        total = job_queries + intel_queries
        logger.debug(f"SerpAPI monthly usage: {job_queries} job + {intel_queries} intel = {total}")
        return total

    def get_top_companies_intel(self, limit: int = 5) -> list[dict]:
        """Return company intel for the most frequently matched companies (last 7 days)."""
        cur = self.conn.cursor()
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        rows = cur.execute(
            """SELECT j.company, COUNT(*) as job_count,
                      ci.funding_stage, ci.valuation_or_market_cap,
                      ci.employee_count, ci.recent_news, ci.headquarters,
                      ci.employee_count_raw, ci.employee_count_num,
                      ci.company_size_category, ci.category
               FROM jobs j
               LEFT JOIN company_intel ci ON j.company = ci.company_name
               WHERE j.first_seen_date >= ?
               GROUP BY j.company
               ORDER BY job_count DESC
               LIMIT ?""",
            (week_ago, limit),
        ).fetchall()

        results = []
        for row in rows:
            results.append({
                "company": row["company"],
                "job_count": row["job_count"],
                "funding_stage": row["funding_stage"] or "",
                "valuation_or_market_cap": row["valuation_or_market_cap"] or "",
                "employee_count": row["employee_count"] or "",
                "recent_news": row["recent_news"] or "",
                "headquarters": row["headquarters"] or "",
                "employee_count_raw": row["employee_count_raw"] or "",
                "employee_count_num": row["employee_count_num"] or 0,
                "company_size_category": row["company_size_category"] or "",
                "category": row["category"] or "",
            })
        return results

    def update_job_status(
        self,
        job_id: str,
        status: str,
        reason: str | None = None,
        notes: str | None = None,
    ) -> dict | None:
        """Update a job's application status, with optional reason + notes.

        Returns the updated job dict, or None if the (status, reason)
        pair is invalid or the job doesn't exist.
        """
        from src.tracker_taxonomy import (
            is_valid_status, is_valid_reason, normalize_status,
        )

        norm_status = normalize_status(status)
        if not is_valid_status(norm_status):
            return None
        # Reason is optional for non-closed statuses; required for some closed ones.
        # Validate only if the caller supplied one (UI may send empty string).
        if reason and not is_valid_reason(norm_status, reason):
            return None

        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        cur = self.conn.cursor()
        cur.execute(
            """UPDATE jobs SET
                status = ?,
                tracker_reason = ?,
                tracker_notes = COALESCE(?, tracker_notes),
                status_updated_date = ?
               WHERE job_id = ?""",
            (norm_status, reason or None, notes, now, job_id),
        )
        self.conn.commit()
        row = cur.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def get_jobs_by_status(self) -> dict[str, list[dict]]:
        """Return jobs grouped by application status for the kanban board.

        Includes every status the kanban renders (active + closed + passive).
        Backward-compatibly maps the legacy "offered" status into "offer".
        """
        from src.tracker_taxonomy import (
            ACTIVE_STATUSES, CLOSED_USER_STATUSES, CLOSED_COMPANY_STATUSES,
            PASSIVE_STATUSES,
        )

        cur = self.conn.cursor()
        seven_days_ago = (
            datetime.now(timezone.utc) - timedelta(days=7)
        ).strftime("%Y-%m-%d")
        today = self._today()

        kanban_statuses = (
            list(ACTIVE_STATUSES)
            + list(CLOSED_USER_STATUSES)
            + list(CLOSED_COMPANY_STATUSES)
            + list(PASSIVE_STATUSES)
        )
        result: dict[str, list[dict]] = {s: [] for s in kanban_statuses}

        # Pull every row whose status matches any kanban column. Treat the
        # legacy "offered" string as "offer" so old data still surfaces.
        rows = cur.execute(
            """SELECT job_id, title, company, score, location, url,
                      first_seen_date, last_seen_date, salary_min, salary_max,
                      status, tracker_reason, tracker_notes, status_updated_date,
                      deadline_date
               FROM jobs
               WHERE status IS NOT NULL
                 AND status NOT IN ('new', 'expired', 'skipped')
               ORDER BY COALESCE(score, 0) DESC"""
        ).fetchall()

        for r in rows:
            d = dict(r)
            s = (d.get("status") or "").strip().lower()
            if s == "offered":
                s = "offer"
            if s not in result:
                continue
            stale = d.get("last_seen_date") and d["last_seen_date"] < seven_days_ago
            dl_passed = d.get("deadline_date") and d["deadline_date"] < today
            d["may_be_expired"] = bool(stale or dl_passed)
            result[s].append(d)
        return result

    def get_pipeline_analytics(self) -> dict:
        """Return funnel counts, reason breakdowns, and time-in-stage stats.

        Used by /analytics/pipeline. All counts include only rows that
        have ever been touched by the user (status not in system bucket).
        """
        from src.tracker_taxonomy import (
            ACTIVE_STATUSES, CLOSED_USER_STATUSES, CLOSED_COMPANY_STATUSES,
            STATUS_REASONS,
        )
        cur = self.conn.cursor()

        def _norm(s):
            return "offer" if (s or "").lower() == "offered" else (s or "").lower()

        # Funnel — count jobs currently in each active stage. We treat
        # "offer" and "accepted" as the right edge.
        funnel = {s: 0 for s in ACTIVE_STATUSES}
        rows = cur.execute(
            "SELECT status, COUNT(*) n FROM jobs "
            "WHERE status IS NOT NULL "
            "GROUP BY status"
        ).fetchall()
        for r in rows:
            s = _norm(r["status"])
            if s in funnel:
                funnel[s] = r["n"]

        # Reason breakdowns
        def _reasons(status_key):
            vocab = STATUS_REASONS.get(status_key, {})
            counts = {k: 0 for k in vocab}
            res = cur.execute(
                "SELECT tracker_reason, COUNT(*) n FROM jobs "
                "WHERE status = ? AND tracker_reason IS NOT NULL "
                "GROUP BY tracker_reason ORDER BY n DESC",
                (status_key,),
            ).fetchall()
            other = 0
            for r in res:
                k = r["tracker_reason"]
                if k in counts:
                    counts[k] = r["n"]
                else:
                    other += r["n"]
            if other:
                counts["other"] = counts.get("other", 0) + other
            # Drop zeros for chart cleanliness
            return [{"code": k, "label": vocab.get(k, k.replace("_", " ").title()), "count": v}
                    for k, v in counts.items() if v > 0]

        withdraw_reasons = _reasons("withdrew")
        rejection_reasons = _reasons("rejected")

        # Time-in-stage — for jobs currently in active states, days since
        # status_updated_date (or first_seen_date as a fallback).
        stale_threshold_days = 30
        time_rows = cur.execute(
            """SELECT job_id, title, company, status, status_updated_date, first_seen_date,
                      CAST(julianday('now') - julianday(
                          COALESCE(status_updated_date, first_seen_date)
                      ) AS INTEGER) AS days_in_stage
               FROM jobs
               WHERE status IN ('screening','interviewing','offer')
               ORDER BY days_in_stage DESC"""
        ).fetchall()
        stuck = [
            {"job_id": r["job_id"], "title": r["title"], "company": r["company"],
             "status": _norm(r["status"]), "days": r["days_in_stage"]}
            for r in time_rows
            if r["days_in_stage"] is not None and r["days_in_stage"] >= stale_threshold_days
        ]

        # Avg days per active stage
        avg_rows = cur.execute(
            """SELECT status,
                      AVG(julianday('now') - julianday(
                          COALESCE(status_updated_date, first_seen_date)
                      )) AS avg_days,
                      COUNT(*) AS n
               FROM jobs
               WHERE status IN ('saved','applied','screening','interviewing','offer')
               GROUP BY status"""
        ).fetchall()
        avg_days = {_norm(r["status"]): {"avg_days": round(r["avg_days"] or 0, 1), "n": r["n"]}
                    for r in avg_rows}

        return {
            "funnel": funnel,
            "withdraw_reasons": withdraw_reasons,
            "rejection_reasons": rejection_reasons,
            "stuck_jobs": stuck,
            "stuck_threshold_days": stale_threshold_days,
            "avg_days_in_stage": avg_days,
        }

    def get_recent_status_changes(self, days: int = 7) -> list[dict]:
        """Return jobs whose status changed in the last N days, for the
        weekly digest's tracker section."""
        cur = self.conn.cursor()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = cur.execute(
            """SELECT job_id, title, company, status, tracker_reason,
                      tracker_notes, status_updated_date, score
               FROM jobs
               WHERE status_updated_date IS NOT NULL
                 AND substr(status_updated_date, 1, 10) >= ?
               ORDER BY status_updated_date DESC""",
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_dashboard_stats(self, min_score: int = 60) -> dict:
        """Return comprehensive stats for the web dashboard.

        Only includes jobs scoring >= min_score so visualizations
        focus on relevant matches.
        """
        cur = self.conn.cursor()
        today = self._today()
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        f = "score >= ? AND duplicate_of IS NULL AND COALESCE(status, 'new') != 'expired'"  # reusable filter fragment

        total = cur.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {f}", (min_score,)
        ).fetchone()[0]
        new_today = cur.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {f} AND first_seen_date = ?",
            (min_score, today),
        ).fetchone()[0]
        new_week = cur.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {f} AND first_seen_date >= ?",
            (min_score, week_ago),
        ).fetchone()[0]
        avg_row = cur.execute(
            f"SELECT AVG(score) FROM jobs WHERE {f}", (min_score,)
        ).fetchone()
        avg_score = round(avg_row[0], 1) if avg_row[0] else 0
        with_salary = cur.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {f} AND salary_min IS NOT NULL",
            (min_score,),
        ).fetchone()[0]
        top_row = cur.execute(
            f"SELECT MAX(score) FROM jobs WHERE {f}", (min_score,)
        ).fetchone()
        top_score = top_row[0] if top_row[0] else 0

        # Score distribution
        score_dist = {"60-74": 0, "75-89": 0, "90-100": 0}
        for row in cur.execute(
            f"""SELECT
                 SUM(CASE WHEN score BETWEEN 60 AND 74 THEN 1 ELSE 0 END) as t1,
                 SUM(CASE WHEN score BETWEEN 75 AND 89 THEN 1 ELSE 0 END) as t2,
                 SUM(CASE WHEN score >= 90 THEN 1 ELSE 0 END) as t3
               FROM jobs WHERE {f}""",
            (min_score,),
        ):
            score_dist["60-74"] = row["t1"] or 0
            score_dist["75-89"] = row["t2"] or 0
            score_dist["90-100"] = row["t3"] or 0

        # By source
        by_source = {}
        for row in cur.execute(
            f"SELECT source, COUNT(*) as cnt FROM jobs WHERE {f} GROUP BY source",
            (min_score,),
        ):
            by_source[row["source"]] = row["cnt"]

        # Daily counts (last 14 days)
        two_weeks = (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d")
        daily_counts = {}
        for row in cur.execute(
            f"""SELECT first_seen_date, COUNT(*) as cnt
               FROM jobs WHERE {f} AND first_seen_date >= ?
               GROUP BY first_seen_date ORDER BY first_seen_date""",
            (min_score, two_weeks),
        ):
            daily_counts[row["first_seen_date"]] = row["cnt"]

        # Top companies (by count of qualifying jobs)
        top_companies = []
        for row in cur.execute(
            f"""SELECT company, COUNT(*) as cnt, ROUND(AVG(score),1) as avg_score
               FROM jobs WHERE {f}
               GROUP BY company ORDER BY cnt DESC LIMIT 10""",
            (min_score,),
        ):
            top_companies.append({
                "company": row["company"],
                "count": row["cnt"],
                "avg_score": row["avg_score"],
            })

        # Posted this week (based on posted_date, not first_seen_date)
        posted_week = cur.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {f} AND posted_date >= ?",
            (min_score, week_ago),
        ).fetchone()[0]

        # Status counts (across all qualifying jobs)
        status_counts = {}
        for row in cur.execute(
            f"SELECT COALESCE(status, 'new') as s, COUNT(*) as cnt FROM jobs WHERE {f} GROUP BY s",
            (min_score,),
        ):
            status_counts[row["s"]] = row["cnt"]

        # Dedup stats
        dupes_merged = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE duplicate_of IS NOT NULL"
        ).fetchone()[0]
        multi_source = cur.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {f} AND found_on_sources LIKE '%,%'",
            (min_score,),
        ).fetchone()[0]

        # Expired count
        expired_count = cur.execute(
            "SELECT COUNT(*) FROM jobs WHERE status = 'expired' AND score >= ?",
            (min_score,),
        ).fetchone()[0]

        return {
            "total_jobs": total,
            "new_today": new_today,
            "new_week": new_week,
            "posted_week": posted_week,
            "average_score": avg_score,
            "with_salary": with_salary,
            "top_score": top_score,
            "score_distribution": score_dist,
            "by_source": by_source,
            "daily_counts": daily_counts,
            "top_companies": top_companies,
            "status_counts": status_counts,
            "expired_count": expired_count,
            "dupes_merged": dupes_merged,
            "multi_source": multi_source,
        }

    def get_jobs_filtered(self, filters: dict) -> tuple[list[dict], int]:
        """
        Return filtered, paginated jobs for the dashboard.

        filters: min_score, source, search, status, salary_min, salary_max,
                 date_from, date_to, sort_by, sort_dir, page, per_page
        Returns (jobs_list, total_count).
        """
        cur = self.conn.cursor()
        where = ["1=1", "duplicate_of IS NULL"]
        params = []

        # Filter out expired jobs by default unless show_expired is set
        if not filters.get("show_expired"):
            where.append("COALESCE(status, 'new') != 'expired'")

        if filters.get("min_score"):
            where.append("score >= ?")
            params.append(int(filters["min_score"]))
        if filters.get("source"):
            where.append("source = ?")
            params.append(filters["source"])
        if filters.get("status"):
            s = filters["status"]
            if s == "new":
                where.append("status IS NULL")
            elif s == "active":
                # Active pipeline = saved/applied/screening/interviewing/offer/accepted/new
                # (closed states + expired/skipped are hidden)
                where.append(
                    "(status IS NULL OR status IN ('saved','applied','screening',"
                    "'interviewing','offer','offered','accepted'))"
                )
            elif s == "closed":
                where.append(
                    "status IN ('withdrew','rejected','monitoring',"
                    "'not_interested','skipped','expired')"
                )
            elif s == "offer":
                # accept legacy 'offered' too
                where.append("status IN ('offer','offered')")
            else:
                where.append("status = ?")
                params.append(s)
        if filters.get("search"):
            where.append("(title LIKE ? OR company LIKE ? OR description LIKE ?)")
            term = f"%{filters['search']}%"
            params.extend([term, term, term])
        if filters.get("salary_min"):
            where.append("salary_max >= ?")
            params.append(int(filters["salary_min"]))
        if filters.get("salary_max"):
            where.append("salary_min <= ?")
            params.append(int(filters["salary_max"]))
        if filters.get("date_from"):
            where.append("first_seen_date >= ?")
            params.append(filters["date_from"])
        if filters.get("date_to"):
            where.append("first_seen_date <= ?")
            params.append(filters["date_to"])
        if filters.get("location"):
            where.append("location LIKE ?")
            params.append(f"%{filters['location']}%")
        if filters.get("new_today"):
            where.append("first_seen_date = ?")
            params.append(self._today())
        if filters.get("closing_soon"):
            week_ahead = (datetime.now(timezone.utc) + timedelta(days=7)).strftime("%Y-%m-%d")
            where.append("deadline_date IS NOT NULL AND deadline_date <= ? AND deadline_date >= ?")
            params.extend([week_ahead, self._today()])
        if filters.get("fresh_postings"):
            # "Fresh" means the role was POSTED within the last 3 days.
            # Use posted_date when it parses cleanly; only fall back to
            # first_seen_date when posted_date is null. (Previously this used
            # OR, so a job posted 20 days ago would show as fresh whenever we
            # had just added the company — see the Moloco bug.)
            three_days_ago = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
            where.append(
                "((posted_date IS NOT NULL AND substr(posted_date,1,10) >= ?) "
                "OR (posted_date IS NULL AND first_seen_date >= ?))"
            )
            params.extend([three_days_ago, three_days_ago])

        if filters.get("min_gap_fit"):
            where.append("gap_fit_score >= ?")
            params.append(int(filters["min_gap_fit"]))

        # Category filter — caller passes a set/list of company names (lowercased)
        # resolved from companies.yaml. We match jobs whose lowercased company is
        # in that set. If the set is empty, return zero results (so the user
        # sees they have no jobs in that category yet rather than all jobs).
        category_companies = filters.get("category_companies")
        if category_companies is not None:
            companies = list(category_companies)
            if not companies:
                where.append("0 = 1")
            else:
                placeholders = ",".join("?" for _ in companies)
                where.append(f"LOWER(company) IN ({placeholders})")
                params.extend(companies)

        where_clause = " AND ".join(where)

        # Count total
        total = cur.execute(
            f"SELECT COUNT(*) FROM jobs WHERE {where_clause}", params
        ).fetchone()[0]

        # Sort

        valid_sorts = {"score", "title", "company", "first_seen_date", "salary_max",
                        "source", "posted_date", "gap_fit_score", "combined_score"}
        sort_by = filters.get("sort_by", "score")
        if sort_by not in valid_sorts:
            sort_by = "score"
        sort_dir = "ASC" if filters.get("sort_dir") == "asc" else "DESC"

        # Paginate
        page = max(1, int(filters.get("page", 1)))
        per_page = min(100, int(filters.get("per_page", 50)))
        offset = (page - 1) * per_page

        # Handle combined_score sort (computed column)
        if sort_by == "combined_score":
            order_clause = f"(COALESCE(score, 0) * 0.6 + COALESCE(gap_fit_score, 0) * 0.4) {sort_dir}"
        else:
            order_clause = f"{sort_by} {sort_dir}"

        rows = cur.execute(
            f"""SELECT job_id, title, company, location, url, source, score,
                       posted_date, first_seen_date, salary_min, salary_max,
                       COALESCE(status, 'new') as status,
                       deadline_date, deadline_raw,
                       -- Dynamic urgency: recomputed from deadline_date every query
                       CASE
                           WHEN deadline_date IS NOT NULL THEN
                               CASE
                                   WHEN julianday(deadline_date) - julianday('now') < 0 THEN 'expired'
                                   WHEN julianday(deadline_date) - julianday('now') <= 2 THEN 'critical'
                                   WHEN julianday(deadline_date) - julianday('now') <= 7 THEN 'urgent'
                                   WHEN julianday(deadline_date) - julianday('now') <= 14 THEN 'upcoming'
                                   ELSE 'open'
                               END
                           ELSE 'open'
                       END as urgency,
                       -- Dynamic staleness: recomputed from posting/first-seen age
                       CASE
                           WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 3 THEN 'fresh'
                           WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 7 THEN 'recent'
                           WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 14 THEN 'aging'
                           WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 30 THEN 'stale'
                           ELSE 'old'
                       END as staleness,
                       alt_urls, found_on_sources,
                       gap_fit_score, gap_fit_data,
                       scope_type, scope_confidence,
                       expired_reason, last_validated_date, validation_status,
                       tracker_reason, tracker_notes, status_updated_date
                FROM jobs WHERE {where_clause}
                ORDER BY {order_clause}
                LIMIT ? OFFSET ?""",
            params + [per_page, offset],
        ).fetchall()

        return [dict(r) for r in rows], total

    def get_job_detail(self, job_id: str) -> dict | None:
        """Return full job detail including company intel."""
        cur = self.conn.cursor()
        row = cur.execute(
            """SELECT *,
                      -- Dynamic urgency
                      CASE
                          WHEN deadline_date IS NOT NULL THEN
                              CASE
                                  WHEN julianday(deadline_date) - julianday('now') < 0 THEN 'expired'
                                  WHEN julianday(deadline_date) - julianday('now') <= 2 THEN 'critical'
                                  WHEN julianday(deadline_date) - julianday('now') <= 7 THEN 'urgent'
                                  WHEN julianday(deadline_date) - julianday('now') <= 14 THEN 'upcoming'
                                  ELSE 'open'
                              END
                          ELSE 'open'
                      END as urgency,
                      -- Dynamic staleness
                      CASE
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 3 THEN 'fresh'
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 7 THEN 'recent'
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 14 THEN 'aging'
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 30 THEN 'stale'
                          ELSE 'old'
                      END as staleness
               FROM jobs WHERE job_id = ?""",
            (job_id,)
        ).fetchone()
        if not row:
            return None
        job = dict(row)
        job["status"] = job.get("status") or "new"

        # Attach company intel if available
        intel = self.get_company_intel(job["company"])
        job["company_intel"] = intel
        return job

    def save_discovered_company(self, company_name: str, slug: str | None,
                                platform: str | None, source_job_title: str,
                                discovery_source: str = "", slug_detection_method: str = "",
                                relevant_job_count: int = 0):
        """Save a discovered company to the database."""
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO discovered_companies
               (company_name, slug, platform, discovered_date, source_job_title,
                discovery_source, slug_detection_method, relevant_job_count, last_checked_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(company_name) DO UPDATE SET
                 slug = COALESCE(excluded.slug, discovered_companies.slug),
                 platform = COALESCE(excluded.platform, discovered_companies.platform),
                 discovered_date = excluded.discovered_date,
                 discovery_source = CASE WHEN excluded.discovery_source != '' THEN excluded.discovery_source ELSE discovered_companies.discovery_source END,
                 slug_detection_method = CASE WHEN excluded.slug_detection_method != '' THEN excluded.slug_detection_method ELSE discovered_companies.slug_detection_method END,
                 relevant_job_count = MAX(excluded.relevant_job_count, discovered_companies.relevant_job_count),
                 last_checked_date = excluded.last_checked_date""",
            (company_name, slug, platform, self._today(), source_job_title,
             discovery_source, slug_detection_method, relevant_job_count, self._today()),
        )
        self.conn.commit()

    def get_discovered_candidates(self, min_score: int = 50) -> list[dict]:
        """Return discovered companies with boards that qualify for auto-add.

        Multi-criteria: a company qualifies if it has a valid board AND any of:
          - Has a job with score >= min_score (legacy rule)
          - Has 5+ total jobs in the database
          - Was mentioned in 3+ other companies' job descriptions
          - Is a notable/well-known company (checked by caller)
          - Was found via VC portfolio mining
        """
        cur = self.conn.cursor()
        # Get all discovered companies with boards, not yet added
        rows = cur.execute(
            """SELECT dc.company_name, dc.slug, dc.platform,
                      dc.discovery_source, dc.relevant_job_count,
                      COALESCE(j_agg.job_count, 0) as total_jobs,
                      COALESCE(j_agg.top_score, 0) as best_score,
                      COALESCE(j_agg.mention_count, 0) as description_mentions
               FROM discovered_companies dc
               LEFT JOIN (
                   SELECT company,
                          COUNT(*) as job_count,
                          MAX(score) as top_score,
                          0 as mention_count
                   FROM jobs
                   WHERE company IS NOT NULL
                   GROUP BY company
               ) j_agg ON dc.company_name = j_agg.company
               WHERE dc.platform IS NOT NULL
                 AND dc.added_to_config = 0"""
        ).fetchall()
        return [dict(row) for row in rows]

    def mark_discovered_added(self, company_name: str):
        """Mark a discovered company as added to config."""
        cur = self.conn.cursor()
        cur.execute(
            """UPDATE discovered_companies SET added_to_config = 1, auto_added_date = ?
               WHERE company_name = ?""",
            (self._today(), company_name),
        )
        self.conn.commit()

    # ── Slug cache ──

    def check_slug_cache(self, company_name: str, slug: str, platform: str) -> str | None:
        """Check if a slug probe result is cached. Returns result ('valid'/'invalid') or None."""
        cur = self.conn.cursor()
        row = cur.execute(
            """SELECT result, checked_date FROM slug_cache
               WHERE company_name = ? AND slug_tried = ? AND platform = ?""",
            (company_name, slug, platform),
        ).fetchone()
        if not row:
            return None
        # 30-day TTL
        from datetime import datetime, timezone
        checked = datetime.strptime(row["checked_date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - checked).days
        if age_days > 30:
            return None
        return row["result"]

    def save_slug_cache(self, company_name: str, slug: str, platform: str, result: str):
        """Cache a slug probe result ('valid' or 'invalid')."""
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO slug_cache (company_name, slug_tried, platform, result, checked_date)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(company_name, slug_tried, platform) DO UPDATE SET
                 result = excluded.result, checked_date = excluded.checked_date""",
            (company_name, slug, platform, result, self._today()),
        )
        self.conn.commit()

    def get_cached_valid_slugs(self) -> list[dict]:
        """Return all valid cached slugs."""
        cur = self.conn.cursor()
        rows = cur.execute(
            "SELECT company_name, slug_tried, platform FROM slug_cache WHERE result = 'valid'"
        ).fetchall()
        return [dict(r) for r in rows]

    def get_discovery_stats(self) -> dict:
        """Get discovery statistics for dashboard/reports."""
        cur = self.conn.cursor()
        total = cur.execute("SELECT COUNT(*) FROM discovered_companies").fetchone()[0]
        with_board = cur.execute(
            "SELECT COUNT(*) FROM discovered_companies WHERE platform IS NOT NULL"
        ).fetchone()[0]
        auto_added = cur.execute(
            "SELECT COUNT(*) FROM discovered_companies WHERE added_to_config = 1"
        ).fetchone()[0]
        by_source = {}
        for row in cur.execute(
            """SELECT discovery_source, COUNT(*) as cnt FROM discovered_companies
               WHERE discovery_source != '' GROUP BY discovery_source"""
        ).fetchall():
            by_source[row["discovery_source"]] = row["cnt"]
        by_platform = {}
        for row in cur.execute(
            """SELECT platform, COUNT(*) as cnt FROM discovered_companies
               WHERE platform IS NOT NULL GROUP BY platform"""
        ).fetchall():
            by_platform[row["platform"]] = row["cnt"]
        recent = []
        for row in cur.execute(
            """SELECT company_name, slug, platform, discovered_date, discovery_source,
                      slug_detection_method, relevant_job_count, added_to_config, status
               FROM discovered_companies
               ORDER BY discovered_date DESC LIMIT 20"""
        ).fetchall():
            recent.append(dict(row))
        return {
            "total": total,
            "with_board": with_board,
            "auto_added": auto_added,
            "by_source": by_source,
            "by_platform": by_platform,
            "recent": recent,
        }

    def record_discovery_run(self, strategy, companies_scanned, new_found,
                             boards, roles, auto_added, serp_calls, run_time):
        """Record metrics for a single discovery strategy run."""
        cur = self.conn.cursor()
        cur.execute("""
            INSERT INTO discovery_effectiveness
                (strategy, run_date, companies_scanned, new_companies_found,
                 boards_detected, relevant_roles_found, auto_added_count,
                 serp_calls_used, run_time_seconds)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (strategy, self._today(), companies_scanned, new_found,
              boards, roles, auto_added, serp_calls, run_time))
        self.conn.commit()

    def get_discovery_effectiveness(self, days=30):
        """Return aggregated discovery effectiveness stats per strategy for the last N days."""
        cur = self.conn.cursor()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = cur.execute("""
            SELECT strategy,
                   COUNT(*) as runs,
                   SUM(companies_scanned) as total_scanned,
                   SUM(new_companies_found) as total_found,
                   SUM(boards_detected) as total_boards,
                   SUM(relevant_roles_found) as total_roles,
                   SUM(auto_added_count) as total_added,
                   SUM(serp_calls_used) as total_serp,
                   AVG(run_time_seconds) as avg_time
            FROM discovery_effectiveness
            WHERE run_date >= ?
            GROUP BY strategy
            ORDER BY total_found DESC
        """, (cutoff,)).fetchall()
        return [dict(r) for r in rows]

    def slim_record(self, job_id: str):
        """Strip a job record down to minimal fields (title, company, score, source, dates)."""
        cur = self.conn.cursor()
        cur.execute(
            """UPDATE jobs SET
               description = NULL, url = NULL, location = NULL,
               salary_min = NULL, salary_max = NULL,
               deadline_date = NULL, deadline_raw = NULL,
               urgency = NULL, staleness = NULL,
               posted_date = NULL, alt_urls = NULL, found_on_sources = NULL
               WHERE job_id = ?""",
            (job_id,),
        )

    def expire_jobs(self) -> int:
        """Mark jobs as expired based on deadline, age, and staleness rules.

        Returns count of newly expired jobs.
        """
        cur = self.conn.cursor()
        today = self._today()
        sixty_days_ago = (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%d")
        seven_days_ago = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

        # Don't auto-expire jobs the user is actively tracking
        protected = "('saved', 'applied', 'interviewing', 'offered')"

        # Rule 1: deadline_date is in the past
        cur.execute(
            f"""UPDATE jobs SET status = 'expired'
               WHERE deadline_date IS NOT NULL AND deadline_date < ?
               AND COALESCE(status, 'new') NOT IN {protected}
               AND COALESCE(status, 'new') != 'expired'""",
            (today,),
        )
        r1 = cur.rowcount

        # Rule 2: posted > 60 days ago AND not seen in last 7 days
        cur.execute(
            f"""UPDATE jobs SET status = 'expired'
               WHERE posted_date IS NOT NULL AND posted_date < ?
               AND last_seen_date < ?
               AND COALESCE(status, 'new') NOT IN {protected}
               AND COALESCE(status, 'new') != 'expired'""",
            (sixty_days_ago, seven_days_ago),
        )
        r2 = cur.rowcount

        total = r1 + r2
        self.conn.commit()
        if total:
            logger.info(f"Expired {total} jobs (deadline: {r1}, stale: {r2})")
        return total

    def mark_missing_from_source(self, source: str, current_job_ids: set[str]):
        """Track jobs that have disappeared from a source (3-day grace period).

        For Greenhouse/Ashby/Lever: if a previously-seen job is no longer
        returned by the API and hasn't been seen for 3+ days, mark as expired.
        """
        cur = self.conn.cursor()
        three_days_ago = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
        protected = "('saved', 'applied', 'interviewing', 'offered')"

        if not current_job_ids:
            return 0

        # Find jobs from this source that we haven't seen in 3+ days
        # and that aren't in the current fetch
        placeholders = ",".join("?" * len(current_job_ids))
        cur.execute(
            f"""UPDATE jobs SET status = 'expired'
               WHERE source = ? AND last_seen_date < ?
               AND job_id NOT IN ({placeholders})
               AND COALESCE(status, 'new') NOT IN {protected}
               AND COALESCE(status, 'new') != 'expired'
               AND score >= ?""",
            (source, three_days_ago, *current_job_ids, self.SLIM_THRESHOLD),
        )
        count = cur.rowcount
        self.conn.commit()
        if count:
            logger.info(f"Marked {count} {source} jobs as expired (disappeared from API)")
        return count

    def optimize_database(self) -> dict:
        """Slim down low-score records and reclaim disk space.

        Returns dict with optimization stats.
        """
        cur = self.conn.cursor()

        # Get DB size before
        db_size_before = os.path.getsize(str(self.db_path))

        # Find low-score jobs that still have full data
        rows = cur.execute(
            """SELECT job_id FROM jobs
               WHERE score < ? AND description IS NOT NULL""",
            (self.SLIM_THRESHOLD,),
        ).fetchall()

        optimized = 0
        for row in rows:
            self.slim_record(row["job_id"])
            optimized += 1

        self.conn.commit()

        # Tiered cleanup
        today_dt = datetime.now(timezone.utc)

        # Minimal records (score < 60): delete after 30 days
        cutoff_30 = (today_dt - timedelta(days=30)).strftime("%Y-%m-%d")
        cur.execute(
            "DELETE FROM jobs WHERE score < ? AND last_seen_date < ?",
            (self.SLIM_THRESHOLD, cutoff_30),
        )
        deleted_minimal = cur.rowcount

        # Expired full records: slim after 90 days
        cutoff_90 = (today_dt - timedelta(days=90)).strftime("%Y-%m-%d")
        rows_exp = cur.execute(
            """SELECT job_id FROM jobs
               WHERE status = 'expired' AND last_seen_date < ?
               AND description IS NOT NULL""",
            (cutoff_90,),
        ).fetchall()
        for row in rows_exp:
            self.slim_record(row["job_id"])
        slimmed_expired = len(rows_exp)

        # Expired minimal records: delete after 120 days
        cutoff_120 = (today_dt - timedelta(days=120)).strftime("%Y-%m-%d")
        cur.execute(
            "DELETE FROM jobs WHERE status = 'expired' AND last_seen_date < ?",
            (cutoff_120,),
        )
        deleted_expired = cur.rowcount

        self.conn.commit()

        # VACUUM to reclaim space
        self.conn.execute("VACUUM")

        db_size_after = os.path.getsize(str(self.db_path))
        freed_mb = (db_size_before - db_size_after) / (1024 * 1024)

        stats = {
            "records_optimized": optimized,
            "slimmed_expired": slimmed_expired,
            "deleted_minimal": deleted_minimal,
            "deleted_expired": deleted_expired,
            "db_size_before_mb": round(db_size_before / (1024 * 1024), 1),
            "db_size_after_mb": round(db_size_after / (1024 * 1024), 1),
            "freed_mb": round(freed_mb, 1),
        }
        logger.info(
            f"DB optimized: {optimized} slimmed, {deleted_minimal + deleted_expired} deleted, "
            f"{freed_mb:.1f} MB freed ({stats['db_size_before_mb']}MB -> {stats['db_size_after_mb']}MB)"
        )
        return stats

    def cleanup_old(self, days: int = 90):
        """Delete jobs older than N days to keep the DB small.

        Uses tiered cleanup:
        - Minimal records (score < 60): delete after 30 days
        - Expired full records: keep 90 days, slim, delete after 120 days
        - Active full records: keep indefinitely
        """
        cur = self.conn.cursor()
        today_dt = datetime.now(timezone.utc)

        # Minimal records: delete after 30 days
        cutoff_30 = (today_dt - timedelta(days=30)).strftime("%Y-%m-%d")
        cur.execute(
            "DELETE FROM jobs WHERE score < ? AND last_seen_date < ?",
            (self.SLIM_THRESHOLD, cutoff_30),
        )
        deleted_minimal = cur.rowcount

        # Expired records: delete after 120 days
        cutoff_120 = (today_dt - timedelta(days=120)).strftime("%Y-%m-%d")
        cur.execute(
            "DELETE FROM jobs WHERE status = 'expired' AND last_seen_date < ?",
            (cutoff_120,),
        )
        deleted_expired = cur.rowcount

        self.conn.commit()
        total = deleted_minimal + deleted_expired
        if total:
            logger.info(f"Cleanup: deleted {deleted_minimal} minimal + {deleted_expired} expired records")

    def get_deadline_alerts(self, days_ahead: int = 7) -> list[dict]:
        """Return tracked jobs with deadlines in the next N days."""
        cur = self.conn.cursor()
        today = self._today()
        cutoff = (datetime.now(timezone.utc) + timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        rows = cur.execute(
            """SELECT job_id, title, company, location, url, score,
                      deadline_date, deadline_raw,
                      CASE
                          WHEN julianday(deadline_date) - julianday('now') < 0 THEN 'expired'
                          WHEN julianday(deadline_date) - julianday('now') <= 2 THEN 'critical'
                          WHEN julianday(deadline_date) - julianday('now') <= 7 THEN 'urgent'
                          WHEN julianday(deadline_date) - julianday('now') <= 14 THEN 'upcoming'
                          ELSE 'open'
                      END as urgency,
                      CASE
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 3 THEN 'fresh'
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 7 THEN 'recent'
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 14 THEN 'aging'
                          WHEN julianday('now') - julianday(COALESCE(posted_date, first_seen_date)) <= 30 THEN 'stale'
                          ELSE 'old'
                      END as staleness,
                      COALESCE(status, 'new') as status
               FROM jobs
               WHERE deadline_date IS NOT NULL
                 AND deadline_date >= ?
                 AND deadline_date <= ?
                 AND COALESCE(status, 'new') IN ('new', 'saved')
               ORDER BY deadline_date ASC""",
            (today, cutoff),
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Search Monitor ──

    def get_search_monitor_status(self) -> list[dict]:
        """Get all search-monitored companies with last searched dates."""
        cur = self.conn.cursor()
        rows = cur.execute(
            """SELECT company_name, query_text, last_searched, results_found, batch_group
               FROM search_monitor ORDER BY batch_group, company_name"""
        ).fetchall()
        return [dict(r) for r in rows]

    def upsert_search_monitor(self, company: str, query: str, batch_group: int):
        """Insert or update a search monitor entry."""
        cur = self.conn.cursor()
        cur.execute(
            """INSERT INTO search_monitor (company_name, query_text, batch_group)
               VALUES (?, ?, ?)
               ON CONFLICT(company_name) DO UPDATE SET
                 query_text = excluded.query_text,
                 batch_group = excluded.batch_group""",
            (company, query, batch_group),
        )
        self.conn.commit()

    def update_search_monitor(self, company: str, results: int):
        """Record that a company was searched today."""
        cur = self.conn.cursor()
        cur.execute(
            """UPDATE search_monitor
               SET last_searched = ?, results_found = ?
               WHERE company_name = ?""",
            (self._today(), results, company),
        )
        self.conn.commit()

    # ── Semantic Score Cache ──

    def get_cached_semantic_scores(self, job_ids: list[str]) -> dict[str, tuple[float, str]]:
        """Return cached semantic scores and description hashes for given job_ids.

        Returns dict mapping job_id -> (semantic_score, description_hash).
        Only returns entries that have a cached score.
        """
        if not job_ids:
            return {}
        cur = self.conn.cursor()
        result = {}
        # Process in batches to avoid SQLite variable limit
        for i in range(0, len(job_ids), 500):
            batch = job_ids[i:i+500]
            placeholders = ",".join("?" * len(batch))
            rows = cur.execute(
                f"""SELECT job_id, semantic_score, description_hash
                    FROM jobs WHERE job_id IN ({placeholders})
                    AND semantic_score IS NOT NULL""",
                batch,
            ).fetchall()
            for row in rows:
                result[row["job_id"]] = (row["semantic_score"], row["description_hash"])
        return result

    def save_semantic_scores(self, scores: dict[str, tuple[float, str]]):
        """Save semantic scores and description hashes.

        scores: dict mapping job_id -> (semantic_score, description_hash)
        """
        if not scores:
            return
        cur = self.conn.cursor()
        today = self._today()
        data = [(score, desc_hash, today, job_id)
                for job_id, (score, desc_hash) in scores.items()]
        cur.executemany(
            """UPDATE jobs SET semantic_score = ?, description_hash = ?,
               semantic_scored_date = ? WHERE job_id = ?""",
            data,
        )
        self.conn.commit()

    # ── Source Health Monitoring ──

    def record_source_health(self, source: str, job_count: int,
                             failure_count: int, fetch_time_s: float):
        """Record health metrics for a source fetch."""
        cur = self.conn.cursor()
        today = self._today()

        # Calculate 7-day average for this source
        avg_row = cur.execute(
            """SELECT AVG(job_count) FROM source_health
               WHERE source = ? AND date >= date(?, '-7 days')""",
            (source, today),
        ).fetchone()
        avg_7d = avg_row[0] if avg_row[0] else job_count

        # Detect anomaly: count dropped by 50%+ from 7-day average
        anomaly = 0
        if avg_7d and avg_7d > 5:
            if job_count < avg_7d * 0.5:
                anomaly = 1  # low count
            elif failure_count > 0 and failure_count >= job_count * 0.5:
                anomaly = 2  # high failure rate

        cur.execute(
            """INSERT INTO source_health
               (source, date, job_count, failure_count, fetch_time_s, avg_7d, anomaly)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(source, date) DO UPDATE SET
                 job_count = excluded.job_count,
                 failure_count = excluded.failure_count,
                 fetch_time_s = excluded.fetch_time_s,
                 avg_7d = excluded.avg_7d,
                 anomaly = excluded.anomaly""",
            (source, today, job_count, failure_count, fetch_time_s, round(avg_7d, 1), anomaly),
        )
        self.conn.commit()
        return anomaly

    def get_source_health(self, days: int = 30) -> list[dict]:
        """Return source health history for the last N days."""
        cur = self.conn.cursor()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = cur.execute(
            """SELECT source, date, job_count, failure_count, fetch_time_s,
                      avg_7d, anomaly
               FROM source_health WHERE date >= ?
               ORDER BY date DESC, source""",
            (cutoff,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_source_health_summary(self) -> list[dict]:
        """Return latest health summary per source."""
        cur = self.conn.cursor()
        rows = cur.execute(
            """SELECT sh.source, sh.date, sh.job_count, sh.failure_count,
                      sh.fetch_time_s, sh.avg_7d, sh.anomaly
               FROM source_health sh
               INNER JOIN (
                   SELECT source, MAX(date) as max_date FROM source_health GROUP BY source
               ) latest ON sh.source = latest.source AND sh.date = latest.max_date
               ORDER BY sh.source"""
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Storage Housekeeping ──

    def purge_query_log(self, days: int = 90) -> int:
        """Delete query log entries older than N days."""
        cur = self.conn.cursor()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        cur.execute("DELETE FROM query_log WHERE date < ?", (cutoff,))
        count = cur.rowcount
        self.conn.commit()
        return count

    def purge_source_health(self, days: int = 90) -> int:
        """Delete source health records older than N days."""
        cur = self.conn.cursor()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        cur.execute("DELETE FROM source_health WHERE date < ?", (cutoff,))
        count = cur.rowcount
        self.conn.commit()
        return count
