"""Tests for the scoring and filtering logic in src/matcher.py."""

from datetime import datetime, timedelta, timezone

import yaml

from src.matcher import (
    _keyword_score, _location_score, _recency_score, _role_fit_score,
    _title_score, _transformation_bonus, detect_department, _domain_score,
    filter_jobs, score_jobs,
)
from src.models import Job

# Load the real profile for tier detection
with open("config/profile.yaml") as _f:
    PROFILE = yaml.safe_load(_f)


def _make_job(**kwargs) -> Job:
    """Helper to create a Job with sensible defaults."""
    defaults = {
        "title": "Test Job",
        "company": "TestCo",
        "location": "",
        "description": "",
        "url": "https://example.com",
        "source": "greenhouse",
        "posted_date": None,
    }
    defaults.update(kwargs)
    return Job(**defaults)


# ─── Tiered Domain Detection ────────────────────────────────


class TestTierDetection:
    def test_p2p_title(self):
        tier, sig = detect_department("Senior Manager, Procure to Pay", "", PROFILE)
        assert tier == "tier1_p2p"
        assert sig == "title"

    def test_ap_title_gets_ap_bonus(self):
        tier, _ = detect_department("Accounts Payable Manager", "AP close process automation", PROFILE)
        assert tier == "tier1_p2p_ap"

    def test_procurement_title(self):
        tier, _ = detect_department("Procurement Manager", "", PROFILE)
        assert tier == "tier1_p2p"

    def test_te_title(self):
        tier, _ = detect_department("Travel and Expense Manager", "", PROFILE)
        assert tier == "tier1b_te"

    def test_o2c_title(self):
        tier, _ = detect_department("Order to Cash Manager", "", PROFILE)
        assert tier == "tier1c_o2c"

    def test_billing_manager(self):
        tier, _ = detect_department("Billing Manager", "", PROFILE)
        assert tier == "tier1c_o2c"

    def test_payroll_title(self):
        tier, _ = detect_department("Payroll Operations Manager", "", PROFILE)
        assert tier == "tier1d_payroll"

    def test_finance_transformation_title(self):
        tier, _ = detect_department("Manager, Finance Transformation", "", PROFILE)
        assert tier == "tier2_transformation"

    def test_gbs_title(self):
        tier, _ = detect_department("Senior Manager Global Business Services", "", PROFILE)
        assert tier == "tier2_transformation"

    def test_finance_manager_general(self):
        tier, _ = detect_department("Finance Manager", "General finance work", PROFILE)
        assert tier == "tier3_general_finance"

    def test_marketing_manager_non_finance(self):
        tier, _ = detect_department("Marketing Program Manager", "Cross-functional work", PROFILE)
        assert tier == "tier5_non_finance"

    def test_sales_ops_adjacent(self):
        tier, _ = detect_department("Sales Operations Manager", "Build dashboards", PROFILE)
        assert tier == "tier4_adjacent"

    def test_generic_title_with_p2p_desc(self):
        tier, sig = detect_department(
            "Senior Program Manager",
            "Own invoice processing, vendor onboarding, procurement policy, and spend management."
        , PROFILE)
        assert tier == "tier1_p2p"
        assert sig == "description"

    def test_generic_title_no_signals(self):
        tier, _ = detect_department("Senior Manager", "Lead a team and drive results.", PROFILE)
        assert tier == "ambiguous"

    def test_non_finance_title_not_overridden(self):
        tier, _ = detect_department(
            "Marketing Manager",
            "Work with invoice processing and procurement team.",
        PROFILE)
        assert tier == "tier5_non_finance"


class TestTierScoring:
    def test_p2p_ap_gets_30(self):
        assert _domain_score("tier1_p2p_ap", "title") == 30

    def test_p2p_gets_25(self):
        assert _domain_score("tier1_p2p", "title") == 25

    def test_te_gets_22(self):
        assert _domain_score("tier1b_te", "title") == 22

    def test_o2c_gets_20(self):
        assert _domain_score("tier1c_o2c", "title") == 20

    def test_payroll_gets_18(self):
        assert _domain_score("tier1d_payroll", "title") == 18

    def test_transformation_gets_22(self):
        assert _domain_score("tier2_transformation", "title") == 22

    def test_general_finance_gets_8(self):
        assert _domain_score("tier3_general_finance", "title") == 8

    def test_ambiguous_gets_0(self):
        assert _domain_score("ambiguous", "none") == 0

    def test_adjacent_gets_neg25(self):
        assert _domain_score("tier4_adjacent", "title") == -25

    def test_non_finance_gets_neg40(self):
        assert _domain_score("tier5_non_finance", "title") == -40

    def test_description_detection_discounted(self):
        title_score = _domain_score("tier1_p2p", "title")
        desc_score = _domain_score("tier1_p2p", "description")
        assert desc_score < title_score


