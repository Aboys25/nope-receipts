"""CoinGecko / GeckoTerminal data adapter.

Three access modes, one polite rate limiter, one on-disk cache:

- keyless: GeckoTerminal's public API, no auth, hard budget of 4 calls per
  minute and 16s between real network calls. This is the judge demo path:
  it must work with no key at all.
- demo / pro: CoinGecko's onchain endpoints behind x-cg-{demo,pro}-api-key
  headers. The key travels in headers only; it never appears in a URL, a
  log line, or an error message.

Megafilter: when a key is present the Scout additionally queries
GET /onchain/pools/megafilter with a long-tail slice (young, thin,
actively traded pools), instead of only page 1 of trending/new. 401/403
or plan error code 10005 means the key's plan does not include it: the
engine records a fetch_failure and falls back to trending+new in the same
cycle. A 429 on the megafilter is still a polite stop of the whole run.

WebSocket streaming (the Analyst plan's live feed) could print receipts
as they happen. It is deliberately not implemented: it is an
untested-without-a-key hook, and the demo never depends on it. No stub
code pretending to stream.

Transport is injectable: a callable (url, headers) -> (status:int,
body:bytes) so the whole suite runs offline. The default transport uses
urllib with a 20s timeout and a real User-Agent; HTTP error statuses are
returned, not raised, so the client can classify them. Network-level
failures become FetchError with status=None.
"""

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .config import Config


class FetchError(Exception):
    """A request failed. endpoint is path+query only — never the key."""

    def __init__(self, endpoint: str, status: Optional[int], message: str):
        self.endpoint = endpoint
        self.status = status
        self.message = message
        super().__init__(f"{endpoint}: {status} {message}")


class RateLimited(FetchError):
    """429: stop politely, record a fetch_failure, never retry."""


class PlanRestricted(FetchError):
    """Megafilter unavailable on this plan: fall back, do not stop."""


MODE_BASES = {
    "keyless": ("https://api.geckoterminal.com/api/v2", ""),
    "demo": ("https://api.coingecko.com/api/v3", "/onchain"),
    "pro": ("https://pro-api.coingecko.com/api/v3", "/onchain"),
}

AUTH_HEADER = {"demo": "x-cg-demo-api-key", "pro": "x-cg-pro-api-key"}

USER_AGENT = "nope/0.1 (Superteam Long Tail hackathon; honest receipt agent)"


