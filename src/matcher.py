"""
Job scoring and filtering against the user's profile.

Scores each job on tiered domain fit, transformation/AI bonus, title match,
keyword overlap, role fit, location, semantic similarity, and recency.

Scoring weights:
  Domain fit (tiered):       -40 to +30
  Transformation & AI bonus:   0 to +20
  Title match:                 0 to  15
  Keyword match:               0 to  10
  Role fit (mgmt vs IC):     -30 to +15
  Location match:               0 to  10
  Semantic similarity:          0 to  10
  Recency bonus:                0 to   5
"""

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import yaml

from src.blocker import is_blocked
from src.deadline_parser import compute_staleness, extract_deadline
from src.gap_fit import calculate_gap_fit
from src.models import Job
from src.salary_parser import extract_salary

logger = logging.getLogger(__name__)

DEFAULT_MIN_SCORE = 25
COMPANIES_PATH = Path(__file__).parent.parent / "config" / "companies.yaml"

_known_companies: set[str] | None = None
_semantic_matcher = None
_semantic_attempted = False

# Programming language mentions that signal a technical IC role
_PROG_LANGUAGES = re.compile(
    r"\b(?:Python|Java(?!Script)|SQL|JavaScript|TypeScript|Go(?:lang)?|Rust|C\+\+|Ruby|Kotlin)\b",
    re.IGNORECASE,
)


