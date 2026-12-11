"""Configuration: environment, paths, budgets, and mode detection.

The mode is decided here, not in the engine or the adapter:

- No COINGECKO_API_KEY -> "keyless": GeckoTerminal base, no auth header,
  the polite 4-calls-per-minute budget is hard.
- Key present -> "demo" or "pro". COINGECKO_API_TYPE selects the base URL
  and header; it defaults to "pro" because the Superteam participant key
  is an Analyst/pro key. Owners of demo keys must set
  COINGECKO_API_TYPE=demo explicitly.

The API key lives in this object only. It is sent in request headers, and
it must never appear in URLs, logs, error messages, or reprs.
"""

import json
import os
from typing import Any, Dict, Optional


def default_root() -> str:
    """Repo root: the parent of the nope/ package directory."""
    return os.path.abspath(os.path.join(os.path.dirname(os.path.dirname(__file__))))


DEFAULT_MEGAFILTER_PARAMS: Dict[str, Any] = {
    "page": 1,
    "networks": "solana",
    "pool_created_hour_max": 24,
    "reserve_in_usd_min": 1000,
    "sort": "pool_created_at_desc",
    "include": "base_token,quote_token,dex",
}

DEFAULT_CALLS_PER_MINUTE = {"keyless": 4, "demo": 25, "pro": 120}
DEFAULT_MAX_RECEIPTS_PER_CYCLE = {"keyless": 16, "demo": 20, "pro": 20}  # pools per cycle; 3 agents receipt each
DEFAULT_AUDIT_LIMIT = {"keyless": 96, "demo": 480, "pro": 480}
DEFAULT_NETWORK = "solana"


class Config:
    """Everything the engine needs that is not in the ledger."""

    def __init__(
        self,
        root: Optional[str] = None,
        api_key: Optional[str] = None,
        api_type: Optional[str] = None,
        max_calls_per_minute: Optional[int] = None,
        max_receipts_per_cycle: Optional[int] = None,
        audit_limit: Optional[int] = None,
        megafilter_params: Optional[Dict[str, Any]] = None,
        network: Optional[str] = None,
        transport_cmd: Optional[str] = None,
    ):
        self.root = os.path.abspath(root or default_root())
        self.api_key = api_key
        self.max_calls_per_minute = max_calls_per_minute
        self.max_receipts_per_cycle = max_receipts_per_cycle
        self.audit_limit = audit_limit
        self.megafilter_params = merge_megafilter_params(megafilter_params)
        self.network = network or DEFAULT_NETWORK
        self.transport_cmd = transport_cmd or None
        if api_key and api_type is None:
            api_type = "pro"  # the participant key is Analyst/pro
        self.api_type = api_type

    # -- mode ---------------------------------------------------------

    @property
    def mode(self) -> str:
        """keyless / demo / pro. The one mode the whole run uses."""
        if not self.api_key and self.transport_cmd:
            return "pro"  # external command owns its own auth (secret manager/proxy)
        if not self.api_key:
            return "keyless"
        if self.api_type not in ("demo", "pro"):
            raise ValueError(
                f"invalid COINGECKO_API_TYPE {self.api_type!r}: use demo or pro"
            )
        return self.api_type

    # -- budgets ------------------------------------------------------

    def get_max_calls_per_minute(self, mode: Optional[str] = None) -> int:
        mode = mode or self.mode
        if self.max_calls_per_minute is not None:
            budget = self.max_calls_per_minute
        else:
            budget = 60 if (self.transport_cmd and not self.api_key) else DEFAULT_CALLS_PER_MINUTE[mode]
        # Keyless is hard: GeckoTerminal allows at most 4 calls/minute, and
        # 16s spacing stays no matter what the environment says.
        if mode == "keyless":
            budget = min(budget, 4)
        return max(budget, 1)

    def get_max_receipts_per_cycle(self, mode: Optional[str] = None) -> int:
        mode = mode or self.mode
        if self.max_receipts_per_cycle is not None:
            return self.max_receipts_per_cycle
        return DEFAULT_MAX_RECEIPTS_PER_CYCLE[mode]

    def get_audit_limit(self, mode: Optional[str] = None) -> int:
        mode = mode or self.mode
        if self.audit_limit is not None:
            return self.audit_limit
        return DEFAULT_AUDIT_LIMIT[mode]

    def ledger_path(self) -> str:
        return os.path.join(self.root, "data", "receipts.jsonl")

    def cache_dir(self) -> str:
        return os.path.join(self.root, "data", "cache")

    def site_path(self) -> str:
        return os.path.join(self.root, "docs", "data.json")

    def __repr__(self) -> str:
        # The key never appears: a repr of Config must stay log-safe.
        key_note = "set" if self.api_key else "absent"
        return (
            f"Config(root={self.root!r}, mode={self.mode!r}, "
            f"api_key={key_note}, network={self.network!r})"
        )

    # -- env ----------------------------------------------------------

    @classmethod
    def from_env(cls, root: Optional[str] = None) -> "Config":
        """Build a Config from the environment.

        Env overrides win over the process defaults; invalid numbers raise
        a clear error instead of failing later in the limiter.
        """
        effective_root = root or os.getenv("NOPE_ROOT")
        api_key = os.getenv("COINGECKO_API_KEY") or None
        api_type = os.getenv("COINGECKO_API_TYPE") or None
        megafilter_raw = os.getenv("NOPE_MEGAFILTER_PARAMS")

        def int_env(name: str) -> Optional[int]:
            raw = os.getenv(name)
            if raw is None:
                return None
            try:
                return int(raw)
            except ValueError:
                raise ValueError(
                    f"environment variable {name}={raw!r} is not an integer"
                ) from None

        megafilter: Dict[str, Any] = {}
        if megafilter_raw:
            try:
                megafilter = json.loads(megafilter_raw)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"NOPE_MEGAFILTER_PARAMS must be a JSON object: {exc}"
                ) from exc
            if not isinstance(megafilter, dict):
                raise ValueError("NOPE_MEGAFILTER_PARAMS must be a JSON object")

        return cls(
            root=effective_root,
            api_key=api_key,
            api_type=api_type,
            max_calls_per_minute=int_env("NOPE_MAX_CALLS_PER_MINUTE"),
            max_receipts_per_cycle=int_env("NOPE_MAX_POOLS_PER_CYCLE") or int_env("NOPE_MAX_RECEIPTS_PER_CYCLE"),
            audit_limit=int_env("NOPE_AUDIT_LIMIT"),
            megafilter_params=megafilter,
            network=os.getenv("NOPE_NETWORK"),
            transport_cmd=os.getenv("NOPE_TRANSPORT_CMD"),
        )


def merge_megafilter_params(overrides: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge env overrides over the defaults; null deletes a param.

    Merging (rather than replacing) means a single renamed parameter in
    CoinGecko's docs cannot kill the product: the rest of the slice stays,
    and NOPE_MEGAFILTER_PARAMS can fix the rename without touching code.
    """
    merged = dict(DEFAULT_MEGAFILTER_PARAMS)
    for key, value in (overrides or {}).items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    return merged
