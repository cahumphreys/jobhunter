# Demo data

Ten hand-crafted sample jobs spanning the interesting cases:

- Pure AP (demo-001) — Strong fit, Tier 1 core domain
- Finance Transformation (demo-002) — Strong fit, Tier 1 aspirational
- **FP&A Manager (demo-003)** — High rank but **fit 58** due to Tier 4 FP&A sub-specialty gap
- Procurement Ops (demo-004) — Tier 2 cap at 85
- **Technical Accounting (demo-005)** — Fit 45, Tier 4 gap
- Head of Finance Ops (demo-006) — Dream role, fit 91
- Treasury Analyst (demo-007) — Fit 50, Tier 4 gap (-25 penalty)
- Finance Systems & AI (demo-008) — Strong Transformation/PMO
- Strategic Sourcing (demo-009) — Tier 3 adjacent, fit 62
- Shared Services Director (demo-010) — Strong Transformation fit

## Loading

```bash
# From the project root
python -m demo.load_demo
```

This upserts the 10 rows into `data/jobhunter.db`. Safe to re-run —
existing rows get refreshed, nothing duplicated.

## Regenerating

Edit `demo/sample_jobs.json` — it's plain JSON. Fields match the `jobs`
table schema defined in `src/database.py`.
