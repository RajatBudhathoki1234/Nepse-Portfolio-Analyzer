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

from nepse import ai, fees, market, meroshare, portfolio, risk, tax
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
    """Queue a toast that survives the st.rerun() that follows a save."""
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


def page_header(title: str, icon: str, subtitle: str, show_prices: bool = True) -> None:
    st.title(title, icon=icon)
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


# ============================================================ pages
def page_dashboard():
    page_header("Dashboard", ":material/dashboard:", "Your whole portfolio at a glance.")
    if valued.empty:
        empty_state("No holdings yet", "Add a trade, or load the sample data, on the Transactions page.")
        return

    s = summary
    with st.grid(3, min_column_width=200, gap="small"):
        st.metric("Market value", npr(s["market_value"]), border=True, height="stretch",
                  help="Units held × latest downloaded price. Holdings with no price are left out.")
        st.metric("Invested (cost)", npr(s["invested_cost"]), border=True, height="stretch",
                  help="What your current holdings cost, including fees (FIFO).")
        st.metric("Today's change", npr(s["day_change"], sign=True), border=True, height="stretch",
                  help="(Latest price − previous close) × units, for priced holdings.")
    with st.grid(4, min_column_width=200, gap="small"):
        st.metric("Unrealized P/L", npr(s["unrealized_pl"], sign=True), pct(s["unrealized_pct"]),
                  border=True, height="stretch", help="Paper profit on shares you still hold.")
        st.metric("Realized P/L", npr(s["realized_pl"], sign=True), border=True, height="stretch",
                  help="Profit already locked in by selling, before capital gains tax. "
                       f"Estimated CGT on these sales: {npr(s['estimated_cgt'])} (see Holdings & P/L).")
        st.metric("Dividends received", npr(s["dividends_received"]), border=True, height="stretch",
                  help="Cash dividends credited to your bank (after tax), including stocks you have sold.")
        st.metric("Total P/L", npr(s["total_pl"], sign=True), border=True, height="stretch",
                  help="Unrealized + realized + dividends received.")

    priced = valued[valued["market_value"].notna()]
    if priced.empty:
        st.info("Charts appear once prices are downloaded.", icon=":material/info:")
    else:
        left, right = st.columns(2)
        with left, st.container(border=True, height="stretch"):
            st.subheader("Allocation by stock")
            show_chart(allocation_chart(priced, "symbol"), alt="Share of portfolio value by stock")
        with right, st.container(border=True, height="stretch"):
            st.subheader("Allocation by sector")
            sec = priced.groupby("sector", as_index=False)[["market_value", "weight_pct"]].sum()
            show_chart(allocation_chart(sec, "sector"), alt="Share of portfolio value by sector")
        with st.container(border=True):
            st.subheader("Unrealized profit / loss by holding")
            show_chart(pl_chart(priced), alt="Unrealized profit or loss in rupees for each holding")

    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.subheader("Risk check", icon=":material/shield:", width="content")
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


