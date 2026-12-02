import unittest
from datetime import date

from tests import EXAMPLES  # noqa: F401  (sets sys.path)
from tax_harvester.rules import (
    TaxRules,
    default_harvest_cutoff,
    financial_year,
    fy_label,
    is_long_term,
    long_term_from,
)


class RulesTest(unittest.TestCase):
    def test_effective_rates_include_cess(self):
        r = TaxRules()
        self.assertAlmostEqual(r.effective_stcg_rate, 0.208)
        self.assertAlmostEqual(r.effective_ltcg_rate, 0.13)

    def test_long_term_needs_more_than_twelve_months(self):
        buy = date(2025, 1, 10)
        self.assertEqual(long_term_from(buy), date(2026, 1, 11))
        self.assertFalse(is_long_term(buy, date(2026, 1, 10)))
        self.assertTrue(is_long_term(buy, date(2026, 1, 11)))

    def test_leap_day_purchase(self):
        self.assertEqual(long_term_from(date(2024, 2, 29)), date(2025, 3, 1))

    def test_financial_year(self):
        self.assertEqual(financial_year(date(2026, 3, 31)), 2025)
        self.assertEqual(financial_year(date(2026, 4, 1)), 2026)
        self.assertEqual(fy_label(2026), "FY2026-27")
        self.assertEqual(default_harvest_cutoff(date(2026, 11, 30)), date(2027, 3, 28))


if __name__ == "__main__":
    unittest.main()
