# Screenshots

Live UI captures of the JobHunter dashboard, taken against the seeded
demo database (`demo/sample_jobs.json`). Generated with
`scripts/capture_demo_screenshots.py` (Playwright + Chromium,
1600×1000 @ 2× Retina).

## Screenshots

| # | File | What it shows |
|---|---|---|
| 01 | `01-dashboard-home.png` | **Dashboard** — relevant jobs counter, score distribution, jobs-by-source breakdown, top companies leaderboard |
| 02 | `02-jobs-browser-default.png` | **Job Browser** — sortable table with combined/score/fit columns, scope badges, status tracking |
| 03 | `03-jobs-fresh-filter.png` | **Fresh Postings** quick-filter — roles posted within the last 3 days |
| 04 | `04-gap-fit-breakdown-fpa-mismatch.png` | **Gap-fit breakdown** on an FP&A Manager role — demonstrates the sub-specialty gap detector: 🔴 "Primary sub-specialty gap: FP&A — Role's primary focus is FP&A... the user's strength is operations, not analysis". Fit 58 (Stretch) |
| 05 | `05-job-detail-ap-leader-100fit.png` | **Job detail** on an Accounts Payable Leader role — 100/100 fit with strong-match breakdown, AP/P2P scope classification, above-market salary intel |
| 07 | `07-application-tracker.png` | **Application Tracker** — Kanban pipeline (Saved / Applied / Interviewing / Offered / Rejected) |
| 08 | `08-salary-intelligence.png` | **Salary Intelligence** — market-rate estimate, salary distribution, salary by domain |
| 09 | `09-company-monitor.png` | **Company Monitor** — direct-API tracked + SerpAPI-monitored companies, filter by category + size |
| 10 | `10-weekly-report.png` | **Weekly Report** — top matches for the week, apply links |
| 11 | `11-source-health.png` | **Source Health** — 17 ATS sources with fetch-time averages and failure counts |

## Regenerating

```bash
# 1. Seed the demo database
python -m demo.load_demo

# 2. Start the dashboard (on port 8050)
python -m src.main --dashboard &

# 3. Capture
python scripts/capture_demo_screenshots.py
```

Note: the existing private repo has a `scripts/capture_screenshots.py`
variant that hardcodes specific real job titles; the public repo's
`capture_demo_screenshots.py` uses the demo company names and works
out-of-the-box.