def page_transactions():
    page_header("Transactions", ":material/receipt_long:",
                "Record trades, bonus shares and cash dividends. Everything is stored on this computer.",
                show_prices=False)
    known = set(prices["symbol"]) if not prices.empty else set()
    sectors = db.sectors()

    t_trade, t_div, t_io, t_sec = st.tabs([":material/swap_horiz: Add trade",
                                           ":material/payments: Record dividend",
                                           ":material/upload_file: Import / export",
                                           ":material/category: Sectors"])
    with t_trade:
        with st.form("add_tx", clear_on_submit=True, border=False):
            c = st.columns(4)
            d = c[0].date_input("Date", value=date.today(), max_value=date.today())
            symbol = c[1].text_input("Symbol", placeholder="e.g. NABIL").strip().upper()
            side = c[2].selectbox("Type", ["BUY", "SELL", "BONUS"],
                                  help="BONUS = bonus shares received (cost Rs. 0). "
                                       "Record IPO and rights shares as BUY at the price paid.")
            units = c[3].number_input("Units", min_value=1.0, step=1.0, value=10.0)
            c = st.columns(4)
            price = c[0].number_input("Price per unit (Rs.)", min_value=0.0, step=1.0, value=0.0,
                                      help="Your actual trade price. Ignored for BONUS.")
            fee_amount = c[1].number_input(
                "Total fees (Rs.)", min_value=0.0, step=1.0, value=0.0,
                help="Broker commission + SEBON fee + DP charge from your bill. Leave at 0 to have "
                     "them worked out. Don't include capital gains tax - the app estimates it separately.")
            sector = c[2].selectbox("Sector", SECTORS,
                                    index=SECTORS.index(sectors.get(symbol, "Unassigned"))
                                    if sectors.get(symbol, "Unassigned") in SECTORS else 0)
            notes = c[3].text_input("Notes", placeholder="optional")
            auto_fees = st.checkbox("Work out fees when Total fees is 0 (BUY/SELL only)", value=True,
                                    help=fees.RATES_NOTE)
            submitted = st.form_submit_button("Save transaction", type="primary", icon=":material/save:")

        if submitted:
            problems = []
            if not symbol:
                problems.append("Enter a symbol.")
            if side in ("BUY", "SELL") and price <= 0:
                problems.append("Enter the trade price.")
            fee_msg = ""
            if auto_fees and side in ("BUY", "SELL") and price > 0 and fee_amount == 0:
                fb = fees.trade_fees(units * price)
                fee_amount = fb.total
                fee_msg = (f" Fees {npr(fb.total, 2)} = commission {npr(fb.commission, 2)} + SEBON "
                           f"{npr(fb.sebon_fee, 2)} + DP {npr(fb.dp_charge, 2)}.")
            if side == "SELL" and symbol:
                trial = pd.concat([tx, pd.DataFrame([{"id": 10**9, "trade_date": str(d), "symbol": symbol,
                                                      "side": "SELL", "units": units, "price": price,
                                                      "fees": fee_amount}])], ignore_index=True)
                if len(portfolio.compute_positions(trial).errors) > len(res.errors):
                    problems.append(f"You don't hold {units:g} units of {symbol} on {d}.")
            if problems:
                for p in problems:
                    st.error(p, icon=":material/error:")
            else:
                db.add_transaction(str(d), symbol, side, units, price, fee_amount, notes)
                if sector != "Unassigned" or symbol not in sectors:
                    db.set_sector(symbol, sector)
                if known and symbol not in known:
                    flash(f"{symbol} was not in the latest price list - check the spelling.",
                          ":material/warning:")
                flash(f"Saved {side} {units:g} {symbol}.{fee_msg}")
                st.rerun()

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
        with st.form("add_dividend", clear_on_submit=True, border=False):
            c = st.columns(4)
            div_date = c[0].date_input("Date credited", value=date.today(), max_value=date.today())
            div_symbol = c[1].text_input("Symbol", placeholder="e.g. NABIL", key="div_symbol").strip().upper()
            div_amount = c[2].number_input("Amount (Rs.)", min_value=0.0, step=1.0, value=0.0,
                                           help="Enter the amount credited after tax.")
            div_notes = c[3].text_input("Notes", placeholder="optional", key="div_notes")
            div_submitted = st.form_submit_button("Save dividend", type="primary", icon=":material/save:")
        st.caption("Dividends don't change your units or cost. They are added to Total P/L.")

        if div_submitted:
            problems = []
            if not div_symbol:
                problems.append("Enter a symbol.")
            if div_amount <= 0:
                problems.append("Enter the amount credited (more than Rs. 0).")
            if problems:
                for p in problems:
                    st.error(p, icon=":material/error:")
            else:
                # If no units were held on that date, compute_positions reports it on every page.
                db.add_dividend(str(div_date), div_symbol, div_amount, div_notes)
                flash(f"Saved dividend {npr(div_amount, 2)} for {div_symbol}.")
                st.rerun()

    with t_io:
        st.subheader("From MeroShare", icon=":material/account_balance:")
        st.caption("In MeroShare open **My Transaction History**, pick the full date range and export "
                   "it as CSV. MeroShare has no prices, so you fill in what you paid or received before "
                   "saving. Its dates are settlement dates (usually 2 trading days after the trade) - "
                   "edit them if you know the trade date.")
        ms_file = st.file_uploader("MeroShare transaction history (CSV)", type="csv", key="ms_file")
        if ms_file is not None:
            _meroshare_review(ms_file)

        st.subheader("From a CSV file", icon=":material/table_view:")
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
        held = valued["symbol"].tolist() if not valued.empty else []
        if not held:
            st.caption("Sectors can be set once you hold some stocks.")
        with st.grid(3, min_column_width=200, gap="small"):
            for s in held:
                cur = sectors.get(s, "Unassigned")
                new = st.selectbox(s, SECTORS, index=SECTORS.index(cur) if cur in SECTORS else 0,
                                   key=f"sec_{s}")
                if new != cur:
                    db.set_sector(s, new)
                    flash(f"{s} sector set to {new}.")
                    st.rerun()

    with st.container(border=True):
        st.subheader("All transactions")
        if tx.empty:
            st.caption("No transactions yet. Add one above or load the sample data.")
            return
        show = tx.sort_values(["trade_date", "id"], ascending=False)
        st.dataframe(
            styled_table(show, money={"price": 2, "fees": 2, "amount": 2}, units=["units"]),
            hide_index=True, alt="All recorded transactions, newest first",
            column_config={
                "id": st.column_config.NumberColumn("ID", width="small"),
                "trade_date": "Date",
                "symbol": "Symbol",
                "side": "Type",
                "units": "Units",
                "price": "Price",
                "fees": "Fees",
                "amount": "Dividend",
                "notes": "Notes",
            })
        labels = {int(r.id): f"#{r.id} · {r.trade_date} · {r.side} {r.symbol}" for r in show.itertuples()}
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            del_id = st.selectbox("Delete a transaction", list(labels), format_func=labels.get,
                                  width=360)
            if st.button("Delete", icon=":material/delete:"):
                db.delete_transaction(int(del_id))
                flash(f"Deleted {labels[int(del_id)]}.", ":material/delete:")
                st.rerun()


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


