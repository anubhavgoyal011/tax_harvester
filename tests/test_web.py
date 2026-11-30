import json
import tempfile
import unittest

from tests import EXAMPLES
from tax_harvester import web


def payload(out_dir, **kw):
    p = {
        "as_of": "2026-11-30",
        "members": [
            {"name": "Self", "pan": "ABCDE1234F", "files": [str(EXAMPLES / "self_cas_sample.json"), str(EXAMPLES / "self_stocks.csv")]},
            {"name": "Spouse", "pan": "PQRSX6789K", "relation": "spouse", "files": [str(EXAMPLES / "spouse_stocks.csv")]},
        ],
        "price_files": [str(EXAMPLES / "prices.csv")],
        "out_dir": out_dir,
    }
    p.update(kw)
    return p


class WebTest(unittest.TestCase):
    def test_run_family(self):
        with tempfile.TemporaryDirectory() as d:
            r = web.run(payload(d))
        self.assertEqual(r["fy"], "FY2026-27")
        self.assertEqual(r["cutoff"], "2027-03-28")
        self.assertAlmostEqual(r["totals"]["tax_saved"], 18_808, delta=5)
        self.assertEqual(len(r["members"]), 2)
        self.assertEqual(r["missing_prices"], [])
        self.assertTrue(r["checklist"])
        self.assertTrue(r["lots"])
        self.assertIsNotNone(r["members"][0]["xirr_true"])
        json.dumps(r)  # must be JSON-serialisable

    def test_missing_prices_reported_and_manual_price_used(self):
        with tempfile.TemporaryDirectory() as d:
            r = web.run(payload(d, price_files=[]))
            ids = {m["id"] for m in r["missing_prices"]}
            self.assertIn("INE758T01015", ids)
            r2 = web.run(payload(d, price_files=[], prices={"INE758T01015": "240"}))
        spouse = r2["members"][1]
        self.assertAlmostEqual(spouse["tax_saved"], 4550, places=0)

    def test_errors_are_returned_not_raised(self):
        out = json.loads(web.run_json(json.dumps({"members": [{"name": "A", "pan": "", "files": []}]})))
        self.assertFalse(out["ok"])
        self.assertIn("PAN", out["error"])
        dup = {"members": [{"pan": "ABCDE1234F", "files": []}, {"pan": "ABCDE1234F", "files": []}]}
        self.assertIn("different PAN", json.loads(web.run_json(json.dumps(dup)))["error"])


if __name__ == "__main__":
    unittest.main()
