"""
Company expansion tool — detects job board platforms for 250+ high-growth tech companies
and updates config/companies.yaml automatically.

Usage:
    python -m src.tools.expand_companies
"""

import os
import re
import time
import json
import logging
from datetime import datetime
from pathlib import Path

import requests
import yaml

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "companies.yaml"
REPORT_PATH = PROJECT_ROOT / "data" / "company_discovery_report.txt"

# ── Master company list by category ──

COMPANIES = {
    "AI/ML": [
        "Anthropic", "OpenAI", "Databricks", "Scale AI", "Weights & Biases",
        "Cohere", "Mistral", "Hugging Face", "Runway", "Jasper", "Stability AI",
        "Inflection", "Adept", "Character AI", "Perplexity", "Glean", "Writer",
        "Copy.ai", "Moveworks", "Tome", "Harvey AI", "EvenUp", "Casetext",
        "Sierra AI", "Aisera", "Observe AI", "Cresta", "Gong", "Abnormal Security",
        "Vectra AI", "Anyscale", "Together AI", "Covariant", "Shield AI",
        "Tempus AI", "Labelbox", "Snorkel AI", "Descript", "Synthesia",
    ],
    "Fintech": [
        "Stripe", "Plaid", "Ramp", "Brex", "Affirm", "Marqeta", "Chime",
        "SoFi", "Robinhood", "Block", "Coinbase", "Rippling", "Bill.com",
        "Tipalti", "Navan", "Melio", "Mercury", "Rho", "Puzzle", "Airwallex",
        "Wise", "Adyen", "Checkout.com", "Bolt Financial", "Pagaya", "Figure",
        "Earnin", "Dave", "MoneyLion", "Upgrade", "Plaid", "Square",
        "Pipe", "Sardine", "Unit", "Treasury Prime", "Column",
    ],
    "Enterprise SaaS": [
        "Figma", "Notion", "Airtable", "Canva", "Asana", "Monday.com", "Linear",
        "Amplitude", "Miro", "ClickUp", "Coda", "Loom", "Calendly", "DocuSign",
        "Zoom", "HubSpot", "Zendesk", "ServiceNow", "Workday", "Coupa",
        "Anaplan", "Zuora", "Chargebee", "Recurly", "Maxio", "Celonis",
        "UiPath", "Automation Anywhere", "Appian", "Pegasystems", "Boomi",
        "Confluent", "Elastic", "MongoDB", "Supabase", "PlanetScale",
        "Vercel", "Retool", "Postman", "GitLab", "Harness", "LaunchDarkly",
        "Split.io", "Contentful", "Sanity", "Algolia",
    ],
    "Cybersecurity": [
        "CrowdStrike", "Palo Alto Networks", "Zscaler", "SentinelOne", "Snyk",
        "Lacework", "Wiz", "Orca Security", "Cybereason", "Arctic Wolf",
        "Dragos", "Claroty", "Illumio", "Axonius", "Armis", "Tessian",
        "Material Security", "Drata", "Vanta", "Secureframe",
        "1Password", "Bitwarden", "Tailscale", "Netskope", "Recorded Future",
    ],
    "Infrastructure/Cloud": [
        "Cloudflare", "Snowflake", "HashiCorp", "Datadog", "New Relic",
        "Grafana Labs", "Temporal", "Pulumi", "Render", "Railway",
        "Fly.io", "DigitalOcean", "CoreWeave", "Lambda Labs",
        "Cockroach Labs", "Timescale", "ClickHouse", "StarTree",
        "Firebolt", "SingleStore", "Neon", "Materialize",
    ],
    "Consumer/Marketplace": [
        "Airbnb", "DoorDash", "Instacart", "Toast", "Faire", "StockX",
        "Whatnot", "Turo", "Rover", "TaskRabbit", "Thumbtack", "Nextdoor",
        "Reddit", "Discord", "Pinterest", "Snap", "Lyft", "Uber",
        "Spotify", "Duolingo", "Notion", "Calm", "Headspace",
    ],
    "HR/People Tech": [
        "Gusto", "Lattice", "Culture Amp", "Deel", "Remote.com", "Oyster",
        "Papaya Global", "BambooHR", "Justworks", "Personio", "HiBob",
        "Leapsome", "15Five", "Checkr", "Eightfold AI", "Phenom",
    ],
    "Climate Tech": [
        "Watershed", "Persefoni", "Patch", "Arcadia", "Aurora Solar",
        "Span.io", "Redwood Materials", "QuantumScape", "Form Energy",
        "Bloom Energy", "Pachama", "Crusoe Energy", "Sylvera",
        "Amperon", "Climate AI",
    ],
    "Supply Chain/Logistics": [
        "Flexport", "FourKites", "Project44", "Shippo", "ShipBob",
        "Samsara", "Motive", "Stord", "Bringg", "Flock Freight",
        "Loop Returns", "Narvar",
    ],
    "Health Tech": [
        "Benchling", "Tempus", "Color Health", "Ro", "Hims & Hers",
        "Noom", "Cityblock", "Devoted Health", "Oscar Health",
        "Collective Health", "Garner Health", "Cedar", "Veracyte",
        "Ginkgo Bioworks", "Verkada", "Carta", "Alto Pharmacy",
        "Flatiron Health", "Omada Health", "Virta Health",
    ],
    "Other High-Growth": [
        "Anduril", "SpaceX", "Palantir", "Wealthsimple", "Grammarly",
        "Webflow", "Bubble", "Zapier", "Make", "n8n", "Tines",
        "Fivetran", "dbt Labs", "Airbyte", "Census", "Hightouch",
        "Monte Carlo", "Atlan", "Alation", "Collibra",
    ],
}