def page_holdings():
    page_header("Holdings & P/L", ":material/account_balance_wallet:",
                "What you own, what it cost, what it is worth, and what you have earned.")

    with st.container(border=True):
        st.subheader("Current holdings")
        if valued.empty:
            st.caption("No holdings yet.")
        else:
            show = valued[["symbol", "sector", "units", "avg_cost", "cost_basis", "ltp", "market_value",
                           "unrealized_pl", "unrealized_pct", "dividends", "weight_pct", "first_buy"]]
            st.dataframe(
                styled_table(show, money={"avg_cost": 2, "cost_basis": 0, "ltp": 2, "market_value": 0,
                                          "dividends": 0},
                             signed={"unrealized_pl": 0}, pcts=["unrealized_pct"], units=["units"],
                             colored=["unrealized_pl", "unrealized_pct"]),
                hide_index=True, alt="Current holdings with cost, value, profit and dividends",
                column_config={
                    "symbol": st.column_config.Column("Symbol", pinned=True),
                    "sector": "Sector",
                    "units": "Units",
                    "avg_cost": "Avg cost",
                    "cost_basis": "Cost",
                    "ltp": st.column_config.Column("LTP", help="Latest downloaded price"),
                    "market_value": "Value",
                    "unrealized_pl": "Unrealized P/L",
                    "unrealized_pct": "Unrealized %",
                    "dividends": st.column_config.Column("Dividends",
                                                             help="Cash credited after tax"),
                    "weight_pct": st.column_config.ProgressColumn("Weight", format="%.1f%%",
                                                                  min_value=0, max_value=100),
                    "first_buy": st.column_config.DateColumn("First buy"),
                })
            st.caption("Cost uses First-In-First-Out. Buy cost includes fees; bonus shares cost Rs. 0. "
                       "Dividends are cash credited after tax and do not change units or cost.")

    left, right = st.columns(2)
    with left, st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader("Realized profit / loss", width="content")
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
            st.subheader("Dividends received", width="content")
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


