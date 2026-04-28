"""
JobHunter local web dashboard — Flask application.
"""

import json
import logging
import time
from pathlib import Path

import yaml
from flask import Flask, jsonify, render_template, request

from src.blocker import add_blocked, get_blocked, remove_blocked
from src.database import Database
from src.gap_fit import EXPERIENCE_PROFILE

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent.parent
REPORTS_DIR = PROJECT_ROOT / "data" / "reports"
COMPANIES_PATH = PROJECT_ROOT / "config" / "companies.yaml"

# Simple in-memory cache for dashboard stats
_stats_cache: dict = {}
_stats_cache_time: float = 0
STATS_CACHE_TTL = 60  # seconds

PROFILE_PATH = PROJECT_ROOT / "config" / "profile.yaml"

# ── Location tier helper (mirrors matcher logic, used for API decoration) ──

def _load_location_config():
    """Load location tiers from profile.yaml (cached)."""
    if not hasattr(_load_location_config, "_cache"):
        _load_location_config._cache = None
        _load_location_config._mtime = 0
    mtime = PROFILE_PATH.stat().st_mtime if PROFILE_PATH.exists() else 0
    if _load_location_config._cache is None or mtime != _load_location_config._mtime:
        with open(PROFILE_PATH) as f:
            cfg = yaml.safe_load(f)
        _load_location_config._cache = cfg.get("location", {})
        _load_location_config._mtime = mtime
    return _load_location_config._cache


def compute_location_tier(job_location: str) -> str:
    """Compute location tier label for a job location string."""
    loc = (job_location or "").lower().strip()
    if not loc or loc == "unknown":
        return "unknown"

    cfg = _load_location_config()
    tier3 = [t.lower() for t in cfg.get("tier_3_excluded", [])]
    tier1 = [t.lower() for t in cfg.get("tier_1_preferred", [])]
    tier2 = [t.lower() for t in cfg.get("tier_2_would_relocate", [])]

    has_remote = "remote" in loc or "hybrid" in loc
    has_tier3 = any(ex in loc for ex in tier3)

    if has_remote and has_tier3:
        remote_pos = loc.find("remote") if "remote" in loc else loc.find("hybrid")
        tier3_pos = min((loc.find(ex) for ex in tier3 if ex in loc), default=999)
        if remote_pos < tier3_pos:
            return "tier1"
        return "unknown"

    if has_tier3:
        return "tier3"

    primary = cfg.get("primary", "").lower()
    if primary and primary in loc:
        return "tier1"

    for place in tier1:
        if place in loc:
            return "tier1"

    if has_remote:
        return "tier1"

    for place in tier2:
        if place in loc:
            return "tier2"

    us_signals = ["usa", "united states", ", ca", ", ny", ", wa", ", tx",
                  ", co", ", ma", ", il", ", ga", ", or", ", fl", ", nc",
                  ", va", ", az", ", pa", ", oh", ", mn", ", mi", ", ct",
                  ", nj", ", md", ", ut"]
    for signal in us_signals:
        if signal in loc:
            return "us_other"

    developed = ["uk", "united kingdom", "germany", "france", "netherlands",
                 "sweden", "norway", "denmark", "finland", "austria",
                 "belgium", "switzerland", "japan", "south korea", "israel",
                 "australia", "new zealand", "canada", "ireland", "spain",
                 "italy", "czech", "poland", "portugal"]
    for country in developed:
        if country in loc:
            return "intl_ok"

    return "intl_other"


