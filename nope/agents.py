"""The league: three Skeptics, character from published parameters only.

Same CoinGecko data, same event definition, same Auditor. What differs is
weights, thresholds, probability shift, and paper position size — every
number below is published in data.json methodology, so a judge can recompute
any receipt by hand. No LLM personalities anywhere.

Paper wallets are derived deterministically from the ledger (receipts +
audits). There is no balance file to edit: replay the same ledger and every
balance reproduces to the cent. Paper only — no wallet, no signing, no funds,
no profit claims, and losing agents stay on the board.
"""

from typing import Any, Dict, List, Optional

COMPONENT_IDS = ("thin_reserve", "reserve_vs_fdv", "churn", "young_pool",
                 "trader_concentration", "sell_pressure",
                 "momentum_exhaustion", "exit_cost")

AGENTS: List[Dict[str, Any]] = [
    {"agent_id": "miser", "name": "The Miser",
     "tagline": "Assumes the floor is decorative.",
     "weights": dict(zip(COMPONENT_IDS, (20, 12, 14, 10, 12, 10, 10, 12))),
     "thresholds": {"NOPE": 40, "WATCH": 25},
     "probability": {"base": 0.10, "per_point": 0.0085},
     "paper_position_usd": 25, "max_concurrent": 10, "hard_rules": []},
    {"agent_id": "doorman", "name": "The Doorman",
     "tagline": "Checks the exit before the entrance.",
     "weights": dict(zip(COMPONENT_IDS, (26, 16, 16, 6, 6, 4, 2, 24))),
     "thresholds": {"NOPE": 55, "WATCH": 35},
     "probability": {"base": 0.04, "per_point": 0.008},
     "paper_position_usd": 50, "max_concurrent": 10,
     "hard_rules": ["$500 exit impact >= 12% can never be PAPER (floor WATCH)",
                    "$500 exit impact >= 25% is NOPE outright"]},
    {"agent_id": "chaser", "name": "The Chaser",
     "tagline": "Believes momentum, keeps the receipts anyway.",
     "weights": dict(zip(COMPONENT_IDS, (8, 6, 10, 6, 18, 16, 26, 10))),
     "thresholds": {"NOPE": 70, "WATCH": 50},
     "probability": {"base": 0.02, "per_point": 0.006},
     "paper_position_usd": 50, "max_concurrent": 10, "hard_rules": []},
]
AGENT_BY_ID = {a["agent_id"]: a for a in AGENTS}
PAPER_START_USD = 1000.0
FEE = 0.01  # each side, labelled estimate


def agent_components(agent, core_components):
    """Rescale core-scored components to this agent's published weights.
    Evidence strings are identical: same market numbers, different fears."""
    out = {}
    for cid in COMPONENT_IDS:
        core = core_components[cid]
        amax = agent["weights"][cid]
        points = round(core["points"] / core["max_points"] * amax, 1) if core["max_points"] else 0.0
        out[cid] = {"id": cid, "label": core["label"], "points": points,
                    "max_points": amax, "evidence": core["evidence"],
                    "fired": points >= round(amax * 0.35)}
    return out


def agent_verdict(agent, risk, derived):
    """(verdict, hard_rule|None). The Doorman's exit rule is published and
    the receipt says when it fired."""
    t = agent["thresholds"]
    verdict = "NOPE" if risk >= t["NOPE"] else "WATCH" if risk >= t["WATCH"] else "PAPER"
    hard = None
    if agent["agent_id"] == "doorman":
        impact = ((derived.get("exit_cost") or {}).get("500") or {}).get("impact_pct")
        if impact is not None and impact >= 25 and verdict != "NOPE":
            verdict, hard = "NOPE", {"rule": agent["hard_rules"][1], "exit_impact_500_pct": impact}
        elif impact is not None and impact >= 12 and verdict == "PAPER":
            verdict, hard = "WATCH", {"rule": agent["hard_rules"][0], "exit_impact_500_pct": impact}
    return verdict, hard


def agent_probabilities(agent, risk):
    p24 = agent["probability"]["base"] + agent["probability"]["per_point"] * risk
    probs = {}
    for h, exp in ((1, 0.35), (6, 0.65), (24, 1.0)):
        probs[str(h)] = round(min(max(1.0 - (1.0 - p24) ** exp, 0.02), 0.95), 4)
    probs["6"] = max(probs["6"], probs["1"])
    probs["24"] = max(probs["24"], probs["6"])
    return probs


def parameters(agent):
    p = agent["probability"]
    return {"weights": agent["weights"], "thresholds": agent["thresholds"],
            "probability_mapping": (f"p24 = {p['base']} + {p['per_point']} * risk_points, "
                "hazard exponents 0.35|0.65|1.0 for 1h|6h|24h, clamped 0.02..0.95"),
            "paper_position_usd": agent["paper_position_usd"],
            "max_concurrent": agent["max_concurrent"], "hard_rules": agent["hard_rules"]}


