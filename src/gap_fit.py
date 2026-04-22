"""
Gap-Fit Analysis — measures how well a job matches the user's experience.

The rank score answers "Do I WANT this job?"
The gap-fit score answers "Am I QUALIFIED for this job?"
Together they answer "Should I apply?"

Gap-fit scoring:
  85-100: Strong fit — exceeds most requirements
  70-84:  Good fit — meets requirements with minor gaps
  55-69:  Stretch fit — meets core reqs but notable gaps
  40-54:  Reach — significant gaps, needs strong positioning
  <40:    Long shot — major qualification gaps

The user's experience profile is loaded from config/profile.yaml under
the `experience_profile` key. See config/profile.example.yaml for the
schema and a walkthrough of every field. If the config file is missing
or the key is absent, gap-fit falls back to an empty profile (producing
neutral 75-base scores with no domain/systems bonuses).
"""

import logging
import re
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

# ══════════════════════════════════════════════════════════════════
# Experience Profile — loaded from config/profile.yaml
# ══════════════════════════════════════════════════════════════════

_DEFAULT_PROFILE: dict = {
    "years_experience": 0,
    "titles_held": [],
    "highest_level": "ic",
    "companies": [],
    "management_experience": {
        "max_direct_reports": 0,
        "managed_offshore": False,
        "locations_managed": [],
        "built_teams_from_scratch": False,
    },
    "special_experience": [],
    "functions_owned": {
        "tier_1_deep": [],
        "tier_2_strong": [],
        "tier_3_exposure": [],
    },
    "systems_used": {"expert": [], "proficient": [], "familiar": []},
    "industry_keywords": [],
    "certifications": [],
    "education": "bachelors",
}

_CONFIG_PATH = Path(__file__).parent.parent / "config" / "profile.yaml"


def _load_experience_profile() -> dict:
    """Load `experience_profile` from config/profile.yaml, merged over defaults."""
    if not _CONFIG_PATH.exists():
        logger.warning(
            "config/profile.yaml not found; gap-fit will use empty profile. "
            "Copy config/profile.example.yaml → config/profile.yaml and fill in."
        )
        return {
            **_DEFAULT_PROFILE,
            "management_experience": {**_DEFAULT_PROFILE["management_experience"]},
            "functions_owned": {**_DEFAULT_PROFILE["functions_owned"]},
            "systems_used": {**_DEFAULT_PROFILE["systems_used"]},
        }

    try:
        with open(_CONFIG_PATH) as f:
            cfg = yaml.safe_load(f) or {}
    except Exception as e:
        logger.error(f"Failed to parse {_CONFIG_PATH}: {e}")
        return {
            **_DEFAULT_PROFILE,
            "management_experience": {**_DEFAULT_PROFILE["management_experience"]},
            "functions_owned": {**_DEFAULT_PROFILE["functions_owned"]},
            "systems_used": {**_DEFAULT_PROFILE["systems_used"]},
        }

    profile = cfg.get("experience_profile") or {}
    merged = {**_DEFAULT_PROFILE, **profile}
    # Deep-merge nested dicts so partial overrides don't wipe defaults
    for key in ("management_experience", "functions_owned", "systems_used"):
        merged[key] = {**_DEFAULT_PROFILE[key], **(profile.get(key) or {})}
    return merged


EXPERIENCE_PROFILE = _load_experience_profile()

# ══════════════════════════════════════════════════════════════════
# Requirement Extraction
# ══════════════════════════════════════════════════════════════════

_YEARS_PATTERN = re.compile(
    r"(\d{1,2})\+?\s*(?:to|-|–)\s*(\d{1,2})\s*(?:years?|yrs?)"
    r"|(\d{1,2})\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:\w+\s+){0,4}(?:experience|exp)"
    r"|(?:minimum|at least|over)\s*(\d{1,2})\s*(?:years?|yrs?)"
    r"|(\d{1,2})\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:progressive|relevant|related|professional|hands-on|direct|proven)",
    re.IGNORECASE,
)

_REPORTS_PATTERN = re.compile(
    r"(?:manage|lead|oversee|supervise)\s+(?:a\s+)?(?:team\s+of\s+)?(\d{1,3})"
    r"|(\d{1,3})\s*(?:\+\s*)?(?:direct\s+)?report",
    re.IGNORECASE,
)

_CERT_PATTERNS = {
    "CPA": re.compile(r"\bCPA\b"),
    "CMA": re.compile(r"\bCMA\b"),
    "CIA": re.compile(r"\bCIA\b"),
    "MBA": re.compile(r"\bMBA\b"),
    "CFA": re.compile(r"\bCFA\b"),
}

_DEGREE_PATTERNS = {
    "masters": re.compile(r"\b(?:master'?s|mba|ms |m\.s\.|m\.a\.)\b", re.IGNORECASE),
    "bachelors": re.compile(r"\b(?:bachelor'?s|bs |b\.s\.|b\.a\.|ba |undergraduate)\b", re.IGNORECASE),
}

# Function keywords → which tier each falls into
_FUNCTION_KEYWORDS = {}
for func in EXPERIENCE_PROFILE["functions_owned"]["tier_1_deep"]:
    for keyword in func.split():
        if len(keyword) > 3:
            _FUNCTION_KEYWORDS[keyword] = "tier_1_deep"
    _FUNCTION_KEYWORDS[func] = "tier_1_deep"
for func in EXPERIENCE_PROFILE["functions_owned"]["tier_2_strong"]:
    for keyword in func.split():
        if len(keyword) > 3:
            _FUNCTION_KEYWORDS.setdefault(keyword, "tier_2_strong")
    _FUNCTION_KEYWORDS[func] = "tier_2_strong"
