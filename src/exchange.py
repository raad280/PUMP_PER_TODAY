"""Binance (and Bybit cross-listing) data access.

Primary host is the official public market-data mirror ``data-api.binance.vision`` —
identical data to ``api.binance.com`` but without the geo-restriction (HTTP 451) that
``api.binance.com`` returns from many regions. Both are tried, plus the numbered
fallbacks, so the scanner keeps working if one host is blocked or rate-limited.
"""
from __future__ import annotations

import logging
import os
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import requests

log = logging.getLogger("binance")

SPOT_HOSTS = [
    "https://data-api.binance.vision",   # public mirror, no geo-block, no key needed
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api3.binance.com",
    "https://api4.binance.com",
]
BYBIT_HOSTS = ["https://api.bybit.com"]

# Binance USDT-M futures. The official fapi host geo-blocks some regions (451);
# the www.binance.com web proxy serves the exact same endpoints and data.
FUT_HOSTS = [
    "https://fapi.binance.com",
    "https://www.binance.com",
]
FUT_PATH = "/fapi/v1"

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"}


@dataclass
class Candle:
    open_time: int          # ms
    open: str
    high: str
    low: str
    close: str
    volume: str             # base asset volume
    close_time: int
    quote_volume: str

    @classmethod
    def from_raw(cls, c) -> "Candle":
        return cls(int(c[0]), c[1], c[2], c[3], c[4], c[5], int(c[6]), c[7])

    @property
    def o(self) -> float: return float(self.open)

    @property
    def c(self) -> float: return float(self.close)

    @property
    def v(self) -> float: return float(self.volume)


class RateLimiter:
    """Simple thread-safe request-weight budget (Binance spot: 6000 weight / min)."""

    def __init__(self, weight_per_min: int = 5000):
        self.cap = weight_per_min
        self.used = 0
        self.window = time.time()
        self.lock = threading.Lock()

    def acquire(self, weight: int = 1) -> None:
        while True:
            with self.lock:
                now = time.time()
                if now - self.window >= 60:
                    self.window, self.used = now, 0
                if self.used + weight <= self.cap:
                    self.used += weight
                    return
                wait = 60 - (now - self.window)
            time.sleep(max(0.05, min(wait, 5)))


