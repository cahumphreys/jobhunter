"""Tests for salary extraction."""

from src.salary_parser import extract_salary, format_salary


class TestStandardRanges:
    def test_dollar_dash_dollar(self):
        sal = extract_salary("Salary: $150,000 - $200,000 per year")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_dollar_to_dollar(self):
        sal = extract_salary("$150,000 to $200,000 annually")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_em_dash(self):
        sal = extract_salary("$150,000–$200,000")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_long_em_dash(self):
        sal = extract_salary("$150,000—$200,000")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_spaced_em_dash(self):
        sal = extract_salary("$150,000 — $200,000")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_k_uppercase(self):
        sal = extract_salary("Compensation: $150K - $200K")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_k_lowercase(self):
        sal = extract_salary("$150k-$200k")
        assert sal["min"] == 150_000 and sal["max"] == 200_000


class TestCompactFormats:
    def test_compact_range(self):
        sal = extract_salary("$150-200K")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_compact_with_dollar_signs(self):
        sal = extract_salary("$150-$200k")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_compact_both_k(self):
        sal = extract_salary("$150k - 200k")
        assert sal["min"] == 150_000 and sal["max"] == 200_000


class TestHourlyRates:
    def test_hourly_range_slash(self):
        sal = extract_salary("Pay: $72/hr - $95/hr")
        assert sal["min"] == 72 * 2080 and sal["max"] == 95 * 2080
        assert sal["type"] == "hourly_converted"

    def test_hourly_range_per_hour(self):
        sal = extract_salary("$72 - $95 per hour")
        assert sal["min"] == 72 * 2080 and sal["max"] == 95 * 2080

    def test_hourly_range_decimal(self):
        sal = extract_salary("$72.00 - $95.00/hour")
        assert sal["min"] == int(72 * 2080) and sal["max"] == int(95 * 2080)

    def test_hourly_single(self):
        sal = extract_salary("Pay rate: $72/hr for this role")
        assert sal["min"] == 72 * 2080 and sal["max"] == 72 * 2080

    def test_hourly_word(self):
        sal = extract_salary("$72-$95 hourly")
        assert sal["min"] == 72 * 2080 and sal["max"] == 95 * 2080


class TestLabeledFormats:
    def test_salary_label(self):
        sal = extract_salary("Salary: $150,000 - $200,000")
        assert sal["min"] == 150_000

    def test_salary_range_label(self):
        sal = extract_salary("Salary Range: $150K-$200K")
        assert sal["min"] == 150_000

    def test_base_salary_label(self):
        sal = extract_salary("Base Salary: $150,000 - $200,000")
        assert sal["min"] == 150_000

    def test_compensation_label(self):
        sal = extract_salary("Compensation: $150K-$200K")
        assert sal["min"] == 150_000

    def test_pay_range_label(self):
        sal = extract_salary("Pay Range: $150,000 - $200,000")
        assert sal["min"] == 150_000

    def test_base_pay_range_sentence(self):
        sal = extract_salary("The base salary range for this role is $150,000 - $200,000")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_expected_salary_range(self):
        sal = extract_salary("Expected salary range: $150K - $200K")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_pay_range_annually(self):
        sal = extract_salary("pay range for this role is $150,000 - $200,000 annually")
        assert sal["min"] == 150_000


class TestOTEFormats:
    def test_ote_label(self):
        sal = extract_salary("OTE: $200,000 - $250,000")
        assert sal["min"] == 200_000 and sal["max"] == 250_000
        assert sal["type"] == "ote"

    def test_on_target_earnings(self):
        sal = extract_salary("On-target earnings: $200K - $250K")
        assert sal["min"] == 200_000 and sal["type"] == "ote"

    def test_total_compensation(self):
        sal = extract_salary("Total compensation: $200,000 - $250,000")
        assert sal["min"] == 200_000 and sal["type"] == "ote"


class TestCaliforniaPayTransparency:
    def test_us_base_salary_range(self):
        sal = extract_salary("The US base salary range for this position is $150,000-$200,000")
        assert sal["min"] == 150_000 and sal["max"] == 200_000

    def test_for_us_based_candidates(self):
        sal = extract_salary("For US based candidates, the base salary range is $150,000 to $200,000")
        assert sal["min"] == 150_000

    def test_pay_transparency_usd(self):
        sal = extract_salary("Pay transparency: $150,000-$200,000 USD")
        assert sal["min"] == 150_000

    def test_base_pay_range_per_year(self):
        sal = extract_salary("This role's base pay range is $150,000 to $200,000 per year")
        assert sal["min"] == 150_000

    def test_annual_base_salary_usd(self):
        sal = extract_salary("Annual base salary range: $150,000-$200,000 USD")
        assert sal["min"] == 150_000

    def test_salary_at_end_of_long_description(self):
        desc = "A" * 5000 + " The base salary for this role is $160,000-$210,000 USD."
        sal = extract_salary(desc)
        assert sal["min"] == 160_000 and sal["max"] == 210_000