def create_app():
    app = Flask(
        __name__,
        template_folder=str(Path(__file__).parent / "templates"),
        static_folder=str(Path(__file__).parent / "static"),
    )

    def _db():
        db = Database()
        db.conn = __import__("sqlite3").connect(str(db.db_path))
        db.conn.row_factory = __import__("sqlite3").Row
        db._create_tables()
        return db

    # ── Dashboard ──

    @app.route("/")
    def dashboard():
        with Database() as db:
            stats = db.get_dashboard_stats()
        return render_template("dashboard.html", stats=stats, page="dashboard")

    # ── Jobs Browser ──

    @app.route("/jobs")
    def jobs_page():
        with Database() as db:
            sources = [r[0] for r in db.conn.execute(
                "SELECT DISTINCT source FROM jobs ORDER BY source"
            ).fetchall()]
            locations = [r[0] for r in db.conn.execute(
                "SELECT DISTINCT location FROM jobs ORDER BY location"
            ).fetchall()]
        return render_template("jobs.html", page="jobs", sources=sources, locations=locations)

    @app.route("/jobs/<job_id>")
    def job_detail(job_id):
        with Database() as db:
            job = db.get_job_detail(job_id)
        if not job:
            return jsonify({"error": "Job not found"}), 404
        return jsonify(job)

    @app.route("/jobs/<job_id>/status", methods=["POST"])
    def update_status(job_id):
        """Update a job's tracker status, with optional reason + notes.

        Body: {"status": "withdrew", "reason": "comp_too_low", "notes": "…"}
        Reason is required when moving to withdrew/rejected, ignored otherwise.
        """
        from src.tracker_taxonomy import STATUS_REASONS, normalize_status

        data = request.get_json() or {}
        status = data.get("status")
        if not status:
            return jsonify({"error": "Missing status"}), 400
        norm = normalize_status(status)
        reason = (data.get("reason") or "").strip() or None
        notes = (data.get("notes") or "").strip() or None
        # If the new status is one that requires a reason, enforce it
        if norm in STATUS_REASONS and not reason:
            return jsonify({
                "error": f"status '{norm}' requires a reason",
                "valid_reasons": list(STATUS_REASONS[norm].keys()),
            }), 400
        with Database() as db:
            result = db.update_job_status(job_id, norm, reason=reason, notes=notes)
        if not result:
            return jsonify({"error": "Invalid status/reason or job not found"}), 400
        return jsonify(result)

    # ── Tracker ──

    @app.route("/tracker")
    def tracker():
        from src.tracker_taxonomy import (
            KANBAN_ACTIVE_COLUMNS, KANBAN_CLOSED_COLUMNS, KANBAN_PASSIVE_COLUMNS,
            STATUS_LABELS, WITHDREW_REASONS, REJECTED_REASONS,
        )
        with Database() as db:
            groups = db.get_jobs_by_status()
            counts = {k: len(v) for k, v in groups.items()}
        return render_template(
            "tracker.html", page="tracker",
            groups=groups, counts=counts,
            active_columns=KANBAN_ACTIVE_COLUMNS,
            closed_columns=KANBAN_CLOSED_COLUMNS,
            passive_columns=KANBAN_PASSIVE_COLUMNS,
            status_labels=STATUS_LABELS,
            withdraw_reasons=WITHDREW_REASONS,
            rejected_reasons=REJECTED_REASONS,
        )

    @app.route("/api/tracker/taxonomy")
    def api_tracker_taxonomy():
        """Expose the status + reason taxonomy to the dashboard JS."""
        from src.tracker_taxonomy import (
            ACTIVE_STATUSES, CLOSED_USER_STATUSES, CLOSED_COMPANY_STATUSES,
            PASSIVE_STATUSES, STATUS_LABELS, WITHDREW_REASONS, REJECTED_REASONS,
        )
        return jsonify({
            "active": list(ACTIVE_STATUSES),
            "closed_user": list(CLOSED_USER_STATUSES),
            "closed_company": list(CLOSED_COMPANY_STATUSES),
            "passive": list(PASSIVE_STATUSES),
            "labels": STATUS_LABELS,
            "reasons": {
                "withdrew": WITHDREW_REASONS,
                "rejected": REJECTED_REASONS,
            },
        })

    @app.route("/analytics/pipeline")
    def pipeline_analytics():
        from src.tracker_taxonomy import STATUS_LABELS
        with Database() as db:
            data = db.get_pipeline_analytics()
        return render_template(
            "pipeline.html", page="pipeline", data=data,
            status_labels=STATUS_LABELS,
        )

    @app.route("/api/analytics/pipeline")
    def api_pipeline_analytics():
        with Database() as db:
            return jsonify(db.get_pipeline_analytics())

    # ── Salary Intelligence ──

    @app.route("/salary")
    def salary_page():
        from src.salary_intel import analyze_salary_market
        profile_path = PROJECT_ROOT / "config" / "profile.yaml"
        try:
            with open(profile_path) as f:
                profile = yaml.safe_load(f)
        except Exception:
            profile = {}
        with Database() as db:
            data = analyze_salary_market(db, profile)
        return render_template("salary.html", data=data, page="salary")

    @app.route("/api/salary-brief/<job_id>")
    def salary_brief(job_id):
        from src.salary_intel import analyze_salary_market, generate_negotiation_brief
        with Database() as db:
            job = db.get_job_detail(job_id)
            if not job:
                return jsonify({"error": "Job not found"}), 404
            profile_path = PROJECT_ROOT / "config" / "profile.yaml"
            try:
                with open(profile_path) as f:
                    profile = yaml.safe_load(f)
            except Exception:
                profile = {}
            market_data = analyze_salary_market(db, profile)
            brief = generate_negotiation_brief(job, market_data)
        return jsonify(brief)

    # ── Reports ──

    @app.route("/reports")
    def reports():
        report_files = []
        if REPORTS_DIR.exists():
            for f in sorted(REPORTS_DIR.glob("weekly_*.html"), reverse=True):
                report_files.append({
                    "name": f.stem,
                    "date": f.stem.replace("weekly_", ""),
                    "path": f.name,
                })

        latest_html = ""
        if report_files:
            latest_html = (REPORTS_DIR / report_files[0]["path"]).read_text()

        with Database() as db:
            salary_stats = db.get_salary_stats()

        return render_template(
            "reports.html", page="reports",
            report_files=report_files, latest_html=latest_html,
            salary_stats=salary_stats,
        )

    @app.route("/reports/<filename>")
    def view_report(filename):
        path = REPORTS_DIR / filename
        if not path.exists() or not path.name.startswith("weekly_"):
            return "Not found", 404
        return path.read_text()

    # ── Companies ──

    @app.route("/companies")
    def companies():
        with open(COMPANIES_PATH) as f:
            config = yaml.safe_load(f)

        company_list = []
        category_map = {}  # name -> category from config
        for platform in ("greenhouse", "ashby", "lever"):
            for entry in config.get(platform) or []:
                company_list.append({
                    "name": entry["name"],
                    "slug": entry["slug"],
                    "platform": platform,
                    "category": entry.get("category", "Other"),
                })
                category_map[entry["name"]] = entry.get("category", "Other")

        # Load search-monitored companies
        additional_path = PROJECT_ROOT / "config" / "additional_companies.yaml"
        search_companies = []
        if additional_path.exists():
            with open(additional_path) as f:
                add_config = yaml.safe_load(f) or {}
            search = add_config.get("search_monitored", {})
            for ptype in ("workday", "icims", "custom"):
                for entry in search.get(ptype) or []:
                    search_companies.append({
                        "name": entry["name"],
                        "careers_url": entry.get("careers_url", ""),
                        "platform_type": ptype,
                        "category": entry.get("category", "Other"),
                    })
                    category_map[entry["name"]] = entry.get("category", "Other")

        # Get job counts and avg scores per company in ONE query
        with Database() as db:
            cur = db.conn.cursor()
            cur.execute("CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company)")

            job_stats_rows = cur.execute(
                """SELECT company,
                          COUNT(*) as cnt,
                          ROUND(AVG(score),1) as avg,
                          MAX(score) as top,
                          COUNT(CASE WHEN score >= 60 THEN 1 END) as qual_cnt,
                          ROUND(AVG(CASE WHEN score >= 60 THEN score END),1) as qual_avg
                   FROM jobs GROUP BY company"""
            ).fetchall()
            job_stats_map = {r["company"]: dict(r) for r in job_stats_rows}

            for c in company_list:
                s = job_stats_map.get(c["name"], {})
                c["jobs_found"] = s.get("cnt", 0)
                c["avg_score"] = s.get("avg", 0) or 0
                c["qual_count"] = s.get("qual_cnt", 0)
                c["qual_avg"] = s.get("qual_avg", 0) or 0

            # Fetch company size + category data from intel table
            try:
                intel_rows = cur.execute(
                    "SELECT company_name, company_size_category, employee_count_raw, category FROM company_intel"
                ).fetchall()
                intel_size_map = {r["company_name"]: dict(r) for r in intel_rows}
            except Exception:
                intel_size_map = {}

            for c in company_list:
                si = intel_size_map.get(c["name"], {})
                c["company_size_category"] = si.get("company_size_category") or ""
                c["employee_count_raw"] = si.get("employee_count_raw") or ""
                # Persist category from config to intel table if not already set
                db_cat = si.get("category") or ""
                if not db_cat and c.get("category"):
                    try:
                        cur.execute(
                            """INSERT INTO company_intel (company_name, category, fetched_date)
                               VALUES (?, ?, ?)
                               ON CONFLICT(company_name) DO UPDATE SET
                                 category = COALESCE(NULLIF(excluded.category, ''), category)""",
                            (c["name"], c["category"], db._today()),
                        )
                    except Exception:
                        pass

            # Sort by qualified avg score descending, companies with no 60+ jobs at bottom
            company_list.sort(key=lambda c: (c["qual_count"] > 0, c["qual_avg"]), reverse=True)

            # Search monitor status
            try:
                monitor_rows = cur.execute(
                    "SELECT company_name, last_searched, results_found FROM search_monitor"
                ).fetchall()
                monitor_map = {r["company_name"]: dict(r) for r in monitor_rows}
            except Exception:
                monitor_map = {}

            for sc in search_companies:
                mon = monitor_map.get(sc["name"], {})
                sc["last_searched"] = mon.get("last_searched", "Never")
                sc["results_found"] = mon.get("results_found", 0)
                s = job_stats_map.get(sc["name"], {})
                sc["jobs_found"] = s.get("cnt", 0)
                sc["top_score"] = s.get("top", 0) or 0
                sc["qual_count"] = s.get("qual_cnt", 0)
                sc["qual_avg"] = s.get("qual_avg", 0) or 0
                si = intel_size_map.get(sc["name"], {})
                sc["company_size_category"] = si.get("company_size_category") or ""
                sc["employee_count_raw"] = si.get("employee_count_raw") or ""
                db_cat = si.get("category") or ""
                if not db_cat and sc.get("category"):
                    try:
                        cur.execute(
                            """INSERT INTO company_intel (company_name, category, fetched_date)
                               VALUES (?, ?, ?)
                               ON CONFLICT(company_name) DO UPDATE SET
                                 category = COALESCE(NULLIF(excluded.category, ''), category)""",
                            (sc["name"], sc["category"], db._today()),
                        )
                    except Exception:
                        pass

            search_companies.sort(key=lambda c: (c["qual_count"] > 0, c["qual_avg"] or 0), reverse=True)

            db.conn.commit()  # persist any category inserts

            # Discovered companies
            discovered = cur.execute(
                """SELECT company_name, slug, platform, discovered_date,
                          added_to_config, source_job_title, discovery_source,
                          slug_detection_method, relevant_job_count, status
                   FROM discovered_companies
                   ORDER BY discovered_date DESC"""
            ).fetchall()
            discovered = [dict(r) for r in discovered]

            # Discovery stats
            discovery_stats = db.get_discovery_stats()

        blocked = get_blocked()

        return render_template(
            "companies.html", page="companies",
            companies=company_list, discovered=discovered,
            search_companies=search_companies, blocked=blocked,
            discovery_stats=discovery_stats,
        )

    # ── Company Detail API ──

    @app.route("/api/company/<company_name>")
    def company_detail(company_name):
        with Database() as db:
            cur = db.conn.cursor()
            # Get intel
            intel = db.get_company_intel(company_name)

            # Detect stealth companies and add advisory note
            is_stealth = any(kw in company_name.lower() for kw in
                             ("stealth", "confidential", "unknown company", "newco", "unnamed"))
            if is_stealth:
                if intel is None:
                    intel = {}
                intel["is_stealth"] = True
                intel["stealth_note"] = (
                    "This company is posting under a stealth name. "
                    "The real company identity may be revealed during the application process."
                )

            # Get matching jobs
            rows = cur.execute(
                """SELECT job_id, title, score, location, salary_min, salary_max,
                          url, COALESCE(status, 'new') as status, first_seen_date
                   FROM jobs WHERE company = ?
                   ORDER BY score DESC LIMIT 50""",
                (company_name,),
            ).fetchall()
            jobs = [dict(r) for r in rows]
        return jsonify({"intel": intel or {}, "jobs": jobs})

    @app.route("/api/company/<company_name>/note", methods=["POST"])
    def save_company_note(company_name):
        data = request.get_json()
        if not data or "note" not in data:
            return jsonify({"error": "Missing note"}), 400
        with Database() as db:
            db.save_company_user_note(company_name, data["note"])
        return jsonify({"ok": True})

    @app.route("/api/company/<company_name>/enrich", methods=["POST"])
    def enrich_company_api(company_name):
        # Skip enrichment for stealth companies — nothing to search for
        is_stealth = any(kw in company_name.lower() for kw in
                         ("stealth", "confidential", "unknown company", "newco", "unnamed"))
        if is_stealth:
            return jsonify({"error": "Cannot enrich stealth company — identity unknown"}), 400

        from src.company_intel import enrich_company
        with Database() as db:
            intel = enrich_company(company_name)
            if intel is not None:
                intel.pop("_api_calls_used", None)
                db.save_company_intel(company_name, intel)
                return jsonify({"ok": True, "intel": intel})
            return jsonify({"error": "Enrichment failed"}), 500

    @app.route("/api/company/block", methods=["POST"])
    def block_company():
        data = request.get_json()
        if not data or "name" not in data:
            return jsonify({"error": "Missing company name"}), 400
        add_blocked(data["name"], data.get("reason", ""))
        return jsonify({"ok": True})

    @app.route("/api/company/unblock", methods=["POST"])
    def unblock_company():
        data = request.get_json()
        if not data or "name" not in data:
            return jsonify({"error": "Missing company name"}), 400
        removed = remove_blocked(data["name"])
        return jsonify({"ok": removed})

    # ── API Endpoints ──

    # ── Source Health ──

    @app.route("/source-health")
    def source_health_page():
        with Database() as db:
            summary = db.get_source_health_summary()
            history = db.get_source_health(days=30)
        return render_template("source_health.html", page="source_health",
                               summary=summary, history=history)

    @app.route("/api/source-health")
    def api_source_health():
        with Database() as db:
            summary = db.get_source_health_summary()
            history = db.get_source_health(days=30)
        return jsonify({"summary": summary, "history": history})

    # ── API Endpoints ──

    @app.route("/api/serp-status")
    def api_serp_status():
        """Get status of all SERP providers (budget, availability)."""
        from src.serp_providers import get_all_provider_status, PROVIDER_ORDER
        with Database() as db:
            status = get_all_provider_status(db)
        # Determine active provider
        active = None
        for p in PROVIDER_ORDER:
            if status[p]["available"]:
                active = p
                break
        return jsonify({"providers": status, "active_provider": active})

    @app.route("/api/discovery-analytics")
    def api_discovery_analytics():
        """Get comprehensive discovery analytics for the dashboard."""
        with Database() as db:
            cur = db.conn.cursor()

            # Discovery stats
            stats = db.get_discovery_stats()

            # Effectiveness metrics (last 30 days)
            try:
                effectiveness = db.get_discovery_effectiveness(days=30)
            except Exception:
                effectiveness = []

            # Funnel data
            total_scanned = cur.execute("SELECT COUNT(*) FROM discovered_companies").fetchone()[0]
            boards_found = cur.execute(
                "SELECT COUNT(*) FROM discovered_companies WHERE slug IS NOT NULL AND slug != ''"
            ).fetchone()[0]
            with_roles = cur.execute(
                "SELECT COUNT(*) FROM discovered_companies WHERE relevant_job_count > 0"
            ).fetchone()[0]
            auto_added = cur.execute(
                "SELECT COUNT(*) FROM discovered_companies WHERE added_to_config = 1"
            ).fetchone()[0]

            # Missed companies analysis
            missed_companies = ["Zipline", "Fireworks AI", "Distyl AI", "Moloco", "inDrive", "Rillet"]
            missed_analysis = []
            for name in missed_companies:
                discovered = cur.execute(
                    "SELECT * FROM discovered_companies WHERE LOWER(company_name) = LOWER(?)",
                    (name,),
                ).fetchone()
                mentions = cur.execute(
                    "SELECT COUNT(*) FROM jobs WHERE description LIKE ?",
                    (f"%{name}%",),
                ).fetchone()[0]
                jobs = cur.execute(
                    "SELECT COUNT(*), MAX(score) FROM jobs WHERE LOWER(company) = LOWER(?)",
                    (name,),
                ).fetchone()
                missed_analysis.append({
                    "name": name,
                    "was_discovered": bool(discovered),
                    "description_mentions": mentions,
                    "jobs_found": jobs[0] or 0,
                    "top_score": jobs[1] or 0,
                    "gap_reason": _analyze_miss_reason(name, mentions, discovered),
                })

            # Platform distribution
            platform_dist = {}
            for row in cur.execute("""
                SELECT COALESCE(platform, 'no_board') as p, COUNT(*) as cnt
                FROM discovered_companies GROUP BY platform ORDER BY cnt DESC
            """).fetchall():
                platform_dist[row[0]] = row[1]

            return jsonify({
                "stats": stats,
                "effectiveness": effectiveness,
                "funnel": {
                    "scanned": total_scanned,
                    "boards_found": boards_found,
                    "with_roles": with_roles,
                    "auto_added": auto_added,
                },
                "missed_companies": missed_analysis,
                "platform_distribution": platform_dist,
            })

    def _analyze_miss_reason(name, mentions, discovered):
        """Analyze why a company was missed by discovery."""
        if discovered:
            return "Was discovered but not auto-added"
        if mentions == 0:
            return "Never mentioned in any job description — needs manual or competitor search"
        if mentions < 3:
            return f"Only {mentions} description mentions — below detection threshold"
        return f"Mentioned {mentions} times but pattern matching missed it — Strategy D needs improvement"

    @app.route("/api/stats")
    def api_stats():
        global _stats_cache, _stats_cache_time
        now = time.time()
        if _stats_cache and (now - _stats_cache_time) < STATS_CACHE_TTL:
            return jsonify(_stats_cache)
        with Database() as db:
            stats = db.get_dashboard_stats()
        _stats_cache = stats
        _stats_cache_time = now
        return jsonify(stats)

    @app.route("/api/jobs")
    def api_jobs():
        filters = {
            "min_score": request.args.get("min_score"),
            "source": request.args.get("source"),
            "status": request.args.get("status"),
            "search": request.args.get("search"),
            "salary_min": request.args.get("salary_min"),
            "salary_max": request.args.get("salary_max"),
            "date_from": request.args.get("date_from"),
            "date_to": request.args.get("date_to"),
            "location": request.args.get("location"),
            "new_today": request.args.get("new_today"),
            "closing_soon": request.args.get("closing_soon"),
            "fresh_postings": request.args.get("fresh_postings"),
            "show_expired": request.args.get("show_expired"),
            "min_gap_fit": request.args.get("min_gap_fit"),
            "sort_by": request.args.get("sort_by", "score"),
            "sort_dir": request.args.get("sort_dir", "desc"),
            "page": request.args.get("page", 1),
            "per_page": request.args.get("per_page", 50),
        }
        # Remove empty values
        filters = {k: v for k, v in filters.items() if v}

        # Category filter (e.g. "Climate Tech") — resolves to a set of
        # company names from companies.yaml + additional_companies.yaml
        category = request.args.get("category")
        if category:
            from src.company_categories import get_companies_in_category
            filters["category_companies"] = get_companies_in_category(category)

        loc_tier_filter = request.args.get("location_tier")

        # When filtering by location tier, fetch all matching rows first
        # then paginate after tier filtering
        if loc_tier_filter:
            saved_page = filters.get("page", "1")
            saved_per_page = filters.get("per_page", "50")
            filters["page"] = "1"
            filters["per_page"] = "10000"

        with Database() as db:
            jobs, total = db.get_jobs_filtered(filters)

        # Decorate each job with computed location_tier and former_employer flag
        _former_employers = {c.lower() for c in EXPERIENCE_PROFILE.get("companies", [])}
        for j in jobs:
            j["location_tier"] = compute_location_tier(j.get("location"))
            j["former_employer"] = (j.get("company", "").lower() in _former_employers)

        # Apply location_tier filter post-query
        if loc_tier_filter:
            tiers = set(loc_tier_filter.split(","))
            jobs = [j for j in jobs if j["location_tier"] in tiers]
            total = len(jobs)
            page = int(saved_page)
            per_page = int(saved_per_page)
            start = (page - 1) * per_page
            jobs = jobs[start:start + per_page]
        else:
            page = int(filters.get("page", 1))
            per_page = int(filters.get("per_page", 50))

        return jsonify({
            "jobs": jobs,
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": (total + per_page - 1) // per_page,
        })

    return app


