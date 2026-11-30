import csv
import tempfile
import unittest
from datetime import date
from pathlib import Path

from tests import EXAMPLES
from tax_harvester.cli import main
from tax_harvester.household import load_config, run_household
from tax_harvester.ledger import holding_cost_views, xirr
from tax_harvester.models import AssetType, Side
from tax_harvester.parsers import load_file
from tax_harvester.parsers.casparser_json import parse_cas
from tax_harvester.parsers.zerodha import looks_like, parse_rows
from tax_harvester.prices import parse_amfi_nav
from tax_harvester.reporting import format_inr


class ParserTest(unittest.TestCase):
    def test_cas_sample(self):
        r = load_file(EXAMPLES / "self_cas_sample.json", "ABCDE1234F")
        self.assertEqual(r.instruments["INF879O01027"].asset_type, AssetType.EQUITY_MF)
        self.assertEqual(r.instruments["INF179KB1HP9"].asset_type, AssetType.OTHER)
        self.assertEqual(r.prices["INF879O01027"], 92.0)
        sips = [t for t in r.transactions if t.instrument_id == "INF879O01027"]
        self.assertEqual(len(sips), 24)  # stamp-duty rows dropped

    def test_cas_reversal_cancels_purchase(self):
        data = {
            "folios": [
                {
                    "PAN": "ABCDE1234F",
                    "schemes": [
                        {
                            "scheme": "Fund",
                            "isin": "INF000000001",
                            "type": "EQUITY",
                            "transactions": [
                                {"date": "2026-01-05", "units": 10, "nav": 10, "amount": 100, "type": "PURCHASE_SIP"},
                                {"date": "2026-01-07", "units": -10, "nav": 10, "amount": -100, "type": "REVERSAL"},
                                {"date": "2026-02-05", "units": 5, "nav": 20, "amount": 100, "type": "PURCHASE_SIP"},
                                {"date": "2026-03-05", "units": -2, "nav": 25, "amount": -50, "type": "REDEMPTION"},
                            ],
                        }
                    ],
                }
            ]
        }
        r = parse_cas(data, "ABCDE1234F")
        self.assertEqual([(t.side, t.units) for t in r.transactions], [(Side.BUY, 5), (Side.SELL, 2)])

    def test_pan_mismatch_warning(self):
        r = load_file(EXAMPLES / "self_cas_sample.json", "PQRSX6789K")
        self.assertTrue(any("belongs to PAN" in w for w in r.warnings))

    def test_zerodha_tradebook(self):
        headers = ["symbol", "isin", "trade_date", "exchange", "segment", "series", "trade_type", "quantity", "price"]
        self.assertTrue(looks_like(headers))
        rows = [
            {"symbol": "INFY", "isin": "INE009A01021", "trade_date": "2025-04-01", "segment": "EQ", "trade_type": "buy", "quantity": "10", "price": "1400.5"},
            {"symbol": "NIFTY25APRFUT", "isin": "", "trade_date": "2025-04-01", "segment": "FO", "trade_type": "buy", "quantity": "75", "price": "1"},
        ]
        r = parse_rows(rows, "ABCDE1234F")
        self.assertEqual(len(r.transactions), 1)
        self.assertEqual(r.instruments["INE009A01021"].asset_type, AssetType.STOCK)

    def test_amfi_nav_parse(self):
        text = (
            "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\n"
            "\nOpen Ended Schemes(Equity Scheme - Flexi Cap Fund)\n"
            "122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;92.1234;28-Nov-2026\n"
        )
        navs = parse_amfi_nav(text)
        self.assertAlmostEqual(navs["INF879O01027"], 92.1234)
        self.assertAlmostEqual(navs["122639"], 92.1234)


class LedgerAndReportTest(unittest.TestCase):
    def test_xirr(self):
        r = xirr([(date(2025, 1, 1), -100), (date(2026, 1, 1), 110)])
        self.assertAlmostEqual(r, 0.10, places=4)
        self.assertIsNone(xirr([(date(2025, 1, 1), -100)]))

    def test_format_inr(self):
        self.assertEqual(format_inr(12345678.9), "₹1,23,45,679")
        self.assertEqual(format_inr(-1250), "-₹1,250")
        self.assertEqual(format_inr(999), "₹999")

    def test_example_household_end_to_end(self):
        cfg = load_config(EXAMPLES / "household.toml")
        result = run_household(cfg)
        self_m, spouse = result.members
        self.assertAlmostEqual(spouse.plan.tax_saved, 4550, places=0)
        self.assertGreater(self_m.plan.tax_saved, 10_000)
        self.assertGreater(self_m.plan.ltcg_reset, 0)
        # Pools stay separate per PAN.
        self.assertTrue(all(a.pan == "ABCDE1234F" for a in self_m.plan.actions))
        views = holding_cost_views(spouse.plan, spouse.book)
        self.assertAlmostEqual(views[0].true_avg_cost, 280)
        self.assertAlmostEqual(views[0].broker_avg_cost, (125 * 280 + 875 * 240) / 1000)

    def test_single_pan_mode(self):
        cfg = load_config(EXAMPLES / "household.toml")
        result = run_household(cfg, only_pan="PQRSX6789K")
        self.assertEqual([m.profile.name for m in result.members], ["Spouse"])

    def test_cli_writes_all_outputs(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(main(["run", "--config", str(EXAMPLES / "household.toml"), "--out", d]), 0)
            out = Path(d)
            for name in ("report.md", "checklist.csv", "sip_lot_aging.csv", "true_cost_ledger.csv", "true_cost_ledger.pdf"):
                self.assertTrue((out / name).stat().st_size > 0, name)
            self.assertTrue((out / "true_cost_ledger.pdf").read_bytes().startswith(b"%PDF-1.4"))
            with open(out / "true_cost_ledger.csv") as f:
                rows = list(csv.DictReader(f))
            self.assertTrue(any(r["instrument"] == "Eternal (Zomato)" and r["original_price"] == "280.0" for r in rows))


if __name__ == "__main__":
    unittest.main()
