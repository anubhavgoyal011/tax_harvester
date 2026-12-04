import random
import unittest
from datetime import date
from pathlib import Path

from tax_harvester.payload import MemberFiles, build_payload

EX = Path(__file__).resolve().parents[1] / "examples"
FORBIDDEN = ("ABCDE1234F", "PQRSX6789K", "INF", "INE", "Parag", "Infosys", "HDFC", "12345678")


def _strings(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)
    elif isinstance(node, str):
        yield node


class PayloadTest(unittest.TestCase):
    def build(self, seed=1):
        members = [
            MemberFiles("Self", "ABCDE1234F", [EX / "self_cas_sample.json", EX / "self_stocks.csv"], bf_ltcl=1000),
            MemberFiles("Spouse", "PQRSX6789K", [EX / "spouse_stocks.csv"], surcharge="0.10"),
        ]
        prices = {"INE155A01022": 900.0, "INE040A01034": 1600.0}
        return build_payload(members, date(2027, 2, 9), date(2027, 2, 10), prices, rng=random.Random(seed))

    def test_no_identifying_strings_leave_the_browser(self):
        res = self.build()
        leaked = [s for s in _strings(res.payload) for f in FORBIDDEN if f in s]
        self.assertEqual(leaked, [])

    def test_ids_are_opaque_and_mapped_locally(self):
        res = self.build()
        ids = [p["id"] for pan in res.payload["pans"] for p in pan["positions"]]
        self.assertTrue(ids)
        self.assertTrue(all(i.startswith("p") and i[1:].isdigit() for i in ids))
        self.assertEqual(set(ids), set(res.names))
        self.assertTrue(all("name" in v and "instrument_id" in v for v in res.names.values()))

    def test_ids_shuffle_between_runs(self):
        a = self.build(seed=1).names
        b = self.build(seed=2).names
        self.assertNotEqual({k: v["instrument_id"] for k, v in a.items()}, {k: v["instrument_id"] for k, v in b.items()})

    def test_inputs_and_shape(self):
        res = self.build()
        p1, p2 = res.payload["pans"]
        self.assertEqual(p1["brought_forward"]["ltcl_paise"], 100000)
        self.assertEqual(p2["surcharge"], "0.10")
        self.assertEqual(res.payload["rules_version"], "fy2026-27.r1")
        for pan in res.payload["pans"]:
            for pos in pan["positions"]:
                dates = [l["buy_date"] for l in pos["lots"]]
                self.assertEqual(dates, sorted(dates))
                self.assertIn(pos["venue"], ("ZERODHA_KITE", "ZERODHA_COIN", "MF_FOLIO", "OTHER_BROKER"))

    def test_folio_stays_local(self):
        res = self.build()
        folios = {v["folio"] for v in res.names.values() if v["folio"]}
        self.assertIn("12345678/90", folios)
        for f in folios:
            self.assertNotIn(f, str(res.payload))

    def test_realized_gains_this_fy(self):
        res = self.build()
        # Infosys: bought Jan-2026, sold Aug-2026 (short-term) 200 x (1900 - 1500) = 80,000.
        self.assertEqual(res.payload["pans"][0]["realized"]["st_paise"], 8_000_000)


if __name__ == "__main__":
    unittest.main()
