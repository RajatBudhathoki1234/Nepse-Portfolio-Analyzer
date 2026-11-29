"""Capital gains tax (CGT) ESTIMATE for an individual investor's listed-share sales.

!! VERIFY THESE RATES !!  Typed in by hand (from the investor's reading of the budget and the
Nepal Gazette), not downloaded. The Finance Act and Gazette notices can change them at any time.
Rates are stored as dated periods (RATE_PERIODS) for resident individuals, and each sale uses the
period that contains its sale date. On the Settings page you can enter your own rates instead
(saved as `cgt_override_short_pct` / `cgt_override_long_pct`); they then apply to EVERY sale.
Check them against your broker bills.

How the estimate works (kept simple on purpose, so it can be checked by hand):
  * A sale takes units from its purchase lots First-In-First-Out (nepse/portfolio.py).
  * Each lot's holding period runs from its purchase date to the sale date, in days. Held
    MORE THAN 365 days = long term (the Gazette wording); 365 days or less = short term. A sale
    exactly 365 days after the purchase is still short term, even across a leap day. Bonus
    shares count from the bonus date.
  * The sale's proceeds after fees are shared out to its lots by units, so the sale's
    commission, SEBON fee and DP charge are deducted once, never twice.
  * Profit/loss of a lot = its share of the proceeds - its cost (purchase price + buy fees).
  * Gains and losses of all lots in the SAME sale are added up first (`sale_cgt`), separately
    for short- and long-term lots:
      - sale total (short + long) is a loss or break-even -> CGT Rs. 0;
      - one holding period lost money -> that loss is set against the other period's profit,
        and only what is left is taxed, at that period's rate;
      - both made money -> each is taxed at its own rate.
    The sale's CGT is rounded to paisa. Losses are NOT carried to other sales (netting across
    sales has only been proposed). For the per-lot table, each period's tax is shared out to
    its profitable lots in proportion to their profit.

Your broker deducts the real CGT at settlement using the WACC cost from MeroShare, so the
real figure can differ. The app always labels it an estimate.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

CGT_NOTE = ("Estimated with built-in rates (nepse/tax.py) - your broker's figure uses WACC cost "
            "and may differ.")



@dataclass(frozen=True)
class RatePeriod:
    """CGT rates for sales dated start..end (inclusive; None = open-ended)."""
    start: str | None
    end: str | None
    short_term: float      # held 365 days or less
    long_term: float       # held more than 365 days
    label: str             # shown in the breakdown and on Settings (translated in i18n_ne)


# Resident individuals, listed shares. The 2083/84 budget rates apply from 17 Jul 2026 (1 Shrawan 2083,
# start of fiscal year 2083/84; date confirmed by the investor on 28 Nov 2026). Still verify the rates.
RATE_PERIODS = (
    RatePeriod(None, "2026-07-16", 0.075, 0.05, "Until 16 Jul 2026"),
    RatePeriod("2026-07-17", "2026-09-21", 0.10, 0.075, "17 Jul - 21 Sep 2026 (2083/84 budget)"),
    RatePeriod("2026-09-22", None, 0.05, 0.0375, "From 22 Sep 2026 (Nepal Gazette)"),
)
LONG_TERM_AFTER_DAYS = 365   # long term = held MORE than this many days
MAX_RATE = 0.5             # a rate above 50% is treated as a typing mistake

# Settings keys for the optional override (percentages, e.g. "5"; empty = use RATE_PERIODS).
# New names on purpose: the earlier `cgt_short_pct` / `cgt_long_pct` held the old single default
# pair (7.5 / 5) and must not silently replace the dated rates.
SETTING_KEYS = {"short_term": "cgt_override_short_pct", "long_term": "cgt_override_long_pct"}
OVERRIDE_LABEL = "your own rate (Settings)"


def long_term_from(buy_date) -> pd.Timestamp:
    """First sale date on which a lot bought on `buy_date` counts as long term (day 366)."""
    return pd.Timestamp(buy_date).normalize() + pd.DateOffset(days=LONG_TERM_AFTER_DAYS + 1)


def is_long_term(buy_date, sell_date) -> bool:
    return holding_days(buy_date, sell_date) > LONG_TERM_AFTER_DAYS


def holding_days(buy_date, sell_date) -> int:
    return int((pd.Timestamp(sell_date).normalize() - pd.Timestamp(buy_date).normalize()).days)


TERMS = ("short", "long")


def sale_cgt(lot_gains: list[float], lot_terms: list[str], rates: dict) -> tuple[float, list[float], dict]:
    """CGT estimate for ONE sale from its lots' profits/losses and terms ("short" / "long").

    Returns (sale CGT, CGT shared out to each lot, figures for the breakdown). The per-lot
    amounts add up exactly to the sale's CGT (any rounding paisa goes to the largest share).
    """
    net = {t: sum(g for g, tt in zip(lot_gains, lot_terms) if tt == t) for t in TERMS}
    total = net["short"] + net["long"]
    if total <= 0:
        taxable = {"short": 0.0, "long": 0.0}
    elif net["short"] < 0:
        taxable = {"short": 0.0, "long": total}
    elif net["long"] < 0:
        taxable = {"short": total, "long": 0.0}
    else:
        taxable = dict(net)
    tax_by = {t: taxable[t] * rates[f"{t}_term"] for t in TERMS}
    cgt = round(tax_by["short"] + tax_by["long"], 2)
    per_lot = [0.0] * len(lot_gains)
    for t in TERMS:
        winners = [i for i, (g, tt) in enumerate(zip(lot_gains, lot_terms)) if tt == t and g > 0]
        won = sum(lot_gains[i] for i in winners)
        if tax_by[t] > 0 and won > 0:
            for i in winners:
                per_lot[i] = round(tax_by[t] * lot_gains[i] / won, 2)
    if cgt > 0:
        biggest = max(range(len(per_lot)), key=lambda i: per_lot[i])
        per_lot[biggest] = round(per_lot[biggest] + cgt - sum(per_lot), 2)
    detail = {"net_short": net["short"], "net_long": net["long"], "total": total,
              "taxable_short": taxable["short"], "taxable_long": taxable["long"],
              "tax_short": tax_by["short"], "tax_long": tax_by["long"]}
    return cgt, per_lot, detail


def period_for(sale_date) -> RatePeriod:
    """The rate period that contains `sale_date`."""
    d = pd.Timestamp(sale_date).normalize()
    for p in RATE_PERIODS:
        if (p.start is None or d >= pd.Timestamp(p.start)) and (p.end is None or d <= pd.Timestamp(p.end)):
            return p
    raise ValueError(f"no CGT rate period covers {d.date()}")   # RATE_PERIODS must have no gaps


def check_rates(rates: dict | None) -> dict:
    """The valid entries of an override {"short_term"?, "long_term"?} (fractions, 0-50%)."""
    out = {}
    for k, v in (rates or {}).items():
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if k in ("short_term", "long_term") and 0 <= v <= MAX_RATE:
            out[k] = v
    return out


def rates_for(sale_date, overrides: dict | None = None) -> tuple[dict, RatePeriod, list[str]]:
    """Rates for a sale: (rates, its period, which keys came from the Settings override)."""
    p = period_for(sale_date)
    own = check_rates(overrides)
    rates = {"short_term": p.short_term, "long_term": p.long_term, **own}
    return rates, p, sorted(own)


def overrides_from_settings(get_setting) -> dict:
    """The Settings override (percent strings; empty = none), e.g. overrides_from_settings(db.get_setting)."""
    raw = {}
    for k, key in SETTING_KEYS.items():
        try:
            raw[k] = float(get_setting(key, "")) / 100
        except (TypeError, ValueError):
            pass
    return check_rates(raw)
