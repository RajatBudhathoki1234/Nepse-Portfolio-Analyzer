"""Portfolio value over time, from your transactions and SAVED daily closing prices.

For every trading day that appears in the saved price history:
  * holdings, cost, realized P/L and dividends are taken as they stood at the END of that day
    (the same FIFO rules as nepse.portfolio);
  * each holding is valued at its own close that day, or its last earlier saved close when it
    did not trade that day (a real price, never an estimate);
  * if any stock held that day has no saved close on or before it, the day is LEFT OUT and
    reported - we never guess a value.

Columns: date, market_value, cost, unrealized_pl, realized_pl, dividends, total_pl.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

import pandas as pd

from nepse import portfolio

EPS = 1e-9


@dataclass
class ValueHistory:
    daily: pd.DataFrame
    skipped_days: int = 0
    missing_symbols: list[str] = field(default_factory=list)   # held but no saved history


def _snapshots(tx: pd.DataFrame) -> list[tuple[pd.Timestamp, dict, dict, float, float]]:
    """(date, units by symbol, cost by symbol, realized to date, dividends to date) after each trade day."""
    tx = tx.copy()
    tx["trade_date"] = pd.to_datetime(tx["trade_date"])
    out = []
    for day in sorted(tx["trade_date"].unique()):
        res = portfolio.compute_positions(tx[tx["trade_date"] <= day])
        h = res.holdings
        out.append((pd.Timestamp(day),
                    dict(zip(h["symbol"], h["units"])), dict(zip(h["symbol"], h["cost_basis"])),
                    float(res.realized["realized_pl"].sum()) if not res.realized.empty else 0.0,
                    float(res.dividends["amount"].sum()) if not res.dividends.empty else 0.0))
    return out


def value_history(tx: pd.DataFrame, closes: dict[str, pd.Series]) -> ValueHistory:
    """`closes`: symbol -> Series of closing prices indexed by date (from saved price history)."""
    empty = pd.DataFrame(columns=["date", "market_value", "cost", "unrealized_pl", "realized_pl",
                                  "dividends", "total_pl"])
    if tx is None or tx.empty:
        return ValueHistory(empty)
    snaps = _snapshots(tx)
    closes = {s: c.dropna().sort_index() for s, c in closes.items() if c is not None and not c.dropna().empty}
    for s, c in closes.items():
        c.index = pd.to_datetime(c.index)
    days = sorted({d for c in closes.values() for d in c.index if d >= snaps[0][0]})
    ever_held = {s for _, units, *_ in snaps for s, u in units.items() if u > EPS}

    rows, skipped, missing, i = [], 0, set(), -1
    for day in days:
        while i + 1 < len(snaps) and snaps[i + 1][0] <= day:
            i += 1
        _, units, cost, realized, divs = snaps[i]
        value, ok = 0.0, True
        for sym, u in units.items():
            if u <= EPS:
                continue
            c = closes.get(sym)
            px = c[c.index <= day] if c is not None else None
            if px is None or px.empty:
                ok = False
                missing.add(sym)
                break
            value += u * float(px.iloc[-1])
        if not ok:
            skipped += 1
            continue
        total_cost = float(sum(cost.values()))
        rows.append({"date": day.date(), "market_value": value, "cost": total_cost,
                     "unrealized_pl": value - total_cost, "realized_pl": realized, "dividends": divs,
                     "total_pl": value - total_cost + realized + divs})
    never = sorted(s for s in ever_held if s not in closes)
    return ValueHistory(pd.DataFrame(rows) if rows else empty, skipped, sorted(missing | set(never)))


def period_change(daily: pd.DataFrame, days: int) -> dict | None:
    """Compare the latest day with the last day at least `days` calendar days earlier.

    `profit_change` = change in total P/L (what you earned in the period; buying more shares does
    not count as profit). `value_change` = change in market value (includes new money put in).
    """
    if daily is None or len(daily) < 2:
        return None
    d = daily.assign(date=pd.to_datetime(daily["date"])).sort_values("date")
    now = d.iloc[-1]
    before = d[d["date"] <= now["date"] - timedelta(days=days)]
    if before.empty:
        return None
    then = before.iloc[-1]
    base = then["cost"] if then["cost"] else None
    return {"then_date": then["date"].date(), "now_date": now["date"].date(),
            "value_change": float(now["market_value"] - then["market_value"]),
            "profit_change": float(now["total_pl"] - then["total_pl"]),
            "profit_change_pct_of_cost": float((now["total_pl"] - then["total_pl"]) / base * 100) if base else None}
