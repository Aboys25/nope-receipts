"""CLI: cycle, audit, build-site, status, verify, run.

Exit codes: 0 ok (including a polite 429 stop, with the message made
unmissable), 1 chain/data error, 2 usage. All commands accept --root;
timestamps are UTC. status is the only command that never touches the
network. An optional LLM narration was considered and deliberately left
out: the verdict path is deterministic, and the demo path makes no LLM
calls at all.
"""

import argparse
import sys
from datetime import datetime, timezone
from typing import List, Optional

from .adapter import utc_now_iso
from .config import Config
from .engine import Engine
from .ledger import Ledger, LedgerCorruptError
from .site import SiteBuilder


def _build_cli(root: Optional[str]) -> "CLI":
    config = Config.from_env(root=root)
    ledger = Ledger(config.ledger_path())
    from .adapter import Adapter

    adapter = Adapter(config)
    engine = Engine(config, adapter, ledger)
    return CLI(config, ledger, adapter, engine, SiteBuilder(config, ledger))


class CLI:
    def __init__(self, config, ledger, adapter, engine, site_builder):
        self.config = config
        self.ledger = ledger
        self.adapter = adapter
        self.engine = engine
        self.site_builder = site_builder

    # -- commands ---------------------------------------------------------

    def cmd_cycle(self, args: argparse.Namespace) -> int:
        result = self.engine.run_cycle()
        mode = self.config.mode
        if result.get("stopped"):
            print("CYCLE STOPPED: hit 429/403 — recorded a fetch_failure, no retry, no crash.")
            print(f"Lists kept in hand: {', '.join(result.get('lists_fetched') or []) or 'none'}")
        print(f"mode={mode} lists={result['lists_fetched']}")
        print(f"receipts={result['receipts_written']} "
              f"(NOPE={result['verdicts']['NOPE']} WATCH={result['verdicts']['WATCH']} PAPER={result['verdicts']['PAPER']})")
        skips = result["skipped"]
        print(f"skipped dedupe={skips['dedupe']} invalid={skips['invalid']} cap={skips['cap']}")
        print(f"calls={result['network_calls_made']} cache_hits={result['cache_hits']}")
        print(f"head={self.ledger.get_head_hash()[:16]}...")
        return 0

    def cmd_audit(self, args: argparse.Namespace) -> int:
        result = self.engine.run_audit()
        if result.get("stopped"):
            print("AUDIT STOPPED: hit 429 — audits already appended are kept; the rest stay pending.")
        print(f"due={result['due']} resolved={result['resolved']} "
              f"unresolvable={result['unresolvable']} pending_left={result['pending_left']}")
        print(f"head={self.ledger.get_head_hash()[:16]}...")
        return 0

    def cmd_build_site(self, args: argparse.Namespace) -> int:
        path = self.site_builder.build()
        summary = self._summary_counters()
        print(f"site={path}")
        print(f"receipts={summary['receipts']} audits_resolved={summary['audits_resolved']} "
              f"audits_pending={summary['audits_pending']} chain_verified={summary['chain_verified']}")
        return 0

    def _summary_counters(self) -> dict:
        records = self.ledger.iter_records()
        verdicts = [r for r in records if r.get("type") == "verdict"]
        audits = [r for r in records if r.get("type") == "audit"]
        audit_map = {}
        for a in audits:
            audit_map.setdefault(a.get("receipt_id"), set()).add(str(a.get("horizon_hours")))
        pending = sum(
            3 - len(audit_map.get(v.get("receipt_id"), set()) & {"1", "6", "24"})
            for v in verdicts
        )
        chain = self.ledger.verify()
        return {
            "receipts": len(verdicts),
            "audits_resolved": len([a for a in audits if a.get("status") == "resolved"]),
            "audits_pending": pending,
            "chain_verified": bool(chain.get("ok")),
        }

    def cmd_status(self, args: argparse.Namespace) -> int:
        """No network: ledger, chain, and the mode that WOULD be used."""
        records = self.ledger.iter_records()
        verdicts = [r for r in records if r.get("type") == "verdict"]
        audits = [r for r in records if r.get("type") == "audit"]
        cycles = [r for r in records if r.get("type") == "cycle"]

        by_verdict = {"NOPE": 0, "WATCH": 0, "PAPER": 0}
        for v in verdicts:
            verdict = v.get("verdict")
            if verdict in by_verdict:
                by_verdict[verdict] += 1

        resolved = [a for a in audits if a.get("status") == "resolved" and a.get("outcome") is not None]
        unresolvable = [a for a in audits if a.get("status") == "unresolvable"]

        print("STATUS")
        print(f"  receipts={len(verdicts)} (NOPE={by_verdict['NOPE']} WATCH={by_verdict['WATCH']} PAPER={by_verdict['PAPER']})")
        print(f"  audits resolved={len(resolved)} unresolvable={len(unresolvable)}")
        for h in ("1", "6", "24", "all"):
            pool = audits if h == "all" else [a for a in audits if str(a.get("horizon_hours")) == h]
            values = [a["brier"] for a in pool if a.get("brier") is not None]
            score = f"{round(sum(values) / len(values), 4)}" if values else "n/a"
            print(f"  Brier {h}h: n={len(values)} score={score}")

        now_dt = datetime.now(timezone.utc)
        audit_map = {}
        for a in audits:
            audit_map.setdefault(a.get("receipt_id"), set()).add(str(a.get("horizon_hours")))
        next_due = None
        for v in verdicts:
            fetched_at = v.get("fetched_at_utc")
            if not fetched_at:
                continue
            try:
                from .adapter import parse_iso_utc
                fetched_dt = parse_iso_utc(fetched_at)
            except ValueError:
                continue
            seen = audit_map.get(v.get("receipt_id"), set())
            for h in ("1", "6", "24"):
                if h in seen:
                    continue
                from datetime import timedelta
                due_dt = fetched_dt + timedelta(hours=int(h))
                if next_due is None or due_dt < next_due:
                    next_due = due_dt
        print(f"  next_audit_due={utc_now_iso(next_due) if next_due else 'none'}")

        chain = self.ledger.verify()
        print(f"  chain records={chain.get('records', 0)} verified={chain.get('ok')}")
        print(f"  mode={self.config.mode} (would be used)")
        last_cycle = cycles[-1].get("recorded_at_utc") if cycles else None
        print(f"  last_cycle={last_cycle or 'none'}")
        from .agents import AGENTS, paper_wallet
        full_map = {}
        for a in audits:
            full_map.setdefault(a.get("receipt_id"), {})[str(a.get("horizon_hours"))] = a
        print("  LEAGUE (Brier n=0 means waiting, not winning; paper, not profit)")
        for agent in AGENTS:
            mine = [v for v in verdicts if v.get("agent_id") == agent["agent_id"]]
            ids = {v["receipt_id"] for v in mine}
            vals = [a["brier"] for a in audits if a.get("receipt_id") in ids and a.get("brier") is not None]
            bv = {k: sum(1 for v in mine if v.get("verdict") == k) for k in ("NOPE", "WATCH", "PAPER")}
            w = paper_wallet(agent, verdicts, full_map)
            score = round(sum(vals) / len(vals), 4) if vals else "n/a"
            print(f"    {agent['name']:<12} receipts={len(mine)} NOPE={bv['NOPE']} WATCH={bv['WATCH']} "
                  f"PAPER={bv['PAPER']} Brier n={len(vals)} {score} paper cash=${w['cash_usd']} "
                  f"equity=${w['equity_usd']} open={w['open_positions']} closed={w['closed_positions']}")
        return 0

    def cmd_verify(self, args: argparse.Namespace) -> int:
        result = self.ledger.verify()
        if result.get("ok"):
            print(f"chain ok: {result.get('records', 0)} records, head={result.get('head_hash', '0' * 64)[:16]}...")
            return 0
        print(f"chain FAILED at seq {result.get('first_bad_seq')}: {result.get('reason')}", file=sys.stderr)
        return 1

    def cmd_run(self, args: argparse.Namespace) -> int:
        """One process, one shared rate limiter across cycle, audit, and site."""
        cycle_result = self.engine.run_cycle()
        if cycle_result.get("stopped"):
            print("CYCLE STOPPED: 429/403 — fetch_failure recorded, no retry.")
        if cycle_result.get("stopped_status") == 429:
            # Scout already hit the rate limit: do not hand off to the
            # Auditor and spend more calls against the same limit. Due
            # horizons stay pending for the next run; build-site is local.
            print("AUDIT SKIPPED: Scout hit 429 — due horizons stay pending, no extra calls.")
            audit_result = {"resolved": 0, "unresolvable": 0, "stopped": False, "skipped_429": True}
        else:
            audit_result = self.engine.run_audit()
        if audit_result.get("stopped"):
            print("AUDIT STOPPED: 429 — appended audits kept, rest pending.")
        path = self.site_builder.build()
        print(f"run: receipts={cycle_result['receipts_written']} "
              f"audits(resolved={audit_result['resolved']}, unresolvable={audit_result['unresolvable']}) "
              f"site={path}")
        print(f"calls={self.engine.network_calls_made} cache_hits={self.engine.cache_hits} "
              f"head={self.ledger.get_head_hash()[:16]}...")
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nope",
        description="Nope — every agent here says buy. This one keeps receipts of every no.",
    )
    parser.add_argument("--root", default=None, help="repo root override (or NOPE_ROOT env)")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("cycle", help="one Scout+Skeptic cycle")
    sub.add_parser("audit", help="resolve due audit horizons")
    sub.add_parser("build-site", help="write docs/data.json")
    sub.add_parser("status", help="ledger status, no network")
    sub.add_parser("verify", help="independent chain check; exit 1 on failure")
    sub.add_parser("run", help="cycle + audit + build-site, one shared limiter")

    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2

    try:
        cli = _build_cli(args.root)
    except LedgerCorruptError as exc:
        print(f"ledger corrupt at line {exc.line_no}: {exc.reason}. Nothing was repaired.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    if args.command == "cycle":
        return cli.cmd_cycle(args)
    if args.command == "audit":
        return cli.cmd_audit(args)
    if args.command == "build-site":
        return cli.cmd_build_site(args)
    if args.command == "status":
        return cli.cmd_status(args)
    if args.command == "verify":
        return cli.cmd_verify(args)
    if args.command == "run":
        return cli.cmd_run(args)
    parser.print_help()
    return 2
