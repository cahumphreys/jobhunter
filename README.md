# JobHunter

A local, privacy-first job discovery and scoring pipeline. Monitors 17
ATS sources, scores roles on both **desirability** and **qualification
fit**, and self-expands its company coverage through nine discovery
strategies. Ships with a PWA dashboard you can reach from your phone
anywhere via Tailscale.

Your data never leaves your laptop.

![Jobs browser](docs/screenshots/02-jobs-browser-default.png)

## Why this exists

Job boards surface the same 10 companies everyone already knows.
JobHunter inverts that: you describe what you're qualified for, it
discovers which companies are hiring for that, and keeps finding more.
It's the difference between shopping a feed and running a sensor network.

Most scoring also collapses everything into a single "match %" number
that hides the interesting question: *a 100-rank / 60-fit role is a
stretch candidate who needs positioning. A 60-rank / 100-fit role is a
perfect match you'd hate.* JobHunter scores those two dimensions
separately.

## What it does

- **17 sources** — Greenhouse, Ashby, Lever, SmartRecruiters, Workable,
  Recruitee, Teamtailor, Rippling, Pinpoint, BreezyHR, JazzHR, Jobvite,
  iCIMS, TheMuse, BuiltIn, plus SerpAPI (Google Jobs) and targeted
  site-scoped SerpAPI for Workday/iCIMS/custom careers.
- **5-pass scoring pipeline** — title-only reject → title domain tier →
  description scan → semantic + role-fit + salary + deadline + gap-fit →
  enrichment. See [docs/SCORING.md](docs/SCORING.md).
