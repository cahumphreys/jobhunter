"""
Company intel enrichment via SerpAPI Google Search.

Fetches structured company information (funding, headcount, news)
for high-scoring job matches. Caches results for 30 days in SQLite.

Respects SERPAPI_MODE and centralized budget limits.
"""

import logging
import os
import re
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# Only enrich companies for jobs scoring at or above this threshold
SCORE_THRESHOLD = 65


def _extract_intel(snippets: list[str], company_name: str) -> dict:
    """
    Extract structured intel from search result snippets.

    Returns dict with: funding_stage, valuation_or_market_cap,
    employee_count, recent_news, headquarters.
    """
    combined = " ".join(snippets)

    # Funding stage
    funding_stage = ""
    funding_patterns = [
        r"Series\s+[A-Z]\+?",
        r"(?:seed|pre-seed)\s+(?:round|funding|stage)",
        r"IPO",
        r"(?:publicly\s+traded|public\s+company)",
        r"Series\s+[A-Z]\d*",
    ]
    for pat in funding_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            funding_stage = m.group(0).strip()
            break

    # Valuation / market cap
    valuation = ""
    val_patterns = [
        r"(?:valued?\s+at|valuation\s+(?:of\s+)?|market\s+cap(?:italization)?\s+(?:of\s+)?|worth\s+)\$[\d,.]+\s*[BMT](?:illion)?",
        r"\$[\d,.]+\s*[BMT](?:illion)?\s+valuation",
        r"\$[\d,.]+\s*[BMT](?:illion)?\s+market\s+cap",
    ]
    for pat in val_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            valuation = m.group(0).strip()
            break

    # Employee count
    employee_count = ""
    emp_patterns = [
        r"([\d,]+)\+?\s+employees",
        r"([\d,]+)\+?\s+team\s+members",
        r"workforce\s+of\s+([\d,]+)",
        r"([\d,]+)\+?\s+people",
    ]
    for pat in emp_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            employee_count = m.group(1).replace(",", "")
            break

    # Recent news — grab the first snippet that mentions the company
    recent_news = ""
    for snippet in snippets[:3]:
        if len(snippet) > 40:
            # Truncate to first sentence or 120 chars
            sentence_end = re.search(r"[.!?]", snippet[40:])
            if sentence_end:
                recent_news = snippet[:40 + sentence_end.end()]
            else:
                recent_news = snippet[:120] + "..."
            break

    # Headquarters
    headquarters = ""
    hq_patterns = [
        r"(?:headquartered|based)\s+in\s+([A-Z][a-zA-Z\s,]+?)(?:\.|,\s+(?:the|is|was|and|with))",
        r"headquarters?\s+in\s+([A-Z][a-zA-Z\s,]+?)(?:\.|,\s+(?:the|is|was|and|with))",
    ]
    for pat in hq_patterns:
        m = re.search(pat, combined)
        if m:
            headquarters = m.group(1).strip().rstrip(",")
            break

    # Mission statement
    mission_statement = ""
    mission_patterns = [
        r"(?:mission|purpose)\s+(?:is\s+)?(?:to\s+)?\"([^\"]{20,150})\"",
        r"(?:mission|purpose)\s+(?:is\s+)?(?:to\s+)([^.]{20,120}\.)",
    ]
    for pat in mission_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            mission_statement = m.group(1).strip()
            break

    # Glassdoor rating
    glassdoor_rating = ""
    gd_patterns = [
        r"Glassdoor.*?([\d.]+)\s*/?\s*5",
        r"([\d.]+)\s*/?\s*5\s*(?:on|at)\s*Glassdoor",
        r"rated\s+([\d.]+)\s*(?:out of 5|/5)",
    ]
    for pat in gd_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            glassdoor_rating = m.group(1)
            break

    # Controversies
    controversies = ""
    controversy_patterns = [
        r"(?:controversy|scandal|lawsuit|controversy|criticized|backlash|investigation)\s+[^.]{10,120}\.",
    ]
    for pat in controversy_patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            controversies = m.group(0).strip()
            break

    return {
        "funding_stage": funding_stage,
        "valuation_or_market_cap": valuation,
        "employee_count": employee_count,
        "recent_news": recent_news,
        "headquarters": headquarters,
        "mission_statement": mission_statement,
        "glassdoor_rating": glassdoor_rating,
        "controversies": controversies,
        "dei_rating": "",
        "employee_count_raw": "",
        "employee_count_num": 0,
        "company_size_category": "",
    }