class Binance:
    def __init__(self, timeout: float = 10.0, retries: int = 3, limiter: Optional[RateLimiter] = None,
                 hosts: Optional[list] = None, futures_hosts: Optional[list] = None):
        self.timeout = timeout
        self.retries = retries
        self.limiter = limiter or RateLimiter()
        self.hosts = list(hosts or SPOT_HOSTS)
        self.fut_hosts = list(futures_hosts or FUT_HOSTS)
        self.fut_limiter = RateLimiter(2000)      # fapi IP budget is 2400 weight/min
        self.sessions = {}
        self._host_ok = {}
        self._build_sessions(self.hosts)
        self._build_sessions(self.fut_hosts)
        self._stats = {"requests": 0, "retries": 0, "failures": 0}

    def _build_sessions(self, hosts):
        for h in hosts:
            if h in self.sessions:
                continue
            sess = requests.Session()
            sess.headers.update(UA)
            adapter = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=64,
                                                    max_retries=0)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            self.sessions[h] = sess
            self._host_ok[h] = True

    # ---------------------------------------------------------------- low level
    def _get(self, path: str, params: dict, weight: int = 1, hosts: Optional[list] = None,
             limiter: Optional["RateLimiter"] = None):
        hosts = hosts or self.hosts
        lim = limiter or self.limiter
        last_err = None
        for attempt in range(self.retries):
            for h in hosts:
                if not self._host_ok.get(h, True):
                    continue
                lim.acquire(weight)
                self._stats["requests"] += 1
                try:
                    r = self.sessions[h].get(h + path, params=params, timeout=self.timeout)
                except Exception as e:                                  # network / DNS / TLS
                    last_err, self._host_ok[h] = e, False
                    continue
                if r.status_code == 200:
                    self._host_ok[h] = True
                    return r.json()
                if r.status_code in (451, 403):                          # geo-blocked: drop host
                    self._host_ok[h] = False
                    last_err = RuntimeError(f"{h} -> {r.status_code}")
                    continue
                if r.status_code == 429 or r.status_code == 418:         # rate limited: back off
                    wait = float(r.headers.get("Retry-After", 1 + attempt))
                    log.warning("rate limited by %s, sleeping %.1fs", h, wait)
                    time.sleep(wait + random.random())
                    last_err = RuntimeError(f"{h} -> {r.status_code}")
                    break
                if 400 <= r.status_code < 500:                           # bad symbol etc: don't retry
                    try:
                        body = r.json()
                    except Exception:
                        body = r.text[:120]
                    return {"__error__": r.status_code, "body": body}
                last_err = RuntimeError(f"{h} -> {r.status_code}")
            self._stats["retries"] += 1
            time.sleep(0.35 * (attempt + 1) + random.random() * 0.2)
            if not any(self._host_ok.get(h, True) for h in hosts):   # all tried hosts dead: reset
                for h in hosts:
                    self._host_ok[h] = True
        self._stats["failures"] += 1
        if last_err:
            log.debug("request failed %s %s: %s", path, params.get("symbol"), last_err)
        return None

    @property
    def stats(self):
        return dict(self._stats)

    # ---------------------------------------------------------------- endpoints
    def exchange_info(self) -> Optional[dict]:
        return self._get("/api/v3/exchangeInfo", {}, weight=20)

    def usdt_spot_symbols(self) -> list[dict]:
        """Universe: every TRADING spot pair quoted in USDT (no other filter)."""
        info = self.exchange_info()
        if not info or "symbols" not in info:
            return []
        out = []
        for s in info["symbols"]:
            if s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING" and s.get("isSpotTradingAllowed", True):
                out.append({"symbol": s["symbol"], "base": s["baseAsset"],
                            "onboard": s.get("onboardDate")})
        return out

    def klines(self, symbol: str, interval: str = "15m", limit: int = 2,
               start_time: Optional[int] = None) -> Optional[list[Candle]]:
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        if start_time:
            params["startTime"] = start_time
        w = 2 if limit <= 100 else (5 if limit <= 500 else 10)
        data = self._get("/api/v3/klines", params, weight=w)
        if not isinstance(data, list):
            return None
        return [Candle.from_raw(c) for c in data]

    # ------------------------------------------------- USDT-M futures endpoints
    def futures_exchange_info(self) -> Optional[dict]:
        return self._get(f"{FUT_PATH}/exchangeInfo", {}, weight=1,
                         hosts=self.fut_hosts, limiter=self.fut_limiter)

    def usdt_futures_symbols(self) -> list[dict]:
        """All TRADING USDT-M perpetuals (base = e.g. '1000LUNC')."""
        info = self.futures_exchange_info()
        if not info or "symbols" not in info:
            return []
        out = []
        for s in info["symbols"]:
            if (s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING"
                    and s.get("contractType") == "PERPETUAL"):
                out.append({"symbol": s["symbol"], "base": s["baseAsset"],
                            "onboard": s.get("onboardDate")})
        return out

    def futures_klines(self, symbol: str, interval: str = "15m",
                       limit: int = 2) -> Optional[list[Candle]]:
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        data = self._get(f"{FUT_PATH}/klines", params, weight=1,
                         hosts=self.fut_hosts, limiter=self.fut_limiter)
        if not isinstance(data, list):
            return None
        return [Candle.from_raw(c) for c in data]


class Bybit:
    """Only used to decide whether the extra 'Pair on Bybit.' link is appended."""

    def __init__(self, timeout: float = 10.0):
        self.timeout = timeout
        self.s = requests.Session()
        self.s.headers.update(UA)

    def spot_usdt_symbols(self, seed_file: str = "") -> set[str]:
        for h in BYBIT_HOSTS:
            try:
                r = self.s.get(f"{h}/v5/market/instruments-info",
                               params={"category": "spot", "limit": 1000}, timeout=self.timeout)
                if r.status_code != 200:
                    continue
                items = r.json().get("result", {}).get("list", [])
                out = {i["baseCoin"] for i in items
                       if i.get("quoteCoin") == "USDT" and i.get("status") == "Trading"}
                if out:
                    return out
            except Exception as e:
                log.debug("bybit lookup failed: %s", e)
        # fall back to the seed harvested from the original channel (geo-block resilience)
        if seed_file and os.path.exists(seed_file):
            try:
                import json
                seed = json.load(open(seed_file))
                log.info("using bybit seed list (%d bases) from %s",
                         len(seed.get("on_bybit", [])), seed_file)
                return set(seed.get("on_bybit", []))
            except Exception as e:
                log.warning("bybit seed unreadable: %s", e)
        return set()
