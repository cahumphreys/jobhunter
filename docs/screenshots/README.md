# Screenshots

Live UI captures of the JobHunter dashboard, taken against the seeded
demo database (`demo/sample_jobs.json`). Generated with
`scripts/capture_demo_screenshots.py` (Playwright + Chromium,
1600×1000 @ 2× Retina).

## Screenshots

| # | File | What it shows |
|---|---|---|
| 01 | `01-dashboard-home.png` | **Dashboard** — relevant jobs counter, score distribution, jobs-by-source breakdown, top companies leaderboard |
| 02 | `02-jobs-browser-default.png` | **Job Browser** — sortable table with combined/score/fit columns, scope badges, status tracking, default filter set to "Active pipeline only" |
| 03 | `03-jobs-fresh-filter.png` | **Fresh Postings** quick-filter — roles posted within the last 3 days |
| 04 | `04-gap-fit-breakdown-fpa-mismatch.png` | **Gap-fit breakdown** on an FP&A Manager role — demonstrates the sub-specialty gap detector: 🔴 "Primary sub-specialty gap: FP&A — Role's primary focus is FP&A... the user's strength is operations, not analysis". Fit 58 (Stretch) |
| 05 | `05-job-detail-ap-leader-100fit.png` | **Job detail** on an Accounts Payable Operations role — 96/95 fit with strong-match breakdown, AP/P2P scope classification, above-market salary intel |
| 07 | `07-application-tracker.png` | **Application Tracker (kanban v2)** — 6-column active pipeline (Saved → Applied → Screening → Interviewing → Offer → Accepted) plus an expanded Closed section with Withdrawn / Rejected / Monitoring / Not Interested. Reason tags ("Compensation below threshold", "Scope not the right fit") render directly on cards |
| 07b | `07b-pipeline-analytics.png` | **Pipeline Analytics** — funnel with conversion rates, "Why I withdrew" + "Why I was rejected" reason breakdowns with auto-pattern alerts ("2/3 withdrawals were 'Compensation below threshold'"), time-in-stage averages |
| 07c | `07c-job-detail-tracker-history.png` | **Job detail with tracker history** — withdrew status, reason, notes, and `status_updated_date` rendered in the modal |
| 08 | `08-salary-intelligence.png` | **Salary Intelligence** — market-rate estimate, salary distribution, salary by domain |
| 09 | `09-company-monitor.png` | **Company Monitor** — direct-API tracked + SerpAPI-monitored companies, filter by category + size |
| 10 | `10-weekly-report.png` | **Weekly Report** — top matches for the week, apply links |
| 11 | `11-source-health.png` | **Source Health** — 17 ATS sources with fetch-time averages and failure counts |

## Regenerating

```bash
# 1. Seed the demo database (includes varied tracker statuses + reasons)
python -m demo.load_demo

# 2. Start the dashboard (on port 8050)
python -m src.main --dashboard &

# 3. Capture
python scripts/capture_demo_screenshots.py
```
