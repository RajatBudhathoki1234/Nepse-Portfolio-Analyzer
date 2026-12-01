"""Portfolio math: FIFO cost basis, realized and unrealized profit/loss.

Conventions (documented in README):
  * BUY   cost = units * price + fees
  * BONUS cost = 0 (bonus shares lower your average cost)
  * SELL  proceeds = units * price - fees; cost removed First-In-First-Out. Each sale also
    gets an estimated capital gains tax (nepse/tax.py): its lots are split by holding period
    (`sale_lots`), their gains and losses netted within the sale, and a loss-making sale pays 0. `realized_pl` is before tax; `net_realized_pl` = realized_pl - est_cgt
    and `net_proceeds` = proceeds - est_cgt. Fees are inside cost/proceeds exactly once and the
    tax is subtracted only in the net_* figures, so nothing is counted twice.
  * DIVIDEND  cash credited to the bank (after tax), stored in `amount`. It does not change
    units or cost basis; it is added to Total P/L.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field

import pandas as pd

from nepse import fees, tax


@dataclass
class Lot:
    date: pd.Timestamp
    units: float
    cost: float  # total cost of the remaining units in this lot


@dataclass
class PortfolioResult:
    holdings: pd.DataFrame
    realized: pd.DataFrame
    errors: list[str] = field(default_factory=list)
    dividends: pd.DataFrame = field(default_factory=lambda: _empty_dividends())
    lots: pd.DataFrame = field(default_factory=lambda: _empty_lots())   # remaining FIFO lots
    sale_lots: pd.DataFrame = field(default_factory=lambda: _empty_sale_lots())  # CGT per sold lot


EPS = 1e-9


def compute_positions(tx: pd.DataFrame, rates: dict | None = None) -> PortfolioResult:
    """FIFO positions. `rates` = optional CGT override {"short_term"?, "long_term"?} from Settings;
    otherwise each sale uses the rate period of its sale date (tax.RATE_PERIODS)."""
    overrides = tax.check_rates(rates)
    lots: dict[str, deque[Lot]] = defaultdict(deque)
    realized_rows, dividend_rows, sale_lot_rows, errors = [], [], [], []

    if tx is None or tx.empty:
        return PortfolioResult(_empty_holdings(), _empty_realized(), [], _empty_dividends())

    tx = tx.copy()
    tx["trade_date"] = pd.to_datetime(tx["trade_date"])
    sort_cols = ["trade_date", "id"] if "id" in tx.columns else ["trade_date"]
    tx = tx.sort_values(sort_cols, kind="stable")

    for r in tx.itertuples(index=False):
        sym, side = str(r.symbol).upper(), str(r.side).upper()
        if side == "DIVIDEND":
            # Cash only: lots (units and cost) are deliberately left untouched.
            amount = getattr(r, "amount", None)
            amount = float(amount) if amount is not None and not pd.isna(amount) else 0.0
            if amount <= 0:
                errors.append(f"{r.trade_date.date()} DIVIDEND {sym}: amount missing or not above "
                              f"Rs. 0 - row ignored.")
                continue
            if sum(l.units for l in lots[sym]) <= EPS:
                errors.append(f"{r.trade_date.date()} DIVIDEND {sym}: no units held on that date. "
                              f"The dividend is counted; check for a missing BUY/BONUS entry.")
            dividend_rows.append({"date": r.trade_date.date(), "symbol": sym, "amount": amount})
            continue
        units, price, fees = float(r.units), float(r.price), float(getattr(r, "fees", 0) or 0)
        if side in ("BUY", "BONUS"):
            cost = 0.0 if side == "BONUS" else units * price + fees
            lots[sym].append(Lot(r.trade_date, units, cost))
        elif side == "SELL":
            held = sum(l.units for l in lots[sym])
            if units > held + EPS:
                errors.append(f"{r.trade_date.date()} SELL {units:g} {sym}: only {held:g} units held "
                              f"- sale ignored. Check for a missing BUY/BONUS entry.")
                continue
            proceeds = units * price - fees
            tx_id = int(r.id) if hasattr(r, "id") and not pd.isna(r.id) else None
            remaining, cost_removed = units, 0.0
            this_sale = []                       # this sale's lots, for the CGT estimate
            rates, period, own = tax.rates_for(r.trade_date, overrides)
            while remaining > EPS:
                lot = lots[sym][0]
                take = min(lot.units, remaining)
                part = lot.cost * take / lot.units
                share = proceeds * take / units          # this lot's share of the after-fee proceeds
                long_term = tax.is_long_term(lot.date, r.trade_date)
                rate = rates["long_term" if long_term else "short_term"]
                this_sale.append({
                    "tx_id": tx_id, "symbol": sym, "buy_date": lot.date.date(),
                    "sell_date": r.trade_date.date(), "units": take, "cost": part, "proceeds": share,
                    "holding_days": tax.holding_days(lot.date, r.trade_date),
                    "term": "long" if long_term else "short", "rate": rate,
                    "lot_pl": share - part, "est_cgt": 0.0})
                cost_removed += part
                lot.units -= take
                lot.cost -= part
                remaining -= take
                if lot.units <= EPS:
                    lots[sym].popleft()
            # gains and losses of all lots in this sale are netted first (nepse/tax.py)
            cgt, per_lot, d = tax.sale_cgt([x["lot_pl"] for x in this_sale], [x["term"] for x in this_sale], rates)
            for x, t in zip(this_sale, per_lot):
                x["est_cgt"] = t
            sale_lot_rows += this_sale
            pl = proceeds - cost_removed
            realized_rows.append({
                "date": r.trade_date.date(), "symbol": sym, "units": units, "sell_price": price,
                "proceeds": proceeds, "cost_basis": cost_removed,
                "realized_pl": pl,
                "realized_pct": pl / cost_removed * 100 if cost_removed else None,
                "gain_short": d["net_short"], "gain_long": d["net_long"],
                "taxable_short": d["taxable_short"], "taxable_long": d["taxable_long"],
                "rate_short": rates["short_term"], "rate_long": rates["long_term"],
                "rate_period": period.label, "rate_own": ",".join(own),
                "est_cgt": cgt,
                "net_proceeds": proceeds - cgt,
                "net_realized_pl": pl - cgt,
                "net_pct": (pl - cgt) / cost_removed * 100 if cost_removed else None,
                "tx_id": tx_id, "sell_amount": units * price, "sell_fees": fees,
            })
        else:
            errors.append(f"Unknown side '{side}' for {sym} - row ignored.")

    hold_rows = []
    for sym, q in lots.items():
        units = sum(l.units for l in q)
        if units <= EPS:
            continue
        cost = sum(l.cost for l in q)
        hold_rows.append({"symbol": sym, "units": units, "cost_basis": cost,
                          "avg_cost": cost / units, "first_buy": min(l.date for l in q).date()})

    holdings = pd.DataFrame(hold_rows) if hold_rows else _empty_holdings()
    realized = pd.DataFrame(realized_rows) if realized_rows else _empty_realized()
    dividends = pd.DataFrame(dividend_rows) if dividend_rows else _empty_dividends()
    lot_rows = [{"symbol": sym, "date": l.date.date(), "units": l.units, "cost": l.cost,
                 "cost_per_unit": l.cost / l.units}
                for sym, q in lots.items() for l in q if l.units > EPS]
    lot_df = pd.DataFrame(lot_rows) if lot_rows else _empty_lots()
    sale_lots = pd.DataFrame(sale_lot_rows) if sale_lot_rows else _empty_sale_lots()
    return PortfolioResult(holdings.sort_values("symbol").reset_index(drop=True), realized, errors,
                           dividends, lot_df, sale_lots)


def dividends_by_symbol(dividends: pd.DataFrame | None) -> pd.Series:
    """Total cash dividends per symbol, including stocks no longer held."""
    if dividends is None or dividends.empty:
        return pd.Series(dtype=float, name="dividends")
    return dividends.groupby("symbol")["amount"].sum().rename("dividends")


def value_holdings(holdings: pd.DataFrame, prices: pd.DataFrame,
                   sectors: dict[str, str] | None = None,
                   dividends: pd.DataFrame | None = None) -> pd.DataFrame:
    """Attach latest prices. Holdings with no downloaded price keep NaN value - never guessed."""
    sectors = sectors or {}
    if holdings.empty:
        return holdings.assign(ltp=[], market_value=[], unrealized_pl=[], unrealized_pct=[],
                               sector=[], weight_pct=[], day_change=[], dividends=[])
    p = prices[["symbol", "ltp", "prev_close"]] if not prices.empty else \
        pd.DataFrame(columns=["symbol", "ltp", "prev_close"])
    df = holdings.merge(p, on="symbol", how="left")
    df["market_value"] = df["units"] * df["ltp"]
    df["unrealized_pl"] = df["market_value"] - df["cost_basis"]
    df["unrealized_pct"] = df["unrealized_pl"] / df["cost_basis"].where(df["cost_basis"] > 0) * 100
    df["day_change"] = (df["ltp"] - df["prev_close"]) * df["units"]
    df["sector"] = df["symbol"].map(sectors).fillna("Unassigned")
    total = df["market_value"].sum(skipna=True)
    df["weight_pct"] = df["market_value"] / total * 100 if total else float("nan")
    # A stock with no recorded dividend really received Rs. 0, so 0 (not NaN) is correct here.
    df["dividends"] = df["symbol"].map(dividends_by_symbol(dividends)).fillna(0.0)
    return df


def summarize(valued: pd.DataFrame, realized: pd.DataFrame,
              dividends: pd.DataFrame | None = None) -> dict:
    priced = valued[valued["ltp"].notna()] if not valued.empty else valued
    invested = float(valued["cost_basis"].sum()) if not valued.empty else 0.0
    invested_priced = float(priced["cost_basis"].sum()) if not priced.empty else 0.0
    value = float(priced["market_value"].sum()) if not priced.empty else 0.0
    unreal = value - invested_priced
    real = float(realized["realized_pl"].sum()) if not realized.empty else 0.0
    cgt = float(realized["est_cgt"].sum()) if not realized.empty and "est_cgt" in realized else 0.0
    # Dividends are cash already received, so they count even for sold or unpriced stocks.
    divs = float(dividends["amount"].sum()) if dividends is not None and not dividends.empty else 0.0
    return {
        "holdings_count": int(len(valued)),
        "unpriced_symbols": sorted(valued.loc[valued["ltp"].isna(), "symbol"].tolist())
        if not valued.empty else [],
        "invested_cost": invested,
        "market_value": value,
        "unrealized_pl": unreal,
        "unrealized_pct": unreal / invested_priced * 100 if invested_priced else 0.0,
        "realized_pl": real,
        "estimated_cgt": cgt,                       # estimate only; NOT subtracted from any P/L
        "realized_pl_after_est_cgt": real - cgt,
        "dividends_received": divs,
        "total_pl": unreal + real + divs,           # before CGT (fees already included)
        "total_pl_after_est_cgt": unreal + real + divs - cgt,
        "day_change": float(priced["day_change"].sum(skipna=True)) if not priced.empty else 0.0,
    }


def held_units(tx: pd.DataFrame, symbol: str, on=None) -> float:
    """Units of `symbol` held now, or at the end of day `on` (trades dated after it ignored)."""
    if tx is not None and not tx.empty and on is not None:
        tx = tx[pd.to_datetime(tx["trade_date"]) <= pd.Timestamp(on)]
    res = compute_positions(tx)
    row = res.holdings[res.holdings["symbol"] == symbol.upper()]
    return float(row["units"].iloc[0]) if not row.empty else 0.0


def _empty_holdings() -> pd.DataFrame:
    return pd.DataFrame(columns=["symbol", "units", "cost_basis", "avg_cost", "first_buy"])


REALIZED_COLUMNS = ["date", "symbol", "units", "sell_price", "proceeds", "cost_basis", "realized_pl",
                    "realized_pct", "gain_short", "gain_long", "taxable_short", "taxable_long",
                    "rate_short", "rate_long", "rate_period", "rate_own", "est_cgt", "net_proceeds",
                    "net_realized_pl", "net_pct", "tx_id", "sell_amount", "sell_fees"]


def _empty_realized() -> pd.DataFrame:
    return pd.DataFrame(columns=REALIZED_COLUMNS)


def _empty_sale_lots() -> pd.DataFrame:
    return pd.DataFrame(columns=["tx_id", "symbol", "buy_date", "sell_date", "units", "cost", "proceeds",
                                 "holding_days", "term", "rate", "lot_pl", "est_cgt"])


def _empty_lots() -> pd.DataFrame:
    return pd.DataFrame({"symbol": pd.Series(dtype=str), "date": pd.Series(dtype=object),
                         "units": pd.Series(dtype=float), "cost": pd.Series(dtype=float),
                         "cost_per_unit": pd.Series(dtype=float)})


def _empty_dividends() -> pd.DataFrame:
    return pd.DataFrame({"date": pd.Series(dtype=object), "symbol": pd.Series(dtype=str),
                         "amount": pd.Series(dtype=float)})


HOLDINGS_TABLE_COLUMNS = ["symbol", "units", "avg_cost", "cost_basis", "prev_close", "prev_value", "ltp",
                          "market_value", "day_change", "day_pct", "unrealized_pl", "unrealized_pct", "dividends",
                          "total_return", "total_return_pct", "weight_pct", "sell_charges", "est_cgt",
                          "net_liquidation", "sector"]


def holdings_table(valued: pd.DataFrame, lots: pd.DataFrame, sell_date=None,
                   rates: dict | None = None) -> tuple[pd.DataFrame, dict]:
    """Current holdings with MeroShare-style columns, plus the Grand Total row (as a dict).

    Per stock (needs a downloaded LTP; otherwise every price-based figure is NaN, never guessed):
      prev_value       units x previous close (NaN without a previous close)
      day_change/pct   market value - prev_value ; / prev_value x 100
      total_return     unrealized P/L + dividends received on this stock ; % of its cost
      sell_charges     broker commission + SEBON + DP (nepse/fees.py) on units x LTP, if sold today
      est_cgt          CGT if every remaining FIFO lot were sold on `sell_date` at LTP: each lot gets its
                       share of the after-charges proceeds, its own holding period, and gains/losses are
                       netted within the stock's sale (nepse/tax.py, same rule as real sales)
      net_liquidation  market value - sell_charges - est_cgt
    Grand Total: sums of money columns over the stocks they are known for; percentages from those
    sums (day % = total day change / total prev value, never a sum of percentages). `cost_basis`
    covers every holding; the price-based totals only priced ones (listed in `unpriced`).
    """
    sell_date = pd.Timestamp(sell_date or pd.Timestamp.today()).normalize()
    cols = HOLDINGS_TABLE_COLUMNS
    if valued is None or valued.empty:
        return pd.DataFrame(columns=cols), {}
    rates_now, _, _ = tax.rates_for(sell_date, rates)
    df = valued.copy()
    df["prev_value"] = df["units"] * df["prev_close"].where(df["ltp"].notna())
    df["day_change"] = df["market_value"] - df["prev_value"]
    df["day_pct"] = df["day_change"] / df["prev_value"].where(df["prev_value"] > 0) * 100
    df["total_return"] = df["unrealized_pl"] + df["dividends"]
    df["total_return_pct"] = df["total_return"] / df["cost_basis"].where(df["cost_basis"] > 0) * 100
    charges, cgts = [], []
    for r in df.itertuples():
        if pd.isna(r.ltp) or not r.market_value or r.market_value <= 0:
            charges.append(float("nan"))
            cgts.append(float("nan"))
            continue
        fee = fees.trade_fees(float(r.market_value)).total
        proceeds = float(r.market_value) - fee
        mine = lots[lots["symbol"] == r.symbol] if lots is not None and not lots.empty else lots
        gains, terms = [], []
        for lot in (mine.itertuples() if mine is not None else []):
            share = proceeds * lot.units / r.units
            gains.append(share - lot.cost)
            terms.append("long" if tax.is_long_term(lot.date, sell_date) else "short")
        cgt, _, _ = tax.sale_cgt(gains, terms, rates_now) if gains else (0.0, [], {})
        charges.append(fee)
        cgts.append(cgt)
    df["sell_charges"] = charges
    df["est_cgt"] = cgts
    df["net_liquidation"] = df["market_value"] - df["sell_charges"] - df["est_cgt"]

    priced = df[df["ltp"].notna()]
    with_prev = priced[priced["prev_value"].notna()]
    s = lambda d, c: float(d[c].sum()) if not d.empty else None   # noqa: E731
    pct_of = lambda a, b: a / b * 100 if a is not None and b else None   # noqa: E731
    priced_cost = s(priced, "cost_basis")
    total = {
        "symbol": "TOTAL",
        "cost_basis": float(df["cost_basis"].sum()),
        "prev_value": s(with_prev, "prev_value"),
        "market_value": s(priced, "market_value"),
        "day_change": s(with_prev, "day_change"),
        "unrealized_pl": s(priced, "unrealized_pl"),
        "dividends": float(df["dividends"].sum()),
        "total_return": s(priced, "total_return"),
        "weight_pct": 100.0 if not priced.empty else None,
        "sell_charges": s(priced, "sell_charges"),
        "est_cgt": s(priced, "est_cgt"),
        "net_liquidation": s(priced, "net_liquidation"),
        "priced_cost": priced_cost,
        "unpriced": sorted(df.loc[df["ltp"].isna(), "symbol"]),
        "no_prev_close": sorted(priced.loc[priced["prev_value"].isna(), "symbol"]),
    }
    total["day_pct"] = pct_of(total["day_change"], total["prev_value"])
    total["unrealized_pct"] = pct_of(total["unrealized_pl"], priced_cost)
    total["total_return_pct"] = pct_of(total["total_return"], priced_cost)
    return df[cols], total


def kpi_figures(summary: dict, valued: pd.DataFrame, tx: pd.DataFrame) -> dict:
    """Dashboard ratios, computed only from figures the app already has (never estimated).

    money_in          everything ever paid for shares: units x price + fees of every BUY row
                      (bonus shares cost Rs. 0; dividends are not money in).
    total_return_pct  total P/L (unrealized + realized + dividends) / money_in x 100, or None.
    day_change_pct    day change / previous-close value of the holdings that have both an LTP
                      and a previous close x 100, or None when no previous close is known.
    """
    money_in = 0.0
    if tx is not None and not tx.empty:
        buys = tx[tx["side"] == "BUY"]
        money_in = float((buys["units"] * buys["price"] + buys["fees"].fillna(0)).sum())
    total_return = summary["total_pl"] / money_in * 100 if money_in else None
    day_pct = None
    if valued is not None and not valued.empty and "day_change" in valued:
        known = valued[valued["day_change"].notna() & valued["market_value"].notna()]
        prev_value = float((known["market_value"] - known["day_change"]).sum())
        if prev_value:
            day_pct = float(known["day_change"].sum()) / prev_value * 100
    return {"money_in": money_in, "total_return_pct": total_return, "day_change_pct": day_pct}
