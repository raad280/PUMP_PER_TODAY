#!/usr/bin/env python3
"""
Block until the ORIGINAL channel posts a new alert (or the deadline passes),
then print the head-to-head comparison against the clone.

    python -m tools.wait_for_alert --deadline 7200 --baseline 12341
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
URL = "https://t.me/s/holder_pump_alert"
H = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}


def newest():
    try:
        r = requests.get(URL, headers=H, timeout=25)
        if r.status_code != 200:
            return None, None, f"HTTP {r.status_code}"
        ids = [int(x) for x in re.findall(r'data-post="holder_pump_alert/(\d+)"', r.text)]
        if not ids:
            return None, None, "no posts parsed"
        posts = re.findall(r'data-post="holder_pump_alert/(\d+)".*?datetime="([^"]+)"', r.text, re.S)
        newest_id = max(ids)
        ts = None
        for pid, d in posts:
            if int(pid) == newest_id:
                ts = int(dt.datetime.fromisoformat(d).timestamp())
        return newest_id, ts, None
    except Exception as e:                                   # noqa: BLE001
        return None, None, str(e)[:80]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deadline", type=int, default=7200, help="seconds to wait")
    ap.add_argument("--baseline", type=int, default=0, help="msg id to beat (0 = read current)")
    ap.add_argument("--poll", type=int, default=30)
    a = ap.parse_args()

    base, _, err = newest()
    if a.baseline:
        base = a.baseline
    if base is None:
        print(f"cannot read channel: {err}")
        return 2
    t_end = time.time() + a.deadline
    print(f"watching for a new post above id {base}; deadline in {a.deadline//60} min "
          f"({time.strftime('%H:%M:%S', time.gmtime(t_end))} UTC)", flush=True)

    polls = fails = 0
    while time.time() < t_end:
        time.sleep(a.poll)
        nid, ts, err = newest()
        polls += 1
        if nid is None:
            fails += 1
            print(f"  [{time.strftime('%H:%M:%S', time.gmtime())}] poll error: {err}", flush=True)
            continue
        left = int(t_end - time.time())
        if nid > base:
            print(f"\n*** ORIGINAL CHANNEL POSTED  id={nid}  "
                  f"{time.strftime('%H:%M:%S', time.gmtime(ts))} UTC ***\n", flush=True)
            time.sleep(20)          # let the clone finish the pass it is in
            rep = os.path.join(ROOT, "data", "ab_report.json")
            if os.path.exists(rep):
                print(open(rep).read())
            return 0
        if polls % 10 == 0:
            print(f"  [{time.strftime('%H:%M:%S', time.gmtime())}] still {nid} | "
                  f"{left//60}m{left%60:02d}s left | {polls} polls, {fails} errors", flush=True)

    print(f"\nDEADLINE REACHED - no new post from the original channel in {a.deadline//60} min "
          f"(newest id still {base}).", flush=True)
    rep = os.path.join(ROOT, "data", "ab_report.json")
    if os.path.exists(rep):
        print(open(rep).read())
    return 1


if __name__ == "__main__":
    sys.exit(main())
