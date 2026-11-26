"""Turn a MeroShare "My Transaction History" CSV export into draft transactions.

The expected layout (MeroShare -> My Transaction History -> export as CSV) is:
    S.N, Scrip, Transaction Date, Credit Quantity, Debit Quantity,
    Balance After Transaction, History Description
Column names are matched loosely so small wording changes still work. This layout was written
from the developer's knowledge of MeroShare; if a real export differs, adjust COLUMN_ALIASES.

MeroShare records units, not prices. The draft rows therefore have NO price: the user fills
in the price they actually paid or received before anything is saved (we never guess one).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pandas as pd

COLUMN_ALIASES = {
    "symbol": ("scrip", "symbol", "script"),
    "trade_date": ("transaction date", "date"),
    "credit": ("credit quantity", "credit qty", "credit"),
    "debit": ("debit quantity", "debit qty", "debit"),
    "description": ("history description", "description", "remarks"),
}

# (pattern in the description, side, kind). Checked in order; first match wins.
RULES: list[tuple[str, str, str]] = [
    (r"\bON-CR\b", "BUY", "secondary"),
    (r"\bON-DR\b", "SELL", "secondary"),
    (r"BONUS", "BONUS", "bonus"),
    (r"INITIAL PUBLIC OFFERING|\bIPO\b", "BUY", "ipo"),
    (r"\bFPO\b|FURTHER PUBLIC", "BUY", "fpo"),
    (r"RIGHT", "BUY", "rights"),
    (r"AUCTION", "BUY", "auction"),
]


@dataclass
class ParsedHistory:
    rows: pd.DataFrame                       # draft transactions (price is NaN)
    skipped: list[str] = field(default_factory=list)


def _find(cols: dict[str, str], key: str) -> str | None:
    for alias in COLUMN_ALIASES[key]:
        if alias in cols:
            return cols[alias]
    return None


def _qty(x) -> float:
    if x is None or pd.isna(x):
        return 0.0
    s = str(x).replace(",", "").strip()
    if s in ("", "-"):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def classify(description: str) -> tuple[str, str] | None:
    text = str(description or "").upper()
    for pattern, side, kind in RULES:
        if re.search(pattern, text):
            return side, kind
    return None


def parse_transaction_history(df: pd.DataFrame) -> ParsedHistory:
    cols = {str(c).strip().lower(): c for c in df.columns}
    found = {k: _find(cols, k) for k in COLUMN_ALIASES}
    missing = [k for k, v in found.items() if v is None]
    if missing:
        raise ValueError("This doesn't look like a MeroShare transaction history export. Missing "
                         "columns: " + ", ".join(missing) + ".")

    out, skipped = [], []
    for i, r in df.iterrows():
        sym = str(r[found["symbol"]] or "").strip().upper()
        desc = str(r[found["description"]] or "").strip()
        try:
            day = pd.Timestamp(r[found["trade_date"]]).date()
        except (ValueError, TypeError):
            skipped.append(f"Row {i + 1} ({sym or '?'}): unreadable date - skipped.")
            continue
        credit, debit = _qty(r[found["credit"]]), _qty(r[found["debit"]])
        kind = classify(desc)
        if not sym or kind is None:
            skipped.append(f"Row {i + 1} {day} {sym}: '{desc[:40]}' is not a buy, sell or bonus "
                           "(e.g. merger, demat transfer) - skipped, add it by hand if needed.")
            continue
        side, kind_name = kind
        units = debit if side == "SELL" else credit
        if units <= 0:
            skipped.append(f"Row {i + 1} {day} {sym}: {side} with no "
                           f"{'debit' if side == 'SELL' else 'credit'} quantity - skipped.")
            continue
        out.append({"trade_date": day, "symbol": sym, "side": side, "kind": kind_name,
                    "units": units, "price": float("nan"),
                    "fees": 0.0, "notes": f"MeroShare: {desc[:60]}"})
    rows = pd.DataFrame(out, columns=["trade_date", "symbol", "side", "kind", "units", "price",
                                      "fees", "notes"])
    return ParsedHistory(rows.sort_values("trade_date", kind="stable").reset_index(drop=True), skipped)


def missing_prices(rows: pd.DataFrame) -> pd.DataFrame:
    """BUY/SELL rows that still have no price (they cannot be saved)."""
    return rows[rows["side"].isin(["BUY", "SELL"]) & ~(rows["price"] > 0)]


def rows_to_save(rows: pd.DataFrame, auto_fees: bool = True) -> pd.DataFrame:
    """Reviewed rows -> final transactions, ready for PortfolioDB.add_transaction.

    * Buys and bonuses come before sells on the same day, so FIFO sees the shares first.
    * BONUS price is 0. With auto_fees, NEPSE (secondary) buys/sells left at 0 fees get
      nepse.fees.trade_fees; IPO/rights/bonus keep what the user entered.
    """
    from nepse import fees as fee_rules

    if not missing_prices(rows).empty:
        raise ValueError("every BUY and SELL row needs a price before saving")
    out = rows.assign(_o=rows["side"].map({"BUY": 0, "BONUS": 0, "SELL": 1}))
    out = out.sort_values(["trade_date", "_o"], kind="stable").drop(columns="_o").copy()
    out["price"] = [0.0 if s == "BONUS" else float(p) for s, p in zip(out["side"], out["price"])]
    out["fees"] = out["fees"].fillna(0.0).astype(float)
    if auto_fees:
        need = (out["kind"] == "secondary") & (out["fees"] == 0) & (out["price"] > 0)
        out.loc[need, "fees"] = [fee_rules.trade_fees(u * p).total
                                 for u, p in zip(out.loc[need, "units"], out.loc[need, "price"])]
    out["trade_date"] = [str(pd.Timestamp(d).date()) for d in out["trade_date"]]
    return out.reset_index(drop=True)


def mark_duplicates(rows: pd.DataFrame, existing: pd.DataFrame) -> pd.Series:
    """True where a draft row matches a saved transaction (same date, symbol, type, units)."""
    if rows.empty or existing is None or existing.empty:
        return pd.Series(False, index=rows.index)
    seen = {(str(pd.Timestamp(t.trade_date).date()), t.symbol, t.side, float(t.units))
            for t in existing.itertuples()}
    return rows.apply(lambda r: (str(r.trade_date), r.symbol, r.side, float(r.units)) in seen, axis=1)
