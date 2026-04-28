# Demo data

Ten hand-crafted sample jobs spanning the interesting cases — including
tracker statuses across the active pipeline, withdrawn, and rejected
buckets so the analytics page has something meaningful to render.

## Job list

| ID | Role | Tier signal | Status | Reason |
|---|---|---|---|---|
| 001 | AP Operations Sr Mgr  | T1 core domain          | applied      | — |
| 002 | Finance Transformation | T1 aspirational         | interviewing | — |
| 003 | FP&A Manager           | **T4 FP&A primary gap** | withdrew     | comp_too_low |
| 004 | Procurement Operations | T2 capped at 85         | screening    | — |
| 005 | Technical Accounting   | T4 explicit gap         | withdrew     | role_scope_mismatch |
| 006 | Head of Finance Ops    | T1 dream role           | saved        | — |
| 007 | Treasury Analyst       | T4 explicit gap         | rejected     | after_application |
| 008 | Finance Systems & AI   | T1 transformation       | saved        | — |
| 009 | Strategic Sourcing     | T3 adjacent             | withdrew     | comp_too_low |
| 010 | Shared Services Director | T1 transformation     | applied      | — |

That distribution makes the analytics page render:
- **Funnel** with non-zero counts at saved/applied/screening/interviewing
- **Why I withdrew** showing 2× comp_too_low, 1× role_scope_mismatch
- **Pattern alert** ("2 of 3 withdrawals were comp_too_low") fires
- **Why I was rejected** showing 1× after_application
- **Time in stage** populated from `status_updated_date`

## Loading

```bash
# From the project root
python -m demo.load_demo
```

This upserts the 10 rows into `data/jobhunter.db`. Safe to re-run —
existing rows get refreshed, nothing duplicated.

## Regenerating

Edit `demo/sample_jobs.json` — plain JSON. Fields match the `jobs`
table schema defined in `src/database.py`. Tracker fields
(`status`, `tracker_reason`, `tracker_notes`, `status_updated_date`)
are optional; omit them and the row defaults to `new`.

The reason vocabulary is enforced — `tracker_reason` must match a key
in `src/tracker_taxonomy.py::WITHDREW_REASONS` or `REJECTED_REASONS`
for the matching status, otherwise the row will load with `tracker_reason = NULL`.
