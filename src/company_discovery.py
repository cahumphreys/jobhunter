"""
Company discovery — multi-strategy engine to find and add new companies.

Growth loop: discover companies → detect their job boards → auto-add to config
→ find more jobs from them directly.

Strategies (ordered by cost):
  A: Mine existing SerpAPI cache/DB results for company names (zero API calls)
  B: Probe Greenhouse/Ashby/Lever APIs with generated slugs (zero API calls)
  C: Scrape BuiltIn finance/fintech company lists (zero API calls)
  D: Mine company mentions from high-scoring job descriptions (zero API calls)
  E: Scrape VC portfolio pages, slug match first, SerpAPI fallback (mostly free)
"""

import logging
import os
import re
import time
from pathlib import Path

import requests
import yaml

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent
COMPANIES_PATH = PROJECT_ROOT / "config" / "companies.yaml"

PLATFORMS = {
    # JSON API sources (fast, reliable — probe first)
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "lever": "https://api.lever.co/v0/postings/{slug}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings",
    "recruitee": "https://{slug}.recruitee.com/api/offers",
    "workable": "https://apply.workable.com/api/v3/accounts/{slug}/jobs",
    # HTML/RSS sources (slower — probe after API sources)
    "teamtailor": "https://{slug}.teamtailor.com/jobs.rss",
    "rippling": "https://ats.rippling.com/en-US/{slug}/jobs",
    "pinpoint": "https://{slug}.pinpointhq.com/postings",
    "breezyhr": "https://{slug}.breezy.hr/json",
    "jazzhr": "https://{slug}.applytojob.com/apply",
    "jobvite": "https://jobs.jobvite.com/{slug}",
    # iCIMS — uses custom career domains, not slug-based discovery
    # Detection is URL-pattern only (careers.*.com/api/jobs)
}

# URL patterns to extract slugs from search results
_BOARD_URL_PATTERNS = [
    # Greenhouse
    (re.compile(r"boards\.greenhouse\.io/([a-z0-9_-]+)"), "greenhouse"),
    (re.compile(r"boards-api\.greenhouse\.io/v1/boards/([a-z0-9_-]+)"), "greenhouse"),
    (re.compile(r"job-boards\.greenhouse\.io/([a-z0-9_-]+)"), "greenhouse"),
    # Ashby (case-insensitive — Ashby slugs can have mixed case)
    (re.compile(r"jobs\.ashbyhq\.com/([a-zA-Z0-9_.-]+)"), "ashby"),
    (re.compile(r"api\.ashbyhq\.com/posting-api/job-board/([a-zA-Z0-9_.-]+)"), "ashby"),
    # Lever
    (re.compile(r"jobs\.lever\.co/([a-z0-9_-]+)"), "lever"),
    (re.compile(r"api\.lever\.co/v0/postings/([a-z0-9_-]+)"), "lever"),
    # Pinpoint
    (re.compile(r"([a-z0-9_-]+)\.pinpointhq\.com"), "pinpoint"),
    # Workable
    (re.compile(r"apply\.workable\.com/([a-z0-9_-]+)"), "workable"),
    # SmartRecruiters
    (re.compile(r"careers\.smartrecruiters\.com/([a-zA-Z0-9_-]+)"), "smartrecruiters"),
    (re.compile(r"api\.smartrecruiters\.com/v1/companies/([a-zA-Z0-9_-]+)"), "smartrecruiters"),
    # Recruitee
    (re.compile(r"([a-z0-9_-]+)\.recruitee\.com"), "recruitee"),
    # Teamtailor
    (re.compile(r"([a-z0-9_-]+)\.teamtailor\.com"), "teamtailor"),
    # Rippling
    (re.compile(r"ats\.rippling\.com/(?:en-US/)?([a-z0-9_-]+)"), "rippling"),
    # BreezyHR
    (re.compile(r"([a-z0-9_-]+)\.breezy\.hr"), "breezyhr"),
    # JazzHR
    (re.compile(r"([a-z0-9_-]+)\.applytojob\.com"), "jazzhr"),
    # Jobvite
    (re.compile(r"jobs\.jobvite\.com/([a-z0-9_-]+)"), "jobvite"),
    # iCIMS (custom career domains — capture the full domain as "slug")
    (re.compile(r"(careers\.[a-z0-9_-]+\.(?:com|tech|io))/jobs"), "icims"),
    (re.compile(r"(careers\.[a-z0-9_-]+\.(?:com|tech|io))/search"), "icims"),
]

# Cache for SerpAPI-based slug lookups (persists within a session)
_serpapi_slug_cache: dict[str, tuple[str, str] | None] = {}


# ── Helpers ──


def _load_config_companies() -> set[str]:
    """Return set of all company names already in companies.yaml (lowercased)."""
    with open(COMPANIES_PATH) as f:
        config = yaml.safe_load(f)

    names = set()
    for platform in PLATFORMS:
        for entry in config.get(platform) or []:
            names.add(entry["name"].lower())
    # Also include icims (not in PLATFORMS since it doesn't use slug-based probing)
    for entry in config.get("icims") or []:
        names.add(entry["name"].lower())
    return names


def _load_config_slugs() -> set[str]:
    """Return set of all slugs already in companies.yaml."""
    with open(COMPANIES_PATH) as f:
        config = yaml.safe_load(f)

    slugs = set()
    for platform in PLATFORMS:
        for entry in config.get(platform) or []:
            slugs.add(entry["slug"])
    return slugs


def _generate_slugs(company_name: str) -> list[str]:
    """Generate candidate slugs from a company name."""
    # Base: lowercase, strip non-alphanumeric
    base = re.sub(r"[^a-z0-9]", "", company_name.lower())
    # Hyphenated: lowercase, replace spaces/special with hyphens
    hyphenated = re.sub(r"[^a-z0-9]+", "-", company_name.lower()).strip("-")

    slugs = [base, hyphenated]

    # Original name with spaces — some platforms (Ashby) use spaced slugs
    # e.g., "Tools for Humanity" → slug "Tools for Humanity" (URL-encoded in requests)
    if " " in company_name:
        slugs.append(company_name)  # exact name with spaces

    # Common suffix variations
    if not base.endswith("hq"):
        slugs.append(base + "hq")
    for suffix in ("ai", "-ai", "inc", "-inc", "io", "labs", "app", "team",
                    "careers", "company"):
        slugs.append(base + suffix)

    # Common prefix variations
    for prefix in ("fly", "go", "get", "use", "try", "the"):
        slugs.append(prefix + base)

    # Without common suffixes (e.g. "fireworksai" -> "fireworks")
    for suffix in ("inc", "io", "ai", "labs", "tech", "hq", "app"):
        stripped = re.sub(rf"{suffix}$", "", base)
        if stripped and stripped != base:
            slugs.append(stripped)

    # First word for multi-word names
    if " " in company_name:
        first_word = company_name.split()[0].lower()
        first_word_clean = re.sub(r"[^a-z0-9]", "", first_word)
        if first_word_clean and first_word_clean != base:
            slugs.append(first_word_clean)

    # Case variants for Ashby (slugs can be case-sensitive)
    # Title case of first word: "distyl" -> "Distyl"
    if " " in company_name:
        first_word_title = company_name.split()[0]
        first_word_title_clean = re.sub(r"[^a-zA-Z0-9]", "", first_word_title)
        if first_word_title_clean:
            slugs.append(first_word_title_clean)
    # Original name stripped of spaces/special chars (preserving case)
    original_case = re.sub(r"[^a-zA-Z0-9]", "", company_name)
    if original_case:
        slugs.append(original_case)
    # Title-cased base: "distyl" -> "Distyl"
    if base:
        slugs.append(base.capitalize())

    # Dedupe preserving order, remove empty
    return list(dict.fromkeys(s for s in slugs if s))


