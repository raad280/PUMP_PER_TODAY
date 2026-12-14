"""Pump-alert scanner — an independent reimplementation of t.me/holder_pump_alert.

    python -m src.main --config config.json [--dry-run] [--once] [--selftest]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from . import config as cfgmod
from .config import load_blacklist
from .detector import Detector, Signal, INTERVAL
from .exchange import Binance, Bybit, SPOT_HOSTS
from .formatter import render_html, render_text
from .notifier import DryRunNotifier, TelegramNotifier

log = logging.getLogger("scanner")
STOP = threading.Event()


class Scanner:
    def __init__(self, cfg):
        self.cfg = cfg
        self.binance = Binance(timeout=cfg.request_timeout, retries=cfg.retries,
                               hosts=cfg.hosts or SPOT_HOSTS)
        from .exchange import RateLimiter
        self.binance.limiter = RateLimiter(cfg.weight_per_minute)
        self.bybit_client = Bybit()
        self.detector = Detector(threshold=cfg.threshold_pct,
                                 cooldown_s=int(cfg.get("cooldown_seconds", 3600)))
        self.notifier = self._build_notifier()
        self.universe: list[dict] = []
        self.futures_universe: list[dict] = []   # perps with NO spot listing
        self.bybit_bases: set[str] = set()
        self._universe_ts = 0.0
        self._futures_ts = 0.0
        self._fut_state_file = cfg.get("futures_state_file") or "data/futures_state.json"
        self.futures_enabled: Optional[bool] = None   # None = follow config default
        self._load_futures_state()
        self.blacklist: set[str] = set()
        self._bl_mtime = (-1.0, -1)
        self._bybit_ts = 0.0
        self._lock = threading.Lock()
        self.state = {"started": int(time.time()), "passes": 0, "alerts": 0, "errors": 0}
        self._load_state()

    # ------------------------------------------------------------------ setup
    def _build_notifier(self):
        c = self.cfg
        if c.dry_run or not c.bot_token or not c.chat_ids:
            if not c.dry_run:
                log.warning("bot_token/chat_ids missing -> falling back to dry run")
            return DryRunNotifier(sink=lambda t: print("\n" + "=" * 62 + "\n" + t + "\n" + "=" * 62))
        return TelegramNotifier(c.bot_token, c.chat_ids)

    def _load_state(self):
        p = self.cfg.state_file
        if p and os.path.exists(p):
            try:
                with open(p) as f:
                    st = json.load(f)
                # restore dedup so a restart does not re-send the same candle
                for k in st.get("fired", []):
                    self.detector._fired[(k[0], int(k[1]))] = int(k[2])
                for k, v in st.get("last_alert", {}).items():
                    self.detector._last_alert[k] = int(v)
                log.info("restored %d dedup entries from %s", len(self.detector._fired), p)
            except Exception as e:
                log.warning("could not load state %s: %s", p, e)

    def _save_state(self):
        p = self.cfg.state_file
        if not p:
            return
        try:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            fired = [[s, o, n] for (s, o), n in self.detector._fired.items()]
            tmp = p + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"saved": int(time.time()), "fired": fired,
                           "last_alert": self.detector._last_alert, **self.state}, f)
            os.replace(tmp, p)
        except Exception as e:
            log.warning("state save failed: %s", e)

    # ------------------------------------------------------ futures (USDT-M)
    def _load_futures_state(self):
        """data/futures_state.json stores the /futures_on - /futures_off choice so
        it survives restarts. Missing file = follow config 'futures_enabled'."""
        try:
            with open(self._fut_state_file) as f:
                v = json.load(f).get("enabled")
            if isinstance(v, bool):
                self.futures_enabled = v
        except Exception:
            pass

    def _save_futures_state(self):
        try:
            os.makedirs(os.path.dirname(self._fut_state_file) or ".", exist_ok=True)
            tmp = self._fut_state_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump({"enabled": self.futures_active()}, f)
            os.replace(tmp, self._fut_state_file)
        except Exception as e:
            log.warning("futures state save failed: %s", e)

    def futures_active(self) -> bool:
        if self.futures_enabled is not None:
            return self.futures_enabled
        return bool(self.cfg.get("futures_enabled", True))

    def set_futures(self, on: bool):
        """Called by the /futures_on and /futures_off commands."""
        self.futures_enabled = bool(on)
        self._save_futures_state()
        if on:
            log.info("futures scanning ENABLED")
            self.refresh_futures(force=True)
        else:
            log.info("futures scanning DISABLED")
            with self._lock:
                self.futures_universe = []

    def refresh_futures(self, force: bool = False) -> int:
        """Perps that have NO spot listing. User rule: spot always wins - a coin
        traded on Binance spot is alerted from spot only, never from futures.
        The shared blacklist.json applies to BOTH markets."""
        ttl = int(self.cfg.get("futures_refresh_minutes", 15)) * 60
        if not force and time.time() - self._futures_ts < ttl and self.futures_universe:
            return len(self.futures_universe)
        raw = self.binance.usdt_futures_symbols()
        if not raw:
            log.error("futures universe refresh returned nothing; keeping %d pairs",
                      len(self.futures_universe))
            return len(self.futures_universe)
        with self._lock:
            spot_bases = {s["base"] for s in self.universe}
        if not spot_bases:
            return 0                        # spot universe not loaded yet - retry next pass
        bl = self.reload_blacklist()
        on_spot = {s["base"] for s in raw if s["base"] in spot_bases}
        bl_hit = {s["base"] for s in raw if s["base"] in bl and s["base"] not in spot_bases}
        fut = [s for s in raw if s["base"] not in spot_bases and s["base"] not in bl]
        fut.sort(key=lambda s: s["symbol"])
        with self._lock:
            self.futures_universe = fut
        self._futures_ts = time.time()
        log.info("futures universe: %d pairs (%d perps total, %d skipped: also on spot, "
                 "%d blacklisted)", len(fut), len(raw), len(on_spot), len(bl_hit))
        return len(fut)

    # --------------------------------------------------------------- universe
    def refresh_universe(self, force: bool = False) -> int:
        ttl = self.cfg.universe_refresh_minutes * 60
        if not force and time.time() - self._universe_ts < ttl and self.universe:
            return len(self.universe)
        syms = self.binance.usdt_spot_symbols()
        if not syms:
            log.error("universe refresh returned nothing; keeping %d symbols", len(self.universe))
            return len(self.universe)
        syms.sort(key=lambda s: s["symbol"])
        bl = self.reload_blacklist()
        if bl:
            hit = sorted(s["base"] for s in syms if s["base"] in bl)
            syms = [s for s in syms if s["base"] not in bl]
            miss = sorted(bl - set(hit))
            log.info("blacklist: %d of %d entries match Binance spot and are excluded: %s",
                     len(hit), len(bl), ", ".join(hit) if hit else "none")
            if miss:
                # the blacklist is a universal list, so entries for other exchanges
                # are expected - only shown at DEBUG level
                log.debug("blacklist: %d entries not on Binance spot (ignored): %s",
                          len(miss), ", ".join(miss))
        with self._lock:
            self.universe = syms
        self._universe_ts = time.time()
        log.info("universe: %d %s spot pairs", len(syms), self.cfg.quote_asset)
        if self.cfg.emulate_duplicate_listings:
            self.detector.duplicate_scan_symbols = self._recent_listings(syms)
            log.info("duplicate-scan emulation: %d recently listed symbols",
                     len(self.detector.duplicate_scan_symbols))
        return len(syms)

    def _recent_listings(self, syms) -> set[str]:
        """Symbols whose first daily candle is newer than `duplicate_listing_days`."""
        cache_path = os.path.join(os.path.dirname(self.cfg.state_file or "."), "listing_ages.json")
        cache = {}
        if os.path.exists(cache_path):
            try:
                cache = json.load(open(cache_path))
            except Exception:
                cache = {}
        cutoff = time.time() - self.cfg.duplicate_listing_days * 86400
        out, now = set(), time.time()
        for s in syms:
            sym = s["symbol"]
            first = cache.get(sym)
            if first is None or (now - cache.get(sym + "_checked", 0)) > 7 * 86400:
                k = self.binance.klines(sym, interval="1d", limit=1, start_time=0)
                first = (k[0].open_time // 1000) if k else None
                cache[sym] = first
                cache[sym + "_checked"] = now
            if first and first > cutoff:
                out.add(sym)
        try:
            os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
            json.dump(cache, open(cache_path, "w"))
        except Exception:
            pass
        return out

    def refresh_bybit(self, force: bool = False) -> int:
        if not self.cfg.include_bybit_link:
            return 0
        ttl = self.cfg.bybit_refresh_minutes * 60
        if not force and time.time() - self._bybit_ts < ttl and self.bybit_bases:
            return len(self.bybit_bases)
        bases = self.bybit_client.spot_usdt_symbols(self.cfg.get("bybit_seed_file", ""))
        if bases:
            with self._lock:
                self.bybit_bases = bases
            self._bybit_ts = time.time()
            log.info("bybit cross-listing: %d spot USDT bases", len(bases))
        else:
            log.warning("bybit lookup unavailable (geo-block?); using %d cached bases",
                        len(self.bybit_bases))
        return len(self.bybit_bases)

    # ------------------------------------------------------------------- scan
    def reload_blacklist(self) -> set:
        """Re-read blacklist.json when it changes, so edits apply without a restart."""
        path = self.cfg.get("blacklist_file") or ""
        try:
            st = os.stat(path) if path and os.path.exists(path) else None
            stamp = (st.st_mtime, st.st_size) if st else (0, 0)
        except OSError:
            stamp = (0, 0)
        if stamp != self._bl_mtime:
            bl, err = load_blacklist(path)
            if err:
                log.error("blacklist not loaded - %s", err)
            else:
                self.blacklist = bl
                if path and os.path.exists(path):
                    log.info("blacklist loaded: %d pairs from %s", len(bl), path)
            self._bl_mtime = stamp
        return self.blacklist

    def check_symbol(self, entry, market: str = "spot") -> Optional[Signal]:
        sym = entry["symbol"]
        if entry["base"] in self.blacklist:      # one blacklist rules both markets
            return None
        if market == "futures":
            k = self.binance.futures_klines(sym, interval=self.cfg.interval, limit=2)
        else:
            k = self.binance.klines(sym, interval=self.cfg.interval, limit=2)
        if k is None:
            self.state["errors"] += 1            # genuine API/network failure
            return None
        if len(k) < 2:
            # brand-new listing: no previous closed candle yet, so there is nothing
            # to compare against. Not an error - it resolves itself within 15 minutes.
            self.detector.counters["nodata"] += 1
            return None
        thr = None
        if market == "futures":
            thr = float(self.cfg.get("futures_threshold_pct") or self.cfg.threshold_pct)
        sig = self.detector.evaluate(entry["base"], sym, k, threshold=thr, market=market)
        if sig:
            self.emit(sig)
        return sig

    def emit(self, sig: Signal) -> None:
        if sig.base in self.blacklist:
            log.info("suppressed blacklisted pair %s", sig.base)
            return
        bybit = self.cfg.include_bybit_link and sig.base in self.bybit_bases
        fut = "Futures" in sig.exchange
        html = render_html(sig, bybit=bybit, affiliate_id=self.cfg.bybit_affiliate_id,
                           group_id=self.cfg.bybit_group_id, exchange=sig.exchange,
                           futures=fut)
        text = render_text(sig, bybit=bybit, exchange=sig.exchange)
        log.info("ALERT %s %s -> %s (%s%%) vol=%s prev=%s",
                 sig.base, sig.p0_str, sig.p1_str, sig.pct_str, sig.vol_str,
                 int(sig.prev_vol))
        try:
            self.notifier.send(html)
            self.state["alerts"] += 1
        except Exception as e:
            log.exception("send failed: %s", e)
            self.state["errors"] += 1
        self._last_text = text

    def scan_once(self) -> int:
        self.reload_blacklist()      # cheap stat check - edits apply on the next pass
        self.refresh_universe()
        self.refresh_bybit()
        with self._lock:
            universe = list(self.universe)
        fired = 0
        mode = self.cfg.mode
        if mode == "fast":
            with ThreadPoolExecutor(max_workers=self.cfg.workers) as ex:
                for sig in ex.map(lambda e: self.check_symbol(e), universe):
                    fired += bool(sig)
        else:                                   # faithful: one sample per 74 s window
            if self.cfg.per_symbol_delay > 0:   # explicit sequential pacing requested
                for e in universe:
                    if STOP.is_set():
                        break
                    if self.check_symbol(e):
                        fired += 1
                    time.sleep(self.cfg.per_symbol_delay)
            else:
                # Sample the whole universe at once, then the run loop waits out the
                # rest of the 74 s window. The measurable property of the original is
                # its 74 s sampling PERIOD; its intra-pass symbol ordering is not
                # observable from outside. Sequential pacing was tried first and is
                # fragile: one slow request stretches the pass from 74 s to 20 min.
                with ThreadPoolExecutor(max_workers=self.cfg.workers) as ex:
                    for sig in ex.map(lambda e: self.check_symbol(e), universe):
                        fired += bool(sig)
        self.detector.prune()
        # ---- Binance futures pass: only coins with NO spot listing (spot wins),
        # ---- same shared blacklist, same 15m candle rule.
        if self.futures_active():
            self.refresh_futures()
            with self._lock:
                funiverse = list(self.futures_universe)
            if funiverse:
                with ThreadPoolExecutor(max_workers=self.cfg.workers) as ex:
                    for sig in ex.map(lambda e: self.check_symbol(e, market="futures"),
                                      funiverse):
                        fired += bool(sig)
        self.state["passes"] += 1
        self._save_state()
        return fired

    # -------------------------------------------------------------------- run
    def run(self, once: bool = False) -> None:
        self.refresh_universe(force=True)
        self.refresh_bybit(force=True)
        if self.futures_active():
            self.refresh_futures(force=True)
        me = self.notifier.me() if hasattr(self.notifier, "me") else None
        log.info("notifier: %s | mode=%s cycle=%.0fs threshold=%.1f%% universe=%d "
                 "futures=%s(%d pairs)",
                 (me or {}).get("username", "?"), self.cfg.mode, self.cfg.cycle_seconds,
                 self.cfg.threshold_pct, len(self.universe),
                 "on" if self.futures_active() else "off", len(self.futures_universe))
        while not STOP.is_set():
            t0 = time.time()
            try:
                fired = self.scan_once()
            except Exception:
                log.exception("pass failed")
                fired = 0
                self.state["errors"] += 1
            dur = time.time() - t0
            c = self.detector.counters
            log.info("pass %d in %.1fs: fired=%d evaluated=%d below=%.0f%% dedup=%d cooldown=%d nodata=%d | total alerts=%d errors=%d",
                     self.state["passes"], dur, fired, c["evaluated"],
                     100 * c["below"] / max(1, c["evaluated"]), c["suppressed"],
                     c["cooldown"], c["nodata"], self.state["alerts"], self.state["errors"])
            if once:
                break
            if self.cfg.mode == "fast":
                wait = max(1.0, self.cfg.cycle_seconds - dur)
            else:
                wait = max(0.5, self.cfg.cycle_seconds - dur)
            STOP.wait(wait)


def setup_logging(cfg):
    lvl = getattr(logging, str(cfg.log_level).upper(), logging.INFO)
    handlers = [logging.StreamHandler(sys.stdout)]
    if cfg.log_file:
        os.makedirs(os.path.dirname(cfg.log_file) or ".", exist_ok=True)
        handlers.append(logging.FileHandler(cfg.log_file))
    logging.basicConfig(level=lvl, format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", handlers=handlers)


def main():
    ap = argparse.ArgumentParser(description="Independent clone of t.me/holder_pump_alert")
    ap.add_argument("--config", default=None)
    ap.add_argument("--once", action="store_true", help="run a single pass and exit")
    ap.add_argument("--dry-run", action="store_true", help="print alerts instead of sending")
    ap.add_argument("--selftest", action="store_true", help="verify formatter vs harvested history")
    ap.add_argument("--test-telegram", action="store_true",
                    help="send one test message to every configured chat_id and exit")
    ap.add_argument("--init-config", action="store_true", help="write a config.json template")
    args = ap.parse_args()

    if args.init_config:
        cfgmod.save_template(args.config or "config.json")
        return

    cfg = cfgmod.load(args.config)
    if args.dry_run:
        cfg.data["dry_run"] = True
    setup_logging(cfg)

    def _sig(*_):
        log.info("shutdown requested")
        STOP.set()
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    if args.selftest:
        from tools.verify_format import main as verify
        verify()
        return

    if args.test_telegram:
        from .notifier import TelegramNotifier
        if not cfg.bot_token or not cfg.chat_ids:
            print("ERROR: set bot_token and chat_ids in config.json (or PUMP_BOT_TOKEN / "
                  "PUMP_CHAT_IDS in .env) first.")
            sys.exit(1)
        n = TelegramNotifier(cfg.bot_token, cfg.chat_ids)
        me = n.me()
        print(f"bot identity : {me}")
        if not me:
            print("FAILED: getMe rejected the token -> check for a copy/paste error.")
            sys.exit(1)
        probe = ("<b>\U0001F680</b> Pump - <b>TEST/USDT</b> [Binance]\n"
                 "<b>\U0001F4B0</b> Price: 1 \u279C 1.06 (+6.0%)\n"
                 "<b>\U0001F4CA</b> Volume: 1000 (+100 %)\n"
                 "Volume increased by 500 <b>\u2B06</b>\n"
                 "Time: 12:00:00 PM <b>\U0001F552</b>\n\n"
                 "<b>\U0001F517</b> <a href=\"https://www.binance.com/en/trade/BTC_USDT\">Pair on Binance.</a>\n\n"
                 "$<b>TEST</b> #TEST\n\n<i>delivery test - your clone is wired up correctly</i>")
        for chat in cfg.chat_ids:
            ok = n.send(probe)
            print(f"  -> chat {chat}: {'SENT' if ok else 'FAILED'}")
            if not ok:
                print("     a channel needs the bot added as an ADMIN with 'Post messages' "
                      "enabled; a private chat needs /start sent to the bot first.")
        sys.exit(0 if n.failed == 0 else 1)

    scanner = Scanner(cfg)
    if not args.once and not cfg.data.get("dry_run") and cfg.bot_token:
        from .commands import CommandListener
        CommandListener(cfg, scanner, STOP).start()
    scanner.run(once=args.once)


if __name__ == "__main__":
    main()
