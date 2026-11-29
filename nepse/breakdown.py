"""Itemised BUY / SELL breakdowns with the formula behind every figure.

Pure Python, no Streamlit. Every number comes from nepse/fees.py, nepse/tax.py and the FIFO
results of nepse/portfolio.py - this module only arranges and labels them, so the Transactions
page shows exactly the figures the rest of the app uses (nothing is recalculated differently).

No double counting:
  * Fees are counted once: BUY fees are inside the acquisition cost, SELL fees come off the
    selling amount. They are never subtracted again from the profit.
  * CGT is subtracted once, only from the "net" figures (net proceeds, net realized P/L).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from nepse import fees as fee_rules
from nepse.i18n import UI
from nepse.tax import OVERRIDE_LABEL, TERMS

EN = UI("en")
PAISA = 0.005   # stored fees within half a paisa of the rate table are treated as auto-calculated


@dataclass
class Line:
    label: str
    value: float | None
    kind: str = "money"          # money | signed | pct | units | days
    total: bool = False          # a subtotal / result line (shown in bold)


@dataclass
class Breakdown:
    side: str                                   # BUY | SELL
    lines: list[Line] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)       # "Label: formula = result" (Markdown-safe)
    lots: pd.DataFrame | None = None                     # SELL: one row per purchase lot sold
    notes: list[str] = field(default_factory=list)
    figures: dict = field(default_factory=dict)          # raw numbers, for tests and metrics


def split_fees(amount: float, fees_total: float) -> fee_rules.FeeBreakdown | None:
    """The commission / SEBON / DP split of a saved fee total, if it matches the rate table.

    Only the total is stored. When it equals what the rate table gives for this amount, the
    split is that table's split; otherwise (fees typed from a bill, or rates changed since)
    the split is unknown and None is returned - it is never guessed.
    """
    if not amount or amount <= 0 or fees_total is None or pd.isna(fees_total):
        return None
    fb = fee_rules.trade_fees(amount)
    return fb if abs(fb.total - float(fees_total)) < PAISA else None


def _ui(ui) -> UI:
    """Callers may pass insights' plain English formatter, which lacks digits()/units()."""
    return ui if hasattr(ui, "units") and hasattr(ui, "digits") else EN


def _rate(ui: UI, r: float) -> str:
    return ui.digits(f"{r * 100:.4g}%")


def _fee_steps(ui: UI, amount: float, fees_total: float, fb: fee_rules.FeeBreakdown | None) -> tuple[list, list]:
    m = lambda x: ui.npr(x, 2)   # noqa: E731
    lines, steps = [], []
    if fb is not None:
        lines += [Line(ui.T("Broker commission ({r})").format(r=_rate(ui, fb.commission_rate)), fb.commission),
                  Line(ui.T("SEBON fee"), fb.sebon_fee),
                  Line(ui.T("DP charge"), fb.dp_charge)]
        raw = amount * fb.commission_rate
        if fb.commission > round(raw, 2):
            steps.append(ui.T("Broker commission: {a} × {r} = {raw}, below the minimum, so {x}").format(
                a=m(amount), r=_rate(ui, fb.commission_rate), raw=m(raw), x=m(fb.commission)))
        else:
            steps.append(ui.T("Broker commission: {a} × {r} = {x}").format(
                a=m(amount), r=_rate(ui, fb.commission_rate), x=m(fb.commission)))
        steps.append(ui.T("SEBON fee: {a} × {r} = {x}").format(
            a=m(amount), r=_rate(ui, fee_rules.SEBON_FEE_RATE), x=m(fb.sebon_fee)))
        steps.append(ui.T("DP charge: flat {x} per scrip per trade").format(x=m(fb.dp_charge)))
        steps.append(ui.T("Total fees: {c} + {s} + {d} = {x}").format(
            c=m(fb.commission), s=m(fb.sebon_fee), d=m(fb.dp_charge), x=m(fees_total)))
    lines.append(Line(ui.T("Total fees"), fees_total, total=True))
    if fb is None:
        steps.append(ui.T("Total fees: {x}, as entered (the split into commission, SEBON fee and DP charge is not known)").format(
            x=m(fees_total)))
    return lines, steps