for func in EXPERIENCE_PROFILE["functions_owned"]["tier_3_exposure"]:
    for keyword in func.split():
        if len(keyword) > 3:
            _FUNCTION_KEYWORDS.setdefault(keyword, "tier_3_exposure")
    _FUNCTION_KEYWORDS[func] = "tier_3_exposure"

# Systems lookup
_SYSTEMS_LEVEL = {}
for sys_name in EXPERIENCE_PROFILE["systems_used"]["expert"]:
    _SYSTEMS_LEVEL[sys_name] = "expert"
for sys_name in EXPERIENCE_PROFILE["systems_used"]["proficient"]:
    _SYSTEMS_LEVEL[sys_name] = "proficient"
for sys_name in EXPERIENCE_PROFILE["systems_used"]["familiar"]:
    _SYSTEMS_LEVEL[sys_name] = "familiar"

# Common system aliases
_SYSTEM_ALIASES = {
    "oracle r12": "oracle", "oracle ebs": "oracle", "oracle financials": "oracle",
    "oracle erp": "oracle", "netsuite erp": "netsuite", "bill.com": "bill.com",
    "sap concur": "concur", "coupa procurement": "coupa", "coupa pay": "coupa",
    "tipalti payments": "tipalti", "uipath": "uipath", "ui path": "uipath",
    "automation anywhere": "automation anywhere", "power automate": None,
    "sap": None, "peoplesoft": None, "quickbooks": None, "xero": None,
    "blackline": None, "floqast": None, "anaplan": None, "adaptive insights": None,
    "hyperion": None, "zuora": None,
}


def _is_in_or_list(desc_lower: str, system: str, known_systems: list[str]) -> bool:
    """Check if a system appears in an 'or' list with systems the user knows.

    Catches patterns like 'NetSuite to Workday, SAP, Oracle, or equivalent'
    where knowing some of the listed systems satisfies the requirement.
    """
    pos = desc_lower.find(system.lower())
    if pos == -1:
        return False

    # Look at surrounding context (150 chars before and after)
    context_start = max(0, pos - 150)
    context_end = min(len(desc_lower), pos + len(system) + 150)
    context = desc_lower[context_start:context_end]

    # Check if any known systems appear nearby and there's an "or" / comma list
    known_nearby = sum(1 for s in known_systems if s in context)
    has_or = " or " in context or ", " in context

    return known_nearby >= 1 and has_or


# ── Special experience signal patterns ──

_SPECIAL_EXPERIENCE_SIGNALS = {
    "built finance ops from scratch": [
        r"\b(?:build|architect|establish|stand.?up|create|greenfield)\b.{0,40}\b(?:from scratch|from the ground|from zero|where none exists)\b",
        r"\bbuilder\b.{0,20}\b(?:who can|mindset|mentality)\b",
        r"\bcreating structure where none exists\b",
        r"\bgreenfield\b",
    ],
    "sox compliance for ipo": [
        r"\bsox\b.*\b(?:compliance|controls|ready)\b",
        r"\bsox-ready\b",
        r"\b(?:internal controls|control framework)\b.*\b(?:design|architect|build)\b",
        r"\b(?:pre-ipo|ipo)\b.*\b(?:controls|compliance|readiness)\b",
    ],
    "ipo readiness": [
        r"\b(?:pre-ipo|ipo readiness|ipo preparation|public offering)\b",
    ],
    "erp migration": [
        r"\berp\b.{0,30}\b(?:migration|implementation|cutover|stabilization|post-migration)\b",
        r"\bpost-migration\b.{0,20}\b(?:erp|environment|stabiliz)\b",
    ],
    "erp integration": [
        r"\berp\b.{0,30}\b(?:integration|interface)\b",
        r"\bsystem.?integration\b.{0,20}\b(?:erp|financial|accounting)\b",
    ],
    "ai automation deployment": [
        r"\bai-(?:native|first|enabled|powered|curious)\b",
        r"\bclaude\b",
        r"\bintelligent automation\b",
        r"\b(?:ai|artificial intelligence)\b.{0,30}\b(?:automation|automate|deploy|powered)\b",
    ],
    "rpa deployment": [
        r"\b(?:rpa|robotic process automation)\b",
        r"\b(?:uipath|automation anywhere|kofax)\b",
    ],
    "scaled teams internationally": [
        r"\b(?:global|international)\b.{0,20}\bap\b.{0,20}\b(?:team|operations)\b",
        r"\bmulti-entity\b.{0,30}\b(?:ap|payable|payment)\b",
        r"\b(?:offshore|nearshore)\b.{0,20}\b(?:team|center)\b",
    ],
    "process transformation": [
        r"\b(?:transform|transformation)\b.{0,30}\b(?:ap|finance|operations|procure)\b",
        r"\b(?:ap|finance)\b.{0,30}\b(?:transformation|redesign)\b",
    ],
    "vendor management at scale": [
        r"\bvendor\b.*\b(?:management|master data|onboarding)\b",
    ],
}

_COMPILED_SPECIAL_SIGNALS = {
    exp: [re.compile(p, re.IGNORECASE) for p in patterns]
    for exp, patterns in _SPECIAL_EXPERIENCE_SIGNALS.items()
}