# ─── Transformation & AI Bonus ──────────────────────────────


class TestTransformationBonus:
    def test_rpa_gets_points(self):
        job = _make_job(description="Implement robotic process automation and RPA tools")
        pts = _transformation_bonus(job, PROFILE)
        assert pts >= 3

    def test_process_improvement_gets_points(self):
        job = _make_job(description="Drive process improvement and continuous improvement")
        pts = _transformation_bonus(job, PROFILE)
        assert pts >= 4

    def test_ai_in_operations_context(self):
        job = _make_job(title="Finance Operations Manager", description="Leverage AI to automate invoice processing")
        pts = _transformation_bonus(job, PROFILE)
        assert pts >= 3

    def test_max_capped_at_20(self):
        job = _make_job(description=(
            "RPA robotic process automation AI-first AI-enabled intelligent automation "
            "Automation Anywhere UIPath Kofax "
            "process improvement process optimization process redesign "
            "transformation roadmap change management continuous improvement "
            "future state design standardization digitization lean six sigma"
        ))
        pts = _transformation_bonus(job, PROFILE)
        assert pts == 20

    def test_no_signals_gets_0(self):
        job = _make_job(description="Standard finance role with basic reporting")
        pts = _transformation_bonus(job, PROFILE)
        assert pts == 0


# ─── Title scoring ──────────────────────────────────────────


class TestTitleScoring:
    def test_exact_match_scores_max(self):
        score = _title_score("Senior Manager Finance Operations", PROFILE, semantic=False)
        assert score == 15

    def test_bigram_match(self):
        score = _title_score("Lead, Finance Operations", PROFILE, semantic=False)
        assert score == 10

    def test_manager_plus_domain(self):
        score = _title_score("Manager, Finance", PROFILE, semantic=False)
        assert score == 7

    def test_irrelevant_title_scores_0(self):
        assert _title_score("Barista", PROFILE, semantic=False) == 0


# ─── Keyword scoring ───────────────────────────────────────


class TestKeywordScoring:
    def test_high_weight_keywords(self):
        job = _make_job(description="We need someone for Procure-to-Pay and Finance Operations")
        score = _keyword_score(job, PROFILE, semantic=False)
        assert score >= 4

    def test_no_keywords_scores_0(self):
        job = _make_job(description="Looking for a barista to make coffee")
        assert _keyword_score(job, PROFILE, semantic=False) == 0


# ─── Location scoring ──────────────────────────────────────


class TestLocationScoring:
    def test_primary_city_scores_10(self):
        assert _location_score("San Francisco, CA", PROFILE, semantic=False) == 10

    def test_remote_scores_7(self):
        assert _location_score("Remote", PROFILE, semantic=False) == 7

    def test_empty_location_scores_3(self):
        assert _location_score("", PROFILE, semantic=False) == 3

    def test_unmatched_location_scores_0(self):
        assert _location_score("London, UK", PROFILE, semantic=False) == 0


# ─── Recency scoring ───────────────────────────────────────