def analyze_role_scope(description: str) -> dict:
    """
    Determines whether a role is scoped to the user's domain (AP/P2P/T&E/procurement ops)
    vs adjacent domains (GL/close/controller track, strategy/consulting, industrial).

    Returns:
        {
            "scope_type": str,          # ap_p2p_te | gl_controller | strategy | industrial | mixed | unknown
            "scope_assessment": str,    # strong_match | match | mixed | adjacent | wrong_track
            "scope_confidence": float,  # 0.0-1.0
            "scope_score_adj": int,     # -30 to +15 score adjustment
            "positive_signals": list[str],
            "negative_signals": list[str],
            "reporting_line": str|None,
        }
    """
    if not description:
        return {
            "scope_type": "unknown", "scope_assessment": "unknown",
            "scope_confidence": 0.0, "scope_score_adj": 0,
            "positive_signals": [], "negative_signals": [],
            "reporting_line": None,
        }

    desc_lower = description.lower()

    # ── Split description into primary (first ~40%) and secondary zones ──
    lines = description.split("\n")
    total_len = len(desc_lower)
    primary_cutoff = int(total_len * 0.4)
    # Also detect "nice to have" / "preferred" / "plus" sections
    nice_to_have_pos = total_len
    for marker in ["nice to have", "preferred qualifications", "bonus points",
                   "preferred experience", "nice-to-have", "a plus"]:
        pos = desc_lower.find(marker)
        if pos != -1 and pos < nice_to_have_pos:
            nice_to_have_pos = pos

    def _signal_weight(signal: str) -> float:
        """Weight a signal 3x if in primary scope, 1x if secondary, 0.3x if nice-to-have."""
        pos = desc_lower.find(signal.lower())
        if pos == -1:
            return 0.0
        if pos < primary_cutoff:
            return 3.0
        elif pos < nice_to_have_pos:
            return 1.0
        else:
            return 0.3

    # ── POSITIVE SCOPE SIGNALS (the user's domain) ──
    positive_signal_list = [
        "accounts payable", "ap operations", "ap team",
        "procure-to-pay", "procure to pay", "p2p", "source-to-pay", "source to pay", "s2p",
        "procurement", "purchasing",
        "travel & expense", "travel and expense", "t&e", "expense management",
        "vendor management", "vendor onboarding", "vendor master",
        "invoice processing", "invoice automation",
        "payment operations", "payment execution", "disbursements",
        "purchase orders", "po management",
        "corporate card", "expense card",
        "shared services delivery",
    ]

    # ── NEGATIVE SCOPE SIGNALS by category ──
    gl_controller_signals = [
        "month-end close", "month end close",
        "journal entries", "journal entry",
        "balance sheet reconciliation",
        "revenue recognition", "asc 606",
        "commissions accounting", "asc 340",
        "payroll accounting", "payroll tax reconciliation",
        "financial reporting preparation",
        "gaap policy", "technical accounting",
        "audit coordination",
        "general ledger", "gl team",
        "record-to-report", "record to report", "r2r",
        # GL-domain qualification signals (pedigree requirements that
        # indicate accounting/controller track, not operations track)
        "cpa preferred", "cpa required", "cpa certification",
        "public accounting", "big 4", "big four",
        "accounting guidance", "accounting professional",
        "accounting and technologies solutions", "accounting solutions",
        "consulting firm providing consulting",
        "accounting services",
        "cao organization", "cfo & cao", "cao & cfo",
    ]

    # NOTE: Reporting line is NOT used as a scope signal. the user's AP-ops role
    # was in the CAO org managing AP/Expenses/S2P/GCC. P2P/AP/T&E frequently
    # rolls up under Controller or CAO. The reporting line is informational
    # only — what matters is which processes the role actually owns.

    strategy_signals = [
        "ceo office", "chief of staff",
        # NOTE: removed "management consulting" from the blanket strategy
        # penalty. Finance-transformation consulting firms use that phrase
        # everywhere yet offer exactly the work the user has operator
        # experience in. The consulting classifier below disambiguates.
        "mckinsey", "bcg", "bain",
        "m&a due diligence",
        "gtm strategy",
        "board materials",
        "organizational effectiveness",
        "revenue growth strategy",
    ]

    # Consulting context: signals that the role is a client-facing advisory
    # role (as opposed to a corporate Finance Ops seat). These pair with
    # transformation/P2P signals to classify as "consulting" (positive fit)
    # rather than generic "strategy" (negative).
    consulting_context_signals = [
        "client engagement", "client delivery", "client service",
        "client advisory", "client-facing",
        "engagement manager", "engagement lead", "engagement director",
        "advisory services", "consulting practice",
        "practice lead", "practice director",
        "client portfolio", "client projects",
        "chargeable hours", "utilization target",
        "professional services firm",
    ]
    consulting_role_title_hints = [
        "consultant", "senior consultant", "principal consultant",
        "senior associate", "senior manager, consulting",
        "manager, consulting", "director, consulting",
        "advisory", "advisor,", "advisor ",
    ]

    industrial_signals = [
        "generators", "switchgear", "chillers", "transformers",
        "data center construction", "mep",
        "ofci", "manufacturing logistics",
        "installation readiness",
        "construction supply chain",
        "heavy equipment",
        "capital equipment", "physical infrastructure",
    ]

    # Positive reporting line signals
    positive_reporting = [
        "reports to vp finance operations", "reports to vp of finance operations",
        "reports to head of finance operations",
        "reports to head of gbs", "reports to vp gbs",
        "reports to head of p2p", "reports to head of procure",
    ]

    # ── TRANSFORMATION / PMO SIGNALS (aspirational career target) ──
    # These signals MUST be finance-specific to avoid false positives on
    # generic program management, manufacturing ops, GTM ops roles.
    # Split into "strong" (finance-specific) and "contextual" (only count
    # when combined with a strong signal or finance title context).

    transformation_strong_signals = [
        "finance transformation", "financial transformation",
        "transformation pmo", "finance pmo",
        "finance programs", "finance modernization",
        "operating model transformation", "target operating model",
        "gbs transformation", "shared services transformation",
        "systems transformation",
        "erp implementation program", "erp transformation",
        "controllership transformation",
        "finance automation",
    ]

    transformation_contextual_signals = [
        "transformation program", "process transformation",
        "process excellence", "future state design",
        "program management office",
        "digital transformation",
        "project portfolio", "initiative roadmap",
        "governance framework", "maturity model", "maturity assessment",
        "service catalog", "qbr", "quarterly business review",
        "kpi framework", "okr framework",
        "change management", "continuous improvement",
        "stakeholder alignment", "cross-functional program",
    ]

    # Finance context check for contextual signals: only count them if
    # the description also mentions finance/accounting terms
    _finance_context_terms = [
        "finance", "financial", "accounting", "cfo", "controller",
        "accounts payable", "accounts receivable", "erp", "procurement",
        "shared services", "gbs",
    ]

    transformation_reporting = [
        "reports to director of finance programs",
        "reports to head of transformation",
        "reports to vp transformation",
        "reports to head of finance programs",
        "reports to director of finance transformation",
    ]

    # ── Count signals with position weighting ──
    positive_found = []
    positive_weighted = 0.0
    for sig in positive_signal_list:
        w = _signal_weight(sig)
        if w > 0:
            positive_found.append(sig)
            positive_weighted += w

    # Check for industrial procurement disambiguation
    is_industrial = False
    industrial_found = []
    for sig in industrial_signals:
        if sig in desc_lower:
            industrial_found.append(sig)
            is_industrial = True

    # If "procurement" triggered positive but industrial signals present, remove it
    corporate_procurement_signals = [
        "indirect spend", "software procurement", "saas",
        "it procurement", "corporate purchasing", "services contracts",
        "vendor negotiations", "supplier management",
    ]
    has_corporate_procurement = any(s in desc_lower for s in corporate_procurement_signals)

    if is_industrial and not has_corporate_procurement:
        # Remove procurement-related positives since it's industrial
        positive_found = [s for s in positive_found if s not in ("procurement", "purchasing")]
        positive_weighted = sum(_signal_weight(s) for s in positive_found)

    gl_found = []
    gl_weighted = 0.0
    for sig in gl_controller_signals:
        w = _signal_weight(sig)
        if w > 0:
            gl_found.append(sig)
            gl_weighted += w

    strategy_found = []
    strategy_weighted = 0.0
    for sig in strategy_signals:
        w = _signal_weight(sig)
        if w > 0:
            strategy_found.append(sig)
            strategy_weighted += w

    # Consulting context detection — does this role live inside a client
    # advisory / professional services firm rather than a corporate seat?
    consulting_context_found = [s for s in consulting_context_signals if s in desc_lower]
    consulting_title_hits = sum(1 for h in consulting_role_title_hints if h in desc_lower)

    # Transformation / PMO signals (two-tier: strong + contextual)
    transformation_found = []
    transformation_weighted = 0.0
    strong_trans_count = 0

    for sig in transformation_strong_signals:
        w = _signal_weight(sig)
        if w > 0:
            transformation_found.append(sig)
            transformation_weighted += w
            strong_trans_count += 1

    # Only count contextual signals if there's finance context in the description
    has_finance_context = any(t in desc_lower for t in _finance_context_terms)
    if has_finance_context or strong_trans_count >= 1:
        for sig in transformation_contextual_signals:
            w = _signal_weight(sig)
            if w > 0:
                transformation_found.append(sig)
                transformation_weighted += w * 0.5  # Half weight for contextual

    # Transformation reporting line
    for sig in transformation_reporting:
        if sig in desc_lower:
            transformation_found.append(sig)
            transformation_weighted += 3.0
            strong_trans_count += 1

    # Positive reporting line (AP/P2P ops reporting)
    reporting_line = None
    for sig in positive_reporting:
        if sig in desc_lower:
            positive_found.append(sig)
            positive_weighted += 3.0
            reporting_line = sig
            break

    # Extract general reporting line
    if not reporting_line:
        import re as _re
        rl_match = _re.search(
            r"(?:reports? to|reporting to(?: the)?)\s+(?:the\s+)?([A-Z][^\n,.]{5,60})",
            description
        )
        if rl_match:
            reporting_line = rl_match.group(0).strip()

    # ── Combine negatives ──
    all_negative_found = gl_found + strategy_found + industrial_found
    neg_weighted = gl_weighted + strategy_weighted + (len(industrial_found) * 3.0)

    # ── Determine scope assessment ──
    pos_count = len(positive_found)
    neg_count = len(all_negative_found)
    trans_count = len(transformation_found)

    # Industrial is always wrong_track
    if len(industrial_found) >= 2 and not has_corporate_procurement:
        scope_type = "industrial"
        assessment = "wrong_track"
        score_adj = -30
        confidence = min(0.9, 0.5 + len(industrial_found) * 0.1)
    elif len(industrial_found) >= 1 and pos_count == 0 and trans_count == 0:
        scope_type = "industrial"
        assessment = "wrong_track"
        score_adj = -30
        confidence = 0.6
    # Consulting — finance-transformation advisory at a pro-services firm.
    # Triggered when the role shows consulting context AND at least one
    # strong finance/transformation signal. Treat as a positive-fit scope
    # (the user's operator background is directly applicable to this work)
    # rather than letting it fall through to "strategy" and be penalized.
    elif (len(consulting_context_found) + consulting_title_hits >= 2
          and (strong_trans_count >= 1 or pos_count >= 2)):
        scope_type = "consulting"
        assessment = "match"
        score_adj = 8
        confidence = min(0.85, 0.45 + (len(consulting_context_found) + strong_trans_count) * 0.05)
    # Strategy track (but NOT if transformation signals are strong)
    elif len(strategy_found) >= 2 and pos_count <= 1 and trans_count <= 1:
        scope_type = "strategy"
        assessment = "wrong_track"
        score_adj = -30
        confidence = min(0.9, 0.5 + len(strategy_found) * 0.1)
    # Transformation / PMO — aspirational career target
    # Requires at least 1 STRONG transformation signal (finance-specific)
    # to avoid false positives on generic program management roles.
    # Check BEFORE GL/controller because transformation roles may mention
    # GL processes they're transforming.
    elif strong_trans_count >= 2 and trans_count >= 3 and neg_count <= 2:
        scope_type = "transformation_pmo"
        assessment = "strong_match"
        score_adj = 10
        confidence = min(0.9, 0.5 + trans_count * 0.05)
    elif strong_trans_count >= 1 and trans_count >= 2:
        scope_type = "transformation_pmo"
        assessment = "match"
        score_adj = 10
        confidence = min(0.8, 0.4 + trans_count * 0.05)
    elif strong_trans_count >= 1 and pos_count >= 1:
        # Strong transformation signal + AP/P2P signals = transformation with ops scope
        scope_type = "transformation_pmo"
        assessment = "match"
        score_adj = 10
        confidence = min(0.7, 0.4 + (trans_count + pos_count) * 0.05)
    # GL/controller — use weighted comparison
    elif gl_weighted > positive_weighted and len(gl_found) >= 2:
        scope_type = "gl_controller"
        assessment = "adjacent"
        score_adj = -20
        confidence = min(0.9, 0.4 + (gl_weighted - positive_weighted) * 0.05)
    elif len(gl_found) >= 2 and pos_count <= 1:
        scope_type = "gl_controller"
        assessment = "adjacent"
        score_adj = -20
        confidence = min(0.85, 0.4 + len(gl_found) * 0.1)
    # Mixed — both positive and negative signals
    elif pos_count >= 1 and neg_count >= 1 and abs(positive_weighted - neg_weighted) < 3.0:
        scope_type = "mixed"
        assessment = "mixed"
        score_adj = 0
        confidence = 0.4
    # Strong AP/P2P/T&E match
    elif pos_count >= 3 and neg_count <= 1:
        scope_type = "ap_p2p_te"
        assessment = "strong_match"
        score_adj = 15
        confidence = min(0.95, 0.6 + pos_count * 0.05)
    elif pos_count >= 2 and neg_count <= 2:
        scope_type = "ap_p2p_te"
        assessment = "match"
        score_adj = 5
        confidence = min(0.8, 0.5 + pos_count * 0.05)
    elif pos_count >= 1 and neg_count == 0:
        scope_type = "ap_p2p_te"
        assessment = "match"
        score_adj = 5
        confidence = 0.5
    # Single STRONG transformation signal with no other context
    elif strong_trans_count >= 1 and neg_count == 0:
        scope_type = "transformation_pmo"
        assessment = "match"
        score_adj = 10
        confidence = 0.4
    else:
        scope_type = "unknown"
        assessment = "unknown"
        score_adj = 0
        confidence = 0.2

    return {
        "scope_type": scope_type,
        "scope_assessment": assessment,
        "scope_confidence": round(confidence, 2),
        "scope_score_adj": score_adj,
        "positive_signals": positive_found,
        "negative_signals": all_negative_found,
        "transformation_signals": transformation_found,
        "reporting_line": reporting_line,
    }


