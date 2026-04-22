"""
Salary intelligence and negotiation analysis.

Aggregates salary data across matched jobs to provide market rate insights,
location premiums, domain-specific ranges, and negotiation guidance.
"""

import logging
import re
from statistics import mean, median

logger = logging.getLogger(__name__)

# ── Domain classification ──

_DOMAIN_PATTERNS = {
    "P2P / Procurement": [
        r"procure.to.pay", r"\bp2p\b", r"\bptp\b", r"source.to.pay", r"\bs2p\b",
        r"procurement", r"accounts?\s*payable", r"\bap\b.*(?:manager|ops|operations)",
        r"vendor\s*management", r"payment", r"invoice",
    ],
    "T&E / Expense": [
        r"travel.*expense", r"\bt&?e\b", r"expense\s*management",
        r"corporate\s*travel", r"travel\s*manager",
    ],
    "O2C / AR / Billing": [
        r"order.to.cash", r"\bo2c\b", r"\botc\b", r"accounts?\s*receivable",
        r"\bar\b.*(?:manager|ops)", r"billing", r"collections",
        r"quote.to.cash", r"\bq2c\b", r"\bqtc\b", r"revenue\s*cycle",
    ],
    "Payroll": [
        r"payroll",
    ],
    "Transformation / GBS": [
        r"finance\s*transformation", r"finance\s*pmo", r"finance\s*system",
        r"\bgbs\b", r"global\s*business\s*service", r"shared\s*service",
        r"global\s*capability", r"\bgcc\b", r"process\s*transformation",
        r"finance\s*automation", r"finance\s*innovation",
    ],
    "General Finance": [
        r"finance\s*manager", r"\bfp&?a\b", r"financial\s*planning",
        r"controller", r"accounting\s*manager", r"internal\s*audit",
        r"treasury", r"\bsox\b", r"financial\s*reporting",
    ],
}


def _classify_domain(title: str, description: str = "") -> str:
    """Classify a job into a domain based on title and description."""
    text = f"{title} {description[:300]}".lower()
    for domain, patterns in _DOMAIN_PATTERNS.items():
        for pat in patterns:
            if re.search(pat, text, re.IGNORECASE):
                return domain
    return "Other"


# ── Location classification ──

def _classify_location(location: str) -> str:
    """Classify location into broad categories."""
    if not location:
        return "Unknown"
    loc = location.lower()
    if "remote" in loc and ("us" in loc or "usa" in loc or "united states" in loc or loc.strip() == "remote"):
        return "Remote (US)"
    if "remote" in loc:
        return "Remote (Other)"
    if any(x in loc for x in ["san francisco", "sf"]):
        return "San Francisco"
    if any(x in loc for x in ["new york", "nyc", "manhattan", "brooklyn"]):
        return "New York"
    if any(x in loc for x in ["seattle", "bellevue", "redmond"]):
        return "Seattle"
    if any(x in loc for x in ["san jose", "palo alto", "mountain view", "sunnyvale",
                                "menlo park", "redwood city", "cupertino", "santa clara",
                                "oakland", "berkeley", "bay area"]):
        return "Bay Area (other)"
    if any(x in loc for x in ["los angeles", "la ", "santa monica"]):
        return "Los Angeles"
    if any(x in loc for x in ["austin", "texas", "tx"]):
        return "Texas"
    if any(x in loc for x in [", ca", "california"]):
        return "California (other)"
    return "Other US"


# ── Percentile helper ──

def _percentile(data: list[int], pct: int) -> int:
    """Compute the pct-th percentile of a sorted list."""
    if not data:
        return 0
    sorted_data = sorted(data)
    k = (len(sorted_data) - 1) * pct / 100
    f = int(k)
    c = f + 1
    if c >= len(sorted_data):
        return sorted_data[f]
    return int(sorted_data[f] + (k - f) * (sorted_data[c] - sorted_data[f]))


# ── Main analysis ──