def _check_platform(slug: str, platform: str, db=None, company_name: str = "") -> bool:
    """Check if a slug is valid on a given platform. Uses slug cache if available."""
    # Check cache first
    if db and company_name:
        cached = db.check_slug_cache(company_name, slug, platform)
        if cached is not None:
            return cached == "valid"

    from urllib.parse import quote
    # URL-encode the slug for platforms that may use spaces (e.g., Ashby)
    encoded_slug = quote(slug, safe="")
    url = PLATFORMS[platform].format(slug=encoded_slug)
    try:
        ua = {"User-Agent": "JobHunter/1.0 (personal job search tool)"}
        # Platform-specific validation
        if platform == "pinpoint":
            resp = requests.get(url, timeout=5, headers=ua)
            valid = resp.status_code == 200 and len(resp.json().get("data", [])) > 0
        elif platform == "workable":
            resp = requests.post(url, json={"query": "", "location": [], "department": [], "worktype": [], "remote": []},
                                 headers={"Content-Type": "application/json", **ua}, timeout=5)
            data = resp.json() if resp.status_code == 200 else {}
            valid = data.get("total", 0) > 0
        elif platform == "smartrecruiters":
            resp = requests.get(url, timeout=5, headers=ua)
            data = resp.json() if resp.status_code == 200 else {}
            valid = data.get("totalFound", 0) > 0
        elif platform == "recruitee":
            resp = requests.get(url, timeout=5, headers=ua)
            valid = resp.status_code == 200
        elif platform == "teamtailor":
            resp = requests.get(url, timeout=5, headers=ua, allow_redirects=True)
            valid = resp.status_code == 200 and "<item>" in resp.text
        elif platform == "breezyhr":
            resp = requests.get(url, timeout=5, headers=ua)
            valid = resp.status_code == 200
        elif platform == "jazzhr":
            resp = requests.get(url, timeout=5, headers=ua, allow_redirects=True)
            valid = resp.status_code == 200 and "info.jazzhr.com" not in resp.url
        elif platform == "rippling":
            resp = requests.get(url, timeout=5, headers=ua)
            valid = resp.status_code == 200 and "__NEXT_DATA__" in resp.text
        elif platform == "jobvite":
            resp = requests.get(url, timeout=5, headers=ua, allow_redirects=True)
            valid = resp.status_code == 200 and "invalid=1" not in resp.url
        else:
            resp = requests.head(url, timeout=5, allow_redirects=True)
            if resp.status_code == 200:
                valid = True
            elif resp.status_code == 405:
                resp = requests.get(url, timeout=5)
                valid = resp.status_code == 200
            else:
                valid = False
    except (requests.ConnectionError, requests.Timeout):
        valid = False
    except Exception:
        valid = False

    # Cache result
    if db and company_name:
        db.save_slug_cache(company_name, slug, platform, "valid" if valid else "invalid")

    return valid


def detect_platform(company_name: str, db=None) -> tuple[str, str] | None:
    """
    Try to detect which job board platform a company uses.

    Strategy:
    1. Try generated slug variations against all platforms (cached)
    2. If all fail, search via SerpAPI for the company's career page

    Returns (platform, slug) if found, else None.
    """
    slugs = _generate_slugs(company_name)

    for slug in slugs[:8]:  # limit to top 8 most likely slugs
        for platform in PLATFORMS:
            if _check_platform(slug, platform, db=db, company_name=company_name):
                logger.info(f"Discovery: {company_name} -> {platform}/{slug}")
                return (platform, slug)
            time.sleep(0.15)  # rate limit

    # Fallback: SerpAPI-based search
    result = discover_slug_from_search(company_name, db=db)
    if result:
        return result

    return None


def discover_slug_from_search(company_name: str, db=None) -> tuple[str, str] | None:
    """
    Search for a company's job board slug via SERP web search (with provider fallback).

    Uses the unified SERP provider chain: SerpAPI -> SearchAPI.io -> Serper.dev.
    Budget-conscious: only called when slug generation fails. Results
    are cached for the session and each call counts toward provider budgets.

    Returns (platform, slug) if found, else None.
    """
    name_lower = company_name.lower()
    if name_lower in _serpapi_slug_cache:
        return _serpapi_slug_cache[name_lower]

    from src.serpapi_budget import is_production
    from src.serp_providers import search_web

    if not is_production():
        logger.debug(f"Discovery search: skipping {company_name} (development mode)")
        _serpapi_slug_cache[name_lower] = None
        return None

    # Try multiple search queries
    queries = [
        f"{company_name} careers greenhouse jobs",
        f"{company_name} jobs.lever.co OR jobs.ashbyhq.com",
    ]

    for query in queries:
        try:
            # Budget checking and call recording handled inside search_web()
            result = search_web(query, db=db, num=10, query_type="discovery")
            if result is None:
                logger.warning(f"Discovery search: all providers failed for {company_name}")
                break

            # Scan all result URLs and snippets for board patterns
            for organic in result.organic:
                for field in ("link", "displayed_link", "snippet"):
                    text = organic.get(field, "")
                    if not text:
                        continue
                    for pattern, platform in _BOARD_URL_PATTERNS:
                        match = pattern.search(text) or pattern.search(text.lower())
                        if match:
                            slug = match.group(1)
                            if _check_platform(slug, platform, db=db, company_name=company_name):
                                logger.info(
                                    f"Discovery search: {company_name} -> {platform}/{slug} "
                                    f"(found via {result.provider})"
                                )
                                _serpapi_slug_cache[name_lower] = (platform, slug)
                                return (platform, slug)

            time.sleep(0.5)

        except Exception as e:
            logger.warning(f"Discovery search failed for {company_name}: {e}")
            break

    _serpapi_slug_cache[name_lower] = None
    return None


# ══════════════════════════════════════════════════════════════════
# Strategy A: Mine existing SerpAPI results from DB
# ══════════════════════════════════════════════════════════════════

def strategy_a_mine_db_results(db) -> list[dict]:
    """
    Extract company names from jobs found via SerpAPI (google_jobs source).
    These are companies that appeared in search results but may not have
    their own board monitored.

    Zero API calls — just reads the database.
    """
    known = _load_config_companies()
    known_slugs = _load_config_slugs()
    cur = db.conn.cursor()

    # Get companies from ALL sources (not just google_jobs) with decent scores
    rows = cur.execute(
        """SELECT company, COUNT(*) as cnt, MAX(score) as top, MIN(title) as sample_title
           FROM jobs
           WHERE company IS NOT NULL AND company != ''
           GROUP BY company
           HAVING top >= 40
           ORDER BY top DESC"""
    ).fetchall()

    # Filter candidates first
    candidates = []
    for row in rows:
        company = row["company"]
        if company.lower() in known:
            continue
        existing = cur.execute(
            "SELECT id FROM discovered_companies WHERE company_name = ?",
            (company,),
        ).fetchone()
        if existing:
            continue
        if len(company) > 60 or not re.match(r'^[A-Za-z0-9 .&,\'-]+$', company):
            continue
        candidates.append(row)

    logger.info(f"Strategy A: {len(candidates)} unknown companies to check")

    discoveries = []
    for i, row in enumerate(candidates):
        company = row["company"]
        logger.debug(f"  Strategy A: [{i+1}/{len(candidates)}] checking {company}")

        result = detect_platform(company, db=db)
        platform = result[0] if result else None
        slug = result[1] if result else None

        # Don't add if slug already in config
        if slug and slug in known_slugs:
            continue

        db.save_discovered_company(
            company_name=company,
            slug=slug,
            platform=platform,
            source_job_title=row["sample_title"],
            discovery_source="strategy_a_serpapi_mining",
            slug_detection_method="slug_generation" if result else "",
            relevant_job_count=row["cnt"],
        )

        if result:
            discoveries.append({
                "company": company,
                "platform": platform,
                "slug": slug,
                "best_score": row["top"],
                "source": "strategy_a",
            })
            logger.info(f"  Strategy A: {company} -> {platform}/{slug} (score: {row['top']})")

    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy B: Greenhouse/Ashby/Lever API crawl