def _closing_audit(audits):
    """Exit rule, written before results: 6h if the collapse already fired
    by then, else 24h if resolved. Unresolvable 24h stays open, flagged."""
    a6, a24 = audits.get("6"), audits.get("24")
    if a6 and a6.get("outcome") is True:
        return a6
    if a24 and a24.get("outcome") is not None:
        return a24
    return None


def paper_wallet(agent, verdicts, audit_map):
    """Deterministic replay. Opens at fetched_at, closes at the closing
    audit's audited_at, processed in time order so freed cash is real.
    Slippage is a constant-product estimate, labelled as such in methodology:
    slip = size / (reserve/2 + size); fee 1% each side."""
    size = float(agent["paper_position_usd"])
    papers = [v for v in verdicts if v.get("agent_id") == agent["agent_id"]
              and v.get("verdict") == "PAPER"]
    events = []
    for v in papers:
        events.append((v.get("fetched_at_utc") or "", 1, v, None))
        close = _closing_audit(audit_map.get(v["receipt_id"], {}))
        if close:
            events.append((close.get("audited_at_utc") or "", 0, v, close))
    events.sort(key=lambda e: (e[0], e[1]))  # closes before opens at same instant
    cash, open_pos, positions = PAPER_START_USD, {}, {}
    for _when, kind, v, close in events:
        rid = v["receipt_id"]
        if kind == 1:  # open
            base = {"receipt_id": rid, "pool_name": v.get("pool", {}).get("name"),
                    "pool_address": v.get("pool", {}).get("address"),
                    "opened_at_utc": v.get("fetched_at_utc"), "size_usd": size,
                    "price_at_receipt": v.get("market", {}).get("price_usd")}
            if len(open_pos) >= agent["max_concurrent"]:
                positions[rid] = {**base, "status": "skipped", "skip_reason": "max_concurrent"}
            elif cash < size:
                positions[rid] = {**base, "status": "skipped", "skip_reason": "insufficient_cash"}
            elif not base["price_at_receipt"]:
                positions[rid] = {**base, "status": "skipped", "skip_reason": "no_price"}
            else:
                reserve = v.get("market", {}).get("reserve_usd") or 0
                slip = size / (reserve / 2 + size) if reserve else 0.5
                # Accounting arithmetic corrected 11 Dec 2026 (see README):
                # fee and slippage compound, they do not add. The additive
                # form went negative when slippage approached 1.
                units = size * (1 - slip) * (1 - FEE) / base["price_at_receipt"]
                cash -= size
                pos = {**base, "status": "open", "units": units,
                       "slippage_in_pct": round(slip * 100, 3), "fee_pct_each_side": 1.0}
                open_pos[rid] = positions[rid] = pos
        elif rid in open_pos:  # close
            pos = open_pos.pop(rid)
            ev = close.get("evidence") or {}
            price_out = ev.get("price_at_audit") or ev.get("price_at_check")
            if not price_out:
                open_pos[rid] = pos
                pos["status"] = "stuck_unresolvable"
                continue
            gross = pos["units"] * price_out
            reserve = ev.get("reserve_at_audit") or v.get("market", {}).get("reserve_usd") or 0
            slip = gross / (reserve / 2 + gross) if reserve else 0.5
            # Same 11 Dec correction as entry: a drained pool can pay
            # roughly zero, never a negative amount.
            proceeds = max(0.0, gross * (1 - slip) * (1 - FEE))
            cash += proceeds
            pos.update(status="closed", closed_at_utc=close.get("audited_at_utc"),
                       close_horizon_hours=close.get("horizon_hours"),
                       price_out=price_out, proceeds_usd=round(proceeds, 2),
                       pnl_usd=round(proceeds - size, 2),
                       slippage_out_pct=round(slip * 100, 3))
    equity = cash
    for rid, pos in open_pos.items():
        audits = audit_map.get(rid, {})
        if (audits.get("24") or {}).get("status") == "unresolvable" and pos["status"] == "open":
            pos["status"] = "stuck_unresolvable"
        mark, source = None, "cost_no_audit_yet"
        for h in ("24", "6", "1"):
            ev = (audits.get(h) or {}).get("evidence") or {}
            price = ev.get("price_at_audit") or ev.get("price_at_check")
            if price:
                mark, source = pos["units"] * price, f"audit_{h}h_observation"
                break
        pos["mark_usd"] = round(mark if mark is not None else size, 2)
        pos["mark_source"] = source  # never live-priced silently
        equity += pos["mark_usd"]
    plist = sorted(positions.values(), key=lambda p: p.get("opened_at_utc") or "")
    closed = [p for p in plist if p["status"] == "closed"]
    return {"start_usd": PAPER_START_USD, "cash_usd": round(cash, 2),
            "open_positions": len(open_pos), "closed_positions": len(closed),
            "skipped_positions": len([p for p in plist if p["status"] == "skipped"]),
            "realised_pnl_usd": round(sum(p["pnl_usd"] for p in closed), 2),
            "equity_usd": round(equity, 2), "positions": plist,
            "note": "Paper only. Derived from the ledger; no balance file. "
                    "Fees 1%/side + estimated constant-product slippage."}