# ══════════════════════════════════════════════════════════════════
# Sub-specialty classification (tiered)
# ══════════════════════════════════════════════════════════════════
#
# the user's Finance background has depth levels. Sub-specialty detection
# uses four tiers:
#
#   TIER 1 (not a gap): AP ops, Finance Transformation/PMO, GBS/GCC,
#       RPA/AI automation — core strengths, no adjustment.
#   TIER 2 (strong secondary): Procurement Ops, T&E, AR, Corporate
#       Card — real experience but not AP-level depth. Fit CAPPED
#       below a pure-AP ceiling, no penalty.
#   TIER 3 (adjacent/transferable): Strategic Sourcing, Payroll,
#       pure AR/Collections — mild penalty (-8 to -10) when primary.
#   TIER 4 (explicit gap): FP&A, Technical Accounting, Revenue
#       Accounting, Treasury, Tax, Controllership, Commissions,
#       M&A Finance — heavy penalty (-18 to -25) when primary.

_SUBSPECIALTY_SIGNALS = {
    # ═══ TIER 2 — cap only, no penalty ═══
    "procurement_operations": {
        "tier": 2,
        "label": "Procurement Operations",
        "cap": 85,
        "message": (
            "Procurement Ops is a strong secondary domain for the user (built "
            "from scratch at Deliverr). Fit capped at 85 vs 95+ for pure AP "
            "roles."
        ),
        "signals": [
            "procurement operations", "procurement ops",
            "procure-to-pay operations", "p2p operations",
            "intake-to-pay", "intake to pay",
            "procurement program management", "procurement function",
            "procurement team management",
            "procurement system", "procurement technology",
            "source-to-pay operations", "s2p operations",
        ],
        "title_hints": [
            "procurement operations",
            "p2p operations",
            "head of procurement operations",
            "director of procurement operations",
            "manager, procurement operations",
            "procurement operations leader",
            "senior manager, procurement help",
        ],
    },
    "te_operations": {
        "tier": 2,
        "label": "T&E Operations",
        "cap": 85,
        "message": (
            "T&E Operations is a strong secondary domain (built at Deliverr, "
            "managed at Uber via Navan and card programs). Fit capped at 85."
        ),
        "signals": [
            "travel and expense operations", "t&e operations",
            "expense management operations", "expense operations",
            "corporate card operations",
            "concur administration",
            "navan administration",
            "expense reimbursement program",
        ],
        "title_hints": [
            "t&e manager", "t&e lead", "t&e director",
            "travel and expense manager", "travel & expense manager",
            "expense operations manager", "expense operations lead",
        ],
    },
    "ar_operations": {
        "tier": 2,
        "label": "AR Operations",
        "cap": 80,
        "message": (
            "AR Operations is adjacent (touched at Deliverr via disputes and "
            "collections). Fit capped at 80 — AP is deeper than AR for the user."
        ),
        "signals": [
            "accounts receivable operations",
            "ar operations", "ar disputes",
            "collections operations",
            "billing operations", "cash application",
            "deductions management",
            "dso management",
        ],
        "title_hints": [
            "accounts receivable manager", "ar manager",
            "collections manager",
            "billing operations manager",
            "head of ar", "head of collections",
            "director, accounts receivable",
        ],
    },
    "corporate_card": {
        "tier": 2,
        "label": "Corporate Card Programs",
        "cap": 85,
        "message": (
            "Corporate Card programs (built at past roles). Strong secondary "
            "domain. Fit capped at 85."
        ),
        "signals": [
            "corporate card program",
            "purchasing card program", "p-card program",
            "virtual card program",
            "card spend program",
        ],
        "title_hints": [
            "corporate card program manager",
            "card program manager",
            "head of corporate card",
        ],
    },

    # ═══ TIER 3 — mild penalty when primary ═══
    "sourcing": {
        "tier": 3,
        "label": "Strategic Sourcing / Category",
        "primary_penalty": -10,
        "secondary_penalty": -4,
        "message": (
            "Role focuses on strategic sourcing and category management. the user "
            "did contract negotiations at Deliverr but not at the scale or "
            "depth required for pure sourcing leadership."
        ),
        "signals": [
            "strategic sourcing",
            "category management", "category ownership",
            "rfp leadership", "rfp process", "rfq process", "rfi process",
            "supplier selection",
            "commercial negotiation at scale",
            "spend strategy", "spend analytics strategy",
            "sourcing strategy",
            "supplier relationship management", " srm ",
            "indirect sourcing",
        ],
        "title_hints": [
            "strategic sourcing",
            "category manager", "category lead", "category director",
            "head of category",
            "sourcing manager", "sourcing lead", "sourcing director",
            "head of sourcing",
            "chief procurement officer",
        ],
    },
    "payroll": {
        "tier": 3,
        "label": "Payroll",
        "primary_penalty": -8,
        "secondary_penalty": -3,
        "message": (
            "Role is payroll-focused. the user did basic payroll at PARC 10+ "
            "years ago but hasn't owned it since."
        ),
        "signals": [
            "payroll processing",
            "payroll tax", "payroll compliance",
            "multi-state payroll",
            "global payroll",
            "payroll close", "payroll reconciliation",
            "semi-monthly payroll", "bi-weekly payroll",
        ],
        "title_hints": [
            "payroll manager", "payroll director", "payroll lead",
            "head of payroll",
            "global payroll",
        ],
    },
    "ar_focus": {
        "tier": 3,
        "label": "Pure AR / Collections Focus",
        "primary_penalty": -8,
        "secondary_penalty": -3,
        "message": (
            "Role is pure AR/collections focus — adjacent to the user's AP depth "
            "but a different specialty."
        ),
        "signals": [
            "collections lifecycle",
            "ar aging", "ar metrics", "ar kpi",
            "bad debt management",
            "credit risk assessment",
        ],
        "title_hints": [
            "director of collections",
            "head of collections",
            "accounts receivable director",
        ],
    },

    # ═══ TIER 4 — heavy penalty when primary ═══
    "fp_and_a": {
        "tier": 4,
        "label": "FP&A",
        "primary_penalty": -20,
        "secondary_penalty": -8,
        "operational_flavor_penalty": -10,
        "message": (
            "Role's primary focus is FP&A (financial modeling, forecasting, "
            "variance analysis). the user's strength is operations, not analysis. "
            "Would require positioning around transferable skills."
        ),
        "signals": [
            "financial planning and analysis",
            "financial planning & analysis",
            "fp&a", "fp & a",
            "budgeting and forecasting", "budget and forecast",
            "financial modeling", "financial model",
            "variance analysis",
            "revenue forecasting", "revenue forecast",
            "annual operating plan", " aop ",
            "three-statement model", "3-statement model",
            "board deck", "board materials",
            "scenario analysis", "scenario modeling",
            "driver-based forecasting",
            "long range plan", "long-range plan",
        ],
        "title_hints": [
            "fp&a", "fp & a",
            "financial planning",
            "financial analyst",
            "strategic finance",
            "finance business partner",
        ],
    },
    "technical_accounting": {
        "tier": 4,
        "label": "Technical Accounting",
        "primary_penalty": -20,
        "secondary_penalty": -8,
        "message": (
            "Role is technical-accounting focused (GAAP research, ASC 606/842 "
            "interpretation, memos). the user's background is operational Finance, "
            "not technical accounting."
        ),
        "signals": [
            "asc 606", "asc 842", "asc 340-40", "asc 340",
            "revenue recognition",
            "lease accounting",
            "technical accounting memo", "technical accounting memos",
            "gaap research", "us gaap interpretation",
            "sec filings", "sec filing",
            "10-k", "10-q", "10k", "10q",
            "accounting policy", "accounting policies",
            "audit coordination",
        ],
        "title_hints": [
            "technical accounting",
            "revenue accounting",
            "accounting policy",
            "sec reporting",
        ],
    },
    "revenue_accounting": {
        "tier": 4,
        "label": "Revenue Accounting",
        "primary_penalty": -20,
        "secondary_penalty": -7,
        "message": (
            "Role requires revenue-accounting depth (revenue recognition, "
            "deferred revenue, ASC 606) — not the user's domain."
        ),
        "signals": [
            "revenue recognition",
            "deferred revenue",
            "revenue accounting",
            "contract revenue",
            "billings operations",
            "subscription revenue",
        ],
        "title_hints": [
            "revenue accounting",
            "revenue accountant",
            "manager, revenue",
            "director, revenue",
            "head of revenue accounting",
        ],
    },
    "commissions_accounting": {
        "tier": 4,
        "label": "Commissions Accounting",
        "primary_penalty": -22,
        "secondary_penalty": -8,
        "message": (
            "Role is commissions/sales-comp accounting (ASC 340-40) — a niche "
            "specialty the user hasn't done."
        ),
        "signals": [
            "asc 340-40", "asc 340",
            "commissions accounting",
            "sales commission accounting",
            "incentive compensation accounting",
            "sales comp accounting",
        ],
        "title_hints": [
            "commissions accounting",
            "sales comp",
            "incentive comp accounting",
        ],
    },
    "treasury": {
        "tier": 4,
        "label": "Treasury",
        "primary_penalty": -25,
        "secondary_penalty": -8,
        "message": (
            "Role is treasury-focused (cash management, FX, debt, liquidity) — "
            "not the user's domain."
        ),
        "signals": [
            "treasury operations",
            "cash management",
            "fx hedging", "foreign exchange hedging",
            "debt compliance", "debt management",
            "liquidity management",
            "capital markets",
            "bank relationship",
            "investment portfolio",
            "working capital forecasting",
        ],
        "title_hints": [
            "treasury",
            "treasurer",
            "head of treasury",
        ],
    },
    "tax": {
        "tier": 4,
        "label": "Tax",
        "primary_penalty": -25,
        "secondary_penalty": -8,
        "message": (
            "Role is tax-focused (compliance, transfer pricing, indirect "
            "tax) — not the user's domain."
        ),
        "signals": [
            "tax compliance",
            "transfer pricing",
            "indirect tax",
            "income tax",
            "tax provision",
            "sales tax", "use tax",
            "tax return", "tax filings",
            "international tax",
        ],
        "title_hints": [
            "tax manager", "tax director", "tax lead",
            "head of tax",
            "indirect tax", "transfer pricing",
        ],
    },
    "internal_audit": {
        "tier": 4,
        "label": "Internal Audit",
        "primary_penalty": -15,
        "secondary_penalty": -5,
        "message": (
            "Primary Internal Audit role (audit program design, audit "
            "execution) — the user has AP SOX compliance experience but not "
            "end-to-end IA ownership."
        ),
        "signals": [
            "audit program design",
            "internal audit program",
            "audit plan",
            "audit execution",
            "audit fieldwork",
            "control testing",
            "operational audit",
        ],
        "title_hints": [
            "internal audit manager", "internal audit director",
            "head of internal audit",
            "chief audit",
        ],
    },
    "controllership": {
        "tier": 4,
        "label": "Controllership / Close",
        "primary_penalty": -20,
        "secondary_penalty": -7,
        "message": (
            "Primary Controllership role (GL ownership, month-end close, "
            "financial reporting). the user's AP SOX experience touches the edges "
            "but isn't GL/close ownership."
        ),
        "signals": [
            "month-end close", "month end close",
            "financial close",
            "general ledger ownership", "gl ownership",
            "consolidations",
            "financial statement preparation",
            "statutory reporting",
            "ledger management",
            "balance sheet reconciliation",
        ],
        "title_hints": [
            "controller",
            "assistant controller",
            "head of accounting",
            "chief accounting",
            "director of accounting",
            "accounting manager",
        ],
    },
    "m_and_a_finance": {
        "tier": 4,
        "label": "M&A Finance",
        "primary_penalty": -18,
        "secondary_penalty": -6,
        "message": (
            "Role focuses on M&A due diligence, valuation, or post-close "
            "integration — not the user's domain."
        ),
        "signals": [
            "m&a due diligence", "m&a diligence",
            "merger integration",
            "acquisition integration",
            "m&a finance",
            "valuation analysis", "valuation modeling",
            "deal support",
            "transaction support", "transaction advisory",
            "post-merger integration", "pmi",
        ],
        "title_hints": [
            "m&a finance", "m&a manager",
            "head of m&a",
            "corporate development",
            "transaction advisory",
        ],
    },
}