# ══════════════════════════════════════════════════════════════════

def strategy_b_board_crawl(db) -> list[dict]:
    """
    Probe Greenhouse/Ashby/Lever APIs with slugs generated from companies
    in the database that aren't yet monitored.

    Zero API calls (just HTTP probes against job board APIs).
    """
    known = _load_config_companies()
    known_slugs = _load_config_slugs()
    cur = db.conn.cursor()

    # Get all distinct companies from DB, not just SerpAPI ones
    rows = cur.execute(
        """SELECT company, COUNT(*) as cnt, MAX(score) as top, MIN(title) as sample_title
           FROM jobs
           WHERE company IS NOT NULL AND company != ''
           GROUP BY company
           HAVING top >= 30
           ORDER BY top DESC"""
    ).fetchall()

    discoveries = []
    checked = 0
    for row in rows:
        company = row["company"]
        if company.lower() in known:
            continue

        # Skip already-discovered companies with a board
        existing = cur.execute(
            "SELECT id, platform FROM discovered_companies WHERE company_name = ?",
            (company,),
        ).fetchone()
        if existing and existing["platform"]:
            continue

        # Skip garbage names
        if len(company) > 60 or not re.match(r'^[A-Za-z0-9 .&,\'-]+$', company):
            continue

        checked += 1
        if checked > 50:  # limit per run to avoid excessive probing
            break

        result = detect_platform(company, db=db)
        platform = result[0] if result else None
        slug = result[1] if result else None

        if slug and slug in known_slugs:
            continue

        if result:
            db.save_discovered_company(
                company_name=company,
                slug=slug,
                platform=platform,
                source_job_title=row["sample_title"],
                discovery_source="strategy_b_board_crawl",
                slug_detection_method="slug_generation",
                relevant_job_count=row["cnt"],
            )
            discoveries.append({
                "company": company,
                "platform": platform,
                "slug": slug,
                "best_score": row["top"],
                "source": "strategy_b",
            })
            logger.info(f"  Strategy B: {company} -> {platform}/{slug} (score: {row['top']})")

    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy C: BuiltIn category scraping
# ══════════════════════════════════════════════════════════════════

# BuiltIn category URLs for finance/fintech companies
_BUILTIN_URLS = [
    "https://builtin.com/companies/type/fintech-companies",
    "https://builtin.com/companies/type/finance-companies",
    "https://builtin.com/companies/type/artificial-intelligence-companies",
]

_COMPANY_NAME_PATTERN = re.compile(
    r'data-company-name="([^"]+)"'
    r'|class="company-title[^"]*"[^>]*>([^<]+)<'
    r'|"name"\s*:\s*"([^"]+)"',
    re.IGNORECASE,
)


def strategy_c_builtin_scrape(db) -> list[dict]:
    """
    Scrape BuiltIn finance/fintech/AI company lists for new companies.
    Try slug pattern matching for each discovered company.

    Zero API calls (just HTTP scraping of BuiltIn pages).
    """
    known = _load_config_companies()
    known_slugs = _load_config_slugs()

    all_companies = set()
    for url in _BUILTIN_URLS:
        try:
            resp = requests.get(url, timeout=10, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
            })
            if resp.status_code != 200:
                logger.debug(f"Strategy C: {url} returned {resp.status_code}")
                continue

            # Extract company names from page
            for match in _COMPANY_NAME_PATTERN.finditer(resp.text):
                name = match.group(1) or match.group(2) or match.group(3)
                if name:
                    name = name.strip()
                    if 3 <= len(name) <= 50:
                        all_companies.add(name)

            time.sleep(1)  # be polite
        except Exception as e:
            logger.debug(f"Strategy C: failed to scrape {url}: {e}")

    if not all_companies:
        logger.info("Strategy C: no companies found from BuiltIn pages")
        return []

    logger.info(f"Strategy C: found {len(all_companies)} companies from BuiltIn")

    discoveries = []
    cur = db.conn.cursor()
    for company in all_companies:
        if company.lower() in known:
            continue

        # Skip already-discovered
        existing = cur.execute(
            "SELECT id, platform FROM discovered_companies WHERE company_name = ?",
            (company,),
        ).fetchone()
        if existing and existing["platform"]:
            continue

        result = detect_platform(company, db=db)
        if not result:
            continue

        platform, slug = result
        if slug in known_slugs:
            continue

        db.save_discovered_company(
            company_name=company,
            slug=slug,
            platform=platform,
            source_job_title="(BuiltIn listing)",
            discovery_source="strategy_c_builtin",
            slug_detection_method="slug_generation",
        )
        discoveries.append({
            "company": company,
            "platform": platform,
            "slug": slug,
            "best_score": 0,
            "source": "strategy_c",
        })
        logger.info(f"  Strategy C: {company} -> {platform}/{slug}")

    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy D: Job description cross-references
# ══════════════════════════════════════════════════════════════════

# Patterns that indicate a company mention in job descriptions
_COMPANY_MENTION_PATTERNS = [
    # Original patterns
    re.compile(r"(?:partner(?:ing|ed|s)? with|work(?:ing|ed|s)? (?:with|alongside)|clients? (?:include|like|such as))\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)*)", re.IGNORECASE),
    re.compile(r"(?:companies like|such as|including)\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)*)", re.IGNORECASE),
    # "Previously at {Company}" / "experience at {Company}"
    re.compile(r"(?:previously at|experience at|worked at|coming from|alumni of)\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)*)", re.IGNORECASE),
    # "Companies like X, Y, Z" / "organizations like"
    re.compile(r"(?:companies (?:like|such as|including)|organizations (?:like|such as))\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)*)", re.IGNORECASE),
    # "Our customers include X"
    re.compile(r"(?:customers? include|serving (?:companies|customers|clients) (?:like|such as|including))\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)*)", re.IGNORECASE),
    # "Backed by {VC}"
    re.compile(r"(?:backed by|funded by|investors include|supported by)\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)*)", re.IGNORECASE),
    # Tool/system mentions — companies making tools that appear in requirements
    re.compile(r"(?:experience with|proficiency in|knowledge of|familiar with)\s+([A-Z][A-Za-z0-9]+(?:\s+[A-Z][A-Za-z0-9]+)?)\b", re.IGNORECASE),
    # "Join X, Y, Z and other leading companies"
    re.compile(r"(?:join|alongside)\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)+)", re.IGNORECASE),
    # "Founded by alumni of X"
    re.compile(r"(?:founded by (?:former |ex-)?(?:employees|team members|alumni) (?:of|from))\s+([A-Z][A-Za-z0-9. ]+)", re.IGNORECASE),
    # Competitor/peer mentions
    re.compile(r"(?:competing with|alternative to|compared to|similar to)\s+([A-Z][A-Za-z0-9. ]+(?:,\s*[A-Z][A-Za-z0-9. ]+)*)", re.IGNORECASE),
]

