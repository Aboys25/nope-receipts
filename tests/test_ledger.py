"""Ledger tests: append/verify roundtrip, receipt_id from seq, prev_hash linkage,
tamper detection, corrupt line clear error, empty ledger ok.
"""

import json
import os
import tempfile
import threading
import unittest
import multiprocessing as mp

from nope.ledger import Ledger, LedgerCorruptError


class TestLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "receipts.jsonl")
        self.ledger = Ledger(self.path)

    def test_empty_ledger_ok(self):
        res = self.ledger.verify()
        self.assertTrue(res["ok"])
        self.assertEqual(res["records"], 0)
        self.assertEqual(res["head_hash"], "0" * 64)

    def test_append_and_verify_roundtrip(self):
        self.ledger.append({"type": "cycle", "recorded_at_utc": "2026-12-11T12:00:00Z"})
        self.ledger.append({"type": "verdict", "recorded_at_utc": "2026-12-11T12:00:01Z"})
        res = self.ledger.verify()
        self.assertTrue(res["ok"])
        self.assertEqual(res["records"], 2)

    def test_concurrent_append_verdict_unique_receipt_ids(self):
        # Two cycles appending at once must not share a seq/receipt_id even
        # though the hash chain appends cleanly.
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "receipts.jsonl")
            l1, l2 = Ledger(path), Ledger(path)
            barrier = threading.Barrier(2)

            def worker(ledger):
                barrier.wait()
                for i in range(25):
                    ledger.append_verdict({"type": "verdict", "payload": i})

            threads = [threading.Thread(target=worker, args=(l,)) for l in (l1, l2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            records = Ledger(path).get_records_by_type("verdict")
            self.assertEqual(len(records), 50)
            self.assertEqual(len({r["receipt_id"] for r in records}), 50)
            self.assertEqual([r["seq"] for r in records], list(range(1, 51)))
            self.assertTrue(Ledger(path).verify()["ok"])

    def test_resync_large_single_line_keeps_head(self):
        # A 64 KiB tail cannot hold one >64 KiB line; reading it would miss
        # the head and reset seq. Full resync must keep the true head.
        self.ledger.append({"type": "verdict", "padding": "x" * 70000})
        stale = Ledger(self.path)
        stale._seq = 0
        stale._head_hash = "0" * 64
        stale._resync_locked()
        self.assertEqual(stale._seq, 1)
        self.assertEqual(stale.get_head_hash(), self.ledger.get_head_hash())

    def test_next_seq_and_receipt_id(self):
        self.assertEqual(self.ledger.next_seq(), 1)
        self.assertEqual(self.ledger.next_receipt_id(), "NOPE-000001")
        self.ledger.append({"type": "verdict", "recorded_at_utc": "2026-12-11T12:00:00Z"})
        self.assertEqual(self.ledger.next_seq(), 2)
        self.assertEqual(self.ledger.next_receipt_id(), "NOPE-000002")

    def test_prev_hash_linkage(self):
        r1 = self.ledger.append({"type": "cycle", "recorded_at_utc": "2026-12-11T12:00:00Z"})
        r2 = self.ledger.append({"type": "verdict", "recorded_at_utc": "2026-12-11T12:00:01Z"})
        self.assertEqual(r1["prev_hash"], "0" * 64)
        self.assertEqual(r2["prev_hash"], r1["hash"])

    def test_tamper_detection(self):
        self.ledger.append({"type": "cycle", "recorded_at_utc": "2026-12-11T12:00:00Z", "val": 1})
        self.ledger.append({"type": "verdict", "recorded_at_utc": "2026-12-11T12:00:01Z", "val": 2})

        with open(self.path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
        rec = json.loads(lines[0])
        rec["val"] = 999
        lines[0] = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)

        res = self.ledger.verify()
        self.assertFalse(res["ok"])
        self.assertEqual(res["first_bad_seq"], 1)

    def test_corrupt_line_raises_on_load(self):
        self.ledger.append({"type": "cycle", "recorded_at_utc": "2026-12-11T12:00:00Z"})
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write("{bad json}\n")
        with self.assertRaises(LedgerCorruptError) as ctx:
            Ledger(self.path)
        self.assertEqual(ctx.exception.line_no, 2)

    def test_two_processes_append_one_chain(self):
        # The hash chain must not fork when two processes append to the same ledger.
        # Both wait on the lock and then append from the true head (pacing T4).
        path = self.path

        def worker(n):
            from nope.ledger import Ledger
            led = Ledger(path)
            for i in range(n):
                led.append({"type": "verdict",
                            "recorded_at_utc": "2026-12-11T12:00:00Z",
                            "worker": os.getpid()})

        ctx = mp.get_context("fork")
        p1 = ctx.Process(target=worker, args=(25,))
        p2 = ctx.Process(target=worker, args=(25,))
        p1.start()
        p2.start()
        p1.join()
        p2.join()
        self.assertEqual(p1.exitcode, 0)
        self.assertEqual(p2.exitcode, 0)
        res = self.ledger.verify()
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["records"], 50)
        seqs = [json.loads(line)["seq"]
                for line in open(path, encoding="utf-8") if line.strip()]
        self.assertEqual(seqs, list(range(1, 51)))


if __name__ == "__main__":
    unittest.main()
