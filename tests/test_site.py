"""Site builder + CLI smoke tests.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixtures import NOW, calm_pool, doomed_pool, make_pool, pools_payload
from nope.cli import main
from nope.config import Config
from nope.ledger import Ledger


def build_ledger(tmp):
    """Create a ledger with one verdict + one resolved audit + one unresolvable audit."""
    ledger_path = os.path.join(tmp, "data", "receipts.jsonl")
    os.makedirs(os.path.dirname(ledger_path), exist_ok=True)
    ledger = Ledger(ledger_path)

    # verdict record
    verdict = {
        "type": "verdict",
        "recorded_at_utc": NOW.isoformat().replace("+00:00", "Z"),
        "receipt_id": "NOPE-000001",
        "pool": {"address": "ADDR1", "name": "TEST / SOL"},
        "market": {"price_usd": 0.001, "reserve_usd": 10000.0},
        "verdict": "NOPE",
        "event": {"probability": {"1": 0.1, "6": 0.15, "24": 0.2}},
        "fetched_at_utc": NOW.isoformat().replace("+00:00", "Z"),
        "from_cache": False,
    }
    ledger.append(verdict)

    # resolved audit: outcome True, brier = (0.1 - 1)^2 = 0.81
    audit1 = {
        "type": "audit",
        "recorded_at_utc": NOW.isoformat().replace("+00:00", "Z"),
        "receipt_id": "NOPE-000001",
        "pool_address": "ADDR1",
        "horizon_hours": 1,
        "probability": 0.1,
        "outcome": True,
        "status": "resolved",
        "brier": 0.81,
    }
    ledger.append(audit1)

    # unresolvable audit
    audit2 = {
        "type": "audit",
        "recorded_at_utc": NOW.isoformat().replace("+00:00", "Z"),
        "receipt_id": "NOPE-000001",
        "pool_address": "ADDR1",
        "horizon_hours": 6,
        "probability": 0.15,
        "outcome": None,
        "status": "unresolvable",
        "reason": "no OHLCV bars in window",
        "brier": None,
    }
    ledger.append(audit2)

    return ledger


class TestSiteBuilderShape(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Config(root=self.tmp)

    def test_empty_ledger_shape(self):
        ledger = Ledger(self.config.ledger_path())
        from nope.site import SiteBuilder
        sb = SiteBuilder(self.config, ledger)
        path = sb.build()
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)

        self.assertEqual(data["summary"]["receipts"], 0)
        self.assertIsNone(data["summary"]["brier"]["1"]["score"])
        self.assertIsNone(data["summary"]["brier"]["1"]["score"])
        self.assertIsNone(data["summary"]["base_rate"]["1"]["rate"])
        # 10 calibration buckets, all n=0
        self.assertEqual(len(data["summary"]["calibration"]), 10)
        self.assertEqual(data["summary"]["calibration"][0]["n"], 0)
        self.assertIsNone(data["summary"]["calibration"][0]["mean_probability"])
        # next_audit_due_at_utc is None when no receipts
        self.assertIsNone(data["summary"]["next_audit_due_at_utc"])

    def test_schema_top_level_keys(self):
        ledger = Ledger(self.config.ledger_path())
        build_ledger(self.tmp)
        from nope.site import SiteBuilder
        sb = SiteBuilder(self.config, Ledger(self.config.ledger_path()))
        path = sb.build()
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        expected = {
            "generated_at_utc", "data_as_of_utc", "attribution", "model",
            "event_definition", "summary", "receipts", "biggest_misses", "methodology"
        }
        self.assertTrue(expected.issubset(data.keys()))

    def test_brier_score_computed(self):
        build_ledger(self.tmp)
        ledger = Ledger(self.config.ledger_path())
        from nope.site import SiteBuilder
        sb = SiteBuilder(self.config, ledger)
        path = sb.build()
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        # one resolved audit with brier 0.81 at 1h
        self.assertEqual(data["summary"]["brier"]["1"]["n"], 1)
        self.assertAlmostEqual(data["summary"]["brier"]["1"]["score"], 0.81, places=4)
        self.assertEqual(data["summary"]["brier"]["6"]["n"], 0)
        self.assertIsNone(data["summary"]["brier"]["6"]["score"])


class TestCLISmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_cli_help(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["--help"])
        self.assertEqual(ctx.exception.code, 0)

    def test_cli_status_empty(self):
        code = main(["--root", self.tmp, "status"])
        self.assertEqual(code, 0)

    def test_cli_verify_empty(self):
        code = main(["--root", self.tmp, "verify"])
        self.assertEqual(code, 0)

    def test_cli_build_site_empty(self):
        code = main(["--root", self.tmp, "build-site"])
        self.assertEqual(code, 0)

    def test_cli_no_command_exits_2(self):
        code = main(["--root", self.tmp])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
