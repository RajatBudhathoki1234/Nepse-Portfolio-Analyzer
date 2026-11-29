"""Plain-language summaries, trade previews and filters for the UI.

Everything here is computed in Python from the portfolio numbers with fixed rules - no AI and
no guessed prices - so it can be tested and the UI only has to display it.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from nepse import fees as fee_rules
from nepse import portfolio
from nepse.breakdown import Breakdown, buy_breakdown, sell_breakdown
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
    # With holdings but no downloaded price at all, unrealized P/L is unknown: say "—", not "Rs. 0".
    unknown = not valued.empty and "market_value" in valued and valued["market_value"].notna().sum() == 0
    parts = dict(u="—" if unknown else ui.npr(summary["unrealized_pl"], sign=True),
                 r=ui.npr(summary["realized_pl"], sign=True), d=ui.npr(summary["dividends_received"]))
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


# ------------------------------------------------------------------ first run
ONBOARDING = ("prices", "trades", "dashboard")


def onboarding_steps(has_prices: bool, has_trades: bool) -> list[dict]:
    """The three 'get started' steps with a state each: done / current / todo.

    Exactly one step is 'current' until all are done: the first one not done yet. Step 3 (read the
    dashboard) is done once both prices and trades exist - that is when the guide disappears."""
    done = {"prices": bool(has_prices), "trades": bool(has_trades)}
    done["dashboard"] = done["prices"] and done["trades"]
    steps, current_given = [], False
    for key in ONBOARDING:
        if done[key]:
            state = "done"
        elif not current_given:
            state, current_given = "current", True
        else:
            state = "todo"
        steps.append({"key": key, "state": state})
    return steps


def onboarding_progress(steps: list[dict]) -> tuple[int, int]:
    return sum(s["state"] == "done" for s in steps), len(steps)


def dashboard_status(summary: dict, total_return_pct, flag_count: int, ui=EN) -> str:
    """One plain sentence for the dashboard header: how am I doing, and is there anything to look at.
    Words carry the direction ('up' / 'down'), so it never depends on colour."""
    if not summary.get("holdings_count") or summary.get("market_value") in (None, 0) or summary["market_value"] != summary["market_value"]:
        first = ui.T("Download prices to see what your holdings are worth.")
    else:
        total = summary["total_pl"]
        ret = (" (" + ui.pct(total_return_pct) + ")") if total_return_pct is not None else ""
        if total >= 0:
            first = ui.T("You're up {x} overall{r}.").format(x=ui.npr(total), r=ret)
        else:
            first = ui.T("You're down {x} overall{r}.").format(x=ui.npr(abs(total)), r=ret)
    if flag_count:
        second = ui.T("{n} risk flag(s) to look at.").format(n=ui.num(flag_count, "d"))
    else:
        second = ui.T("No rule-based risk flags.")
    return first + " " + second


# ------------------------------------------------------------------ Claude errors in plain words
AI_ERROR_HINTS = {
    "no_key": "No Claude API key is set. Add one on the Settings page; everything else in the app works without it.",
    "auth": "Claude did not accept the API key. Check it on the Settings page (it may be mistyped or revoked).",
    "credit": "Your Anthropic account has no credit left for API calls. Add credit in the Anthropic console, then try again.",
    "rate": "Too many requests in a short time. Wait a minute, then press the button again.",
    "overloaded": "Claude is busy right now. Try again in a few minutes.",
    "network": "Could not reach Claude. Check your internet connection, then try again.",
    "other": "Claude could not answer this time. Nothing was saved; you can try again.",
}


def ai_error_kind(message: str) -> str:
    """Classify an AIUnavailable message so the UI can say what to do next (the raw text stays available)."""
    m = (message or "").lower()
    if "no claude api key" in m or "no api key" in m:
        return "no_key"
    if "401" in m or "authentication" in m or "invalid x-api-key" in m or ("api key" in m and "invalid" in m):
        return "auth"
    if "credit balance" in m or "billing" in m:
        return "credit"
    if "429" in m or "rate limit" in m or "rate_limit" in m:
        return "rate"
    if "529" in m or "overloaded" in m or "503" in m:
        return "overloaded"
    if "connection" in m or "timed out" in m or "timeout" in m or "getaddrinfo" in m or "network" in m:
        return "network"
    return "other"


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
    sale_net_pl: float | None = None           # SELL only: sale_pl - sale_cgt
    breakdown: Breakdown | None = None         # itemised figures + formulas (nepse/breakdown.py)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def trade_preview(tx: pd.DataFrame, side: str, symbol: str, trade_date, units: float,
                  price: float, typed_fees: float = 0.0, auto_fees: bool = True, ui=EN,
                  rates: dict | None = None) -> TradePreview:
    """What saving this trade would do. `rates` = CGT rates (default tax.CGT_RATES)."""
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
    if side == "BUY":
        p.breakdown = buy_breakdown(units, price, p.fees, p.fee_breakdown, ui=ui)
    if side == "SELL" and symbol:
        if units > held + EPS:
            p.problems.append(ui.T("You hold {held} units of {sym} on {d}, so you can't sell {units}.").format(
                held=ui.num(held, "g"), sym=symbol, d=ui.date(trade_date), units=ui.num(units, "g")))
        else:
            before = tx[pd.to_datetime(tx["trade_date"]) <= pd.Timestamp(trade_date)] if not tx.empty else tx
            trial = pd.concat([before, pd.DataFrame([{
                "id": 10**12, "trade_date": str(pd.Timestamp(trade_date).date()), "symbol": symbol,
                "side": "SELL", "units": units, "price": price, "fees": p.fees}])], ignore_index=True)
            trial_res = portfolio.compute_positions(trial, rates)
            sale = trial_res.realized.iloc[-1]
            p.sale_pl, p.sale_cgt = float(sale["realized_pl"]), float(sale["est_cgt"])
            p.sale_net_pl = float(sale["net_realized_pl"])
            lots = trial_res.sale_lots[trial_res.sale_lots["tx_id"] == 10**12]
            p.breakdown = sell_breakdown(sale.to_dict(), lots, p.fee_breakdown, ui=ui)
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
    CGT rate applies - one year after the purchase date; 0 once it does).
    """
    from nepse import tax

    sym = symbol.upper()
    today = pd.Timestamp(today or pd.Timestamp.today().normalize())
    lots = res.lots[res.lots["symbol"] == sym].drop(columns="symbol").reset_index(drop=True)
    lots["held_days"] = [(today - pd.Timestamp(d)).days for d in lots["date"]]
    lots["long_term_in_days"] = [max((tax.long_term_from(d) - today).days, 0) for d in lots["date"]]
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