def _get_known_companies() -> set[str]:
    """Load known company names from companies.yaml (cached)."""
    global _known_companies
    if _known_companies is None:
        _known_companies = set()
        try:
            with open(COMPANIES_PATH) as f:
                config = yaml.safe_load(f)
            for section in ("greenhouse", "lever", "ashby"):
                for entry in config.get(section, []) or []:
                    _known_companies.add(entry["name"].lower())
        except Exception:
            pass
    return _known_companies


def init_semantic(rebuild: bool = False) -> bool:
    """
    Initialize the semantic matcher. Returns True if available.
    Call once at startup; safe to call multiple times (no-ops after first).
    """
    global _semantic_matcher, _semantic_attempted
    if _semantic_attempted:
        return _semantic_matcher is not None

    _semantic_attempted = True
    try:
        from src.semantic_matcher import SemanticMatcher
        _semantic_matcher = SemanticMatcher(rebuild=rebuild)
        logger.info("Semantic matching enabled")
        return True
    except ImportError:
        logger.warning("sentence-transformers not installed — using keyword-only scoring")
        return False
    except Exception as e:
        logger.warning(f"Semantic matching unavailable: {e} — using keyword-only scoring")
        return False


# ── Helpers ──


def _count_matches(text: str, keywords: list[str]) -> int:
    """Count how many keywords appear in text (case-insensitive)."""
    text_lower = text.lower()
    return sum(1 for kw in keywords if kw.lower() in text_lower)


def _any_match(text: str, keywords: list[str]) -> bool:
    """Return True if any keyword appears in text."""
    text_lower = text.lower()
    return any(kw.lower() in text_lower for kw in keywords)


# ── Tiered Domain Detection ──

# Tier scores and their names
TIER_SCORES = {
    "tier1_p2p": 25,
    "tier1_p2p_ap": 30,  # P2P with AP bonus
    "tier1b_te": 22,
    "tier1c_o2c": 20,
    "tier1d_payroll": 18,
    "tier2_transformation": 28,  # Aspirational career target — ranks near tier1
    "tier3_general_finance": 8,
    "tier4_adjacent": -25,
    "tier5_non_finance": -40,
    "ambiguous": 0,
}


def detect_department_title_only(title: str, profile: dict | None = None) -> tuple[str, str]:
    """
    Fast title-only domain detection. Returns (tier_name, "title") or ("ambiguous", "none").
    Does NOT scan description — use detect_department() if title is ambiguous.
    """
    title_lower = title.lower()
    # Also check with "financial" → "finance" normalization
    title_norm = title_lower.replace("financial", "finance")
    domain = profile.get("domain", {}) if profile else {}

    # Tier 5 (non-finance) title check
    t5 = domain.get("tier5_non_finance", {})
    t5_title = t5.get("title_signals", [
        "marketing manager", "product manager", "sales manager",
        "customer support", "recruiting manager", "design manager",
        "engineering manager", "content manager", "growth manager",
        "brand manager", "community manager",
    ])
    if _any_match(title_lower, t5_title):
        all_finance_title = []
        for tier_key in ("tier1_p2p", "tier1b_te", "tier1c_o2c", "tier1d_payroll",
                         "tier2_transformation", "tier3_general_finance"):
            all_finance_title.extend(domain.get(tier_key, {}).get("title_signals", []))
        if not (_any_match(title_lower, all_finance_title) or _any_match(title_norm, all_finance_title)):
            return ("tier5_non_finance", "title")

    # Tier 4 (adjacent) title check
    t4 = domain.get("tier4_adjacent", {})
    t4_title = t4.get("title_signals", [
        "sales operations", "marketing operations", "revops",
        "hr operations", "people operations", "it manager",
        "customer success", "supply chain",
    ])
    if _any_match(title_lower, t4_title):
        all_finance_title = []
        for tier_key in ("tier1_p2p", "tier1b_te", "tier1c_o2c", "tier1d_payroll",
                         "tier2_transformation"):
            all_finance_title.extend(domain.get(tier_key, {}).get("title_signals", []))
        if not (_any_match(title_lower, all_finance_title) or _any_match(title_norm, all_finance_title)):
            return ("tier4_adjacent", "title")

    # Finance tiers — title signals
    for tier_key, defaults in [
        ("tier1_p2p", ["procure to pay", "p2p", "ptp", "source to pay", "s2p",
                       "procurement", "vendor management", "accounts payable",
                       "ap manager", "ap operations", "payments manager",
                       "cost intelligence", "cost management", "cost operations",
                       "finance operations", "financial operations"]),
        ("tier1b_te", ["travel and expense", "t&e", "expense management",
                       "corporate travel", "travel manager"]),
        ("tier1c_o2c", ["order to cash", "o2c", "otc", "accounts receivable",
                        "ar manager", "billing manager", "collections manager",
                        "quote to cash", "qtc"]),
        ("tier1d_payroll", ["payroll manager", "payroll operations", "payroll lead"]),
        ("tier2_transformation", ["finance transformation", "financial transformation",
                                  "finance pmo", "finance systems", "financial systems",
                                  "finance operations", "financial operations",
                                  "finance programs", "finance modernization",
                                  "gbs", "global business services", "global capability center", "gcc",
                                  "shared services", "financial shared services",
                                  "process transformation", "finance automation",
                                  "finance innovation", "controllership transformation",
                                  "systems transformation",
                                  "process excellence", "transformation pmo",
                                  "cost optimization", "accounting operations",
                                  "operating model transformation",
                                  "target operating model"]),
        ("tier3_general_finance", ["finance manager", "financial manager", "fp&a", "financial planning",
                                   "controller", "accounting manager", "internal audit",
                                   "treasury", "sox manager", "cost analyst"]),
    ]:
        t = domain.get(tier_key, {})
        signals = t.get("title_signals", defaults)
        if _any_match(title_lower, signals) or _any_match(title_norm, signals):
            # AP bonus check for tier1_p2p
            if tier_key == "tier1_p2p":
                ap_signals = t.get("ap_bonus_signals", [
                    "accounts payable", "ap operations", "ap manager",
                    "invoice automation", "ap close", "ap accrual",
                ])
                if _any_match(title_lower, ap_signals) or _any_match(title_norm, ap_signals):
                    return ("tier1_p2p_ap", "title")
            return (tier_key, "title")

    return ("ambiguous", "none")


