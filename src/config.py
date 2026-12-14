"""Configuration: JSON file + environment overrides. No third-party deps."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from typing import Optional

DEFAULTS = {
    # --- Telegram -----------------------------------------------------------
    "bot_token": "",                 # from @BotFather
    "chat_ids": [],                  # channel/chat ids; a channel is "-100xxxxxxxxxx"
    "dry_run": True,                 # print instead of send until you are happy

    # --- detection (reverse-engineered values; do not change unless tuning) --
    "interval": "15m",
    "threshold_pct": 6.0,
    "cooldown_seconds": 3600,        # measured 1 h per-symbol cooldown
    "quote_asset": "USDT",

    # --- scan cadence -------------------------------------------------------
    # faithful : one sequential pass, paced so a full cycle ~= cycle_seconds (74s,
    #            exactly like the original) -> same detections, same latency
    # fast     : concurrent passes every cycle_seconds (e.g. 15s) -> catches spikes
    #            the original's 74s sampling misses (more alerts, lower latency)
    "mode": "faithful",
    "cycle_seconds": 74,
    "workers": 16,
    "per_symbol_delay": 0.0,         # faithful mode auto-paces; set >0 to override

    # --- universe refresh ---------------------------------------------------
    "universe_refresh_minutes": 15,
    # Binance USDT-M futures scanning. Only coins with NO Binance spot listing
    # are alerted from futures (spot always wins). The shared blacklist applies
    # to both markets. /futures_on and /futures_off override this at runtime
    # and persist to data/futures_state.json.
    "futures_enabled": True,
    "futures_refresh_minutes": 15,
    "futures_threshold_pct": 6.0,     # same 15m-candle pump rule on futures
    "futures_state_file": "data/futures_state.json",
    "futures_hosts": [],              # empty = fapi.binance.com + www.binance.com fallback
    # pairs to never scan or alert on. File holds a JSON list; entries may be
    # "BTC/USDT", "BTCUSDT" or just "BTC" - all are normalised to the base asset.
    # Re-read automatically when the file changes, so no restart is needed.
    "blacklist_file": "blacklist.json",
    "bybit_refresh_minutes": 60,
    "include_bybit_link": True,
    "bybit_affiliate_id": "14943",   # the original author's tags; replace with your own
    "bybit_group_id": "1436633",
    "bybit_seed_file": "data/bybit_seed.json",

    # --- fidelity options ---------------------------------------------------
    # emulate the original's duplicate scan of freshly-listed pairs (produces the
    # occasional second alert ~1 cycle later). Off by default: it is a quirk, not a feature.
    "emulate_duplicate_listings": False,
    "duplicate_listing_days": 120,

    # --- resilience ---------------------------------------------------------
    "hosts": [],                     # empty = built-in mirror list
    "request_timeout": 10.0,
    "retries": 3,
    "weight_per_minute": 5000,

    # --- persistence / ops --------------------------------------------------
    "state_file": "data/state.json",
    # Telegram user IDs allowed to use bot commands (/coins, /bl_add, ...).
    # Empty = the first user who messages the bot becomes the owner (saved to
    # data/owner.json). Commands only work when the bot runs for real (not
    # --dry-run), and never affect alert posting.
    "owner_ids": [],
    "log_level": "INFO",
    "log_file": "",
}


@dataclass
class Config:
    data: dict = field(default_factory=lambda: dict(DEFAULTS))

    def __getattr__(self, item):
        try:
            return self.data[item]
        except KeyError:
            raise AttributeError(item)

    def get(self, k, default=None):
        return self.data.get(k, default)


def norm_base(entry: str) -> str:
    """'tsla/usdt' | 'TSLA/USDT' | 'TSLAUSDT' | 'TSLA'  ->  'TSLA'"""
    e = str(entry).strip().upper()
    if not e:
        return ""
    if "/" in e:
        e = e.split("/", 1)[0]
    elif e.endswith("USDT"):
        e = e[:-4]
    return e.strip()


def load_blacklist(path: str):
    """Return (set_of_bases, error_or_None). Tolerant of list or dict wrappers."""
    if not path or not os.path.exists(path):
        return set(), None
    try:
        raw = json.load(open(path, encoding="utf-8"))
    except Exception as e:                                   # noqa: BLE001
        return set(), f"{path}: {e}"
    if isinstance(raw, dict):
        for k in ("blacklist", "pairs", "symbols", "exclude"):
            if k in raw:
                raw = raw[k]
                break
    if not isinstance(raw, list):
        return set(), f"{path}: expected a JSON list"
    out = {b for b in (norm_base(x) for x in raw if isinstance(x, (str, int, float))) if b}
    return out, None


def load(path: Optional[str] = None) -> Config:
    cfg = dict(DEFAULTS)
    path = path or os.environ.get("PUMP_CONFIG") or "config.json"
    if os.path.exists(path):
        with open(path) as f:
            user = json.load(f)
        unknown = set(user) - set(DEFAULTS)
        if unknown:
            print(f"[config] warning: unknown keys ignored: {sorted(unknown)}")
        cfg.update(user)
    # env overrides
    env_map = {
        "PUMP_BOT_TOKEN": ("bot_token", str),
        "PUMP_CHAT_IDS": ("chat_ids", lambda v: [x.strip() for x in v.split(",") if x.strip()]),
        "PUMP_DRY_RUN": ("dry_run", lambda v: v.lower() in ("1", "true", "yes", "on")),
        "PUMP_MODE": ("mode", str),
        "PUMP_CYCLE_SECONDS": ("cycle_seconds", float),
        "PUMP_THRESHOLD": ("threshold_pct", float),
        "PUMP_WORKERS": ("workers", int),
        "PUMP_LOG_LEVEL": ("log_level", str),
    }
    for env, (key, cast) in env_map.items():
        if env in os.environ:
            cfg[key] = cast(os.environ[env])
    # .env file (tiny loader, avoids a dependency) - resolved next to this package
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env_path = next((q for q in (os.path.join(root, ".env"), ".env") if os.path.exists(q)), None)
    if env_path:
        for line in open(env_path):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        for env, (key, cast) in env_map.items():
            if env in os.environ and cfg[key] in (DEFAULTS[key], "", []):
                cfg[key] = cast(os.environ[env])
    if not cfg["hosts"]:
        cfg["hosts"] = None
    return Config(cfg)


def save_template(path: str = "config.json") -> None:
    with open(path, "w") as f:
        json.dump(DEFAULTS, f, indent=2)
    print(f"wrote {path}")
