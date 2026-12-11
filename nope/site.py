"""docs/data.json generation: the site reads only this file.

The snapshot is built straight from the ledger, so it can never drift from
the receipts: same chain, same audits, same numbers. Rules:

- Brier and base rate are null at n=0. Never fake a 0.0 score; the UI says
  "n=0 — first audits due <time>" instead.
- The chain is re-verified at build time, not copied from somewhere else.
- Atomic write: a half-written data.json must never be what the site serves.
- An empty ledger still produces a valid, honest snapshot with zeros and
  nulls; the UI must never die.
- The receipt LIST is windowed (see SNAPSHOT_LATEST_RECEIPTS); every
  aggregate is still computed from the FULL ledger, and the window is
  disclosed in the snapshot itself. The ledger is the evidence and is
  never trimmed to make a web page lighter.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .adapter import parse_iso_utc, utc_now_iso
from .config import Config
from .heuristic import Heuristic
from .ledger import Ledger
from .agents import AGENTS, paper_wallet, parameters
from . import ATTRIBUTION, EVENT_DEFINITION, MODEL_KIND, MODEL_NAME, MODEL_VERSION


# Measured 2026-12-11 on the real ledger (indent=2 snapshot): a receipt is
# ~6.0 KB pending, ~7.0 KB with its 1h audit, ~9.2 KB with all three audits
# (each audit record ~1.1 KB). Paper positions are the other growing list:
# 123 positions / ~43 KB at 340 receipts, so ~1.3 MB at 10,000 receipts.
# 300 latest (fully audited, worst case ~2.8 MB) + at most 46 pinned
# demo/miss/reference receipts (~0.4 MB; 35 measured, most overlapping
# the window early on) + paper (~1.3-1.4 MB) + aggregates (~0.05 MB)
# keeps data.json around 4.5 MB at 10,000 receipts, instead of the
# roughly 80 MB an unwindowed list would reach. 300 is also five full cycles
# of receipts on the page, not a teaser.
SNAPSHOT_LATEST_RECEIPTS = 300
# Receipt ids other published material points at (README demo, video),
# one per line of JSON in this file at the repo root. Optional: a fresh
# clone with its own ledger simply has none, and ids that are not in the
# ledger are ignored rather than invented.
SNAPSHOT_PINS_FILE = "snapshot-pins.json"


def _fmt_usd(value: Optional[float]) -> str:
    return "n/a" if value is None else f"${value:,.0f}"


class SiteBuilder:
    def __init__(self, config: Config, ledger: Ledger):
        self.config = config
        self.ledger = ledger

    # -- aggregations ----------------------------------------------------

    def _brier_stats(self, audits: List[Dict[str, Any]]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for h in ("1", "6", "24", "all"):
            pool = audits if h == "all" else [a for a in audits if str(a.get("horizon_hours")) == h]
            values = [a["brier"] for a in pool if a.get("brier") is not None]
            out[h] = {
                "n": len(values),
                "score": round(sum(values) / len(values), 4) if values else None,
            }
        return out

    def _base_rate(self, audits: List[Dict[str, Any]]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for h in ("1", "6", "24", "all"):
            pool = audits if h == "all" else [a for a in audits if str(a.get("horizon_hours")) == h]
            resolved = [a for a in pool if a.get("outcome") is not None]
            hits = [a for a in resolved if a["outcome"]]
            out[h] = {
                "n": len(resolved),
                "rate": round(len(hits) / len(resolved), 4) if resolved else None,
            }
        return out

    def _calibration(self, audits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Ten pooled buckets over ALL resolved audits; empty buckets are honest."""
        resolved = [
            a for a in audits
            if a.get("outcome") is not None and a.get("probability") is not None
        ]
        buckets: List[Dict[str, Any]] = []
        for i in range(10):
            lo, hi = i / 10.0, (i + 1) / 10.0
            in_bucket = [a for a in resolved if lo <= a["probability"] < hi]
            n = len(in_bucket)
            buckets.append({
                "bucket": f"{int(lo * 100)}-{int(hi * 100)}%",
                "n": n,
                "mean_probability": round(sum(a["probability"] for a in in_bucket) / n, 4) if n else None,
                "observed_rate": round(sum(1 for a in in_bucket if a["outcome"]) / n, 4) if n else None,
            })
        return buckets

    def _biggest_misses(
        self,
        audits: List[Dict[str, Any]],
        verdicts: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Worst Brier first, at most eight. Our wrong NOPEs are in here;
        that is the whole pitch."""
        verdict_by_id = {v.get("receipt_id"): v for v in verdicts}
        ranked = sorted(
            (a for a in audits if a.get("brier") is not None),
            key=lambda a: a["brier"],
            reverse=True,
        )[:8]
        misses: List[Dict[str, Any]] = []
        for audit in ranked:
            verdict = verdict_by_id.get(audit.get("receipt_id")) or {}
            pool = verdict.get("pool", {})
            probability = audit.get("probability")
            outcome = audit.get("outcome")
            horizon = audit.get("horizon_hours")
            pct = f"{probability:.0%}" if probability is not None else "n/a"
            if outcome:
                one_liner = f"Said {pct} likely to halve in {horizon}h. It did. Receipt kept."
            else:
                one_liner = f"Said {pct} likely to halve in {horizon}h. It did not. Receipt kept."
            misses.append({
                "receipt_id": audit.get("receipt_id"),
                "pool_name": pool.get("name"),
                "pool_address": pool.get("address"),
                "verdict": verdict.get("verdict"),
                "horizon_hours": horizon,
                "probability": probability,
                "outcome": outcome,
                "brier": audit.get("brier"),
                "one_liner": one_liner,
            })
        return misses

    def _pending_audits(
        self, verdicts: List[Dict[str, Any]], audit_map: Dict[str, Dict[str, Any]], now_dt: datetime
    ) -> Dict[str, Any]:
        audits_pending = 0
        earliest_due: Optional[datetime] = None
        for verdict in verdicts:
            rid = verdict.get("receipt_id")
            fetched_at = verdict.get("fetched_at_utc")
            if not fetched_at:
                continue
            try:
                fetched_dt = parse_iso_utc(fetched_at)
            except ValueError:
                continue
            seen = audit_map.get(rid, {})
            for h in ("1", "6", "24"):
                if h in seen:
                    continue
                audits_pending += 1
                due_dt = fetched_dt + timedelta(hours=int(h))
                if earliest_due is None or due_dt < earliest_due:
                    earliest_due = due_dt
        return {
            "audits_pending": audits_pending,
            "next_audit_due_at_utc": utc_now_iso(earliest_due) if earliest_due else None,
        }

    # -- snapshot window ---------------------------------------------------

    def _file_pinned_ids(self) -> List[str]:
        path = os.path.join(self.config.root, SNAPSHOT_PINS_FILE)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                ids = json.load(fh).get("receipt_ids", [])
        except (OSError, ValueError, AttributeError):
            return []  # no pins file, or unreadable: window still honest
        return [i for i in ids if isinstance(i, str)]

    @staticmethod
    def _demo_receipt_ids(receipts: List[Dict[str, Any]]) -> List[str]:
        """The one-pool/three-receipts group the UI will pick, pinned so the
        window can never amputate it. Same scoring as docs/app.js
        renderLeague (pool + fetch instant, resolved audits and verdict
        variety win, first group at the top score keeps it); if that
        scoring changes there, change it here too."""
        groups: Dict[Any, Dict[str, Any]] = {}
        for r in receipts:  # newest first, as the UI sees them
            address = (r.get("pool") or {}).get("address")
            if not address or not r.get("agent_id"):
                continue
            key = (address, r.get("fetched_at_utc") or r.get("recorded_at_utc") or "")
            groups.setdefault(key, {}).setdefault(r["agent_id"], r)
        best: List[Dict[str, Any]] = []
        best_score = -1
        for group in groups.values():
            if len(group) < 2:
                continue
            rs = list(group.values())
            resolved = sum(1 for r in rs if any(
                a and a.get("outcome") is not None for a in r["audits"].values()))
            score = (len(rs) * 100 + resolved * 20
                     + len({r.get("verdict") for r in rs}) * 5
                     + sum(1 for r in rs if any(r["audits"].values())))
            if score > best_score:
                best, best_score = rs, score
        return [r["receipt_id"] for r in best]

    def _window(self, receipts, miss_ids):
        """Latest N plus every receipt something else points at: the league
        demo group, global and per-agent biggest misses (their buttons open
        the receipt), and snapshot-pins.json. Order stays newest first."""
        present = {r.get("receipt_id") for r in receipts}
        pinned = {i for i in (self._file_pinned_ids() + list(miss_ids)
                              + self._demo_receipt_ids(receipts)) if i in present}
        latest = {r.get("receipt_id") for r in receipts[:SNAPSHOT_LATEST_RECEIPTS]}
        keep = latest | pinned
        included = [r for r in receipts if r.get("receipt_id") in keep]
        return included, sorted(pinned)

    # -- build -------------------------------------------------------------

    def build(self, now: Optional[datetime] = None) -> str:
        now_dt = now or datetime.now(timezone.utc)
        data_path = self.config.site_path()
        os.makedirs(os.path.dirname(data_path), exist_ok=True)

        chain = self.ledger.verify()  # re-verified at build time, not assumed
        records = self.ledger.iter_records()
        verdicts = [r for r in records if r.get("type") == "verdict"]
        audits = [r for r in records if r.get("type") == "audit"]
        cycles = [r for r in records if r.get("type") == "cycle"]

        verdicts_sorted = sorted(verdicts, key=lambda v: v.get("recorded_at_utc") or "", reverse=True)

        audit_map: Dict[str, Dict[str, Any]] = {}
        for audit in audits:
            audit_map.setdefault(audit.get("receipt_id"), {})[str(audit.get("horizon_hours"))] = audit

        receipts_data: List[Dict[str, Any]] = []
        pools_seen = set()
        for verdict in verdicts_sorted:
            rid = verdict.get("receipt_id")
            pools_seen.add(verdict.get("pool", {}).get("address"))
            seen = audit_map.get(rid, {})
            entry = dict(verdict)
            entry.setdefault("agent_id", "core")  # site snapshot only; ledger untouched
            entry.setdefault("agent_name", "Core v0, pre-league")
            entry["audits"] = {h: seen.get(h) for h in ("1", "6", "24")}
            entry["audit_state"] = {
                "pending_horizons": [int(h) for h in ("1", "6", "24") if h not in seen]
            }
            receipts_data.append(entry)

        by_verdict = {"NOPE": 0, "WATCH": 0, "PAPER": 0}
        for verdict in verdicts:
            v = verdict.get("verdict")
            if v in by_verdict:
                by_verdict[v] += 1

        resolved = [a for a in audits if a.get("status") == "resolved" and a.get("outcome") is not None]
        unresolvable = [a for a in audits if a.get("status") == "unresolvable"]
        pending_info = self._pending_audits(verdicts, audit_map, now_dt)

        first_receipt = verdicts[0].get("recorded_at_utc") if verdicts else None
        last_cycle = cycles[-1].get("recorded_at_utc") if cycles else None

        agents_data = []
        for agent in AGENTS:
            mine = [v for v in verdicts if v.get("agent_id") == agent["agent_id"]]
            ids = {v["receipt_id"] for v in mine}
            my_audits = [a for a in audits if a.get("receipt_id") in ids]
            bv = {k: sum(1 for v in mine if v.get("verdict") == k) for k in ("NOPE","WATCH","PAPER")}
            agents_data.append({"agent_id": agent["agent_id"], "name": agent["name"],
                "tagline": agent["tagline"], "parameters": parameters(agent),
                "receipts": len(mine), "by_verdict": bv, "brier": self._brier_stats(my_audits),
                "base_rate": self._base_rate(my_audits), "calibration": self._calibration(my_audits),
                "paper": paper_wallet(agent, verdicts, audit_map),
                "biggest_misses": self._biggest_misses(my_audits, mine),
                "first_receipt_at_utc": mine[0].get("recorded_at_utc") if mine else None})
        core = [v for v in verdicts if not v.get("agent_id")]
        if core:
            ids = {v["receipt_id"] for v in core}
            ca = [a for a in audits if a.get("receipt_id") in ids]
            agents_data.append({"agent_id": "core", "name": "Core v0, pre-league",
                "tagline": "The original single Skeptic. Kept, never reassigned.",
                "parameters": {"thresholds": {"NOPE": 55, "WATCH": 35}, "note": "core weights, no paper wallet"},
                "receipts": len(core),
                "by_verdict": {k: sum(1 for v in core if v.get("verdict") == k) for k in ("NOPE","WATCH","PAPER")},
                "brier": self._brier_stats(ca), "base_rate": self._base_rate(ca),
                "calibration": self._calibration(ca), "paper": None,
                "biggest_misses": self._biggest_misses(ca, core),
                "first_receipt_at_utc": core[0].get("recorded_at_utc")})
        ranked = sorted([a for a in agents_data if a["brier"]["all"]["n"] > 0],
                        key=lambda a: a["brier"]["all"]["score"])
        methodology = Heuristic.methodology_data()
        methodology["agents"] = {
            "agents": [{"agent_id": a["agent_id"], "name": a["name"], "tagline": a["tagline"],
                        **parameters(a)} for a in AGENTS],
            "paper_rules": ("$1,000 paper start each, fixed size, max 10 concurrent, own PAPER "
                "verdicts only, 1% fee each side + estimated constant-product slippage "
                "size/(reserve/2+size). Exit, written before results: 6h audit if the collapse "
                "fired by then, else 24h audit. Balances are replayed from the ledger; there is "
                "no balance file. Paper, not profit."),
            "accounting_correction_2026_12_11": ("Found 11 Dec 2026, after results: paper fee and "
                "slippage were subtracted additively, gross*(1-fee-slip), which paid out small "
                "negative proceeds on four drained-pool positions (e.g. -$0.37 on a $25 position). "
                "Corrected to compounding, max(0, gross*(1-slip)*(1-fee)), entry and exit. "
                "Measured effect on the ledger that evening: under $1 of equity per agent. "
                "Event definition, probabilities, thresholds, parameters and goalposts did not "
                "change; the append-only ledger was not rewritten - paper wallets are derived, "
                "so only the derivation changed."),
            "no_backdating": ("Agents start when they start, on fresh fetches only; n differs and "
                "is shown. Pre-league core receipts stay core, never reassigned."),
            "sample": ("Megafilter slices carry a $1,000 reserve dust floor and NO quality filter "
                "(no GT Score, no honeypot check - unsupported on Solana anyway): a pre-screened "
                "sample would poison the base rate we calibrate against.")}
        methodology["limitations"] = methodology.get("limitations", []) + [
            "Megafilter dust floor: reserve >= $1,000; pools thinner than that are not in that slice.",
            "GT Score/top-traders are not used: a keyed-only component would make keyless and keyed verdicts incomparable.",
            "A pool that migrates (e.g. bonding curve to a DEX) can show reserve falling to ~$0 while price holds; the locked event definition counts it as a collapse. The evidence on each audit shows price vs reserve so readers can see which leg fired; we did not move the goalposts after seeing results.",
            "Two cycles landed 15 seconds apart on 2026-12-11 (06:39:58 and 06:40:13 UTC), a double cap - 40 pools sampled that minute instead of 20 - because the scheduled poll was switched on right after a manual run; the data and timestamps are real, nothing was backdated, and a 20-minute minimum gap between cycles has been in place since."]

        global_misses = self._biggest_misses(audits, verdicts)
        miss_ids = [m["receipt_id"] for m in global_misses] + [
            m["receipt_id"] for a in agents_data for m in a["biggest_misses"]]
        windowed, pinned_ids = self._window(receipts_data, miss_ids)

        snapshot: Dict[str, Any] = {
            "generated_at_utc": utc_now_iso(now_dt),
            "data_as_of_utc": self.ledger.get_last_recorded_at(),
            "attribution": ATTRIBUTION,
            "model": {"name": MODEL_NAME, "version": MODEL_VERSION, "kind": MODEL_KIND},
            "event_definition": EVENT_DEFINITION,
            "summary": {
                "receipts": len(verdicts),
                "by_verdict": by_verdict,
                "pools_seen": len(pools_seen),
                "audits_resolved": len(resolved),
                "audits_pending": pending_info["audits_pending"],
                "audits_unresolvable": len(unresolvable),
                "next_audit_due_at_utc": pending_info["next_audit_due_at_utc"],
                "brier": self._brier_stats(audits),
                "base_rate": self._base_rate(audits),
                "calibration": self._calibration(audits),
                "first_receipt_at_utc": first_receipt,
                "last_cycle_at_utc": last_cycle,
                "chain": {
                    "records": chain.get("records", 0),
                    "head_hash": chain.get("head_hash", "0" * 64),
                    "verified": bool(chain.get("ok")),
                },
            },
            "receipts_total": len(verdicts),
            "receipts_included": len(windowed),
            "receipts_latest_limit": SNAPSHOT_LATEST_RECEIPTS,
            "receipts_pinned_ids": pinned_ids,
            "receipts_note": (
                f"Page snapshot only: the latest {SNAPSHOT_LATEST_RECEIPTS} receipts "
                f"plus {len(pinned_ids)} pinned demo, biggest-miss and "
                f"published-reference receipts - {len(windowed)} of {len(verdicts)}. "
                "Every total, Brier score, calibration bucket, league and paper "
                "number in this file is computed from the full ledger. The full "
                "hash-chained ledger is data/receipts.jsonl in the repo; nothing "
                "was trimmed from the evidence to make this page lighter."),
            "receipts": windowed,
            "biggest_misses": global_misses,
            "agents": agents_data,
            "league": {"ranked_by": "brier_all",
                       "ranking": [a["agent_id"] for a in ranked],
                       "note": "Ranking needs resolved audits; n=0 means waiting, not winning."},
            "methodology": methodology,
        }

        tmp_path = data_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, data_path)
        return data_path