def detect_department(title: str, description: str, profile: dict | None = None) -> tuple[str, str]:
    """
    Detect the functional department/tier of a job.

    Returns (tier_name, signal) where signal is "title" or "description".
    """
    title_lower = title.lower()
    desc_lower = description.lower()

    # Load domain config if profile provided, otherwise use hardcoded fallbacks
    domain = profile.get("domain", {}) if profile else {}

    # ── Title-first detection (strongest signal) ──

    # Check Tier 5 (non-finance) FIRST — title is authoritative
    t5 = domain.get("tier5_non_finance", {})
    t5_title = t5.get("title_signals", [
        "marketing manager", "product manager", "sales manager",
        "customer support", "recruiting manager", "design manager",
        "engineering manager", "content manager", "growth manager",
        "brand manager", "community manager",
    ])
    if _any_match(title_lower, t5_title):
        # Exception: if title also has a finance signal, don't penalize
        all_finance_title = []
        for tier_key in ("tier1_p2p", "tier1b_te", "tier1c_o2c", "tier1d_payroll",
                         "tier2_transformation", "tier3_general_finance"):
            all_finance_title.extend(domain.get(tier_key, {}).get("title_signals", []))
        if not _any_match(title_lower, all_finance_title):
            return ("tier5_non_finance", "title")

    # Check Tier 4 (adjacent)
    t4 = domain.get("tier4_adjacent", {})
    t4_title = t4.get("title_signals", [
        "sales operations", "marketing operations", "revops",
        "hr operations", "people operations", "it manager",
        "customer success", "supply chain",
    ])
    if _any_match(title_lower, t4_title):
        # "Revenue Operations" could be finance — check for finance title signals
        all_finance_title = []
        for tier_key in ("tier1_p2p", "tier1b_te", "tier1c_o2c", "tier1d_payroll",
                         "tier2_transformation"):
            all_finance_title.extend(domain.get(tier_key, {}).get("title_signals", []))
        if not _any_match(title_lower, all_finance_title):
            # Check description for strong finance signals before penalizing
            fin_desc_count = 0
            for tier_key in ("tier1_p2p", "tier1b_te", "tier1c_o2c",
                             "tier2_transformation"):
                fin_desc_count += _count_matches(
                    desc_lower,
                    domain.get(tier_key, {}).get("description_signals", []),
                )
            if fin_desc_count >= 3:
                return ("tier3_general_finance", "description")
            return ("tier4_adjacent", "title")

    # Check finance tiers in title (most specific first)
    # Tier 1: P2P
    t1 = domain.get("tier1_p2p", {})
    t1_title = t1.get("title_signals", [
        "procure to pay", "p2p", "ptp", "source to pay", "s2p",
        "procurement", "vendor management", "accounts payable",
        "ap manager", "ap operations", "payments manager",
    ])
    if _any_match(title_lower, t1_title):
        # Check AP bonus
        ap_signals = t1.get("ap_bonus_signals", [
            "accounts payable", "ap operations", "ap manager",
            "invoice automation", "ap close", "ap accrual",
        ])
        if _any_match(title_lower, ap_signals) or _any_match(desc_lower, ap_signals):
            return ("tier1_p2p_ap", "title")
        return ("tier1_p2p", "title")

    # Tier 1B: T&E
    t1b = domain.get("tier1b_te", {})
    t1b_title = t1b.get("title_signals", [
        "travel and expense", "t&e", "expense management",
        "corporate travel", "travel manager",
    ])
    if _any_match(title_lower, t1b_title):
        return ("tier1b_te", "title")

    # Tier 1C: O2C
    t1c = domain.get("tier1c_o2c", {})
    t1c_title = t1c.get("title_signals", [
        "order to cash", "o2c", "otc", "accounts receivable",
        "ar manager", "billing manager", "collections manager",
        "quote to cash", "qtc",
    ])
    if _any_match(title_lower, t1c_title):
        return ("tier1c_o2c", "title")

    # Tier 1D: Payroll
    t1d = domain.get("tier1d_payroll", {})
    t1d_title = t1d.get("title_signals", [
        "payroll manager", "payroll operations", "payroll lead",
    ])
    if _any_match(title_lower, t1d_title):
        return ("tier1d_payroll", "title")

    # Tier 2: Finance Transformation / PMO
    t2 = domain.get("tier2_transformation", {})
    t2_title = t2.get("title_signals", [
        "finance transformation", "finance pmo", "finance systems",
        "finance programs", "finance modernization",
        "gbs", "global business services", "global capability center", "gcc",
        "shared services", "process transformation", "finance automation",
        "finance innovation", "controllership transformation",
        "systems transformation", "process excellence",
        "transformation pmo", "operating model transformation",
        "target operating model",
    ])
    if _any_match(title_lower, t2_title):
        return ("tier2_transformation", "title")

    # Tier 3: General Finance
    t3 = domain.get("tier3_general_finance", {})
    t3_title = t3.get("title_signals", [
        "finance manager", "fp&a", "financial planning",
        "controller", "accounting manager", "internal audit",
        "treasury", "sox manager",
    ])
    if _any_match(title_lower, t3_title):
        return ("tier3_general_finance", "title")

    # ── Description-based detection (weaker, for generic titles) ──

    t1_desc = t1.get("description_signals", [])
    t1b_desc = t1b.get("description_signals", [])
    t1c_desc = t1c.get("description_signals", [])
    t1d_desc = t1d.get("description_signals", [])
    t2_desc = t2.get("description_signals", [])
    t3_desc = t3.get("description_signals", [])
    t5_desc = t5.get("description_signals", [])

    t1_hits = _count_matches(desc_lower, t1_desc)
    t1b_hits = _count_matches(desc_lower, t1b_desc)
    t1c_hits = _count_matches(desc_lower, t1c_desc)
    t1d_hits = _count_matches(desc_lower, t1d_desc)
    t2_hits = _count_matches(desc_lower, t2_desc)
    t3_hits = _count_matches(desc_lower, t3_desc)
    t5_hits = _count_matches(desc_lower, t5_desc)

    # Need 3+ description signals for specific tiers, 2+ for general
    if t1_hits >= 3:
        ap_signals = t1.get("ap_bonus_signals", [])
        if _any_match(desc_lower, ap_signals):
            return ("tier1_p2p_ap", "description")
        return ("tier1_p2p", "description")
    if t1b_hits >= 2:
        return ("tier1b_te", "description")
    if t1c_hits >= 3:
        return ("tier1c_o2c", "description")
    if t1d_hits >= 2:
        return ("tier1d_payroll", "description")
    if t2_hits >= 3:
        return ("tier2_transformation", "description")
    if t3_hits >= 2:
        return ("tier3_general_finance", "description")

    # Non-finance by description
    if t5_hits >= 2 and (t1_hits + t1b_hits + t1c_hits + t1d_hits + t2_hits + t3_hits) == 0:
        return ("tier5_non_finance", "description")

    return ("ambiguous", "none")


def _domain_score(tier: str, signal: str) -> int:
    """Score based on detected tier. Range: -40 to +30."""
    base = TIER_SCORES.get(tier, 0)
    # Description-only detection is less confident for positive tiers
    if signal == "description" and base > 0:
        base = int(base * 0.7)
    return base


# ── Transformation & AI Bonus ──


def _transformation_bonus(job: Job, profile: dict) -> int:
    """
    Score 0-20 for transformation, AI, and automation signals.
    AI/automation: +3 each, max 12. Process transformation: +2 each, max 8.
    """
    text = f"{job.title} {job.description}".lower()
    trans = profile.get("transformation_signals", {})

    # AI & Automation signals (+3 each, max 12)
    ai_signals = trans.get("ai_automation", [
        "artificial intelligence", "intelligent automation",
        "robotic process automation", "rpa",
        "ai-first", "ai-enabled",
        "automation anywhere", "uipath", "kofax",
    ])
    ai_pts = 0
    for sig in ai_signals:
        if sig.lower() in text:
            ai_pts += 3

    # Special handling for "AI" — must be in operations/finance context,
    # not ML engineering
    if ai_pts == 0 and re.search(r'\bai\b', text):
        # Check it's not in an engineering context
        eng_context = any(w in text for w in [
            "ml engineer", "machine learning engineer", "ai engineer",
            "ai researcher", "ai/ml", "training data",
        ])
        if not eng_context:
            ai_pts += 3

    ai_pts = min(ai_pts, 12)

    # Process Transformation signals (+2 each, max 8)
    proc_signals = trans.get("process_transformation", [
        "process improvement", "process optimization", "process redesign",
        "transformation roadmap", "change management",
        "continuous improvement", "future state design",
        "standardization", "digitization", "lean", "six sigma",
    ])
    proc_pts = 0
    for sig in proc_signals:
        if sig.lower() in text:
            proc_pts += 2
    proc_pts = min(proc_pts, 8)

    return min(ai_pts + proc_pts, 20)


# ── Single-pass description analyzer ──


