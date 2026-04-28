# Scoring methodology

JobHunter answers two questions per role:

1. **Rank** — *Do I want this job?* — 0-100
2. **Gap-fit** — *Am I qualified for this job?* — 0-100

They're computed independently and combined at read time
(`combined_score = 0.6·rank + 0.4·fit`).

## The five passes

Implemented in `src/matcher.py::score_jobs`. Each pass is a filter that
drops obvious misses before more expensive computation runs.

### Pass 0 — Instant reject
Title-only + blocked-list + hard-exclude keywords. Rejects ~50-70% of
raw jobs in <1 second on 20k rows. No description parse, no semantic
scoring, no LLM calls.

- Blocked companies (`config/profile.yaml → blocked_companies`)
- `filters.exclude_titles` exact match
- `role_fit.negative_title_keywords.hard_exclude` substring match
- `domain.tier5_non_finance.title_signals` → dropped if no Tier 1-3 signal

### Pass 1 — Title-only domain tier
For survivors of Pass 0, classify title against domain tiers:

| Tier | Example signals | Raw points |
|---|---|---:|
| `tier1_p2p` | "Procure-to-Pay", "AP Operations" | +25 (+5 w/ AP bonus) |
| `tier1b_te` | "Travel and Expense", "T&E" | +22 |
| `tier1c_o2c` | "Order to Cash", "Accounts Receivable" | +20 |
| `tier1d_payroll` | "Payroll Manager" | +18 |
| `tier2_transformation` | "Finance Transformation", "GBS" | +22 |
| `tier3_general_finance` | "Finance Manager", "Controller" | +8 |
| `tier4_adjacent` | "Sales Ops", "RevOps", "HR Ops" | -25 |
| `tier5_non_finance` | "Marketing Manager", "Product Manager" | -40 |
| `ambiguous` | no signal | 0 |

Early-exit: if post-Pass-1 score < 20, don't scan description.

### Pass 1.5 — Description scan
For ambiguous titles, scan the description for domain signals.
Re-classifies into the same tiers based on what the body text says.

### Pass 2 — Role fit + semantic + salary + deadline + gap-fit
For candidates (pre-semantic ≥ 40), the heavy lifting:

- **Role fit**: `role_fit.target_role_types` + description keyword scan
- **Semantic**: sentence-transformers cosine similarity vs. profile
  embedding (cached in `data/profile_embedding.npy`)
- **Salary**: JSON-LD + regex extraction; filter below `salary.min_annual`
- **Deadline**: "Apply by …" regex → `deadline_date`
- **Scope analysis**: `matcher.analyze_role_scope` classifies the role as
  one of: `ap_p2p_te`, `gl_controller`, `strategy`, `industrial`, `mixed`,
  `transformation_pmo`, `consulting`, `unknown`. Wrong-track scopes get
  heavy penalties (-15 to -30); `ap_p2p_te` strong match gets +15; new
  `consulting` track with finance-transformation signals gets +8.
- **Gap-fit**: see below

### Pass 3 — Enrichment
For score ≥ 60, attach company intel (cached 30 days) from public
sources. Lightweight — doesn't re-score.

## Gap-fit scoring

Implemented in `src/gap_fit.py::calculate_gap_fit`.

Base score: 75. Then add/subtract:

| Signal | Adjustment |
|---|---:|
| Years of experience match/exceed requirement | +5 / +2 / -5 / -10 |
| Tier 1 deep domain function ≥ 2 hits | +8 |
| Tier 1 deep function ≥ 1 hit | +5 |
| Tier 2 strong function match | +3 |
| Tier 3 adjacent function match | -3 |
| Systems match (expert / proficient / familiar) | +4 / +2 / +1 (cap +12) |
| Unknown system marked *required* | -8 |
| CPA / CMA / CIA / CFA required | -15 |
| MBA required | -12 |
| Management span meets requirement | +3 / +1 / -8 |
| Industry keyword match | +2 |
| Special experience signal match | +3 per (cap +12) |
| Former-employer bonus | +5 |
| Scope: `ap_p2p_te` strong match | +5 |
| Scope: `gl_controller` | -12 |
| Scope: `strategy` | -15 |
| Scope: `industrial` | -20 |
| Title-primary Tier 3/4 sub-specialty (pre-cap) | ceiling = 80 |
| Sub-specialty penalties | see below |

## Sub-specialty tiers (the honest-gap system)

Adjacent-but-different Finance sub-specialties require distinct
expertise. Detected from title hints + description signal density, with
an AP-ops disambiguator so operational procurement doesn't get flagged
as sourcing.

| Tier | What | Treatment |
|---|---|---|
| **1** — deepest | AP, Finance Transformation/PMO, GBS/GCC, RPA/AI automation | No adjustment (fit 85-100) |
| **2** — strong secondary | Procurement Ops, T&E Ops, AR Ops, Corporate Card | Fit **capped** at 80-85, no additive penalty |
| **3** — adjacent | Strategic Sourcing, Payroll, pure AR/Collections | -8 to -10 when primary |
| **4** — explicit gap | FP&A, Tech Accounting, Revenue Accounting, Treasury, Tax, Controllership, Commissions, M&A Finance, Internal Audit | -15 to -25 when primary |

### Primary vs secondary classification

- **Primary**: title hit OR ≥3 description signals — full penalty
- **Secondary**: 2 description signals — partial penalty
- **1 signal or none**: ignored (avoids dinging consulting firms that list every practice in their description)

### Cross-cutting rules

- **Procurement Operations primary suppresses Strategic Sourcing** —
  operations wins when both match.
- **AP-ops disambiguators** (`three-way match`, `invoice processing`,
  `vendor onboarding`, `supplier onboarding`, `intake-to-pay`, P2P ops,
  Tipalti, Bill.com, Coupa Pay, Zip) demote sourcing classifications
  back to procurement_operations.
- **Operational FP&A softener** — if FP&A signals appear alongside
  operational-metrics context (cycle time, unit cost, DPO, ops KPIs),
  the FP&A penalty drops from -20 to -10.
- **Title-primary cap** — Tier 3/4 title hits pre-cap the raw fit at 80
  before applying the penalty, so strong side-signals (systems, years,
  industry) can't mask the mismatch.

### Worked example: AP Manager vs FP&A Manager

Both titles share "Finance" surface keywords and similar seniority. The
example profile (`config/profile.example.yaml`) treats AP as deepest
domain (Tier 1) and FP&A as Tier 4 explicit gap. A live trace:

| Role | Tier 1 hits | Sub-specialty | Fit | Label |
|---|---|---|---:|---|
| Accounts Payable Manager | AP, P2P, three-way match, vendor onboarding | — | **100** | Strong fit |
| FP&A Manager | — | T4 FP&A primary (−20) | **52** | Reach |

**48-point separation on a single sub-specialty signal.** The
classifier doesn't care that they share "Manager" or "Finance" — the
sub-specialty branch reads the description, finds FP&A signals
(financial modeling, three-statement model, variance analysis,
forecasting), pre-caps the raw fit at 80, then applies the −20 penalty.
The output is honest: a role you'd *want* but aren't qualified for.

## Scoring labels

```
85-100   Strong fit
70-84    Good fit
55-69    Stretch fit
40-54    Reach
<40      Long shot
```

## Why two dimensions

A 100-rank / 60-fit role is "I want this but I'm a stretch candidate —
needs positioning."

A 60-rank / 100-fit role is "Perfect fit, but do I actually want it?"

Collapsing them into a single score hides the interesting cases.