def _parse_employee_number(text: str) -> int | None:
    """Parse a text like '2,400', '2.4K', '~2400', 'approximately 15,000' into an int."""
    # Strip prefixes like "approximately", "~", "over", "more than"
    cleaned = re.sub(r"(?:approximately|approx\.?|about|over|more than|nearly|~)\s*", "", text.strip(), flags=re.IGNORECASE)
    # Handle K/k suffix: "2.4K" -> 2400
    m = re.match(r"([\d,.]+)\s*[Kk]", cleaned)
    if m:
        try:
            return int(float(m.group(1).replace(",", "")) * 1000)
        except ValueError:
            return None
    # Handle plain numbers: "2,400" or "2400"
    m = re.match(r"([\d,]+)", cleaned)
    if m:
        try:
            return int(m.group(1).replace(",", ""))
        except ValueError:
            return None
    return None


def _categorize_size(num: int) -> str:
    """Categorize employee count into a size bucket."""
    if num <= 50:
        return "Startup (1-50)"
    elif num <= 200:
        return "Small (51-200)"
    elif num <= 1000:
        return "Mid-size (201-1000)"
    elif num <= 5000:
        return "Growth (1001-5000)"
    elif num <= 10000:
        return "Large (5001-10000)"
    else:
        return "Enterprise (10000+)"


def _extract_company_size(snippets: list[str]) -> tuple[str, int, str]:
    """
    Extract company size from search snippets.

    Returns (raw_string, numeric_count, category) or ("", 0, "") if not found.
    """
    combined = " ".join(snippets)

    patterns = [
        r"(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)\+?\s+employees",
        r"(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)\+?\s+team\s+members",
        r"(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)\+?\s+people",
        r"workforce\s+of\s+(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)",
        r"headcount\s+of\s+(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)",
        r"team\s+of\s+(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)",
        r"employs\s+(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)",
        r"company\s+size:\s*(?:approximately|about|over|nearly|~)?\s*([\d,.]+[Kk]?)",
    ]

    for pat in patterns:
        m = re.search(pat, combined, re.IGNORECASE)
        if m:
            raw = m.group(1).strip()
            num = _parse_employee_number(raw)
            if num and num > 0:
                # Reconstruct a clean raw string
                if "+" in m.group(0):
                    raw_str = f"~{num:,}+ employees"
                else:
                    raw_str = f"~{num:,} employees"
                category = _categorize_size(num)
                return raw_str, num, category

    return "", 0, ""