# Operational P2P/AP disambiguators — if these appear prominently, a
# "procurement" title is the user's domain (operations) rather than
# sourcing-side. They flip a sourcing classification to procurement_ops.
_AP_OPS_DISAMBIGUATORS = [
    "three-way match", "3-way match",
    "invoice processing", "invoice approval", "invoice exception",
    "vendor onboarding", "supplier onboarding",
    "vendor master data", "supplier master data",
    "payment execution", "payment run", "payment processing",
    "ap automation",
    "procure-to-pay operations", "p2p operations",
    "accounts payable operations",
    "procurement operations",
    "intake-to-pay", "intake to pay",
    "po management", "purchase order management",
    "tipalti", "bill.com", "coupa pay", "zip",
]

# Operational-flavor FP&A context — when these appear alongside FP&A
# signals, the user has direct applicable experience so we halve the FP&A penalty.
_OPERATIONAL_FPA_CONTEXT = [
    "cycle time", "unit cost", "on-time payment",
    "operational kpi", "operational kpis",
    "operational metrics",
    "warehouse metrics", "fulfillment metrics",
    "cost per unit", "cost per transaction",
    "process metrics", "ap cycle time",
    "days payable", "dpo",
    "ap productivity", "throughput",
    "ticket aging", "queue volume",
]


