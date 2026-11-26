"""Display formatting: Nepali rupees with Nepali/Indian digit grouping (12,34,567).

Kept out of app.py so the rule in CLAUDE.md ("Currency is NPR (Rs.) with Nepali digit
grouping") is covered by tests.
"""
from __future__ import annotations

import pandas as pd

MISSING = "—"


def group_digits(x: float, decimals: int = 0) -> str:
    """Group the absolute value: last 3 digits, then pairs. 1234567 -> '12,34,567'."""
    s = f"{abs(x):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    return whole + (("." + frac) if frac else "")


def npr(x, decimals: int = 0, sign: bool = False) -> str:
    """'Rs. 12,34,567'. Missing values show as a dash; '+' only when sign=True and > 0.

    A value that rounds to zero never shows a sign ('Rs. 0', not '-Rs. 0').
    """
    if x is None or pd.isna(x):
        return MISSING
    out = "Rs. " + group_digits(x, decimals)
    if x < 0 and round(abs(x), decimals) > 0:
        return "-" + out
    return ("+" + out) if sign and round(x, decimals) > 0 else out


def pct(x, sign: bool = True) -> str:
    if x is None or pd.isna(x):
        return MISSING
    return f"{x:+.2f}%" if sign else f"{x:.2f}%"


def fmt_units(x) -> str:
    """Share units: grouped whole numbers, fractional units as-is, 0/missing as a dash."""
    if x is None or pd.isna(x) or x == 0:
        return MISSING
    return group_digits(x, 0) if float(x).is_integer() else f"{x:g}"
