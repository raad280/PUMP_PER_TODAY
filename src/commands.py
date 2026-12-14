"""Telegram command interface for the pump bot (owner-only).

The bot is normally a one-way poster. This module adds a small listener
thread that polls getUpdates and answers commands in private chat:

    /help                - show the command list
    /coins               - list every coin the bot is tracking right now
    /blacklist           - show the blacklist
    /bl_add COIN ...     - add coin(s) to the blacklist
    /bl_del COIN ...     - remove coin(s) from the blacklist

The commands are also registered with setMyCommands, so they pop up in
Telegram's "/" autocomplete menu.

Ownership: commands are locked to one Telegram user. If "owner_ids" in
config.json is empty, the FIRST user who talks to the bot becomes the
owner (persisted to data/owner.json). Pre-set owner_ids to lock it to a
known user from the start. Everyone else gets a refusal, and the bot
keeps posting alerts regardless.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

import requests

from .config import load_blacklist, norm_base

log = logging.getLogger("commands")

HELP_TEXT = (
    "\U0001F916 Pump Alert Bot - commands\n"
    "\n"
    "/coins - list all coins the bot is tracking\n"
    "/blacklist - show the blacklist\n"
    "/bl_add COIN [COIN ...] - add coin(s) to the blacklist\n"
    "    example: /bl_add TSLA BTC\n"
    "/bl_del COIN [COIN ...] - remove coin(s) from the blacklist\n"
    "    example: /bl_del TSLA\n"
    "/futures - show Binance futures status + tracked futures pairs\n"
    "/futures_on - turn ON Binance futures scanning\n"
    "/futures_off - turn OFF Binance futures scanning\n"
    "/help - show this list\n"
    "\n"
    "Notes:\n"
    "- Adding to the blacklist takes effect immediately (coin stops being alerted).\n"
    "- After removing a coin, it is scanned again within ~15 minutes.\n"
    "- The blacklist applies to BOTH spot and futures.\n"
    "- Spot has priority: a coin listed on Binance spot is never alerted from futures.\n"
    "- The same file (blacklist.json) is edited, so manual edits still work."
)

MENU = [
    ("start", "Get started / show commands"),
    ("help", "Show all commands"),
    ("coins", "List all coins being tracked"),
    ("blacklist", "Show blacklisted coins"),
    ("bl_add", "Add coin(s) to blacklist, e.g. /bl_add TSLA"),
    ("bl_del", "Remove coin(s) from blacklist, e.g. /bl_del TSLA"),
    ("futures", "Show futures status + futures pairs"),
    ("futures_on", "Turn ON Binance futures scanning"),
    ("futures_off", "Turn OFF Binance futures scanning"),
]

VALID_SYM = re.compile(r"^[A-Z0-9]{1,20}$")
CHUNK = 3800          # Telegram hard limit is 4096 - stay well under it


class CommandListener:
    """Polls Telegram for commands and answers them (owner only)."""

    def __init__(self, cfg, scanner, stop_event):
        self.cfg = cfg
        self.scanner = scanner
        self.stop = stop_event
        self.token = cfg.bot_token
        self.api = f"https://api.telegram.org/bot{self.token}"
        self.s = requests.Session()
        self.owners = {int(x) for x in (cfg.data.get("owner_ids") or [])
                       if str(x).strip().isdigit()}
        sf = cfg.data.get("state_file") or "data/state.json"
        self._owner_file = os.path.join(os.path.dirname(sf) or ".", "owner.json")
        self._load_owner()
        self._offset = 0
        self._menu_ok = False
        self._menu_ts = 0.0
        self._thread = None

    # ------------------------------------------------------------- lifecycle
    def start(self):
        self._thread = threading.Thread(target=self._run, name="tg-commands",
                                        daemon=True)
        self._thread.start()
        return self._thread

    def _run(self):
        log.info("command interface listening | owners=%s",
                 ", ".join(str(o) for o in sorted(self.owners)) or
                 "none yet - first /start claims ownership")
        while not self.stop.is_set():
            if not self._menu_ok and time.time() - self._menu_ts > 600:
                self._register_menu()
            j = self._api("getUpdates", {
                "offset": self._offset, "timeout": 25,
                "allowed_updates": ["message", "channel_post"]})
            if not j:
                self.stop.wait(3)
                continue
            for upd in j.get("result", []):
                self._offset = max(self._offset, upd["update_id"] + 1)
                try:
                    self._handle(upd)
                except Exception:                                    # noqa: BLE001
                    log.exception("command handler failed")

    # ------------------------------------------------------------------ api
    def _api(self, method, payload):
        for attempt in range(3):
            try:
                r = self.s.post(f"{self.api}/{method}", json=payload, timeout=32)
            except Exception as e:                                   # noqa: BLE001
                log.warning("telegram %s network error: %s", method, e)
                self.stop.wait(2)
                continue
            if r.status_code == 200:
                j = r.json()
                if j.get("ok"):
                    return j
                log.warning("telegram api not ok: %s", j)
                return None
            if r.status_code == 429:
                try:
                    wait = int(r.json()["parameters"]["retry_after"])
                except Exception:                                    # noqa: BLE001
                    wait = 3
                log.warning("flood control, waiting %ss", wait)
                self.stop.wait(wait + 1)
                continue
            if r.status_code == 409:
                # another process is polling getUpdates with this token
                log.warning("getUpdates conflict - is the bot running twice?")
                self.stop.wait(30)
                return None
            log.error("telegram %s -> %s %s", method, r.status_code, r.text[:200])
            return None
        return None

    def _register_menu(self):
        self._menu_ts = time.time()
        payload = {"commands": [{"command": c, "description": d} for c, d in MENU]}
        if self._api("setMyCommands", payload):
            self._menu_ok = True
            log.info("command menu registered (/ autocomplete)")

    def _send(self, chat_id, text):
        for i in range(0, max(1, (len(text) + CHUNK - 1) // CHUNK)):
            piece = text[i * CHUNK:(i + 1) * CHUNK]
            self._api("sendMessage", {"chat_id": chat_id, "text": piece})

    # ---------------------------------------------------------------- owners
    def _load_owner(self):
        try:
            with open(self._owner_file, encoding="utf-8") as f:
                uid = json.load(f).get("owner_id")
            if isinstance(uid, int):
                self.owners.add(uid)
        except Exception:                                            # noqa: BLE001
            pass

    def _save_owner(self, uid):
        self.owners.add(uid)
        try:
            d = os.path.dirname(self._owner_file) or "."
            os.makedirs(d, exist_ok=True)
            tmp = self._owner_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"owner_id": uid}, f)
            os.replace(tmp, self._owner_file)
            log.info("owner claimed by user %s (saved to %s)", uid, self._owner_file)
        except Exception as e:                                       # noqa: BLE001
            log.warning("could not persist owner: %s", e)

    def _authorize(self, user_id, chat_id) -> bool:
        if user_id is None:                     # anonymous channel post
            self._send(chat_id, "\u26D4 Commands work only in private chat with the bot.")
            return False
        if self.owners:
            if user_id in self.owners:
                return True
            self._send(chat_id, "\u26D4 This bot is private. Only its owner can use commands.")
            return False
        # no owner yet -> the first user to talk to the bot claims it
        self._save_owner(user_id)
        self._send(chat_id, "\u2705 You are now the owner of this bot. "
                            "Type /help to see the commands.")
        return True

    # -------------------------------------------------------------- handlers
    def _handle(self, upd):
        msg = upd.get("message") or upd.get("channel_post")
        if not msg or not isinstance(msg.get("text"), str):
            return
        text = msg["text"].strip()
        if not text.startswith("/"):
            return
        chat_id = msg["chat"]["id"]
        user_id = (msg.get("from") or {}).get("id")
        parts = text.split()
        cmd = parts[0].lstrip("/").split("@", 1)[0].lower()
        args = parts[1:]

        if cmd == "start":                       # /start claims ownership too
            if not self._authorize(user_id, chat_id):
                return
            self._send(chat_id, HELP_TEXT)
        elif cmd == "help":
            if self._authorize(user_id, chat_id):
                self._send(chat_id, HELP_TEXT)
        elif cmd in ("coins", "pairs"):
            if self._authorize(user_id, chat_id):
                self._cmd_coins(chat_id)
        elif cmd == "blacklist":
            if self._authorize(user_id, chat_id):
                self._cmd_blacklist(chat_id)
        elif cmd in ("bl_add", "blacklist_add"):
            if self._authorize(user_id, chat_id):
                self._cmd_bl_edit(chat_id, args, add=True)
        elif cmd in ("bl_del", "bl_remove", "blacklist_del", "blacklist_remove"):
            if self._authorize(user_id, chat_id):
                self._cmd_bl_edit(chat_id, args, add=False)
        elif cmd in ("futures", "fut"):
            if self._authorize(user_id, chat_id):
                self._cmd_futures(chat_id)
        elif cmd in ("futures_on", "fut_on"):
            if self._authorize(user_id, chat_id):
                self._cmd_futures_toggle(chat_id, on=True)
        elif cmd in ("futures_off", "fut_off"):
            if self._authorize(user_id, chat_id):
                self._cmd_futures_toggle(chat_id, on=False)
        else:
            # unknown command: only respond to someone who can use the bot
            if self.owners and user_id in self.owners:
                self._send(chat_id, "Unknown command. Type /help for the list.")

    def _cmd_coins(self, chat_id):
        with self.scanner._lock:
            bases = sorted(s["base"] for s in self.scanner.universe)
        if not bases:
            self._send(chat_id, "Still loading the market list - try again in a minute.")
            return
        body = ", ".join(bases)
        head = (f"Tracking {len(bases)} Binance spot pairs "
                f"({len(self.scanner.blacklist)} blacklisted coins excluded):\n\n")
        self._send(chat_id, head + body)
        with self.scanner._lock:
            fbases = sorted(s["base"] for s in self.scanner.futures_universe)
        if fbases:
            self._send(chat_id, f"Plus {len(fbases)} Binance futures-only pairs "
                                f"(futures scanning is ON):\n\n" + ", ".join(fbases))
        elif self.scanner.futures_active():
            self._send(chat_id, "Futures scanning is ON but no futures-only pairs are "
                                "loaded yet (refreshes every ~15 min).")
        else:
            self._send(chat_id, "Binance futures scanning is currently OFF "
                                "(turn on with /futures_on).")

    def _cmd_futures(self, chat_id):
        active = self.scanner.futures_active()
        with self.scanner._lock:
            fbases = sorted(s["base"] for s in self.scanner.futures_universe)
        status = "ON \U0001F7E2" if active else "OFF \U0001F534"
        head = (f"Binance futures scanning: {status}\n"
                f"(spot always wins: coins listed on Binance spot are alerted from "
                f"spot only)\n\n")
        if fbases:
            self._send(chat_id, head + f"Futures-only pairs tracked: {len(fbases)}\n\n"
                        + ", ".join(fbases))
        elif active:
            self._send(chat_id, head + "No futures-only pairs loaded yet - "
                        "the list refreshes every ~15 minutes. Try again shortly.")
        else:
            self._send(chat_id, head + "No futures pairs are being scanned right now.\n"
                        "Turn it on with /futures_on")

    def _cmd_futures_toggle(self, chat_id, on: bool):
        self.scanner.set_futures(on)
        if on:
            with self.scanner._lock:
                n = len(self.scanner.futures_universe)
            if n:
                self._send(chat_id, "\u2705 Binance futures scanning is now ON.\n"
                            f"{n} futures-only pairs are being tracked "
                            "(coins on Binance spot are skipped, spot has priority).")
            else:
                self._send(chat_id, "\u2705 Binance futures scanning is now ON.\n"
                            "Loading the futures pair list - send /futures in a minute "
                            "to see it.")
        else:
            self._send(chat_id, "\U0001F7E2 Binance futures scanning is now OFF.\n"
                        "Spot alerts continue as normal.\n"
                        "Turn it back on anytime with /futures_on")

    def _cmd_blacklist(self, chat_id):
        bl = self.scanner.reload_blacklist()
        if not bl:
            self._send(chat_id, "The blacklist is empty.\n"
                                "Add coins with: /bl_add COIN")
            return
        body = ", ".join(sorted(bl))
        self._send(chat_id, f"Blacklist - {len(bl)} coins:\n\n{body}")

    def _cmd_bl_edit(self, chat_id, args, add: bool):
        if not args:
            self._send(chat_id, "Usage: /bl_" + ("add" if add else "del") +
                      " COIN [COIN ...]\nExample: /bl_" +
                      ("add" if add else "del") + " TSLA")
            return
        path = self.scanner.cfg.get("blacklist_file") or "blacklist.json"
        bases, err = load_blacklist(path)
        if err:
            self._send(chat_id, f"\u26A0 Could not read the blacklist file:\n{err}\n"
                                "Nothing was changed.")
            return

        wanted, invalid = [], []
        for a in args:
            b = norm_base(a)
            (wanted if VALID_SYM.match(b) else invalid).append(b or a)

        if add:
            fresh = [b for b in wanted if b not in bases]
            skip = [b for b in wanted if b in bases]
            bases |= set(fresh)
            msg = ""
            if fresh:
                msg += f"\u2705 Added to blacklist: {', '.join(fresh)}"
            if skip:
                msg += f"\n\u2139 Already blacklisted: {', '.join(skip)}"
            if invalid:
                msg += f"\n\u26A0 Not valid coin names: {', '.join(invalid)}"
        else:
            gone = [b for b in wanted if b in bases]
            miss = [b for b in wanted if b not in bases]
            bases -= set(gone)
            msg = ""
            if gone:
                msg += f"\u2705 Removed from blacklist: {', '.join(gone)}"
            if miss:
                msg += f"\n\u2139 Was not in the blacklist: {', '.join(miss)}"
            if invalid:
                msg += f"\n\u26A0 Not valid coin names: {', '.join(invalid)}"

        # write back in the standard format the loader expects
        try:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(sorted(f"{b}/USDT" for b in bases), f, indent=2)
                f.write("\n")
            os.replace(tmp, path)
        except Exception as e:                                       # noqa: BLE001
            self._send(chat_id, f"\u26A0 Could not write the blacklist file: {e}")
            return

        msg = msg.lstrip("\n")
        msg += f"\nBlacklist now has {len(bases)} coins."
        msg += ("\nChanges apply immediately - the coin stops being alerted."
                if add else
                "\nIt will be scanned again within ~15 minutes.")
        self._send(chat_id, msg)

        # make the running scanner pick it up right away (both markets)
        try:
            self.scanner.reload_blacklist()
            self.scanner.refresh_universe(force=True)
            if hasattr(self.scanner, "refresh_futures") and self.scanner.futures_active():
                self.scanner.refresh_futures(force=True)
        except Exception:                                            # noqa: BLE001
            log.exception("post-edit refresh failed (next cycle will catch up)")