# Map tool/product names to the company that makes them
_TOOL_TO_COMPANY = {
    "rillet": "Rillet",
    "coupa": "Coupa",
    "netsuite": "Oracle NetSuite",
    "workday": "Workday",
    "zuora": "Zuora",
    "brex": "Brex",
    "airbase": "Airbase",
    "navan": "Navan",
    "ramp": "Ramp",
    "bill.com": "BILL",
    "tipalti": "Tipalti",
    "stampli": "Stampli",
    "sage intacct": "Sage Intacct",
    "anaplan": "Anaplan",
    "adaptive planning": "Workday Adaptive",
    "concur": "SAP Concur",
    "expensify": "Expensify",
    "stripe": "Stripe",
    "adyen": "Adyen",
    "plaid": "Plaid",
    "modern treasury": "Modern Treasury",
    "carta": "Carta",
    "rippling": "Rippling",
    "deel": "Deel",
    "gusto": "Gusto",
}

# Well-known tech companies for direct name matching in descriptions
_NOTABLE_COMPANIES = {
    "Stripe", "Plaid", "Ramp", "Brex", "Mercury", "Rillet", "Airbase",
    "Modern Treasury", "Carta", "Gusto", "Rippling", "Deel", "Remote.com",
    "Navan", "Coupa", "Tipalti", "Stampli", "Zuora", "Chargebee",
    "Paddle", "Adyen", "Checkout.com", "Square", "Toast", "Marqeta",
    "Moloco", "Fireworks AI", "Distyl AI", "Scale AI", "Anthropic",
    "OpenAI", "Mistral", "Cohere", "Databricks", "Snowflake",
    "Palantir", "Zipline", "Flexport", "Samsara", "Aurora",
    "Figma", "Canva", "Notion", "Airtable", "Coda",
    "Vercel", "Supabase", "PlanetScale", "Neon",
    "Cloudflare", "Fastly", "Datadog", "Grafana",
    "HashiCorp", "Confluent", "Elastic", "MongoDB",
    "CrowdStrike", "SentinelOne", "Snyk", "Wiz", "Orca",
    "Abnormal Security", "Material Security",
    "inDrive", "Lyft", "DoorDash", "Instacart", "Uber",
    "Coinbase", "Kraken", "Gemini", "Circle",
    "Abridge", "Tempus", "Oscar Health", "Ro",
    "Faire", "Whatnot", "Poshmark",
    "Loom", "Calendly", "Typeform",
}

# Pre-compiled regex patterns for notable companies (word-boundary, case-insensitive)
_NOTABLE_COMPANY_PATTERNS = {
    name: re.compile(r"\b" + re.escape(name) + r"\b", re.IGNORECASE)
    for name in _NOTABLE_COMPANIES
}


def _mine_tool_mentions(descriptions: list[tuple[str, str]]) -> dict[str, int]:
    """Scan job descriptions for tool names from _TOOL_TO_COMPANY.

    Args:
        descriptions: list of (description_text, posting_company) tuples.

    Returns:
        dict mapping canonical company name to mention count.
    """
    results: dict[str, int] = {}
    for desc, posting_company in descriptions:
        desc_lower = desc.lower()
        for tool_name, company_name in _TOOL_TO_COMPANY.items():
            if company_name.lower() == posting_company.lower():
                continue
            if tool_name in desc_lower:
                results[company_name] = results.get(company_name, 0) + 1
    return results


def _mine_notable_company_mentions(descriptions: list[tuple[str, str]]) -> dict[str, int]:
    """Scan job descriptions for well-known company names.

    Args:
        descriptions: list of (description_text, posting_company) tuples.

    Returns:
        dict mapping company name to mention count.
    """
    results: dict[str, int] = {}
    for desc, posting_company in descriptions:
        for name, pattern in _NOTABLE_COMPANY_PATTERNS.items():
            if name.lower() == posting_company.lower():
                continue
            if pattern.search(desc):
                results[name] = results.get(name, 0) + 1
    return results


def strategy_d_description_mining(db) -> list[dict]:
    """
    Mine company mentions from high-scoring job descriptions.
    Companies mentioned as partners/clients of 60+ scoring jobs are worth monitoring.

    Zero API calls — just text mining of existing job descriptions.
    """
    known = _load_config_companies()
    known_slugs = _load_config_slugs()
    cur = db.conn.cursor()

    rows = cur.execute(
        """SELECT description, company FROM jobs
           WHERE score >= 60 AND description IS NOT NULL AND description != ''"""
    ).fetchall()

    # Build list of (description, posting_company) tuples for helper functions
    desc_tuples = [(row["description"], row["company"]) for row in rows]

    mentioned_companies = {}
    for desc, posting_company in desc_tuples:
        for pattern in _COMPANY_MENTION_PATTERNS:
            for match in pattern.finditer(desc):
                names_str = match.group(1)
                # Split on commas and "and"
                names = re.split(r',\s*|\s+and\s+', names_str)
                for name in names:
                    name = name.strip().rstrip('.')
                    if len(name) < 3 or len(name) > 40:
                        continue
                    if name.lower() == posting_company.lower():
                        continue
                    if name.lower() in known:
                        continue
                    mentioned_companies[name] = mentioned_companies.get(name, 0) + 1

    # Merge in tool-name mentions (tool name -> maker company)
    tool_mentions = _mine_tool_mentions(desc_tuples)
    for company_name, count in tool_mentions.items():
        if company_name.lower() in known:
            continue
        mentioned_companies[company_name] = mentioned_companies.get(company_name, 0) + count

    # Merge in notable-company direct name matches
    notable_mentions = _mine_notable_company_mentions(desc_tuples)
    for company_name, count in notable_mentions.items():
        if company_name.lower() in known:
            continue
        mentioned_companies[company_name] = mentioned_companies.get(company_name, 0) + count

    if not mentioned_companies:
        logger.info("Strategy D: no new company mentions found in descriptions")
        return []

    # Filter out common false positives (generic words that aren't companies)
    _false_positive_words = {
        "cross", "legal", "job", "remote", "hybrid", "senior", "junior",
        "lead", "manager", "director", "analyst", "experience", "knowledge",
        "proficiency", "skills", "data", "finance", "operations", "team",
        "global", "systems", "process", "business", "support", "management",
        "project", "accounting", "audit", "risk", "compliance", "tax",
        "budget", "revenue", "cost", "vendor", "payment", "invoice",
        "technical", "software", "cloud", "platform", "tools", "solutions",
        "general", "advanced", "professional", "strategic", "strong",
        "excellent", "preferred", "required", "minimum", "years",
        "travel", "office", "city", "state", "company", "position",
        "ability", "track", "record", "strong", "working",
        # Location/geography
        "san francisco", "new york", "los angeles", "chicago", "boston",
        "seattle", "austin", "denver", "orlando", "london", "berlin",
        # Generic industry terms
        "retail", "industrial", "healthcare", "education", "energy",
        "insurance", "consulting", "technology", "engineering",
        # Other false positives found in practice
        "you", "world", "ruby", "talent acquisition", "supply chain",
        "sage", "torch", "click", "golden",
    }
    mentioned_companies = {
        name: count for name, count in mentioned_companies.items()
        if name.lower() not in _false_positive_words and len(name) >= 3
        and not name.replace(" ", "").isdigit()  # filter "1 - 10" etc.
    }

    # Sort by mention count, probe top candidates
    sorted_mentions = sorted(mentioned_companies.items(), key=lambda x: -x[1])
    logger.info(f"Strategy D: found {len(sorted_mentions)} company mentions in descriptions")

    discoveries = []
    for company, mention_count in sorted_mentions[:30]:  # limit probing
        existing = cur.execute(
            "SELECT id, platform FROM discovered_companies WHERE company_name = ?",
            (company,),
        ).fetchone()
        if existing and existing["platform"]:
            continue

        result = detect_platform(company, db=db)
        if not result:
            continue

        platform, slug = result
        if slug in known_slugs:
            continue

        db.save_discovered_company(
            company_name=company,
            slug=slug,
            platform=platform,
            source_job_title=f"(mentioned in {mention_count} descriptions)",
            discovery_source="strategy_d_description_mining",
            slug_detection_method="slug_generation",
            relevant_job_count=mention_count,
        )
        discoveries.append({
            "company": company,
            "platform": platform,
            "slug": slug,
            "best_score": 0,
            "source": "strategy_d",
            "mentions": mention_count,
        })
        logger.info(f"  Strategy D: {company} -> {platform}/{slug} ({mention_count} mentions)")

    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy E: VC portfolio mining
