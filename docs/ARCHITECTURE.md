# Architecture

JobHunter is a local-first pipeline: data never leaves your laptop. All
I/O is against public ATS endpoints or your own SerpAPI key. SQLite is
the only persistence layer.

## High-level flow

```
┌──────────────────────────────────────────────────────────┐
│ 17 sources   greenhouse, ashby, lever, jobvite,          │
│              smartrecruiters, pinpoint, recruitee,       │
│              workable, icims, breezyhr, jazzhr,          │
│              teamtailor, rippling, builtin, themuse,     │
│              serpapi, serpapi_company                    │
└──────────────────────────┬───────────────────────────────┘
                           ▼
         ┌─────────────────────────────────────┐
         │ Company discovery (9 strategies)    │
         │ Strategy A-I: BuiltIn scrape, VC    │
         │ portfolios, ClimateTechList, etc.   │
         └─────────────────────┬───────────────┘
                               ▼
     ┌─────────────────────────────────────────────────┐
     │ Scoring pipeline (5 passes)                     │
     │  Pass 0: instant reject (blocked / hard_exclude)│
     │  Pass 1: title-only domain tier                 │
     │  Pass 1.5: description scan                     │
     │  Pass 2: role fit + semantic + salary + deadline│
     │          + gap-fit (4-tier sub-specialty)       │
     │  Pass 3: enrichment for score >= 60             │
     └─────────────────────────┬───────────────────────┘
                               ▼
         ┌────────────────────────────────────┐
         │ SQLite (two-tier storage)          │
         │  full record for score ≥ 60        │
         │  slim record (job_id + score)      │
         │  below threshold                   │
         └─────────────────────┬──────────────┘
                               ▼
         ┌────────────────────────────────────┐
         │ Flask dashboard (localhost:8050)   │
         │  mDNS + LAN + Tailscale access     │
         │  iOS PWA w/ service worker cache   │
         └────────────────────────────────────┘
```

## Module map

```
src/
├── main.py                      # CLI entry point — flag dispatcher
├── models.py                    # Job dataclass
├── database.py                  # SQLite schema, migrations, CRUD
├── matcher.py                   # Scoring passes 0-3, scope analysis
├── gap_fit.py                   # Gap-fit scorer (qualification dimension)
├── semantic_matcher.py          # sentence-transformers cosine similarity
├── salary_parser.py             # JSON-LD + regex salary extraction
├── salary_scraper.py            # Backfill salaries from job pages
├── salary_intel.py              # Market-rate benchmarking
├── deadline_parser.py           # "Apply by 2025-12-31" extractor
├── dedup.py                     # Cross-source duplicate merge
├── digest.py                    # Daily-digest builder
├── title_filter.py              # Pass 0 title-only reject
├── date_utils.py                # Normalize relative dates → UTC ISO
├── link_validator.py            # 404/redirect detection (ATS-aware)
├── company_intel.py             # Company enrichment (cached)
├── company_categories.py        # Category → company set resolver
├── company_discovery.py         # 9 discovery strategies
├── blocker.py                   # Blocked-company check
├── serp_providers.py            # SerpAPI → SearchAPI → Serper fallback
├── serpapi_budget.py            # Monthly quota enforcement
├── pipeline_timer.py            # Timing instrumentation
├── weekly_report.py             # HTML weekly digest generator
├── sources/                     # 17 ATS fetchers (one file each)
│   ├── ashby_source.py
│   ├── greenhouse_source.py
│   ├── lever_source.py
│   └── … (14 more)
├── notifiers/                   # Output channels
│   ├── gmail_notifier.py        # Daily/weekly email digest
│   ├── push_notifier.py         # Ntfy (free, self-hostable mobile push)
│   └── macos_notifier.py        # Desktop notifications
├── dashboard/
│   ├── app.py                   # Flask routes
│   ├── templates/               # Jinja2 (dashboard, jobs, tracker, etc.)
│   └── static/                  # CSS, JS, service worker, icons
└── tools/
    └── expand_companies.py      # CLI for discovery-driven auto-add
```

## Data model

```
jobs
  job_id (pk)    stable hash of (company, title, location)
  title, company, location, url, source
  description                   (only for score >= 60 — "full record")
  score                         (0-100, from matcher)
  gap_fit_score, gap_fit_data   (JSON blob with tier classification)
  salary_min, salary_max        (nullable)
  posted_date                   (UTC ISO, normalized)
  first_seen_date, last_seen_date
  status                        ("new" | "saved" | "applied" | "interviewing"
                                 | "offered" | "rejected" | "skipped" | "expired")
  expired_reason                (nullable, set by link_validator)
  validation_status, last_validated_date
  urgency, staleness            (dynamic fields computed in SQL on read)
  deadline_date, deadline_raw
  scope_type, scope_confidence  (from matcher.analyze_role_scope)
  alt_urls, found_on_sources    (for dedup-merged rows)
  duplicate_of                  (FK to jobs.job_id)

company_intel
  company_name (pk)
  funding_stage, valuation_or_market_cap, employee_count_num
  headquarters, mission_statement
  recent_news, user_note
  fetched_date                  (30-day TTL)
  category                      (drives dashboard filters)

source_health
  source, run_date
  raw_count, filtered_count, fetch_time_s, failures
```

## Pipeline invariants

- **Pass 0 never recovers.** If `Pass 0` rejects a job, later passes don't
  re-consider it. This keeps the hot path cheap (rejects 50-70% of raw rows
  on title alone).
- **SLIM_THRESHOLD = 60.** Below-60 jobs are stored with `job_id + score +
  first_seen_date` only — just enough to dedup against future runs. Full
  record with description/URL/location is only kept for 60+.
- **Dedup is merge-by-job_id.** Same role found on multiple sources (e.g.
  Greenhouse + SerpAPI) rolls up into one row with `found_on_sources` and
  `alt_urls` preserving every source's version of the URL.
- **Gap-fit is independent of rank.** The two scores answer different
  questions and are combined at read time (`0.6·rank + 0.4·fit`) rather
  than baked into a single stored number.
- **All dates stored as UTC ISO (YYYY-MM-DD).** The date normalizer
  (`src/date_utils.py`) converts source-specific formats (Lever epoch ms,
  SerpAPI "12 days ago", Greenhouse ISO+TZ) at ingest time and clamps
  future dates to today.

## Extending

See `docs/PLATFORMS.md` for adding a new ATS source,
`docs/DISCOVERY.md` for a new discovery strategy, and
`docs/SCORING.md` for the details of each scoring pass.
