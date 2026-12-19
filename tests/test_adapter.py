"""Adapter tests: URLs per mode, auth headers, rate limiter, cache, errors,
megafilter request building. Fully offline via a fake transport.
"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixtures import NOW, pools_payload
from nope.adapter import (
    Adapter,
    FetchError,
    PlanRestricted,
    RateLimiter,
    RateLimited,
)
from nope.config import Config


class FakeClock:
    def __init__(self, start=0.0):
        self.now = start
        self.slept = []

    def __call__(self):
        return self.now

    def sleeper(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class FakeTransport:
    """Records calls; replays a queue of (status, body) responses."""

    def __init__(self, responses=None):
        self.calls = []
        self.responses = list(responses or [])

    def __call__(self, url, headers):
        self.calls.append({"url": url, "headers": dict(headers)})
        if self.responses:
            return self.responses.pop(0)
        return (200, json.dumps({"data": []}).encode())


def adapter(tmp, config, transport, clock):
    return Adapter(config, transport=transport, clock=clock, sleeper=clock.sleeper)


class TestModeURLs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
    def test_keyless_trending_url(self):
        config = Config(root=self.tmp)
        transport = FakeTransport()
        a = adapter(self.tmp, config, transport, FakeClock())
        a.fetch_trending_pools("keyless", "solana")
        self.assertEqual(
            transport.calls[0]["url"],
            "https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?include=base_token%2Cquote_token%2Cdex&page=1",
        )
        self.assertNotIn("x-cg-pro-api-key", transport.calls[0]["headers"])

    def test_keyless_new_pool_detail_and_ohlcv_urls(self):
        config = Config(root=self.tmp)
        transport = FakeTransport()
        a = adapter(self.tmp, config, transport, FakeClock())
        a.fetch_new_pools("keyless", "solana")
        a.fetch_pool_detail("keyless", "solana", "ADDR1")
        a.fetch_ohlcv("keyless", "solana", "ADDR1", 1, 180, 1234567890)
        self.assertEqual(transport.calls[0]["url"],
                         "https://api.geckoterminal.com/api/v2/networks/solana/new_pools?include=base_token%2Cquote_token%2Cdex&page=1")
        self.assertEqual(transport.calls[1]["url"],
                         "https://api.geckoterminal.com/api/v2/networks/solana/pools/ADDR1")
        self.assertEqual(transport.calls[2]["url"],
                         "https://api.geckoterminal.com/api/v2/networks/solana/pools/ADDR1/ohlcv/minute"
                         "?aggregate=1&before_timestamp=1234567890&currency=usd&limit=180")

    def test_pro_megafilter_url_and_header(self):
        config = Config(root=self.tmp, api_key="test-key-not-real", api_type="pro")
        transport = FakeTransport()
        a = adapter(self.tmp, config, transport, FakeClock())
        a.fetch_megafilter("pro")
        call = transport.calls[0]
        self.assertTrue(call["url"].startswith("https://pro-api.coingecko.com/api/v3/onchain/pools/megafilter?"))
        self.assertEqual(call["headers"]["x-cg-pro-api-key"], "test-key-not-real")
        self.assertNotIn("test-key-not-real", call["url"])

    def test_demo_urls_use_onchain_prefix(self):
        config = Config(root=self.tmp, api_key="test-key-not-real", api_type="demo")
        transport = FakeTransport()
        a = adapter(self.tmp, config, transport, FakeClock())
        a.fetch_trending_pools("demo", "solana")
        a.fetch_pool_detail("demo", "solana", "ADDR9")
        a.fetch_ohlcv("demo", "solana", "ADDR9", 5, 200, 987654321)
        for call in transport.calls:
            self.assertIn("api.coingecko.com/api/v3/onchain/", call["url"])
            self.assertEqual(call["headers"]["x-cg-demo-api-key"], "test-key-not-real")

    def test_user_agent_header_always_sent(self):
        config = Config(root=self.tmp)
        transport = FakeTransport()
        a = adapter(self.tmp, config, transport, FakeClock())
        a.fetch_trending_pools("keyless", "solana")
        self.assertIn("nope/", transport.calls[0]["headers"]["User-Agent"])


class TestMegafilterParams(unittest.TestCase):
    def test_default_params(self):
        config = Config(root=tempfile.mkdtemp())
        params = config.megafilter_params
        self.assertEqual(params, {
            "page": 1,
            "networks": "solana",
            "pool_created_hour_max": 24,
            "reserve_in_usd_min": 1000,
            "sort": "pool_created_at_desc",
            "include": "base_token,quote_token,dex",
        })
        # never a checks param, never no_honeypot (unsupported for Solana)
        self.assertNotIn("checks", params)
        self.assertNotIn("no_honeypot", params)

    def test_env_merge_and_null_deletion(self):
        import os
        old = os.environ.get("NOPE_MEGAFILTER_PARAMS")
        os.environ["NOPE_MEGAFILTER_PARAMS"] = json.dumps(
            {"pool_created_hour_max": 48, "reserve_in_usd_min": None}
        )
        try:
            config = Config.from_env(root=tempfile.mkdtemp())
        finally:
            if old is None:
                os.environ.pop("NOPE_MEGAFILTER_PARAMS", None)
            else:
                os.environ["NOPE_MEGAFILTER_PARAMS"] = old
        params = config.megafilter_params
        self.assertEqual(params["pool_created_hour_max"], 48)
        self.assertNotIn("reserve_in_usd_min", params)
        # untouched defaults survive the merge
        self.assertNotIn("h24_volume_usd_min", params)  # no quality filter: base rate honesty

    def test_override_via_constructor(self):
        config = Config(root=tempfile.mkdtemp(),
                        megafilter_params={"pool_created_hour_max": None, "sort": "h24_volume_usd_desc"})
        params = config.megafilter_params
        self.assertNotIn("pool_created_hour_max", params)
        self.assertEqual(params["sort"], "h24_volume_usd_desc")


class TestRateLimiter(unittest.TestCase):
    def test_keyless_spacing_is_16s_even_when_env_asks_more(self):
        import os
        old = os.environ.get("NOPE_MAX_CALLS_PER_MINUTE")
        os.environ["NOPE_MAX_CALLS_PER_MINUTE"] = "100"
        try:
            config = Config.from_env(root=tempfile.mkdtemp())
        finally:
            if old is None:
                os.environ.pop("NOPE_MAX_CALLS_PER_MINUTE", None)
            else:
                os.environ["NOPE_MAX_CALLS_PER_MINUTE"] = old
        self.assertEqual(config.get_max_calls_per_minute("keyless"), 4)

    def test_keyless_budget_clamped_to_4(self):
        config = Config(root=tempfile.mkdtemp(), max_calls_per_minute=100)
        self.assertEqual(config.get_max_calls_per_minute("keyless"), 4)
        self.assertEqual(config.get_max_calls_per_minute("demo"), 100)

    def test_default_budgets_per_mode(self):
        config = Config(root=tempfile.mkdtemp())
        self.assertEqual(config.get_max_calls_per_minute("keyless"), 4)
        self.assertEqual(config.get_max_calls_per_minute("demo"), 25)
        self.assertEqual(config.get_max_calls_per_minute("pro"), 120)

    def test_spacing_computed_as_60_over_budget(self):
        tmp = tempfile.mkdtemp()
        config = Config(root=tmp)
        clock = FakeClock()
        transport = FakeTransport()
        a = adapter(tmp, config, transport, clock)
        a.fetch_trending_pools("demo", "solana")
        a.fetch_new_pools("demo", "solana")
        # demo budget 25 -> 2.4s spacing; each of the two calls had to wait
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(clock.slept, [2.4, 2.4])

    def test_limiter_sleeps_when_calls_come_too_fast(self):
        clock = FakeClock()
        limiter = RateLimiter(clock, clock.sleeper)
        limiter.wait(16.0)
        limiter.wait(16.0)
        # both start at t=0: the second waits 16s because the clock never
        # advanced between calls (sleeper records the sleep, does not move
        # a monotonic clock — that is the real sleeper's job).
        self.assertEqual(clock.slept, [16.0, 16.0])

    def test_cache_hit_never_sleeps_and_never_counts(self):
        tmp = tempfile.mkdtemp()
        config = Config(root=tmp)
        transport = FakeTransport([(200, json.dumps(pools_payload()).encode())])
        clock = FakeClock()
        a = adapter(tmp, config, transport, clock)
        a.fetch_trending_pools("keyless", "solana")
        a.fetch_trending_pools("keyless", "solana")
        self.assertEqual(transport.calls.__len__(), 1)
        self.assertEqual(a.network_calls, 1)
        self.assertEqual(a.cache_hits, 1)


class TestErrorModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _adapter(self, config, responses):
        transport = FakeTransport(responses)
        a = adapter(self.tmp, config, transport, FakeClock())
        return a, transport

    def test_429_raises_rate_limited(self):
        config = Config(root=self.tmp)
        a, transport = self._adapter(config, [(429, b"slow down")])
        with self.assertRaises(RateLimited):
            a.fetch_trending_pools("keyless", "solana")
        self.assertEqual(len(transport.calls), 1)  # no retry

    def test_403_on_ordinary_endpoint_is_fetch_error(self):
        config = Config(root=self.tmp)
        a, transport = self._adapter(config, [(403, b"denied")])
        with self.assertRaises(FetchError) as ctx:
            a.fetch_trending_pools("keyless", "solana")
        self.assertNotIsInstance(ctx.exception, RateLimited)
        self.assertEqual(ctx.exception.status, 403)

    def test_megafilter_403_is_plan_restricted(self):
        config = Config(root=self.tmp, api_key="test-key-not-real", api_type="pro")
        a, _ = self._adapter(config, [(403, b"plan restricted")])
        with self.assertRaises(PlanRestricted):
            a.fetch_megafilter("pro")

    def test_megafilter_10005_body_is_plan_restricted(self):
        config = Config(root=self.tmp, api_key="test-key-not-real", api_type="pro")
        body = json.dumps({"data": None, "status": {"error_code": 10005, "error_message": "plan"}}).encode()
        a, _ = self._adapter(config, [(200, body)])
        with self.assertRaises(PlanRestricted):
            a.fetch_megafilter("pro")

    def test_404_pool_detail(self):
        config = Config(root=self.tmp)
        a, _ = self._adapter(config, [(404, b"gone")])
        with self.assertRaises(FetchError) as ctx:
            a.fetch_pool_detail("keyless", "solana", "GONE_POOL")
        self.assertEqual(ctx.exception.status, 404)

    def test_error_message_truncates_body_and_never_includes_key(self):
        config = Config(root=self.tmp, api_key="test-key-not-real", api_type="pro")
        long_body = b"x" * 5000
        a, _ = self._adapter(config, [(500, long_body)])
        with self.assertRaises(FetchError) as ctx:
            a.fetch_megafilter("pro")
        self.assertLessEqual(len(ctx.exception.message), 250)
        self.assertNotIn("test-key-not-real", str(ctx.exception))


class TestDefaultTransportTimeouts(unittest.TestCase):
    """Regression: read/connect timeouts escaping urlopen unwrapped used
    to crash the audit cycle (18 Dec 2026) instead of becoming a
    FetchError with status=None."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.a = Adapter(Config(root=self.tmp), clock=FakeClock(),
                         sleeper=lambda s: None)
        self.url = "https://example.invalid/ohlcv"

    def test_connect_timeout_is_fetch_error(self):
        with mock.patch("nope.adapter.urlopen",
                        side_effect=TimeoutError("timed out")):
            with self.assertRaises(FetchError) as ctx:
                self.a._default_transport(self.url, {})
        self.assertIsNone(ctx.exception.status)

    def test_read_timeout_after_open_is_fetch_error(self):
        response = mock.MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.side_effect = TimeoutError(
            "read timed out")
        with mock.patch("nope.adapter.urlopen", return_value=response):
            with self.assertRaises(FetchError) as ctx:
                self.a._default_transport(self.url, {})
        self.assertIsNone(ctx.exception.status)

    def test_http_error_body_read_timeout_keeps_status(self):
        # A 429 whose body cannot be read must still surface as 429 so
        # fetch() raises RateLimited and the run stops politely.
        exc = HTTPError(self.url, 429, "slow down", hdrs=None, fp=None)
        exc.read = mock.Mock(side_effect=ConnectionError("reset"))
        with mock.patch("nope.adapter.urlopen", side_effect=exc):
            status, body = self.a._default_transport(self.url, {})
        self.assertEqual(status, 429)
        self.assertEqual(body, b"")

    def test_failed_attempt_still_counts_as_network_call(self):
        def boom(url, headers):
            raise FetchError("/ohlcv", None, "network error: timed out")

        a = Adapter(Config(root=self.tmp), transport=boom,
                    clock=FakeClock(), sleeper=lambda s: None)
        with self.assertRaises(FetchError):
            a.fetch_trending_pools("keyless", "solana")
        self.assertEqual(a.network_calls, 1)


