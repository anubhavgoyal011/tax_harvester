import json
import tempfile
import unittest
from pathlib import Path

from tests import EXAMPLES
from tax_harvester.cli import main
from tax_harvester.models import AssetType, Side
from tax_harvester.parsers import load_file
from tax_harvester.parsers.casparser_json import parse_cas
from tax_harvester.parsers.zerodha import looks_like, parse_rows
from tax_harvester.prices import parse_amfi_nav


class ParserTest(unittest.TestCase):
    def test_cas_sample(self):
        r = load_file(EXAMPLES / "self_cas_sample.json", "ABCDE1234F")
        ppfas = "INF879O01027@12345678/90"
        self.assertEqual(r.instruments[ppfas].asset_type, AssetType.EQUITY_MF)
        self.assertEqual(r.instruments[ppfas].folio, "12345678/90")
        self.assertTrue(any(k.startswith("INF179KB1HP9@") and v.asset_type == AssetType.OTHER for k, v in r.instruments.items()))
        self.assertEqual(r.prices[ppfas], 92.0)
        sips = [t for t in r.transactions if t.instrument_id == ppfas]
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

    def test_same_scheme_in_two_folios_is_two_positions(self):
        def folio(no, units, nav):
            return {
                "folio": no,
                "PAN": "ABCDE1234F",
                "schemes": [{"scheme": "quant Small Cap Fund - Direct Plan - Growth", "isin": "INF966L01689", "type": "EQUITY",
                             "valuation": {"nav": 250},
                             "transactions": [{"date": "2023-11-06", "units": units, "nav": nav, "amount": units * nav, "type": "PURCHASE"}]}],
            }
        r = parse_cas({"folios": [folio("51021564512 / 0", 100, 150), folio("51043185796 / 0", 5, 160)]}, "ABCDE1234F")
        ids = sorted(r.instruments)
        self.assertEqual(ids, ["INF966L01689@51021564512 / 0", "INF966L01689@51043185796 / 0"])
        self.assertEqual({t.instrument_id for t in r.transactions}, set(ids))

    def test_unclaimed_redemption_plans_are_excluded(self):
        data = {"folios": [{"folio": "9101", "PAN": "ABCDE1234F", "schemes": [
            {"scheme": "Axis Unclaimed Redemption - Plan Above 3 Years", "isin": "INF846K01Z00", "type": "EQUITY", "transactions": []}]}]}
        r = parse_cas(data, "ABCDE1234F")
        self.assertEqual(next(iter(r.instruments.values())).asset_type, AssetType.OTHER)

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


class CliTest(unittest.TestCase):
    def test_payload_command(self):
        with tempfile.TemporaryDirectory() as d:
            out, names = Path(d) / "payload.json", Path(d) / "names.json"
            rc = main([
                "payload", "--member", "Self=ABCDE1234F",
                "--file", f"Self={EXAMPLES / 'self_cas_sample.json'}",
                "--as-of", "2027-02-09", "--execution-date", "2027-02-10",
                "--out", str(out), "--names", str(names),
            ])
            self.assertEqual(rc, 0)
            payload = json.loads(out.read_text())
            self.assertNotIn("ABCDE1234F", out.read_text())
            self.assertEqual(payload["pans"][0]["slot"], 1)
            self.assertTrue(json.loads(names.read_text())["names"])


if __name__ == "__main__":
    unittest.main()
