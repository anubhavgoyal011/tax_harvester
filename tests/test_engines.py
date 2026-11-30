import unittest
from datetime import date

from tests import EXAMPLES  # noqa: F401
from tax_harvester.lots import build_lot_book
from tax_harvester.models import AssetType, CostModel, Instrument, MemberProfile, Side, Transaction
from tax_harvester.optimizer import GAIN_HARVEST, LOSS_HARVEST, plan_member
from tax_harvester.sip_aging import (
    HARVEST_BEFORE,
    HOLD,
    SAFE,
    ST_HARVESTABLE,
    TRAP,
    WAIT,
    classify_lot,
)
from tax_harvester.models import Lot

PAN = "ABCDE1234F"
AS_OF = date(2026, 11, 30)
NO_COSTS = CostModel(0, 0, 0, 0)


def stock(id_):
    return Instrument(id_, id_, AssetType.STOCK)


def buy(id_, d, units, price):
    return Transaction(PAN, id_, d, Side.BUY, units, price)


def sell(id_, d, units, price):
    return Transaction(PAN, id_, d, Side.SELL, units, price)


def plan(txns, instruments, prices, member=None, costs=NO_COSTS, **kw):
    member = member or MemberProfile(PAN, "Self")
    inst = {i.id: i for i in instruments}
    book = build_lot_book(txns, inst)
    return plan_member(member, book, inst, prices, AS_OF, costs=costs, **kw), book


class LotBookTest(unittest.TestCase):
    def test_fifo_realised_gains(self):
        inst = {"X": stock("X")}
        book = build_lot_book(
            [buy("X", date(2024, 1, 1), 10, 100), buy("X", date(2026, 1, 1), 10, 200), sell("X", date(2026, 6, 1), 15, 150)],
            inst,
        )
        lt, st = book.realized
        self.assertTrue(lt.long_term)
        self.assertAlmostEqual(lt.gain, 10 * 50)
        self.assertFalse(st.long_term)
        self.assertAlmostEqual(st.gain, 5 * -50)
        self.assertAlmostEqual(book.units_held("X"), 5)

    def test_grandfathering(self):
        inst = {"G": Instrument("G", "G", AssetType.STOCK, fmv_2018=300)}
        book = build_lot_book([buy("G", date(2017, 5, 1), 10, 100), sell("G", date(2026, 5, 1), 10, 400)], inst)
        self.assertAlmostEqual(book.realized[0].gain, 10 * (400 - 300))

    def test_oversell_warns(self):
        book = build_lot_book([buy("X", date(2025, 1, 1), 1, 10), sell("X", date(2025, 2, 1), 2, 10)], {"X": stock("X")})
        self.assertTrue(book.warnings)