def _count_signals(text: str, signals: list[str]) -> int:
    return sum(1 for s in signals if s in text)


def _detect_subspecialty_focus(title: str, description: str) -> list[dict]:
    """Detect sub-specialties the role emphasizes, classified by tier.

    Returns a list of hit dicts. TIER 2 entries carry a `cap` (fit is
    bounded below, no penalty). TIER 3/4 entries carry a `penalty` (fit
    reduced). Secondary hits fire at 2 desc signals; primary at title
    hit or 3+ desc signals.

    Cross-cutting rules:
      * If TIER 2 `procurement_operations` is primary, suppress any
        TIER 3 `sourcing` classification — the user's domain wins.
      * If TIER 4 `fp_and_a` is primary AND operational-flavor context
        is strong (ops metrics, cycle time, unit cost), reduce the
        FP&A penalty to its `operational_flavor_penalty`.
    """
    title_lower = (title or "").lower()
    desc_lower = (description or "").lower()
    ap_ops_hits = _count_signals(desc_lower, _AP_OPS_DISAMBIGUATORS)
    op_fpa_hits = _count_signals(desc_lower, _OPERATIONAL_FPA_CONTEXT)

    raw_hits: list[dict] = []
    for key, spec in _SUBSPECIALTY_SIGNALS.items():
        title_hit = any(h in title_lower for h in spec["title_hints"])
        desc_hits = _count_signals(desc_lower, spec["signals"])
        if not title_hit and desc_hits == 0:
            continue

        if title_hit or desc_hits >= 3:
            severity = "primary"
        elif desc_hits >= 2:
            severity = "secondary"
        else:
            # Single desc mention — too weak to act on. Consulting firm
            # descriptions often list every practice without the role
            # actually doing all of them.
            continue

        raw_hits.append({
            "key": key,
            "tier": spec["tier"],
            "label": spec["label"],
            "severity": severity,
            "desc_hits": desc_hits,
            "title_hit": title_hit,
            "message": spec["message"],
            "spec": spec,
        })

    # Cross-cutting: procurement_ops primary suppresses sourcing.
    has_proc_ops_primary = any(
        h["key"] == "procurement_operations" and h["severity"] == "primary"
        for h in raw_hits
    )
    # Also: if sourcing matched but AP-ops disambiguators dominate, demote to none
    # (this is the classic OpenAI-style "Procurement Operations Leader" case).
    filtered: list[dict] = []
    for h in raw_hits:
        if h["key"] == "sourcing":
            if has_proc_ops_primary:
                continue
            if ap_ops_hits >= max(h["desc_hits"], 2):
                continue
        filtered.append(h)

    # Finalize: attach `cap` (tier 2) or `penalty` (tier 3/4)
    hits: list[dict] = []
    for h in filtered:
        spec = h.pop("spec")
        if spec["tier"] == 2:
            h["cap"] = spec["cap"]
            h["penalty"] = 0
        else:
            if h["severity"] == "primary":
                penalty = spec["primary_penalty"]
                # Operations-FP&A softener
                if h["key"] == "fp_and_a" and op_fpa_hits >= 2:
                    penalty = spec.get("operational_flavor_penalty", penalty)
                    h["message"] = (
                        "Role is FP&A but with operational-metrics flavor "
                        "(cycle time, unit cost). the user has transferable "
                        "Deliverr experience — penalty softened."
                    )
                h["penalty"] = penalty
            else:
                h["penalty"] = spec["secondary_penalty"]
        hits.append(h)

    return hits


