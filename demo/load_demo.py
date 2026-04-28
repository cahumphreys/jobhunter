"""Seed the JobHunter database with sample jobs so the dashboard has
something to render before you've done your first real fetch.

Usage:
    python -m demo.load_demo          # from project root
    # or
    python demo/load_demo.py

Idempotent — will upsert each demo row by job_id so re-running won't
create duplicates. Gap-fit is recomputed live via `calculate_gap_fit`
against whatever profile is in `config/profile.yaml`, so the scorer
produces real `gap_fit_data` for the dashboard to render.
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.database import Database
from src.gap_fit import calculate_gap_fit

SAMPLE_PATH = Path(__file__).parent / "sample_jobs.json"


def main() -> int:
    samples = json.loads(SAMPLE_PATH.read_text())
    today = date.today().isoformat()

    with Database() as db:
        cur = db.conn.cursor()
        for row in samples:
            # Recompute gap-fit against the currently-configured profile.
            gf = calculate_gap_fit(row["title"], row.get("description", ""), row["company"])
            cur.execute(
                """
                INSERT INTO jobs (
                    job_id, title, company, location, url, source, description,
                    score, gap_fit_score, gap_fit_data,
                    salary_min, salary_max,
                    posted_date, first_seen_date, last_seen_date,
                    scope_type, scope_confidence, status,
                    tracker_reason, tracker_notes, status_updated_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    title           = excluded.title,
                    company         = excluded.company,
                    location        = excluded.location,
                    url             = excluded.url,
                    source          = excluded.source,
                    description     = excluded.description,
                    score           = excluded.score,
                    gap_fit_score   = excluded.gap_fit_score,
                    gap_fit_data    = excluded.gap_fit_data,
                    salary_min      = excluded.salary_min,
                    salary_max      = excluded.salary_max,
                    posted_date     = excluded.posted_date,
                    last_seen_date  = excluded.last_seen_date,
                    scope_type      = excluded.scope_type,
                    scope_confidence= excluded.scope_confidence,
                    status              = excluded.status,
                    tracker_reason      = excluded.tracker_reason,
                    tracker_notes       = excluded.tracker_notes,
                    status_updated_date = excluded.status_updated_date
                """,
                (
                    row["job_id"], row["title"], row["company"],
                    row.get("location", ""), row.get("url", ""), row.get("source", ""),
                    row.get("description", ""),
                    row.get("score", 0), gf["gap_fit_score"],
                    json.dumps(gf),
                    row.get("salary_min"), row.get("salary_max"),
                    row.get("posted_date"), today, today,
                    row.get("scope_type"), row.get("scope_confidence"),
                    row.get("status", "new"),
                    row.get("tracker_reason"),
                    row.get("tracker_notes"),
                    row.get("status_updated_date"),
                ),
            )
        db.conn.commit()
        print(f"Loaded {len(samples)} demo jobs into {db.db_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
