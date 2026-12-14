"""Byte-exact rendering of the alert message (see SPEC.md §4-§5).

``render_text``  -> plain text, used for verification/diffing against the original channel
``render_html``  -> Telegram HTML with exactly the bold entities the original uses
                    (🚀, {BASE}/USDT, 💰, 📊, ⬆, 🕒, 🔗, {BASE}) — nothing else is bold.
"""
from __future__ import annotations

from html import escape
from typing import Optional

BINANCE_URL = "https://www.binance.com/en/trade/{base}_USDT"
BINANCE_FUT_URL = "https://www.binance.com/en/futures/{symbol}"
BYBIT_URL = ("https://www.bybit.com/en/trade/spot/{base}/USDT"
             "?affiliate_id={aid}&group_id={gid}")


def binance_link(base: str) -> str:
    return BINANCE_URL.format(base=base)


def binance_futures_link(symbol: str) -> str:
    """symbol is the full pair, e.g. '1000LUNCUSDT'."""
    return BINANCE_FUT_URL.format(symbol=symbol)


def bybit_link(base: str, affiliate_id: str = "14943", group_id: str = "1436633") -> str:
    return BYBIT_URL.format(base=base, aid=affiliate_id, gid=group_id)


def render_text(sig, bybit: bool = False, affiliate_id: str = "14943",
                group_id: str = "1436633", exchange: str = "Binance") -> str:
    lines = [
        f"\U0001F680 Pump - {sig.base}/{quote()} [{exchange}]",
        f"\U0001F4B0 Price: {sig.p0_str} \u279C {sig.p1_str} ({sig.pct_str}%)",
        f"\U0001F4CA Volume: {sig.vol_str} ({sig.vol_pct_str} %)",
        f"Volume increased by {sig.delta_str} \u2B06",
        f"Time: {sig.time_str} \U0001F552",
        "",
        f"\U0001F517 Pair on {exchange}.",
    ]
    if bybit:
        lines += ["", f"\U0001F517 Pair on Bybit."]
    lines += ["", f"${sig.base} #{sig.base}"]
    return "\n".join(lines)


def quote() -> str:
    return "USDT"


def render_html(sig, bybit: bool = False, affiliate_id: str = "14943",
                group_id: str = "1436633", exchange: str = "Binance",
                futures: bool = False) -> str:
    b = escape(sig.base)
    url = binance_futures_link(sig.symbol) if futures else binance_link(b)
    parts = [
        f"<b>\U0001F680</b> Pump - <b>{b}/{quote()}</b> [{escape(exchange)}]",
        f"<b>\U0001F4B0</b> Price: {escape(sig.p0_str)} \u279C {escape(sig.p1_str)} ({sig.pct_str}%)",
        f"<b>\U0001F4CA</b> Volume: {sig.vol_str} ({sig.vol_pct_str} %)",
        f"Volume increased by {sig.delta_str} <b>\u2B06</b>",
        f"Time: {escape(sig.time_str)} <b>\U0001F552</b>",
        "",
        f'<b>\U0001F517</b> <a href="{url}">Pair on {escape(exchange)}.</a>',
    ]
    if bybit:
        # the original nests the 🔗 *inside* the Bybit anchor — reproduced faithfully
        parts += ["", f'<a href="{bybit_link(b, affiliate_id, group_id)}">'
                      f'<b>\U0001F517</b> Pair on Bybit.</a>']
    parts += ["", f"$<b>{b}</b> #{b}"]
    return "\n".join(parts)