class OptimizerTest(unittest.TestCase):
    def test_partial_ltcl_harvest_stops_at_exemption(self):
        p, _ = plan(
            [
                buy("ITC", date(2021, 7, 1), 2000, 210),
                sell("ITC", date(2026, 6, 15), 2000, 290),
                buy("Z", date(2024, 11, 1), 1000, 280),
            ],
            [stock("ITC"), stock("Z")],
            {"Z": 240},
        )
        self.assertAlmostEqual(p.baseline.tax, 35_000 * 0.13)
        self.assertAlmostEqual(p.final.tax, 0)
        (a,) = p.actions
        self.assertEqual(a.kind, LOSS_HARVEST)
        self.assertAlmostEqual(a.units, 875)

    def test_stcl_harvest_offsets_stcg(self):
        p, _ = plan(
            [buy("A", date(2026, 1, 1), 100, 100), sell("A", date(2026, 6, 1), 100, 200), buy("B", date(2026, 5, 1), 100, 100)],
            [stock("A"), stock("B")],
            {"B": 50},
        )
        self.assertAlmostEqual(p.baseline.tax, 10_000 * 0.208)
        self.assertAlmostEqual(p.final.tax, 5_000 * 0.208)
        self.assertAlmostEqual(p.actions[0].st_gain, -5_000)

    def test_fifo_gain_lots_block_unprofitable_harvest(self):
        # Reaching the loss lot means first selling a large short-term gain lot: not worth it.
        p, _ = plan(
            [
                buy("A", date(2026, 1, 1), 100, 100),
                sell("A", date(2026, 6, 1), 100, 120),  # STCG 2,000
                buy("B", date(2026, 2, 1), 100, 50),  # ST gain 5,000 at price 100
                buy("B", date(2026, 7, 1), 100, 110),  # ST loss 1,000
            ],
            [stock("A"), stock("B")],
            {"B": 100},
            harvest_gains=False,
        )
        self.assertEqual(p.actions, [])

    def test_no_loss_harvest_when_ltcg_within_exemption(self):
        p, _ = plan(
            [buy("A", date(2023, 1, 1), 100, 100), sell("A", date(2026, 6, 1), 100, 500), buy("B", date(2024, 1, 1), 100, 100)],
            [stock("A"), stock("B")],
            {"B": 60},
            harvest_gains=False,
        )
        self.assertEqual(p.actions, [])

    def test_gain_harvest_fills_exemption_exactly(self):
        p, _ = plan(
            [buy("A", date(2020, 1, 1), 10_000, 100), sell("A", date(2026, 5, 1), 1000, 150)],  # LTCG 50k realised
            [stock("A")],
            {"A": 200},
        )
        (a,) = p.actions
        self.assertEqual(a.kind, GAIN_HARVEST)
        self.assertAlmostEqual(a.lt_gain, 75_000)
        self.assertAlmostEqual(a.units, 750)
        self.assertAlmostEqual(p.final.tax, 0)
        self.assertAlmostEqual(p.ltcg_reset, 75_000)

    def test_gain_harvest_preserves_carried_forward_losses(self):
        member = MemberProfile(PAN, "Self", carry_forward_ltcl=200_000)
        p, _ = plan([buy("A", date(2020, 1, 1), 1000, 100)], [stock("A")], {"A": 200}, member=member)
        self.assertEqual(p.actions, [])

    def test_gain_harvest_skips_exit_load_lots(self):
        mf = Instrument.with_defaults("F", "Fund", AssetType.EQUITY_MF)
        p, _ = plan([buy("F", date(2026, 2, 1), 100, 10)], [mf], {"F": 20})
        self.assertEqual(p.actions, [])

    def test_exit_load_blocks_small_loss_harvest(self):
        mf = Instrument.with_defaults("F", "Fund", AssetType.EQUITY_MF)
        p, _ = plan(
            [buy("A", date(2026, 1, 1), 100, 100), sell("A", date(2026, 6, 1), 100, 200), buy("F", date(2026, 10, 1), 1000, 100)],
            [stock("A"), mf],
            {"F": 99},  # loss 1,000 -> tax value 208 < exit load 990
        )
        self.assertEqual(p.actions, [])

    def test_missing_price_warns(self):
        p, _ = plan([buy("A", date(2024, 1, 1), 1, 1)], [stock("A")], {})
        self.assertTrue(any("no current price" in w for w in p.warnings))


class SipAgingTest(unittest.TestCase):
    def setUp(self):
        self.mf = Instrument.with_defaults("F", "Fund", AssetType.EQUITY_MF)
        self.cutoff = date(2027, 3, 28)

    def status(self, buy_date, cost, price=100.0):
        lot = Lot(PAN, "F", buy_date, 100, cost)
        return classify_lot(PAN, self.mf, lot, price, AS_OF, self.cutoff)

    def test_statuses(self):
        self.assertEqual(self.status(date(2025, 1, 5), 80).status, SAFE)
        wait = self.status(date(2026, 1, 5), 80)
        self.assertEqual(wait.status, WAIT)
        self.assertEqual(wait.days_to_wait, (date(2027, 1, 6) - AS_OF).days)
        self.assertGreater(wait.estimated_benefit, 2000 * (0.208 - 0.13))
        self.assertEqual(self.status(date(2026, 10, 5), 101).status, TRAP)  # loss 100, load 100
        self.assertEqual(self.status(date(2026, 8, 5), 80).status, TRAP)  # ST gain under load
        self.assertEqual(self.status(date(2026, 2, 5), 130).status, HARVEST_BEFORE)
        self.assertEqual(self.status(date(2026, 6, 5), 130).status, ST_HARVESTABLE)

    def test_hold_when_no_exit_load(self):
        s = classify_lot(PAN, Instrument("S", "S", AssetType.STOCK), Lot(PAN, "S", date(2026, 6, 5), 10, 50), 100, AS_OF, self.cutoff)
        self.assertEqual(s.status, HOLD)


if __name__ == "__main__":
    unittest.main()