# ══════════════════════════════════════════════════════════════════

# Top VC portfolio pages (mostly JSON/structured data)
_VC_PORTFOLIO_URLS = [
    ("a16z", "https://a16z.com/portfolio/"),
    ("sequoia", "https://www.sequoiacap.com/our-companies/"),
    ("greylock", "https://greylock.com/portfolio/"),
    ("benchmark", "https://www.benchmark.com/portfolio/"),
    ("lightspeed", "https://lsvp.com/portfolio/"),
    ("general_catalyst", "https://www.generalcatalyst.com/portfolio"),
    ("insight_partners", "https://www.insightpartners.com/portfolio/"),
    ("khosla", "https://www.khoslaventures.com/portfolio/"),
    ("index_ventures", "https://www.indexventures.com/companies/"),
    ("accel", "https://www.accel.com/portfolio"),
    ("tiger_global", "https://www.tigerglobal.com/portfolio"),
    ("coatue", "https://www.coatue.com/portfolio"),
]

_VC_COMPANY_PATTERN = re.compile(
    r'"company(?:Name|_name)?"\s*:\s*"([^"]+)"'
    r'|class="portfolio[^"]*company[^"]*"[^>]*>([^<]+)<'
    r'|<h[23][^>]*class="[^"]*company[^"]*"[^>]*>([^<]+)<'
    r'|"name"\s*:\s*"([^"]{3,40})"',
    re.IGNORECASE,
)


def strategy_e_vc_portfolio(db) -> list[dict]:
    """
    Scrape VC portfolio pages for company names, try slug detection.
    Falls back to SerpAPI for high-value candidates (within budget).

    Mostly free — slug probes are HTTP, SerpAPI only as fallback.
    """
    known = _load_config_companies()
    known_slugs = _load_config_slugs()

    all_companies = set()
    for vc_name, url in _VC_PORTFOLIO_URLS:
        try:
            resp = requests.get(url, timeout=10, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
            })
            if resp.status_code != 200:
                logger.debug(f"Strategy E: {vc_name} returned {resp.status_code}")
                continue

            for match in _VC_COMPANY_PATTERN.finditer(resp.text):
                name = match.group(1) or match.group(2) or match.group(3) or match.group(4)
                if name:
                    name = name.strip()
                    if 3 <= len(name) <= 50 and not name.startswith('http'):
                        all_companies.add(name)

            time.sleep(1)
        except Exception as e:
            logger.debug(f"Strategy E: failed to scrape {vc_name}: {e}")

    if not all_companies:
        logger.info("Strategy E: no companies found from VC portfolios")
        return []

    logger.info(f"Strategy E: found {len(all_companies)} companies from VC portfolios")

    discoveries = []
    cur = db.conn.cursor()
    checked = 0
    for company in all_companies:
        if company.lower() in known:
            continue

        existing = cur.execute(
            "SELECT id, platform FROM discovered_companies WHERE company_name = ?",
            (company,),
        ).fetchone()
        if existing and existing["platform"]:
            continue

        checked += 1
        if checked > 40:  # limit probing per run
            break

        result = detect_platform(company, db=db)
        if not result:
            continue

        platform, slug = result
        if slug in known_slugs:
            continue

        db.save_discovered_company(
            company_name=company,
            slug=slug,
            platform=platform,
            source_job_title="(VC portfolio)",
            discovery_source="strategy_e_vc_portfolio",
            slug_detection_method="slug_generation",
        )
        discoveries.append({
            "company": company,
            "platform": platform,
            "slug": slug,
            "best_score": 0,
            "source": "strategy_e",
        })
        logger.info(f"  Strategy E: {company} -> {platform}/{slug}")

    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy F: Competitor discovery
# ══════════════════════════════════════════════════════════════════

_COMPETITOR_WEEKLY_BUDGET = 3


