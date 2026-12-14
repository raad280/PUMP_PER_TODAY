"""Telegram delivery via the Bot HTTP API (no third-party dependency).

Handles 429 flood control with the server-provided retry_after, retries transient
errors, and can fan out to several chats/channels.
"""
from __future__ import annotations

import logging
import time
from typing import Iterable, Optional

import requests

log = logging.getLogger("notifier")
API = "https://api.telegram.org/bot{token}/{method}"


class TelegramNotifier:
    def __init__(self, token: str, chat_ids: Iterable[str], disable_preview: bool = True,
                 timeout: float = 15.0, max_tries: int = 4):
        self.token = token
        self.chat_ids = [str(c) for c in chat_ids]
        self.disable_preview = disable_preview
        self.timeout = timeout
        self.max_tries = max_tries
        self.s = requests.Session()
        self.sent = 0
        self.failed = 0

    def _call(self, method: str, payload: dict) -> Optional[dict]:
        url = API.format(token=self.token, method=method)
        for attempt in range(self.max_tries):
            try:
                r = self.s.post(url, json=payload, timeout=self.timeout)
            except Exception as e:
                log.warning("telegram %s network error: %s", method, e)
                time.sleep(1.5 * (attempt + 1))
                continue
            if r.status_code == 200:
                j = r.json()
                if j.get("ok"):
                    return j
                log.warning("telegram api not ok: %s", j)
            elif r.status_code == 429:
                try:
                    wait = int(r.json()["parameters"]["retry_after"])
                except Exception:
                    wait = 3
                log.warning("telegram flood control, waiting %ss", wait)
                time.sleep(wait + 0.4)
                continue
            else:
                log.error("telegram %s -> %s %s", method, r.status_code, r.text[:300])
                if 400 <= r.status_code < 500 and r.status_code != 429:
                    return None
            time.sleep(1.0 * (attempt + 1))
        return None

    def me(self) -> Optional[dict]:
        j = self._call("getMe", {})
        return j.get("result") if j else None

    def send(self, text: str, parse_mode: Optional[str] = "HTML") -> bool:
        ok = True
        for chat in self.chat_ids:
            payload = {"chat_id": chat, "text": text}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if self.disable_preview:
                payload["disable_web_page_preview"] = True
            if self._call("sendMessage", payload):
                self.sent += 1
            else:
                self.failed += 1
                ok = False
            if len(self.chat_ids) > 1:
                time.sleep(0.06)          # stay well inside 20 msg/min per group
        return ok


class DryRunNotifier:
    """Prints instead of sending — used for backtests and --dry-run."""

    def __init__(self, sink=print):
        self.sink = sink
        self.sent = 0
        self.failed = 0
        self.messages: list[str] = []

    def me(self):
        return {"username": "dry-run"}

    def send(self, text: str, parse_mode: Optional[str] = "HTML") -> bool:
        self.messages.append(text)
        self.sent += 1
        self.sink(text)
        return True
