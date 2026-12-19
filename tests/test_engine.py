"""Engine tests: cycle, dedupe, audit, plan-restricted fallback, 429 no-retry.
Fully offline: fake transport, injected clock, temp ledger.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixtures import NOW, calm_pool, doomed_pool, make_pool, pools_payload, watch_pool
from nope.adapter import Adapter, FetchError, PlanRestricted, RateLimited
from nope.config import Config
from nope.engine import Engine
from nope.ledger import Ledger


class FakeTransport:
    """Records calls; replays (status, body) responses; 200 empty list default."""

    def __init__(self, responses=None):
        self.calls = []
        self.responses = list(responses or [])

    def __call__(self, url, headers):
        self.calls.append({"url": url, "headers": dict(headers)})
        if self.responses:
            return self.responses.pop(0)
        return (200, json.dumps({"data": []}).encode())


class FakeClock:
    def __init__(self, start=0.0):
        self.now = start
        self.slept = []

    def as_clock(self):
        def _clock():
            return self.now
        return _clock

    def sleeper(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def build(tmp, config, transport, clock, key="data/receipts.jsonl", engine_clock=None):
    ledger = Ledger(os.path.join(tmp, key))
    os.makedirs(os.path.dirname(ledger.path), exist_ok=True)
    adapter = Adapter(config, transport=transport, clock=clock.as_clock(), sleeper=clock.sleeper)
    return Engine(config, adapter, ledger, clock=engine_clock), ledger, adapter, transport, clock


class TestCycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Config(root=self.tmp)

    def _engine(self, transport=None, ledger_rel="data/receipts.jsonl"):
        transport = transport or FakeTransport()
        clock = FakeClock()
        engine, ledger, adapter, transport, clock = build(self.tmp, self.config, transport, clock, ledger_rel)
        return engine, ledger, adapter, transport, clock

    def test_cycle_writes_receipts(self):
        payload = pools_payload(make_pool(address="P1", reserve="10000"),
                                make_pool(address="P2", reserve="10000"))
        transport = FakeTransport()
        transport.responses = [
            (200, json.dumps(payload).encode()),  # trending
            (200, json.dumps({"data": []}).encode()),  # new
        ]
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertEqual(result["receipts_written"], 6)  # 2 pools x 3 agents
        verdicts = ledger.get_records_by_type("verdict")
        self.assertEqual(verdicts[0]["receipt_id"], "NOPE-000001")
        self.assertEqual(verdicts[1]["receipt_id"], "NOPE-000002")
        # exactly one cycle record, and it is a Scout cycle
        cycles = ledger.get_records_by_type("cycle")
        self.assertEqual(len(cycles), 1)
        self.assertEqual(cycles[0]["receipts_written"], 6)

    def test_dedupe_within_cycle(self):
        pool = make_pool(address="DUP_POOL", reserve="10000")
        payload = pools_payload(pool, pool)
        transport = FakeTransport()
        transport.responses = [
            (200, json.dumps(payload).encode()),
            (200, json.dumps({"data": []}).encode()),
        ]
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertEqual(result["receipts_written"], 3)  # 1 pool x 3 agents
        self.assertEqual(len(ledger.get_records_by_type("verdict")), 3)

        # second cycle, 7h later, same pool: the verdict's fetched_at is
        # 2026-12-11T12:00Z -> (19:00 - 12:00) >= 6h -> allowed again
        t2 = FakeTransport()
        t2.responses = [(200, json.dumps(payload).encode()), (200, json.dumps({"data": []}).encode())]
        engine2, ledger2, _, _, _ = self._engine(t2, "data/receipts.jsonl")
        result = engine2.run_cycle(now=NOW + timedelta(hours=7), now_iso="2026-12-11T19:00:00Z")
        self.assertEqual(result["receipts_written"], 3)  # 1 pool x 3 agents
        self.assertEqual(len(ledger2.get_records_by_type("verdict")), 6)


class TestAudit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Config(root=self.tmp)

    def _run_cycle_once(self, payload, now, now_iso, ledger_rel="data/receipts.jsonl"):
        t = FakeTransport()
        t.responses = [(200, json.dumps(payload).encode()), (200, json.dumps({"data": []}).encode())]
        engine, ledger, adapter, transport, clock = build(self.tmp, self.config, t, FakeClock(), ledger_rel)
        engine.run_cycle(now=now, now_iso=now_iso)
        return ledger

    def test_audit_price_halved(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_1", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        bars = [[int(NOW.timestamp()) + i * 60, 0.001, 0.001, 0.0005, 0.0005, 100.0] for i in range(60)]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, ledger2, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        result = engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        self.assertEqual(result["resolved"], 3)  # 3 agents, shared cache
        audit = [a for a in ledger.get_records_by_type("audit") if a["horizon_hours"] == 1]
        self.assertEqual(audit[0]["outcome"], True)
        p1 = 1 - (1 - 0.04 - 0.008 * 41) ** 0.35 if False else None  # risk computed by engine; brier checked separately
        self.assertIsNotNone(audit[0]["brier"])
        self.assertIn(audit[0]["brier"], (round((audit[0]["probability"] - 1) ** 2, 4),))

    def test_audit_neither_halved(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_2", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        bars = [[int(NOW.timestamp()) + i * 60, 0.001, 0.001, 0.0009, 0.0009, 100.0] for i in range(60)]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, _, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        result = engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        self.assertEqual(result["resolved"], 3)  # 3 agents, shared cache
        audit = [a for a in ledger.get_records_by_type("audit") if a["horizon_hours"] == 1]
        self.assertEqual(audit[0]["outcome"], False)

    def test_audit_reserve_halved(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_3", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        bars = [[int(NOW.timestamp()) + i * 60, 0.001, 0.001, 0.001, 0.001, 100.0] for i in range(60)]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "4000"}}}).encode()),  # halved
        ]
        engine, _, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        result = engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        audit = [a for a in ledger.get_records_by_type("audit") if a["horizon_hours"] == 1]
        self.assertEqual(audit[0]["outcome"], True)
        self.assertGreaterEqual(audit[0]["evidence"]["reserve_drop_pct"], 60.0)

    def test_audit_no_bars_unresolvable(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_4", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": []}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, _, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        result = engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        self.assertEqual(result["unresolvable"], 3)
        audit = [a for a in ledger.get_records_by_type("audit") if a["horizon_hours"] == 1]
        self.assertEqual(audit[0]["outcome"], None)
        self.assertEqual(audit[0]["status"], "unresolvable")
        self.assertIsNotNone(audit[0]["reason"])
        self.assertIsNone(audit[0]["brier"])

    def test_audit_pool_404_unresolvable(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_5", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": []}}}).encode()),
            (404, b"pool not found"),  # pool detail gone
        ]
        engine, _, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        result = engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        self.assertEqual(result["unresolvable"], 3)
        audit = [a for a in ledger.get_records_by_type("audit") if a["horizon_hours"] == 1]
        self.assertEqual(audit[0]["outcome"], None)
        self.assertIn("404", audit[0]["reason"])
        # a: the terminal 404 path carries the field too, with no reserve read.
        self.assertIn("audit_lag_minutes", audit[0])
        self.assertEqual(audit[0]["audit_lag_minutes"], 0.0)
        self.assertIsNone(audit[0]["evidence"]["reserve_read_at_utc"])
        self.assertEqual(audit[0]["evidence"]["reserve_read_basis"], "pool_detail_404")

    def test_audit_lag_from_reserve_read_not_batch_start(self):
        # b: lag starts when the reserve was read, not when the batch started.
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_7", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        bars = [[int(NOW.timestamp()) + i * 60, 0.001, 0.001, 0.001, 0.001, 100.0] for i in range(60)]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, ledger2, _, _, _ = build(
            self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl",
            engine_clock=lambda: t1 + timedelta(minutes=10),
        )
        engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        audit = [a for a in ledger2.get_records_by_type("audit") if a["horizon_hours"] == 1]
        self.assertEqual(audit[0]["audit_lag_minutes"], 10.0)
        self.assertEqual(audit[0]["recorded_at_utc"], "2026-12-11T13:00:00Z")
        self.assertEqual(audit[0]["evidence"]["reserve_read_at_utc"], "2026-12-11T13:10:00Z")

    def test_audit_partial_first_bar_ignored(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_6", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        fetched_ts = int(NOW.timestamp())
        # a bar starting BEFORE the receipt with a fake halving low: must be ignored
        bars = [
            [fetched_ts - 300, 0.001, 0.001, 0.0001, 0.0001, 100.0],  # partial, pre-receipt dip
            [fetched_ts, 0.001, 0.001, 0.001, 0.001, 100.0],
        ]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, _, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        result = engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        audit = [a for a in ledger.get_records_by_type("audit") if a["horizon_hours"] == 1]
        self.assertEqual(audit[0]["outcome"], False)  # the pre-receipt dip was not counted

    def test_receipt_horizon_never_audited_twice(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_7", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        bars = [[int(NOW.timestamp()) + i * 60, 0.001, 0.001, 0.001, 0.001, 100.0] for i in range(60)]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, _, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")

        t2 = FakeTransport()
        t2.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine2, ledger3, _, _, _ = build(self.tmp, self.config, t2, FakeClock(), "data/receipts.jsonl")
        result = engine2.run_audit(now=t1 + timedelta(seconds=1), now_iso="2026-12-11T13:00:01Z")
        self.assertEqual(result["due"], 0)  # 1h horizon already audited
        audits = ledger3.get_records_by_type("audit")
        self.assertEqual(len(audits), 3)  # one per agent

    def test_before_timestamp_correctness(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_8", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        t1 = NOW + timedelta(hours=1)
        bars = [[int(NOW.timestamp()) + i * 60, 0.001, 0.001, 0.001, 0.001, 100.0] for i in range(60)]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, _, adapter, transport, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        # 1h horizon: aggregate=1, before_timestamp = unix(due) + 60
        expected_before = int(t1.timestamp()) + 60
        ohlcv_calls = [c for c in transport.calls if "ohlcv" in c["url"]]
        self.assertEqual(len(ohlcv_calls), 1)
        self.assertIn(f"before_timestamp={expected_before}", ohlcv_calls[0]["url"])

    def test_audit_does_not_write_fake_cycle_record(self):
        ledger = self._run_cycle_once(
            pools_payload(make_pool(address="AUDIT_9", price="0.001", reserve="10000")),
            NOW, "2026-12-11T12:00:00Z",
        )
        cycles_before = len(ledger.get_records_by_type("cycle"))
        self.assertEqual(cycles_before, 1)

        t1 = NOW + timedelta(hours=1)
        bars = [[int(NOW.timestamp()) + i * 60, 0.001, 0.001, 0.001, 0.001, 100.0] for i in range(60)]
        t = FakeTransport()
        t.responses = [
            (200, json.dumps({"data": {"attributes": {"ohlcv_list": bars}}}).encode()),
            (200, json.dumps({"data": {"attributes": {"reserve_in_usd": "10000"}}}).encode()),
        ]
        engine, ledger2, _, _, _ = build(self.tmp, self.config, t, FakeClock(), "data/receipts.jsonl")
        engine.run_audit(now=t1, now_iso="2026-12-11T13:00:00Z")
        # still exactly one cycle record: the Scout cycle from run_cycle
        self.assertEqual(len(ledger2.get_records_by_type("cycle")), 1)


class TestPlanRestrictedFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Config(root=self.tmp, api_key="test-key-not-real", api_type="pro")

    def _engine(self, transport):
        clock = FakeClock()
        engine, ledger, adapter, transport, clock = build(self.tmp, self.config, transport, clock)
        return engine, ledger, adapter, transport, clock

    def test_megafilter_403_falls_back_to_trending(self):
        payload = pools_payload(make_pool(address="T1", reserve="10000"))
        transport = FakeTransport()
        transport.responses = [
            (403, b"plan restricted"),  # megafilter
            (200, json.dumps(payload).encode()),  # trending
            (200, json.dumps({"data": []}).encode()),  # new
        ]
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertEqual(result["receipts_written"], 3)  # 1 pool x 3 agents
        self.assertIn("trending", result["lists_fetched"])
        self.assertNotIn("megafilter", result["lists_fetched"])
        failures = ledger.get_records_by_type("fetch_failure")
        self.assertTrue(any("megafilter" in f["endpoint"] for f in failures))
        # and the trending receipt is a verdict, so the ledger is honest
        self.assertEqual(len(ledger.get_records_by_type("verdict")), 3)

    def test_megafilter_401_records_401_and_falls_back(self):
        # 401 on megafilter is PlanRestricted; the fetch_failure must carry
        # the real status (401), not a hardcoded 403.
        payload = pools_payload(make_pool(address="T401", reserve="10000"))
        transport = FakeTransport()
        transport.responses = [
            (401, b"unauthorized"),                  # megafilter
            (200, json.dumps(payload).encode()),      # trending
            (200, json.dumps({"data": []}).encode()),  # new
        ]
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertFalse(result["stopped"])
        self.assertEqual(result["receipts_written"], 3)
        failures = ledger.get_records_by_type("fetch_failure")
        self.assertTrue(any(f["status"] == 401
                            and f["endpoint"] == "/pools/megafilter"
                            for f in failures))
        self.assertEqual(len(failures), 1)

    def test_megafilter_429_stops_cycle(self):
        transport = FakeTransport()
        transport.responses = [(429, b"rate limited")]  # megafilter 429
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertTrue(result["stopped"])
        self.assertEqual(result["receipts_written"], 0)
        self.assertTrue(ledger.get_records_by_type("fetch_failure"))

    def test_megafilter_10005_falls_back(self):
        payload = pools_payload(make_pool(address="T2", reserve="10000"))
        body = json.dumps({"data": None, "status": {"error_code": 10005, "error_message": "plan"}}).encode()
        transport = FakeTransport()
        transport.responses = [
            (200, body),  # megafilter plan-restricted in body
            (200, json.dumps(payload).encode()),  # trending
            (200, json.dumps({"data": []}).encode()),  # new
        ]
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertEqual(result["receipts_written"], 3)  # 1 pool x 3 agents
        self.assertNotIn("megafilter", result["lists_fetched"])

    def test_megafilter_slice_403_records_fetch_failure_and_continues(self):
        payload = pools_payload(make_pool(address="T5", reserve="10000"))
        transport = FakeTransport()
        transport.responses = [
            (200, json.dumps(payload).encode()),        # megafilter
            (403, b"plan restricted"),                  # megafilter_24_72h
            (200, json.dumps(payload).encode()),        # trending
            (200, json.dumps({"data": []}).encode()),   # new
        ]
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertFalse(result["stopped"])
        self.assertEqual(result["receipts_written"], 3)
        failures = ledger.get_records_by_type("fetch_failure")
        self.assertTrue(any("megafilter_24_72h" in f["context"] for f in failures))
        self.assertEqual(len(failures), 1)  # the main megafilter succeeded: no duplicate record
        self.assertNotIn("megafilter_24_72h", result["lists_fetched"])


class Test429NoRetry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Config(root=self.tmp)

    def _engine(self, transport):
        clock = FakeClock()
        engine, ledger, adapter, transport, clock = build(self.tmp, self.config, transport, clock)
        return engine, ledger, adapter, transport, clock

    def test_keyless_429_on_trending_no_retry(self):
        transport = FakeTransport()
        transport.responses = [(429, b"rate limited")]
        engine, ledger, _, transport, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertTrue(result["stopped"])
        self.assertEqual(len(transport.calls), 1)  # exactly one call: no retry
        failures = ledger.get_records_by_type("fetch_failure")
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["status"], 429)
        # the cycle record is honest about the stop
        cycles = ledger.get_records_by_type("cycle")
        self.assertEqual(len(cycles), 1)
        self.assertTrue(cycles[0]["stopped"])

    def test_429_on_new_pools_stops_after_trending(self):
        payload = pools_payload(make_pool(address="T3", reserve="10000"))
        transport = FakeTransport()
        transport.responses = [
            (200, json.dumps(payload).encode()),  # trending ok
            (429, b"rate limited"),  # new: stop
        ]
        engine, ledger, _, _, _ = self._engine(transport)
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertTrue(result["stopped"])
        # trending was kept in hand and its pool was still scored
        self.assertEqual(result["receipts_written"], 3)  # 1 pool x 3 agents
        self.assertEqual(len(ledger.get_records_by_type("fetch_failure")), 1)



class TestScout429Handoff(unittest.TestCase):
    def test_cycle_429_reports_stopped_status(self):
        tmp = tempfile.mkdtemp()
        config = Config(root=tmp)
        transport = FakeTransport()
        transport.responses = [(429, b"rate limited")]
        engine, ledger, _, transport, _ = build(tmp, config, transport, FakeClock())
        result = engine.run_cycle(now=NOW, now_iso="2026-12-11T12:00:00Z")
        self.assertTrue(result["stopped"])
        self.assertEqual(result["stopped_status"], 429)
        cycles = ledger.get_records_by_type("cycle")
        self.assertEqual(cycles[0]["stopped_status"], 429)

    def test_cmd_run_skips_audit_after_scout_429(self):
        from nope.cli import CLI

        class FakeEngine:
            network_calls_made = 1
            cache_hits = 0
            audit_calls = 0

            def run_cycle(self):
                return {"stopped": True, "stopped_status": 429,
                        "receipts_written": 0}

            def run_audit(self):
                self.audit_calls += 1
                return {"resolved": 0, "unresolvable": 0, "stopped": False}

        class FakeLedger:
            def get_head_hash(self):
                return "0" * 64

        class FakeSite:
            def build(self):
                return "docs/data.json"

        engine = FakeEngine()
        cli = CLI(config=None, ledger=FakeLedger(), adapter=None,
                  engine=engine, site_builder=FakeSite())
        self.assertEqual(cli.cmd_run(None), 0)
        self.assertEqual(engine.audit_calls, 0)

    def test_cmd_run_still_audits_after_non_429_stop(self):
        from nope.cli import CLI

        class FakeEngine:
            network_calls_made = 1
            cache_hits = 0
            audit_calls = 0

            def run_cycle(self):
                return {"stopped": True, "stopped_status": 500,
                        "receipts_written": 0}

            def run_audit(self):
                self.audit_calls += 1
                return {"resolved": 0, "unresolvable": 0, "stopped": False}

        class FakeLedger:
            def get_head_hash(self):
                return "0" * 64

        class FakeSite:
            def build(self):
                return "docs/data.json"

        engine = FakeEngine()
        cli = CLI(config=None, ledger=FakeLedger(), adapter=None,
                  engine=engine, site_builder=FakeSite())
        self.assertEqual(cli.cmd_run(None), 0)
        self.assertEqual(engine.audit_calls, 1)


class TestAuditHorizonDedup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.config = Config(root=self.tmp)

    def _verdict(self, receipt_id, pool="DEDUP_1"):
        return {
            "type": "verdict",
            "receipt_id": receipt_id,
            "agent_id": "a1",
            "pool": {"address": pool},
            "market": {"price_usd": 0.001, "reserve_usd": 10000},
            "event": {"probability": {"1": 0.5, "6": 0.5, "24": 0.5}},
            "fetched_at_utc": "2026-12-11T12:00:00Z",
        }

    def _stub_engine(self, ledger):
        class StubAdapter:
            network_calls = 0
            cache_hits = 0

            def __init__(self):
                self.detail_calls = 0
                self.ohlcv_calls = 0

            def fetch_ohlcv(self, mode, network, address, aggregate, limit, before, now=None):
                self.ohlcv_calls += 1
                bars = [[int(NOW.timestamp()) + i * aggregate * 60,
                         0.001, 0.001, 0.0009, 0.0009, 100.0]
                        for i in range(60)]
                return {"data": {"attributes": {"ohlcv_list": bars}}}, "x", False

            def fetch_pool_detail(self, mode, network, address, now=None):
                self.detail_calls += 1
                return {"data": {"attributes": {
                    "reserve_in_usd": "10000",
                    "base_token_price_usd": "0.0009"}}}, "x", False

        adapter = StubAdapter()
        return Engine(self.config, adapter, ledger), adapter

    def test_duplicate_verdict_audited_once_per_horizon(self):
        ledger = Ledger(os.path.join(self.tmp, "data/receipts.jsonl"))
        os.makedirs(os.path.dirname(ledger.path), exist_ok=True)
        ledger.append(self._verdict("NOPE-000001"))
        ledger.append(self._verdict("NOPE-000001"))  # duplicated record
        engine, adapter = self._stub_engine(ledger)
        result = engine.run_audit(now=NOW + timedelta(hours=1),
                                  now_iso="2026-12-11T13:00:00Z")
        self.assertEqual(result["skipped_duplicate"], 1)
        audits = ledger.get_records_by_type("audit")
        self.assertEqual(len(audits), 1)
        self.assertEqual(adapter.detail_calls, 1)

    def test_overlapping_horizons_share_pool_detail_reading(self):
        ledger = Ledger(os.path.join(self.tmp, "data/receipts.jsonl"))
        os.makedirs(os.path.dirname(ledger.path), exist_ok=True)
        ledger.append(self._verdict("NOPE-000001"))
        ledger.append(self._verdict("NOPE-000002"))  # same pool, other agent
        engine, adapter = self._stub_engine(ledger)
        # 1h and 6h horizons both due: 4 obligations, one pool.
        result = engine.run_audit(now=NOW + timedelta(hours=6),
                                  now_iso="2026-12-11T18:00:00Z")
        self.assertEqual(result["resolved"], 4)
        self.assertEqual(adapter.detail_calls, 1)
        # Identical OHLCV requests (same pool+horizon) also memoize:
        # 1h key + 6h key = 2 calls for 4 audits.
        self.assertEqual(adapter.ohlcv_calls, 2)
        audits = ledger.get_records_by_type("audit")
        read_times = {a["evidence"]["reserve_read_at_utc"] for a in audits}
        self.assertEqual(len(read_times), 1)



if __name__ == "__main__":
    unittest.main()
