"""Capital gains tax (CGT) ESTIMATE for an individual investor's listed-share sales.

!! VERIFY THESE RATES !!  Entered from the developer's knowledge, not downloaded. The
Finance Act can change them every budget. The defaults below can be changed on the Settings
page (saved as `cgt_short_pct` / `cgt_long_pct`); check them against your broker bills.

How the estimate works (kept simple on purpose, so it can be checked by hand):
  * A sale takes units from its purchase lots First-In-First-Out (nepse/portfolio.py).
  * Each lot's holding period runs from its purchase date to the sale date, in days. Held
    MORE THAN 365 days = long term (the Gazette wording); 365 days or less = short term. A sale
    exactly 365 days after the purchase is still short term, even across a leap day. Bonus
    shares count from the bonus date.
  * The sale's proceeds after fees are shared out to its lots by units, so the sale's
    commission, SEBON fee and DP charge are deducted once, never twice.
  * Taxable profit of a lot = its share of the proceeds - its cost (purchase price + buy fees).
  * Tax of a lot = rate x taxable profit, rounded to paisa; a lot with a loss or no profit
    pays Rs. 0 and is not offset against other lots or other sales.

Your broker deducts the real CGT at settlement using the WACC cost from MeroShare, so the
real figure can differ. The app always labels it an estimate.
"""
from __future__ import annotations

import pandas as pd

CGT_NOTE = ("Estimated with built-in rates (nepse/tax.py) - your broker's figure uses WACC cost "
            "and may differ.")

CGT_RATES = {
    "short_term": 0.075,   # held 365 days or less
    "long_term": 0.05,     # held more than 365 days
}
LONG_TERM_AFTER_DAYS = 365   # long term = held MORE than this many days
MAX_RATE = 0.5             # a rate above 50% is treated as a typing mistake

# Settings keys (stored as percentages, e.g. "7.5").
SETTING_KEYS = {"short_term": "cgt_short_pct", "long_term": "cgt_long_pct"}


def long_term_from(buy_date) -> pd.Timestamp:
    """First sale date on which a lot bought on `buy_date` counts as long term (day 366)."""
    return pd.Timestamp(buy_date).normalize() + pd.DateOffset(days=LONG_TERM_AFTER_DAYS + 1)


def is_long_term(buy_date, sell_date) -> bool:
    return holding_days(buy_date, sell_date) > LONG_TERM_AFTER_DAYS


def holding_days(buy_date, sell_date) -> int:
    return int((pd.Timestamp(sell_date).normalize() - pd.Timestamp(buy_date).normalize()).days)


def lot_cgt(gain: float, rate: float) -> float:
    """CGT estimate for one lot: rate x gain, and Rs. 0 for a loss or break-even."""
    return round(gain * rate, 2) if gain > 0 else 0.0


def check_rates(rates: dict | None) -> dict:
    """Valid {"short_term", "long_term"} rates (fractions); missing/invalid ones use the defaults."""
    out = dict(CGT_RATES)
    for k, v in (rates or {}).items():
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if k in out and 0 <= v <= MAX_RATE:
            out[k] = v
    return out


def rates_from_settings(get_setting) -> dict:
    """Rates from saved settings (percent strings), e.g. rates_from_settings(db.get_setting)."""
    raw = {}
    for k, key in SETTING_KEYS.items():
        try:
            raw[k] = float(get_setting(key, "")) / 100
        except (TypeError, ValueError):
            pass
    return check_rates(raw)