- **Two-dimensional scoring** — *rank* (how much you'd want it) and
  *gap-fit* (how qualified you are). Combined score = 0.6·rank + 0.4·fit.
- **4-tier sub-specialty classifier** — T1 (deepest domain, no
  adjustment) / T2 (strong secondary, fit capped) / T3 (adjacent, mild
  penalty) / T4 (explicit gap, heavy penalty). No more "Finance title
  → 100 fit".
- **9 discovery strategies** — BuiltIn scrape, VC portfolio mining,
  ClimateTechList, competitor vertical mining, stealth scan, etc.
  Auto-propose new companies to probe nightly. Zero API cost.
- **PWA dashboard** — mobile + desktop, offline-capable via service
  worker. mDNS on same WiFi, Tailscale from anywhere.
- **Application tracker with reason capture** — kanban with 6 active
  pipeline stages plus a collapsible Closed section. Drag a card to
  Withdrawn/Rejected and a modal captures *why* (controlled-vocab
  reasons like `comp_too_low`, `role_scope_mismatch`,
  `after_application`). Patterns trigger alerts on the analytics page.
- **Pipeline analytics** — funnel with conversion rates, withdraw /
  reject reason breakdowns with auto-pattern detection ("3 of 5
  withdrawals were comp_too_low — consider raising target tier"),
  time-in-stage stats, stuck-role list.
- **Salary intelligence**, **weekly report emails**, **Ntfy push
  digests**, native macOS notifications built in.

## Screenshots

| Dashboard | Jobs browser | Gap-fit breakdown |
|---|---|---|
| ![Dashboard](docs/screenshots/01-dashboard-home.png) | ![Jobs](docs/screenshots/02-jobs-browser-default.png) | ![Gap-fit](docs/screenshots/04-gap-fit-breakdown-fpa-mismatch.png) |

| Tracker | Pipeline analytics | Salary intel |
|---|---|---|
| ![Tracker](docs/screenshots/07-application-tracker.png) | ![Pipeline](docs/screenshots/07b-pipeline-analytics.png) | ![Salary](docs/screenshots/08-salary-intelligence.png) |

See [docs/screenshots/](docs/screenshots/) for the full set.

## Architecture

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
         │ 9-strategy company discovery        │
         │ (A-I: BuiltIn, VC portfolios,       │
         │ ClimateTechList, vertical mining…)  │
         └─────────────────────┬───────────────┘
                               ▼
     ┌─────────────────────────────────────────────────┐
     │ Scoring pipeline                                │
     │  Pass 0: instant reject (title/blocked)         │
     │  Pass 1: title-only domain tier                 │
     │  Pass 1.5: description scan                     │
     │  Pass 2: role fit + semantic + salary + deadline│
     │          + gap-fit (4-tier sub-specialty)       │
     │  Pass 3: enrichment for score >= 60             │
     └─────────────────────────┬───────────────────────┘
                               ▼
         ┌────────────────────────────────────┐
         │ SQLite (2-tier storage)            │
         │  full record for score ≥ 60       │
         │  slim record otherwise             │
         └─────────────────────┬──────────────┘
                               ▼
         ┌────────────────────────────────────┐
         │ Flask dashboard (localhost:8050)   │
         │  mDNS + LAN + Tailscale access     │
         │  iOS PWA w/ service worker cache   │
         └────────────────────────────────────┘
```

Full module breakdown in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Quick start

```bash
# Python 3.10+ required
git clone https://github.com/cahumphreys/jobhunter.git
cd jobhunter

python -m venv .venv && source .venv/bin/activate
pip install -e .

# Copy templates — these are the only files you need to edit
cp .env.example                             .env
cp config/profile.example.yaml              config/profile.yaml
cp config/companies.example.yaml            config/companies.yaml
cp config/additional_companies.example.yaml config/additional_companies.yaml
cp config/competitors.example.yaml          config/competitors.yaml

# Seed the demo database so the dashboard has something to show on first launch
python -m demo.load_demo

# Start the dashboard
python -m src.main --dashboard
```

Dashboard: http://localhost:8050
Mobile on same WiFi: `http://<your-hostname>.local:8050`
Remote (if Tailscale installed): prints a `100.x.x.x` URL at startup.

First real fetch:

```bash
# Fill in your SERPAPI_KEY in .env first, then
python -m src.main --fetch

# After a week or two, let discovery propose more companies
python -m src.main --auto-expand
```

## Configuration

| File | Purpose | Template |
|---|---|---|
| `.env` | API keys, email, webhooks | `.env.example` |
| `config/profile.yaml` | Target titles, tiers, your experience profile | `config/profile.example.yaml` |
| `config/companies.yaml` | Scrapeable ATS companies | `config/companies.example.yaml` |
| `config/additional_companies.yaml` | Workday / iCIMS / custom companies | `config/additional_companies.example.yaml` |
| `config/competitors.yaml` | Vertical seed list for discovery Strategy G | `config/competitors.example.yaml` |

Every template is self-documenting with inline comments. For a deeper
walkthrough see [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

## Scoring methodology

See [docs/SCORING.md](docs/SCORING.md). The interesting parts:

- 5-pass pipeline with early-exit at each stage (keeps the hot path cheap)
- Scope analysis classifies roles into 8 buckets, with wrong-track
  penalties (strategy -30, industrial -20) vs right-track bonuses
  (AP/P2P strong match +15)
- Sub-specialty gap classifier with an AP-ops disambiguator so
  "Procurement Manager" intent gets read correctly (operational = Tier 2,
  sourcing = Tier 3)
- Semantic similarity via sentence-transformers, cached embedding of
  your profile to avoid recompute

## Discovery strategies

Nine strategies currently implemented. See [docs/DISCOVERY.md](docs/DISCOVERY.md)
for how they work and how to add a new one (~50 lines each).

## Supported ATS platforms

17 source adapters. See [docs/PLATFORMS.md](docs/PLATFORMS.md) for the
URL pattern of each, adapter locations, and how to add a new one.

## Running continuously

```bash
# One-off run (fetch, score, notify, exit)
python -m src.main --fetch

# Dry run (fetch + score, skip notifications — great for testing configs)
python -m src.main --fetch --dry-run

# Subset of sources
python -m src.main --fetch --sources greenhouse,ashby,lever

# Weekly digest email
python -m src.main --weekly-report

# Schedule with launchd (macOS) or cron (Linux)
bash setup_schedule.sh
```

## Privacy

- Everything runs on your machine. No "JobHunter cloud" — the only
  external calls are public ATS APIs and whatever SERP provider you
  configure.
- Your profile, job history, and application tracker stay in local
  SQLite at `data/jobhunter.db`.
- Company intel is cached locally for 30 days (from public sources).
- The dashboard binds to `0.0.0.0` so you can reach it from your phone —
  scoped to your local network + Tailscale tailnet. No port exposure
  to the public internet.

## Development

```bash
# Tests (minimal, focused on scoring edge cases)
python -m pytest tests/

# Rescore all jobs with current scorer (after config changes)
python -m src.main --rescore

# Discovery report (what got discovered, what got auto-added)
python -m src.main --discovery-report

# Regenerate screenshots against demo data (requires Playwright)
pip install playwright && playwright install chromium
python scripts/capture_screenshots.py
```

## Credits

Built with [Claude Code](https://claude.com/claude-code) during
parental leave, 2026. Architecture is mine; Claude wrote most of the
code.

## License

[MIT](LICENSE)
