"""Shared offline fixtures for the Nope test suite.

Everything here is a JSON:API-shaped pool dict, realistic string numbers
and nulls. No test in this suite touches the network; transports are
fakes, clocks are in-memory, and the ledger lives in a temp directory.
"""

from datetime import datetime, timedelta, timezone

NOW = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)
NOW_ISO = "2026-12-11T12:00:00Z"

WINDOWS = ("m5", "m15", "m30", "h1", "h6", "h24")


def make_pool(
    address="POOL_ADDR_1",
    name="TEST / SOL",
    price="0.00123",
    reserve="4120",
    fdv="612000",
    market_cap=None,
    age_hours=0.5,
    volume=None,
    change=None,
    transactions=None,
    created_at=None,
    network="solana",
):
    """One JSON:API pool item. Omitted windows/states stay None-like."""
    if created_at is None:
        created_at = NOW - timedelta(hours=age_hours) if age_hours is not None else None
    iso_created = created_at.isoformat().replace("+00:00", "Z") if created_at is not None else None
    volume = volume or {}
    change = change or {}
    transactions = transactions or {}
    return {
        "id": f"{network}_{address}",
        "type": "pool",
        "attributes": {
            "address": address,
            "name": name,
            "pool_created_at": iso_created,
            "base_token_price_usd": price,
            "reserve_in_usd": reserve,
            "fdv_usd": fdv,
            "market_cap_usd": market_cap,
            "volume_usd": {w: volume.get(w) for w in WINDOWS},
            "price_change_percentage": {w: change.get(w) for w in WINDOWS},
            "transactions": transactions,
        },
        "relationships": {
            "base_token": {"data": {"id": f"{network}_TOK1", "type": "token"}},
            "quote_token": {"data": {"id": f"{network}_SOL", "type": "token"}},
            "dex": {"data": {"id": f"{network}_RAYDIUM", "type": "dex"}},
        },
    }


def tx_window(buys=0, sells=0, buyers=None, sellers=None, unique=None):
    w = {"buys": buys, "sells": sells, "buyers": buyers, "sellers": sellers, "unique_traders": unique}
    return w


def doomed_pool(address="DOOMED_POOL"):
    """Thin, young, churned, concentrated, selling — a clearly NOPE pool."""
    return make_pool(
        address=address,
        reserve="1500",
        fdv="200000",
        age_hours=0.5,
        volume={"m5": "1000", "m15": "3000", "m30": "5000", "h1": "10000", "h6": "50000", "h24": "100000"},
        change={"m5": "5", "m15": "10", "m30": "20", "h1": "-30", "h6": "80", "h24": "500"},
        transactions={
            "m5": tx_window(10, 5, 10, 5, 12),
            "m15": tx_window(20, 10, 20, 10, 25),
            "m30": tx_window(30, 15, 30, 15, 40),
            "h1": tx_window(50, 40, 50, 40, 60),
            "h6": tx_window(200, 150, 200, 150, 180),
            "h24": tx_window(100, 400, 100, 400, 20),
        },
    )


def calm_pool(address="CALM_POOL"):
    """Deep, old, quiet — a PAPER pool."""
    return make_pool(
        address=address,
        reserve="1000000",
        fdv="5000000",
        age_hours=200,
        volume={"m5": "100", "m15": "300", "m30": "500", "h1": "1000", "h6": "3000", "h24": "5000"},
        change={"m5": "0.5", "m15": "1", "m30": "1", "h1": "2", "h6": "3", "h24": "5"},
        transactions={
            "m5": tx_window(2, 1, 2, 1, 4),
            "m15": tx_window(5, 3, 5, 3, 8),
            "m30": tx_window(8, 5, 8, 5, 12),
            "h1": tx_window(20, 15, 20, 15, 35),
            "h6": tx_window(100, 80, 100, 80, 160),
            "h24": tx_window(300, 250, 300, 250, 400),
        },
    )


def watch_pool(address="WATCH_POOL"):
    """Lands in the 35-54 WATCH band (computed against the component bands)."""
    return make_pool(
        address=address,
        reserve="30000",
        fdv="500000",
        age_hours=40,
        volume={"m5": "500", "m15": "1500", "m30": "3000", "h1": "10000", "h6": "30000", "h24": "200000"},
        change={"m5": "1", "m15": "2", "m30": "3", "h1": "4", "h6": "8", "h24": "60"},
        transactions={
            "m5": tx_window(10, 5, 10, 5, 15),
            "m15": tx_window(20, 10, 20, 10, 28),
            "m30": tx_window(30, 15, 30, 15, 42),
            "h1": tx_window(30, 25, 30, 25, 52),
            "h6": tx_window(150, 120, 150, 120, 220),
            "h24": tx_window(300, 250, 300, 250, 120),
        },
    )


def empty_pool(address="EMPTY_POOL"):
    """Everything missing beyond address/price/reserve: must not crash."""
    return make_pool(
        address=address,
        reserve="8000",
        fdv=None,
        volume={},
        change={},
        transactions={},
        age_hours=None,
        created_at=None,
    )


def pools_payload(*pools):
    return {"data": list(pools), "included": []}


def ohlcv_payload(bars):
    return {"data": {"id": "x", "type": "ohlcv", "attributes": {"ohlcv_list": bars}}}


def pool_detail_payload(address="POOL", reserve=None, gone=False):
    if gone:
        return {"data": None, "errors": [{"status": "404", "title": "pool not found"}]}
    return {"data": {"id": f"solana_{address}", "type": "pool",
                     "attributes": {"address": address, "reserve_in_usd": reserve}}}
