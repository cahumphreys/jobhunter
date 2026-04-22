# Configuration guide

JobHunter is driven entirely by YAML configs and a `.env` file. No CLI
flags needed for normal operation — edit the configs, run the pipeline.

## Files

| Path | Purpose | Example |
|---|---|---|
| `.env` | API keys, email address, webhook URLs | `.env.example` |
| `config/profile.yaml` | Target titles, keywords, tiers, experience profile | `config/profile.example.yaml` |
| `config/companies.yaml` | Companies with scrapeable ATS | `config/companies.example.yaml` |
| `config/additional_companies.yaml` | Companies on Workday/iCIMS/custom | `config/additional_companies.example.yaml` |
| `config/competitors.yaml` | Vertical seed list for discovery Strategy G | `config/competitors.example.yaml` |

On first run:

```bash
cp .env.example .env
cp config/profile.example.yaml             config/profile.yaml
cp config/companies.example.yaml           config/companies.yaml
cp config/additional_companies.example.yaml config/additional_companies.yaml
cp config/competitors.example.yaml         config/competitors.yaml
```

Then edit each to your taste. The examples are self-documenting — every
field has a comment explaining what it does and what values are legal.

## `.env` variables

```
# SerpAPI (primary SERP provider — falls back to SearchAPI / Serper)
SERPAPI_KEY=your_key_here
SEARCHAPI_KEY=your_key_here            # optional fallback
SERPER_KEY=your_key_here               # optional fallback
SERPAPI_MODE=development               # development | production
SERPAPI_MONTHLY_BUDGET=100             # query cap across all providers

# Email digest (optional)
GMAIL_ADDRESS=your_email@gmail.com
GMAIL_APP_PASSWORD=your_16_char_app_password

# Slack digest (optional)
SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...

# Mobile push (optional — https://ntfy.sh is free, self-hostable)
NTFY_TOPIC=your_unique_topic_name

# Dashboard binding
DASHBOARD_HOST=0.0.0.0
DASHBOARD_PORT=8050
```

Development mode: all SERP calls are blocked (cached responses only).
Use `SERPAPI_MODE=production` when you're ready to consume quota.

## `profile.yaml` deep dive

See `config/profile.example.yaml` — the inline comments walk through
every section. The short version:

- **`target_titles`**: Seed list of titles that describe your next role.
  Used for semantic similarity vs job descriptions.
- **`keywords.{high|medium|low}_weight`**: Free-text signals the scorer
  adds points for (+3 / +2 / +1).
- **`location.tier_{1|2|3}_*`**: +15 / +8 / -40 bonuses.
- **`filters.exclude_titles`**: Pass 0 instant-reject terms.
- **`role_fit.*`**: Title/description signal tiers for role match.
- **`domain.tier1_*` through `tier5_*`**: Domain classification tiers.
  The interesting part — each defines `title_signals` + `description_signals`
  and a point value.
- **`transformation_signals.{ai_automation|process_transformation}`**:
  Stackable bonuses (+3 / +2 each, capped).
- **`blocked_companies`**: Hard-reject list with explanation.
- **`salary.min_annual`**: Drop roles with a listed max below this.
- **`search_queries`**: SerpAPI Google Jobs queries. Rotated 2/day.
- **`experience_profile`**: Drives gap-fit scoring. See `docs/SCORING.md`.

## `companies.yaml` deep dive

Grouped by ATS platform. Each entry:

```yaml
greenhouse:
  - slug: "stripe"            # API slug
    name: "Stripe"            # display name (used in dashboard + dedup)
    category: "Fintech"       # free-form, drives dashboard category filter
```

iCIMS entries use `careers_domain` instead of `slug` (each iCIMS
customer has its own subdomain):

```yaml
icims:
  - careers_domain: "careers.rivian.com"
    name: "Rivian"
    category: "Climate Tech"
```

The discovery pipeline will auto-add new entries if you run
`--auto-expand`. You can also add entries manually; validate by
hitting the slug in the browser first (see `docs/PLATFORMS.md`).

## Typical setup time

- First-time config: ~30 minutes to fill out `profile.yaml` honestly.
- Company seed list: 5 minutes with the example (then let discovery grow it).
- API keys: 5 minutes for SerpAPI's free tier. Gmail app password ~10 minutes.

Total: under an hour to go from `git clone` to first real fetch.
