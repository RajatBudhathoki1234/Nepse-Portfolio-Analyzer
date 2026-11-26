"""NEPSE Portfolio Insights - Streamlit dashboard.

Run:  streamlit run app.py
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from nepse import ai, market, portfolio, risk
from nepse.db import PortfolioDB

APP_DIR = Path(__file__).resolve().parent
SAMPLE_TX = APP_DIR / "sample_data" / "sample_transactions.csv"
NPT = "Asia/Kathmandu"
AUTO_REFRESH_AFTER = timedelta(hours=1)
STALE_AFTER = timedelta(days=4)  # NEPSE is closed Fri/Sat + holidays, so allow a few days

SECTORS = ["Unassigned", "Commercial Banks", "Development Banks", "Finance", "Microfinance",
           "Life Insurance", "Non-Life Insurance", "Hydropower", "Manufacturing & Processing",
           "Hotels & Tourism", "Trading", "Investment", "Mutual Fund", "Others"]

st.set_page_config(page_title="NEPSE Portfolio Insights", page_icon="📈", layout="wide")


# ============================================================ helpers
@st.cache_resource
def get_db() -> PortfolioDB:
    return PortfolioDB(os.environ.get("NEPSE_DB_PATH", APP_DIR / "data" / "portfolio.db"))


def npr(x, decimals: int = 0, sign: bool = False) -> str:
    """Rs. with Nepali/Indian digit grouping: 12,34,567."""
    if x is None or pd.isna(x):
        return "—"
    neg = x < 0
    s = f"{abs(x):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    out = "Rs. " + whole + (("." + frac) if frac else "")
    if neg:
        return "-" + out
    return ("+" + out) if sign and x > 0 else out


def show_chart(fig) -> None:
    """Full-width chart on both newer (width='stretch') and older Streamlit versions."""
    try:
        st.plotly_chart(fig, width="stretch")
    except TypeError:
        st.plotly_chart(fig, use_container_width=True)


def pct(x, sign: bool = True) -> str:
    if x is None or pd.isna(x):
        return "—"
    return f"{x:+.2f}%" if sign else f"{x:.2f}%"


def to_npt(iso: str | None) -> str:
    if not iso:
        return "unknown"
    return pd.Timestamp(iso).tz_convert(NPT).strftime("%Y-%m-%d %H:%M NPT")


def refresh_prices(db: PortfolioDB, quiet: bool = False) -> bool:
    try:
        with st.spinner("Downloading latest NEPSE prices..."):
            res = market.fetch_latest_prices()
        n = db.save_snapshot(res.prices, res.source, res.market_as_of, res.fetched_at)
        if not quiet:
            st.toast(f"Saved {n} prices from {res.source} (market date {res.market_as_of or 'not shown'}).")
        return True
    except market.MarketDataError as e:
        st.session_state["price_error"] = str(e)
        return False


def load_state(db: PortfolioDB):
    tx = db.transactions()
    res = portfolio.compute_positions(tx)
    prices = db.latest_prices()
    sectors = db.sectors()
    valued = portfolio.value_holdings(res.holdings, prices, sectors)
    summary = portfolio.summarize(valued, res.realized)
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


# ============================================================ sidebar
db = get_db()

info = db.last_fetch_info()
if "auto_refreshed" not in st.session_state:
    st.session_state["auto_refreshed"] = True
    if info is None or (datetime.now(timezone.utc) - pd.Timestamp(info["fetched_at"]).to_pydatetime()
                        > AUTO_REFRESH_AFTER):
        refresh_prices(db, quiet=True)

with st.sidebar:
    st.title("📈 NEPSE Portfolio")
    page = st.radio("Go to", ["Dashboard", "Transactions", "Holdings & P/L", "Price History",
                              "AI Insights"], label_visibility="collapsed")
    st.divider()
    st.subheader("Market data")
    if st.button("🔄 Refresh prices"):
        st.session_state.pop("price_error", None)
        refresh_prices(db)
    di = data_info(db)
    if "source" in di:
        st.caption(f"**Source:** {di['source']}")
        st.caption(f"**Market date (per source):** {di['market_date_reported_by_source'] or 'not shown'}")
        st.caption(f"**Downloaded:** {di['downloaded_at']}")
        if di["is_stale"]:
            st.warning("Prices are more than 4 days old. Refresh before relying on them.")
    else:
        st.warning("No prices downloaded yet. Click **Refresh prices**.")
    if st.session_state.get("price_error"):
        st.error("Latest refresh failed - showing last saved prices.\n\n"
                 + st.session_state["price_error"][:400])
    st.divider()
    st.subheader("Claude API")
    key_input = st.text_input("API key", type="password",
                              placeholder="uses ANTHROPIC_API_KEY if blank")
    if os.environ.get("ANTHROPIC_API_KEY"):
        st.caption("✅ ANTHROPIC_API_KEY found in environment.")
    model = st.text_input("Model", value=ai.DEFAULT_MODEL)
    st.caption("Educational analysis, not investment advice.")

tx, res, prices, valued, summary = load_state(db)
for err in res.errors:
    st.error(err)


def last_updated_banner():
    d = data_info(db)
    if "source" in d:
        msg = (f"Prices from **{d['source']}** · market date **{d['market_date_reported_by_source'] or 'not shown'}**"
               f" · downloaded {d['downloaded_at']}")
        (st.warning if d["is_stale"] else st.info)(msg, icon="🕒")
    else:
        st.warning("No market prices yet - values below show cost only.", icon="🕒")
    if summary["unpriced_symbols"]:
        st.warning("No price found for: " + ", ".join(summary["unpriced_symbols"])
                   + ". These are excluded from market value (we never guess a price). "
                     "Check the symbol spelling.")


# ============================================================ pages
def page_dashboard():
    st.header("Dashboard")
    last_updated_banner()
    if valued.empty:
        st.info("No holdings yet. Add transactions on the **Transactions** page, or load the sample data there.")
        return

    c = st.columns(6)
    c[0].metric("Market value", npr(summary["market_value"]))
    c[1].metric("Invested (cost)", npr(summary["invested_cost"]))
    c[2].metric("Unrealized P/L", npr(summary["unrealized_pl"], sign=True), pct(summary["unrealized_pct"]))
    c[3].metric("Realized P/L", npr(summary["realized_pl"], sign=True))
    c[4].metric("Total P/L", npr(summary["total_pl"], sign=True))
    c[5].metric("Today's change", npr(summary["day_change"], sign=True))

    priced = valued[valued["market_value"].notna()]
    left, right = st.columns(2)
    with left:
        fig = px.pie(priced, names="symbol", values="market_value", hole=0.5,
                     title="Allocation by stock")
        fig.update_traces(textinfo="label+percent")
        show_chart(fig)
    with right:
        sec = priced.groupby("sector", as_index=False)["market_value"].sum()
        fig = px.pie(sec, names="sector", values="market_value", hole=0.5,
                     title="Allocation by sector")
        fig.update_traces(textinfo="label+percent")
        show_chart(fig)

    pl = priced.sort_values("unrealized_pl")
    fig = go.Figure(go.Bar(x=pl["symbol"], y=pl["unrealized_pl"],
                           marker_color=["#2e7d32" if v >= 0 else "#c62828" for v in pl["unrealized_pl"]],
                           text=[pct(v) for v in pl["unrealized_pct"]], textposition="outside"))
    fig.update_layout(title="Unrealized profit / loss by holding (Rs.)", yaxis_title="Rs.")
    show_chart(fig)

    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    st.subheader(f"Risk check: {assessment['level']}"
                 + (f" ({assessment['score']}/100)" if assessment["score"] is not None else ""))
    for f in assessment["flags"]:
        st.markdown(f"- {f}")
    if not assessment["flags"]:
        st.success("No rule-based risk flags.")
    st.caption("Rules: " + ", ".join(f"{k.replace('_', ' ')} = {v}" for k, v in risk.THRESHOLDS.items())
               + ". Load portfolio history on **Price History** to add volatility and drawdown checks.")


def page_transactions():
    st.header("Transactions")
    known = set(prices["symbol"]) if not prices.empty else set()
    sectors = db.sectors()

    with st.form("add_tx", clear_on_submit=True):
        st.subheader("Add a transaction")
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
        fees = c[1].number_input("Total fees (Rs.)", min_value=0.0, step=1.0, value=0.0,
                                 help="Broker commission + SEBON fee + DP charge from your bill.")
        sector = c[2].selectbox("Sector", SECTORS,
                                index=SECTORS.index(sectors.get(symbol, "Unassigned"))
                                if sectors.get(symbol, "Unassigned") in SECTORS else 0)
        notes = c[3].text_input("Notes", placeholder="optional")
        submitted = st.form_submit_button("Save transaction", type="primary")

    if submitted:
        problems = []
        if not symbol:
            problems.append("Enter a symbol.")
        if side in ("BUY", "SELL") and price <= 0:
            problems.append("Enter the trade price.")
        if side == "SELL" and symbol:
            trial = pd.concat([tx, pd.DataFrame([{"id": 10**9, "trade_date": str(d), "symbol": symbol,
                                                  "side": "SELL", "units": units, "price": price,
                                                  "fees": fees}])], ignore_index=True)
            if len(portfolio.compute_positions(trial).errors) > len(res.errors):
                problems.append(f"You don't hold {units:g} units of {symbol} on {d}.")
        if problems:
            for p in problems:
                st.error(p)
        else:
            db.add_transaction(str(d), symbol, side, units, price, fees, notes)
            if sector != "Unassigned" or symbol not in sectors:
                db.set_sector(symbol, sector)
            if known and symbol not in known:
                st.warning(f"Saved, but {symbol} was not in the latest price list - check the spelling.")
            st.success(f"Saved {side} {units:g} {symbol}.")
            st.rerun()

    st.subheader("All transactions")
    if tx.empty:
        st.info("No transactions yet.")
    else:
        st.dataframe(tx, hide_index=True,
                     column_config={"price": st.column_config.NumberColumn(format="%.2f"),
                                    "fees": st.column_config.NumberColumn(format="%.2f")})
        c = st.columns([2, 1, 3])
        del_id = c[0].selectbox("Delete transaction id", tx["id"].tolist())
        if c[1].button("Delete", type="secondary"):
            db.delete_transaction(int(del_id))
            st.rerun()
        c[2].download_button("⬇️ Export CSV", tx.drop(columns=["id"]).to_csv(index=False),
                             "transactions.csv", "text/csv")

    with st.expander("Import from CSV / load sample data"):
        st.caption("Columns: trade_date, symbol, side (BUY/SELL/BONUS), units, price, fees, "
                   "optional sector and notes.")
        up = st.file_uploader("CSV file", type="csv")
        if up is not None and st.button("Import file"):
            _import_csv(pd.read_csv(up))
        if SAMPLE_TX.exists() and st.button("Load sample transactions (made-up trades for the demo)"):
            _import_csv(pd.read_csv(SAMPLE_TX))

    with st.expander("Set sectors"):
        held = valued["symbol"].tolist() if not valued.empty else []
        for s in held:
            cur = sectors.get(s, "Unassigned")
            new = st.selectbox(s, SECTORS, index=SECTORS.index(cur) if cur in SECTORS else 0, key=f"sec_{s}")
            if new != cur:
                db.set_sector(s, new)
                st.rerun()


def _import_csv(df: pd.DataFrame):
    df.columns = [c.strip().lower() for c in df.columns]
    if "date" in df.columns and "trade_date" not in df.columns:
        df = df.rename(columns={"date": "trade_date"})
    need = {"trade_date", "symbol", "side", "units", "price"}
    if not need.issubset(df.columns):
        st.error(f"CSV needs columns: {', '.join(sorted(need))}")
        return
    n = 0
    for r in df.itertuples(index=False):
        try:
            db.add_transaction(str(r.trade_date), str(r.symbol), str(r.side), float(r.units),
                               float(r.price), float(getattr(r, "fees", 0) or 0),
                               str(getattr(r, "notes", "") or ""))
            if "sector" in df.columns and isinstance(r.sector, str) and r.sector.strip():
                db.set_sector(str(r.symbol), r.sector)
            n += 1
        except Exception as e:  # noqa: BLE001
            st.error(f"Row skipped ({r.symbol} {r.trade_date}): {e}")
    st.success(f"Imported {n} transactions.")
    st.rerun()


def page_holdings():
    st.header("Holdings & profit/loss")
    last_updated_banner()
    if valued.empty:
        st.info("No holdings yet.")
    else:
        show = valued[["symbol", "sector", "units", "avg_cost", "cost_basis", "ltp", "market_value",
                       "unrealized_pl", "unrealized_pct", "weight_pct", "first_buy"]]
        st.dataframe(show, hide_index=True, column_config={
            "avg_cost": st.column_config.NumberColumn("Avg cost", format="%.2f"),
            "cost_basis": st.column_config.NumberColumn("Cost (Rs.)", format="%.0f"),
            "ltp": st.column_config.NumberColumn("LTP", format="%.2f"),
            "market_value": st.column_config.NumberColumn("Value (Rs.)", format="%.0f"),
            "unrealized_pl": st.column_config.NumberColumn("Unrealized P/L", format="%.0f"),
            "unrealized_pct": st.column_config.NumberColumn("Unrealized %", format="%.2f%%"),
            "weight_pct": st.column_config.NumberColumn("Weight", format="%.1f%%"),
        })
        st.caption("Cost uses First-In-First-Out. Buy cost includes fees; bonus shares cost Rs. 0.")

    st.subheader("Realized profit/loss (closed sales)")
    if res.realized.empty:
        st.info("No sales yet.")
    else:
        st.dataframe(res.realized, hide_index=True, column_config={
            "proceeds": st.column_config.NumberColumn(format="%.0f"),
            "cost_basis": st.column_config.NumberColumn(format="%.0f"),
            "realized_pl": st.column_config.NumberColumn("Realized P/L", format="%.0f"),
            "realized_pct": st.column_config.NumberColumn("Realized %", format="%.2f%%"),
        })
        st.metric("Total realized", npr(summary["realized_pl"], sign=True))
        st.caption("Before capital gains tax. Check the current CGT rates for your holding period.")


def page_history():
    st.header("Price history")
    held = valued["symbol"].tolist() if not valued.empty else []
    all_syms = sorted(set(held) | (set(prices["symbol"]) if not prices.empty else set()))
    if not all_syms:
        st.info("Refresh prices or add a holding first.")
        return
    c = st.columns([2, 1, 1])
    sym = c[0].selectbox("Symbol", all_syms, index=all_syms.index(held[0]) if held else 0)
    days = c[1].selectbox("Period", [90, 180, 365, 730], index=2, format_func=lambda d: f"{d} days")
    if c[2].button("⬇️ Download history"):
        try:
            with st.spinner(f"Downloading {sym} history from MeroLagani..."):
                h = market.fetch_history(sym, days)
            if h.empty:
                st.warning("Source returned no history for this symbol.")
            else:
                db.save_history(sym, h, "MeroLagani")
        except market.MarketDataError as e:
            st.error(f"{e}. Showing saved history, if any.")

    hist = db.history(sym)
    if hist.empty:
        st.info("No saved history yet - click **Download history**.")
    else:
        cutoff = pd.Timestamp.today().normalize() - pd.Timedelta(days=days)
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
                                     close=h["close"], name=sym), row=1, col=1)
        fig.add_trace(go.Scatter(x=h["date"], y=h["MA20"], name="20-day avg", line=dict(width=1.5)), row=1, col=1)
        fig.add_trace(go.Scatter(x=h["date"], y=h["MA50"], name="50-day avg", line=dict(width=1.5)), row=1, col=1)
        fig.add_trace(go.Bar(x=h["date"], y=h["volume"], name="Volume", marker_color="#90a4ae"), row=2, col=1)
        mine = tx[(tx["symbol"] == sym) & (tx["side"].isin(["BUY", "SELL"]))]
        for side, color, symb in (("BUY", "#2e7d32", "triangle-up"), ("SELL", "#c62828", "triangle-down")):
            m = mine[mine["side"] == side]
            if not m.empty:
                fig.add_trace(go.Scatter(x=pd.to_datetime(m["trade_date"]), y=m["price"], mode="markers",
                                         name=f"My {side.lower()}s",
                                         marker=dict(color=color, size=12, symbol=symb)), row=1, col=1)
        fig.update_layout(height=600, xaxis_rangeslider_visible=False, title=f"{sym} daily prices (Rs.)")
        show_chart(fig)

        s = risk.stock_stats(h["close"])
        c = st.columns(5)
        c[0].metric("Period return", pct(s.get("return_pct")))
        c[1].metric("Annual volatility", pct(s.get("annual_volatility_pct"), sign=False))
        c[2].metric("Max drawdown", pct(s.get("max_drawdown_pct")))
        c[3].metric("Period high", npr(s.get("high"), 2))
        c[4].metric("Period low", npr(s.get("low"), 2))

    st.divider()
    st.subheader("Whole-portfolio risk from history")
    st.caption("Downloads history for every holding, then measures volatility and worst fall "
               "using today's weights. Used by the risk check and AI insights.")
    if st.button("Download history for all holdings") and held:
        prog = st.progress(0.0)
        for i, s in enumerate(held):
            try:
                h = market.fetch_history(s, 365)
                if not h.empty:
                    db.save_history(s, h, "MeroLagani")
            except market.MarketDataError as e:
                st.warning(str(e))
            prog.progress((i + 1) / len(held))
    closes = {s: db.history(s).set_index("date")["close"] for s in held if not db.history(s).empty}
    stats = risk.portfolio_history_stats(valued, closes)
    if stats:
        st.session_state["hist_stats"] = stats
        c = st.columns(3)
        c[0].metric("Annual volatility", pct(stats["annual_volatility_pct"], sign=False))
        c[1].metric("Max drawdown", pct(stats["max_drawdown_pct"]))
        c[2].metric(f"Return over {stats['history_days']} days", pct(stats["period_return_pct"]))
        st.caption("Based on: " + ", ".join(stats["symbols_with_history"]))
    else:
        st.info("Not enough saved history yet.")


def page_ai():
    st.header("AI insights (Claude)")
    last_updated_banner()
    if valued.empty:
        st.info("Add holdings first.")
        return
    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    c = st.columns(3)
    c[0].metric("Rule-based risk level", assessment["level"])
    c[1].metric("Risk score", f"{assessment['score']}/100" if assessment["score"] is not None else "—")
    c[2].metric("Effective no. of holdings", assessment["metrics"].get("effective_holdings", "—"))

    st.subheader("About you (makes the insights personal)")
    c = st.columns(4)
    goal = c[0].selectbox("Main goal", ["Long-term growth", "Regular dividend income",
                                        "Short-term trading", "Saving for a specific purchase"])
    horizon = c[1].selectbox("Time horizon", ["Under 1 year", "1-3 years", "3-5 years", "5+ years"], index=2)
    tolerance = c[2].selectbox("Risk tolerance", ["Low", "Medium", "High"], index=1)
    language = c[3].selectbox("Language", ["English", "Nepali"])
    extra = st.text_area("Anything else Claude should know? (optional)",
                         placeholder="e.g. I want less exposure to banks; I need cash in 2 years")

    payload = ai.build_payload(summary, valued, res.realized, assessment, data_info(db),
                               {"goal": goal, "time_horizon": horizon, "risk_tolerance": tolerance,
                                "notes": extra})
    if st.button("✨ Generate insights", type="primary"):
        try:
            with st.spinner("Asking Claude..."):
                st.session_state["ai_text"] = ai.generate_insights(payload, key_input or None, model, language)
        except ai.AIUnavailable as e:
            st.error(str(e))
    if st.session_state.get("ai_text"):
        st.markdown(st.session_state["ai_text"])
    with st.expander("Exactly what is sent to Claude (computed numbers only)"):
        st.json(payload)


PAGES = {"Dashboard": page_dashboard, "Transactions": page_transactions,
         "Holdings & P/L": page_holdings, "Price History": page_history, "AI Insights": page_ai}
PAGES[page]()