def _slugify(name: str) -> list[str]:
    """Generate candidate slugs for a company name."""
    # Base slug: lowercase, alphanumeric only
    base = re.sub(r"[^a-z0-9]+", "", name.lower())
    hyphen = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")

    candidates = set()
    candidates.add(base)
    candidates.add(hyphen)

    # Remove common suffixes from name before slugifying
    for suffix in (".com", " ai", ".ai", " labs", " inc", " hq"):
        cleaned = name.lower().replace(suffix, "").strip()
        candidates.add(re.sub(r"[^a-z0-9]+", "", cleaned))
        candidates.add(re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-"))

    # Suffix variations
    for sfx in ("hq", "ai", "inc", "io", "labs", "app", "team", "careers",
                 "company"):
        candidates.add(base + sfx)
    candidates.add(base + "-ai")
    candidates.add(base + "-inc")

    # Prefix variations
    for pfx in ("fly", "go", "get", "use", "try", "the"):
        candidates.add(pfx + base)

    # Strip trailing suffixes to find root (e.g. "fireworksai" -> "fireworks")
    for sfx in ("inc", "io", "ai", "labs", "tech", "hq", "app"):
        stripped = re.sub(rf"{sfx}$", "", base)
        if stripped and stripped != base:
            candidates.add(stripped)

    # First word for multi-word names
    if " " in name:
        first_word = re.sub(r"[^a-z0-9]", "", name.split()[0].lower())
        if first_word:
            candidates.add(first_word)

    candidates.discard("")
    return list(candidates)


# ── Known slug overrides (companies with non-obvious slugs) ──
SLUG_OVERRIDES = {
    "Anthropic": ["anthropic"],
    "OpenAI": ["openai"],
    "Databricks": ["databricks"],
    "Scale AI": ["scaleai", "scale"],
    "Weights & Biases": ["wandb", "weights-biases"],
    "Hugging Face": ["huggingface", "hugging-face"],
    "Character AI": ["character", "characterai"],
    "Copy.ai": ["copyai", "copy-ai"],
    "Harvey AI": ["harvey"],
    "Observe AI": ["observeai", "observe-ai"],
    "Abnormal Security": ["abnormalsecurity", "abnormal-security"],
    "Vectra AI": ["vectra", "vectra-ai", "vectrai"],
    "Together AI": ["togetherai", "together-ai"],
    "Tempus AI": ["tempus"],
    "Climate AI": ["climate-ai", "climateai"],
    "Shield AI": ["shieldai", "shield-ai"],
    "Block": ["block", "squareup", "block-xyz"],
    "Bill.com": ["billcom", "bill"],
    "Bolt Financial": ["bolt", "bolt-financial"],
    "Monday.com": ["mondaycom", "monday"],
    "Palo Alto Networks": ["paboroaltonetworks", "paloaltonetworks"],
    "Grafana Labs": ["grafanalabs", "grafana-labs"],
    "Remote.com": ["remote", "remotecom", "remote-com"],
    "Span.io": ["span", "spanio"],
    "Hims & Hers": ["himsandhersinc", "hims"],
    "dbt Labs": ["dbtlabs", "dbt-labs"],
    "Cockroach Labs": ["cockroachlabs", "cockroach-labs"],
    "Split.io": ["split", "splitio"],
    "15Five": ["15five"],
    "1Password": ["1password"],
    "n8n": ["n8n", "n8nio"],
    "Fly.io": ["flyio", "fly"],
    "SoFi": ["sofi", "sofi-technologies"],
    "Checkout.com": ["checkoutcom", "checkout"],
    "Flatiron Health": ["flatironhealth", "flatiron-health"],
    "Ginkgo Bioworks": ["ginkgobioworks", "ginkgo-bioworks"],
    "Sierra AI": ["sierraai", "sierra"],
    "Stability AI": ["stability", "stabilityai", "stability-ai"],
    "Snorkel AI": ["snorkelai", "snorkel-ai"],
    "Eightfold AI": ["eightfold", "eightfoldai"],
    "Loop Returns": ["loopreturns", "loop-returns"],
    "Crusoe Energy": ["crusoeenergy", "crusoe-energy", "crusoe"],
    "Form Energy": ["formenergy", "form-energy"],
    "Aurora Solar": ["aurorasolar", "aurora-solar"],
    "Culture Amp": ["cultureamp", "culture-amp"],
    "Color Health": ["color", "colorhealth"],
    "Alto Pharmacy": ["altopharmacy", "alto-pharmacy", "alto"],
    "Omada Health": ["omadahealth", "omada-health"],
    "Virta Health": ["virtahealth", "virta-health"],
    "Oscar Health": ["oscarhealth", "oscar-health"],
    "Devoted Health": ["devotedhealth", "devoted-health"],
    "Garner Health": ["garnerhealth", "garner-health"],
    "Collective Health": ["collectivehealth", "collective-health"],
    "Redwood Materials": ["redwoodmaterials", "redwood-materials"],
    "Arctic Wolf": ["arcticwolf", "arctic-wolf"],
    "Orca Security": ["orcasecurity", "orca-security"],
    "Material Security": ["materialsecurity", "material-security"],
    "Recorded Future": ["recordedfuture", "recorded-future"],
    "Monte Carlo": ["montecarlodata", "monte-carlo"],
    "Flock Freight": ["flockfreight", "flock-freight"],
    "Papaya Global": ["papayaglobal", "papaya-global"],
    "Treasury Prime": ["treasuryprime", "treasury-prime"],
    "StarTree": ["startree"],
    "SingleStore": ["singlestore"],
}


def _get_slugs(name: str) -> list[str]:
    """Get slug candidates, preferring overrides."""
    if name in SLUG_OVERRIDES:
        return SLUG_OVERRIDES[name]
    return _slugify(name)


def _check_greenhouse(slug: str) -> dict | None:
    """Check if company uses Greenhouse."""
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    try:
        r = requests.get(url, timeout=10)
        if r.status_code == 200:
            data = r.json()
            jobs = data.get("jobs", [])
            if len(jobs) > 0:
                return {"platform": "greenhouse", "slug": slug, "jobs": len(jobs)}
    except Exception:
        pass
    return None


def _check_ashby(slug: str) -> dict | None:
    """Check if company uses Ashby."""
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    try:
        r = requests.get(url, timeout=10)
        if r.status_code == 200:
            data = r.json()
            jobs = data.get("jobs", [])
            if len(jobs) > 0:
                return {"platform": "ashby", "slug": slug, "jobs": len(jobs)}
    except Exception:
        pass
    return None


def _check_lever(slug: str) -> dict | None:
    """Check if company uses Lever."""
    url = f"https://api.lever.co/v0/postings/{slug}"
    try:
        r = requests.get(url, timeout=10)
        if r.status_code == 200:
            data = r.json()
            if isinstance(data, list) and len(data) > 0:
                return {"platform": "lever", "slug": slug, "jobs": len(data)}
    except Exception:
        pass
    return None


PLATFORM_CHECKERS = [
    ("greenhouse", _check_greenhouse),
    ("ashby", _check_ashby),
    ("lever", _check_lever),
]


def _discover_slug_from_search(company_name: str) -> dict | None:
    """Fallback: search SerpAPI for the company's job board URL."""
    api_key = os.environ.get("SERPAPI_KEY")
    if not api_key:
        return None

    import re as _re
    _patterns = [
        (_re.compile(r"boards\.greenhouse\.io/([a-z0-9_-]+)"), "greenhouse", _check_greenhouse),
        (_re.compile(r"jobs\.ashbyhq\.com/([a-z0-9_-]+)"), "ashby", _check_ashby),
        (_re.compile(r"jobs\.lever\.co/([a-z0-9_-]+)"), "lever", _check_lever),
    ]

    try:
        from serpapi import GoogleSearch
        search = GoogleSearch({
            "q": f"{company_name} careers greenhouse OR lever OR ashby jobs",
            "num": 10,
            "api_key": api_key,
        })
        results = search.get_dict()

        for result in results.get("organic_results", []):
            for field in ("link", "displayed_link"):
                text = result.get(field, "")
                if not text:
                    continue
                for pattern, platform, checker in _patterns:
                    match = pattern.search(text.lower())
                    if match:
                        slug = match.group(1)
                        checked = checker(slug)
                        if checked:
                            print(f"  Found via SerpAPI search: {platform}/{slug}")
                            return checked
    except Exception as e:
        print(f"  SerpAPI search failed: {e}")

    return None


def detect_platform(name: str) -> dict | None:
    """Try all platforms and slug variations for a company, with SerpAPI fallback."""
    slugs = _get_slugs(name)
    for slug in slugs:
        for platform_name, checker in PLATFORM_CHECKERS:
            result = checker(slug)
            if result:
                return result
            time.sleep(0.3)

    # Fallback: SerpAPI search
    return _discover_slug_from_search(name)


def run():
    # Deduplicate company list
    all_companies = {}
    for category, names in COMPANIES.items():
        for name in names:
            if name not in all_companies:
                all_companies[name] = category

    log.info(f"Starting company expansion: {len(all_companies)} unique companies across {len(COMPANIES)} categories")

    # Load existing config to preserve what we have
    with open(CONFIG_PATH) as f:
        existing = yaml.safe_load(f)

    existing_slugs = set()
    for platform in ("greenhouse", "ashby", "lever"):
        for entry in existing.get(platform) or []:
            existing_slugs.add(entry["slug"])

    log.info(f"Existing config has {len(existing_slugs)} companies")

    found = []
    not_found = []
    errors = []

    for i, (name, category) in enumerate(all_companies.items(), 1):
        log.info(f"[{i}/{len(all_companies)}] Checking {name} ({category})...")
        try:
            result = detect_platform(name)
            if result:
                result["name"] = name
                result["category"] = category
                found.append(result)
                log.info(f"  FOUND: {result['platform']} / {result['slug']} ({result['jobs']} jobs)")
            else:
                slugs_tried = _get_slugs(name)
                not_found.append({"name": name, "category": category, "slugs": slugs_tried})
                log.info(f"  NOT FOUND (tried {len(slugs_tried)} slugs)")
        except Exception as e:
            errors.append({"name": name, "category": category, "error": str(e)})
            log.error(f"  ERROR: {e}")

    # ── Build updated config ──
    new_config = {"greenhouse": [], "ashby": [], "lever": []}

    # Keep existing entries
    for platform in ("greenhouse", "ashby", "lever"):
        for entry in existing.get(platform) or []:
            new_config[platform].append(entry)

    # Add newly found companies (skip duplicates)
    added = []
    for item in found:
        if item["slug"] not in existing_slugs:
            new_config[item["platform"]].append({
                "slug": item["slug"],
                "name": item["name"],
            })
            added.append(item)
            existing_slugs.add(item["slug"])

    # Sort each platform's list by name
    for platform in new_config:
        new_config[platform].sort(key=lambda x: x["name"].lower())

    # Write updated config
    with open(CONFIG_PATH, "w") as f:
        yaml.dump(new_config, f, default_flow_style=False, sort_keys=False, allow_unicode=True)

    total_config = sum(len(v) for v in new_config.values())
    log.info(f"\nConfig updated: {total_config} companies total ({len(added)} new)")

    # ── Generate report ──
    report_lines = []
    report_lines.append(f"Company Discovery Report — {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    report_lines.append("=" * 70)
    report_lines.append("")

    report_lines.append(f"Companies scanned:   {len(all_companies)}")
    report_lines.append(f"Found on job boards: {len(found)}")
    report_lines.append(f"Not found:           {len(not_found)}")
    report_lines.append(f"Errors:              {len(errors)}")
    report_lines.append(f"Newly added:         {len(added)}")
    report_lines.append("")

    # Platform breakdown
    by_platform = {}
    for item in found:
        by_platform.setdefault(item["platform"], []).append(item)

    report_lines.append("── Platform Breakdown ──")
    total_jobs = 0
    for platform in ("greenhouse", "ashby", "lever"):
        items = by_platform.get(platform, [])
        jobs = sum(i["jobs"] for i in items)
        total_jobs += jobs
        report_lines.append(f"  {platform:12s}: {len(items):3d} companies, {jobs:,d} jobs")
    report_lines.append(f"  {'TOTAL':12s}: {len(found):3d} companies, {total_jobs:,d} jobs")
    report_lines.append("")

    # Found list
    report_lines.append("── FOUND Companies ──")
    for item in sorted(found, key=lambda x: (-x["jobs"], x["name"])):
        new_flag = " [NEW]" if item["slug"] not in {e["slug"] for p in existing.values() if p for e in p} else ""
        report_lines.append(f"  {item['name']:35s} {item['platform']:12s} {item['slug']:30s} {item['jobs']:5d} jobs{new_flag}")
    report_lines.append("")

    # Not found list
    report_lines.append("── NOT FOUND Companies ──")
    report_lines.append("  (likely use Workday, iCIMS, Taleo, or custom career sites)")
    for item in sorted(not_found, key=lambda x: x["name"]):
        report_lines.append(f"  {item['name']:35s} ({item['category']})")
    report_lines.append("")

    if errors:
        report_lines.append("── ERRORS ──")
        for item in errors:
            report_lines.append(f"  {item['name']:35s} {item['error']}")
        report_lines.append("")

    # Newly added
    report_lines.append("── Newly Added to Config ──")
    for item in sorted(added, key=lambda x: x["name"]):
        report_lines.append(f"  {item['name']:35s} {item['platform']:12s} {item['slug']}")
    report_lines.append("")

    report_lines.append(f"Config file: {CONFIG_PATH}")
    report_lines.append(f"Total companies in config: {total_config}")

    report_text = "\n".join(report_lines)
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(report_text)
    log.info(f"Report saved to {REPORT_PATH}")

    # Print summary
    print("\n" + report_text)


if __name__ == "__main__":
    run()
