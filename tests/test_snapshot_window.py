"""The page snapshot is windowed; the evidence and the numbers are not.

Locks three things: docs/data.json carries only the latest receipts plus
every receipt something else points at (league demo, biggest misses,
snapshot-pins.json), every aggregate is still computed from the full
ledger, and the window discloses itself in the snapshot.
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from nope.config import Config
from nope.ledger import Ledger
from nope.site import SNAPSHOT_LATEST_RECEIPTS, SiteBuilder

T0 = datetime(2026, 12, 11, tzinfo=timezone.utc)


def _ts(minutes):
    return (T0 + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def _verdict(rid, minutes, pool=None, agent=None, verdict="NOPE", fetched=None):
    r = {"type": "verdict", "recorded_at_utc": _ts(minutes), "receipt_id": rid,
         "pool": {"address": pool or f"ADDR-{rid}", "name": f"{rid} / SOL"},
         "market": {"price_usd": 0.001, "reserve_usd": 10000.0, "pool_age_hours": 2.0},
         "derived": {}, "verdict": verdict,
         "event": {"probability": {"1": 0.1, "6": 0.15, "24": 0.2}},
         "fetched_at_utc": fetched or _ts(minutes), "from_cache": False}
    if agent:
        r["agent_id"] = agent
    return r


def _audit(rid, probability, outcome=True):
    return {"type": "audit", "recorded_at_utc": _ts(5000), "receipt_id": rid,
            "horizon_hours": 1, "probability": probability, "outcome": outcome,
            "status": "resolved", "brier": round((probability - outcome) ** 2, 4)}


class TestSnapshotWindow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Config(root=self.tmp)
        os.makedirs(os.path.dirname(self.config.ledger_path()), exist_ok=True)
        self.ledger = Ledger(self.config.ledger_path())

    def build(self):
        path = SiteBuilder(self.config, Ledger(self.config.ledger_path())).build()
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def fill_past_the_window(self):
        # Oldest first: a pinned-by-file receipt, the worst miss in the
        # ledger, and a one-pool three-agent demo group - then enough newer
        # filler that none of them is in the latest window on merit.
        self.ledger.append(_verdict("NOPE-000001", 0))
        self.ledger.append(_verdict("NOPE-000002", 1))
        self.ledger.append(_audit("NOPE-000002", 0.01))  # Brier 0.9801
        for i, (agent, verdict) in enumerate(
                (("miser", "NOPE"), ("doorman", "WATCH"), ("chaser", "PAPER"))):
            rid = f"NOPE-00000{3 + i}"
            self.ledger.append(_verdict(rid, 2, pool="DEMO", agent=agent,
                                        verdict=verdict, fetched=_ts(2)))
            self.ledger.append(_audit(rid, 0.5))
        filler = SNAPSHOT_LATEST_RECEIPTS + 20
        for i in range(filler):
            self.ledger.append(_verdict(f"NOPE-{100 + i:06d}", 10 + i))
        with open(os.path.join(self.tmp, "snapshot-pins.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"receipt_ids": ["NOPE-000001", "NOPE-999999"]}, fh)
        return 5 + filler

    def test_window_keeps_latest_plus_every_referenced_receipt(self):
        total = self.fill_past_the_window()
        data = self.build()
        ids = [r["receipt_id"] for r in data["receipts"]]
        self.assertEqual(data["receipts_total"], total)
        self.assertEqual(data["receipts_included"], len(ids))
        self.assertEqual(data["receipts_latest_limit"], SNAPSHOT_LATEST_RECEIPTS)
        # latest window + pin + miss + 3 demo, nothing else, no duplicates
        self.assertEqual(len(ids), SNAPSHOT_LATEST_RECEIPTS + 5)
        self.assertEqual(len(set(ids)), len(ids))
        for rid in ("NOPE-000001", "NOPE-000002", "NOPE-000003",
                    "NOPE-000004", "NOPE-000005"):
            self.assertIn(rid, ids)
            self.assertIn(rid, data["receipts_pinned_ids"])
        self.assertNotIn("NOPE-999999", data["receipts_pinned_ids"])  # never invented
        self.assertNotIn("NOPE-000100", ids)  # old unreferenced filler dropped
        # every biggest-miss button, global and per agent, can open its receipt
        for m in data["biggest_misses"] + [m for a in data["agents"]
                                           for m in a["biggest_misses"]]:
            self.assertIn(m["receipt_id"], ids)
        # order stays newest first
        stamps = [r["recorded_at_utc"] for r in data["receipts"]]
        self.assertEqual(stamps, sorted(stamps, reverse=True))

    def test_aggregates_are_the_full_ledger_not_the_window(self):
        total = self.fill_past_the_window()
        data = self.build()
        s = data["summary"]
        self.assertEqual(s["receipts"], total)
        self.assertEqual(s["by_verdict"]["NOPE"], total - 2)  # 1 WATCH, 1 PAPER
        self.assertEqual(s["pools_seen"], total - 2)  # demo trio share a pool
        self.assertEqual(s["audits_resolved"], 4)  # all of them old, all counted
        self.assertEqual(s["brier"]["1"]["n"], 4)
        self.assertEqual(s["brier"]["all"]["n"], 4)
        self.assertEqual(sum(c["n"] for c in s["calibration"]), 4)
        self.assertEqual(s["audits_pending"], total * 3 - 4)
        self.assertEqual(data["biggest_misses"][0]["receipt_id"], "NOPE-000002")
        self.assertEqual(sum(a["receipts"] for a in data["agents"]), total)
        chaser = next(a for a in data["agents"] if a["agent_id"] == "chaser")
        self.assertEqual(chaser["paper"]["open_positions"], 1)

    def test_window_discloses_itself_and_sample_caveats(self):
        total = self.fill_past_the_window()
        data = self.build()
        self.assertIn("data/receipts.jsonl", data["receipts_note"])
        self.assertIn(f"of {total}", data["receipts_note"])
        self.assertIn("full ledger", data["receipts_note"])
        limitations = " ".join(data["methodology"]["limitations"])
        self.assertIn("double cap", limitations)
        self.assertIn("40 pools sampled that minute instead of 20", limitations)
        self.assertIn("nothing was backdated", limitations)

    def test_small_ledger_is_whole_and_says_so(self):
        self.ledger.append(_verdict("NOPE-000001", 0))
        data = self.build()
        self.assertEqual(data["receipts_total"], 1)
        self.assertEqual(data["receipts_included"], 1)
        self.assertEqual(len(data["receipts"]), 1)

    def test_malformed_pins_file_never_kills_the_build(self):
        self.ledger.append(_verdict("NOPE-000001", 0))
        with open(os.path.join(self.tmp, "snapshot-pins.json"), "w",
                  encoding="utf-8") as fh:
            fh.write("{not json")
        self.assertEqual(self.build()["receipts_included"], 1)


if __name__ == "__main__":
    unittest.main()
