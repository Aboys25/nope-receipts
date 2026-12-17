"""The Skeptic: transparent rules, real numbers, no ML.

A pool is scored on eight published components. Every component always
appears on a receipt, fired or not, with an evidence string that carries
the actual market numbers — the receipt's voice is dry and specific, and
the numbers must be checkable against the market block of the same
receipt.

Probabilities are a prior, not a measurement: a documented monotone
mapping from risk points to horizon, calibrated in public as audits
resolve. The methodology block below is the single source of truth for
component ids, labels, max points, and bands, so receipts and the site
can never drift apart.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import EVENT_DEFINITION, MODEL_KIND, MODEL_NAME, MODEL_VERSION
from .adapter import parse_iso_utc, utc_now_iso


def _fmt_usd(value: Optional[float]) -> str:
    if value is None:
        return "$0"
    return f"${value:,.0f}"


def _fmt_num(value: Optional[float], digits: int = 1) -> str:
    if value is None:
        return "n/a"
    return f"{value:.{digits}f}"


def _fmt_int(value: Optional[int]) -> str:
    if value is None:
        return "0"
    return f"{value:,}"


def _window_str(window: Optional[Dict[str, Any]]) -> str:
    """Human-readable transaction window; None counts as zero."""
    if not window:
        return {"buys": 0, "sells": 0, "buyers": 0, "sellers": 0, "unique_traders": 0}
    return {k: window.get(k) or 0 for k in ("buys", "sells", "buyers", "sellers", "unique_traders")}


# fired = points >= 35% of max, rounded to whole points (documented rule).
FIRED_FRACTION = 0.35


def _fired(points: int, max_points: int) -> bool:
    return points >= round(max_points * FIRED_FRACTION)


# -- the single shared component spec -----------------------------------
# Receipts, the methodology on the site, and the labels all come from
# this table; ids, labels, and max points cannot drift apart.

COMPONENT_SPEC: List[Dict[str, Any]] = [
    {
        "id": "thin_reserve",
        "label": "Thin reserve",
        "max_points": 20,
        "what_it_measures": "How much liquidity stands behind the pool.",
        "why": "Thin reserves mean small orders move the price; exits are slippage.",
        "bands": "reserve <2k:20, <5k:17, <15k:13, <50k:8, <150k:4, <500k:2, else 0",
    },
    {
        "id": "reserve_vs_fdv",
        "label": "Reserve vs FDV",
        "max_points": 12,
        "what_it_measures": "Liquidity relative to fully-diluted valuation.",
        "why": "A tiny reserve behind a huge FDV is a dump waiting to happen.",
        "bands": "ratio <0.01:12, <0.03:10, <0.07:7, <0.15:4, <0.30:2, else 0; FDV unknown: 4",
    },
    {
        "id": "churn",
        "label": "Churn",
        "max_points": 14,
        "what_it_measures": "Volume flowing through per unit of reserve.",
        "why": "Extreme churn signals panic, snipers, or wash trading.",
        "bands": "churn_h24 >30:14, >15:12, >8:9, >4:6, >2:3, >1:1, else 0",
    },
    {
        "id": "young_pool",
        "label": "Young pool",
        "max_points": 10,
        "what_it_measures": "How long the pool has existed.",
        "why": "New pools are untested; liquidity providers can leave at any moment.",
        "bands": "age <1h:10, <3h:8, <6h:6, <24h:4, <72h:2, else 0; age unknown: 5",
    },
    {
        "id": "trader_concentration",
        "label": "Trader concentration",
        "max_points": 12,
        "what_it_measures": "Transactions per unique trader in the last 24h.",
        "why": "When a few wallets dominate, one exit can take the pool down.",
        "bands": (
            "txns/unique h24 >8:12, >5:9, >3.5:6, >2.5:3, >1.8:1, else 0; "
            "+4 if unique<25, +2 if unique<100, cap 12; no h24 trades: 6; "
            "trades but unique unknown: 9"
        ),
    },
    {
        "id": "sell_pressure",
        "label": "Sell pressure",
        "max_points": 10,
        "what_it_measures": "Share of the last hour's trades that are sells.",
        "why": "Sustained sell pressure is the crowd leaving; the pool may keep falling.",
        "bands": "sell share h1 >=0.65:10, >=0.58:7, >=0.53:4, >=0.50:2, else 0; no h1 trades: 5",
    },
    {
        "id": "momentum_exhaustion",
        "label": "Momentum exhaustion",
        "max_points": 10,
        "what_it_measures": "A hard 24h pump with the last hour rolling over.",
        "why": "Memecoins that pump 300% and lose 20% in an hour often keep falling.",
        "bands": (
            "pump h24 >=300%:5, >=100%:4, >=50%:2, >=25%:1; rollover h1 <=-20%:5, "
            "<=-10%:4, <0:3, m30<0:2; rollover halved with no pump; freefall h1<=-25%: min 8; cap 10"
        ),
    },
    {
        "id": "exit_cost",
        "label": "Exit cost",
        "max_points": 12,
        "what_it_measures": "Estimated price impact of selling $500 out of this pool.",
        "why": "High exit cost traps holders: getting out crashes the price.",
        "bands": "$500 impact >=25%:12, >=12%:10, >=6%:7, >=3%:4, >=1.5%:2, >=0.75%:1, else 0",
    },
]

COMPONENT_MAX = {c["id"]: c["max_points"] for c in COMPONENT_SPEC}
COMPONENT_LABEL = {c["id"]: c["label"] for c in COMPONENT_SPEC}

# The verdict path is deterministic; PAPER means "worth paper tracking",
# never "buy".
VERDICT_THRESHOLDS = {"NOPE": 55, "WATCH": 35}


class Heuristic:
    """Scoring, verdicts, probabilities, and the methodology payload."""

    # -- tolerant coercion ---------------------------------------------

    @staticmethod
    def to_float(value: Any) -> Optional[float]:
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (ValueError, TypeError):
            return None

    @staticmethod
    def to_int(value: Any) -> Optional[int]:
        if value is None or value == "":
            return None
        try:
            return int(float(value))
        except (ValueError, TypeError):
            return None

    # -- normalisation ---------------------------------------------------

    @staticmethod
    def strip_network_prefix(value: Optional[str], network: str) -> Optional[str]:
        """Keep the relationship id minus a leading {network}_ prefix, if present."""
        if not value:
            return value
        prefix = f"{network}_"
        if value.startswith(prefix):
            return value[len(prefix):]
        return value

    @classmethod
    def normalize_pool(
        cls, pool_data: Dict[str, Any], network: str, now: Optional[datetime] = None
    ) -> Optional[Dict[str, Any]]:
        """Normalise one JSON:API pool item; None if the pool is unusable.

        The Scout skip rule lives here: no address, no positive price, or
        no positive reserve gets no receipt. Everything else is scored,
        however ugly — long-tail data is messy and the engine must never
        crash on one weird pool.
        """
        attributes = pool_data.get("attributes") or {}
        relationships = pool_data.get("relationships") or {}

        address = attributes.get("address")
        if not address:
            return None
        price_usd = cls.to_float(attributes.get("base_token_price_usd"))
        if price_usd is None or price_usd <= 0:
            return None
        reserve_usd = cls.to_float(attributes.get("reserve_in_usd"))
        if reserve_usd is None or reserve_usd <= 0:
            return None

        pool_created_at = attributes.get("pool_created_at")
        pool_age_hours: Optional[float] = None
        if pool_created_at:
            try:
                age = (now or datetime.now(timezone.utc)) - parse_iso_utc(pool_created_at)
                pool_age_hours = max(age.total_seconds() / 3600.0, 0.0)
            except (ValueError, TypeError, OverflowError):
                pool_age_hours = None  # unknown age, not a crash

        windows = ("m5", "m15", "m30", "h1", "h6", "h24")
        volume_raw = attributes.get("volume_usd") or {}
        change_raw = attributes.get("price_change_percentage") or {}
        tx_raw = attributes.get("transactions") or {}

        volume_usd = {w: cls.to_float(volume_raw.get(w)) for w in windows}
        price_change_percentage = {w: cls.to_float(change_raw.get(w)) for w in windows}
        transactions = {
            w: {
                "buys": cls.to_int((tx_raw.get(w) or {}).get("buys")) or 0,
                "sells": cls.to_int((tx_raw.get(w) or {}).get("sells")) or 0,
                "buyers": cls.to_int((tx_raw.get(w) or {}).get("buyers")) or 0,
                "sellers": cls.to_int((tx_raw.get(w) or {}).get("sellers")) or 0,
                # Missing counts default to 0 at normalisation; a None
                # unique_traders means "unknown", which components handle
                # differently from 0.
                "unique_traders": cls.to_int((tx_raw.get(w) or {}).get("unique_traders")),
            }
            for w in windows
        }

        def rel_id(kind: str) -> Optional[str]:
            data = (relationships.get(kind) or {}).get("data") or {}
            return data.get("id")

        return {
            "address": address,
            "name": attributes.get("name") or f"pool {address}",
            "dex_id": cls.strip_network_prefix(rel_id("dex"), network),
            "base_token_id": cls.strip_network_prefix(rel_id("base_token"), network),
            "quote_token_id": cls.strip_network_prefix(rel_id("quote_token"), network),
            "pool_created_at": pool_created_at,
            "source_list": "trending",  # the Scout overwrites this
            "url": f"https://www.geckoterminal.com/{network}/pools/{address}",
            "price_usd": price_usd,
            "reserve_usd": reserve_usd,
            "fdv_usd": cls.to_float(attributes.get("fdv_usd")),
            "market_cap_usd": cls.to_float(attributes.get("market_cap_usd")),
            "pool_age_hours": pool_age_hours,
            "volume_usd": volume_usd,
            "price_change_percentage": price_change_percentage,
            "transactions": transactions,
        }

    # -- derived metrics ---------------------------------------------------

    @staticmethod
    def exit_cost(reserve_usd: float, size_usd: int) -> Dict[str, float]:
        """Constant-product estimate: one side of the pool is about R/2."""
        half = reserve_usd / 2.0 + size_usd
        impact_pct = 100.0 * size_usd / half
        est_loss_usd = size_usd * size_usd / half
        return {"impact_pct": round(impact_pct, 4), "est_loss_usd": round(est_loss_usd, 4)}

    @staticmethod
    def calculate_derived_metrics(pool: Dict[str, Any]) -> Dict[str, Any]:
        reserve = pool["reserve_usd"]
        fdv = pool["fdv_usd"]
        vol = pool["volume_usd"]
        tx = pool["transactions"]

        reserve_to_fdv: Optional[float] = None
        if fdv and fdv > 0:
            reserve_to_fdv = reserve / fdv

        churn_h24: Optional[float] = None
        if vol.get("h24") is not None:  # 0.0 is a real, quiet number
            churn_h24 = vol["h24"] / reserve

        churn_h1: Optional[float] = None
        if vol.get("h1") is not None:
            churn_h1 = vol["h1"] / reserve

        h24 = _window_str(tx.get("h24"))
        h24_txns = h24["buys"] + h24["sells"]
        trader_concentration_h24: Optional[float] = None
        if h24_txns > 0 and h24["unique_traders"]:
            trader_concentration_h24 = h24_txns / h24["unique_traders"]

        h1 = _window_str(tx.get("h1"))
        h1_txns = h1["buys"] + h1["sells"]
        buy_sell_ratio_h1: Optional[float] = None
        if h1_txns > 0 and h1["sells"] > 0:
            buy_sell_ratio_h1 = h1["buys"] / h1["sells"]
        sell_pressure_h1: Optional[float] = None
        if h1_txns > 0:
            sell_pressure_h1 = h1["sells"] / h1_txns

        return {
            "reserve_to_fdv": reserve_to_fdv,
            "churn_h24": churn_h24,
            "churn_h1": churn_h1,
            "trader_concentration_h24": trader_concentration_h24,
            "buy_sell_ratio_h1": buy_sell_ratio_h1,
            "sell_pressure_h1": sell_pressure_h1,
            "exit_cost": {
                "100": Heuristic.exit_cost(reserve, 100),
                "500": Heuristic.exit_cost(reserve, 500),
                "1000": Heuristic.exit_cost(reserve, 1000),
            },
            "exit_cost_note": (
                "constant-product estimate from total reserve; ignores fees, "
                "concentrated-liquidity ranges, bonding curves and other pools for "
                "the same token; an estimate, not a quote."
            ),
        }

    # -- components ---------------------------------------------------------

    @staticmethod
    def score_thin_reserve(pool: Dict[str, Any]) -> Tuple[int, str]:
        r = pool["reserve_usd"]
        if r < 2000:
            points = 20
        elif r < 5000:
            points = 17
        elif r < 15000:
            points = 13
        elif r < 50000:
            points = 8
        elif r < 150000:
            points = 4
        elif r < 500000:
            points = 2
        else:
            points = 0
        return points, f"{_fmt_usd(r)} of reserve behind the pool"

    @staticmethod
    def score_reserve_vs_fdv(pool: Dict[str, Any], derived: Dict[str, Any]) -> Tuple[int, str]:
        ratio = derived["reserve_to_fdv"]
        if ratio is None:
            return 4, f"{_fmt_usd(pool['reserve_usd'])} reserve; FDV unknown"
        if ratio < 0.01:
            points = 12
        elif ratio < 0.03:
            points = 10
        elif ratio < 0.07:
            points = 7
        elif ratio < 0.15:
            points = 4
        elif ratio < 0.30:
            points = 2
        else:
            points = 0
        return points, f"{_fmt_usd(pool['reserve_usd'])} reserve against {_fmt_usd(pool['fdv_usd'])} FDV ({ratio:.4f}x)"

    @staticmethod
    def score_churn(pool: Dict[str, Any], derived: Dict[str, Any]) -> Tuple[int, str]:
        churn = derived["churn_h24"]
        evidence = f"{_fmt_num(derived.get('churn_h1'))}x churn in the last hour"
        if churn is None:
            return 0, "no h24 volume; " + evidence
        if churn > 30:
            points = 14
        elif churn > 15:
            points = 12
        elif churn > 8:
            points = 9
        elif churn > 4:
            points = 6
        elif churn > 2:
            points = 3
        elif churn > 1:
            points = 1
        else:
            points = 0
        return points, f"{churn:.1f}x h24 volume turnover, {evidence}"

    @staticmethod
    def score_young_pool(pool: Dict[str, Any]) -> Tuple[int, str]:
        age = pool["pool_age_hours"]
        if age is None:
            return 5, "pool age unknown"
        if age < 1:
            points = 10
        elif age < 3:
            points = 8
        elif age < 6:
            points = 6
        elif age < 24:
            points = 4
        elif age < 72:
            points = 2
        else:
            points = 0
        # Display only, points above are the locked scoring: a newborn
        # pool must not read "0.0 hours old" on its receipt.
        if age < 1:
            minutes = int(age * 60)
            if minutes == 0:
                return points, "pool is under 1 minute old"
            if minutes == 1:
                return points, "pool is 1 minute old"
            return points, f"pool is {minutes} minutes old"
        return points, f"pool is {age:.1f} hours old"

    @staticmethod
    def score_trader_concentration(pool: Dict[str, Any], derived: Dict[str, Any]) -> Tuple[int, str]:
        tx = pool["transactions"]
        h24 = _window_str(tx.get("h24"))
        h24_txns = h24["buys"] + h24["sells"]
        if h24_txns == 0:
            # A silent pool is not a safe pool.
            return 6, "no h24 trades; a silent pool is not a safe pool"
        concentration = derived["trader_concentration_h24"]
        if concentration is None:
            return 9, f"{_fmt_int(h24_txns)} h24 trades, but unique traders unknown"
        if concentration > 8:
            points = 12
        elif concentration > 5:
            points = 9
        elif concentration > 3.5:
            points = 6
        elif concentration > 2.5:
            points = 3
        elif concentration > 1.8:
            points = 1
        else:
            points = 0
        unique = h24["unique_traders"]
        if unique is not None:
            if unique < 25:
                points += 4
            elif unique < 100:
                points += 2
            points = min(points, 12)
            evidence = f"{concentration:.1f} trades per unique trader h24 ({_fmt_int(unique)} unique)"
        else:
            evidence = f"{concentration:.1f} trades per unique trader h24, crowd unknown"
        return points, evidence

    @staticmethod
    def score_sell_pressure(pool: Dict[str, Any], derived: Dict[str, Any]) -> Tuple[int, str]:
        pressure = derived["sell_pressure_h1"]
        if pressure is None:
            return 5, "no h1 trades; sell pressure unknown"
        if pressure >= 0.65:
            points = 10
        elif pressure >= 0.58:
            points = 7
        elif pressure >= 0.53:
            points = 4
        elif pressure >= 0.50:
            points = 2
        else:
            points = 0
        return points, f"{pressure:.0%} of last hour's trades were sells"

    @staticmethod
    def score_momentum_exhaustion(pool: Dict[str, Any]) -> Tuple[int, str]:
        change = pool["price_change_percentage"]
        h24_change = change.get("h24")
        h1_change = change.get("h1")
        m30_change = change.get("m30")

        missing = [w for w, v in (("h24", h24_change), ("h1", h1_change)) if v is None]
        evidence_bits: List[str] = []
        if h24_change is not None:
            evidence_bits.append(f"{h24_change:+.1f}% over 24h")
        if h1_change is not None:
            evidence_bits.append(f"{h1_change:+.1f}% over the last hour")
        if m30_change is not None:
            evidence_bits.append(f"{m30_change:+.1f}% over 30m")
        if missing:
            evidence_bits.append(f"({', '.join(missing)} change missing, counted as 0)")

        pump_points = 0
        if h24_change is not None:
            if h24_change >= 300:
                pump_points = 5
            elif h24_change >= 100:
                pump_points = 4
            elif h24_change >= 50:
                pump_points = 2
            elif h24_change >= 25:
                pump_points = 1

        rollover_points = 0
        if h1_change is not None:
            if h1_change <= -20:
                rollover_points = 5
            elif h1_change <= -10:
                rollover_points = 4
            elif h1_change < 0:
                rollover_points = 3
            elif m30_change is not None and m30_change < 0:
                rollover_points = 2

        # Rollover only counts at full value after a real pump; with no
        # pump it is halved (floor).
        pump_happened = h24_change is not None and h24_change > 0
        total = pump_points + (rollover_points if pump_happened else rollover_points // 2)

        # Freefall: losing 25% in the last hour scores at least 8 regardless.
        if h1_change is not None and h1_change <= -25:
            total = max(total, 8)

        return min(total, 10), "; ".join(evidence_bits) or "no price changes observed"

    @staticmethod
    def score_exit_cost(pool: Dict[str, Any], derived: Dict[str, Any]) -> Tuple[int, str]:
        impact = derived["exit_cost"]["500"]["impact_pct"]
        if impact >= 25:
            points = 12
        elif impact >= 12:
            points = 10
        elif impact >= 6:
            points = 7
        elif impact >= 3:
            points = 4
        elif impact >= 1.5:
            points = 2
        elif impact >= 0.75:
            points = 1
        else:
            points = 0
        loss = derived["exit_cost"]["500"]["est_loss_usd"]
        return points, f"selling $500 would move price ~{impact:.2f}% (about ${loss:,.0f} lost)"

    _SCORERS = {
        "churn": score_churn,
        "trader_concentration": score_trader_concentration,
        "sell_pressure": score_sell_pressure,
        "exit_cost": score_exit_cost,
    }

    @classmethod
    def calculate_component_points(
        cls, pool: Dict[str, Any], derived: Dict[str, Any]
    ) -> Dict[str, Dict[str, Any]]:
        components: Dict[str, Dict[str, Any]] = {}
        for spec in COMPONENT_SPEC:
            cid = spec["id"]
            if cid == "thin_reserve":
                points, evidence = cls.score_thin_reserve(pool)
            elif cid == "reserve_vs_fdv":
                points, evidence = cls.score_reserve_vs_fdv(pool, derived)
            elif cid == "young_pool":
                points, evidence = cls.score_young_pool(pool)
            elif cid == "momentum_exhaustion":
                points, evidence = cls.score_momentum_exhaustion(pool)
            else:
                points, evidence = cls._SCORERS[cid](pool, derived)
            components[cid] = {
                "id": cid,
                "label": spec["label"],
                "points": points,
                "max_points": spec["max_points"],
                "evidence": evidence,
                "fired": _fired(points, spec["max_points"]),
            }
        return components

    @staticmethod
    def calculate_risk_points(components: Dict[str, Dict[str, Any]]) -> Tuple[int, int]:
        raw = sum(c["points"] for c in components.values())
        return raw, min(max(raw, 0), 100)

    @staticmethod
    def get_verdict(risk_points: int) -> str:
        if risk_points >= VERDICT_THRESHOLDS["NOPE"]:
            return "NOPE"
        if risk_points >= VERDICT_THRESHOLDS["WATCH"]:
            return "WATCH"
        return "PAPER"

    @staticmethod
    def get_top_reasons(components: Dict[str, Dict[str, Any]]) -> List[str]:
        """The fired components, top 4 by points, as dry sentences with numbers.

        Each reason is written from the component's own evidence string so
        the numbers are always the real market numbers, never a template.
        """
        fired = sorted(
            (c for c in components.values() if c["fired"]),
            key=lambda c: c["points"],
            reverse=True,
        )[:4]
        if not fired:
            return [
                "Nothing structural scared the Skeptic. That is not a buy signal.",
                "PAPER is worth paper tracking only; it is never a buy signal.",
            ]
        reasons = [c["evidence"] for c in fired]
        return reasons

    # -- probability: a prior, calibrated in public ------------------------

    @staticmethod
    def calculate_probability(risk_points: int, horizon_hours: int) -> float:
        p24 = 0.04 + 0.008 * risk_points
        exponent = {1: 0.35, 6: 0.65, 24: 1.0}[horizon_hours]
        p = 1.0 - (1.0 - p24) ** exponent
        return round(min(max(p, 0.02), 0.95), 4)

    @staticmethod
    def calculate_probabilities(risk_points: int) -> Dict[str, float]:
        """Monotone in horizon by construction (exponent order 0.35 < 0.65 < 1.0)."""
        probs = {
            "1": Heuristic.calculate_probability(risk_points, 1),
            "6": Heuristic.calculate_probability(risk_points, 6),
            "24": Heuristic.calculate_probability(risk_points, 24),
        }
        # Enforce monotone non-decreasing after rounding.
        probs["6"] = max(probs["6"], probs["1"])
        probs["24"] = max(probs["24"], probs["6"])
        return probs

    # -- methodology (shared with the site) --------------------------------

    @staticmethod
    def methodology_data() -> Dict[str, Any]:
        return {
            "components": [
                {k: spec[k] for k in ("id", "label", "max_points", "what_it_measures", "why", "bands")}
                for spec in COMPONENT_SPEC
            ],
            "verdict_thresholds": {
                "NOPE": "risk_points >= 55",
                "WATCH": "35 <= risk_points < 55",
                "PAPER": "risk_points < 35 (worth paper tracking, never 'buy')",
            },
            "probability_mapping": (
                "p24 = 0.04 + 0.008 * risk_points, shorter horizons via a "
                "front-loaded hazard p(h) = 1 - (1 - p24)^(0.35|0.65|1.0) for "
                "1h|6h|24h, clamped to 0.02..0.95, monotone in horizon. A prior "
                "to be calibrated in public as audits resolve, not a measurement."
            ),
            "endpoints": [
                {"path": "/networks/{network}/trending_pools", "why": "Scout: trending long-tail pools"},
                {"path": "/networks/{network}/new_pools", "why": "Scout: brand-new pools"},
                {"path": "/onchain/pools/megafilter", "why": "Keyed only: server-side slice of young, thin, actively traded pools"},
                {"path": "/networks/{network}/pools/{address}", "why": "Auditor: reserve at audit time"},
                {"path": "/networks/{network}/pools/{address}/ohlcv/minute", "why": "Auditor: the price path over the promised window"},
            ],
            "limitations": [
                "Heuristic, not ML: transparent published rules, deterministic verdict path, no LLM anywhere.",
                "Small n: Brier and calibration only improve as audits actually resolve.",
                "Reserve is observable only at audit check time, not continuously; a halving that recovered inside the window is invisible.",
                "The same point-in-time reserve reading cuts the other way when an audit runs late: a halving that happened after the horizon can be counted inside it. Audit records written after this disclosure patch carry audit_lag_minutes so this bias stays measurable; historical records were not changed, and a missing field is not evidence of zero lag.",
                "The first partial OHLCV bar is dropped: its low may predate the receipt; the bias runs against us, which is the right direction.",
                "Exit cost is a constant-product estimate; it ignores fees, concentrated-liquidity ranges, bonding curves, and other pools for the same token.",
                "One network (Solana); page-1 lists or one megafilter slice, not the whole chain.",
                "Receipts are capped per cycle so the Auditor can keep every promise keyless (<=4 calls/minute).",
                "GeckoTerminal data can lag or be wrong.",
                "Unresolvable audits are excluded from Brier and counted in the open; a vanished pool is suspicious, not a win.",
            ],
        }