def buy_breakdown(units: float, price: float, fees_total: float,
                  fb: fee_rules.FeeBreakdown | None = None, ui: UI = EN) -> Breakdown:
    ui = _ui(ui)
    m = lambda x: ui.npr(x, 2)   # noqa: E731
    amount = units * price
    fees_total = float(fees_total or 0)
    if fb is None:
        fb = split_fees(amount, fees_total)
    cost = amount + fees_total
    per_share = cost / units if units else None
    b = Breakdown("BUY")
    b.lines.append(Line(ui.T("Purchase amount"), amount))
    fee_lines, fee_steps = _fee_steps(ui, amount, fees_total, fb)
    b.lines += fee_lines
    b.lines += [Line(ui.T("Total acquisition cost"), cost, total=True),
                Line(ui.T("Effective cost per share"), per_share, total=True)]
    b.steps.append(ui.T("Purchase amount: {u} units × {p} = {x}").format(u=ui.units(units), p=m(price), x=m(amount)))
    b.steps += fee_steps
    b.steps.append(ui.T("Total acquisition cost: {a} + {f} = {x}").format(a=m(amount), f=m(fees_total), x=m(cost)))
    b.steps.append(ui.T("Effective cost per share: {c} ÷ {u} units = {x}").format(
        c=m(cost), u=ui.units(units), x=m(per_share)))
    b.figures = {"amount": amount, "fees": fees_total, "cost": cost, "cost_per_share": per_share}
    return b


def _cgt_steps(ui: UI, sale: dict, lots: pd.DataFrame, cgt: float) -> list[str]:
    """How the sale's CGT follows from its lots: net per holding period, then the sale total."""
    m = lambda x: ui.npr(x, 2)   # noqa: E731
    ms = lambda x: ui.npr(x, 2, sign=True)   # noqa: E731
    names = {"short": ui.T("Short-term lots"), "long": ui.T("Long-term lots")}
    term_name = {"short": ui.T("short term"), "long": ui.T("long term")}
    net = {t: float(sale.get(f"gain_{t}") or 0) for t in TERMS}
    taxable = {t: float(sale.get(f"taxable_{t}") or 0) for t in TERMS}
    rate = {t: float(sale.get(f"rate_{t}") or 0) for t in TERMS}
    present = [t for t in TERMS if not lots.empty and (lots["term"] == t).any()]
    out = []
    if sale.get("rate_period"):
        own = str(sale.get("rate_own") or "").split(",")
        r = {t: _rate(ui, rate[t]) + (f" ({ui.T(OVERRIDE_LABEL)})" if f"{t}_term" in own else "") for t in TERMS}
        out.append(ui.T("Rates for a sale on {d}: {period} - held 365 days or less {s}, more than 365 days {l}").format(
            d=ui.date(sale.get("date")), period=ui.T(sale["rate_period"]), s=r["short"], l=r["long"]))
    for t in present:
        parts = lots.loc[lots["term"] == t, "lot_pl"]
        if len(parts) > 1:
            out.append(ui.T("{name}: {parts} = {x}").format(name=names[t], parts=" ".join(ms(g) for g in parts),
                                                           x=ms(net[t])))
        else:
            out.append(ui.T("{name}: {x}").format(name=names[t], x=ms(net[t])))
    total = net["short"] + net["long"]
    if len(present) > 1:
        out.append(ui.T("Sale total: {s} {l} = {x}").format(s=ms(net["short"]), l=ms(net["long"]), x=ms(total)))
    if total <= 0:
        out.append(ui.T("The sale as a whole made a loss or broke even, so the estimated CGT is {x}").format(x=m(0)))
        return out
    loser = [t for t in present if net[t] < 0]
    if loser:
        winner = "long" if loser[0] == "short" else "short"
        out.append(ui.T("The {loss} loss {a} is set against the {gain} profit {b}, leaving {x} taxable").format(
            loss=term_name[loser[0]], a=ms(net[loser[0]]), gain=term_name[winner], b=ms(net[winner]),
            x=m(taxable[winner])))
    parts = [f"{m(taxable[t])} × {_rate(ui, rate[t])}" for t in TERMS if taxable[t] > 0]
    out.append(ui.T("Est. CGT: {parts} = {x}").format(parts=" + ".join(parts), x=m(cgt)))
    return out