class TestHTMLEmbedded:
    """Greenhouse/Ashby format with HTML tags and entities."""

    def test_greenhouse_pay_range_div(self):
        text = (
            '<div class="pay-range"><span>$178,900</span>'
            '<span class="divider">&mdash;</span>'
            '<span>$245,950 USD</span></div>'
        )
        sal = extract_salary(text)
        assert sal is not None
        assert sal["min"] == 178_900 and sal["max"] == 245_950

    def test_multiple_pay_ranges_takes_first(self):
        text = (
            '<div class="pay-range"><span>$178,900</span>'
            '<span class="divider">&mdash;</span>'
            '<span>$245,950 USD</span></div>'
            '<div class="pay-range"><span>$161,000</span>'
            '<span class="divider">&mdash;</span>'
            '<span>$221,300 USD</span></div>'
        )
        sal = extract_salary(text)
        assert sal["min"] == 178_900

    def test_dollar_entity(self):
        sal = extract_salary("Salary: &#36;150,000 - &#36;200,000")
        assert sal["min"] == 150_000

    def test_nbsp_in_text(self):
        sal = extract_salary("$150,000&nbsp;-&nbsp;$200,000 USD")
        assert sal["min"] == 150_000

    def test_double_dollar_typo(self):
        sal = extract_salary("will begin at $141,000.00 and up to $$195,000.00")
        # Should extract the range
        assert sal is not None
        assert sal["min"] == 141_000


class TestPerYearFormats:
    def test_slash_yr(self):
        sal = extract_salary("$190,000/yr to $210,000/yr")
        assert sal["min"] == 190_000 and sal["max"] == 210_000

    def test_slash_year(self):
        sal = extract_salary("$190,000/year - $210,000/year")
        assert sal["min"] == 190_000


class TestSingleSalary:
    def test_single_with_annual(self):
        sal = extract_salary("$150,000 per year")
        assert sal["min"] == 150_000 and sal["max"] == 150_000

    def test_single_k_with_annual(self):
        sal = extract_salary("$150K annually")
        assert sal["min"] == 150_000


class TestSkipNonSalary:
    def test_ignore_rsu(self):
        sal = extract_salary("$50,000 in RSUs plus equity refresh")
        assert sal is None

    def test_ignore_signing_bonus(self):
        sal = extract_salary("signing bonus of $10,000 for the role")
        assert sal is None

    def test_ignore_revenue_figure(self):
        sal = extract_salary("We grew to $5,000,000 ARR last year")
        assert sal is None

    def test_salary_after_revenue(self):
        text = "Our company raised $50 million in Series B. Salary: $150,000 - $200,000"
        sal = extract_salary(text)
        assert sal["min"] == 150_000

    def test_ignore_reimbursement(self):
        sal = extract_salary("$15,000 lifetime reimbursement for fertility")
        assert sal is None


class TestEdgeCases:
    def test_none_input(self):
        assert extract_salary(None) is None

    def test_empty_string(self):
        assert extract_salary("") is None

    def test_no_salary(self):
        assert extract_salary("Great opportunity at a fast-growing company") is None

    def test_raw_field_present(self):
        sal = extract_salary("$150K - $200K annually")
        assert "raw" in sal

    def test_type_field_present(self):
        sal = extract_salary("$150,000 - $200,000 per year")
        assert sal["type"] == "base"


class TestFormatSalary:
    def test_range(self):
        assert format_salary({"min": 150000, "max": 200000, "raw": "", "type": "base"}) == "$150K-$200K"

    def test_single(self):
        assert format_salary({"min": 150000, "max": 150000, "raw": "", "type": "base"}) == "$150K"

    def test_none(self):
        assert format_salary(None) == "Not listed"

    def test_ote_suffix(self):
        assert format_salary({"min": 200000, "max": 250000, "raw": "", "type": "ote"}) == "$200K-$250K OTE"

    def test_hourly_suffix(self):
        assert format_salary({"min": 149760, "max": 197600, "raw": "", "type": "hourly_converted"}) == "$150K-$198K (hourly)"