def analyze_description(desc_lower: str, profile: dict, mode: str = "keywords") -> dict:
    """
    Scan a job description once and extract all relevant signals.

    Modes:
        "keywords" — extract keyword hits, domain description signals,
                     transformation/AI signals (used in Pass 1.5)
        "full"     — everything in "keywords" plus management/role-fit
                     description signals (used in Pass 2)

    Returns dict with:
        keyword_pts: int (0-10)
        domain_desc_tier: str | None (tier name if description signals hit threshold)
        domain_desc_hits: dict[str, int] (tier -> hit count)
        trans_ai_pts: int (0-12)
        trans_proc_pts: int (0-8)
        role_fit_desc_pts: int (0-15, only in "full" mode)
        ap_bonus: bool (AP signals found in description)
    """
    domain = profile.get("domain", {}) if profile else {}
    keywords_cfg = profile.get("keywords", {}) if profile else {}
    trans = profile.get("transformation_signals", {}) if profile else {}
    role_fit_cfg = profile.get("role_fit", {}) if profile else {}

    result = {
        "keyword_pts": 0,
        "domain_desc_tier": None,
        "domain_desc_hits": {},
        "trans_ai_pts": 0,
        "trans_proc_pts": 0,
        "role_fit_desc_pts": 0,
        "ap_bonus": False,
    }

    # ── Keywords (high/medium/low) ──
    high = keywords_cfg.get("high_weight", [])
    medium = keywords_cfg.get("medium_weight", [])
    low = keywords_cfg.get("low_weight", [])

    high_pts = sum(2 for kw in high if kw.lower() in desc_lower)
    medium_pts = sum(1 for kw in medium if kw.lower() in desc_lower)
    low_pts = sum(1 for kw in low if kw.lower() in desc_lower)
    result["keyword_pts"] = min(high_pts, 5) + min(medium_pts, 3) + min(low_pts, 2)

    # ── Domain description signals (all tiers in one pass) ──
    tier_configs = [
        ("tier1_p2p", 3),
        ("tier1b_te", 2),
        ("tier1c_o2c", 3),
        ("tier1d_payroll", 2),
        ("tier2_transformation", 3),
        ("tier3_general_finance", 2),
        ("tier5_non_finance", 2),
    ]
    for tier_key, _threshold in tier_configs:
        t = domain.get(tier_key, {})
        signals = t.get("description_signals", [])
        hits = sum(1 for s in signals if s.lower() in desc_lower)
        if hits:
            result["domain_desc_hits"][tier_key] = hits

    # Determine winning description tier (most specific first)
    hits = result["domain_desc_hits"]
    if hits.get("tier1_p2p", 0) >= 3:
        result["domain_desc_tier"] = "tier1_p2p"
    elif hits.get("tier1b_te", 0) >= 2:
        result["domain_desc_tier"] = "tier1b_te"
    elif hits.get("tier1c_o2c", 0) >= 3:
        result["domain_desc_tier"] = "tier1c_o2c"
    elif hits.get("tier1d_payroll", 0) >= 2:
        result["domain_desc_tier"] = "tier1d_payroll"
    elif hits.get("tier2_transformation", 0) >= 3:
        result["domain_desc_tier"] = "tier2_transformation"
    elif hits.get("tier3_general_finance", 0) >= 2:
        result["domain_desc_tier"] = "tier3_general_finance"
    elif hits.get("tier5_non_finance", 0) >= 2:
        # Only tier5 if NO finance signals at all
        finance_total = sum(v for k, v in hits.items() if k != "tier5_non_finance")
        if finance_total == 0:
            result["domain_desc_tier"] = "tier5_non_finance"

    # AP bonus check in description
    ap_signals = domain.get("tier1_p2p", {}).get("ap_bonus_signals", [
        "accounts payable", "ap operations", "ap manager",
        "invoice automation", "ap close", "ap accrual",
    ])
    result["ap_bonus"] = any(s.lower() in desc_lower for s in ap_signals)

    # ── Transformation & AI signals ──
    ai_signals = trans.get("ai_automation", [
        "artificial intelligence", "intelligent automation",
        "robotic process automation", "rpa",
        "ai-first", "ai-enabled",
        "automation anywhere", "uipath", "kofax",
    ])
    ai_pts = sum(3 for s in ai_signals if s.lower() in desc_lower)
    # "AI" in non-engineering context
    if ai_pts == 0 and re.search(r'\bai\b', desc_lower):
        eng_context = any(w in desc_lower for w in [
            "ml engineer", "machine learning engineer", "ai engineer",
            "ai researcher", "ai/ml", "training data",
        ])
        if not eng_context:
            ai_pts = 3
    result["trans_ai_pts"] = min(ai_pts, 12)

    proc_signals = trans.get("process_transformation", [
        "process improvement", "process optimization", "process redesign",
        "transformation roadmap", "change management",
        "continuous improvement", "future state design",
        "standardization", "digitization", "lean", "six sigma",
    ])
    result["trans_proc_pts"] = min(sum(2 for s in proc_signals if s.lower() in desc_lower), 8)

    # ── Role fit description signals (only in "full" mode) ──
    if mode == "full":
        pos_desc = role_fit_cfg.get("positive_description_keywords", [])
        desc_bonus = sum(5 for kw in pos_desc if kw.lower() in desc_lower)
        result["role_fit_desc_pts"] = min(desc_bonus, 15)

    return result


# ── Scoring Components ──


def _normalize_title(title: str) -> str:
    """Normalize a title for matching: strip stopwords, canonicalize synonyms."""
    t = title.lower()
    # Remove common stopwords that don't affect meaning
    t = re.sub(r'\b(of|and|the|for|in|&)\b', ' ', t)
    # Canonicalize synonyms: "financial" → "finance"
    t = re.sub(r'\bfinancial\b', 'finance', t)
    # Collapse whitespace
    return re.sub(r'\s+', ' ', t).strip()


def _title_score(job_title: str, profile: dict, semantic: bool) -> int:
    """Score based on title match. Max 15 (semantic) or 15 (fallback)."""
    title_lower = job_title.lower()
    title_norm = _normalize_title(job_title)
    target_titles = [t.lower() for t in profile.get("target_titles", [])]
    target_norms = [_normalize_title(t) for t in profile.get("target_titles", [])]

    # Exact match (raw or normalized)
    for target, target_n in zip(target_titles, target_norms):
        if title_lower == target or title_norm == target_n:
            return 15

    # "Senior Manager" / "Director" with domain bigram (near-exact match)
    for prefix in ("senior manager", "director"):
        if prefix in title_norm:
            for target_n in target_norms:
                if prefix in target_n:
                    target_words = target_n.replace(prefix, "").split()
                    if target_words:
                        domain = " ".join(target_words).strip()
                        if domain and domain in title_norm:
                            return 15

    # Check for 2+ word overlap with any target title (normalized)
    for target_n in target_norms:
        target_words = target_n.split()
        bigrams = [
            f"{target_words[i]} {target_words[i+1]}"
            for i in range(len(target_words) - 1)
        ]
        for bigram in bigrams:
            if bigram in title_norm:
                return 10

    # "Manager" / "Director" / "Lead" / "Head" + domain word
    domain_words = [
        "finance", "financial", "procurement", "p2p", "procure", "pay",
        "operations", "transformation", "shared services", "gbs",
        "capability", "pmo", "accounts", "payable", "cost",
    ]
    mgmt_titles = ("manager", "director", "lead", "head")
    if any(mt in title_lower for mt in mgmt_titles):
        for word in domain_words:
            if word in title_lower:
                return 7

    return 0


def _keyword_score(job: Job, profile: dict, semantic: bool) -> int:
    """Score based on keyword matches. Max 10."""
    text = f"{job.title} {job.description}".lower()
    keywords = profile.get("keywords", {})

    high = keywords.get("high_weight", [])
    medium = keywords.get("medium_weight", [])
    low = keywords.get("low_weight", [])

    high_pts = sum(2 for kw in high if kw.lower() in text)
    medium_pts = sum(1 for kw in medium if kw.lower() in text)
    low_pts = sum(1 for kw in low if kw.lower() in text)

    return min(high_pts, 5) + min(medium_pts, 3) + min(low_pts, 2)