def enrich_company(company_name: str, db=None) -> dict | None:
    """
    Fetch company intel using SERP web search (with provider fallback).

    Uses the unified SERP provider chain: SerpAPI -> SearchAPI.io -> Serper.dev.

    Args:
        company_name: The company to research.
        db: Database instance for budget tracking (optional).

    Returns:
        Dict with funding_stage, valuation_or_market_cap, employee_count,
        recent_news, headquarters — or None if the search fails.
    """
    from src.serpapi_budget import is_production
    from src.serp_providers import search_web

    if not is_production():
        logger.info(f"Company intel: skipping {company_name} (development mode)")
        return None

    query = f"{company_name} company funding valuation 2025 2026"
    api_calls_used = 1

    try:
        result = search_web(query, db=db, num=3, query_type="enrichment")
        if result is None:
            logger.warning(f"Company intel: all providers failed for {company_name}")
            return None

        organic = result.organic
        if not organic:
            logger.info(f"Company intel: no results for {company_name}")
            return {
                "funding_stage": "",
                "valuation_or_market_cap": "",
                "employee_count": "",
                "recent_news": "",
                "headquarters": "",
            }

        snippets = [r.get("snippet", "") for r in organic[:3] if r.get("snippet")]
        intel = _extract_intel(snippets, company_name)

        # Try to extract company size from first query results
        raw, num, category = _extract_company_size(snippets)
        if num:
            intel["employee_count_raw"] = raw
            intel["employee_count_num"] = num
            intel["company_size_category"] = category
        else:
            # Second query specifically for headcount
            api_calls_used = 2
            try:
                size_query = f"{company_name} company number of employees headcount 2025 2026"
                size_result = search_web(size_query, db=db, num=3, query_type="enrichment")
                if size_result:
                    size_snippets = [r.get("snippet", "") for r in size_result.organic[:3] if r.get("snippet")]
                    raw, num, category = _extract_company_size(size_snippets)
                    if num:
                        intel["employee_count_raw"] = raw
                        intel["employee_count_num"] = num
                        intel["company_size_category"] = category
                        if not intel["employee_count"]:
                            intel["employee_count"] = str(num)
            except Exception as e:
                logger.warning(f"Company size query failed for {company_name}: {e}")

        logger.info(
            f"Company intel for {company_name} (via {result.provider}): "
            f"funding={intel['funding_stage'] or '?'}, "
            f"size={intel.get('company_size_category') or '?'} "
            f"({intel.get('employee_count_raw') or '?'})"
        )
        intel["_api_calls_used"] = api_calls_used
        return intel

    except Exception as e:
        logger.error(f"Company intel failed for {company_name}: {e}")
        return None


def format_intel(intel: dict) -> str:
    """Format company intel as a one-line summary for notifications."""
    parts = []

    if intel.get("funding_stage"):
        parts.append(intel["funding_stage"])

    # Prefer structured size over raw employee_count
    if intel.get("company_size_category"):
        size_label = intel["company_size_category"].split(" (")[0]  # e.g. "Growth"
        raw = intel.get("employee_count_raw", "")
        if raw:
            parts.append(f"{size_label} ({raw})")
        else:
            parts.append(size_label)
    elif intel.get("employee_count"):
        parts.append(f"{intel['employee_count']} employees")

    if intel.get("recent_news"):
        parts.append(intel["recent_news"])

    if not parts:
        return ""

    return " · ".join(parts)


def enrich_jobs(jobs_with_scores: list[tuple], db) -> dict[str, dict]:
    """
    Enrich companies for high-scoring jobs, respecting cache and budget.

    Args:
        jobs_with_scores: List of (Job, score) tuples.
        db: Database instance (must be inside context manager).

    Returns:
        Dict mapping company_name -> intel dict.
    """
    # Filter to jobs above threshold
    companies_to_enrich = set()
    for job, score in jobs_with_scores:
        if score >= SCORE_THRESHOLD:
            companies_to_enrich.add(job.company)

    if not companies_to_enrich:
        logger.info("Company intel: no jobs above score threshold")
        return {}

    from src.serpapi_budget import is_production

    if not is_production():
        logger.info("Company intel: skipping enrichment (development mode)")
        # Still return cached data
        results = {}
        for company in sorted(companies_to_enrich):
            cached = db.get_company_intel(company)
            if cached:
                results[company] = cached
        return results

    logger.info(f"Company intel: {len(companies_to_enrich)} companies to check")

    results = {}

    for company in sorted(companies_to_enrich):
        # Check cache first
        cached = db.get_company_intel(company)
        if cached:
            results[company] = cached
            continue

        # Budget checking and call recording is handled inside search_web()
        intel = enrich_company(company, db=db)
        if intel is not None:
            intel.pop("_api_calls_used", None)
            db.save_company_intel(company, intel)
            results[company] = intel

    logger.info(f"Company intel: enriched {len(results)} companies")
    return results
