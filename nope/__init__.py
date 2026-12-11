"""Nope — every agent here says buy. This one keeps receipts of every no.

An autonomous agent crew (Scout -> Skeptic -> Auditor) that pre-registers
NOPE / WATCH / PAPER verdicts on Solana long-tail pools from CoinGecko /
GeckoTerminal data, hash-chains them so they cannot be quietly edited, then
audits its own receipts against OHLCV and publishes Brier score, calibration
and its biggest misses.

Heuristic, not ML. PAPER never means "buy".
"""

__version__ = "0.1.0"

# Locked wording from CONTRACT.md — one constant used everywhere.
EVENT_DEFINITION = (
    "Within the horizon, the pool's price (OHLCV low) or its reserve falls "
    "at least 50% from the value on this receipt."
)

ATTRIBUTION = "Data: CoinGecko / GeckoTerminal"

MODEL_NAME = "nope-heuristic"
MODEL_VERSION = "v0"
MODEL_KIND = "transparent heuristic, not ML"
