"""Capital gains tax (CGT) ESTIMATE for an individual investor's listed-share sales.

!! VERIFY THESE RATES !!  Entered from the developer's knowledge, not downloaded. The
Finance Act can change them every budget. Edit CGT_RATES if they differ from your bills.

How the estimate works (kept simple on purpose, so it can be checked by hand):
  * Each sale's FIFO lots are split by holding period: held more than LONG_TERM_AFTER_DAYS
    days = long term, otherwise short term. Bonus shares count from the bonus date.
  * Sale proceeds (after fees) are shared out to lots by units.
  * Tax = rate x gain, separately for the short- and long-term part; a part with a loss
    pays 0 (losses are not offset against other sales).

Your broker deducts the real CGT at settlement using the WACC cost from MeroShare, so the
real figure can differ. The app shows this as an estimate and never subtracts it from P/L.
"""
from __future__ import annotations

CGT_NOTE = ("Estimated with built-in rates (nepse/tax.py) - your broker's figure uses WACC cost "
            "and may differ.")

CGT_RATES = {
    "short_term": 0.075,   # held 365 days or less
    "long_term": 0.05,     # held more than 365 days
}
LONG_TERM_AFTER_DAYS = 365


def is_long_term(holding_days: int) -> bool:
    return holding_days > LONG_TERM_AFTER_DAYS


def estimate_cgt(gain_short: float, gain_long: float) -> float:
    """CGT estimate for one sale, from its short- and long-term gains (Rs.)."""
    return round(max(gain_short, 0.0) * CGT_RATES["short_term"]
                 + max(gain_long, 0.0) * CGT_RATES["long_term"], 2)