def utc_now_iso(now: Optional[datetime] = None) -> str:
    """ISO-8601 UTC with Z. One shared format helper, aware datetimes only."""
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_iso_utc(value: str) -> datetime:
    """Parse an ISO-8601 string (Z or offset) into an aware UTC datetime."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class RateLimiter:
    """Spaced, bounded real-network calls.

    Keyless: at most 4 calls/minute AND at least 16s apart, no matter what
    the environment asks. demo/pro: spacing = 60 / budget. The clock and
    the sleeper are injected so tests never actually sleep.
    """

    def __init__(self, clock: Callable[[], float], sleeper: Callable[[float], None]):
        self.clock = clock
        self.sleeper = sleeper
        self._last_call = 0.0

    def wait(self, spacing_seconds: float) -> None:
        elapsed = self.clock() - self._last_call
        if elapsed < spacing_seconds:
            self.sleeper(spacing_seconds - elapsed)
        self._last_call = self.clock()


class Adapter:
    """Fetch, cache, and rate-limit every data source the engine needs."""

    def __init__(
        self,
        config: Config,
        transport: Optional[
            Callable[[str, Dict[str, str]], Tuple[int, bytes]]
        ] = None,
        clock: Optional[Callable[[], float]] = None,
        sleeper: Optional[Callable[[float], None]] = None,
    ):
        self.config = config
        self.transport = transport or self._default_transport
        self.clock = clock or self._monotonic_clock
        self.sleeper = sleeper or self._real_sleep
        self.cache_dir = config.cache_dir()
        os.makedirs(self.cache_dir, exist_ok=True)
        self.limiter = RateLimiter(self.clock, self.sleeper)
        self.network_calls = 0  # real calls made, for cycle records
        self.cache_hits = 0

    # -- clock plumbing (tests never sleep) ---------------------------

    @staticmethod
    def _monotonic_clock() -> float:
        import time

        return time.monotonic()

    @staticmethod
    def _real_sleep(seconds: float) -> None:
        import time

        time.sleep(seconds)

    # -- transport -----------------------------------------------------

    def _default_transport(self, url: str, headers: Dict[str, str]) -> Tuple[int, bytes]:
        if self.config.transport_cmd and not self.config.api_key:
            # NOPE_TRANSPORT_CMD: for users whose key lives in a secret
            # manager or proxy. The command gets the keyed API path
            # (/api/v3/... with query) and prints {"status":int,"body":...};
            # it owns its own auth, no key exists in this repo or process.
            # The product is complete without it (keyless default).
            import shlex, subprocess
            parts = urlsplit(url)
            path = parts.path + (("?" + parts.query) if parts.query else "")
            try:
                out = subprocess.run(shlex.split(self.config.transport_cmd) + [path],
                                     capture_output=True, text=True, timeout=60)
                env = json.loads(out.stdout)
                if out.returncode != 0 or "status" not in env:
                    raise ValueError(f"transport command exit {out.returncode}")
            except Exception as exc:
                raise FetchError(path, None, f"transport command failed: {exc}") from exc
            body = env.get("body")
            return int(env["status"]), (body.encode() if isinstance(body, str) else json.dumps(body).encode())
        req = Request(url, headers=headers, method="GET")
        # FetchError endpoint is path+query only, never the full URL.
        parts = urlsplit(url)
        endpoint = parts.path + (("?" + parts.query) if parts.query else "")
        try:
            with urlopen(req, timeout=20) as response:
                return response.status, response.read()
        except HTTPError as exc:
            try:
                return exc.code, exc.read()
            except (OSError, HTTPException):
                # Keep the known status (429 must still stop politely,
                # megafilter 401/403 must still fall back) even when the
                # error body cannot be read.
                return exc.code, b""
        except URLError as exc:
            # Network-level failure: no HTTP status, no retry by the caller.
            raise FetchError(
                endpoint, None, f"network error: {exc.reason}"
            ) from exc
        except (OSError, HTTPException) as exc:
            # Read/connect timeouts, resets, TLS and truncated-body
            # failures can escape urlopen unwrapped (not as URLError);
            # classify them like any other network failure so the
            # engine records a fetch_failure instead of crashing.
            raise FetchError(
                endpoint, None, f"network error: {exc}"
            ) from exc

    # -- url building ---------------------------------------------------

    def url_for(self, mode: str, endpoint: str, params: Optional[Dict[str, Any]] = None) -> str:
        base, prefix = MODE_BASES[mode]
        url = f"{base}{prefix}{endpoint}"
        if params:
            # Deterministic order: stable cache keys, stable logs.
            url += "?" + urlencode(sorted(params.items()))
        return url

    def auth_headers(self, mode: str) -> Dict[str, str]:
        headers: Dict[str, str] = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if mode in AUTH_HEADER and self.config.api_key:
            headers[AUTH_HEADER[mode]] = self.config.api_key
        return headers

    def megafilter_url_params(self) -> Dict[str, Any]:
        """The exact long-tail slice; recorded on the cycle, no key."""
        return dict(self.config.megafilter_params)

    # -- cache ----------------------------------------------------------

    def _cache_path(self, mode: str, url: str) -> str:
        digest = hashlib.sha256(f"{mode}:{url}".encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, digest)

    def _read_cache(self, path: str, ttl: int, now: Optional[datetime] = None) -> Optional[Tuple[Any, str]]:
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                entry = json.load(fh)
            fetched_at = entry["fetched_at_utc"]
        except (json.JSONDecodeError, KeyError, OSError):
            # A corrupt cache file is ignored and refetched, never a crash.
            return None
        try:
            if now is None:
                now = datetime.now(timezone.utc)
            if now - parse_iso_utc(fetched_at) >= timedelta(seconds=ttl):
                return None
        except (ValueError, TypeError):
            return None
        return entry["payload"], fetched_at

    def _write_cache(self, mode: str, url: str, payload: Any, fetched_at: str) -> None:
        path = self._cache_path(mode, url)
        entry = {"url": url, "fetched_at_utc": fetched_at, "payload": payload}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(entry, fh, ensure_ascii=False)

    # -- core fetch ------------------------------------------------------

    def fetch(
        self,
        mode: str,
        endpoint: str,
        params: Optional[Dict[str, Any]] = None,
        ttl: int = 240,
        now: Optional[datetime] = None,
    ) -> Tuple[Any, str, bool]:
        """GET one endpoint. Returns (payload, fetched_at_utc, from_cache).

        Raises RateLimited on 429 and PlanRestricted on a plan-blocked
        megafilter; any other HTTP error is a FetchError the engine
        classifies per endpoint.
        """
        url = self.url_for(mode, endpoint, params)
        cached = self._read_cache(self._cache_path(mode, url), ttl, now=now)
        if cached is not None:
            # Cache hits never count as calls and never sleep.
            self.cache_hits += 1
            return cached[0], cached[1], True

        budget = self.config.get_max_calls_per_minute(mode)
        if mode == "keyless":
            spacing = 16.0
        else:
            spacing = 60.0 / budget
        self.limiter.wait(spacing)

        # Count the attempt before the call: a transport exception is
        # still a request that was sent.
        self.network_calls += 1
        status, body = self.transport(url, self.auth_headers(mode))
        self._last_call_url = url

        if status == 429:
            raise RateLimited(endpoint, 429, "rate limited; stopping politely")
        if status == 403:
            if endpoint == "/pools/megafilter":
                raise PlanRestricted(endpoint, 403, "plan restricted; falling back")
            raise FetchError(endpoint, 403, "forbidden; stopping politely")
        if status == 401 and endpoint == "/pools/megafilter":
            raise PlanRestricted(endpoint, 401, "plan restricted; falling back")
        if status != 200:
            snippet = body.decode("utf-8", errors="replace")[:200]
            raise FetchError(endpoint, status, f"HTTP {status}: {snippet}")

        try:
            payload = json.loads(body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise FetchError(endpoint, status, f"invalid JSON body: {exc}") from exc

        if endpoint == "/pools/megafilter" and isinstance(payload, dict):
            error_code = None
            status_block = payload.get("status")
            if isinstance(status_block, dict):
                error_code = status_block.get("error_code")
            if error_code in (10005, "10005") or payload.get("code") == 10005:
                raise PlanRestricted(endpoint, 403, "plan restricted (error 10005)")

        fetched_at = utc_now_iso(now)
        self._write_cache(mode, url, payload, fetched_at)
        return payload, fetched_at, False

    # -- named endpoints (only these exist in the product) --------------

    def fetch_trending_pools(self, mode: str, network: str, now: Optional[datetime] = None) -> Tuple[Any, str, bool]:
        return self.fetch(
            mode,
            f"/networks/{network}/trending_pools",
            {"page": 1, "include": "base_token,quote_token,dex"},
            now=now,
        )

    def fetch_new_pools(self, mode: str, network: str, now: Optional[datetime] = None) -> Tuple[Any, str, bool]:
        return self.fetch(
            mode,
            f"/networks/{network}/new_pools",
            {"page": 1, "include": "base_token,quote_token,dex"},
            now=now,
        )

    def fetch_megafilter(self, mode: str, now: Optional[datetime] = None, params: Optional[Dict[str, Any]] = None) -> Tuple[Any, str, bool]:
        return self.fetch(
            mode, "/pools/megafilter", params or self.megafilter_url_params(), now=now
        )

    def fetch_pool_detail(self, mode: str, network: str, address: str, now: Optional[datetime] = None) -> Tuple[Any, str, bool]:
        return self.fetch(mode, f"/networks/{network}/pools/{address}", ttl=120, now=now)

    def fetch_ohlcv(
        self,
        mode: str,
        network: str,
        address: str,
        aggregate: int,
        limit: int,
        before_timestamp: int,
        now: Optional[datetime] = None,
    ) -> Tuple[Any, str, bool]:
        # before_timestamp pins the promised window: a late audit reads the
        # same bars a prompt one would have, not "the last N bars".
        params = {
            "aggregate": aggregate,
            "limit": limit,
            "currency": "usd",
            "before_timestamp": before_timestamp,
        }
        return self.fetch(
            mode,
            f"/networks/{network}/pools/{address}/ohlcv/minute",
            params,
            ttl=86400,
            now=now,
        )
