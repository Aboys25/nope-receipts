"""Heuristic tests: normalisation, None-safety, 8 components, band edges,
reasons, probabilities, exit cost.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixtures import NOW, calm_pool, doomed_pool, empty_pool, make_pool, watch_pool
from nope.heuristic import Heuristic


class TestNormalisation(unittest.TestCase):
    def test_to_float_and_int(self):
        self.assertEqual(Heuristic.to_float("123.45"), 123.45)
        self.assertEqual(Heuristic.to_float(None), None)
        self.assertEqual(Heuristic.to_float("garbage"), None)
        self.assertEqual(Heuristic.to_int("42"), 42)
        self.assertEqual(Heuristic.to_int(None), None)
        self.assertEqual(Heuristic.to_int("abc"), None)

    def test_strip_network_prefix(self):
        self.assertEqual(Heuristic.strip_network_prefix("solana_raydium", "solana"), "raydium")
        self.assertEqual(Heuristic.strip_network_prefix("ethereum_uniswap", "solana"), "ethereum_uniswap")
        self.assertIsNone(Heuristic.strip_network_prefix(None, "solana"))

    def test_normalize_pool_valid(self):
        p = make_pool(address="P1", price="0.5", reserve="10000")
        pool = Heuristic.normalize_pool(p, "solana", now=NOW)
        self.assertIsNotNone(pool)
        self.assertEqual(pool["address"], "P1")
        self.assertEqual(pool["price_usd"], 0.5)
        self.assertEqual(pool["reserve_usd"], 10000.0)

    def test_normalize_pool_skips_invalid(self):
        # no address
        self.assertIsNone(Heuristic.normalize_pool({"attributes": {"reserve_in_usd": "100"}}, "solana", now=NOW))
        # zero/negative price
        self.assertIsNone(Heuristic.normalize_pool(make_pool(price="0"), "solana", now=NOW))
        # missing reserve
        self.assertIsNone(Heuristic.normalize_pool(make_pool(reserve=""), "solana", now=NOW))

    def test_empty_pool_does_not_crash(self):
        pool = Heuristic.normalize_pool(empty_pool(), "solana", now=NOW)
        self.assertIsNotNone(pool)
        self.assertIsNone(pool["fdv_usd"])
        self.assertIsNone(pool["volume_usd"]["h1"])


class TestComponents(unittest.TestCase):
    def test_doomed_pool_is_nope(self):
        pool = Heuristic.normalize_pool(doomed_pool(), "solana", now=NOW)
        derived = Heuristic.calculate_derived_metrics(pool)
        comps = Heuristic.calculate_component_points(pool, derived)
        raw, risk = Heuristic.calculate_risk_points(comps)
        verdict = Heuristic.get_verdict(risk)
        self.assertEqual(verdict, "NOPE")
        self.assertGreaterEqual(risk, 55)
        self.assertEqual(comps["thin_reserve"]["points"], 20)
        self.assertEqual(comps["churn"]["points"], 14)
        self.assertEqual(comps["young_pool"]["points"], 10)

    def test_calm_pool_is_paper(self):
        pool = Heuristic.normalize_pool(calm_pool(), "solana", now=NOW)
        derived = Heuristic.calculate_derived_metrics(pool)
        comps = Heuristic.calculate_component_points(pool, derived)
        _, risk = Heuristic.calculate_risk_points(comps)
        self.assertEqual(Heuristic.get_verdict(risk), "PAPER")
        self.assertLess(risk, 35)

    def test_watch_pool_is_watch(self):
        pool = Heuristic.normalize_pool(watch_pool(), "solana", now=NOW)
        derived = Heuristic.calculate_derived_metrics(pool)
        comps = Heuristic.calculate_component_points(pool, derived)
        _, risk = Heuristic.calculate_risk_points(comps)
        self.assertEqual(Heuristic.get_verdict(risk), "WATCH")
        self.assertGreaterEqual(risk, 35)
        self.assertLess(risk, 55)

    def test_every_component_always_present_with_numbers(self):
        pool = Heuristic.normalize_pool(make_pool(reserve="4120", fdv="612000"), "solana", now=NOW)
        derived = Heuristic.calculate_derived_metrics(pool)
        comps = Heuristic.calculate_component_points(pool, derived)
        self.assertEqual(len(comps), 8)
        for cid in ("thin_reserve", "reserve_vs_fdv", "churn", "young_pool",
                    "trader_concentration", "sell_pressure", "momentum_exhaustion", "exit_cost"):
            self.assertIn(cid, comps)
            self.assertIn("points", comps[cid])
            self.assertIn("max_points", comps[cid])
            self.assertIn("evidence", comps[cid])
            self.assertIn("fired", comps[cid])
            # evidence contains numbers (digits)
            self.assertTrue(any(ch.isdigit() for ch in comps[cid]["evidence"]))

    def test_thin_reserve_band_edges(self):
        for reserve, expected in [("1500", 20), ("3000", 17), ("10000", 13),
                                   ("30000", 8), ("100000", 4), ("300000", 2), ("600000", 0)]:
            pool = Heuristic.normalize_pool(make_pool(reserve=reserve), "solana", now=NOW)
            derived = Heuristic.calculate_derived_metrics(pool)
            comps = Heuristic.calculate_component_points(pool, derived)
            self.assertEqual(comps["thin_reserve"]["points"], expected, f"reserve={reserve}")


class TestProbability(unittest.TestCase):
    def test_monotone_in_horizon_and_risk(self):
        for risk in (0, 25, 55, 80, 100):
            p1 = Heuristic.calculate_probability(risk, 1)
            p6 = Heuristic.calculate_probability(risk, 6)
            p24 = Heuristic.calculate_probability(risk, 24)
            self.assertLessEqual(p1, p6)
            self.assertLessEqual(p6, p24)

    def test_exact_risk_p24_values(self):
        self.assertAlmostEqual(Heuristic.calculate_probability(0, 24), 0.04, places=4)
        self.assertAlmostEqual(Heuristic.calculate_probability(35, 24), 0.32, places=4)
        self.assertAlmostEqual(Heuristic.calculate_probability(55, 24), 0.48, places=4)
        self.assertAlmostEqual(Heuristic.calculate_probability(80, 24), 0.68, places=4)
        self.assertAlmostEqual(Heuristic.calculate_probability(100, 24), 0.84, places=4)

    def test_clamped_bounds(self):
        p = Heuristic.calculate_probability(0, 1)
        self.assertGreaterEqual(p, 0.02)
        self.assertLessEqual(p, 0.95)


class TestExitCost(unittest.TestCase):
    def test_constant_product_formula(self):
        ec = Heuristic.exit_cost(1000.0, 500)
        # R=1000, S=500 -> half=500+500=1000 -> impact=100*500/1000=50%
        self.assertAlmostEqual(ec["impact_pct"], 50.0)
        self.assertAlmostEqual(ec["est_loss_usd"], 250.0)


if __name__ == "__main__":
    unittest.main()