def _location_score(job_location: str, profile: dict, semantic: bool) -> tuple[int, str]:
    """Score based on location tiers. Returns (score, tier_label).

    Tiers:
      primary match  → +15, "tier1"
      tier_1         → +15, "tier1"
      tier_2         → +8,  "tier2"
      US other       → +3,  "us_other"
      Developed intl → +3,  "intl_ok"
      tier_3         → -40, "tier3"
      Unknown/empty  → 0,   "unknown"
      Anything else  → -15, "intl_other"

    Edge case: "Remote - Bangalore" → if "remote" appears before the city,
    treat as remote (tier1). If city appears first with remote as modifier,
    score as neutral (0).
    """
    loc = (job_location or "").lower().strip()
    location_config = profile.get("location", {})

    if not loc or loc in ("unknown",):
        return 0, "unknown"

    tier3 = [t.lower() for t in location_config.get("tier_3_excluded", [])]
    tier1 = [t.lower() for t in location_config.get("tier_1_preferred", [])]
    tier2 = [t.lower() for t in location_config.get("tier_2_would_relocate", [])]

    # ── Handle "Remote + excluded city" edge case ──
    has_remote = "remote" in loc or "hybrid" in loc
    has_tier3 = any(ex in loc for ex in tier3)

    if has_remote and has_tier3:
        # "Remote" before city name → treat as remote (tier1)
        remote_pos = loc.find("remote") if "remote" in loc else loc.find("hybrid")
        tier3_pos = min((loc.find(ex) for ex in tier3 if ex in loc), default=999)
        if remote_pos < tier3_pos:
            return 15, "tier1"
        # City first, remote as modifier → neutral
        return 0, "unknown"

    # ── Check tier 3 FIRST — hard exclusion ──
    if has_tier3:
        return -40, "tier3"

    # ── Check primary ──
    primary = location_config.get("primary", "").lower()
    if primary and primary in loc:
        return 15, "tier1"

    # ── Check tier 1 — preferred ──
    for place in tier1:
        if place in loc:
            return 15, "tier1"

    # ── Remote/Hybrid anywhere (not caught above) ──
    if has_remote:
        return 15, "tier1"

    # ── Check tier 2 — would relocate ──
    for place in tier2:
        if place in loc:
            return 8, "tier2"

    # ── US locations not in tier 1 or 2 ──
    us_signals = ["usa", "united states", ", ca", ", ny", ", wa", ", tx",
                  ", co", ", ma", ", il", ", ga", ", or", ", fl", ", nc",
                  ", va", ", az", ", pa", ", oh", ", mn", ", mi", ", ct",
                  ", nj", ", md", ", ut"]
    for signal in us_signals:
        if signal in loc:
            return 3, "us_other"

    # ── Developed countries not specifically in tier 2 cities ──
    developed = ["uk", "united kingdom", "germany", "france", "netherlands",
                 "sweden", "norway", "denmark", "finland", "austria",
                 "belgium", "switzerland", "japan", "south korea", "israel",
                 "australia", "new zealand", "canada", "ireland", "spain",
                 "italy", "czech", "poland", "portugal"]
    for country in developed:
        if country in loc:
            return 3, "intl_ok"

    # ── Anything else — non-preferred international ──
    return -15, "intl_other"


def _recency_score(posted_date: str | None) -> int:
    """Score 0-5 based on how recently the job was posted."""
    if not posted_date:
        return 0

    try:
        clean = posted_date.strip()
        if "T" in clean:
            dt = datetime.fromisoformat(clean.replace("Z", "+00:00"))
        else:
            dt = datetime.fromisoformat(clean).replace(tzinfo=timezone.utc)

        days_ago = (datetime.now(timezone.utc) - dt).days

        if days_ago <= 1:
            return 5
        elif days_ago <= 7:
            return 3
        elif days_ago <= 30:
            return 1
        return 0
    except (ValueError, TypeError):
        return 0


def _semantic_score(similarity: float) -> int:
    """Map cosine similarity (0.0-1.0) to points (0-10)."""
    if similarity >= 0.6:
        return 10
    elif similarity >= 0.5:
        return 8
    elif similarity >= 0.4:
        return 6
    elif similarity >= 0.3:
        return 4
    elif similarity >= 0.2:
        return 2
    return 0


def _role_fit_title_only(title_lower: str, profile: dict) -> int:
    """Title-only role fit scoring. Range: -30 to +10. No description scan."""
    role_fit = profile.get("role_fit", {})
    neg = role_fit.get("negative_title_keywords", {})
    pos_titles = role_fit.get("positive_title_keywords", [])

    penalty = 0
    hard_exclude = [k.lower() for k in neg.get("hard_exclude", [])]
    for keyword in hard_exclude:
        if keyword in title_lower:
            if keyword == "technical" and "program manager" in title_lower:
                continue
            penalty = -30
            break

    if penalty == 0:
        soft_exclude = [k.lower() for k in neg.get("soft_exclude", [])]
        for keyword in soft_exclude:
            if keyword in title_lower:
                penalty = -20
                break

    bonus = 0
    for keyword in pos_titles:
        if keyword.lower() in title_lower:
            bonus = 10
            break

    return penalty + bonus


def _role_fit_description(desc_lower: str, profile: dict) -> int:
    """Description-only role fit bonus. Range: 0 to +15. Adds to title score."""
    pos_desc = profile.get("role_fit", {}).get("positive_description_keywords", [])
    desc_bonus = 0
    for keyword in pos_desc:
        if keyword.lower() in desc_lower:
            desc_bonus += 5
    return min(desc_bonus, 15)


def _role_fit_score(job: Job, profile: dict) -> int:
    """Full role fit scoring (title + description). Range: -30 to +15."""
    return (_role_fit_title_only(job.title.lower(), profile)
            + _role_fit_description(job.description.lower(), profile))


# ── Pass thresholds ──

# Pass 0: instant reject if title-only score is hopelessly negative
_PASS0_REJECT_THRESHOLD = -10

# Pass 1: early exit if title-only score (domain+title+role+location) is too low
_PASS1_EARLY_EXIT = 20

# Pass 1.5 → 2: need at least this to justify semantic encoding
# Max semantic bonus is 10, so need >= 40 to reach 50 (and >= 50 for 60 with enrichment)
_SEMANTIC_CANDIDATE_THRESHOLD = 40

# Jobs must score at least 60 to get salary/deadline/enrichment data stored
_ENRICHMENT_THRESHOLD = 60


