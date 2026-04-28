# Company discovery

Public job boards have a long tail of small-to-medium companies that
don't show up in generic job aggregators. JobHunter's discovery pipeline
proposes new companies to probe each night, tries them against the
13-platform ATS matrix, and adds the hits to `config/companies.yaml`
(or `additional_companies.yaml` for Workday/iCIMS/custom careers sites).

## The 9 strategies

All strategies return a list of `(name, candidate_slugs)` proposals.
`src/company_discovery.py::detect_platform` then probes each candidate
against every ATS endpoint with a small slug cache to avoid hammering.

| ID | Strategy | What it does | API cost |
|---|---|---|---|
| **A** | **Known-slug probe** | Try the exact `name` as a slug on every platform | Free (public APIs) |
| **B** | **Name normalization** | Strip "Inc/LLC", lowercase, hyphenate, try variants | Free |
| **C** | **BuiltIn scrape** | Scrape builtin.com industry pages, extract company names, probe | Free (web scrape) |
| **D** | **BuiltIn salary pages** | Salary-disclosure pages often list employers with slug hints | Free |
| **E** | **VC portfolio mining** | Walk portfolio pages from top VCs (a16z, Sequoia, etc.) | Free |
| **F** | **Climate-tech list scrape** | ClimateTechList.com category pages | Free |
| **G** | **Vertical competitor mining** | Use `config/competitors.yaml` seed list as neighbor expansion | Free |
| **H** | **Stealth scan** | Brute-force slug permutations for verified-working company names | Free |
| **I** | **ClimateTechList JSON** | Parses embedded JSON on ClimateTechList for full company data | Free |

Zero SerpAPI calls are required — all strategies rely on public ATS
endpoints and web scraping of open pages.

## Running discovery

```bash
# All strategies (A-I), zero API cost
python -m src.main --discover-all

# Just the quick ones (A + B)
python -m src.main --discover

# BuiltIn specifically
python -m src.main --discover-builtin

# VC portfolio mining
python -m src.main --discover-vcs

# Report: what's been discovered and what's been added
python -m src.main --discovery-report

# Auto-add: discover + add qualifying hits to config
python -m src.main --auto-expand
```

## Auto-add policy

A discovered company gets added if **all** hold:

- At least one ATS slug probe returned ≥ 1 open role
- The company isn't already in `companies.yaml` or the inactive list
- The name isn't on `blocked_companies`

Otherwise it's logged to `data/company_discovery_report.txt` for
manual review (some proposals are legitimately junk — e.g. stealth
defense-tech companies you don't want to track).

## Adding a new strategy

```python
# src/company_discovery.py

def strategy_j_my_thing(db) -> list[dict]:
    """Short description."""
    known = _load_config_companies()
    known_slugs = _load_config_slugs()
    discoveries = []

    for candidate_name in my_source_of_names():
        if candidate_name.lower() in known:
            continue
        platform_result = detect_platform(candidate_name, db=db)
        if platform_result:
            platform, slug = platform_result
            discoveries.append({
                "name": candidate_name,
                "platform": platform,
                "slug": slug,
                "strategy": "j_my_thing",
                "category": "Unknown",
            })
            save_discovered_company(db, candidate_name, platform, slug, "j_my_thing")

    return discoveries


# Register in strategy_map at the bottom of the file:
strategy_map = {
    "a": ("Known-slug probe", strategy_a_known_slug),
    # ...
    "j": ("My new strategy", strategy_j_my_thing),
}
```

## Tracked companies — what scale to expect

The original author's working tree, after ~4 months of running daily
with the discovery loop turned on, tracks **350 companies**: ~250 via
scrapeable ATS adapters (Greenhouse, Ashby, Lever, etc.) and ~100 via
SerpAPI site-scoped queries against Workday, iCIMS, and custom careers
sites. That's enough to match 8-15k open roles per fetch.

Most of those 350 entries got there through targeted manual probing
(running `detect_platform()` on a candidate name and adding the hit to
the YAML) rather than the auto-add path. The auto-add path is
conservative by design — it only flips `added_to_config = 1` when the
proposed company has at least one open role at score ≥ threshold and
isn't on the inactive shelf. The right model: **discovery surfaces
candidates, you decide which ones to keep.**
