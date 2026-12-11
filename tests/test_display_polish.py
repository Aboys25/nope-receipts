"""Display polish only: young-pool reason text.

This locks the wording, not the goalposts — points, thresholds and the
event definition are unchanged, and old ledger receipts keep whatever
text they were printed with.
"""

import unittest

from nope.heuristic import Heuristic


class TestYoungPoolReason(unittest.TestCase):
    def reason(self, age):
        return Heuristic.score_young_pool({"pool_age_hours": age})

    def test_under_a_minute(self):
        self.assertEqual(self.reason(0.004), (10, "pool is under 1 minute old"))

    def test_minutes_not_zero_hours(self):
        self.assertEqual(self.reason(1.5 / 60), (10, "pool is 1 minute old"))
        self.assertEqual(self.reason(2.4 / 60), (10, "pool is 2 minutes old"))
        self.assertEqual(self.reason(0.99), (10, "pool is 59 minutes old"))

    def test_hours_and_points_unchanged(self):
        self.assertEqual(self.reason(1.0), (8, "pool is 1.0 hours old"))
        self.assertEqual(self.reason(5.25), (6, "pool is 5.2 hours old"))
        self.assertEqual(self.reason(100.0), (0, "pool is 100.0 hours old"))
        self.assertEqual(self.reason(None), (5, "pool age unknown"))


if __name__ == "__main__":
    unittest.main()