def sell_breakdown(sale: dict, sale_lots: pd.DataFrame, fb: fee_rules.FeeBreakdown | None = None,
                   ui: UI = EN) -> Breakdown:
    """`sale` = one row of PortfolioResult.realized; `sale_lots` = its rows of PortfolioResult.sale_lots."""
    ui = _ui(ui)
    m = lambda x: ui.npr(x, 2)   # noqa: E731
    ms = lambda x: ui.npr(x, 2, sign=True)   # noqa: E731
    units, price = float(sale["units"]), float(sale["sell_price"])
    amount = float(sale["sell_amount"])
    fees_total = float(sale["sell_fees"])
    if fb is None:
        fb = split_fees(amount, fees_total)
    proceeds, cost = float(sale["proceeds"]), float(sale["cost_basis"])
    pl, cgt = float(sale["realized_pl"]), float(sale["est_cgt"])
    net_proceeds, net_pl = float(sale["net_proceeds"]), float(sale["net_realized_pl"])
    pct_before, pct_net = sale.get("realized_pct"), sale.get("net_pct")

    b = Breakdown("SELL")
    b.lines += [Line(ui.T("Acquisition cost (FIFO)"), cost), Line(ui.T("Selling amount"), amount)]
    fee_lines, fee_steps = _fee_steps(ui, amount, fees_total, fb)
    b.lines += fee_lines
    b.lines += [Line(ui.T("Proceeds after fees"), proceeds),
                Line(ui.T("Profit before tax"), pl, "signed", total=True),
                Line(ui.T("Est. CGT"), cgt),
                Line(ui.T("Net selling proceeds"), net_proceeds, total=True),
                Line(ui.T("Net realized P/L"), net_pl, "signed", total=True),
                Line(ui.T("Return (after est. CGT)"), pct_net, "pct", total=True)]

    b.steps.append(ui.T("Selling amount: {u} units × {p} = {x}").format(u=ui.units(units), p=m(price), x=m(amount)))
    b.steps += fee_steps
    b.steps.append(ui.T("Proceeds after fees: {a} − {f} = {x}").format(a=m(amount), f=m(fees_total), x=m(proceeds)))
    lots = sale_lots.reset_index(drop=True) if sale_lots is not None else pd.DataFrame()
    if len(lots) > 1:
        b.steps.append(ui.T("Acquisition cost (FIFO, earliest shares first): {parts} = {x}").format(
            parts=" + ".join(m(c) for c in lots["cost"]), x=m(cost)))
    else:
        b.steps.append(ui.T("Acquisition cost (FIFO, earliest shares first): {x}").format(x=m(cost)))
    b.steps.append(ui.T("Profit before tax: {p} − {c} = {x}").format(p=m(proceeds), c=m(cost), x=ms(pl)))
    for i, lot in lots.iterrows():
        term = ui.T("long term") if lot["term"] == "long" else ui.T("short term")
        head = ui.T("Lot {n}: {u} units bought {b}, sold {s}, held {d} days → {term}, rate {r}").format(
            n=ui.num(i + 1, "d"), u=ui.units(lot["units"]), b=ui.date(lot["buy_date"]),
            s=ui.date(lot["sell_date"]), d=ui.num(int(lot["holding_days"]), "d"), term=term,
            r=_rate(ui, lot["rate"]))
        gain = ui.T("profit / loss {p} − {c} = {g}").format(p=m(lot["proceeds"]), c=m(lot["cost"]),
                                                            g=ms(lot["lot_pl"]))
        b.steps.append(f"{head}; {gain}")
    b.steps += _cgt_steps(ui, sale, lots, cgt)
    b.steps.append(ui.T("Net selling proceeds: {p} − {t} = {x}").format(p=m(proceeds), t=m(cgt), x=m(net_proceeds)))
    b.steps.append(ui.T("Net realized P/L: {pl} − {t} = {x}").format(pl=ms(pl), t=m(cgt), x=ms(net_pl)))
    if pct_net is not None and not pd.isna(pct_net):
        b.steps.append(ui.T("Return: {pl} ÷ {c} × 100 = {x}").format(pl=ms(net_pl), c=m(cost), x=ui.pct(pct_net)))
    if pct_before is not None and not pd.isna(pct_before):
        b.notes.append(ui.T("Return before tax: {x}.").format(x=ui.pct(pct_before)))
    if not lots.empty and (lots["cost"] == 0).any():
        b.notes.append(ui.T("Bonus shares have a cost of Rs. 0, so their whole share of the proceeds is profit."))
    if len(lots) > 1:
        b.notes.append(ui.T("Gains and losses of all lots in this sale are added up before the tax; a loss is not carried to other sales."))
    b.lots = lots
    b.figures = {"amount": amount, "fees": fees_total, "proceeds": proceeds, "cost": cost, "profit": pl,
                 "cgt": cgt, "net_proceeds": net_proceeds, "net_pl": net_pl, "net_pct": pct_net}
    return b


def for_transaction(row: dict, realized: pd.DataFrame, sale_lots: pd.DataFrame, ui: UI = EN) -> Breakdown | None:
    """Breakdown of one saved transaction row (BUY or SELL). None for bonus shares, dividends,
    and sales that were ignored (more units than held)."""
    side = str(row.get("side", "")).upper()
    if side == "BUY":
        return buy_breakdown(float(row["units"]), float(row["price"]), float(row.get("fees") or 0), ui=ui)
    if side != "SELL" or realized is None or realized.empty or "tx_id" not in realized:
        return None
    match = realized[realized["tx_id"] == int(row["id"])]
    if match.empty:
        return None
    lots = sale_lots[sale_lots["tx_id"] == int(row["id"])] if sale_lots is not None and not sale_lots.empty \
        else sale_lots
    return sell_breakdown(match.iloc[0].to_dict(), lots, ui=ui)
