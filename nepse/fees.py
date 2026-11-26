"""NEPSE secondary-market trade fees: broker commission + SEBON fee + DP charge.

!! VERIFY THESE RATES !!  They were entered from the developer's knowledge, not downloaded,
and SEBON revises them from time to time. Check them against one of your own broker bills
(contract notes) and edit this table if anything differs. The app shows RATES_NOTE wherever
it uses these numbers.

Rules applied:
  * Broker commission: one rate for the whole trade amount, chosen by the slab the amount
    falls in (not a marginal/tiered calculation), with a minimum of MIN_COMMISSION.
  * SEBON fee: a flat share of the trade amount.
  * DP charge: a flat amount per scrip per trade (applied to both buys and sells).
  * Not included: capital gains tax (estimated separately in nepse/tax.py).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

RATES_NOTE = ("Fee rates are built into the app (nepse/fees.py) and may be out of date - "
              "check them against your broker bill.")

# (upper limit of trade amount in Rs., commission rate). Amount <= limit uses that rate.
BROKER_COMMISSION_SLABS: list[tuple[float, float]] = [
    (50_000, 0.0036),
    (5_00_000, 0.0033),
    (20_00_000, 0.0031),
    (1_00_00_000, 0.0027),
    (math.inf, 0.0024),
]
MIN_COMMISSION = 10.0
SEBON_FEE_RATE = 0.00015   # 0.015%
DP_CHARGE = 25.0           # Rs. per scrip per trade


@dataclass(frozen=True)
class FeeBreakdown:
    amount: float
    commission_rate: float
    commission: float
    sebon_fee: float
    dp_charge: float

    @property
    def total(self) -> float:
        return round(self.commission + self.sebon_fee + self.dp_charge, 2)


def commission_rate(amount: float) -> float:
    for limit, rate in BROKER_COMMISSION_SLABS:
        if amount <= limit:
            return rate
    return BROKER_COMMISSION_SLABS[-1][1]


def trade_fees(amount: float) -> FeeBreakdown:
    """Fees for one BUY or SELL of `amount` = units x price (Rs.). Each part rounded to paisa."""
    if not amount or amount <= 0:
        raise ValueError("trade amount must be greater than 0")
    rate = commission_rate(amount)
    commission = round(max(amount * rate, MIN_COMMISSION), 2)
    return FeeBreakdown(amount=amount, commission_rate=rate, commission=commission,
                        sebon_fee=round(amount * SEBON_FEE_RATE, 2), dp_charge=DP_CHARGE)