def _extract_requirements(description: str) -> dict:
    """Extract structured requirements from a job description."""
    if not description:
        return {"years": None, "functions": [], "systems": [], "certs": [],
                "degree": None, "management": None, "industry": []}

    desc_lower = description.lower()

    # Years of experience
    years_required = None
    for match in _YEARS_PATTERN.finditer(desc_lower):
        groups = match.groups()
        candidate = None
        if groups[0] and groups[1]:  # "X to Y years"
            candidate = int(groups[0])
        elif groups[2]:  # "X+ years of [domain] experience"
            candidate = int(groups[2])
        elif groups[3]:  # "minimum X years"
            candidate = int(groups[3])
        elif groups[4]:  # "X+ years of progressive/relevant..."
            candidate = int(groups[4])
        # Sanity check: no job reasonably requires >20 years; skip biographical mentions
        if candidate and 1 <= candidate <= 20:
            years_required = candidate
            break

    # Functions mentioned
    functions_found = []
    for func_phrase in sorted(EXPERIENCE_PROFILE["functions_owned"]["tier_1_deep"] +
                              EXPERIENCE_PROFILE["functions_owned"]["tier_2_strong"] +
                              EXPERIENCE_PROFILE["functions_owned"]["tier_3_exposure"],
                              key=len, reverse=True):
        if func_phrase in desc_lower:
            tier = _FUNCTION_KEYWORDS.get(func_phrase, "unknown")
            functions_found.append((func_phrase, tier))

    # Systems/tools mentioned
    systems_found = []
    all_systems = (list(EXPERIENCE_PROFILE["systems_used"]["expert"]) +
                   list(EXPERIENCE_PROFILE["systems_used"]["proficient"]) +
                   list(EXPERIENCE_PROFILE["systems_used"]["familiar"]))
    for sys_name in all_systems:
        if sys_name in desc_lower:
            level = _SYSTEMS_LEVEL.get(sys_name, "unknown")
            systems_found.append((sys_name, level))

    # Check for systems the user doesn't know
    for alias, mapped in _SYSTEM_ALIASES.items():
        if alias in desc_lower and mapped is None:
            # Check if the system appears in an "OR" list with known systems
            # e.g., "NetSuite to Workday, SAP, Oracle, or equivalent"
            is_in_or_list = _is_in_or_list(desc_lower, alias, all_systems)
            if is_in_or_list:
                # System is one option among alternatives the user knows — not a gap
                continue
            # Unknown system — check if it's in a required context
            is_required = _is_required_context(desc_lower, alias)
            systems_found.append((alias, "unknown_" + ("required" if is_required else "preferred")))

    # Certifications
    certs_found = []
    for cert_name, pattern in _CERT_PATTERNS.items():
        if pattern.search(description):
            is_required = _is_required_context(desc_lower, cert_name.lower())
            certs_found.append((cert_name, is_required))

    # Degree
    degree = None
    if _DEGREE_PATTERNS["masters"].search(desc_lower):
        degree = "masters"
    elif _DEGREE_PATTERNS["bachelors"].search(desc_lower):
        degree = "bachelors"

    # Management/team size
    management = None
    for match in _REPORTS_PATTERN.finditer(desc_lower):
        num = match.group(1) or match.group(2)
        if num:
            management = int(num)
            break

    # Industry preferences
    industry = []
    for kw in EXPERIENCE_PROFILE["industry_keywords"]:
        if kw in desc_lower:
            industry.append(kw)

    # Special experience signals from job description
    special_signals = []
    for exp_name, patterns in _COMPILED_SPECIAL_SIGNALS.items():
        for pattern in patterns:
            if pattern.search(description):
                special_signals.append(exp_name)
                break  # one match per signal is enough

    return {
        "years": years_required,
        "functions": functions_found,
        "systems": systems_found,
        "certs": certs_found,
        "degree": degree,
        "management": management,
        "industry": industry,
        "special_signals": special_signals,
    }


def _is_required_context(desc_lower: str, keyword: str) -> bool:
    """Check if a keyword appears in a 'required' vs 'preferred' context."""
    # Find the keyword position
    pos = desc_lower.find(keyword.lower())
    if pos == -1:
        return False

    # Look at surrounding context (200 chars before)
    context_before = desc_lower[max(0, pos - 200):pos]

    preferred_signals = ["preferred", "nice to have", "bonus", "plus", "ideally",
                         "desired", "a plus", "helpful", "advantageous"]
    required_signals = ["required", "must have", "minimum", "essential",
                        "mandatory", "necessary", "prerequisite"]

    # Check which signal is closer
    for signal in preferred_signals:
        if signal in context_before:
            return False
    for signal in required_signals:
        if signal in context_before:
            return True

    # Default: assume required if in first half of description, preferred if later
    return pos < len(desc_lower) // 2


# ══════════════════════════════════════════════════════════════════
# Gap-Fit Scoring
# ══════════════════════════════════════════════════════════════════