def score_jobs(jobs: list[Job], profile: dict, db=None) -> tuple[
    list[tuple[Job, int]], dict[str, dict], dict[str, dict], dict[str, dict], dict[str, dict]
]:
    """
    Score each job against the profile using a five-pass strategy.

    PASS 0 (instant reject): blocked companies, hard-exclude titles,
    exclude_titles filter, clear non-finance titles → skip immediately.

    PASS 1 (title-only fast score): domain (title-only first, description
    fallback only if ambiguous), title match, role fit (title-only),
    location, recency, company bonus. Early exit if < 20.

    PASS 1.5 (keyword + description scan): Single-pass description
    analysis for keywords, transformation signals, and domain refinement.
    Filter: pre_semantic < 40 won't proceed to Pass 2.

    PASS 2 (full scoring, candidates only): semantic encoding,
    salary extraction, deadline extraction, description role-fit
    refinement. Only for pre_semantic >= 40.

    PASS 3 (enrichment): only 60+ jobs get salary/deadline data returned.

    Returns:
        scored: list of (Job, score) tuples with scores 0-100
        salaries: dict of job_id -> salary data (60+ jobs only)
        deadlines: dict of job_id -> deadline data (60+ jobs only)
        gap_fits: dict of job_id -> gap-fit data (all Pass 2 candidates)
        scopes: dict of job_id -> scope analysis data (all analyzed jobs)
    """
    import time as _time
    known_companies = _get_known_companies()
    use_semantic = _semantic_matcher is not None

    # Pre-compute filter lists
    exclude_titles = [t.lower() for t in profile.get("filters", {}).get("exclude_titles", [])]
    hard_exclude = [k.lower() for k in profile.get("role_fit", {}).get(
        "negative_title_keywords", {}).get("hard_exclude", [])]

    # ── PASS 0: Instant reject ──
    t0 = _time.time()
    pass0_survivors = []
    p0_blocked = 0
    p0_title_excluded = 0
    p0_hard_excluded = 0
    p0_nonfinance = 0

    for job in jobs:
        title_lower = job.title.lower()

        # Blocked company
        if is_blocked(job.company):
            p0_blocked += 1
            continue

        # Excluded title patterns (intern, director, VP, engineer, etc.)
        if any(ex in title_lower for ex in exclude_titles):
            p0_title_excluded += 1
            continue

        # Hard-exclude role keywords (Engineer, Developer, etc.)
        excluded = False
        for kw in hard_exclude:
            if kw in title_lower:
                # Exception: "technical program manager" is OK
                if kw == "technical" and "program manager" in title_lower:
                    continue
                excluded = True
                break
        if excluded:
            p0_hard_excluded += 1
            continue

        # Title-only domain: clear non-finance titles get rejected early
        tier_title, _ = detect_department_title_only(title_lower, profile)
        if tier_title == "tier5_non_finance":
            p0_nonfinance += 1
            continue

        pass0_survivors.append((job, tier_title))

    t_pass0 = _time.time() - t0
    p0_rejected = p0_blocked + p0_title_excluded + p0_hard_excluded + p0_nonfinance

    # ── PASS 1: Title-only fast score ──
    t0 = _time.time()
    pass1_results = []
    tier_counts = {}
    p1_early_exit = 0

    for job, tier_title in pass0_survivors:
        title_lower = job.title.lower()

        # Domain score: use title-only result, or "ambiguous" needs description later
        if tier_title != "ambiguous":
            domain_pts = _domain_score(tier_title, "title")
            tier_counts[tier_title] = tier_counts.get(tier_title, 0) + 1
        else:
            # Ambiguous title — assign 0 domain for now, refine in Pass 1.5
            domain_pts = 0
            tier_counts["ambiguous"] = tier_counts.get("ambiguous", 0) + 1

        title_pts = _title_score(job.title, profile, use_semantic)
        role_pts = _role_fit_title_only(title_lower, profile)
        location_pts, location_tier = _location_score(job.location, profile, use_semantic)
        recency_pts = _recency_score(job.posted_date)
        company_bonus = 3 if job.company.lower() in known_companies else 0

        title_score = domain_pts + title_pts + role_pts + location_pts + recency_pts + company_bonus

        # Early exit: if title-only score is too low, no description scan will save it
        # (max from Pass 1.5: keyword=10, trans=20, domain_refinement≈22)
        if title_score < _PASS1_EARLY_EXIT:
            p1_early_exit += 1
            # Still add to results with title-only score (won't reach 40 threshold)
            pass1_results.append((job, title_score, tier_title))
            continue

        pass1_results.append((job, title_score, tier_title))

    t_pass1 = _time.time() - t0

    # ── PASS 1.5: Keyword + description scan (single-pass analyzer) + scope analysis ──
    t0 = _time.time()
    pass15_results = []  # (job, combined_score)
    p15_analyzed = 0
    scope_results: dict[str, dict] = {}  # job_id -> scope data

    for job, title_score, tier_title in pass1_results:
        # Jobs below early exit threshold skip description scan
        if title_score < _PASS1_EARLY_EXIT:
            pass15_results.append((job, max(0, title_score)))
            continue

        desc_lower = job.description.lower() if job.description else ""
        analysis = analyze_description(desc_lower, profile, mode="keywords")
        p15_analyzed += 1

        # ── Scope analysis (Pass 1.5 addition) ──
        scope = analyze_role_scope(job.description or "")
        scope_results[job.job_id] = scope

        # Refine domain if title was ambiguous
        refined_domain_pts = 0
        if tier_title == "ambiguous" and analysis["domain_desc_tier"]:
            desc_tier = analysis["domain_desc_tier"]
            refined_domain_pts = _domain_score(desc_tier, "description")
            # Update tier counts
            tier_counts["ambiguous"] = tier_counts.get("ambiguous", 1) - 1
            tier_counts[desc_tier] = tier_counts.get(desc_tier, 0) + 1
        elif tier_title == "tier1_p2p" and analysis["ap_bonus"]:
            # Upgrade to AP bonus variant
            refined_domain_pts = TIER_SCORES["tier1_p2p_ap"] - TIER_SCORES["tier1_p2p"]

        # Title-based transformation bonus (check title keywords too)
        title_lower = job.title.lower()
        trans_title_ai = 0
        ai_signals_cfg = profile.get("transformation_signals", {}).get("ai_automation", [])
        for sig in ai_signals_cfg:
            if sig.lower() in title_lower:
                trans_title_ai += 3
        trans_title_ai = min(trans_title_ai, 12)

        # Combine title AI pts with description AI pts (don't double-count)
        trans_ai = max(trans_title_ai, analysis["trans_ai_pts"])
        trans_proc = analysis["trans_proc_pts"]
        trans_pts = min(trans_ai + trans_proc, 20)

        # Context-aware tool matching: only give keyword bonus if scope is the user's domain
        # Tools like Tipalti, Coupa, NetSuite span AP and GL — only boost in AP context
        keyword_pts = analysis["keyword_pts"]
        if scope["scope_assessment"] in ("adjacent", "wrong_track"):
            # Reduce keyword bonus — tools are being used in wrong domain context
            keyword_pts = max(0, keyword_pts // 2)

        # Keyword score includes both title and description
        title_kw_pts = 0
        keywords_cfg = profile.get("keywords", {})
        for kw in keywords_cfg.get("high_weight", []):
            if kw.lower() in title_lower:
                title_kw_pts += 2
        for kw in keywords_cfg.get("medium_weight", []):
            if kw.lower() in title_lower:
                title_kw_pts += 1
        # Cap title keyword contribution, then combine
        keyword_pts = min(keyword_pts + min(title_kw_pts, 3), 10)

        # Apply scope score adjustment
        scope_adj = scope["scope_score_adj"]

        combined = title_score + refined_domain_pts + trans_pts + keyword_pts + scope_adj
        pass15_results.append((job, combined))

    t_pass15 = _time.time() - t0

    # Identify candidates for Pass 2
    candidates = [(job, ps) for job, ps in pass15_results
                  if ps >= _SEMANTIC_CANDIDATE_THRESHOLD]
    non_candidates = [(job, ps) for job, ps in pass15_results
                      if ps < _SEMANTIC_CANDIDATE_THRESHOLD]

    # ── PASS 2: Full scoring (semantic + salary + deadline + description role fit) ──
    candidate_jobs = [job for job, _ in candidates]

    # 2a. Description role-fit refinement (single-pass "full" mode)
    t0 = _time.time()
    role_fit_desc_pts: dict[str, int] = {}
    for job in candidate_jobs:
        desc_lower = job.description.lower() if job.description else ""
        full_analysis = analyze_description(desc_lower, profile, mode="full")
        role_fit_desc_pts[job.job_id] = full_analysis["role_fit_desc_pts"]
    t_rolefitdesc = _time.time() - t0

    # 2b. Semantic scoring
    t0 = _time.time()
    semantic_scores: dict[str, float] = {}
    sem_new = 0
    sem_cached = 0
    if use_semantic and candidate_jobs:
        try:
            cached_scores = {}
            if db:
                job_ids = [j.job_id for j in candidate_jobs]
                cached_scores = db.get_cached_semantic_scores(job_ids)

            semantic_scores = _semantic_matcher.score_jobs(
                candidate_jobs, cached_scores=cached_scores
            )

            if db and hasattr(_semantic_matcher, 'new_scores') and _semantic_matcher.new_scores:
                sem_new = len(_semantic_matcher.new_scores)
                sem_cached = len(candidate_jobs) - sem_new
                db.save_semantic_scores(_semantic_matcher.new_scores)
        except Exception as e:
            logger.warning(f"Semantic scoring failed, falling back: {e}")
            use_semantic = False
    t_semantic = _time.time() - t0

    # 2c. Salary extraction (candidates only)
    t0 = _time.time()
    candidate_salaries: dict[str, dict] = {}
    sal_found = 0
    for job in candidate_jobs:
        sal = extract_salary(job.description)
        if sal:
            candidate_salaries[job.job_id] = sal
            sal_found += 1
    t_salary = _time.time() - t0

    # 2d. Deadline extraction (candidates only)
    t0 = _time.time()
    candidate_deadlines: dict[str, dict] = {}
    dl_found = 0
    for job in candidate_jobs:
        dl = extract_deadline(job.description)
        staleness = compute_staleness(job.posted_date, None)
        candidate_deadlines[job.job_id] = {
            "deadline_date": dl["deadline_date"] if dl else None,
            "deadline_raw": dl["deadline_raw"] if dl else None,
            "urgency": dl["urgency"] if dl else "open",
            "staleness": staleness,
        }
        if dl and dl.get("deadline_date"):
            dl_found += 1
    t_deadline = _time.time() - t0

    # 2e. Gap-fit analysis (candidates only)
    t0 = _time.time()
    candidate_gap_fits: dict[str, dict] = {}
    gf_count = 0
    for job in candidate_jobs:
        gf = calculate_gap_fit(job.title, job.description, job.company)
        candidate_gap_fits[job.job_id] = gf
        gf_count += 1
    t_gapfit = _time.time() - t0

    # ── Combine scores ──
    scored = []

    # Candidates: pre_semantic + semantic + description role fit
    for job, pre_semantic in candidates:
        sem_pts = 0
        if use_semantic:
            sim = semantic_scores.get(job.job_id, 0.0)
            sem_pts = _semantic_score(sim)
        desc_role_pts = role_fit_desc_pts.get(job.job_id, 0)
        total = pre_semantic + sem_pts + desc_role_pts
        scored.append((job, max(0, min(total, 100))))

    # Non-candidates: score is final
    for job, pre_semantic in non_candidates:
        scored.append((job, max(0, min(pre_semantic, 100))))

    # ── PASS 3: Enrichment data — only keep for 60+ jobs ──
    enriched_salaries: dict[str, dict] = {}
    enriched_deadlines: dict[str, dict] = {}
    enriched_gap_fits: dict[str, dict] = {}
    enriched_scopes: dict[str, dict] = {}
    enriched_count = 0

    for job, score in scored:
        # Scope data is enriched for ALL scored jobs (not just 60+)
        sc = scope_results.get(job.job_id)
        if sc:
            enriched_scopes[job.job_id] = sc

        if score >= _ENRICHMENT_THRESHOLD:
            enriched_count += 1
            sal = candidate_salaries.get(job.job_id)
            if sal:
                enriched_salaries[job.job_id] = sal
            dl = candidate_deadlines.get(job.job_id)
            if dl:
                enriched_deadlines[job.job_id] = dl
            gf = candidate_gap_fits.get(job.job_id)
            if gf:
                enriched_gap_fits[job.job_id] = gf

    # ── Logging ──
    logger.info(
        f"Scoring breakdown:\n"
        f"  Pass 0 (instant reject): {p0_rejected:,} rejected "
        f"(blocked={p0_blocked}, title_excl={p0_title_excluded}, "
        f"hard_excl={p0_hard_excluded}, non_finance={p0_nonfinance}) "
        f"→ {len(pass0_survivors):,} survivors in {t_pass0:.2f}s\n"
        f"  Pass 1 (title-only):     {len(pass0_survivors):,} jobs in {t_pass1:.2f}s "
        f"({p1_early_exit:,} early exits below {_PASS1_EARLY_EXIT})\n"
        f"  Pass 1.5 (desc scan):    {p15_analyzed:,} jobs analyzed in {t_pass15:.2f}s\n"
        f"  Pass 2 candidates:       {len(candidates):,} jobs (pre-semantic >= {_SEMANTIC_CANDIDATE_THRESHOLD})\n"
        f"  Pass 2 (role fit desc):  {len(candidate_jobs):,} jobs in {t_rolefitdesc:.2f}s\n"
        f"  Pass 2 (semantic):       {len(candidate_jobs):,} jobs in {t_semantic:.2f}s "
        f"({sem_new} new, {sem_cached} cached)\n"
        f"  Pass 2 (salary parse):   {len(candidate_jobs):,} jobs in {t_salary:.2f}s ({sal_found} found)\n"
        f"  Pass 2 (deadline parse): {len(candidate_jobs):,} jobs in {t_deadline:.2f}s ({dl_found} found)\n"
        f"  Pass 2 (gap-fit):        {len(candidate_jobs):,} jobs in {t_gapfit:.2f}s ({gf_count} scored)\n"
        f"  Pass 3 (60+ enrichment): {enriched_count:,} jobs"
    )

    if scored:
        scores = [s for _, s in scored]
        logger.info(
            f"Scored {len(scored)} jobs — "
            f"top: {max(scores)}, avg: {sum(scores) / len(scores):.0f}, "
            f"min: {min(scores)}"
        )
        mode = "semantic+tiered" if use_semantic else "keyword+tiered"
        buckets = {"0-24": 0, "25-49": 0, "50-74": 0, "75-100": 0}
        for s in scores:
            if s < 25:
                buckets["0-24"] += 1
            elif s < 50:
                buckets["25-49"] += 1
            elif s < 75:
                buckets["50-74"] += 1
            else:
                buckets["75-100"] += 1
        logger.info(f"Score distribution ({mode}): {buckets}")
        logger.info(f"Tier breakdown: {tier_counts}")

        # Scope breakdown
        scope_types = {}
        for sc in enriched_scopes.values():
            st = sc.get("scope_type", "unknown")
            scope_types[st] = scope_types.get(st, 0) + 1
        if scope_types:
            logger.info(f"Scope breakdown: {scope_types}")

    return scored, enriched_salaries, enriched_deadlines, enriched_gap_fits, enriched_scopes


def extract_deadlines(jobs: list[Job]) -> dict[str, dict]:
    """
    Extract deadline and staleness info from all jobs.

    Returns dict mapping job_id -> {
        "deadline_date": str|None, "deadline_raw": str|None,
        "urgency": str, "staleness": str
    }.
    """
    results = {}
    deadline_count = 0
    for job in jobs:
        dl = extract_deadline(job.description)
        staleness = compute_staleness(job.posted_date, None)

        entry = {
            "deadline_date": dl["deadline_date"] if dl else None,
            "deadline_raw": dl["deadline_raw"] if dl else None,
            "urgency": dl["urgency"] if dl else "open",
            "staleness": staleness,
        }

        # If there's an explicit deadline, urgency overrides staleness display
        if dl and dl.get("deadline_date"):
            deadline_count += 1

        results[job.job_id] = entry

    logger.info(f"Deadlines: found explicit deadlines in {deadline_count}/{len(jobs)} jobs")
    return results


def extract_salaries(jobs: list[Job]) -> dict[str, dict]:
    """
    Extract salary info from all jobs' descriptions.

    Returns dict mapping job_id -> {"min": int, "max": int, "raw": str}.
    """
    salaries = {}
    found = 0
    for job in jobs:
        sal = extract_salary(job.description)
        if sal:
            salaries[job.job_id] = sal
            found += 1
    logger.info(f"Salary: extracted from {found}/{len(jobs)} jobs")
    return salaries


def filter_jobs(
    scored_jobs: list[tuple[Job, int]],
    profile: dict,
    min_score: int = DEFAULT_MIN_SCORE,
    salaries: dict | None = None,
    deadlines: dict | None = None,
) -> list[tuple[Job, int]]:
    """
    Filter low-scoring jobs and below-salary jobs.

    Note: exclude_titles, hard_exclude, and non-finance domain rejection
    are handled in Pass 0 of score_jobs() — not duplicated here.

    Returns filtered list sorted by score descending.
    """
    min_salary = profile.get("salary", {}).get("min_annual") if profile.get("salary") else None
    salaries = salaries or {}

    filtered = []
    excluded_score_count = 0
    excluded_salary_count = 0

    for job, score in scored_jobs:
        # Check minimum score
        if score < min_score:
            excluded_score_count += 1
            continue

        # Check salary floor (only if salary is listed and min_salary configured)
        if min_salary:
            sal = salaries.get(job.job_id)
            if sal and sal["max"] < min_salary:
                excluded_salary_count += 1
                continue

        filtered.append((job, score))

    # Sort by score descending, with deadline as tiebreaker
    deadlines = deadlines or {}
    _URGENCY_ORDER = {"critical": 0, "urgent": 1, "upcoming": 2, "expired": 3, "open": 4}

    def _sort_key(item):
        job, score = item
        dl = deadlines.get(job.job_id, {})
        urgency_rank = _URGENCY_ORDER.get(dl.get("urgency", "open"), 4)
        return (-score, urgency_rank)

    filtered.sort(key=_sort_key)

    filter_msg = (
        f"Filter: {len(filtered)} passed, "
        f"{excluded_score_count} below min score ({min_score})"
    )
    if min_salary:
        filter_msg += f", {excluded_salary_count} below salary floor (${min_salary:,})"
    logger.info(filter_msg)

    return filtered
