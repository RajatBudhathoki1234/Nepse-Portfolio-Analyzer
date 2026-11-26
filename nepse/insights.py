"""Plain-language summaries, trade previews and filters for the UI.

Everything here is computed in Python from the portfolio numbers with fixed rules - no AI and
no guessed prices - so it can be tested and the UI only has to display it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from nepse import fees as fee_rules
from nepse import portfolio
from nepse.formatting import npr, pct
from nepse.risk import THRESHOLDS

EPS = 1e-9

GLOSSARY = {
    "LTP": "Last traded price - the latest price downloaded from the market source.",
    "Market value": "Units you hold × LTP. Holdings with no downloaded price are left out.",
    "Cost / invested": "What your current shares cost you, including broker fees. Bonus shares cost Rs. 0.",
    "FIFO": "First in, first out: when you sell, the shares you bought earliest are treated as sold first.",
    "Unrealized P/L": "Profit or loss on shares you still hold, if you sold them at the LTP today.",
    "Realized P/L": "Profit or loss already locked in by selling, after fees, before capital gains tax.",
    "Total P/L": "Unrealized + realized + cash dividends received.",
    "Dividends": "Cash dividends credited to your bank after tax. They don't change units or cost.",
    "CGT": "Capital gains tax on profit from selling shares. The app shows an estimate only.",
    "WACC": "Weighted average cost - the cost MeroShare and brokers use for CGT. It can differ from FIFO.",
    "Weight": "This holding's share of the total market value of your priced holdings.",
    "Volatility": "How much prices jump around, scaled to a year. Higher means bumpier.",
    "Max drawdown": "The biggest fall from a peak to a later low in the period.",
}


class _English:
    """Default formatter/translator. nepse.i18n.UI provides the same methods for Nepali."""

    @staticmethod
    def T(s: str) -> str:
        return s

    npr = staticmethod(npr)
    pct = staticmethod(pct)

    @staticmethod
    def num(x, spec: str) -> str:
        return format(x, spec)

    @staticmethod
    def date(d) -> str:
        return str(pd.Timestamp(d).date())


EN = _English()


# ------------------------------------------------------------------ dashboard summary
def headline(summary: dict, valued: pd.DataFrame, t: dict = THRESHOLDS, ui=EN) -> list[tuple[str, str]]:
    """Short sentences about the portfolio as (material icon, markdown text). Numbers only from inputs."""
    out: list[tuple[str, str]] = []
    total = summary["total_pl"]
    parts = dict(u=ui.npr(summary["unrealized_pl"], sign=True), r=ui.npr(summary["realized_pl"], sign=True),
                 d=ui.npr(summary["dividends_received"]))
    if total >= 0:
        out.append((":material/trending_up:", ui.T(
            "You're **up {total}** overall (unrealized {u}, realized {r}, dividends {d}).").format(
            total=ui.npr(total), **parts)))
    else:
        out.append((":material/trending_down:", ui.T(
            "You're **down {total}** overall (unrealized {u}, realized {r}, dividends {d}).").format(
            total=ui.npr(abs(total)), **parts)))

    if summary.get("day_change"):
        tpl = ("Since the previous close your holdings are up {x}." if summary["day_change"] > 0
               else "Since the previous close your holdings are down {x}.")
        out.append((":material/today:", ui.T(tpl).format(x=ui.npr(abs(summary["day_change"])))))

    priced = valued[valued["market_value"].notna()] if not valued.empty else valued
    if not priced.empty:
        top = priced.loc[priced["weight_pct"].idxmax()]
        w = ui.num(top["weight_pct"], ".1f") + "%"
        if top["weight_pct"] > t["max_single_stock_pct"]:
            text = ui.T("**{sym}** is your biggest holding at {w} of priced value - above the {lim} "
                        "guideline.").format(sym=top["symbol"], w=w,
                                             lim=ui.num(t["max_single_stock_pct"], ".0f") + "%")
        else:
            text = ui.T("**{sym}** is your biggest holding at {w} of priced value.").format(sym=top["symbol"], w=w)
        out.append((":material/pie_chart:", text))
        ranked = priced.dropna(subset=["unrealized_pct"]).sort_values("unrealized_pct")
        if len(ranked) >= 2:
            best, worst = ranked.iloc[-1], ranked.iloc[0]
            out.append((":material/leaderboard:", ui.T(
                "Best: **{b}** ({bp}) · Weakest: **{w}** ({wp}) vs your cost.").format(
                b=best["symbol"], bp=ui.pct(best["unrealized_pct"]),
                w=worst["symbol"], wp=ui.pct(worst["unrealized_pct"]))))

    missing = summary.get("unpriced_symbols") or []
    if missing:
        out.append((":material/help:", ui.T(
            "{n} holding(s) have no downloaded price and are left out of the totals.").format(
            n=ui.num(len(missing), "d"))))
    return out


# ------------------------------------------------------------------ watchlist
def watchlist_view(watch: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """Watched symbols with their latest SAVED prices. Missing prices stay NaN (shown as a dash)."""
    cols = ["symbol", "note", "added_on", "added_price", "ltp", "change_pct", "since_added_pct",
            "low_52w", "high_52w", "range_pos_pct", "market_as_of"]
    if watch is None or watch.empty:
        return pd.DataFrame(columns=cols)
    p = prices if prices is not None and not prices.empty else pd.DataFrame(
        columns=["symbol", "ltp", "prev_close", "change_pct", "high_52w", "low_52w", "market_as_of"])
    p = p[[c for c in ["symbol", "ltp", "prev_close", "change_pct", "high_52w", "low_52w", "market_as_of"]
           if c in p.columns]]
    df = watch.merge(p, on="symbol", how="left", suffixes=("", "_src"))
    for c in ("ltp", "prev_close", "change_pct", "high_52w", "low_52w", "added_price"):
        if c not in df:
            df[c] = float("nan")
        df[c] = pd.to_numeric(df[c], errors="coerce")
    # Today's change from our own two saved prices when we have both; else the source's figure.
    computed = (df["ltp"] - df["prev_close"]) / df["prev_close"].where(df["prev_close"] > 0) * 100
    df["change_pct"] = computed.fillna(df["change_pct"])
    df["since_added_pct"] = (df["ltp"] / df["added_price"].where(df["added_price"] > 0) - 1) * 100
    span = (df["high_52w"] - df["low_52w"]).where(lambda s: s > 0)
    df["range_pos_pct"] = ((df["ltp"] - df["low_52w"]) / span * 100).clip(0, 100)
    if "market_as_of" not in df:
        df["market_as_of"] = None
    return df[cols]


# ------------------------------------------------------------------ add-trade preview
@dataclass
class TradePreview:
    side: str
    held: float                                # units held at the end of the trade date (before it)
    amount: float | None = None                # units × price
    fees: float = 0.0
    fee_breakdown: fee_rules.FeeBreakdown | None = None
    cash: float | None = None                  # you pay (BUY) / you receive (SELL)
    sale_pl: float | None = None               # SELL only: realized P/L of this sale (FIFO)
    sale_cgt: float | None = None              # SELL only: estimated CGT of this sale
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def trade_preview(tx: pd.DataFrame, side: str, symbol: str, trade_date, units: float,
                  price: float, typed_fees: float = 0.0, auto_fees: bool = True, ui=EN) -> TradePreview:
    side, symbol = side.upper(), (symbol or "").strip().upper()
    held = portfolio.held_units(tx, symbol, on=trade_date) if symbol else 0.0
    p = TradePreview(side=side, held=held)
    if not symbol:
        p.problems.append(ui.T("Choose a symbol."))
    if not units or units <= 0:
        p.problems.append(ui.T("Enter the number of units."))
    if side == "BONUS":
        return p
    if not price or price <= 0:
        p.problems.append(ui.T("Enter the price per unit."))
        return p
    p.amount = units * price
    if typed_fees and typed_fees > 0:
        p.fees = float(typed_fees)
    elif auto_fees:
        p.fee_breakdown = fee_rules.trade_fees(p.amount)
        p.fees = p.fee_breakdown.total
    p.cash = p.amount + p.fees if side == "BUY" else p.amount - p.fees
    if side == "SELL" and symbol:
        if units > held + EPS:
            p.problems.append(ui.T("You hold {held} units of {sym} on {d}, so you can't sell {units}.").format(
                held=ui.num(held, "g"), sym=symbol, d=ui.date(trade_date), units=ui.num(units, "g")))
        else:
            before = tx[pd.to_datetime(tx["trade_date"]) <= pd.Timestamp(trade_date)] if not tx.empty else tx
            trial = pd.concat([before, pd.DataFrame([{
                "id": 10**12, "trade_date": str(pd.Timestamp(trade_date).date()), "symbol": symbol,
                "side": "SELL", "units": units, "price": price, "fees": p.fees}])], ignore_index=True)
            sale = portfolio.compute_positions(trial).realized.iloc[-1]
            p.sale_pl, p.sale_cgt = float(sale["realized_pl"]), float(sale["est_cgt"])
    return p


# ------------------------------------------------------------------ transactions filter
def filter_transactions(tx: pd.DataFrame, query: str = "", sides: list[str] | None = None,
                        start=None, end=None) -> pd.DataFrame:
    if tx is None or tx.empty:
        return tx
    out = tx
    q = (query or "").strip().upper()
    if q:
        out = out[out["symbol"].str.contains(q, regex=False)]
    if sides:
        out = out[out["side"].isin([s.upper() for s in sides])]
    d = pd.to_datetime(out["trade_date"])
    if start is not None:
        out = out[d >= pd.Timestamp(start)]
        d = pd.to_datetime(out["trade_date"])
    if end is not None:
        out = out[d <= pd.Timestamp(end)]
    return out


# ------------------------------------------------------------------ one stock
def position_detail(symbol: str, tx: pd.DataFrame, res: portfolio.PortfolioResult,
                    valued: pd.DataFrame, today=None) -> dict:
    """Everything the stock detail panel shows, for one symbol.

    Each open lot also gets `held_days` and `long_term_in_days` (days until the lower long-term
    CGT rate applies; 0 once it does).
    """
    from nepse import tax

    sym = symbol.upper()
    today = pd.Timestamp(today or pd.Timestamp.today().normalize())
    lots = res.lots[res.lots["symbol"] == sym].drop(columns="symbol").reset_index(drop=True)
    lots["held_days"] = [(today - pd.Timestamp(d)).days for d in lots["date"]]
    lots["long_term_in_days"] = [max(tax.LONG_TERM_AFTER_DAYS + 1 - h, 0) for h in lots["held_days"]]
    row = valued[valued["symbol"] == sym]
    realized = res.realized[res.realized["symbol"] == sym] if not res.realized.empty else res.realized
    divs = res.dividends[res.dividends["symbol"] == sym] if not res.dividends.empty else res.dividends
    return {
        "symbol": sym,
        "holding": None if row.empty else row.iloc[0].to_dict(),
        "lots": lots,
        "realized_pl": float(realized["realized_pl"].sum()) if not realized.empty else 0.0,
        "est_cgt": float(realized["est_cgt"].sum()) if not realized.empty else 0.0,
        "dividends": float(divs["amount"].sum()) if not divs.empty else 0.0,
        "transactions": tx[tx["symbol"] == sym].sort_values(["trade_date", "id"], ascending=False)
        if not tx.empty else tx,
    }