class TestRecencyScoring:
    def test_today_scores_5(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        assert _recency_score(today) == 5

    def test_3_days_ago_scores_3(self):
        date = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
        assert _recency_score(date) == 3

    def test_old_date_scores_0(self):
        assert _recency_score("2020-01-01") == 0

    def test_none_scores_0(self):
        assert _recency_score(None) == 0


# ─── Role fit scoring ──────────────────────────────────────


class TestRoleFitScoring:
    def test_engineer_gets_penalty(self):
        job = _make_job(title="Software Engineer", description="Build features.")
        assert _role_fit_score(job, PROFILE) <= -30

    def test_manager_gets_bonus(self):
        job = _make_job(title="Finance Operations Manager", description="Lead the team.")
        assert _role_fit_score(job, PROFILE) >= 10

    def test_technical_program_manager_not_penalized(self):
        job = _make_job(title="Technical Program Manager", description="Drive initiatives.")
        assert _role_fit_score(job, PROFILE) >= 10


# ─── End-to-end scoring ────────────────────────────────────


class TestScoreJobs:
    def test_p2p_manager_scores_very_high(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        job = _make_job(
            title="Senior Manager, Procure to Pay",
            company="Stripe",
            location="San Francisco, CA",
            description=(
                "Lead Procure-to-Pay and AP Operations transformation. "
                "Manage invoice processing, vendor onboarding, and payment processing. "
                "Drive process improvement and change management. "
                "Implement RPA and AI-enabled automation. "
                "Manage a team of direct reports. Own stakeholder management and governance."
            ),
            posted_date=today,
        )
        scored = score_jobs([job], PROFILE)
        _, score = scored[0]
        assert score >= 85, f"P2P manager scored {score}, expected 85+"

    def test_marketing_manager_scores_very_low(self):
        job = _make_job(
            title="Marketing Program Manager",
            company="Stripe",
            location="San Francisco, CA",
            description="Drive marketing campaigns and lead generation.",
        )
        scored = score_jobs([job], PROFILE)
        _, score = scored[0]
        assert score < 10, f"Marketing manager scored {score}, expected < 10"

    def test_irrelevant_job_scores_below_25(self):
        job = _make_job(
            title="Barista",
            company="Starbucks",
            location="London, UK",
            description="Make coffee and serve customers.",
        )
        scored = score_jobs([job], PROFILE)
        _, score = scored[0]
        assert score < 25

    def test_engineer_scores_very_low(self):
        job = _make_job(
            title="Senior Software Engineer",
            company="Stripe",
            location="San Francisco, CA",
            description="Build backend services in Python and Go.",
        )
        scored = score_jobs([job], PROFILE)
        _, score = scored[0]
        assert score < 10

    def test_finance_transformation_with_ai_scores_high(self):
        job = _make_job(
            title="Manager, Finance Transformation",
            company="Snowflake",
            location="San Francisco, CA",
            description=(
                "Lead finance transformation initiatives. Drive process redesign "
                "and operating model changes. Implement RPA and AI-enabled automation. "
                "Manage a team. Stakeholder management and governance."
            ),
        )
        scored = score_jobs([job], PROFILE)
        _, score = scored[0]
        assert score >= 75, f"Finance Transformation + AI scored {score}, expected 75+"


# ─── Filtering ──────────────────────────────────────────────


class TestFilterJobs:
    def _scored_job(self, title, score, desc=""):
        return (_make_job(title=title, description=desc), score)

    def test_excludes_intern(self):
        assert len(filter_jobs([self._scored_job("Finance Intern", 50)], PROFILE)) == 0

    def test_excludes_engineer(self):
        assert len(filter_jobs([self._scored_job("Software Engineer", 50)], PROFILE)) == 0

    def test_excludes_low_score(self):
        assert len(filter_jobs([self._scored_job("Finance Operations Manager", 10)], PROFILE)) == 0

    def test_keeps_valid_job(self):
        assert len(filter_jobs([self._scored_job("Senior Manager Finance Operations", 70)], PROFILE)) == 1

    def test_excludes_non_finance_below_40(self):
        jobs = [self._scored_job("Marketing Manager", 30, desc="marketing campaign lead generation")]
        result = filter_jobs(jobs, PROFILE)
        assert len(result) == 0

    def test_sorted_by_score_descending(self):
        jobs = [
            self._scored_job("Job A", 40),
            self._scored_job("Job C", 80),
            self._scored_job("Job B", 60),
        ]
        scores = [s for _, s in filter_jobs(jobs, PROFILE)]
        assert scores == [80, 60, 40]


# ─── Dedup (Job ID) ────────────────────────────────────────


class TestDedup:
    def test_same_job_same_id(self):
        job1 = _make_job(title="Finance Manager", company="Stripe", location="SF")
        job2 = _make_job(title="Finance Manager", company="Stripe", location="SF")
        assert job1.job_id == job2.job_id

    def test_different_title_different_id(self):
        job1 = _make_job(title="Finance Manager", company="Stripe", location="SF")
        job2 = _make_job(title="Operations Manager", company="Stripe", location="SF")
        assert job1.job_id != job2.job_id

    def test_case_insensitive_dedup(self):
        job1 = _make_job(title="Finance Manager", company="Stripe", location="SF")
        job2 = _make_job(title="finance manager", company="stripe", location="sf")
        assert job1.job_id == job2.job_id

    def test_explicit_job_id_preserved(self):
        job = Job(
            title="Test", company="Co", location="SF",
            description="", url="", source="greenhouse",
            job_id="custom-123",
        )
        assert job.job_id == "custom-123"