def strategy_f_competitors(db) -> list[dict]:
    """
    Find competitors of companies with high-scoring Finance roles.
    If Stripe has a Finance Ops role, Adyen/Checkout.com/Square likely do too.

    Uses SerpProvider.search_web() — only runs in production mode.
    Limited to 3 competitor searches per week.
    """
    from src.serp_providers import search_web, _is_production

    known = _load_config_companies()
    known_slugs = _load_config_slugs()
    cur = db.conn.cursor()

    rows = cur.execute("""
        SELECT company, MAX(score) as top_score FROM jobs
        WHERE score >= 65
        GROUP BY company
        ORDER BY top_score DESC
        LIMIT 20
    """).fetchall()
    high_value_companies = [r["company"] for r in rows]

    if not high_value_companies:
        logger.info("Strategy F: no high-value companies to find competitors for")
        return []

    # Check weekly budget
    try:
        week_searches = cur.execute("""
            SELECT COUNT(*) FROM discovery_effectiveness
            WHERE strategy = 'strategy_f' AND run_date >= date('now', '-7 days')
        """).fetchone()
        searches_this_week = week_searches[0] if week_searches else 0
    except Exception:
        searches_this_week = 0

    remaining_budget = max(0, _COMPETITOR_WEEKLY_BUDGET - searches_this_week)
    if remaining_budget <= 0:
        logger.info("Strategy F: weekly competitor search budget exhausted")
        return []

    if not _is_production():
        logger.info(f"Strategy F: development mode — would search competitors of "
                     f"{', '.join(high_value_companies[:5])} (skipping)")
        return []

    discoveries = []
    searches_used = 0

    for company in high_value_companies:
        if searches_used >= remaining_budget:
            break

        already_searched = cur.execute("""
            SELECT COUNT(*) FROM discovered_companies
            WHERE discovery_source = 'strategy_f_competitors'
              AND source_job_title LIKE ?
              AND discovered_date >= date('now', '-30 days')
        """, (f'%(competitor of {company})%',)).fetchone()[0]
        if already_searched:
            continue

        query = f"{company} competitors alternatives"
        logger.info(f"Strategy F: searching competitors of {company}")

        try:
            result = search_web(query, db=db, num=5, query_type="discovery")
            searches_used += 1
            if result is None:
                continue

            competitor_names = set()
            for organic in result.organic[:5]:
                snippet = organic.get("snippet", "")
                title_text = organic.get("title", "")
                text = f"{title_text} {snippet}"
                for m in re.finditer(r'\b([A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+)?)\b', text):
                    name = m.group(1).strip()
                    skip_words = {"The", "This", "That", "With", "From", "About",
                                  "Best", "Top", "Most", "More", "Some", "Any",
                                  "How", "What", "When", "Where", "Why", "Who",
                                  "Here", "There", "Also", "Just", "Even", "Still",
                                  "Get", "See", "All", "New", "Our", "Your"}
                    if 3 <= len(name) <= 30 and name.lower() not in known and name not in skip_words:
                        competitor_names.add(name)

            for comp_name in list(competitor_names)[:10]:
                existing = cur.execute(
                    "SELECT id FROM discovered_companies WHERE LOWER(company_name) = LOWER(?)",
                    (comp_name,),
                ).fetchone()
                if existing:
                    continue

                plat_result = detect_platform(comp_name, db=db)
                if not plat_result:
                    continue

                platform, slug = plat_result
                if slug in known_slugs:
                    continue

                db.save_discovered_company(
                    company_name=comp_name,
                    slug=slug,
                    platform=platform,
                    source_job_title=f"(competitor of {company})",
                    discovery_source="strategy_f_competitors",
                    slug_detection_method="slug_generation",
                )
                discoveries.append({
                    "company": comp_name,
                    "platform": platform,
                    "slug": slug,
                    "best_score": 0,
                    "source": "strategy_f",
                    "competitor_of": company,
                })
                logger.info(f"  Strategy F: {comp_name} -> {platform}/{slug} (competitor of {company})")

        except Exception as e:
            logger.warning(f"Strategy F: competitor search for {company} failed: {e}")

    logger.info(f"Strategy F: {len(discoveries)} competitors found, {searches_used} SERP calls used")
    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy G: Competitor seed list probing (free — from config)
# ══════════════════════════════════════════════════════════════════

COMPETITORS_PATH = PROJECT_ROOT / "config" / "competitors.yaml"


def strategy_g_competitor_seeds(db) -> list[dict]:
    """
    Probe job board slugs from the competitor seed list (config/competitors.yaml).
    Zero API calls — just HTTP probes against known ATS platforms.
    Runs on any new seed additions immediately.
    """
    if not COMPETITORS_PATH.exists():
        logger.info("Strategy G: no competitors.yaml found")
        return []

    with open(COMPETITORS_PATH) as f:
        seed_config = yaml.safe_load(f) or {}

    known = _load_config_companies()
    known_slugs = _load_config_slugs()
    cur = db.conn.cursor()

    discoveries = []
    all_seeds = []
    for vertical, companies in (seed_config.get("verticals") or {}).items():
        for entry in companies or []:
            all_seeds.append((vertical, entry))

    logger.info(f"Strategy G: {len(all_seeds)} seed companies across "
                f"{len(seed_config.get('verticals', {}))} verticals")

    for vertical, entry in all_seeds:
        name = entry.get("name", "")
        slug = entry.get("slug", "")
        platform = entry.get("platform", "")

        if not name or not slug or not platform:
            continue

        # Skip already in config
        if name.lower() in known or slug in known_slugs:
            continue

        # Skip already discovered with a board
        existing = cur.execute(
            "SELECT id, platform FROM discovered_companies WHERE company_name = ?",
            (name,),
        ).fetchone()
        if existing and existing["platform"]:
            continue

        # Probe the specific slug/platform combo (single targeted probe)
        if platform in PLATFORMS:
            valid = _check_platform(slug, platform, db=db, company_name=name)
            if valid:
                db.save_discovered_company(
                    company_name=name,
                    slug=slug,
                    platform=platform,
                    source_job_title=f"(seed: {vertical})",
                    discovery_source="strategy_g_competitor_seeds",
                    slug_detection_method="manual_seed",
                )
                discoveries.append({
                    "company": name,
                    "platform": platform,
                    "slug": slug,
                    "best_score": 0,
                    "source": "strategy_g",
                    "vertical": vertical,
                })
                logger.info(f"  Strategy G: {name} -> {platform}/{slug} (seed: {vertical})")
            time.sleep(0.15)

    logger.info(f"Strategy G: {len(discoveries)} new companies confirmed from seed list")
    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy H: Stealth company scanning
# ══════════════════════════════════════════════════════════════════

_STEALTH_SLUGS = [
    # "stealth" prefix variants
    "stealthhc", "stealthai", "stealthfintech", "stealthstartup",
    "stealth-startup", "stealth-company", "stealthco",
    "stealthventurecapitalfirm", "stealth-health", "stealth-finance",
    "stealth-mode", "stealthmode", "stealthtech",
    # "confidential" variants
    "confidential", "confidentialcompany", "confidential-company",
    # Generic stealth names
    "newco", "projectx", "unnamed", "tbd",
    "secret-startup", "secretstartup", "hiddencompany",
]


def strategy_h_stealth_scan(db) -> list[dict]:
    """
    Scan known stealth slug patterns on Ashby for hidden companies
    with finance-relevant job postings.

    Zero SERP calls — just Ashby API probes.
    """
    from src.title_filter import is_potentially_relevant

    known_slugs = _load_config_slugs()
    cur = db.conn.cursor()

    discoveries = []
    probed = 0
    for slug in _STEALTH_SLUGS:
        if slug in known_slugs:
            continue

        # Check if we already discovered this stealth board
        existing = cur.execute(
            "SELECT id FROM discovered_companies WHERE slug = ? AND platform = 'ashby'",
            (slug,),
        ).fetchone()
        if existing:
            continue

        probed += 1
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
        try:
            resp = requests.get(url, timeout=8, headers={
                "User-Agent": "JobHunter/1.0 (personal job search tool)"
            })
            if resp.status_code != 200:
                continue

            jobs = resp.json().get("jobs", [])
            if not jobs:
                continue

            # Check if any jobs are finance-relevant
            relevant_titles = [j["title"] for j in jobs if is_potentially_relevant(j.get("title", ""))]
            total_jobs = len(jobs)

            if relevant_titles:
                stealth_name = f"Stealth ({slug})"
                db.save_discovered_company(
                    company_name=stealth_name,
                    slug=slug,
                    platform="ashby",
                    source_job_title=relevant_titles[0],
                    discovery_source="strategy_h_stealth_scan",
                    slug_detection_method="stealth_probe",
                    relevant_job_count=len(relevant_titles),
                )
                discoveries.append({
                    "company": stealth_name,
                    "platform": "ashby",
                    "slug": slug,
                    "best_score": 0,
                    "source": "strategy_h",
                    "total_jobs": total_jobs,
                    "relevant_jobs": len(relevant_titles),
                })
                logger.info(
                    f"  Strategy H: found stealth board '{slug}' with {total_jobs} jobs, "
                    f"{len(relevant_titles)} finance-relevant ({', '.join(relevant_titles[:3])})"
                )

            time.sleep(0.3)
        except Exception as e:
            logger.debug(f"Strategy H: failed to probe '{slug}': {e}")

    logger.info(f"Strategy H: probed {probed} stealth slugs, {len(discoveries)} with relevant jobs")
    return discoveries


