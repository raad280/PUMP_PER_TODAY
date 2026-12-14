"""Faithful emulation of JavaScript number formatting.

The original bot is Node.js, so its output can only be reproduced byte-for-byte by
replicating JS semantics rather than Python's:

  * ``toFixed(1)``  -> rounds the EXACT binary double, ties AWAY from zero
                       (Python's round() is banker's rounding: round(6.25,1)==6.2, JS gives 6.3)
  * ``Math.round``  -> floor(x + 0.5), i.e. ties toward +Infinity
  * ``x / 0``       -> Infinity / -Infinity / NaN instead of raising
  * ``String(num)`` -> exponential below 1e-6; the bot avoids it for prices by
                       stripping trailing zeros off the API's decimal STRING instead.
"""
from __future__ import annotations

import math
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

INF = float("inf")


def js_div(a: float, b: float) -> float:
    """JS ``a / b`` — never raises, yields Infinity/-Infinity/NaN."""
    if b == 0:
        if a == 0:
            return float("nan")
        return INF if a > 0 else -INF
    return a / b


def js_to_fixed(x: float, digits: int = 1) -> str:
    """JS ``Number.prototype.toFixed(digits)``.

    Per ECMA-262: pick the integer n minimising |n/10^d - x|, ties -> the larger n.
    Operating on Decimal(float) uses the exact binary value, matching V8.
    """
    if isinstance(x, float) and (math.isnan(x)):
        return "NaN"
    if x in (INF, -INF):
        return "Infinity" if x > 0 else "-Infinity"
    q = Decimal(1).scaleb(-digits)
    d = Decimal(x).quantize(q, rounding=ROUND_HALF_UP)
    return f"{d:.{digits}f}"


def js_math_round(x: float) -> float:
    """JS ``Math.round`` = floor(x + 0.5); Infinity/NaN pass through."""
    if math.isnan(x):
        return float("nan")
    if x in (INF, -INF):
        return x
    return math.floor(x + 0.5)


def js_round_str(x: float) -> str:
    """``String(Math.round(x))`` — integer rendering for the volume fields."""
    r = js_math_round(x)
    if math.isnan(r):
        return "NaN"
    if r == INF:
        return "Infinity"
    if r == -INF:
        return "-Infinity"
    return str(int(r)) if r == int(r) else repr(r)


def signed_fixed(x: float, digits: int = 1) -> str:
    """`x >= 0 ? '+' + x.toFixed(d) : x.toFixed(d)` — the bot's sign convention.

    Sign is taken from the PRE-rounded value, so -0.4 renders as "-0" (observed 5x in
    the channel) and +0.4 as "+0" (observed 7x). Infinity renders as "+Infinity"
    (observed 3x, from a division by a zero previous-candle volume).
    """
    body = js_to_fixed(x, digits)
    if body.startswith("-"):
        return body
    return "+" + body


def strip_zeros(num_str: str) -> str:
    """Price formatting: ``"0.00958000" -> "0.00958"``, ``"2065.00000000" -> "2065"``.

    Works on the exchange's decimal STRING so sub-micro prices never flip to
    exponential notation (BTTC prints 0.00000026, not 2.6e-7).
    """
    s = str(num_str).strip()
    if not s:
        return s
    neg = s.startswith("-")
    if neg:
        s = s[1:]
    if "e" in s or "E" in s:                      # defensive: expand any exponent form
        try:
            s = format(Decimal(s), "f")
        except InvalidOperation:
            pass
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return ("-" + s) if neg and s not in ("", "0") else (s or "0")


def price_str(value) -> str:
    """Accept either the raw API string or a float and render it the way the bot does."""
    if isinstance(value, str):
        return strip_zeros(value)
    return strip_zeros(format(Decimal(repr(float(value))), "f"))
