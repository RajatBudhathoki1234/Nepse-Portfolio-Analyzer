"""NEPSE Portfolio Insights - Streamlit dashboard.

Run:  streamlit run app.py
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from nepse import ai, fees, insights, market, meroshare, portfolio, risk, tax
from nepse.db import PortfolioDB
from nepse.formatting import fmt_units, npr, pct

APP_DIR = Path(__file__).resolve().parent
SAMPLE_TX = APP_DIR / "sample_data" / "sample_transactions.csv"
NPT = "Asia/Kathmandu"
AUTO_REFRESH_AFTER = timedelta(hours=1)
STALE_AFTER = timedelta(days=4)  # NEPSE is closed Fri/Sat + holidays, so allow a few days

SECTORS = ["Unassigned", "Commercial Banks", "Development Banks", "Finance", "Microfinance",
           "Life Insurance", "Non-Life Insurance", "Hydropower", "Manufacturing & Processing",
           "Hotels & Tourism", "Trading", "Investment", "Mutual Fund", "Others"]
SIDE_LABEL = {"BUY": "Buy", "SELL": "Sell", "BONUS": "Bonus shares", "DIVIDEND": "Dividend"}

# Gain / loss colours, chosen to read on both the light and the dark theme. They are never the
# only signal: every value also carries a +/- sign, and P/L bars sit either side of zero.
GAIN = "#16A34A"
LOSS = "#DC2626"
LEVEL_BADGE = {"Low": "green", "Moderate": "orange", "High": "red", "Unknown": "gray"}
SEVERITY_BADGE = {"high": ":red-badge[:material/error: High]",
                  "medium": ":orange-badge[:material/warning: Medium]",
                  "info": ":blue-badge[:material/info: Note]"}

st.set_page_config(page_title="NEPSE Portfolio Insights", page_icon=":material/candlestick_chart:",
                   layout="wide")
st.logo(str(APP_DIR / "assets" / "logo.svg"), size="large", icon_image=str(APP_DIR / "assets" / "icon.svg"))


# ============================================================ helpers
@st.cache_resource
def get_db() -> PortfolioDB:
    return PortfolioDB(os.environ.get("NEPSE_DB_PATH", APP_DIR / "data" / "portfolio.db"))


def to_npt(iso: str | None) -> str:
    if not iso:
        return "unknown"
    return pd.Timestamp(iso).tz_convert(NPT).strftime("%Y-%m-%d %H:%M NPT")


def pl_style(v) -> str:
    if v is None or pd.isna(v) or v == 0:
        return ""
    return f"color: {GAIN if v > 0 else LOSS}; font-weight: 600"


def styled_table(df: pd.DataFrame, money: dict | None = None, signed: dict | None = None,
                 pcts: list | None = None, units: list | None = None, colored: list | None = None):
    """Pandas Styler for Rs. columns. Streamlit's number formats have no lakh grouping
    (12,34,567), so the text comes from npr(); sorting still uses the underlying numbers."""
    fmt = {}
    for c, d in (money or {}).items():
        fmt[c] = lambda x, d=d: npr(x, d)
    for c, d in (signed or {}).items():
        fmt[c] = lambda x, d=d: npr(x, d, sign=True)
    for c in pcts or []:
        fmt[c] = pct
    for c in units or []:
        fmt[c] = fmt_units
    sty = df.style.format(fmt)
    if colored:
        sty = sty.map(pl_style, subset=colored)
    return sty


def show_chart(fig, alt: str) -> None:
    st.plotly_chart(fig, width="stretch", alt=alt, config={"displayModeBar": False})


def hbar_layout(fig, n_rows: int):
    fig.update_layout(height=max(170, 48 + 38 * n_rows), margin=dict(l=0, r=8, t=4, b=4),
                      showlegend=False, barcornerradius=4, bargap=0.35)
    fig.update_yaxes(title=None, fixedrange=True, ticksuffix="  ", showgrid=False)
    fig.update_xaxes(title=None, fixedrange=True, showticklabels=False, showgrid=False)
    return fig


def allocation_chart(df: pd.DataFrame, label: str):
    """Horizontal bars of portfolio weight (%), biggest on top, value in the tooltip."""
    d = df.sort_values("weight_pct")
    fig = go.Figure(go.Bar(
        x=d["weight_pct"], y=d[label], orientation="h",
        text=[f"{w:.1f}%" for w in d["weight_pct"]], textposition="outside", cliponaxis=False,
        customdata=[npr(v) for v in d["market_value"]],
        hovertemplate="<b>%{y}</b><br>%{customdata}<br>%{x:.1f}% of priced value<extra></extra>"))
    fig.update_xaxes(range=[0, float(d["weight_pct"].max()) * 1.2])
    return hbar_layout(fig, len(d))


def pl_chart(priced: pd.DataFrame):
    """Unrealized P/L per holding: losses left of zero, gains right, signed labels on every bar."""
    d = priced.sort_values("unrealized_pl")
    vals = d["unrealized_pl"]
    labels = [f"{npr(v, sign=True)} ({pct(p)})" for v, p in zip(vals, d["unrealized_pct"])]
    fig = go.Figure(go.Bar(
        x=vals, y=d["symbol"], orientation="h", text=labels, textposition="outside",
        cliponaxis=False, marker_color=[GAIN if v >= 0 else LOSS for v in vals],
        hovertemplate="<b>%{y}</b><br>%{text}<extra></extra>"))
    lo, hi = float(min(vals.min(), 0)), float(max(vals.max(), 0))
    span = max(abs(lo), abs(hi)) or 1.0
    fig.update_xaxes(range=[lo - (span * 0.7 if lo < 0 else 0), hi + (span * 0.7 if hi > 0 else 0)],
                     zeroline=True, zerolinewidth=1)
    return hbar_layout(fig, len(d))


def flash(msg: str, icon: str = ":material/check_circle:") -> None:
    """Queue a toast that survives the rerun that follows a save."""
    st.session_state.setdefault("flash", []).append((msg, icon))


def refresh_prices(db: PortfolioDB, quiet: bool = False) -> bool:
    try:
        with st.spinner("Downloading latest NEPSE prices..."):
            res = market.fetch_latest_prices()
        n = db.save_snapshot(res.prices, res.source, res.market_as_of, res.fetched_at)
        if not quiet:
            st.toast(f"Saved {n} prices from {res.source} (market date {res.market_as_of or 'not shown'}).",
                     icon=":material/check_circle:")
        return True
    except market.MarketDataError as e:
        st.session_state["price_error"] = str(e)
        return False


def load_state(db: PortfolioDB):
    tx = db.transactions()
    res = portfolio.compute_positions(tx)
    prices = db.latest_prices()
    sectors = db.sectors()
    valued = portfolio.value_holdings(res.holdings, prices, sectors, res.dividends)
    summary = portfolio.summarize(valued, res.realized, res.dividends)
    return tx, res, prices, valued, summary


def data_info(db: PortfolioDB) -> dict:
    info = db.last_fetch_info()
    if not info:
        return {"status": "no prices downloaded yet"}
    fetched = pd.Timestamp(info["fetched_at"])
    age = datetime.now(timezone.utc) - fetched.to_pydatetime()
    return {"source": info["source"], "market_date_reported_by_source": info["market_as_of"],
            "downloaded_at": to_npt(info["fetched_at"]),
            "is_stale": age > STALE_AFTER, "age_hours": round(age.total_seconds() / 3600, 1)}


# ============================================================ data + sidebar
for msg, icon in st.session_state.pop("flash", []):
    st.toast(msg, icon=icon)

db = get_db()

info = db.last_fetch_info()
if "auto_refreshed" not in st.session_state:
    st.session_state["auto_refreshed"] = True
    if info is None or (datetime.now(timezone.utc) - pd.Timestamp(info["fetched_at"]).to_pydatetime()
                        > AUTO_REFRESH_AFTER):
        refresh_prices(db, quiet=True)

with st.sidebar:
    st.subheader("Market data", icon=":material/monitoring:")
    if st.button("Refresh prices", icon=":material/refresh:", width="stretch"):
        st.session_state.pop("price_error", None)
        refresh_prices(db)
    di = data_info(db)
    if "source" in di:
        if di["is_stale"]:
            st.badge("Stale - over 4 days old", icon=":material/schedule:", color="orange")
        else:
            st.badge("Up to date", icon=":material/check_circle:", color="green")
        st.caption(f"**Source:** {di['source']}  \n"
                   f"**Market date (per source):** {di['market_date_reported_by_source'] or 'not shown'}  \n"
                   f"**Downloaded:** {di['downloaded_at']}")
    else:
        st.badge("No prices yet", icon=":material/cloud_off:", color="orange")
        st.caption("Click **Refresh prices** to download today's prices.")
    if st.session_state.get("price_error"):
        st.error(st.session_state["price_error"][:400], title="Refresh failed - showing last saved prices",
                 icon=":material/error:")
    with st.expander("Claude API", icon=":material/key:"):
        key_input = st.text_input("API key", type="password",
                                  placeholder="uses ANTHROPIC_API_KEY if blank")
        if os.environ.get("ANTHROPIC_API_KEY"):
            st.caption(":material/check: ANTHROPIC_API_KEY found in environment.")
        model = st.text_input("Model", value=ai.DEFAULT_MODEL)
    st.caption("Educational analysis, not investment advice.")

tx, res, prices, valued, summary = load_state(db)
SYMBOL_OPTIONS = sorted(set(prices["symbol"] if not prices.empty else [])
                        | set(tx["symbol"] if not tx.empty else []))
LTP = prices.set_index("symbol")["ltp"].to_dict() if not prices.empty else {}


# ============================================================ shared page pieces
def page_header(title: str, icon: str, subtitle: str, show_prices: bool = True) -> None:
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        st.title(title, icon=icon, anchor=False, width="content")
        with st.popover("What do these words mean?", icon=":material/help:", type="tertiary"):
            for term, meaning in insights.GLOSSARY.items():
                st.markdown(f"**{term}** - {meaning}")
    st.caption(subtitle)
    if res.errors:
        st.error("\n".join(f"- {e}" for e in res.errors), title="Check your transactions",
                 icon=":material/error:")
    if show_prices:
        price_status()


def price_status() -> None:
    """Compact source / market date / download time line, plus any missing-price warning."""
    d = data_info(db)
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if "source" in d:
            if d["is_stale"]:
                st.badge("Stale prices", icon=":material/schedule:", color="orange")
            else:
                st.badge("Prices up to date", icon=":material/check_circle:", color="green")
            st.caption(f"{d['source']} · market date **{d['market_date_reported_by_source'] or 'not shown'}**"
                       f" · downloaded {d['downloaded_at']}"
                       + (" · refresh before relying on these" if d["is_stale"] else ""))
        else:
            st.badge("No prices yet", icon=":material/cloud_off:", color="orange")
            st.caption("Values show cost only. Use **Refresh prices** in the sidebar.")
    if summary["unpriced_symbols"]:
        st.warning("No price found for: " + ", ".join(summary["unpriced_symbols"])
                   + ". These are excluded from market value and P/L totals (we never guess a price). "
                     "Check the symbol spelling.", icon=":material/warning:")


def empty_state(title: str, body: str) -> None:
    with st.container(border=True, horizontal_alignment="center"):
        st.markdown(f"**{title}**", text_alignment="center")
        st.caption(body, text_alignment="center")
        st.page_link(PAGE_TX, label="Go to Transactions", icon=":material/arrow_forward:")


def welcome() -> None:
    """First-run guide shown on the Dashboard while no transactions exist."""
    has_prices = not prices.empty
    with st.container(border=True):
        st.subheader("Welcome - let's set up your portfolio", icon=":material/waving_hand:", anchor=False)
        st.caption("Three steps and you'll see your whole portfolio in one place: value, profit, "
                   "dividends and a risk check.")
        with st.grid(3, min_column_width=230, gap="medium"):
            with st.container(border=True, height="stretch"):
                st.badge("Done" if has_prices else "Step 1", color="green" if has_prices else "blue",
                         icon=":material/check:" if has_prices else ":material/looks_one:")
                st.markdown("**Download today's prices**")
                if has_prices:
                    st.caption(f"{len(prices)} prices saved from {data_info(db).get('source', '')}.")
                else:
                    st.caption("Free prices from ShareSansar (MeroLagani as backup).")
                    if st.button("Refresh prices", icon=":material/refresh:", type="primary", key="w_refresh"):
                        st.session_state.pop("price_error", None)
                        refresh_prices(db)
                        st.rerun()
            with st.container(border=True, height="stretch"):
                st.badge("Step 2", icon=":material/looks_two:")
                st.markdown("**Add your trades**")
                st.caption("Import your MeroShare history, type trades in, or try the made-up sample data.")
                st.page_link(PAGE_TX, label="Open Transactions", icon=":material/arrow_forward:")
            with st.container(border=True, height="stretch"):
                st.badge("Step 3", icon=":material/looks_3:")
                st.markdown("**Read your dashboard**")
                st.caption("Come back here for value, profit/loss, dividends, tax estimate and the risk check.")


# ============================================================ pages
def page_dashboard():
    page_header("Dashboard", ":material/dashboard:", "Your whole portfolio at a glance.")
    if tx.empty:
        welcome()
        return
    if valued.empty:
        empty_state("You don't hold any shares right now",
                    "Your realized profit and dividends are on Holdings & P/L. Add a trade to start again.")
        return

    s = summary
    with st.container(border=True):
        c = st.columns([1.3, 1, 1], vertical_alignment="center", gap="medium")
        with c[0]:
            st.caption("Portfolio value")
            st.title(npr(s["market_value"]), anchor=False)
            dc = s["day_change"]
            st.badge(f"{npr(dc, sign=True)} since previous close",
                     icon=":material/arrow_upward:" if dc > 0 else ":material/arrow_downward:" if dc < 0
                     else ":material/remove:",
                     color="green" if dc > 0 else "red" if dc < 0 else "gray")
        c[1].metric("Total profit / loss", npr(s["total_pl"], sign=True),
                    help="Unrealized + realized + dividends received, before capital gains tax.")
        c[2].metric("Invested in current holdings", npr(s["invested_cost"]),
                    help="What the shares you hold now cost, including fees (FIFO).")
        for icon, text in insights.headline(s, valued):
            st.markdown(f"{icon} {text}")

    with st.grid(4, min_column_width=190, gap="small"):
        st.metric("Unrealized P/L", npr(s["unrealized_pl"], sign=True), pct(s["unrealized_pct"]),
                  border=True, height="stretch", help=insights.GLOSSARY["Unrealized P/L"])
        st.metric("Realized P/L", npr(s["realized_pl"], sign=True), border=True, height="stretch",
                  help=insights.GLOSSARY["Realized P/L"])
        st.metric("Dividends received", npr(s["dividends_received"]), border=True, height="stretch",
                  help=insights.GLOSSARY["Dividends"])
        st.metric("Est. capital gains tax", npr(s["estimated_cgt"]), border=True, height="stretch",
                  help="On the sales above. " + tax.CGT_NOTE)

    priced = valued[valued["market_value"].notna()]
    if priced.empty:
        st.info("Charts appear once prices are downloaded.", icon=":material/info:")
    else:
        left, right = st.columns(2)
        with left, st.container(border=True, height="stretch"):
            st.subheader("Allocation by stock", anchor=False)
            show_chart(allocation_chart(priced, "symbol"), alt="Share of portfolio value by stock")
        with right, st.container(border=True, height="stretch"):
            st.subheader("Allocation by sector", anchor=False)
            sec = priced.groupby("sector", as_index=False)[["market_value", "weight_pct"]].sum()
            show_chart(allocation_chart(sec, "sector"), alt="Share of portfolio value by sector")
        with st.container(border=True):
            st.subheader("Unrealized profit / loss by holding", anchor=False)
            show_chart(pl_chart(priced), alt="Unrealized profit or loss in rupees for each holding")

    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.subheader("Risk check", icon=":material/shield:", width="content", anchor=False)
            score = f" · {assessment['score']}/100" if assessment["score"] is not None else ""
            st.badge(f"{assessment['level']}{score}", color=LEVEL_BADGE.get(assessment["level"], "gray"))
        if assessment["flag_details"]:
            for f in assessment["flag_details"]:
                st.markdown(f"{SEVERITY_BADGE[f['severity']]} {f['text']}")
        else:
            st.success("No rule-based risk flags.", icon=":material/check_circle:")
        st.caption("Fixed rules: " + ", ".join(f"{k.replace('_', ' ')} = {v}"
                                               for k, v in risk.THRESHOLDS.items())
                   + ". Load history on **Price history** to add volatility and drawdown checks.")


# ------------------------------------------------------------ transactions
def _tk(name: str) -> str:
    """Key for an Add-trade field. The version bumps after each save, so the next form starts
    from fresh defaults without writing into existing widgets (which Streamlit warns about)."""
    return f"t_{name}_{st.session_state.get('t_ver', 0)}"


def _save_trade() -> None:
    """Button callback: re-check with fresh data, save, then start a fresh form."""
    s = st.session_state
    side, sym = s["t_side"], (s.get(_tk("symbol")) or "").strip().upper()
    units = float(s.get(_tk("units")) or 0)
    price = 0.0 if side == "BONUS" else float(s.get(_tk("price")) or 0)
    typed = 0.0 if side == "BONUS" else float(s.get(_tk("fees")) or 0)
    p = insights.trade_preview(db.transactions(), side, sym, s[_tk("date")], units, price, typed,
                               bool(s.get("t_auto", True)))
    if not p.ok:
        s["trade_problems"] = p.problems
        return
    db.add_transaction(str(s[_tk("date")]), sym, side, units, price, p.fees, s.get(_tk("notes")) or "")
    sector = s.get(_tk(f"sector_{sym}"))
    known_sector = db.sectors().get(sym)
    if sector and (sector != "Unassigned" or known_sector is None):
        db.set_sector(sym, sector)
    if LTP and sym not in LTP:
        flash(f"{sym} is not in the latest price list - check the spelling.", ":material/warning:")
    flash(f"Saved {SIDE_LABEL[side].lower()} of {units:g} {sym}"
          + (f" · fees {npr(p.fees, 2)}" if p.fees else "") + ".")
    s["t_ver"] = s.get("t_ver", 0) + 1


def _trade_tab() -> None:
    side = st.segmented_control("What happened?", ["BUY", "SELL", "BONUS"], default="BUY", required=True,
                                key="t_side", format_func=SIDE_LABEL.get)
    c = st.columns(3)
    trade_date = c[0].date_input("Trade date", value=date.today(), max_value=date.today(), key=_tk("date"))
    symbol = c[1].selectbox("Symbol", SYMBOL_OPTIONS, index=None, key=_tk("symbol"), accept_new_options=True,
                            placeholder="Search, e.g. NABIL",
                            help="Pick from the downloaded price list, or type a new symbol.")
    units = c[2].number_input("Units", min_value=1.0, step=1.0, value=10.0, key=_tk("units"))
    sym = (symbol or "").strip().upper()
    if sym:
        held = portfolio.held_units(tx, sym, on=trade_date)
        bits = [f"You hold **{held:g}** units on {trade_date}"]
        if sym in LTP:
            bits.append(f"latest price {npr(LTP[sym], 2)} "
                        f"(market date {data_info(db).get('market_date_reported_by_source') or 'not shown'})")
        else:
            bits.append("not in the latest price list - check the spelling")
        st.caption(":material/info: " + " · ".join(bits))

    price, typed_fees, auto = 0.0, 0.0, True
    if side != "BONUS":
        c = st.columns(3, vertical_alignment="bottom")
        price = c[0].number_input("Price per unit (Rs.)", min_value=0.0, step=1.0, value=None,
                                  placeholder="From your broker bill", key=_tk("price")) or 0.0
        typed_fees = c[1].number_input(
            "Total fees (Rs.)", min_value=0.0, step=1.0, value=0.0, key=_tk("fees"),
            help="Broker commission + SEBON fee + DP charge. Leave at 0 to have them worked out. "
                 "Don't include capital gains tax - the app estimates it separately.")
        auto = c[2].toggle("Work out fees when 0", value=True, key="t_auto", help=fees.RATES_NOTE)
    sectors = db.sectors()
    c = st.columns(2)
    cur = sectors.get(sym, "Unassigned")
    c[0].selectbox("Sector", SECTORS, index=SECTORS.index(cur) if cur in SECTORS else 0,
                   key=_tk(f"sector_{sym}"), disabled=not sym)
    c[1].text_input("Notes", placeholder="optional", key=_tk("notes"))

    p = insights.trade_preview(tx, side, sym, trade_date, units, price, typed_fees, auto)
    with st.container(border=True):
        st.markdown("**Preview**")
        if side == "BONUS":
            st.caption(f"{units:g} bonus shares are added at Rs. 0 cost, which lowers your average cost.")
        elif p.amount is not None:
            with st.container(horizontal=True, gap="large"):
                st.metric("Trade amount", npr(p.amount, 2), width="content")
                st.metric("Fees", npr(p.fees, 2), width="content",
                          help=(f"Commission {npr(p.fee_breakdown.commission, 2)} "
                                f"({p.fee_breakdown.commission_rate * 100:.2f}%) + SEBON "
                                f"{npr(p.fee_breakdown.sebon_fee, 2)} + DP {npr(p.fee_breakdown.dp_charge, 2)}. "
                                + fees.RATES_NOTE) if p.fee_breakdown else "As you entered it.")
                st.metric("You pay" if side == "BUY" else "You receive", npr(p.cash, 2), width="content")
                if p.sale_pl is not None:
                    st.metric("Profit on this sale", npr(p.sale_pl, sign=True), width="content",
                              help="FIFO: your earliest shares are treated as sold first.")
                    st.metric("Est. CGT", npr(p.sale_cgt, 2), width="content", help=tax.CGT_NOTE)
        for prob in p.problems:
            st.caption(f":material/error: {prob}")
        for prob in st.session_state.pop("trade_problems", []):
            st.error(prob, icon=":material/error:")
        st.button("Save transaction", type="primary", icon=":material/save:", disabled=not p.ok,
                  on_click=_save_trade, key="t_save")


def _dividend_tab() -> None:
    with st.form("add_dividend", clear_on_submit=True, border=False):
        c = st.columns(3)
        div_date = c[0].date_input("Date credited", value=date.today(), max_value=date.today())
        div_symbol = c[1].selectbox("Symbol", SYMBOL_OPTIONS, index=None, accept_new_options=True,
                                    placeholder="Search, e.g. NABIL", key="div_symbol")
        div_amount = c[2].number_input("Amount (Rs.)", min_value=0.0, step=1.0, value=None,
                                       placeholder="Credited to your bank",
                                       help="Enter the amount credited after tax.")
        div_notes = st.text_input("Notes", placeholder="optional", key="div_notes")
        div_submitted = st.form_submit_button("Save dividend", type="primary", icon=":material/save:")
    st.caption("Dividends don't change your units or cost. They are added to Total P/L.")
    if div_submitted:
        sym = (div_symbol or "").strip().upper()
        problems = [m for ok, m in ((sym, "Choose a symbol."),
                                    ((div_amount or 0) > 0, "Enter the amount credited (more than Rs. 0)."))
                    if not ok]
        if problems:
            for p in problems:
                st.error(p, icon=":material/error:")
        else:
            # If no units were held on that date, compute_positions reports it on every page.
            db.add_dividend(str(div_date), sym, div_amount, div_notes)
            flash(f"Saved dividend {npr(div_amount, 2)} for {sym}.")
            st.rerun()


@st.dialog("Delete this transaction?", icon=":material/delete:")
def confirm_delete(row: dict) -> None:
    what = (f"Dividend of {npr(row['amount'], 2)}" if row["side"] == "DIVIDEND"
            else f"{SIDE_LABEL[row['side']]} · {fmt_units(row['units'])} units"
                 + (f" at {npr(row['price'], 2)}" if row["side"] != "BONUS" else ""))
    st.markdown(f"**{row['symbol']}** · {row['trade_date']}  \n{what}")
    if row.get("notes"):
        st.caption(row["notes"])
    st.warning("This can't be undone. Holdings, profit/loss and tax estimates will be recalculated.",
               icon=":material/warning:")
    with st.container(horizontal=True, horizontal_alignment="right", gap="small"):
        if st.button("Cancel"):
            st.rerun()
        if st.button("Delete", type="primary", icon=":material/delete:"):
            db.delete_transaction(int(row["id"]))
            flash(f"Deleted #{row['id']} {row['side'].lower()} {row['symbol']}.", ":material/delete:")
            st.rerun()


def _transactions_table() -> None:
    with st.container(border=True):
        st.subheader("All transactions", anchor=False)
        if tx.empty:
            st.caption("No transactions yet. Add one above, import from MeroShare, or load the sample data.")
            return
        dates = pd.to_datetime(tx["trade_date"])
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            query = st.text_input("Search symbol", placeholder="e.g. NABIL", key="f_query",
                                  icon=":material/search:", width=220)
            sides = st.pills("Type", list(SIDE_LABEL), selection_mode="multi", key="f_sides",
                             format_func=SIDE_LABEL.get)
            first, last = dates.min().date(), dates.max().date()
            # Key includes the data's date span, so a newly saved trade outside the old range resets it.
            rng = st.date_input("Dates", value=(first, last), key=f"f_dates_{first}_{last}", width=260)
        start, end = (rng[0], rng[1]) if isinstance(rng, tuple) and len(rng) == 2 else (None, None)
        shown = insights.filter_transactions(tx, query, sides, start, end)
        shown = shown.sort_values(["trade_date", "id"], ascending=False).reset_index(drop=True)
        st.caption(f"Showing {len(shown)} of {len(tx)} · select a row to delete it")
        event = st.dataframe(
            styled_table(shown, money={"price": 2, "fees": 2, "amount": 2}, units=["units"]),
            hide_index=True, alt="Recorded transactions, newest first", key="tx_table",
            on_select="rerun", selection_mode="single-row",
            column_config={
                "id": st.column_config.NumberColumn("ID", width="small"),
                "trade_date": "Date", "symbol": "Symbol", "side": "Type", "units": "Units",
                "price": "Price", "fees": "Fees", "amount": "Dividend", "notes": "Notes",
            })
        picked = [i for i in (event.selection.rows if event else []) if i < len(shown)]
        if st.button("Delete selected", icon=":material/delete:", disabled=not picked):
            confirm_delete(shown.iloc[picked[0]].to_dict())


def page_transactions():
    page_header("Transactions", ":material/receipt_long:",
                "Record trades, bonus shares and cash dividends. Everything is stored on this computer.",
                show_prices=False)
    t_trade, t_div, t_io, t_sec = st.tabs([":material/swap_horiz: Add trade",
                                           ":material/payments: Record dividend",
                                           ":material/upload_file: Import / export",
                                           ":material/category: Sectors"])
    with t_trade:
        _trade_tab()
        with st.expander("Fee calculator", icon=":material/calculate:"):
            c = st.columns(2)
            calc_units = c[0].number_input("Units", min_value=1.0, step=1.0, value=100.0, key="calc_units")
            calc_price = c[1].number_input("Price per unit (Rs.)", min_value=0.0, step=1.0, value=500.0,
                                           key="calc_price")
            amount = calc_units * calc_price
            if amount > 0:
                fb = fees.trade_fees(amount)
                st.table(pd.DataFrame({
                    "Item": ["Trade amount", f"Broker commission ({fb.commission_rate * 100:.2f}%)",
                             "SEBON fee", "DP charge", "Total fees", "You pay when buying",
                             "You receive when selling (before CGT)"],
                    "Rs.": [npr(amount, 2), npr(fb.commission, 2), npr(fb.sebon_fee, 2),
                            npr(fb.dp_charge, 2), npr(fb.total, 2), npr(amount + fb.total, 2),
                            npr(amount - fb.total, 2)],
                }).set_index("Item"))
            st.caption(fees.RATES_NOTE)
    with t_div:
        _dividend_tab()
    with t_io:
        st.subheader("From MeroShare", icon=":material/account_balance:", anchor=False)
        st.caption("In MeroShare open **My Transaction History**, pick the full date range and export "
                   "it as CSV. MeroShare has no prices, so you fill in what you paid or received before "
                   "saving. Its dates are settlement dates (usually 2 trading days after the trade) - "
                   "edit them if you know the trade date.")
        ms_file = st.file_uploader("MeroShare transaction history (CSV)", type="csv", key="ms_file")
        if ms_file is not None:
            _meroshare_review(ms_file)

        st.subheader("From a CSV file", icon=":material/table_view:", anchor=False)
        st.caption("Columns: trade_date, symbol, side (BUY/SELL/BONUS/DIVIDEND), units, price, fees, "
                   "optional amount, sector and notes. DIVIDEND rows use units 0, price 0 and "
                   "amount = cash credited after tax.")
        for err in st.session_state.pop("import_errors", []):
            st.error(err, icon=":material/error:")
        up = st.file_uploader("CSV file", type="csv")
        with st.container(horizontal=True, gap="small"):
            if st.button("Import file", icon=":material/upload:", disabled=up is None):
                _import_csv(pd.read_csv(up))
            if SAMPLE_TX.exists() and st.button("Load sample transactions", icon=":material/science:",
                                                help="Made-up trades for the demo, marked SAMPLE."):
                _import_csv(pd.read_csv(SAMPLE_TX))
            if not tx.empty:
                st.download_button("Export CSV", tx.drop(columns=["id"]).to_csv(index=False),
                                   "transactions.csv", "text/csv", icon=":material/download:")
    with t_sec:
        sectors = db.sectors()
        held = valued["symbol"].tolist() if not valued.empty else []
        if not held:
            st.caption("Sectors can be set once you hold some stocks.")
        else:
            st.caption("Sectors drive the sector allocation chart and the sector risk rule.")
        with st.grid(3, min_column_width=200, gap="small"):
            for s in held:
                cur = sectors.get(s, "Unassigned")
                new = st.selectbox(s, SECTORS, index=SECTORS.index(cur) if cur in SECTORS else 0,
                                   key=f"sec_{s}")
                if new != cur:
                    db.set_sector(s, new)
                    flash(f"{s} sector set to {new}.")
                    st.rerun()

    _transactions_table()


def _meroshare_review(ms_file) -> None:
    """Show MeroShare rows in an editable table; save only ticked rows that have a price."""
    try:
        parsed = meroshare.parse_transaction_history(pd.read_csv(ms_file))
    except (ValueError, pd.errors.ParserError, UnicodeDecodeError) as e:
        st.error(str(e), icon=":material/error:")
        return
    if parsed.skipped:
        with st.expander(f"{len(parsed.skipped)} rows not imported", icon=":material/info:"):
            for s in parsed.skipped:
                st.caption(s)
    rows = parsed.rows.copy()
    if rows.empty:
        st.info("No buys, sells or bonus shares found in this file.", icon=":material/info:")
        return
    dup = meroshare.mark_duplicates(rows, tx)
    rows.insert(0, "include", ~dup)
    rows["trade_date"] = pd.to_datetime(rows["trade_date"])
    if dup.any():
        st.warning(f"{int(dup.sum())} rows match transactions you already saved, so they are unticked.",
                   icon=":material/warning:")
    edited = st.data_editor(
        rows, key=f"ms_editor_{ms_file.file_id}", hide_index=True, num_rows="fixed",
        disabled=["symbol", "side", "kind", "units"],
        alt="MeroShare rows to review before importing",
        column_config={
            "include": st.column_config.CheckboxColumn("Import"),
            "trade_date": st.column_config.DateColumn("Date", required=True),
            "symbol": "Symbol", "side": "Type",
            "kind": st.column_config.TextColumn("Source", help="secondary = bought/sold on NEPSE"),
            "units": st.column_config.NumberColumn("Units", format="%g"),
            "price": st.column_config.NumberColumn(
                "Price (Rs.)", min_value=0.0, format="%.2f",
                help="What you paid or received per unit. Required for BUY and SELL; "
                     "ignored for BONUS. For IPO/rights shares use your allotment price."),
            "fees": st.column_config.NumberColumn("Fees (Rs.)", min_value=0.0, format="%.2f"),
            "notes": "Notes",
        })
    auto = st.checkbox("Work out fees for NEPSE buys/sells left at 0", value=True, key="ms_auto",
                       help=fees.RATES_NOTE)
    todo = edited[edited["include"]]
    missing = meroshare.missing_prices(todo)
    if not todo.empty and not missing.empty:
        st.caption(f":material/edit: Enter a price for {len(missing)} ticked BUY/SELL row(s) to save, "
                   f"e.g. {missing.iloc[0]['symbol']} on {pd.Timestamp(missing.iloc[0]['trade_date']).date()}.")
    if st.button(f"Save {len(todo)} ticked rows", type="primary", icon=":material/save:",
                 disabled=todo.empty or not missing.empty):
        final = meroshare.rows_to_save(todo, auto_fees=auto)
        for r in final.itertuples():
            db.add_transaction(r.trade_date, r.symbol, r.side, float(r.units), r.price, r.fees, r.notes)
        flash(f"Imported {len(final)} MeroShare rows. Set sectors on the Sectors tab.")
        st.rerun()


def _import_csv(df: pd.DataFrame):
    df.columns = [c.strip().lower() for c in df.columns]
    if "date" in df.columns and "trade_date" not in df.columns:
        df = df.rename(columns={"date": "trade_date"})
    need = {"trade_date", "symbol", "side", "units", "price"}
    if not need.issubset(df.columns):
        st.error(f"CSV needs columns: {', '.join(sorted(need))}", icon=":material/error:")
        return
    n, skipped = 0, []
    for r in df.itertuples(index=False):
        try:
            notes = getattr(r, "notes", "")
            notes = "" if pd.isna(notes) else str(notes)
            if str(r.side).strip().upper() == "DIVIDEND":
                db.add_dividend(str(r.trade_date), str(r.symbol), getattr(r, "amount", None), notes)
            else:
                db.add_transaction(str(r.trade_date), str(r.symbol), str(r.side), float(r.units),
                                   float(r.price), float(getattr(r, "fees", 0) or 0), notes)
            if "sector" in df.columns and isinstance(r.sector, str) and r.sector.strip():
                db.set_sector(str(r.symbol), r.sector)
            n += 1
        except Exception as e:  # noqa: BLE001
            skipped.append(f"Row skipped ({r.symbol} {r.trade_date}): {e}")
    st.session_state["import_errors"] = skipped
    flash(f"Imported {n} transactions" + (f", skipped {len(skipped)}." if skipped else "."),
          ":material/warning:" if skipped else ":material/check_circle:")
    st.rerun()


# ------------------------------------------------------------ holdings
def _stock_detail(sym: str) -> None:
    d = insights.position_detail(sym, tx, res, valued)
    h = d["holding"] or {}
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.subheader(sym, icon=":material/query_stats:", anchor=False, width="content")
            if h.get("sector"):
                st.badge(h["sector"], color="gray")
            st.page_link(PAGE_HIST, label="Price history", icon=":material/candlestick_chart:",
                         query_params={"symbol": sym})
        with st.grid(4, min_column_width=160, gap="small"):
            st.metric("Units", fmt_units(h.get("units")), border=True)
            st.metric("Avg cost", npr(h.get("avg_cost"), 2), border=True,
                      help=insights.GLOSSARY["Cost / invested"])
            st.metric("LTP", npr(h.get("ltp"), 2), border=True, help=insights.GLOSSARY["LTP"])
            st.metric("Unrealized P/L", npr(h.get("unrealized_pl"), sign=True), pct(h.get("unrealized_pct")),
                      border=True)
            st.metric("Realized P/L", npr(d["realized_pl"], sign=True), border=True)
            st.metric("Dividends", npr(d["dividends"]), border=True)
            st.metric("Est. CGT so far", npr(d["est_cgt"]), border=True, help=tax.CGT_NOTE)
            st.metric("Weight", pct(h.get("weight_pct"), sign=False), border=True,
                      help=insights.GLOSSARY["Weight"])
        left, right = st.columns([1, 1.4])
        with left:
            st.markdown("**Open lots** (sold first → last)")
            st.dataframe(
                styled_table(d["lots"], money={"cost": 0, "cost_per_unit": 2}, units=["units"]),
                hide_index=True, alt=f"Open FIFO lots for {sym}",
                column_config={"date": st.column_config.DateColumn("Bought"), "units": "Units",
                               "cost": "Cost", "cost_per_unit": "Cost / unit",
                               "held_days": st.column_config.NumberColumn("Days held"),
                               "long_term_in_days": st.column_config.NumberColumn(
                                   "Long-term in", format="%d days",
                                   help=f"Days until the lot has been held more than "
                                        f"{tax.LONG_TERM_AFTER_DAYS} days (lower CGT rate). 0 = already.")})
        with right:
            st.markdown("**Transactions**")
            st.dataframe(
                styled_table(d["transactions"].drop(columns=["symbol"]),
                             money={"price": 2, "fees": 2, "amount": 2}, units=["units"]),
                hide_index=True, alt=f"Transactions for {sym}",
                column_config={"id": st.column_config.NumberColumn("ID", width="small"),
                               "trade_date": "Date", "side": "Type", "units": "Units", "price": "Price",
                               "fees": "Fees", "amount": "Dividend", "notes": "Notes"})


def page_holdings():
    page_header("Holdings & P/L", ":material/account_balance_wallet:",
                "What you own, what it cost, what it is worth, and what you have earned.")
    if tx.empty:
        empty_state("No holdings yet", "Add trades on the Transactions page to see them here.")
        return

    with st.container(border=True):
        st.subheader("Current holdings", anchor=False)
        if valued.empty:
            st.caption("You don't hold any shares right now.")
        else:
            st.caption(":material/touch_app: Select a row to see its lots, dividends and history.")
            show = valued[["symbol", "sector", "units", "avg_cost", "cost_basis", "ltp", "market_value",
                           "unrealized_pl", "unrealized_pct", "dividends", "weight_pct", "first_buy"]]
            event = st.dataframe(
                styled_table(show, money={"avg_cost": 2, "cost_basis": 0, "ltp": 2, "market_value": 0,
                                          "dividends": 0},
                             signed={"unrealized_pl": 0}, pcts=["unrealized_pct"], units=["units"],
                             colored=["unrealized_pl", "unrealized_pct"]),
                hide_index=True, alt="Current holdings with cost, value, profit and dividends",
                key="hold_table", on_select="rerun", selection_mode="single-row",
                column_config={
                    "symbol": st.column_config.Column("Symbol", pinned=True),
                    "sector": "Sector",
                    "units": "Units",
                    "avg_cost": st.column_config.Column("Avg cost", help=insights.GLOSSARY["Cost / invested"]),
                    "cost_basis": "Cost",
                    "ltp": st.column_config.Column("LTP", help=insights.GLOSSARY["LTP"]),
                    "market_value": "Value",
                    "unrealized_pl": st.column_config.Column("Unrealized P/L",
                                                             help=insights.GLOSSARY["Unrealized P/L"]),
                    "unrealized_pct": "Unrealized %",
                    "dividends": st.column_config.Column("Dividends", help=insights.GLOSSARY["Dividends"]),
                    "weight_pct": st.column_config.ProgressColumn("Weight", format="%.1f%%",
                                                                  min_value=0, max_value=100),
                    "first_buy": st.column_config.DateColumn("First buy"),
                })
            st.caption("Cost uses First-In-First-Out. Buy cost includes fees; bonus shares cost Rs. 0. "
                       "Dividends are cash credited after tax and do not change units or cost.")
            picked = [i for i in (event.selection.rows if event else []) if i < len(show)]
            if picked:
                _stock_detail(show.iloc[picked[0]]["symbol"])

    left, right = st.columns(2)
    with left, st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader("Realized profit / loss", width="content", anchor=False)
            if not res.realized.empty:
                st.badge(npr(summary["realized_pl"], sign=True),
                         color="green" if summary["realized_pl"] >= 0 else "red")
                st.badge(f"Est. CGT {npr(summary['estimated_cgt'])}", icon=":material/account_balance:",
                         color="gray", help=tax.CGT_NOTE)
        if res.realized.empty:
            st.caption("No sales yet.")
        else:
            st.dataframe(
                styled_table(res.realized, money={"sell_price": 2, "proceeds": 0, "cost_basis": 0,
                                                  "est_cgt": 2},
                             signed={"realized_pl": 0}, pcts=["realized_pct"], units=["units"],
                             colored=["realized_pl", "realized_pct"]),
                hide_index=True, alt="Closed sales with realized profit or loss",
                column_order=["date", "symbol", "units", "sell_price", "proceeds", "cost_basis",
                              "realized_pl", "realized_pct", "est_cgt"],
                column_config={
                    "date": st.column_config.DateColumn("Date"),
                    "symbol": "Symbol",
                    "units": "Units",
                    "sell_price": "Sell price",
                    "proceeds": "Proceeds",
                    "cost_basis": "Cost",
                    "realized_pl": "Realized P/L",
                    "realized_pct": "Realized %",
                    "est_cgt": st.column_config.Column(
                        "Est. CGT", help=f"{tax.CGT_RATES['short_term'] * 100:g}% on gains from shares "
                                         f"held {tax.LONG_TERM_AFTER_DAYS} days or less, "
                                         f"{tax.CGT_RATES['long_term'] * 100:g}% if held longer."),
                })
            st.caption(f"Realized P/L is before capital gains tax; after the estimated tax it is "
                       f"{npr(summary['realized_pl_after_est_cgt'], sign=True)}. {tax.CGT_NOTE}")

    with right, st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader("Dividends received", width="content", anchor=False)
            if not res.dividends.empty:
                st.badge(npr(summary["dividends_received"]), color="green")
        if res.dividends.empty:
            st.caption("No cash dividends recorded yet. Add them on the Transactions page.")
        else:
            held_now = set(valued["symbol"]) if not valued.empty else set()
            per_stock = res.dividends.groupby("symbol", as_index=False).agg(
                payments=("amount", "size"), total=("amount", "sum"), last_paid=("date", "max"))
            per_stock["still_held"] = per_stock["symbol"].isin(held_now)
            st.dataframe(
                styled_table(per_stock, money={"total": 2}),
                hide_index=True, alt="Cash dividends received per stock",
                column_config={
                    "symbol": "Symbol",
                    "payments": st.column_config.NumberColumn("Payments"),
                    "total": "Total",
                    "last_paid": st.column_config.DateColumn("Last credited"),
                    "still_held": st.column_config.CheckboxColumn("Still held"),
                })
            st.caption("Amounts credited after tax, including stocks you no longer hold.")


# ------------------------------------------------------------ price history
def page_history():
    page_header("Price history", ":material/candlestick_chart:",
                "Daily prices from MeroLagani, with your own buys, sells and average cost marked.",
                show_prices=False)
    held = valued["symbol"].tolist() if not valued.empty else []
    all_syms = sorted(set(held) | set(SYMBOL_OPTIONS))
    if not all_syms:
        empty_state("Nothing to chart yet", "Refresh prices or add a holding first.")
        return
    wanted = str(st.query_params.get("symbol", "")).upper()
    with_history = [s for s in held if not db.history(s).empty]
    default = (wanted if wanted in all_syms else with_history[0] if with_history
               else held[0] if held else all_syms[0])
    with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
        sym = st.selectbox("Symbol", all_syms, index=all_syms.index(default), width=240)
        days = st.segmented_control("Period", [90, 180, 365, 730], default=365, required=True,
                                    format_func=lambda d: f"{d // 365}Y" if d >= 365 else f"{d // 30}M")
        download = st.button("Download history", icon=":material/download:")
    if download:
        try:
            with st.spinner(f"Downloading {sym} history from MeroLagani..."):
                h = market.fetch_history(sym, int(days))
            if h.empty:
                st.warning("Source returned no history for this symbol.", icon=":material/warning:")
            else:
                db.save_history(sym, h, "MeroLagani")
        except market.MarketDataError as e:
            st.error(f"{e}. Showing saved history, if any.", icon=":material/error:")

    pos = valued.set_index("symbol").loc[sym].to_dict() if sym in held else None
    if pos:
        st.caption(f":material/account_balance_wallet: You hold **{fmt_units(pos['units'])}** units at an "
                   f"average cost of **{npr(pos['avg_cost'], 2)}** · LTP {npr(pos['ltp'], 2)} · "
                   f"unrealized {npr(pos['unrealized_pl'], sign=True)} ({pct(pos['unrealized_pct'])})")

    hist = db.history(sym)
    with st.container(border=True):
        if hist.empty:
            st.caption("No saved history yet - click **Download history**.")
        else:
            # datetime.timedelta: pd.Timedelta(days=...) warns under this pandas/NumPy combination.
            cutoff = pd.Timestamp.today().normalize() - timedelta(days=int(days))
            h = hist[hist["date"] >= cutoff].copy()
            if h.empty:
                h = hist.copy()
            h["MA20"] = h["close"].rolling(20).mean()
            h["MA50"] = h["close"].rolling(50).mean()
            st.caption(f"Source: {h['source'].iloc[-1]} · last trading day in data: "
                       f"{h['date'].iloc[-1].date()} · downloaded {to_npt(h['fetched_at'].iloc[-1])}")
            fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25],
                                vertical_spacing=0.03)
            fig.add_trace(go.Candlestick(x=h["date"], open=h["open"], high=h["high"], low=h["low"],
                                         close=h["close"], name=sym,
                                         increasing_line_color=GAIN, decreasing_line_color=LOSS),
                          row=1, col=1)
            fig.add_trace(go.Scatter(x=h["date"], y=h["MA20"], name="20-day avg", line=dict(width=2)),
                          row=1, col=1)
            fig.add_trace(go.Scatter(x=h["date"], y=h["MA50"], name="50-day avg", line=dict(width=2)),
                          row=1, col=1)
            fig.add_trace(go.Bar(x=h["date"], y=h["volume"], name="Volume", marker_color="#94A3B8",
                                 showlegend=False), row=2, col=1)
            mine = tx[(tx["symbol"] == sym) & (tx["side"].isin(["BUY", "SELL"]))] if not tx.empty else tx
            for side, color, symb in (("BUY", GAIN, "triangle-up"), ("SELL", LOSS, "triangle-down")):
                m = mine[mine["side"] == side] if not mine.empty else mine
                if not m.empty:
                    fig.add_trace(go.Scatter(x=pd.to_datetime(m["trade_date"]), y=m["price"], mode="markers",
                                             name=f"My {side.lower()}s",
                                             marker=dict(color=color, size=12, symbol=symb)), row=1, col=1)
            if pos and pos.get("avg_cost"):
                fig.add_hline(y=pos["avg_cost"], line_dash="dot", line_width=1.5, row=1, col=1,
                              annotation_text=f"Your avg cost {npr(pos['avg_cost'], 2)}",
                              annotation_position="top left")
            fig.update_layout(height=560, xaxis_rangeslider_visible=False, margin=dict(l=0, r=0, t=8, b=0),
                              legend=dict(orientation="h", y=1.04, x=0), hovermode="x unified")
            fig.update_yaxes(title_text="Rs.", row=1, col=1)
            show_chart(fig, alt=f"{sym} daily candlestick prices with moving averages and volume")

            s = risk.stock_stats(h["close"])
            with st.grid(5, min_column_width=150, gap="small"):
                st.metric("Period return", pct(s.get("return_pct")), border=True)
                st.metric("Annual volatility", pct(s.get("annual_volatility_pct"), sign=False), border=True,
                          help=insights.GLOSSARY["Volatility"])
                st.metric("Max drawdown", pct(s.get("max_drawdown_pct")), border=True,
                          help=insights.GLOSSARY["Max drawdown"])
                st.metric("Period high", npr(s.get("high"), 2), border=True)
                st.metric("Period low", npr(s.get("low"), 2), border=True)

    with st.container(border=True):
        st.subheader("Whole-portfolio risk from history", anchor=False)
        st.caption("Downloads history for every holding, then measures volatility and worst fall "
                   "using today's weights. Used by the risk check and AI insights.")
        if st.button("Download history for all holdings", icon=":material/cloud_download:",
                     disabled=not held):
            prog = st.progress(0.0, text="Starting...")
            for i, s in enumerate(held):
                try:
                    h = market.fetch_history(s, 365)
                    if not h.empty:
                        db.save_history(s, h, "MeroLagani")
                except market.MarketDataError as e:
                    st.warning(str(e), icon=":material/warning:")
                prog.progress((i + 1) / len(held), text=f"{s} ({i + 1} of {len(held)})")
        saved = {s: db.history(s) for s in held}
        closes = {s: h.set_index("date")["close"] for s, h in saved.items() if not h.empty}
        stats = risk.portfolio_history_stats(valued, closes)
        if stats:
            st.session_state["hist_stats"] = stats
            with st.grid(3, min_column_width=180, gap="small"):
                st.metric("Annual volatility", pct(stats["annual_volatility_pct"], sign=False), border=True)
                st.metric("Max drawdown", pct(stats["max_drawdown_pct"]), border=True)
                st.metric(f"Return over {stats['history_days']} days", pct(stats["period_return_pct"]),
                          border=True)
            st.caption("Based on: " + ", ".join(stats["symbols_with_history"]))
        else:
            st.caption("Not enough saved history yet.")


# ------------------------------------------------------------ AI
def page_ai():
    page_header("AI insights", ":material/auto_awesome:",
                "Claude explains your numbers in plain language. It only sees the computed figures "
                "shown at the bottom of this page.")
    if valued.empty:
        empty_state("Add holdings first", "Insights need at least one holding.")
        return
    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    with st.grid(3, min_column_width=180, gap="small"):
        st.metric("Rule-based risk level", assessment["level"], border=True)
        st.metric("Risk score", f"{assessment['score']}/100" if assessment["score"] is not None else "—",
                  border=True)
        st.metric("Effective no. of holdings", assessment["metrics"].get("effective_holdings", "—"),
                  border=True, help="1 ÷ sum of squared weights. Lower means more concentrated.")

    with st.container(border=True):
        st.subheader("About you", icon=":material/person:", anchor=False)
        st.caption("Makes the explanation personal. Nothing here changes the numbers.")
        goal = st.selectbox("Main goal", ["Long-term growth", "Regular dividend income",
                                          "Short-term trading", "Saving for a specific purchase"])
        with st.container(horizontal=True, gap="medium"):
            horizon = st.segmented_control("Time horizon", ["Under 1 year", "1-3 years", "3-5 years", "5+ years"],
                                           default="3-5 years", required=True)
            tolerance = st.segmented_control("Risk tolerance", ["Low", "Medium", "High"],
                                             default="Medium", required=True)
            language = st.segmented_control("Language", ["English", "Nepali"], default="English",
                                            required=True)
        extra = st.text_area("Anything else Claude should know? (optional)",
                             placeholder="e.g. I want less exposure to banks; I need cash in 2 years")

    payload = ai.build_payload(summary, valued, res.realized, assessment, data_info(db),
                               {"goal": goal, "time_horizon": horizon, "risk_tolerance": tolerance,
                                "notes": extra}, res.dividends)
    if st.button("Generate insights", type="primary", icon=":material/auto_awesome:"):
        try:
            with st.spinner("Asking Claude..."):
                st.session_state["ai_text"] = ai.generate_insights(payload, key_input or None, model, language)
        except ai.AIUnavailable as e:
            st.error(str(e), icon=":material/error:")
    if st.session_state.get("ai_text"):
        with st.container(border=True):
            st.markdown(st.session_state["ai_text"])
    with st.expander("Exactly what is sent to Claude (computed numbers only)", icon=":material/data_object:"):
        st.json(payload)


# ============================================================ navigation
PAGE_DASH = st.Page(page_dashboard, title="Dashboard", icon=":material/dashboard:",
                    url_path="dashboard", default=True)
PAGE_HOLD = st.Page(page_holdings, title="Holdings & P/L", icon=":material/account_balance_wallet:",
                    url_path="holdings")
PAGE_TX = st.Page(page_transactions, title="Transactions", icon=":material/receipt_long:",
                  url_path="transactions")
PAGE_HIST = st.Page(page_history, title="Price history", icon=":material/candlestick_chart:",
                    url_path="history")
PAGE_AI = st.Page(page_ai, title="AI insights", icon=":material/auto_awesome:", url_path="insights")

st.navigation({"Portfolio": [PAGE_DASH, PAGE_HOLD, PAGE_TX],
               "Research": [PAGE_HIST, PAGE_AI]}).run()