# ══════════════════════════════════════════════════════════════════
# Strategy I: ClimateTechList company scraping
# ══════════════════════════════════════════════════════════════════

# ClimateTechList is a curated job board / directory specifically for
# climate tech companies. We don't pull jobs from it — we just scrape the
# company list and feed names into the slug-detection pipeline.
_CLIMATETECHLIST_URLS = [
    "https://www.climatetechlist.com/companies",
    "https://www.climatetechlist.com/jobs",
]

# Match any anchor pointing to a /company/<slug> path. ClimateTechList
# uses Next.js dynamic routes; the visible link text is the company
# display name. Use a forgiving regex that tolerates both formats and
# arbitrary class names so a small layout change won't silently break it.
_CTL_COMPANY_LINK_PATTERN = re.compile(
    r'<a[^>]+href="/company/[^"]+"[^>]*>([^<]+)</a>',
    re.IGNORECASE,
)
# Fallback: extract company names from JSON blobs embedded in the page
# (Next.js __NEXT_DATA__ payload) — tolerant of either "name" or "companyName".
_CTL_JSON_PATTERN = re.compile(
    r'"(?:companyName|name)"\s*:\s*"([^"]{2,60})"'
)


def strategy_i_climate_tech_list(db) -> list[dict]:
    """
    Scrape ClimateTechList for climate tech company names, then run them
    through the slug-detection pipeline. Companies that resolve to a
    scrapeable ATS are saved with category="Climate Tech" so auto-add
    routes them correctly.

    Zero API calls — just HTML scraping + ATS slug probes.
    """
    known = _load_config_companies()
    known_slugs = _load_config_slugs()

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }

    all_companies: set[str] = set()
    for url in _CLIMATETECHLIST_URLS:
        try:
            resp = requests.get(url, timeout=15, headers=headers)
            if resp.status_code != 200:
                logger.debug(f"Strategy I: {url} returned {resp.status_code}")
                continue

            html = resp.text
            # Pass 1: anchor extraction
            for match in _CTL_COMPANY_LINK_PATTERN.finditer(html):
                name = match.group(1).strip()
                if 2 <= len(name) <= 60:
                    all_companies.add(name)

            # Pass 2: JSON fallback (tolerates layout changes)
            if len(all_companies) < 20:
                for match in _CTL_JSON_PATTERN.finditer(html):
                    name = match.group(1).strip()
                    # Skip generic JSON keys masquerading as names
                    if 2 <= len(name) <= 60 and not name.startswith(("http", "/", "#")):
                        all_companies.add(name)

            time.sleep(1)  # be polite
        except Exception as e:
            logger.debug(f"Strategy I: failed to scrape {url}: {e}")

    # Filter obvious junk
    junk_words = {
        "companies", "jobs", "home", "about", "contact", "blog", "login",
        "sign up", "signup", "sign in", "menu", "search", "filter",
        "all", "view", "more", "next", "previous", "page", "loading",
        "climate tech", "see all", "show more", "load more",
    }
    all_companies = {
        c for c in all_companies
        if c.lower() not in junk_words
        and not c.lower().startswith(("the ", "a "))
    }

    if not all_companies:
        logger.info("Strategy I: no companies scraped from ClimateTechList")
        return []

    logger.info(f"Strategy I: scraped {len(all_companies)} companies from ClimateTechList")

    discoveries = []
    cur = db.conn.cursor()
    checked = 0
    for company in sorted(all_companies):
        if company.lower() in known:
            continue

        existing = cur.execute(
            "SELECT id, platform FROM discovered_companies WHERE company_name = ?",
            (company,),
        ).fetchone()
        if existing and existing["platform"]:
            continue

        checked += 1
        if checked > 60:  # bound per-run probe count
            break

        result = detect_platform(company, db=db)
        if not result:
            # Still save the name so we don't re-scan it next run
            db.save_discovered_company(
                company_name=company,
                slug=None,
                platform=None,
                source_job_title="(ClimateTechList directory)",
                discovery_source="strategy_i_climatetechlist",
                slug_detection_method="",
            )
            continue

        platform, slug = result
        if slug in known_slugs:
            continue

        db.save_discovered_company(
            company_name=company,
            slug=slug,
            platform=platform,
            source_job_title="(ClimateTechList directory)",
            discovery_source="strategy_i_climatetechlist",
            slug_detection_method="slug_generation",
        )
        discoveries.append({
            "company": company,
            "platform": platform,
            "slug": slug,
            "best_score": 0,
            "source": "strategy_i",
            "category": "Climate Tech",
        })
        logger.info(f"  Strategy I: {company} -> {platform}/{slug}")

    logger.info(f"Strategy I: probed {checked}, found {len(discoveries)} climate tech boards")
    return discoveries


# ══════════════════════════════════════════════════════════════════
# Orchestrator
# ══════════════════════════════════════════════════════════════════

def run_all_discoveries(db, strategies: list[str] | None = None) -> dict:
    """
    Run all (or selected) discovery strategies and return summary.

    Args:
        db: Database instance
        strategies: Optional list of strategy letters to run, e.g. ["a", "b"]
                    If None, runs all strategies.

    Returns dict with per-strategy results and totals.
    """
    strategy_map = {
        "a": ("SerpAPI Result Mining", strategy_a_mine_db_results),
        "b": ("Board API Crawl", strategy_b_board_crawl),
        "c": ("BuiltIn Scraping", strategy_c_builtin_scrape),
        "d": ("Description Mining", strategy_d_description_mining),
        "e": ("VC Portfolio Mining", strategy_e_vc_portfolio),
        "f": ("Competitor Discovery", strategy_f_competitors),
        "g": ("Competitor Seed Probing", strategy_g_competitor_seeds),
        "h": ("Stealth Company Scan", strategy_h_stealth_scan),
        "i": ("ClimateTechList Scrape", strategy_i_climate_tech_list),
    }

    if strategies is None:
        strategies = list(strategy_map.keys())
    else:
        strategies = [s.lower() for s in strategies]

    results = {}
    total_discovered = 0

    for key in strategies:
        if key not in strategy_map:
            logger.warning(f"Unknown discovery strategy: {key}")
            continue

        name, func = strategy_map[key]
        logger.info(f"Running Strategy {key.upper()}: {name}")
        start_time = time.time()
        try:
            discoveries = func(db)
            elapsed = time.time() - start_time
            results[key] = {
                "name": name,
                "discoveries": discoveries,
                "count": len(discoveries),
            }
            total_discovered += len(discoveries)
            logger.info(f"  Strategy {key.upper()}: {len(discoveries)} new companies with boards")

            # Record effectiveness metrics
            try:
                db.record_discovery_run(
                    strategy=f"strategy_{key}",
                    companies_scanned=0,
                    new_found=len(discoveries),
                    boards=sum(1 for d in discoveries if d.get('platform')),
                    roles=sum(1 for d in discoveries if d.get('best_score', 0) >= 40),
                    auto_added=0,
                    serp_calls=0,
                    run_time=elapsed,
                )
            except Exception as me:
                logger.warning(f"  Failed to record metrics for strategy {key}: {me}")
        except Exception as e:
            elapsed = time.time() - start_time
            logger.error(f"  Strategy {key.upper()} failed: {e}")
            results[key] = {"name": name, "discoveries": [], "count": 0, "error": str(e)}
            try:
                db.record_discovery_run(
                    strategy=f"strategy_{key}",
                    companies_scanned=0,
                    new_found=0,
                    boards=0,
                    roles=0,
                    auto_added=0,
                    serp_calls=0,
                    run_time=elapsed,
                )
            except Exception:
                pass

    return {
        "strategies": results,
        "total_discovered": total_discovered,
    }


