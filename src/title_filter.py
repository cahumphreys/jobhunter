"""
Fast title pre-filter for job sources.

Used by board sources to skip fetching full descriptions for jobs that
will never score above 0 in the matcher. This is intentionally BROAD —
it's better to fetch a few irrelevant descriptions than to miss a
relevant one. The real scoring happens in the 5-pass pipeline.

Example: A company with 500 jobs but only 8 finance-related titles
means we make 9 API calls instead of 501.
"""

# ── Positive signals: title contains ANY of these → fetch description ──
# All lowercase for fast comparison
_POSITIVE_KEYWORDS = (
    # Core finance functions
    "finance",
    "financial",
    "accounting",
    "accounts payable",
    "accounts receivable",
    "procure",
    "procurement",
    "p2p",
    "payroll",
    "treasury",
    "controller",
    "comptroller",
    "audit",
    "sox",
    "compliance",
    "tax ",
    "billing",
    "invoice",
    "revenue",
    "fp&a",
    "fpa",
    # AP/AR abbreviations
    "ap ",
    "a/p",
    "a.p.",
    "ar ",
    "a/r",
    "a.r.",
    # Expense/travel
    "t&e",
    "travel & expense",
    "travel and expense",
    "expense manage",
    "corporate card",
    # Risk/compliance/regulatory
    "risk ",
    "risk,",
    "regulatory",
    "fraud",
    "aml",
    "kyc",
    # Banking/payments
    "payment",
    "banking",
    "disputes",
    "disbursement",
    "settlement",
    "remittance",
    "reimbursement",
    "order to cash",
    "o2c",
    # Transformation/operations
    "transformation",
    "shared services",
    "business services",
    "global capability",
    "gcc",
    "gbs",
    "erp",
    "cost ",
    "strategy & operations",
    "strategy and operations",
    "strategic operations",
    # Management titles (broad — will be filtered by the matcher later)
    "operations manager",
    "operations lead",
    "operations director",
    "operations senior",
    "operations, senior",
    "operations analyst",
    "operations strategy",
    "business operations",
    "vendor management",
    "vendor operations",
    "account manage",
    "implementation manager",
    "implementation lead",
    "implementation, senior",
    ", implementation",
    "pmo",
    "program manager",
    # Systems
    "netsuite",
    "oracle",
    "coupa",
    "workday",
    "sap ",
    "people systems",
    "finance system",
    "finance tech",
)

# ── Negative overrides: even if positive matched, these are NOT relevant ──
# Checked AFTER positive match to exclude false positives
_NEGATIVE_OVERRIDES = (
    "technical program manager",
    "engineering program manager",
    "product program manager",
    "security program manager",
    "it program manager",
    "software",
    "devops",
    "data engineer",
    "machine learning",
    "marketing manager",
    "marketing operations",
    "sales operations manager",
    "customer operations",
    "network operations",
    "security operations",
    "cloud operations",
    "it operations manager",
    "platform operations",
)


# ── Strong finance signals that override negatives ──
# If a title matches a negative override BUT also contains one of these,
# it's still relevant (e.g. "Technical Program Manager, Finance Systems")
_FINANCE_OVERRIDE = (
    "finance",
    "financial",
    "accounting",
    "accounts payable",
    "accounts receivable",
    "procure",
    "procurement",
    "payroll",
    "treasury",
    "controller",
    "sox",
    "audit",
    "tax ",
    "compliance",
    "billing",
    "invoice",
    "revenue",
    "payment",
    "ap ",
    "a/p",
    "erp",
    "netsuite",
    "oracle",
    "coupa",
    "p2p",
    "order to cash",
    "o2c",
)


def is_potentially_relevant(title: str) -> bool:
    """
    Fast title check: could this job be finance/ops relevant?

    Pure string matching, no regex. Intentionally broad — false positives
    are acceptable, false negatives are not.

    Args:
        title: Job title string.

    Returns:
        True if the title MIGHT be relevant (fetch description).
        False if the title is clearly irrelevant (skip description fetch).
    """
    if not title:
        return False

    t = title.lower()

    # Quick positive check
    matched = False
    for kw in _POSITIVE_KEYWORDS:
        if kw in t:
            matched = True
            break

    if not matched:
        return False

    # Negative override check — but finance signals override negatives
    for neg in _NEGATIVE_OVERRIDES:
        if neg in t:
            # Check if title also has a strong finance signal
            for fin in _FINANCE_OVERRIDE:
                if fin in t:
                    return True  # finance signal overrides the negative
            return False

    return True
