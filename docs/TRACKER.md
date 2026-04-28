# Application tracker

The tracker is the human-curated layer over the scoring pipeline:
*which roles are you actually pursuing, and what happened to the ones
you stopped pursuing.* Two persistent fields on every job — `status`
and `tracker_reason` — drive both the kanban UI and the pipeline
analytics page.

## Status taxonomy

Single source of truth: `src/tracker_taxonomy.py`.

| Group | Statuses | Meaning |
|---|---|---|
| **Active pipeline** | `saved` → `applied` → `screening` → `interviewing` → `offer` → `accepted` | Default kanban view. Default Jobs-page filter ("Active pipeline only") shows these. |
| **Closed (your choice)** | `withdrew` | You pulled out. Reason required. |
| **Closed (company's choice)** | `rejected` | Company declined. Reason required. |
| **Passive** | `monitoring`, `not_interested` | Watching but not pursuing. |
| **System-managed** | `new`, `expired`, `skipped` | Set by the pipeline / link validator. Never appear in the kanban. |

The legacy `offered` value is normalized to `offer` on read for
backward-compat with old data.

## Reason vocabularies

Reasons are controlled-vocab. The API rejects (400) any reason not in
the matching status's set.

### `withdrew`
| Code | Meaning |
|---|---|
| `comp_too_low` | Compensation below threshold |
| `location_mismatch` | Relocation/remote constraint |
| `culture_concern` | Red flags during process |
| `better_offer` | Took another role |
| `role_scope_mismatch` | Scope not the right fit |
| `timing` | Not ready to move |
| `ethics` | Values/mission misalignment |
| `other` | Other (use `tracker_notes` for detail) |

### `rejected`
| Code | Meaning |
|---|---|
| `no_response` | Ghosted / no update |
| `after_application` | Rejected without interview |
| `after_screen` | Rejected after recruiter screen |
| `after_interview` | Rejected after later round |
| `role_paused` | Company paused / canceled the role |
| `internal_hire` | Filled internally |
| `other` | Other |

## Capturing a status change

Three entry points:

1. **Drag in the kanban.** Drag a card to a closed column →
   reason-modal opens → pick the reason + optional notes. Active-pipeline
   drops persist immediately with no modal.
2. **Status dropdown in the Jobs table or job detail modal.**
   Picking `withdrew`/`rejected` triggers an inline reason prompt
   (numbered list + free-text notes).
3. **API directly.**
   ```bash
   curl -sS -X POST http://localhost:8050/jobs/<job_id>/status \
     -H 'Content-Type: application/json' \
     -d '{"status":"withdrew","reason":"comp_too_low","notes":"…"}'
   ```

Every change writes `status_updated_date` (UTC ISO) so the time-in-stage
analytics works.

## Pipeline analytics

`/analytics/pipeline` (also exposed as JSON at
`/api/analytics/pipeline`) renders:

- **Funnel** — current count in each active stage with conversion rates
- **Why I withdrew / Why I was rejected** — bar charts over reason codes,
  with auto-pattern alerts when one reason hits ≥50% of closures
  *("3 of 5 withdrawals were 'Compensation below threshold' — consider
  raising target company tier or revisiting comp expectations.")*
- **Time in stage** — average days currently spent in each active stage
- **Stuck list** — anything in screening/interviewing/offer for ≥30 days

## Schema

Three columns on the `jobs` table (idempotent migration in
`src/database.py::_init_db`):

```sql
status                TEXT  -- one of the taxonomy keys
tracker_reason        TEXT  -- reason code (NULL for non-closed statuses)
tracker_notes         TEXT  -- free-text, optional
status_updated_date   TEXT  -- UTC "YYYY-MM-DD HH:MM:SS"
```

## Weekly report integration

The weekly digest now leads with a Pipeline Status card:

> **Active pipeline:** 2 saved, 2 applied, 1 screening, 1 interviewing
> **Closed this week:** 2 withdrew (comp too low, role scope mismatch), 1 rejected (no response)

with a pattern-alert banner when ≥3 of the last 5 withdrawals share a
reason.

## Adding a new status or reason

`src/tracker_taxonomy.py` is the only file you need to touch:

```python
ACTIVE_STATUSES = ("saved", "applied", "screening", ..., "your_new_status")

WITHDREW_REASONS = {
    ...
    "your_new_reason": "Human-readable label",
}
```

The kanban template, filter dropdowns, analytics page, and weekly
report all read from this module — no other code changes needed.