def calculate_gap_fit(title: str, description: str, company: str = "") -> dict:
    """
    Analyze how well a job matches the user's experience.

    Returns:
        {
            "gap_fit_score": int (0-100),
            "gap_fit_label": str,
            "strong_matches": list[str],
            "matches": list[str],
            "partial_matches": list[str],
            "gaps": list[str],
            "stretches": list[str],
            "summary": str,
        }
    """
    reqs = _extract_requirements(description)
    title_lower = title.lower() if title else ""

    strong_matches = []
    matches = []
    partial_matches = []
    gaps = []
    stretches = []

    score = 75  # Base score — adjusted up/down from here

    # ── Years of experience ──
    if reqs["years"]:
        chris_years = EXPERIENCE_PROFILE["years_experience"]
        if chris_years >= reqs["years"] + 3:
            strong_matches.append(f"{chris_years}yr exp (need {reqs['years']}+)")
            score += 5
        elif chris_years >= reqs["years"]:
            matches.append(f"{chris_years}yr exp (need {reqs['years']}+)")
            score += 2
        elif chris_years >= reqs["years"] - 2:
            partial_matches.append(f"{chris_years}yr exp (need {reqs['years']}+)")
            score -= 5
        else:
            stretches.append(f"{chris_years}yr exp vs {reqs['years']}+ required")
            score -= 10

    # ── Functions/domain match ──
    if reqs["functions"]:
        tier1_count = sum(1 for _, t in reqs["functions"] if t == "tier_1_deep")
        tier2_count = sum(1 for _, t in reqs["functions"] if t == "tier_2_strong")
        tier3_count = sum(1 for _, t in reqs["functions"] if t == "tier_3_exposure")

        if tier1_count >= 2:
            strong_matches.append(f"Core domain match ({tier1_count} deep functions)")
            score += 8
        elif tier1_count >= 1:
            strong_matches.append(f"Domain match ({reqs['functions'][0][0]})")
            score += 5
        elif tier2_count >= 1:
            matches.append(f"Domain match ({reqs['functions'][0][0]})")
            score += 3
        elif tier3_count >= 1:
            partial_matches.append(f"Adjacent domain ({reqs['functions'][0][0]})")
            score -= 3

        # Bonus for strong tier_2 matches alongside tier_1 (breadth of experience)
        if tier1_count >= 1 and tier2_count >= 2:
            strong_matches.append(f"Broad domain coverage ({tier2_count} strong functions)")
            score += 3
    else:
        # No specific function mentioned — use title signals
        title_functions = []
        for func, tier in _FUNCTION_KEYWORDS.items():
            if func in title_lower and len(func) > 5:
                title_functions.append((func, tier))
        if title_functions:
            best_tier = min(t for _, t in title_functions)
            if best_tier == "tier_1_deep":
                strong_matches.append("Title matches core domain")
                score += 5

    # ── Systems/tools match ──
    # Clean scoring: track bonuses individually, cap total system bonus at +12
    sys_bonus_total = 0
    for sys_name, level in reqs["systems"]:
        if level == "expert":
            strong_matches.append(f"{sys_name} (expert)")
            sys_bonus_total += 4
        elif level == "proficient":
            strong_matches.append(f"{sys_name} (proficient)")
            sys_bonus_total += 2
        elif level == "familiar":
            matches.append(f"{sys_name} (familiar)")
            sys_bonus_total += 1
        elif "unknown" in level:
            is_req = "required" in level
            if is_req:
                gaps.append(f"{sys_name} (no experience)")
                score -= 8
            else:
                partial_matches.append(f"{sys_name} (not used)")
                score -= 3

    # Cap system bonuses at +12
    score += min(sys_bonus_total, 12)

    # ── Certifications ──
    for cert_name, is_required in reqs["certs"]:
        if cert_name in ("CPA", "CMA", "CIA", "CFA"):
            if is_required:
                gaps.append(f"{cert_name} required")
                score -= 15
            else:
                partial_matches.append(f"{cert_name} preferred (not held)")
                score -= 5
        elif cert_name == "MBA":
            if is_required:
                gaps.append("MBA required")
                score -= 12
            else:
                partial_matches.append("MBA preferred (not held)")
                score -= 3

    # ── Education ──
    if reqs["degree"] == "masters":
        partial_matches.append("Master's preferred (has BS Finance)")
        score -= 3
    elif reqs["degree"] == "bachelors":
        matches.append("BS Finance meets degree req")
        score += 1

    # ── Management ──
    if reqs["management"]:
        chris_max = EXPERIENCE_PROFILE["management_experience"]["max_direct_reports"]
        if chris_max >= reqs["management"]:
            strong_matches.append(f"Managed {chris_max} (need {reqs['management']})")
            score += 3
        elif chris_max >= reqs["management"] - 3:
            matches.append(f"Managed {chris_max} (need {reqs['management']})")
            score += 1
        else:
            stretches.append(f"Managed {chris_max} vs {reqs['management']} required")
            score -= 8

    # ── Industry match ──
    if reqs["industry"]:
        matches.append(f"Industry match: {', '.join(reqs['industry'][:3])}")
        score += 2

    # ── Title seniority check (calibrated) ──
    # Manager → Senior Manager: no stretch (0)
    # Manager → Director: mild stretch (-5)
    # Manager → VP/SVP: real stretch (-10)
    # Manager → C-suite: major stretch (-15)
    seniority_applied = False

    c_suite = ["cfo", "chief financial", "chief accounting", "chief operating"]
    for st in c_suite:
        if st in title_lower:
            stretches.append(f"C-suite level ({st.title()}) — major stretch")
            score -= 15
            seniority_applied = True
            break

    if not seniority_applied:
        vp_titles = ["vp", "vice president", "svp", "senior vice president"]
        for st in vp_titles:
            if st in title_lower:
                stretches.append(f"VP-level ({st.title()}) — stretch from Manager")
                score -= 10
                seniority_applied = True
                break

    if not seniority_applied:
        sr_director = ["sr. director", "senior director"]
        for dt in sr_director:
            if dt in title_lower:
                partial_matches.append("Senior Director-level (current: Manager)")
                score -= 8
                seniority_applied = True
                break

    if not seniority_applied:
        if "director" in title_lower and "director" not in " ".join(EXPERIENCE_PROFILE["titles_held"]).lower():
            # Director is a natural progression from Manager with 7 reports + GCC lead
            partial_matches.append("Director-level (natural progression from Manager)")
            score -= 5
            seniority_applied = True

    # ── Special experience matching ──
    chris_special = set(EXPERIENCE_PROFILE.get("special_experience", []))
    special_bonus = 0
    for signal in reqs.get("special_signals", []):
        if signal in chris_special:
            strong_matches.append(f"Special: {signal}")
            special_bonus += 3
        else:
            # Job asks for something the user doesn't have
            partial_matches.append(f"Special: {signal} (limited experience)")
            score -= 2
    # Cap special bonus at +12
    score += min(special_bonus, 12)

    # Sub-specialty classification runs LAST (below) — after all
    # positive scoring so TIER 2 caps and TIER 3/4 penalties apply to
    # the final score rather than getting re-inflated by scope/company
    # bonuses added afterwards.

    # ── Scope-aware adjustment ──
    # Import here to avoid circular import at module level
    from src.matcher import analyze_role_scope
    scope = analyze_role_scope(description)
    scope_type = scope.get("scope_type", "unknown")

    if scope_type == "gl_controller":
        gaps.append("Role primarily scoped to GL/close/controller track")
        score -= 12
    elif scope_type == "strategy":
        gaps.append("Role is strategy/consulting track, not operations")
        score -= 15
    elif scope_type == "industrial":
        gaps.append("Industrial/construction procurement — different field")
        score -= 20
    elif scope_type == "transformation_pmo":
        # Honest assessment: the user has real transformation experience but it's a career pivot, not core function.
        # No score adjustment — let the function/system/experience scoring
        # determine fit naturally (~65-75 for most transformation roles)
        partial_matches.append("Transformation/PMO role — career pivot with transferable experience")
    elif scope_type == "ap_p2p_te" and scope.get("scope_assessment") == "strong_match":
        strong_matches.append("Strong scope match — AP/P2P/T&E operations")
        score += 5

    # ── Company match bonus (former employer) ──
    former_employer = False
    if company:
        company_lower = company.lower()
        for prev in EXPERIENCE_PROFILE["companies"]:
            if prev.lower() == company_lower:
                former_employer = True
                strong_matches.append(f"🔄 Former employer — insider knowledge of {prev}'s operations, culture, and systems")
                score += 5
                break

    # ── Sub-specialty classification (runs last so caps/penalties stick) ──
    # TIER 1 (AP, Finance Transformation, RPA/AI) = the user's deepest domain — no adjustment
    # TIER 2 (Procurement Ops, T&E, AR, Corp Card) = strong secondary, fit capped
    # TIER 3 (Strategic Sourcing, Payroll, pure AR/Collections) = mild penalty
    # TIER 4 (FP&A, Tech Accounting, Treasury, Tax, Controllership, M&A) = heavy penalty
    subspecialty_hits = _detect_subspecialty_focus(title, description)
    subspecialty_primary: list[dict] = []
    subspecialty_secondary: list[dict] = []

    # Title-primary cap for TIER 3/4 only: a role whose title declares a
    # true non-core sub-specialty can't score above 80 before penalty.
    has_title_primary_gap = any(
        h["severity"] == "primary" and h["title_hit"] and h["tier"] in (3, 4)
        for h in subspecialty_hits
    )
    if has_title_primary_gap:
        score = min(score, 80)

    for hit in subspecialty_hits:
        if hit["tier"] == 2:
            # TIER 2: cap at specialty ceiling, no additive penalty
            score = min(score, hit["cap"])
            gaps.append(f"🟡 Adjacent specialty cap: {hit['label']} — {hit['message']}")
            subspecialty_secondary.append(hit)
        else:
            # TIER 3/4: apply penalty
            score += hit["penalty"]
            if hit["severity"] == "primary":
                marker = "🔴 Primary sub-specialty gap"
                subspecialty_primary.append(hit)
            else:
                marker = "🟡 Secondary sub-specialty touch"
                subspecialty_secondary.append(hit)
            gaps.append(f"{marker}: {hit['label']} — {hit['message']}")

    # Clamp score
    score = max(0, min(100, score))

    # Label
    if score >= 85:
        label = "Strong fit"
    elif score >= 70:
        label = "Good fit"
    elif score >= 55:
        label = "Stretch fit"
    elif score >= 40:
        label = "Reach"
    else:
        label = "Long shot"

    # Summary
    summary_parts = []
    if strong_matches:
        summary_parts.append(f"{len(strong_matches)} strong matches")
    if gaps:
        summary_parts.append(f"{len(gaps)} gaps")
    if stretches:
        summary_parts.append(f"{len(stretches)} stretches")
    summary = ". ".join(summary_parts) if summary_parts else "General assessment"

    return {
        "gap_fit_score": score,
        "gap_fit_label": label,
        "strong_matches": strong_matches,
        "matches": matches,
        "partial_matches": partial_matches,
        "gaps": gaps,
        "stretches": stretches,
        "summary": summary,
        "former_employer": former_employer,
        "subspecialty_gaps": subspecialty_primary + subspecialty_secondary,
    }


def gap_fit_label(score: int) -> str:
    """Return the label for a gap-fit score."""
    if score >= 85:
        return "Strong fit"
    if score >= 70:
        return "Good fit"
    if score >= 55:
        return "Stretch fit"
    if score >= 40:
        return "Reach"
    return "Long shot"
