#!/usr/bin/env python3
"""
LIVE A/B COMPARATOR — the only way to honestly measure agreement with the original.

Runs the clone's detector in-process while polling t.me/s/holder_pump_alert for the
original's new posts, then matches alerts on (base asset, 15m candle) and keeps a
running score:

    matched   both fired for the same candle
    clone_only  clone fired, channel did not  (often the original's own 74 s sampling
                                             miss, or its 1 h cooldown landing differently)
    chan_only   channel fired, clone did not  (a real gap -> investigate)

    python -m tools.live_compare --config config.json --report-every 300
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.config import load
from src.formatter import render_text
from src.main import Scanner, STOP
from src.notifier import TelegramNotifier

log = logging.getLogger("ab")
EVENTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "data", "ab_events.jsonl")


def persist(side, key, rec):
    """Append-only event log so a crash or restart never loses history."""
    try:
        os.makedirs(os.path.dirname(EVENTS), exist_ok=True)
        with open(EVENTS, "a", encoding="utf-8") as f:
            f.write(json.dumps({"side": side, "base": key[0], "candle": key[1], **rec}) + "\n")
    except Exception as e:                                   # noqa: BLE001
        log.warning("could not persist event: %s", e)


def load_events():
    """Return (channel_events, clone_events) rebuilt from disk."""
    ch, cl = {}, {}
    if not os.path.exists(EVENTS):
        return ch, cl
    for line in open(EVENTS, encoding="utf-8"):
        try:
            r = json.loads(line)
        except Exception:                                    # noqa: BLE001
            continue
        key = (r["base"], r["candle"])
        rec = {k: v for k, v in r.items() if k not in ("side", "base", "candle")}
        (ch if r["side"] == "channel" else cl).setdefault(key, []).append(rec)
    return ch, cl
CHANNEL = "holder_pump_alert"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --------------------------------------------------------------- channel watcher
def fetch_latest(limit_pages: int = 2):
    import requests
    from bs4 import BeautifulSoup
    out = []
    url = f"https://t.me/s/{CHANNEL}"
    for _ in range(limit_pages):
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code != 200:
                break
        except Exception as e:
            log.warning("channel fetch failed: %s", e)
            break
        soup = BeautifulSoup(r.text, "lxml")
        for msg in soup.select(".tgme_widget_message.js-widget_message"):
            post = msg.get("data-post", "")
            body = msg.select_one(".tgme_widget_message_text")
            t = msg.select_one("time")
            if not body or not t:
                continue
            for br in body.find_all("br"):          # real line breaks only
                br.replace_with("\n")
            txt = re.sub(r"[ \t]+", " ", body.get_text())
            txt = re.sub(r" *\n *", "\n", txt).strip()
            m = re.search(r"Pump - (.+?)/USDT", txt)
            if not m:
                continue
            out.append({"id": int(post.split("/")[-1]) if "/" in post else 0,
                        "ts": int(__import__("datetime").datetime.fromisoformat(t["datetime"]).timestamp()),
                        "base": m.group(1), "text": txt})
        break
    return out


class ChannelWatcher(threading.Thread):
    def __init__(self, poll_s=25):
        super().__init__(daemon=True)
        self.poll_s = poll_s
        self.events = {}          # (base, candle_open_s) -> [msg]
        self.last_id = 0
        self.lock = threading.Lock()

    def run(self):
        seen_ids = set()
        # seed with what is currently on the page so we only count NEW posts
        for m in fetch_latest():
            seen_ids.add(m["id"])
            self.last_id = max(self.last_id, m["id"])
        log.info("channel watcher started at msg id %d", self.last_id)
        while not STOP.is_set():
            for m in fetch_latest():
                if m["id"] in seen_ids:
                    continue
                seen_ids.add(m["id"])
                self.last_id = max(self.last_id, m["id"])
                key = (m["base"], ((m["ts"] - 1) // 900) * 900)
                with self.lock:
                    self.events.setdefault(key, []).append(m)
                persist("channel", key, m)
                log.info("CHANNEL  %-10s candle %s  id=%d", m["base"],
                         time.strftime("%H:%M", time.gmtime(key[1])), m["id"])
            STOP.wait(self.poll_s)

    def snapshot(self):
        with self.lock:
            return dict(self.events)


# --------------------------------------------------------------------- clone side
class RecordingScanner(Scanner):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.events = {}
        self.lock = threading.Lock()

    def emit(self, sig):
        super().emit(sig)
        key = (sig.base, sig.candle_open_ms // 1000)
        rec = {"ts": sig.ts, "text": render_text(sig), "pct": round(sig.pct, 2)}
        with self.lock:
            self.events.setdefault(key, []).append(rec)
        persist("clone", key, rec)
        log.info("CLONE    %-10s candle %s  pct=%.2f", sig.base,
                 time.strftime("%H:%M", time.gmtime(key[1])), sig.pct)


NOTIFIED = os.path.join(ROOT, "data", "ab_notified.json")


def _line(txt, want):
    for ln in txt.split("\n"):
        if ln.strip().startswith(want):
            return ln.strip()
    return ""


def notify_changes(ch, cl, notifier, running):
    """Send a Telegram update whenever an event appears or changes status."""
    try:
        prev = json.load(open(NOTIFIED)) if os.path.exists(NOTIFIED) else {}
    except Exception:                                          # noqa: BLE001
        prev = {}
    now, changed = {}, []
    for k in set(ch) | set(cl):
        st = "matched" if (k in ch and k in cl) else ("clone_only" if k in cl else "channel_only")
        kk = f"{k[0]}|{k[1]}"
        now[kk] = st
        if prev.get(kk) != st:
            changed.append((k, st))
    if not changed:
        return running
    n_match = sum(1 for v in now.values() if v == "matched")
    n_clone = sum(1 for v in now.values() if v == "clone_only")
    n_chan = sum(1 for v in now.values() if v == "channel_only")
    for k, st in changed:
        base, candle = k
        when = time.strftime("%H:%M", time.gmtime(candle))
        head = {"matched": "MATCH  - both bots fired on the same candle",
                "clone_only": "CLONE ONLY  - the original has not posted this (yet)",
                "channel_only": "MISSED  - the original fired, the clone did not"}[st]
        icon = {"matched": "\u2705", "clone_only": "\U0001f505", "channel_only": "\u274c"}[st]
        body = [f"{icon} A/B {head}", f"{base}/USDT   15m candle {when} UTC", ""]
        if k in cl:
            body += ["CLONE:", cl[k][0]["text"], ""]
        if k in ch:
            body += ["ORIGINAL CHANNEL:", ch[k][0]["text"], ""]
        body += ["", f"running score: {n_match} matched / {n_chan} missed / {n_clone} clone-only"]
        msg = "\n".join(body)
        print("\n" + "=" * 68 + "\n" + msg + "\n" + "=" * 68, flush=True)
        if notifier:
            notifier.send(msg, parse_mode=None)
        running["matched"], running["clone_only"], running["channel_only"] = n_match, n_clone, n_chan
    try:
        os.makedirs(os.path.dirname(NOTIFIED), exist_ok=True)
        json.dump(now, open(NOTIFIED, "w"))
    except Exception as e:                                     # noqa: BLE001
        log.warning("could not save notified state: %s", e)
    return running


def _norm(t):
    """Channel HTML -> our plain text, comparable line by line."""
    out = []
    for ln in re.sub(r"[ \t]+", " ", t).strip().split("\n"):
        ln = ln.strip()
        out.append(ln)
    # the clone ships with include_bybit_link=false (user choice), so the channel's
    # extra "Pair on Bybit." line is excluded from the comparison, not counted as a diff
    return [l for l in out if l and l != "Pair on Bybit."]


def report(watcher, scanner, path):
    ch, cl = watcher.snapshot(), scanner.events
    keys = set(ch) | set(cl)
    matched = {k for k in keys if k in ch and k in cl}
    clone_only = {k for k in cl if k not in ch}
    chan_only = {k for k in ch if k not in cl}
    n = len(keys)
    agree = 100 * len(matched) / n if n else 0.0
    rec = 100 * len(matched) / len(ch) if ch else 0.0
    lines = [
        "=" * 68,
        f"LIVE A/B  uptime={int(time.time()-scanner.state['started'])//60} min  "
        f"channel_events={len(ch)}  clone_events={len(cl)}",
        f"matched={len(matched)}  clone_only={len(clone_only)}  channel_only={len(chan_only)}",
        f"AGREEMENT (Jaccard)      : {agree:.2f}%",
        f"RECALL of channel alerts : {rec:.2f}%",
        "=" * 68,
    ]
    ident = 0
    if matched:
        lines.append("")
        lines.append("TEXT COMPARISON on matched candles:")
        for k in sorted(matched):
            a, b = ch[k][0], cl[k][0]
            la, lb = _norm(a["text"]), _norm(b["text"])
            same = la == lb
            ident += same
            off = b["ts"] - a["ts"]
            lines.append(f"   {k[0]:10s} {time.strftime('%m-%d %H:%M', time.gmtime(k[1]))}"
                         f"   {'IDENTICAL' if same else 'DIFFERS  '}"
                         f"   theirs {time.strftime('%H:%M:%S', time.gmtime(a['ts']))}"
                         f" vs mine {time.strftime('%H:%M:%S', time.gmtime(b['ts']))} ({off:+d}s)")
            if not same:
                for i in range(max(len(la), len(lb))):
                    x = la[i] if i < len(la) else "<missing>"
                    y = lb[i] if i < len(lb) else "<missing>"
                    if x != y:
                        lines.append(f"        channel: {x}")
                        lines.append(f"        clone  : {y}")
        lines.append(f"   -> {ident}/{len(matched)} messages byte-identical"
                     f"   (Bybit link line excluded per config)")
    if chan_only:
        lines.append("channel_only (clone MISSED these):")
        for k in sorted(chan_only)[-15:]:
            lines.append(f"   {k[0]:10s} {time.strftime('%m-%d %H:%M', time.gmtime(k[1]))}")
    if clone_only:
        lines.append("clone_only (clone found extra pumps):")
        for k in sorted(clone_only)[-15:]:
            lines.append(f"   {k[0]:10s} {time.strftime('%m-%d %H:%M', time.gmtime(k[1]))}")
    txt = "\n".join(lines)
    print("\n" + txt, flush=True)
    json.dump({"agreement": agree, "recall": rec, "matched": len(matched),
               "text_identical": ident,
               "matched_detail": [[list(k), ch[k][0]["text"], cl[k][0]["text"],
                                   ch[k][0]["ts"], cl[k][0]["ts"]] for k in sorted(matched)],
               "clone_only": sorted([list(k) for k in clone_only]),
               "chan_only": sorted([list(k) for k in chan_only]),
               "ts": int(time.time())},
              open(path, "w"), indent=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.json")
    ap.add_argument("--report-every", type=int, default=300, help="seconds between reports")
    ap.add_argument("--notify", action="store_true",
                    help="push every match / mismatch to your Telegram as it happens")
    ap.add_argument("--notify-chat", default="",
                    help="chat id for A/B updates (default: the config chat_ids). "
                         "Use your own private chat id to keep these out of your alert channel")
    a = ap.parse_args()
    cfg = load(a.config)
    cfg.data["dry_run"] = True                  # A/B mode never double-posts
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
                        datefmt="%H:%M:%S",
                        handlers=[logging.StreamHandler(sys.stdout)] +
                                 ([logging.FileHandler(cfg.log_file)] if cfg.log_file else []))
    notifier = None
    if a.notify:
        targets = [a.notify_chat] if a.notify_chat else list(cfg.chat_ids)
        if cfg.bot_token and targets:
            notifier = TelegramNotifier(cfg.bot_token, targets)
            log.info("A/B notifications ON -> %s", ", ".join(targets))
        else:
            log.warning("--notify given but bot_token/chat_ids are empty; "
                        "updates will only be printed here")

    w = ChannelWatcher()
    sc = RecordingScanner(cfg)
    ch0, cl0 = load_events()
    if ch0 or cl0:
        with w.lock:
            w.events.update(ch0)
        with sc.lock:
            sc.events.update(cl0)
        log.info("restored from data/ab_events.jsonl: %d channel events, %d clone events",
                 len(ch0), len(cl0))
    w.start()
    path = os.path.join(ROOT, "data", "ab_report.json")
    running = {"matched": 0, "clone_only": 0, "channel_only": 0}
    threading.Timer(1.0, lambda: None).start()

    def loop():
        while not STOP.is_set():
            sc.refresh_universe(); sc.refresh_bybit()
            t0 = time.time()
            try:
                sc.scan_once()
            except Exception:
                log.exception("pass failed")
            c = sc.detector.counters
            log.info("heartbeat pass %d: evaluated=%d below_thresh=%d nodata=%d fired=%d | "
                     "channel_msgs_seen=%d clone_events=%d",
                     sc.state["passes"], c["evaluated"], c["below"], c["nodata"],
                     sc.state.get("alerts", 0), len(w.events), len(sc.events))
            notify_changes(w.snapshot(), dict(sc.events), notifier, running)
            if sc.state["passes"] % max(1, int(a.report_every / max(1, cfg.cycle_seconds))) == 0:
                report(w, sc, path)
            STOP.wait(max(1.0, cfg.cycle_seconds - (time.time() - t0)))
        report(w, sc, path)

    try:
        loop()
    except KeyboardInterrupt:
        STOP.set()
        report(w, sc, path)


if __name__ == "__main__":
    main()