def page_history():
    page_header("Price history", ":material/candlestick_chart:",
                "Daily prices from MeroLagani, with your own buys and sells marked.", show_prices=False)
    held = valued["symbol"].tolist() if not valued.empty else []
    all_syms = sorted(set(held) | (set(prices["symbol"]) if not prices.empty else set()))
    if not all_syms:
        empty_state("Nothing to chart yet", "Refresh prices or add a holding first.")
        return
    with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
        sym = st.selectbox("Symbol", all_syms, index=all_syms.index(held[0]) if held else 0, width=240)
        days = st.segmented_control("Period", [90, 180, 365, 730], default=365, required=True,
                                    format_func=lambda d: f"{d // 365}Y" if d >= 365 else f"{d // 30}M")
        download = st.button("Download history", icon=":material/download:")
    if download:
        try:
            with st.spinner(f"Downloading {sym} history from MeroLagani..."):
                h = market.fetch_history(sym, days)
            if h.empty:
                st.warning("Source returned no history for this symbol.", icon=":material/warning:")
            else:
                db.save_history(sym, h, "MeroLagani")
        except market.MarketDataError as e:
            st.error(f"{e}. Showing saved history, if any.", icon=":material/error:")

    hist = db.history(sym)
    with st.container(border=True):
        if hist.empty:
            st.caption("No saved history yet - click **Download history**.")
        else:
            cutoff = pd.Timestamp.today().normalize() - pd.Timedelta(days=int(days))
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
            mine = tx[(tx["symbol"] == sym) & (tx["side"].isin(["BUY", "SELL"]))]
            for side, color, symb in (("BUY", GAIN, "triangle-up"), ("SELL", LOSS, "triangle-down")):
                m = mine[mine["side"] == side]
                if not m.empty:
                    fig.add_trace(go.Scatter(x=pd.to_datetime(m["trade_date"]), y=m["price"], mode="markers",
                                             name=f"My {side.lower()}s",
                                             marker=dict(color=color, size=12, symbol=symb)), row=1, col=1)
            fig.update_layout(height=560, xaxis_rangeslider_visible=False, margin=dict(l=0, r=0, t=8, b=0),
                              legend=dict(orientation="h", y=1.04, x=0), hovermode="x unified")
            fig.update_yaxes(title_text="Rs.", row=1, col=1)
            show_chart(fig, alt=f"{sym} daily candlestick prices with moving averages and volume")

            s = risk.stock_stats(h["close"])
            with st.grid(5, min_column_width=150, gap="small"):
                st.metric("Period return", pct(s.get("return_pct")), border=True)
                st.metric("Annual volatility", pct(s.get("annual_volatility_pct"), sign=False), border=True)
                st.metric("Max drawdown", pct(s.get("max_drawdown_pct")), border=True)
                st.metric("Period high", npr(s.get("high"), 2), border=True)
                st.metric("Period low", npr(s.get("low"), 2), border=True)

    with st.container(border=True):
        st.subheader("Whole-portfolio risk from history")
        st.caption("Downloads history for every holding, then measures volatility and worst fall "
                   "using today's weights. Used by the risk check and AI insights.")
        if st.button("Download history for all holdings", icon=":material/cloud_download:") and held:
            prog = st.progress(0.0)
            for i, s in enumerate(held):
                try:
                    h = market.fetch_history(s, 365)
                    if not h.empty:
                        db.save_history(s, h, "MeroLagani")
                except market.MarketDataError as e:
                    st.warning(str(e), icon=":material/warning:")
                prog.progress((i + 1) / len(held))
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
        st.subheader("About you", icon=":material/person:")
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
