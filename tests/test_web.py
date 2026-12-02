import json
import unittest

from tests import EXAMPLES
from tax_harvester import web


def request(**kw):
    r = {
        "as_of": "2027-02-09",
        "execution_date": "2027-02-10",
        "members": [
            {"label": "Self", "pan": "ABCDE1234F", "files": [str(EXAMPLES / "self_cas_sample.json"), str(EXAMPLES / "self_stocks.csv")]},
            {"label": "Spouse", "pan": "PQRSX6789K", "files": [str(EXAMPLES / "spouse_stocks.csv")], "bf_ltcl": "5000"},
        ],
        "prices": {"INE155A01022": "900", "INE040A01034": "1600", "INE758T01015": "250"},
    }
    r.update(kw)
    return r


class WebTest(unittest.TestCase):
    def test_build_family(self):
        out = json.loads(web.build_payload_json(json.dumps(request())))
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["payload"]["pans"]), 2)
        self.assertEqual(out["payload"]["pans"][1]["brought_forward"]["ltcl_paise"], 500000)
        self.assertEqual(out["needs_attention"], [])
        self.assertNotIn("ABCDE1234F", json.dumps(out["payload"]))

    def test_missing_price_needs_attention(self):
        out = json.loads(web.build_payload_json(json.dumps(request(prices={}))))
        reasons = {n["instrument_id"]: n["reason"] for n in out["needs_attention"]}
        self.assertEqual(reasons.get("INE758T01015"), "PRICE_MISSING")

    def test_errors_are_returned_not_raised(self):
        out = json.loads(web.build_payload_json(json.dumps({"members": [{"label": "A", "pan": "", "files": []}]})))
        self.assertFalse(out["ok"])
        self.assertIn("PAN", out["error"])
        dup = {"members": [{"pan": "ABCDE1234F", "files": []}, {"pan": "ABCDE1234F", "files": []}]}
        self.assertIn("different PAN", json.loads(web.build_payload_json(json.dumps(dup)))["error"])


if __name__ == "__main__":
    unittest.main()
