"""The reverse-engineered detection rule + de-duplication state.

Rule (see SPEC.md §3, recovered from 3,040 messages, 99.6 % candle-open agreement):

    p0      = open  of the CURRENT, still-running 15m candle
    p1      = close of that candle (== last traded price)
    pct     = (p1/p0 - 1) * 100
    vol     = base volume of the current candle so far
    prevVol = base volume of the previous COMPLETED 15m candle
    fire if pct >= 6.0 and this (symbol, candle) has not fired yet
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Optional

from .jsnum import js_div, js_round_str, price_str, signed_fixed

THRESHOLD_PCT = 6.0
INTERVAL = "15m"
INTERVAL_MS = 15 * 60 * 1000
COOLDOWN_S = 3600        # measured: zero inter-event gaps between 120 s and 2460 s,
                         # sharp onset at 3600 s (28 gaps in 3600-3659 s) -> 1 hour


@dataclass
class Signal:
    base: str                 # e.g. "HEMI"
    symbol: str               # e.g. "HEMIUSDT"
    exchange: str             # "Binance"
    candle_open_ms: int
    ts: int                   # unix seconds at evaluation time
    p0_str: str               # already formatted the way the bot prints it
    p1_str: str
    p0: float
    p1: float
    pct: float
    vol: float
    prev_vol: float
    delta: float
    vol_pct: float
    time_override: str = ""     # used by the format verifier to pin the clock

    # ---- rendered fields (JS semantics) -------------------------------------
    @property
    def pct_str(self) -> str:
        # (+12.1%)  — toFixed(1) with an explicit '+' for non-negative values
        return signed_fixed(self.pct, 1)

    @property
    def vol_str(self) -> str:
        return signed_fixed(self.vol, 0).lstrip("+")

    @property
    def delta_str(self) -> str:
        # printed bare (no forced '+'): "Volume increased by -3263503"
        return signed_fixed(self.delta, 0).lstrip("+")

    @property
    def vol_pct_str(self) -> str:
        # (+1337 %) / (-47 %) / (+Infinity %) / (-0 %) — toFixed(0) + explicit sign
        return signed_fixed(self.vol_pct, 0)

    @property
    def time_str(self) -> str:
        return self.time_override or js_locale_time(self.ts)


def js_locale_time(ts: int) -> str:
    """``new Date().toLocaleTimeString('en-US', {timeZone:'UTC'})`` -> '3:35:33 AM'."""
    t = time.gmtime(ts)
    h = t.tm_hour % 12 or 12
    return f"{h}:{t.tm_min:02d}:{t.tm_sec:02d} {'AM' if t.tm_hour < 12 else 'PM'}"


class Detector:
    """Evaluates a 2-candle kline payload and enforces once-per-(symbol, candle)."""

    def __init__(self, threshold: float = THRESHOLD_PCT, dedup: bool = True,
                 cooldown_s: int = COOLDOWN_S, duplicate_scan_symbols: Optional[set] = None):
        self.threshold = threshold
        self.dedup = dedup
        self.cooldown_s = cooldown_s
        self._last_alert: dict[str, int] = {}
        # symbols scanned twice per pass by the original (recent listings) -> may alert twice
        self.duplicate_scan_symbols = set(duplicate_scan_symbols or ())
        self._fired: dict[tuple[str, int], int] = {}
        self._lock = threading.Lock()
        self.counters = {"evaluated": 0, "fired": 0, "suppressed": 0, "cooldown": 0,
                         "below": 0, "nodata": 0}

    # -------------------------------------------------------------------- core
    def evaluate(self, base: str, symbol: str, klines, ts: Optional[int] = None,
                 force: bool = False, threshold: Optional[float] = None,
                 market: str = "spot") -> Optional[Signal]:
        """klines: [previousClosed, current] as returned by `klines?interval=15m&limit=2`.

        market: "spot" (default) or "futures" - only changes the label on the
        signal; the detection rule itself is identical for both markets.
        """
        self.counters["evaluated"] += 1
        if not klines or len(klines) < 2:
            self.counters["nodata"] += 1
            return None
        prev, cur = klines[-2], klines[-1]
        p0 = cur.o
        if p0 <= 0:
            self.counters["nodata"] += 1
            return None
        p1 = cur.c
        pct = (p1 - p0) / p0 * 100.0        # exact operator order matters (see SPEC.md)
        thr = self.threshold if threshold is None else threshold
        if pct < thr:
            self.counters["below"] += 1
            return None
        vol, prev_vol = cur.v, prev.v
        delta = vol - prev_vol
        sig = Signal(
            base=base, symbol=symbol,
            exchange="Binance Futures" if market == "futures" else "Binance",
            candle_open_ms=cur.open_time, ts=ts or int(time.time()),
            p0_str=price_str(cur.open), p1_str=price_str(cur.close),
            p0=p0, p1=p1, pct=pct, vol=vol, prev_vol=prev_vol,
            delta=delta, vol_pct=js_div(delta, prev_vol) * 100.0,
        )
        if self.dedup and not force:
            if not self._claim(symbol, cur.open_time, sig.ts):
                return None
        self.counters["fired"] += 1
        return sig

    # ------------------------------------------------------------------- dedup
    def _claim(self, symbol: str, candle_open_ms: int, ts: int) -> bool:
        """Two-stage suppression, both recovered from the data:

        1. once per (symbol, 15m candle)
        2. at most once per `cooldown_s` per symbol (measured floor: 3600 s)

        Symbols in ``duplicate_scan_symbols`` are scanned twice per pass by the
        original (recent listings appended to its symbol list), each occurrence with
        its own state -> they may fire twice, ~1 cycle apart. Never 3+.
        """
        key = (symbol, candle_open_ms)
        allowed = 2 if symbol in self.duplicate_scan_symbols else 1
        with self._lock:
            n = self._fired.get(key, 0)
            if n >= allowed:
                self.counters["suppressed"] += 1
                return False
            last = self._last_alert.get(symbol, 0)
            if n == 0 and ts - last < self.cooldown_s:      # first alert of this candle
                self.counters["cooldown"] += 1
                return False
            self._fired[key] = n + 1
            if n == 0:
                self._last_alert[symbol] = ts
            return True

    def _claim_unused(self, symbol: str, candle_open_ms: int) -> bool:
        """True if this (symbol, candle) may alert. Mirrors the original's per-candle dedup.

        Symbols in ``duplicate_scan_symbols`` are scanned twice per pass by the original
        bot, each occurrence with its own state, so they may claim twice per candle
        (observed: 314/2726 events = 11.5 %, never 3+).
        """
        key = (symbol, candle_open_ms)
        allowed = 2 if symbol in self.duplicate_scan_symbols else 1
        with self._lock:
            n = self._fired.get(key, 0)
            if n >= allowed:
                return False
            self._fired[key] = n + 1
            return True

    def prune(self, keep_ms: int = 6 * 60 * 60 * 1000) -> None:
        """Drop dedup entries older than `keep_ms` so memory stays flat.
        Cooldown timestamps are kept (they must survive longer than the cooldown)."""
        cutoff = int(time.time() * 1000) - keep_ms
        with self._lock:
            for k in [k for k in self._fired if k[1] < cutoff]:
                del self._fired[k]
            tcut = int(time.time()) - max(keep_ms // 1000, self.cooldown_s * 2)
            for k in [k for k, v in self._last_alert.items() if v < tcut]:
                del self._last_alert[k]

    def already_fired(self, symbol: str, candle_open_ms: int) -> bool:
        with self._lock:
            return self._fired.get((symbol, candle_open_ms), 0) > 0
