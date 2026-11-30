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
from tax_harvester.tax import GainPools, compute_tax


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


class TaxTest(unittest.TestCase):
    def test_exemption_and_rates(self):
        r = compute_tax(GainPools(st=100_000, lt=200_000))
        self.assertAlmostEqual(r.stcg_tax, 20_800)
        self.assertAlmostEqual(r.ltcg_tax, 75_000 * 0.13)
        self.assertAlmostEqual(r.exemption_room, 0)

    def test_stcl_offsets_ltcg_but_ltcl_cannot_offset_stcg(self):
        r = compute_tax(GainPools(st=-50_000, lt=200_000))
        self.assertAlmostEqual(r.lt_after_setoff, 150_000)
        r = compute_tax(GainPools(st=50_000, lt=-80_000))
        self.assertAlmostEqual(r.st_taxable, 50_000)
        self.assertAlmostEqual(r.ltcl_carry_forward, 80_000)

    def test_brought_forward_losses(self):
        r = compute_tax(GainPools(st=30_000, lt=200_000), carry_forward_stcl=50_000, carry_forward_ltcl=10_000)
        self.assertAlmostEqual(r.st_taxable, 0)
        # LTCL b/f 10k first, then leftover STCL b/f 20k.
        self.assertAlmostEqual(r.lt_after_setoff, 170_000)
        self.assertAlmostEqual(r.stcl_carry_forward, 0)
        self.assertAlmostEqual(r.ltcg_tax, 45_000 * 0.13)

    def test_surcharge(self):
        r = compute_tax(GainPools(st=100_000), rules=TaxRules(surcharge=0.15))
        self.assertAlmostEqual(r.stcg_tax, 100_000 * 0.20 * 1.15 * 1.04)


if __name__ == "__main__":
    unittest.main()