class TestCache(unittest.TestCase):
    def test_corrupt_cache_refetched_not_crash(self):
        tmp = tempfile.mkdtemp()
        config = Config(root=tmp)
        transport = FakeTransport()
        clock = FakeClock()
        a = adapter(tmp, config, transport, clock)
        a.fetch_trending_pools("keyless", "solana")
        import glob
        files = glob.glob(a.cache_dir + "/*")
        self.assertEqual(len(files), 1)
        with open(files[0], "w") as fh:
            fh.write("{not json")
        transport2 = FakeTransport()
        clock2 = FakeClock()
        a2 = adapter(tmp, config, transport2, clock2)
        payload, _, from_cache = a2.fetch_trending_pools("keyless", "solana")
        self.assertFalse(from_cache)
        self.assertEqual(a2.network_calls, 1)

    def test_cache_stores_real_url(self):
        tmp = tempfile.mkdtemp()
        config = Config(root=tmp)
        transport = FakeTransport()
        a = adapter(tmp, config, transport, FakeClock())
        a.fetch_trending_pools("keyless", "solana")
        import glob
        with open(glob.glob(a.cache_dir + "/*")[0]) as fh:
            entry = json.load(fh)
        self.assertEqual(entry["url"], transport.calls[0]["url"])


if __name__ == "__main__":
    unittest.main()
