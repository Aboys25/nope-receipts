"""Scout cycle, Auditor, and orchestration.

The Scout fetches pool lists, the Skeptic scores every surviving pool,
and the Auditor resolves due receipts against OHLCV. One shared adapter
(one rate limiter, one cache) runs a whole `run`, so the spacing rules
hold across phases, not just within them.

Honesty rules baked in:
- A mid-cycle 429/403 keeps whatever lists were already in hand (possibly
  zero) and says so in the cycle record; a list that was not fetched is
  never pretended to have been fetched.
- Every receipt creates three audit obligations; keyless at 4 calls/minute
  the Auditor must be able to keep them, so receipts are capped per cycle.
  Receipts we cannot audit would be theatre.
- Audits append only audit and fetch_failure records. A `cycle` record is a
  Scout cycle, nothing else; the audit-run summary lives in the return
  value, not the ledger.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .adapter import FetchError, PlanRestricted, RateLimited, parse_iso_utc, utc_now_iso
from .config import Config
from .heuristic import Heuristic
from .agents import AGENTS, agent_components, agent_probabilities, agent_verdict
from .ledger import Ledger
from . import ATTRIBUTION, EVENT_DEFINITION, MODEL_KIND, MODEL_NAME, MODEL_VERSION


class Engine:
    def __init__(self, config: Config, adapter: Any, ledger: Ledger, clock=None):
        self.config = config
        self.adapter = adapter
        self.ledger = ledger
        # Clock for the reserve read: lag must start when the reserve was
        # actually read, not when the batch (or the run) started.
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # -- small helpers ----------------------------------------------------

    @property
    def network_calls_made(self) -> int:
        """Real network calls this process made (the adapter counts them)."""
        return self.adapter.network_calls

    @property
    def cache_hits(self) -> int:
        return self.adapter.cache_hits

    # -- ledger records ----------------------------------------------------

    def _record_fetch_failure(
        self,
        endpoint: str,
        status: Optional[int],
        message: str,
        now_iso: str,
        context: str,
    ) -> None:
        record = {
            "type": "fetch_failure",
            "recorded_at_utc": now_iso,
            "mode": self.config.mode,
            "endpoint": endpoint,
            "status": status,
            "context": context,
            "message": message,
        }
        self.ledger.append(record)

    # -- Scout cycle ----------------------------------------------------------

    def run_cycle(
        self,
        now: Optional[datetime] = None,
        now_iso: Optional[str] = None,
    ) -> Dict[str, Any]:
        """One Scout + Skeptic cycle. Returns counters for the CLI to print.

        `now` is injected so tests control the clock; `now_iso` is what
        lands in the records when a specific recorded_at is needed.
        """
        now_dt = now or datetime.now(timezone.utc)
        now_iso = now_iso or utc_now_iso(now_dt)
        mode = self.config.mode
        network = self.config.network

        lists_fetched: Dict[str, Dict[str, Any]] = {}
        megafilter_params_used: Optional[Dict[str, Any]] = None
        lists_params: Dict[str, Any] = {}
        stopped = False
        stopped_status: Optional[int] = None
        plan_restricted = None

        # 1) Lists. Keyed: megafilter first, then trending + new.
        #    Keyless: trending + new only.
        def grab_list(name: str, endpoint_builder, record_plan_restricted: bool = True) -> None:
            nonlocal stopped, stopped_status, plan_restricted
            plan_restricted = None
            try:
                payload, fetched_at, from_cache = endpoint_builder()
                lists_fetched[name] = {
                    "payload": payload,
                    "fetched_at": fetched_at,
                    "from_cache": from_cache,
                    "count": len(payload.get("data", [])),
                }
            except RateLimited as exc:
                self._record_fetch_failure(exc.endpoint, 429, str(exc), now_iso, f"cycle:{name}")
                stopped = True
                stopped_status = 429
            except PlanRestricted as exc:
                plan_restricted = exc
                if record_plan_restricted:
                    self._record_fetch_failure(
                        getattr(exc, "endpoint", "/pools/megafilter"),
                        getattr(exc, "status", 403),
                        "plan restricted; list not fetched", now_iso, f"cycle:{name}",
                    )
                # megafilter-specific: recorded below, cycle continues
            except FetchError as exc:
                self._record_fetch_failure(exc.endpoint, exc.status, str(exc), now_iso, f"cycle:{name}")
                stopped = True
                stopped_status = exc.status

        if mode in ("demo", "pro"):
            megafilter_params = self.adapter.megafilter_url_params()
            try:
                grab_list("megafilter", lambda: self.adapter.fetch_megafilter(mode, now=now_dt),
                          record_plan_restricted=False)
                if "megafilter" in lists_fetched:
                    megafilter_params_used = megafilter_params
                    lists_params["megafilter"] = megafilter_params
                else:
                    # Plan-restricted: record it, keep going with trending+new.
                    if plan_restricted is not None:
                        self._record_fetch_failure(
                            "/pools/megafilter",
                            getattr(plan_restricted, "status", 403),
                            "plan restricted; falling back to trending+new",
                            now_iso, "cycle:megafilter",
                        )
            except RateLimited:
                pass  # already recorded inside grab_list; everything stops
            # Slice 2: the 24-72h survivors. Same dust floor, no quality
            # filter either; a sample of only newborns would skew survival.
            if "megafilter" in lists_fetched and not stopped and os.getenv("NOPE_MEGAFILTER_OLDER", "1") != "0":
                older = dict(megafilter_params, pool_created_hour_min=24, pool_created_hour_max=72)
                lists_params["megafilter_24_72h"] = older
                grab_list("megafilter_24_72h",
                          lambda: self.adapter.fetch_megafilter(mode, now=now_dt, params=older))

        if not stopped:
            grab_list("trending", lambda: self.adapter.fetch_trending_pools(mode, network, now=now_dt))
        if not stopped:
            grab_list("new", lambda: self.adapter.fetch_new_pools(mode, network, now=now_dt))

        # 2) Candidates, long-tail first: megafilter, new, trending.
        candidates: List[Dict[str, Any]] = []
        seen: Dict[str, str] = {}  # address -> source that won
        for list_name in ("megafilter", "megafilter_24_72h", "new", "trending"):
            info = lists_fetched.get(list_name)
            if not info:
                continue
            for item in info["payload"].get("data", []):
                pool = Heuristic.normalize_pool(item, network, now=now_dt)
                if pool is None:
                    continue
                address = pool["address"]
                if address in seen:
                    continue  # first source wins; within-cycle duplicate
                seen[address] = list_name
                pool["source_list"] = list_name
                pool["source_params"] = lists_params.get(list_name, {"page": 1})
                candidates.append(
                    {"pool": pool, "fetched_at": info["fetched_at"], "from_cache": info["from_cache"]}
                )

        # 3) Dedupe per agent+pool: no new receipt from an agent who judged
        #    this pool <6h ago. Legacy core receipts block nobody: league
        #    agents start when they start, on fresh fetches only.
        skipped_dedupe = 0
        fresh: List[Dict[str, Any]] = []
        for cand in candidates:
            address = cand["pool"]["address"]
            recent_agents = set()
            for verdict in self.ledger.find_verdicts_by_pool(address):
                if not verdict.get("agent_id") or not verdict.get("fetched_at_utc"):
                    continue
                try:
                    if now_dt - parse_iso_utc(verdict["fetched_at_utc"]) < timedelta(hours=6):
                        recent_agents.add(verdict["agent_id"])
                except ValueError:
                    continue
            cand["agents"] = [a for a in AGENTS if a["agent_id"] not in recent_agents]
            if cand["agents"]:
                fresh.append(cand)
            else:
                skipped_dedupe += 1

        # 4) Cap, round-robin across lists so one list cannot starve the
        #    others. Every receipt creates three audit obligations; keyless
        #    at 4 calls/minute the Auditor must stay able to keep them.
        cap = self.config.get_max_receipts_per_cycle(mode)
        by_list: Dict[str, List[Dict[str, Any]]] = {"megafilter": [], "megafilter_24_72h": [], "new": [], "trending": []}
        for cand in fresh:
            by_list.setdefault(cand["pool"]["source_list"], []).append(cand)

        chosen: List[Dict[str, Any]] = []
        queues = {k: list(v) for k, v in by_list.items()}
        skipped_cap = 0
        while len(chosen) < cap:
            progressed = False
            for key in ("megafilter", "megafilter_24_72h", "new", "trending"):
                if queues[key]:
                    chosen.append(queues[key].pop(0))
                    progressed = True
                    if len(chosen) >= cap:
                        break
            if not progressed:
                break
        skipped_cap = sum(len(q) for q in queues.values())

        # 5) Score and append verdicts.
        receipts_written: List[Dict[str, Any]] = []
        skipped_invalid = 0
        verdicts_this_cycle = {"NOPE": 0, "WATCH": 0, "PAPER": 0}

        for cand in chosen:
            pool = cand["pool"]
            # The skip rule: normalize_pool already filters the invalid ones;
            # anything that survives is scored, however ugly. That is the point.
            if not pool.get("address") or not pool.get("price_usd") or not pool.get("reserve_usd"):
                skipped_invalid += 1
                continue

            derived = Heuristic.calculate_derived_metrics(pool)
            core_components = Heuristic.calculate_component_points(pool, derived)
            # One receipt per agent per pool, same ledger, same numbers.
            for agent in cand["agents"]:
                components = agent_components(agent, core_components)
                risk_raw = round(sum(c["points"] for c in components.values()), 1)
                risk = min(max(risk_raw, 0), 100)
                verdict, hard_rule = agent_verdict(agent, risk, derived)
                reasons = Heuristic.get_top_reasons(components)
                if hard_rule:
                    reasons = [f"Hard rule: {hard_rule['rule']} "
                               f"(this pool: {hard_rule['exit_impact_500_pct']:.1f}%)"] + reasons

                record: Dict[str, Any] = {
                    "type": "verdict",
                    "recorded_at_utc": now_iso,
                    "receipt_id": "",
                    "agent_id": agent["agent_id"],
                    "agent_name": agent["name"],
                    "hard_rule": hard_rule,
                    "pool": {
                        "address": pool["address"],
                        "name": pool["name"],
                        "dex_id": pool["dex_id"],
                        "base_token_id": pool["base_token_id"],
                        "quote_token_id": pool["quote_token_id"],
                        "pool_created_at": pool["pool_created_at"],
                        "source_list": pool["source_list"],
                        "source_params": pool.get("source_params"),
                        "url": pool["url"],
                    },
                    "market": {
                        "price_usd": pool["price_usd"],
                        "reserve_usd": pool["reserve_usd"],
                        "fdv_usd": pool["fdv_usd"],
                        "market_cap_usd": pool["market_cap_usd"],
                        "pool_age_hours": round(pool["pool_age_hours"], 3) if pool["pool_age_hours"] is not None else None,
                        "windows": {
                            w: self._window_data(pool, w) for w in ("m5", "m15", "m30", "h1", "h6", "h24")
                        },
                    },
                    "derived": derived,
                    "verdict": verdict,
                    "risk_points": risk,
                    "risk_points_raw": risk_raw,
                    "components": [components[c] for c in ("thin_reserve", "reserve_vs_fdv", "churn",
                                                            "young_pool", "trader_concentration",
                                                            "sell_pressure", "momentum_exhaustion", "exit_cost")],
                    "reasons": reasons,
                    "event": {
                        "definition": EVENT_DEFINITION,
                        "horizons_hours": [1, 6, 24],
                        "probability": agent_probabilities(agent, risk),
                    },
                    "model": {"name": MODEL_NAME, "version": MODEL_VERSION, "kind": MODEL_KIND, "agent_id": agent["agent_id"]},
                    "fetched_at_utc": cand["fetched_at"],
                    "from_cache": cand["from_cache"],
                    "attribution": ATTRIBUTION,
                    "api_mode": mode,
                }
                self.ledger.append_verdict(record)
                receipts_written.append(record)
                verdicts_this_cycle[verdict] += 1

        # 6) The cycle record — a Scout cycle, honestly.
        cycle_record = {
            "type": "cycle",
            "recorded_at_utc": now_iso,
            "mode": mode,
            "network": network,
            "lists_fetched": {
                name: {"count": info["count"], "from_cache": info["from_cache"]}
                for name, info in lists_fetched.items()
            },
            "megafilter_params": megafilter_params_used,
            "receipts_written": len(receipts_written),
            "skipped": {
                "dedupe": skipped_dedupe,
                "invalid": skipped_invalid,
                "cap": skipped_cap,
            },
            "network_calls_made": self.network_calls_made,
            "cache_hits": self.cache_hits,
            "verdicts": verdicts_this_cycle,
            "stopped": stopped,
            "stopped_status": stopped_status,
            "started_at_utc": now_iso,
            "finished_at_utc": utc_now_iso(datetime.now(timezone.utc)),
        }
        self.ledger.append(cycle_record)

        return {
            "receipts_written": len(receipts_written),
            "verdicts": verdicts_this_cycle,
            "skipped": {
                "dedupe": skipped_dedupe,
                "invalid": skipped_invalid,
                "cap": skipped_cap,
            },
            "stopped": stopped,
            "stopped_status": stopped_status,
            "lists_fetched": list(lists_fetched),
            "megafilter_params": megafilter_params_used,
            "cycle_record": cycle_record,
            "network_calls_made": self.network_calls_made,
            "cache_hits": self.cache_hits,
        }

    @staticmethod
    def _window_data(pool: Dict[str, Any], window: str) -> Dict[str, Any]:
        tx = pool["transactions"].get(window) or {}
        return {
            "volume_usd": pool["volume_usd"].get(window),
            "price_change_pct": pool["price_change_percentage"].get(window),
            "buys": tx.get("buys") or 0,
            "sells": tx.get("sells") or 0,
            "buyers": tx.get("buyers") or 0,
            "sellers": tx.get("sellers") or 0,
            "unique_traders": tx.get("unique_traders"),
        }

    # -- Auditor ---------------------------------------------------------

    #: aggregate bars and bar limits per horizon: one shared client across
    #: the whole run, oldest due first, capped.
    AUDIT_BARS = {1: (1, 180), 6: (5, 200), 24: (15, 200)}

    def run_audit(
        self,
        now: Optional[datetime] = None,
        now_iso: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resolve due receipt+horizon pairs. Appends audit records only."""
        now_dt = now or datetime.now(timezone.utc)
        now_iso = now_iso or utc_now_iso(now_dt)
        mode = self.config.mode

        verdicts = self.ledger.get_records_by_type("verdict")
        audited_pairs = {
            (a.get("receipt_id"), a.get("horizon_hours"))
            for a in self.ledger.get_records_by_type("audit")
        }

        due: List[Dict[str, Any]] = []
        for verdict in verdicts:
            receipt_id = verdict.get("receipt_id")
            fetched_at = verdict.get("fetched_at_utc")
            if not receipt_id or not fetched_at:
                continue
            try:
                fetched_dt = parse_iso_utc(fetched_at)
            except ValueError:
                continue
            for horizon in (1, 6, 24):
                if (receipt_id, horizon) in audited_pairs:
                    continue
                due_at = fetched_dt + timedelta(hours=horizon)
                if due_at <= now_dt:
                    due.append({"receipt": verdict, "horizon": horizon, "due_at": due_at})

        # Dedup identical obligations: a duplicated verdict record must
        # not create a second audit for the same receipt+horizon in the
        # same run (audited_pairs only covers earlier runs).
        seen_pairs = set()
        unique_due: List[Dict[str, Any]] = []
        skipped_duplicate = 0
        for item in due:
            pair = (item["receipt"].get("receipt_id"), item["horizon"])
            if pair in seen_pairs:
                skipped_duplicate += 1
                continue
            seen_pairs.add(pair)
            unique_due.append(item)
        due = unique_due

        due.sort(key=lambda item: (item["due_at"], item["receipt"]["receipt_id"]))
        limit = self.config.get_audit_limit(mode)
        to_audit = due[:limit]

        resolved = 0
        unresolvable = 0
        left_pending = 0
        stopped = False
        fetch_failures = 0
        # Per-run memo: overlapping horizons / multi-agent receipts for
        # the same pool share one pool-detail reading (and its honest
        # reserve_read_at) instead of refetching after the adapter's
        # short detail TTL expires mid-batch. OHLCV successes memoize
        # on the exact request key. Errors are not memoized except a
        # pool-detail 404, which is terminal for that pool.
        detail_memo: Dict[str, Any] = {}
        ohlcv_memo: Dict[Any, Any] = {}

        for item in to_audit:
            verdict, horizon = item["receipt"], item["horizon"]
            try:
                record = self._audit_single(mode, verdict, horizon, now_dt, now_iso,
                                            detail_memo=detail_memo, ohlcv_memo=ohlcv_memo)
                self.ledger.append(record)
            except RateLimited as exc:
                # One polite stop: keep what was already appended.
                self._record_fetch_failure(exc.endpoint, 429, str(exc), now_iso, f"audit:{verdict.get('receipt_id')}:{horizon}h")
                fetch_failures += 1
                stopped = True
                break
            except FetchError as exc:
                if exc.status == 404:
                    # A vanished pool is that pool's unresolvable, not a stop.
                    record = self._unresolvable_audit(
                        mode, verdict, horizon, now_dt, now_iso,
                        reason="pool detail 404: the pool is gone; a vanished pool is suspicious, not a win",
                        pool_gone=True,
                    )
                    self.ledger.append(record)
                    unresolvable += 1
                else:
                    # Transient per-pool error: leave the horizon pending,
                    # do not burn it as unresolvable.
                    self._record_fetch_failure(exc.endpoint, exc.status, str(exc), now_iso, f"audit:{verdict.get('receipt_id')}:{horizon}h")
                    fetch_failures += 1
                    left_pending += 1
                continue

            outcome = record.get("outcome")
            if outcome is None:
                unresolvable += 1
            else:
                resolved += 1

        pending_horizons = len(due) - len(to_audit) + left_pending

        return {
            "due": len(due),
            "attempts": len(to_audit),
            "resolved": resolved,
            "unresolvable": unresolvable,
            "pending_left": pending_horizons,
            "stopped": stopped,
            "fetch_failures": fetch_failures,
            "skipped_duplicate": skipped_duplicate,
        }

    def _audit_single(
        self, mode: str, verdict: Dict[str, Any], horizon: int,
        now_dt: datetime, now_iso: str,
        detail_memo: Optional[Dict[str, Any]] = None,
        ohlcv_memo: Optional[Dict[Any, Any]] = None,
    ) -> Dict[str, Any]:
        receipt_id = verdict["receipt_id"]
        pool_address = verdict["pool"]["address"]
        fetched_at = parse_iso_utc(verdict["fetched_at_utc"])
        due_dt = fetched_at + timedelta(hours=horizon)

        price_at_receipt = verdict.get("market", {}).get("price_usd")
        reserve_at_receipt = verdict.get("market", {}).get("reserve_usd")
        probability = verdict.get("event", {}).get("probability", {}).get(str(horizon))

        aggregate, limit = self.AUDIT_BARS[horizon]
        # before_timestamp = unix(due) + one bar: a late audit still reads
        # exactly the promised window, not "the last N bars".
        before_timestamp = int(due_dt.timestamp()) + aggregate * 60

        ohlcv_key = (pool_address, aggregate, limit, before_timestamp)
        if ohlcv_memo is not None and ohlcv_key in ohlcv_memo:
            ohlcv_payload = ohlcv_memo[ohlcv_key]
        else:
            ohlcv_payload, _, _ = self.adapter.fetch_ohlcv(
                mode, self.config.network, pool_address, aggregate, limit, before_timestamp, now=now_dt
            )
            if ohlcv_memo is not None:
                ohlcv_memo[ohlcv_key] = ohlcv_payload
        ohlcv_data = ohlcv_payload.get("data") if isinstance(ohlcv_payload, dict) else None
        bars = (ohlcv_data.get("attributes", {}).get("ohlcv_list") or []) if isinstance(ohlcv_data, dict) else []

        # The first partial bar is dropped on purpose: its low may predate
        # the receipt, and counting it would flatter NOPE verdicts. We may
        # miss a dip inside it; the bias runs against us, the right way.
        window_start = int(fetched_at.timestamp())
        window_end = int(due_dt.timestamp())
        valid_bars = [b for b in bars if window_start <= b[0] < window_end]
        valid_bars.sort(key=lambda b: b[0])
        min_low = min((b[3] for b in valid_bars), default=None)

        if detail_memo is not None and pool_address in detail_memo:
            memo = detail_memo[pool_address]
            if isinstance(memo, Exception):
                raise memo
            pool_detail, reserve_read_at_dt = memo
        else:
            try:
                pool_detail, _, _ = self.adapter.fetch_pool_detail(mode, self.config.network, pool_address, now=now_dt)
            except FetchError as exc:
                if detail_memo is not None and exc.status == 404:
                    detail_memo[pool_address] = exc
                raise
            reserve_read_at_dt = self._clock()
            if detail_memo is not None:
                detail_memo[pool_address] = (pool_detail, reserve_read_at_dt)
        data_node = pool_detail.get("data") if isinstance(pool_detail, dict) else None
        if isinstance(data_node, dict):
            attributes = data_node.get("attributes") or {}
            reserve_at_audit = Heuristic.to_float(attributes.get("reserve_in_usd"))
            price_at_check = Heuristic.to_float(attributes.get("base_token_price_usd"))
            pool_gone = bool(pool_detail.get("errors"))
        else:
            reserve_at_audit = None
            price_at_check = None
            pool_gone = bool(pool_detail.get("errors")) if isinstance(pool_detail, dict) else False

        outcome: Optional[bool]
        status = "resolved"
        reason: Optional[str] = None

        price_halved = min_low is not None and price_at_receipt is not None and min_low <= 0.5 * price_at_receipt
        reserve_halved = (
            reserve_at_audit is not None
            and reserve_at_receipt is not None
            and reserve_at_audit <= 0.5 * reserve_at_receipt
        )

        if price_halved or reserve_halved:
            outcome = True
        elif valid_bars and not pool_gone:
            outcome = False
        else:
            # No price path observed and no halving seen: unresolvable.
            outcome = None
            status = "unresolvable"
            if pool_gone:
                reason = "pool detail 404/gone: a vanished pool is suspicious, not a win"
            elif not valid_bars:
                reason = "no OHLCV bars in window: the price path was not observed"
            else:
                reason = "data missing"

        brier: Optional[float] = None
        if outcome is not None and probability is not None:
            brier = round((probability - (1 if outcome else 0)) ** 2, 4)

        price_drop_pct = None
        if price_at_receipt and min_low is not None:
            price_drop_pct = round((price_at_receipt - min_low) / price_at_receipt * 100, 2)
        reserve_drop_pct = None
        if reserve_at_receipt and reserve_at_audit is not None:
            reserve_drop_pct = round((reserve_at_receipt - reserve_at_audit) / reserve_at_receipt * 100, 2)

        evidence: Dict[str, Any] = {
            "price_at_receipt": price_at_receipt,
            "min_low_in_window": min_low,
            "price_drop_pct": price_drop_pct,
            "reserve_at_receipt": reserve_at_receipt,
            "reserve_at_audit": reserve_at_audit,
            "reserve_drop_pct": reserve_drop_pct,
            "ohlcv_bars": len(valid_bars),
            # When the reserve was actually read; the lag is measured from
            # here, not from the batch/run start.
            "reserve_read_at_utc": utc_now_iso(reserve_read_at_dt),
            # How late this audit ran. The price path is window-pinned, but
            # the reserve leg is a point-in-time reading at audit time: a
            # halving that happened AFTER the horizon can be counted inside
            # it when this number is large. Recorded so the bias is measurable,
            # not hidden.
            "audit_lag_minutes": round((now_dt - due_dt).total_seconds() / 60, 1),
        }
        if pool_gone:
            evidence["pool_gone"] = True
        # Paper wallets derive their exit from the ledger; the closing price
        # is part of the evidence, not a hidden extra record. price_at_audit
        # is window-exact (last in-window bar close); price_at_check is the
        # pool-detail price at audit run time, labelled for what it is.
        evidence["price_at_audit"] = (valid_bars[-1][4] if valid_bars else None)
        evidence["price_at_check"] = price_at_check
        endpoints = [
            f"/networks/{self.config.network}/pools/{pool_address}/ohlcv/minute",
            f"/networks/{self.config.network}/pools/{pool_address}",
        ]
        evidence["source_endpoints"] = endpoints

        return {
            "type": "audit",
            "recorded_at_utc": now_iso,
            "receipt_id": receipt_id,
            "pool_address": pool_address,
            "horizon_hours": horizon,
            "due_at_utc": utc_now_iso(due_dt),
            "audited_at_utc": now_iso,
            "probability": probability,
            "outcome": outcome,
            "status": status,
            "reason": reason,
            "evidence": evidence,
            "brier": brier,
            # Lag from the reserve read, not from the batch/run start: a
            # late run that reads the reserve late is exactly the bias.
            "audit_lag_minutes": round((reserve_read_at_dt - due_dt).total_seconds() / 60, 1),
        }

    def _unresolvable_audit(
        self,
        mode: str,
        verdict: Dict[str, Any],
        horizon: int,
        now_dt: datetime,
        now_iso: str,
        reason: str,
        pool_gone: bool = False,
    ) -> Dict[str, Any]:
        """The audit record for a horizon we could not resolve (pool 404)."""
        receipt_id = verdict["receipt_id"]
        pool_address = verdict["pool"]["address"]
        fetched_at = parse_iso_utc(verdict["fetched_at_utc"])
        due_dt = fetched_at + timedelta(hours=horizon)
        probability = verdict.get("event", {}).get("probability", {}).get(str(horizon))
        return {
            "type": "audit",
            "recorded_at_utc": now_iso,
            "receipt_id": receipt_id,
            "pool_address": pool_address,
            "horizon_hours": horizon,
            "due_at_utc": utc_now_iso(due_dt),
            "audited_at_utc": now_iso,
            "probability": probability,
            "outcome": None,
            "status": "unresolvable",
            "reason": reason,
            "evidence": {
                "price_at_receipt": verdict.get("market", {}).get("price_usd"),
                "min_low_in_window": None,
                "price_drop_pct": None,
                "reserve_at_receipt": verdict.get("market", {}).get("reserve_usd"),
                "reserve_at_audit": None,
                "reserve_drop_pct": None,
                "ohlcv_bars": 0,
                "reserve_read_at_utc": None,
                "reserve_read_basis": "pool_detail_404",
                "pool_gone": pool_gone,
                "source_endpoints": [
                    f"/networks/{self.config.network}/pools/{pool_address}/ohlcv/minute",
                    f"/networks/{self.config.network}/pools/{pool_address}",
                ],
            },
            "brier": None,
            # No reserve read on this path (the detail call 404'd); the
            # field is present so terminal records stay uniform, and the
            # lag is measured to the run, with the basis labelled above.
            "audit_lag_minutes": round((now_dt - due_dt).total_seconds() / 60, 1),
        }
