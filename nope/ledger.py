"""Append-only, hash-chained JSONL ledger.

data/receipts.jsonl, one JSON object per line. Every record carries:

- seq, starting at 1 and increasing by one per line;
- type in {verdict, audit, cycle, fetch_failure};
- recorded_at_utc, ISO-8601 UTC with Z;
- prev_hash (the first record is 64 zeros);
- hash = sha256 hex of  prev_hash + "\n" + canonical_json(record minus hash)
  where canonical is json.dumps(sort_keys=True, separators=(",", ":"),
  ensure_ascii=False) encoded UTF-8.

Append-only: the ledger never edits, skips, or truncates. A corrupt line —
any line, not just the last — stops the program with a clear error naming
the line. Verification re-walks the whole chain independently: seq
continuity, prev_hash linkage, and recomputed hashes.

fsync happens on every append: each record is durable before the function
returns, so a crash can never leave a half-record that looks valid.
"""

import fcntl
import hashlib
import json
import os
from typing import Any, Dict, List, Optional


class LedgerCorruptError(ValueError):
    """A ledger line failed to parse. The ledger is never silently repaired."""

    def __init__(self, line_no: int, reason: str):
        self.line_no = line_no
        self.reason = reason
        super().__init__(f"corrupt ledger line {line_no}: {reason}")


class Ledger:
    def __init__(self, path: str):
        self.path = path
        self._seq = 0
        self._head_hash = "0" * 64
        self._load()

    # -- loading / invariants ------------------------------------------

    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                record = self._parse_line(line_no, line)
                if record.get("seq") != self._seq + 1:
                    raise LedgerCorruptError(
                        line_no,
                        f"seq must be {self._seq + 1}, found {record.get('seq')!r}",
                    )
                self._seq = record["seq"]
                self._head_hash = record["hash"]

    @staticmethod
    def _parse_line(line_no: int, line: str) -> Dict[str, Any]:
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LedgerCorruptError(line_no, f"unparseable JSON ({exc.msg})") from exc
        if not isinstance(record, dict):
            raise LedgerCorruptError(line_no, "line is not a JSON object")
        for field in ("seq", "prev_hash", "hash", "type"):
            if field not in record:
                raise LedgerCorruptError(line_no, f"missing field {field!r}")
        return record

    # -- hashing ---------------------------------------------------------

    @staticmethod
    def _canonical(record: Dict[str, Any]) -> bytes:
        record_without_hash = {k: v for k, v in record.items() if k != "hash"}
        return json.dumps(
            record_without_hash,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

    @staticmethod
    def compute_hash(prev_hash: str, record: Dict[str, Any]) -> str:
        return hashlib.sha256(prev_hash.encode("utf-8") + b"\n" + Ledger._canonical(record)).hexdigest()

    # -- append ----------------------------------------------------------

    def next_seq(self) -> int:
        """The seq the next appended record will have.

        The engine needs this BEFORE hashing, because receipt_id
        ("NOPE-%06d" of the verdict's seq) is inside the hashed record.
        Single process, single Ledger instance: race-free by construction.
        """
        return self._seq + 1

    def next_receipt_id(self) -> str:
        return f"NOPE-{self._seq + 1:06d}"

    def _resync_locked(self) -> None:
        """Re-read the whole ledger under the append lock.

        A fixed 64 KiB tail can start mid-line or miss the final record
        (e.g. one very long line), which leaves _seq/_head_hash at 0 or
        stale and lets the next append reuse seq/receipt_id. The append
        lock makes a full read consistent; correctness beats the tail
        optimization for a ledger this size.
        """
        self._seq = 0
        self._head_hash = "0" * 64
        if not os.path.exists(self.path):
            return
        self._load()

    def _append_locked(self, record: Dict[str, Any], assign_receipt_id: bool = False) -> Dict[str, Any]:
        full = dict(record)
        full["seq"] = self._seq + 1
        if assign_receipt_id:
            full["receipt_id"] = f"NOPE-{full['seq']:06d}"
        full["prev_hash"] = self._head_hash
        full["hash"] = self.compute_hash(self._head_hash, full)
        self._seq = full["seq"]
        self._head_hash = full["hash"]
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(full, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return full

    def append(self, record: Dict[str, Any]) -> Dict[str, Any]:
        # Serialized appends: an exclusive flock on <ledger>.lock makes two processes append one
        # after another from the true head, so the hash chain cannot fork. The lock is advisory
        # and the OS releases it when a process dies, so a dead run cannot leave a stale lock
        # behind; the second process waits, then appends — never forks, never refuses valid work.
        lock_path = self.path + ".lock"
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(lock_path, "a", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                self._resync_locked()
                return self._append_locked(record)
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    def append_verdict(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Append a verdict and assign receipt_id/seq under the same lock.

        Callers must not precompute receipt_id: two concurrent cycles would
        otherwise read the same seq and write duplicate receipt_ids even
        though the chain itself appends cleanly.
        """
        lock_path = self.path + ".lock"
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(lock_path, "a", encoding="utf-8") as lock_fh:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
            try:
                self._resync_locked()
                return self._append_locked(record, assign_receipt_id=True)
            finally:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)

    # -- verification ------------------------------------------------------

    def verify(self) -> Dict[str, Any]:
        """Independently re-walk the chain. Never mutates the ledger."""
        result: Dict[str, Any] = {"ok": True, "records": 0, "head_hash": "0" * 64}
        if not os.path.exists(self.path):
            return result

        prev_hash = "0" * 64
        with open(self.path, "r", encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = self._parse_line(line_no, line)
                except LedgerCorruptError as exc:
                    result.update(
                        ok=False,
                        records=line_no - 1,
                        first_bad_seq=line_no,
                        reason=f"corrupt line {line_no}: {exc.reason}",
                    )
                    return result

                if record["seq"] != line_no:
                    result.update(
                        ok=False,
                        records=line_no - 1,
                        first_bad_seq=line_no,
                        reason=f"seq mismatch at line {line_no}: expected {line_no}, found {record['seq']}",
                    )
                    return result
                if record["prev_hash"] != prev_hash:
                    result.update(
                        ok=False,
                        records=line_no - 1,
                        first_bad_seq=line_no,
                        reason=f"prev_hash mismatch at line {line_no}",
                    )
                    return result
                if self.compute_hash(record["prev_hash"], record) != record["hash"]:
                    result.update(
                        ok=False,
                        records=line_no - 1,
                        first_bad_seq=line_no,
                        reason=f"hash mismatch at line {line_no}",
                    )
                    return result
                prev_hash = record["hash"]
                result["records"] = line_no

        result["head_hash"] = prev_hash
        return result

    # -- reads -------------------------------------------------------------

    def iter_records(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.path):
            return []
        records: List[Dict[str, Any]] = []
        with open(self.path, "r", encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                records.append(self._parse_line(line_no, line))
        return records

    def get_records_by_type(self, record_type: str) -> List[Dict[str, Any]]:
        return [r for r in self.iter_records() if r.get("type") == record_type]

    def find_verdicts_by_pool(self, pool_address: str) -> List[Dict[str, Any]]:
        return [
            r
            for r in self.get_records_by_type("verdict")
            if r.get("pool", {}).get("address") == pool_address
        ]

    def find_audits_by_receipt(self, receipt_id: str) -> List[Dict[str, Any]]:
        return [
            r for r in self.get_records_by_type("audit") if r.get("receipt_id") == receipt_id
        ]

    def get_head_hash(self) -> str:
        return self._head_hash

    def get_last_recorded_at(self) -> Optional[str]:
        records = self.iter_records()
        if not records:
            return None
        return records[-1].get("recorded_at_utc")