def analyze_salary_market(db, profile: dict) -> dict:
    """
    Compute comprehensive salary market intelligence from the database.

    Returns dict with overall stats, domain breakdown, location premiums,
    company comparisons, and personal positioning data.
    """
    cur = db.conn.cursor()

    # Fetch all non-duplicate jobs with salary data
    rows = cur.execute("""
        SELECT j.title, j.company, j.location, j.description, j.score,
               j.salary_min, j.salary_max, j.source, j.posted_date,
               j.first_seen_date,
               ci.company_size_category, ci.funding_stage
        FROM jobs j
        LEFT JOIN company_intel ci ON j.company = ci.company_name
        WHERE j.duplicate_of IS NULL
          AND j.salary_min IS NOT NULL
          AND j.salary_min > 40000
          AND j.salary_max < 1000000
        ORDER BY j.score DESC
    """).fetchall()

    total_with = len(rows)
    total_without = cur.execute(
        "SELECT COUNT(*) FROM jobs WHERE duplicate_of IS NULL AND salary_min IS NULL"
    ).fetchone()[0]
    total_all = total_with + total_without

    if total_with == 0:
        return {"total_jobs_with_salary": 0, "total_jobs_without_salary": total_without}

    # Build data lists
    all_mins = []
    all_maxes = []
    by_domain = {}
    by_location = {}
    by_size = {}
    by_company = {}
    by_week = {}
    relevant_mins = []
    relevant_maxes = []
    top_paying_roles = []

    for row in rows:
        sal_min = row[5]
        sal_max = row[6]
        score = row[4]
        title = row[0]
        company = row[1]
        location = row[2] or ""
        description = row[3] or ""
        size_cat = row[10] or "Unknown"
        posted = row[8] or row[9] or ""

        all_mins.append(sal_min)
        all_maxes.append(sal_max)

        # Domain
        domain = _classify_domain(title, description)
        by_domain.setdefault(domain, {"mins": [], "maxes": [], "jobs": []})
        by_domain[domain]["mins"].append(sal_min)
        by_domain[domain]["maxes"].append(sal_max)
        by_domain[domain]["jobs"].append({
            "title": title, "company": company, "salary_max": sal_max, "score": score,
        })

        # Location
        loc_cat = _classify_location(location)
        by_location.setdefault(loc_cat, {"mins": [], "maxes": []})
        by_location[loc_cat]["mins"].append(sal_min)
        by_location[loc_cat]["maxes"].append(sal_max)

        # Company size
        by_size.setdefault(size_cat, {"mins": [], "maxes": []})
        by_size[size_cat]["mins"].append(sal_min)
        by_size[size_cat]["maxes"].append(sal_max)

        # Company
        by_company.setdefault(company, {"mins": [], "maxes": [], "size": size_cat})
        by_company[company]["mins"].append(sal_min)
        by_company[company]["maxes"].append(sal_max)

        # Weekly trend
        if posted and len(posted) >= 10:
            week = posted[:10]  # just use the date, aggregate later
            by_week.setdefault(week, {"mins": [], "maxes": []})
            by_week[week]["mins"].append(sal_min)
            by_week[week]["maxes"].append(sal_max)

        # Relevant jobs (score 60+) for personal positioning
        if score and score >= 60:
            relevant_mins.append(sal_min)
            relevant_maxes.append(sal_max)

        # Track high paying
        if sal_max >= 200000:
            top_paying_roles.append({
                "title": title, "company": company, "salary_max": sal_max,
                "salary_min": sal_min, "score": score,
            })

    # ── Overall stats ──
    overall = {
        "total_jobs_with_salary": total_with,
        "total_jobs_without_salary": total_without,
        "salary_disclosure_rate": round(total_with / total_all * 100, 1) if total_all else 0,
        "overall_median_min": int(median(all_mins)),
        "overall_median_max": int(median(all_maxes)),
        "overall_average_min": int(mean(all_mins)),
        "overall_average_max": int(mean(all_maxes)),
        "overall_p25_min": _percentile(all_mins, 25),
        "overall_p75_max": _percentile(all_maxes, 75),
        "overall_highest": max(all_maxes),
        "overall_lowest": min(all_mins),
    }

    # ── Domain breakdown ──
    domain_data = []
    for domain, data in sorted(by_domain.items(), key=lambda x: -len(x[1]["mins"])):
        if len(data["mins"]) < 2:
            continue
        best = max(data["jobs"], key=lambda j: j["salary_max"])
        domain_data.append({
            "domain": domain,
            "count": len(data["mins"]),
            "median_min": int(median(data["mins"])),
            "median_max": int(median(data["maxes"])),
            "avg_min": int(mean(data["mins"])),
            "avg_max": int(mean(data["maxes"])),
            "highest_salary": best["salary_max"],
            "highest_company": best["company"],
            "highest_title": best["title"],
        })

    # ── Location breakdown ──
    location_data = []
    # Find SF median as baseline
    sf_median_max = None
    for loc, data in by_location.items():
        if loc == "San Francisco" and data["maxes"]:
            sf_median_max = int(median(data["maxes"]))
            break

    for loc, data in sorted(by_location.items(), key=lambda x: -len(x[1]["mins"])):
        if len(data["mins"]) < 3:
            continue
        med_max = int(median(data["maxes"]))
        med_min = int(median(data["mins"]))
        premium = None
        if sf_median_max and sf_median_max > 0 and loc != "San Francisco":
            premium = round((med_max - sf_median_max) / sf_median_max * 100, 1)
        location_data.append({
            "location": loc,
            "count": len(data["mins"]),
            "median_min": med_min,
            "median_max": med_max,
            "premium_pct": premium,
        })

    # ── Company size breakdown ──
    size_data = []
    size_order = ["Startup", "Small", "Mid-size", "Growth", "Large", "Enterprise", "Unknown"]
    for size in size_order:
        data = by_size.get(size)
        if not data:
            # Check with suffix patterns
            for key, val in by_size.items():
                if key.startswith(size):
                    data = val
                    break
        if not data or len(data["mins"]) < 2:
            continue
        size_data.append({
            "size": size,
            "count": len(data["mins"]),
            "median_min": int(median(data["mins"])),
            "median_max": int(median(data["maxes"])),
            "avg_min": int(mean(data["mins"])),
            "avg_max": int(mean(data["maxes"])),
        })

    # ── Top paying companies (3+ jobs with salary) ──
    company_data = []
    overall_med_max = overall["overall_median_max"]
    for company, data in sorted(by_company.items(), key=lambda x: -int(mean(x[1]["maxes"])) if len(x[1]["maxes"]) >= 3 else 0):
        if len(data["mins"]) < 3:
            continue
        avg_max = int(mean(data["maxes"]))
        avg_min = int(mean(data["mins"]))
        vs_market = round((avg_max - overall_med_max) / overall_med_max * 100, 1) if overall_med_max else 0
        company_data.append({
            "company": company,
            "count": len(data["mins"]),
            "avg_min": avg_min,
            "avg_max": avg_max,
            "size": data["size"],
            "vs_market_pct": vs_market,
        })
    company_data = company_data[:20]  # top 20

    # ── Weekly salary trends ──
    trend_data = []
    # Group by ISO week
    weekly_agg = {}
    for date_str, data in sorted(by_week.items()):
        if len(date_str) < 10:
            continue
        # Group by week (use Monday as start)
        try:
            from datetime import datetime
            dt = datetime.strptime(date_str[:10], "%Y-%m-%d")
            week_start = (dt - __import__('datetime').timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
            weekly_agg.setdefault(week_start, {"mins": [], "maxes": []})
            weekly_agg[week_start]["mins"].extend(data["mins"])
            weekly_agg[week_start]["maxes"].extend(data["maxes"])
        except (ValueError, TypeError):
            continue

    for week, data in sorted(weekly_agg.items()):
        if len(data["mins"]) < 2:
            continue
        trend_data.append({
            "week": week,
            "avg_min": int(mean(data["mins"])),
            "avg_max": int(mean(data["maxes"])),
            "count": len(data["mins"]),
        })

    # ── Personal positioning ──
    positioning = {}
    if relevant_mins:
        positioning = {
            "job_count": len(relevant_mins),
            "target_min": int(median(relevant_mins)),
            "target_max": int(median(relevant_maxes)),
            "p25_min": _percentile(relevant_mins, 25),
            "p75_max": _percentile(relevant_maxes, 75),
        }

        # Top paying companies for relevant jobs
        relevant_companies = {}
        for row in rows:
            if row[4] and row[4] >= 60:
                c = row[1]
                relevant_companies.setdefault(c, [])
                relevant_companies[c].append(row[6])
        top_paying = sorted(
            [(c, int(mean(maxes)), len(maxes)) for c, maxes in relevant_companies.items() if len(maxes) >= 2],
            key=lambda x: -x[1],
        )[:5]
        positioning["top_paying_companies"] = [
            {"company": c, "avg_max": m, "count": n} for c, m, n in top_paying
        ]

        # SF vs Remote premium for relevant jobs
        sf_rel = [row[6] for row in rows if row[4] and row[4] >= 60 and _classify_location(row[2] or "") == "San Francisco"]
        remote_rel = [row[6] for row in rows if row[4] and row[4] >= 60 and "Remote" in _classify_location(row[2] or "")]
        if sf_rel and remote_rel:
            sf_med = int(median(sf_rel))
            remote_med = int(median(remote_rel))
            positioning["sf_median"] = sf_med
            positioning["remote_median"] = remote_med
            positioning["sf_premium_pct"] = round((sf_med - remote_med) / remote_med * 100, 1) if remote_med else 0

    # ── Salary histogram data ──
    histogram = {}
    bucket_size = 20000
    for sal_max in all_maxes:
        bucket = (sal_max // bucket_size) * bucket_size
        label = f"${bucket // 1000}K-${(bucket + bucket_size) // 1000}K"
        histogram[label] = histogram.get(label, 0) + 1
    # Sort by salary bucket
    histogram_sorted = sorted(histogram.items(), key=lambda x: int(x[0].split("$")[1].split("K")[0]))

    return {
        **overall,
        "domain_data": domain_data,
        "location_data": location_data,
        "size_data": size_data,
        "company_data": company_data,
        "trend_data": trend_data,
        "positioning": positioning,
        "histogram": [{"label": k, "count": v} for k, v in histogram_sorted],
        "top_paying_roles": sorted(top_paying_roles, key=lambda x: -x["salary_max"])[:10],
    }


def generate_negotiation_brief(job: dict, market_data: dict) -> dict:
    """
    Generate negotiation intelligence for a specific job.

    Args:
        job: Job dict from database (with salary_min, salary_max, title, company, etc.)
        market_data: Output from analyze_salary_market()

    Returns dict with comparison data and talking points.
    """
    sal_min = job.get("salary_min")
    sal_max = job.get("salary_max")
    title = job.get("title", "")
    company = job.get("company", "")
    location = job.get("location", "")
    score = job.get("score", 0)
    description = job.get("description", "")

    brief = {
        "has_salary": sal_min is not None and sal_max is not None,
        "job_min": sal_min,
        "job_max": sal_max,
        "market_median_min": market_data.get("overall_median_min", 0),
        "market_median_max": market_data.get("overall_median_max", 0),
        "market_p25_min": market_data.get("overall_p25_min", 0),
        "market_p75_max": market_data.get("overall_p75_max", 0),
    }

    if not brief["has_salary"]:
        pos = market_data.get("positioning", {})
        brief["suggested_range_min"] = pos.get("target_min", 0)
        brief["suggested_range_max"] = pos.get("target_max", 0)
        brief["talking_points"] = [
            f"This role does not list a salary. Based on {pos.get('job_count', 0)} similar roles, "
            f"the market rate is ${pos.get('target_min', 0) // 1000}K-${pos.get('target_max', 0) // 1000}K.",
        ]
        return brief

    # Domain comparison
    domain = _classify_domain(title, description)
    domain_median_min = None
    domain_median_max = None
    for d in market_data.get("domain_data", []):
        if d["domain"] == domain:
            domain_median_min = d["median_min"]
            domain_median_max = d["median_max"]
            break

    # Company comparison
    company_vs_market = None
    for c in market_data.get("company_data", []):
        if c["company"] == company:
            company_vs_market = c["vs_market_pct"]
            break

    # Market comparison
    med_max = market_data["overall_median_max"]
    if sal_max > med_max * 1.05:
        comparison = "above"
        indicator = "green"
    elif sal_max < med_max * 0.95:
        comparison = "below"
        indicator = "red"
    else:
        comparison = "at"
        indicator = "yellow"

    brief["comparison"] = comparison
    brief["indicator"] = indicator
    brief["domain"] = domain
    brief["domain_median_min"] = domain_median_min
    brief["domain_median_max"] = domain_median_max
    brief["company_vs_market"] = company_vs_market

    # Suggested negotiation range
    # Use the higher of: job max, domain median max, or market p75
    target_max = max(sal_max, domain_median_max or 0, market_data.get("overall_p75_max", 0))
    target_min = max(sal_min, domain_median_min or 0, market_data.get("overall_median_min", 0))
    # Don't suggest more than 15% above listed max
    target_max = min(target_max, int(sal_max * 1.15))
    target_min = max(target_min, sal_min)

    # High-score jobs = more leverage
    if score >= 80:
        target_max = int(target_max * 1.05)

    brief["suggested_range_min"] = target_min
    brief["suggested_range_max"] = target_max

    # Talking points
    points = []
    fmin = lambda v: f"${v // 1000}K"
    frange = lambda lo, hi: f"{fmin(lo)}-{fmin(hi)}"

    points.append(
        f"This role's range of {frange(sal_min, sal_max)} is {comparison} "
        f"the market median of {frange(market_data['overall_median_min'], med_max)} "
        f"for matched roles."
    )

    if domain_median_min and domain_median_max:
        points.append(
            f"For {domain} roles specifically, the median range is "
            f"{frange(domain_median_min, domain_median_max)}."
        )

    if company_vs_market is not None:
        if company_vs_market > 5:
            points.append(f"{company} typically pays {company_vs_market:.0f}% above market median.")
        elif company_vs_market < -5:
            points.append(f"{company} typically pays {abs(company_vs_market):.0f}% below market median.")
        else:
            points.append(f"{company} pays roughly at market median.")

    if score >= 80:
        points.append(
            f"Your profile is a strong match (score: {score}/100), "
            f"which gives leverage for negotiating toward the upper end."
        )

    if target_max > sal_max:
        points.append(
            f"Suggested counter-offer range: {frange(target_min, target_max)}."
        )

    brief["talking_points"] = points
    return brief