def _detect_tailscale_ip() -> str | None:
    """Return this machine's Tailscale IPv4 address, or None.

    Tries the `tailscale` CLI first (most reliable), then falls back to
    scanning interface addresses for the 100.64.0.0/10 CGNAT range that
    Tailscale uses. Works across tailscale0 on Linux and utun* on macOS.
    """
    import ipaddress
    import shutil
    import subprocess

    cgnat = ipaddress.ip_network("100.64.0.0/10")

    # Strategy 1: ask the CLI
    cli = shutil.which("tailscale")
    if cli:
        try:
            out = subprocess.run(
                [cli, "ip", "-4"],
                capture_output=True, text=True, timeout=2,
            )
            for line in out.stdout.splitlines():
                candidate = line.strip()
                if not candidate:
                    continue
                try:
                    if ipaddress.ip_address(candidate) in cgnat:
                        return candidate
                except ValueError:
                    continue
        except (subprocess.SubprocessError, OSError):
            pass

    # Strategy 2: scan interfaces via psutil if available
    try:
        import psutil
        for _, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if getattr(addr, "family", None) and str(addr.family).endswith("AF_INET"):
                    try:
                        if ipaddress.ip_address(addr.address) in cgnat:
                            return addr.address
                    except ValueError:
                        continue
    except ImportError:
        pass

    # Strategy 3: parse `ifconfig` (macOS/BSD) or `ip -4 addr` (Linux)
    import re
    out = ""
    for cmd in (["ifconfig"], ["ip", "-4", "addr"]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout:
                out = r.stdout
                break
        except (subprocess.SubprocessError, OSError, FileNotFoundError):
            continue
    for m in re.finditer(r"\b(\d+\.\d+\.\d+\.\d+)\b", out):
        try:
            if ipaddress.ip_address(m.group(1)) in cgnat:
                return m.group(1)
        except ValueError:
            continue
    return None


def run_dashboard():
    """Start the Flask development server."""
    import os
    import socket

    app = create_app()
    host = os.getenv("DASHBOARD_HOST", "0.0.0.0")
    port = int(os.getenv("DASHBOARD_PORT", "8050"))

    # Get mDNS hostname (works on all Apple devices on same WiFi)
    hostname = socket.gethostname().lower()
    if not hostname.endswith(".local"):
        mdns_host = f"{hostname}.local"
    else:
        mdns_host = hostname

    # Get local network IP as fallback
    local_ip = "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
    except Exception:
        pass

    # Tailscale: private encrypted mesh, works on any network
    tailscale_ip = _detect_tailscale_ip()

    mobile_url = f"http://{mdns_host}:{port}"

    # Print QR code for mobile access
    try:
        import qrcode
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=1,
            border=1,
        )
        qr.add_data(mobile_url)
        qr.make(fit=True)

        # Print ASCII QR code
        print()
        qr.print_ascii(invert=True)
    except Exception:
        pass

    print(f"\n\U0001f680 JobHunter Dashboard")
    print(f"   Desktop:  http://localhost:{port}")
    print(f"   Mobile:   {mobile_url}  \u2190 use this on your phone (same WiFi)")
    print(f"   Network:  http://{local_ip}:{port}")
    if tailscale_ip:
        print(f"   Remote:   http://{tailscale_ip}:{port}  \u2190 Tailscale (works on any network)")
    else:
        print(f"   Remote:   (Tailscale not detected \u2014 run `brew install tailscale && sudo tailscale up`)")
    print(f"   Press Ctrl+C to stop\n")
    app.run(host=host, port=port, debug=False)
