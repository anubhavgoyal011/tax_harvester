import sys
import unittest

from tests import EXAMPLES  # noqa: F401
from tax_harvester import compat


class RapidfuzzShimTest(unittest.TestCase):
    def test_scores(self):
        self.assertAlmostEqual(compat.token_sort_ratio("fund flexi cap", "flexi cap fund"), 100)
        self.assertLess(compat.token_sort_ratio("abc", "xyz"), 50)
        self.assertEqual(compat.default_process("Axis ELSS - Direct (G)"), "axis elss direct g")

    def test_extract_one_matches_rapidfuzz_shape(self):
        choices = {"parag parikh flexi cap": 1, "quant small cap": 2}.keys()
        choice, score, key = compat.extractOne(
            "Parag Parikh Flexi Cap Fund", choices, processor=compat.default_process, scorer=compat.token_sort_ratio
        )
        self.assertEqual(choice, "parag parikh flexi cap")
        self.assertEqual(key, 0)
        self.assertGreater(score, 80)
        self.assertIsNone(compat.extractOne("x", []))

    def test_ensure_registers_modules_when_missing(self):
        saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k.startswith("rapidfuzz")}
        try:
            try:
                import rapidfuzz  # noqa: F401

                self.skipTest("real rapidfuzz installed")
            except ImportError:
                pass
            self.assertTrue(compat.ensure_rapidfuzz())
            from rapidfuzz import fuzz, process, utils  # noqa: F401

            self.assertIs(process.extractOne, compat.extractOne)
        finally:
            for k in [k for k in sys.modules if k.startswith("rapidfuzz")]:
                del sys.modules[k]
            sys.modules.update(saved)


if __name__ == "__main__":
    unittest.main()