# ══════════════════════════════════════════════════════════════════
# Legacy API (used by main.py --discover / --auto-expand)
# ══════════════════════════════════════════════════════════════════

def discover_companies(db) -> list[dict]:
    """
    Find companies from recent jobs that aren't in companies.yaml.
    Runs free strategies: A, B, D, G (zero API calls).

    Returns list of discovery dicts.
    """
    result = run_all_discoveries(db, strategies=["a", "b", "d", "g", "h"])
    all_discoveries = []
    for key, data in result["strategies"].items():
        all_discoveries.extend(data.get("discoveries", []))
    return all_discoveries


def auto_add_companies(db, min_score: int = 50) -> list[dict]:
    """
    Auto-add discovered companies with valid boards to companies.yaml.

    Multi-criteria: adds a company if it has a valid board AND any of:
      - Has a job with score >= min_score (legacy rule)
      - Has 5+ total jobs in the database
      - Was mentioned in 3+ other companies' job descriptions
      - Is in our _NOTABLE_COMPANIES set
      - Was found via VC portfolio mining (strategy_e)

    Returns list of added companies.
    """
    # Get all discovered companies with boards (multi-criteria data included)
    candidates = db.get_discovered_candidates(min_score=min_score)

    if not candidates:
        logger.info("Auto-expand: no discovered companies with boards")
        return []

    # Load current config
    with open(COMPANIES_PATH) as f:
        config = yaml.safe_load(f)

    notable_lower = {n.lower() for n in _NOTABLE_COMPANIES}

    added = []
    for entry in candidates:
        platform = entry["platform"]
        slug = entry["slug"]
        name = entry["company_name"]
        best_score = entry.get("best_score", 0)
        total_jobs = entry.get("total_jobs", 0)
        mentions = entry.get("description_mentions", 0)
        source = entry.get("discovery_source", "")

        # Multi-criteria qualification check
        reasons = []
        if best_score >= min_score:
            reasons.append(f"score={best_score}")
        if total_jobs >= 5:
            reasons.append(f"jobs={total_jobs}")
        if mentions >= 3:
            reasons.append(f"mentions={mentions}")
        if name.lower() in notable_lower:
            reasons.append("notable_company")
        if "vc_portfolio" in source:
            reasons.append("vc_backed")

        if not reasons:
            logger.debug(
                f"Auto-expand: SKIP {name} ({platform}/{slug}) — "
                f"score={best_score}, jobs={total_jobs}, mentions={mentions}, source={source}"
            )
            continue

        # Ensure the platform section exists
        if config.get(platform) is None:
            config[platform] = []

        # Check not already present (by slug)
        existing_slugs = {e["slug"] for e in config[platform]}
        if slug in existing_slugs:
            logger.debug(f"Auto-expand: {name} ({slug}) already in {platform}")
            db.mark_discovered_added(name)
            continue

        # Add to config
        config[platform].append({"slug": slug, "name": name})
        db.mark_discovered_added(name)
        reason_str = ", ".join(reasons)
        added.append({"company": name, "platform": platform, "slug": slug, "reasons": reason_str})
        logger.info(f"Auto-expand: ADDED {name} -> {platform}/{slug} [{reason_str}]")

    if added:
        # Write back to YAML
        _write_companies_yaml(config)
        logger.info(f"Auto-expand: added {len(added)} companies to companies.yaml")
    else:
        logger.info(f"Auto-expand: 0 qualified out of {len(candidates)} candidates with boards")

    return added


def _write_companies_yaml(config: dict):
    """Write companies config back to YAML with comments preserved as best we can."""
    header = """# Company slugs for Greenhouse, Ashby, and Lever job board APIs.
# Verify slugs by visiting:
#   Greenhouse: https://boards.greenhouse.io/{slug}
#   Ashby: https://jobs.ashbyhq.com/{slug}
#   Lever: https://jobs.lever.co/{slug}
#
# Greenhouse API: https://boards-api.greenhouse.io/v1/boards/{slug}/jobs
# Ashby API: https://api.ashbyhq.com/posting-api/job-board/{slug}
# Lever API: https://api.lever.co/v0/postings/{slug}

"""
    with open(COMPANIES_PATH, "w") as f:
        f.write(header)
        # Write each platform section
        for platform in PLATFORMS:
            entries = config.get(platform) or []
            if not entries:
                f.write(f"{platform}: []\n\n")
            else:
                f.write(f"{platform}:\n")
                for entry in entries:
                    f.write(f'  - slug: "{entry["slug"]}"\n')
                    f.write(f'    name: "{entry["name"]}"\n')
                    if entry.get("category"):
                        f.write(f'    category: "{entry["category"]}"\n')
                f.write("\n")


def get_discovery_summary(db) -> dict:
    """Get a summary of discovery activity for the weekly report."""
    cur = db.conn.cursor()

    week_ago_sql = "date('now', '-7 days')"

    total = cur.execute(
        f"SELECT COUNT(*) FROM discovered_companies WHERE discovered_date >= {week_ago_sql}"
    ).fetchone()[0]

    with_board = cur.execute(
        f"SELECT COUNT(*) FROM discovered_companies WHERE discovered_date >= {week_ago_sql} AND platform IS NOT NULL"
    ).fetchone()[0]

    auto_added = cur.execute(
        f"SELECT COUNT(*) FROM discovered_companies WHERE discovered_date >= {week_ago_sql} AND added_to_config = 1"
    ).fetchone()[0]

    recent = []
    for row in cur.execute(
        f"""SELECT company_name, platform, slug, source_job_title, discovery_source
            FROM discovered_companies
            WHERE discovered_date >= {week_ago_sql} AND platform IS NOT NULL
            ORDER BY discovered_date DESC LIMIT 10"""
    ):
        recent.append(dict(row))

    return {
        "total_checked": total,
        "with_board": with_board,
        "auto_added": auto_added,
        "recent_discoveries": recent,
    }


def print_discovery_report(db):
    """Print a formatted discovery report to stdout."""
    stats = db.get_discovery_stats()

    print("\nCompany Discovery Report")
    print("=" * 50)
    print(f"  Total companies discovered:   {stats['total']}")
    print(f"  With detectable board:        {stats['with_board']}")
    print(f"  Auto-added to config:         {stats['auto_added']}")

    if stats['by_source']:
        print("\n  By Discovery Source:")
        for source, count in stats['by_source'].items():
            print(f"    {source:<35s} {count}")

    if stats['by_platform']:
        print("\n  By Platform:")
        for platform, count in stats['by_platform'].items():
            print(f"    {platform:<15s} {count}")

    if stats['recent']:
        print("\n  Recent Discoveries:")
        for entry in stats['recent'][:15]:
            board = f"{entry['platform']}/{entry['slug']}" if entry['platform'] else "no board"
            added = " [added]" if entry.get('added_to_config') else ""
            source = entry.get('discovery_source', '')
            source_short = source.replace('strategy_', '').replace('_', ' ') if source else ''
            print(f"    {entry['company_name']:<30s} {board:<25s} {source_short}{added}")

    print()
