"""NEPSE Portfolio Insights - Streamlit dashboard.

Run:  streamlit run app.py

All visible text goes through T() (English / Nepali, see nepse/i18n.py) and all numbers through
npr()/pct()/fmt_units(), which keep Nepali digit grouping and switch to Devanagari digits in Nepali.
"""
from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from nepse import ai, fees, history, i18n, insights, market, meroshare, portfolio, risk, tax
from nepse.db import PortfolioDB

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

st.set_page_config(page_title="NEPSE Portfolio Insights", page_icon=":material/candlestick_chart:",
                   layout="wide")
st.logo(str(APP_DIR / "assets" / "logo.svg"), size="large", icon_image=str(APP_DIR / "assets" / "icon.svg"))


# ============================================================ data access
@st.cache_resource
def get_db() -> PortfolioDB:
    return PortfolioDB(os.environ.get("NEPSE_DB_PATH", APP_DIR / "data" / "portfolio.db"))


db = get_db()

# ---- language: chosen in the sidebar, remembered in the database
if "lang" not in st.session_state:
    st.session_state["lang"] = db.get_setting("lang", "en")
ui = i18n.UI(st.session_state["lang"])
T, npr, pct, fmt_units = ui.T, ui.npr, ui.pct, ui.units

SIDE_LABEL = {"BUY": T("Buy"), "SELL": T("Sell"), "BONUS": T("Bonus shares"), "DIVIDEND": T("Dividend")}
SEVERITY_BADGE = {"high": ":red-badge[:material/error: " + T("High") + "]",
                  "medium": ":orange-badge[:material/warning: " + T("Medium") + "]",
                  "info": ":blue-badge[:material/info: " + T("Note") + "]"}
LEVEL_TEXT = {"Low": T("Low"), "Moderate": T("Moderate"), "High": T("High"), "Unknown": T("Unknown")}


def _save_lang() -> None:
    db.set_setting("lang", st.session_state["lang"])


# ============================================================ helpers
def to_npt(iso: str | None) -> str:
    if not iso:
        return T("unknown")
    return ui.digits(pd.Timestamp(iso).tz_convert(NPT).strftime("%Y-%m-%d %H:%M")) + " NPT"


def pl_style(v) -> str:
    if v is None or pd.isna(v) or v == 0:
        return ""
    return f"color: {GAIN if v > 0 else LOSS}; font-weight: 600"


def styled_table(df: pd.DataFrame, money: dict | None = None, signed: dict | None = None,
                 pcts: list | None = None, units: list | None = None, colored: list | None = None,
                 dates: list | None = None, labels: dict | None = None):
    """Pandas Styler for display text. Streamlit's number formats have no lakh grouping
    (12,34,567) or Nepali digits, so the text comes from npr(); sorting uses the real numbers."""
    fmt = {}
    for c, d in (money or {}).items():
        fmt[c] = lambda x, d=d: npr(x, d)
    for c, d in (signed or {}).items():
        fmt[c] = lambda x, d=d: npr(x, d, sign=True)
    for c in pcts or []:
        fmt[c] = pct
    for c in units or []:
        fmt[c] = fmt_units
    for c in dates or []:
        fmt[c] = ui.date
    for c, mapping in (labels or {}).items():
        fmt[c] = lambda x, m=mapping: m.get(x, x)
    sty = df.style.format(fmt)
    if colored:
        sty = sty.map(pl_style, subset=colored)
    return sty


def show_chart(fig, alt: str) -> None:
    st.plotly_chart(fig, width="stretch", alt=alt, config={"displayModeBar": False})


def rs_axis(fig, values, **where) -> None:
    """Y axis ticks written with npr() (lakh grouping, Nepali digits) instead of Plotly's 200k."""
    vals = [float(v) for v in values if v is not None and not pd.isna(v)]
    if not vals:
        return
    lo, hi = min(vals), max(vals)
    if hi == lo:
        hi = lo + 1
    raw = (hi - lo) / 4
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    ticks = [start + i * step for i in range(int((hi - start) / step) + 2)]
    fig.update_yaxes(tickvals=ticks, ticktext=[npr(t) for t in ticks], **where)


def hbar_layout(fig, n_rows: int):
    fig.update_layout(height=max(170, 48 + 38 * n_rows), margin=dict(l=0, r=8, t=4, b=4),
                      showlegend=False, barcornerradius=4, bargap=0.35)
    fig.update_yaxes(title=None, fixedrange=True, ticksuffix="  ", showgrid=False)
    fig.update_xaxes(title=None, fixedrange=True, showticklabels=False, showgrid=False)
    return fig


def allocation_chart(df: pd.DataFrame, label: str, names: dict | None = None):
    """Horizontal bars of portfolio weight (%), biggest on top, value in the tooltip."""
    d = df.sort_values("weight_pct")
    fig = go.Figure(go.Bar(
        x=d["weight_pct"], y=[(names or {}).get(v, v) for v in d[label]], orientation="h",
        text=[pct(w, sign=False) for w in d["weight_pct"]], textposition="outside", cliponaxis=False,
        customdata=[npr(v) for v in d["market_value"]],
        hovertemplate="<b>%{y}</b><br>%{customdata}<br>%{text}<extra></extra>"))
    fig.update_xaxes(range=[0, float(d["weight_pct"].max()) * 1.25])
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


def refresh_prices(quiet: bool = False) -> bool:
    try:
        with st.spinner(T("Downloading latest NEPSE prices...")):
            r = market.fetch_latest_prices()
        n = db.save_snapshot(r.prices, r.source, r.market_as_of, r.fetched_at)
        if not quiet:
            st.toast(T("Saved {n} prices from {src} (market date {d}).").format(
                n=ui.num(n, "d"), src=r.source, d=ui.date(r.market_as_of) if r.market_as_of else T("not shown")),
                icon=":material/check_circle:")
        return True
    except market.MarketDataError as e:
        st.session_state["price_error"] = str(e)
        return False


def download_history(symbols: list[str], days: int = 365) -> None:
    """Download and save daily prices for several symbols, with a progress bar."""
    if not symbols:
        return
    prog = st.progress(0.0, text=T("Starting..."))
    for i, s in enumerate(symbols):
        try:
            h = market.fetch_history(s, days)
            if not h.empty:
                db.save_history(s, h, "MeroLagani")
        except market.MarketDataError as e:
            st.warning(str(e), icon=":material/warning:")
        prog.progress((i + 1) / len(symbols), text=T("{s} ({i} of {n})").format(
            s=s, i=ui.num(i + 1, "d"), n=ui.num(len(symbols), "d")))


def load_state():
    tx = db.transactions()
    res = portfolio.compute_positions(tx)
    prices = db.latest_prices()
    sectors = db.sectors()
    valued = portfolio.value_holdings(res.holdings, prices, sectors, res.dividends)
    summary = portfolio.summarize(valued, res.realized, res.dividends)
    return tx, res, prices, valued, summary


def data_info() -> dict:
    info = db.last_fetch_info()
    if not info:
        return {"status": "no prices downloaded yet"}
    fetched = pd.Timestamp(info["fetched_at"])
    age = datetime.now(timezone.utc) - fetched.to_pydatetime()
    return {"source": info["source"], "market_date_reported_by_source": info["market_as_of"],
            "downloaded_at": to_npt(info["fetched_at"]),
            "is_stale": age > STALE_AFTER, "age_hours": round(age.total_seconds() / 3600, 1)}


def market_date_text(d: dict) -> str:
    md = d.get("market_date_reported_by_source")
    return ui.date(md) if md else T("not shown")


@st.cache_data(show_spinner=False)
def cached_value_history(tx: pd.DataFrame, closes: dict) -> history.ValueHistory:
    return history.value_history(tx, closes)


# ============================================================ sidebar
for msg, icon in st.session_state.pop("flash", []):
    st.toast(msg, icon=icon)

info = db.last_fetch_info()
if "auto_refreshed" not in st.session_state:
    st.session_state["auto_refreshed"] = True
    if info is None or (datetime.now(timezone.utc) - pd.Timestamp(info["fetched_at"]).to_pydatetime()
                        > AUTO_REFRESH_AFTER):
        refresh_prices(quiet=True)

with st.sidebar:
    st.segmented_control("Language / भाषा", list(i18n.LANGS), format_func=i18n.LANGS.get, required=True,
                         key="lang", on_change=_save_lang, width="stretch")
    st.subheader(T("Market data"), icon=":material/monitoring:", anchor=False)
    if st.button(T("Refresh prices"), icon=":material/refresh:", width="stretch"):
        st.session_state.pop("price_error", None)
        refresh_prices()
    di = data_info()
    if "source" in di:
        if di["is_stale"]:
            st.badge(T("Stale - over 4 days old"), icon=":material/schedule:", color="orange")
        else:
            st.badge(T("Up to date"), icon=":material/check_circle:", color="green")
        st.caption(T("**Source:** {src}  \n**Market date (per source):** {md}  \n**Downloaded:** {dl}").format(
            src=di["source"], md=market_date_text(di), dl=di["downloaded_at"]))
    else:
        st.badge(T("No prices yet"), icon=":material/cloud_off:", color="orange")
        st.caption(T("Click **Refresh prices** to download today's prices."))
    if st.session_state.get("price_error"):
        st.error(st.session_state["price_error"][:400], title=T("Refresh failed - showing last saved prices"),
                 icon=":material/error:")
    with st.expander(T("Claude API"), icon=":material/key:"):
        key_input = st.text_input(T("API key"), type="password", placeholder=T("uses ANTHROPIC_API_KEY if blank"))
        if os.environ.get("ANTHROPIC_API_KEY"):
            st.caption(":material/check: " + T("ANTHROPIC_API_KEY found in environment."))
        model = st.text_input(T("Model"), value=ai.DEFAULT_MODEL)
    st.caption(T("Educational analysis, not investment advice."))

tx, res, prices, valued, summary = load_state()
SYMBOL_OPTIONS = sorted(set(prices["symbol"] if not prices.empty else [])
                        | set(tx["symbol"] if not tx.empty else []))
LTP = prices.set_index("symbol")["ltp"].to_dict() if not prices.empty else {}
SECTOR_NAMES = {s: T(s) for s in SECTORS}


# ============================================================ shared page pieces
def page_header(title: str, icon: str, subtitle: str, show_prices: bool = True) -> None:
    with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        st.title(title, icon=icon, anchor=False, width="content")
        with st.popover(T("What do these words mean?"), icon=":material/help:", type="tertiary"):
            for term, meaning in ui.glossary.items():
                st.markdown(f"**{term}** - {meaning}")
    st.caption(subtitle)
    if res.errors:
        st.error("\n".join(f"- {e}" for e in res.errors), title=T("Check your transactions"),
                 icon=":material/error:")
    if show_prices:
        price_status()


def price_status() -> None:
    """Compact source / market date / download time line, plus any missing-price warning."""
    d = data_info()
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        if "source" in d:
            if d["is_stale"]:
                st.badge(T("Stale prices"), icon=":material/schedule:", color="orange")
            else:
                st.badge(T("Prices up to date"), icon=":material/check_circle:", color="green")
            line = T("{src} · market date **{md}** · downloaded {dl}").format(
                src=d["source"], md=market_date_text(d), dl=d["downloaded_at"])
            if d["is_stale"]:
                line += " · " + T("refresh before relying on these")
            st.caption(line)
        else:
            st.badge(T("No prices yet"), icon=":material/cloud_off:", color="orange")
            st.caption(T("Values show cost only. Use **Refresh prices** in the sidebar."))
    if summary["unpriced_symbols"]:
        st.warning(T("No price found for: {syms}. These are excluded from market value and P/L totals (we never guess a price). Check the symbol spelling.").format(
            syms=", ".join(summary["unpriced_symbols"])), icon=":material/warning:")


def empty_state(title: str, body: str) -> None:
    with st.container(border=True, horizontal_alignment="center"):
        st.markdown(f"**{title}**", text_alignment="center")
        st.caption(body, text_alignment="center")
        st.page_link(PAGE_TX, label=T("Go to Transactions"), icon=":material/arrow_forward:")


def welcome() -> None:
    """First-run guide shown on the Dashboard while no transactions exist."""
    has_prices = not prices.empty
    with st.container(border=True):
        st.subheader(T("Welcome - let's set up your portfolio"), icon=":material/waving_hand:", anchor=False)
        st.caption(T("Three steps and you'll see your whole portfolio in one place: value, profit, dividends and a risk check."))
        with st.grid(3, min_column_width=230, gap="medium"):
            with st.container(border=True, height="stretch"):
                st.badge(T("Done") if has_prices else T("Step 1"), color="green" if has_prices else "blue",
                         icon=":material/check:" if has_prices else ":material/looks_one:")
                st.markdown("**" + T("Download today's prices") + "**")
                if has_prices:
                    st.caption(T("{n} prices saved from {src}.").format(n=ui.num(len(prices), "d"),
                                                                     src=data_info().get("source", "")))
                else:
                    st.caption(T("Free prices from ShareSansar (MeroLagani as backup)."))
                    if st.button(T("Refresh prices"), icon=":material/refresh:", type="primary", key="w_refresh"):
                        st.session_state.pop("price_error", None)
                        refresh_prices()
                        st.rerun()
            with st.container(border=True, height="stretch"):
                st.badge(T("Step 2"), icon=":material/looks_two:")
                st.markdown("**" + T("Add your trades") + "**")
                st.caption(T("Import your MeroShare history, type trades in, or try the made-up sample data."))
                st.page_link(PAGE_TX, label=T("Open Transactions"), icon=":material/arrow_forward:")
            with st.container(border=True, height="stretch"):
                st.badge(T("Step 3"), icon=":material/looks_3:")
                st.markdown("**" + T("Read your dashboard") + "**")
                st.caption(T("Come back here for value, profit/loss, dividends, tax estimate and the risk check."))


# ============================================================ dashboard
def _value_over_time() -> None:
    traded = sorted(set(tx.loc[tx["side"] != "DIVIDEND", "symbol"])) if not tx.empty else []
    saved = {s: db.history(s) for s in traded}
    closes = {s: h.set_index("date")["close"] for s, h in saved.items() if not h.empty}
    vh = cached_value_history(tx, closes)
    with st.container(border=True):
        st.subheader(T("Portfolio value over time"), icon=":material/show_chart:", anchor=False)
        if vh.daily.empty:
            st.caption(T("No saved daily prices yet for your stocks. Download them to see how your portfolio has changed over time."))
            if st.button(T("Download price history"), icon=":material/cloud_download:", key="vh_dl_all"):
                download_history(traded)
                st.rerun()
            return

        with st.grid(3, min_column_width=180, gap="small"):
            for label, days in ((T("Last week"), 7), (T("Last month"), 30), (T("Last 3 months"), 91)):
                ch = history.period_change(vh.daily, days)
                if ch is None:
                    st.metric(label, "—", border=True, help=T("Not enough saved history for this period yet."))
                    continue
                delta = pct(ch["profit_change_pct_of_cost"]) if ch["profit_change_pct_of_cost"] is not None else None
                st.metric(label, npr(ch["profit_change"], sign=True), delta, border=True,
                          help=T("Change in your total profit/loss since {d}. New money you put in doesn't count as profit; market value changed by {v} over the same time.").format(
                              d=ui.date(ch["then_date"]), v=npr(ch["value_change"], sign=True)))

        span = st.segmented_control(T("Show"), ["1M", "3M", "6M", "1Y", "ALL"], default="6M", required=True,
                                    key="vh_span", format_func={"1M": T("1 month"), "3M": T("3 months"),
                                                                "6M": T("6 months"), "1Y": T("1 year"),
                                                                "ALL": T("All")}.get)
        d = vh.daily.assign(date=pd.to_datetime(vh.daily["date"]))
        if span != "ALL":
            back = {"1M": 30, "3M": 91, "6M": 182, "1Y": 365}[span]
            d = d[d["date"] >= d["date"].max() - timedelta(days=back)]
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=d["date"], y=d["cost"], name=T("Invested (cost)"), mode="lines",
                                 line=dict(width=2, dash="dot", color="#94A3B8"),
                                 customdata=[npr(v) for v in d["cost"]],
                                 hovertemplate="%{customdata}<extra>" + T("Invested (cost)") + "</extra>"))
        fig.add_trace(go.Scatter(x=d["date"], y=d["market_value"], name=T("Market value"), mode="lines",
                                 line=dict(width=2.5),
                                 customdata=[npr(v) for v in d["market_value"]],
                                 hovertemplate="%{customdata}<extra>" + T("Market value") + "</extra>"))
        fig.update_layout(height=320, margin=dict(l=0, r=8, t=8, b=0), hovermode="x unified",
                          legend=dict(orientation="h", y=1.08, x=0))
        rs_axis(fig, list(d["cost"]) + list(d["market_value"]))
        show_chart(fig, alt=T("Market value of your holdings and what they cost, day by day"))
        notes = []
        if vh.skipped_days:
            notes.append(T("{n} day(s) left out because a stock you held had no saved price for them.").format(
                n=ui.num(vh.skipped_days, "d")))
        if vh.missing_symbols:
            notes.append(T("No saved history yet for: {syms}.").format(syms=", ".join(vh.missing_symbols)))
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.caption(" ".join(notes + [T("Built only from saved daily closing prices - never estimated.")]))
            if vh.missing_symbols and st.button(T("Download missing history"), icon=":material/cloud_download:",
                                                key="vh_dl_missing"):
                download_history(vh.missing_symbols)
                st.rerun()


def page_dashboard():
    page_header(T("Dashboard"), ":material/dashboard:", T("Your whole portfolio at a glance."))
    if tx.empty:
        welcome()
        return
    if valued.empty:
        empty_state(T("You don't hold any shares right now"),
                    T("Your realized profit and dividends are on Holdings & P/L. Add a trade to start again."))
        return

    s = summary
    with st.container(border=True):
        c = st.columns([1.3, 1, 1], vertical_alignment="center", gap="medium")
        with c[0]:
            st.caption(T("Portfolio value"))
            st.title(npr(s["market_value"]), anchor=False)
            dc = s["day_change"]
            st.badge(T("{x} since previous close").format(x=npr(dc, sign=True)),
                     icon=":material/arrow_upward:" if dc > 0 else ":material/arrow_downward:" if dc < 0
                     else ":material/remove:",
                     color="green" if dc > 0 else "red" if dc < 0 else "gray")
        c[1].metric(T("Total profit / loss"), npr(s["total_pl"], sign=True),
                    help=T("Unrealized + realized + dividends received, before capital gains tax."))
        c[2].metric(T("Invested in current holdings"), npr(s["invested_cost"]),
                    help=T("What the shares you hold now cost, including fees (FIFO)."))
        for icon, text in insights.headline(s, valued, ui=ui):
            st.markdown(f"{icon} {text}")

    with st.grid(4, min_column_width=190, gap="small"):
        st.metric(T("Unrealized P/L"), npr(s["unrealized_pl"], sign=True), pct(s["unrealized_pct"]),
                  border=True, height="stretch", help=ui.gloss("Unrealized P/L"))
        st.metric(T("Realized P/L"), npr(s["realized_pl"], sign=True), border=True, height="stretch",
                  help=ui.gloss("Realized P/L"))
        st.metric(T("Dividends received"), npr(s["dividends_received"]), border=True, height="stretch",
                  help=ui.gloss("Dividends"))
        st.metric(T("Est. capital gains tax"), npr(s["estimated_cgt"]), border=True, height="stretch",
                  help=T("On the sales above.") + " " + T(tax.CGT_NOTE))

    _value_over_time()

    priced = valued[valued["market_value"].notna()]
    if priced.empty:
        st.info(T("Charts appear once prices are downloaded."), icon=":material/info:")
    else:
        left, right = st.columns(2)
        with left, st.container(border=True, height="stretch"):
            st.subheader(T("Allocation by stock"), anchor=False)
            show_chart(allocation_chart(priced, "symbol"), alt=T("Share of portfolio value by stock"))
        with right, st.container(border=True, height="stretch"):
            st.subheader(T("Allocation by sector"), anchor=False)
            sec = priced.groupby("sector", as_index=False)[["market_value", "weight_pct"]].sum()
            show_chart(allocation_chart(sec, "sector", SECTOR_NAMES), alt=T("Share of portfolio value by sector"))
        with st.container(border=True):
            st.subheader(T("Unrealized profit / loss by holding"), anchor=False)
            show_chart(pl_chart(priced), alt=T("Unrealized profit or loss in rupees for each holding"))

    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.subheader(T("Risk check"), icon=":material/shield:", width="content", anchor=False)
            score = (" · " + ui.num(assessment["score"], "d") + "/" + ui.num(100, "d")
                     if assessment["score"] is not None else "")
            st.badge(LEVEL_TEXT.get(assessment["level"], assessment["level"]) + score,
                     color=LEVEL_BADGE.get(assessment["level"], "gray"))
        if assessment["flag_details"]:
            for f in assessment["flag_details"]:
                st.markdown(f"{SEVERITY_BADGE[f['severity']]} {f['text']}")
            if ui.ne:
                st.caption(T("Risk rule messages are shown in English."))
        else:
            st.success(T("No rule-based risk flags."), icon=":material/check_circle:")
        st.caption(T("Fixed rules: {rules}. Load history on **Price history** to add volatility and drawdown checks.").format(
            rules=", ".join(f"{k.replace('_', ' ')} = {ui.digits(str(v))}" for k, v in risk.THRESHOLDS.items())))


# ============================================================ transactions
def _tk(name: str) -> str:
    """Key for an Add-trade field. The version bumps after each save (or 'Record a buy'), so the
    next form starts from fresh defaults without writing into existing widgets."""
    return f"t_{name}_{st.session_state.get('t_ver', 0)}"


def _save_trade() -> None:
    """Button callback: re-check with fresh data, save, then start a fresh form."""
    s = st.session_state
    side, sym = s[_tk("side")], (s.get(_tk("symbol")) or "").strip().upper()
    units = float(s.get(_tk("units")) or 0)
    price = 0.0 if side == "BONUS" else float(s.get(_tk("price")) or 0)
    typed = 0.0 if side == "BONUS" else float(s.get(_tk("fees")) or 0)
    p = insights.trade_preview(db.transactions(), side, sym, s[_tk("date")], units, price, typed,
                               bool(s.get(_tk("auto"), True)), ui=ui)
    if not p.ok:
        s["trade_problems"] = p.problems
        return
    db.add_transaction(str(s[_tk("date")]), sym, side, units, price, p.fees, s.get(_tk("notes")) or "")
    sector = s.get(_tk(f"sector_{sym}"))
    known_sector = db.sectors().get(sym)
    if sector and (sector != "Unassigned" or known_sector is None):
        db.set_sector(sym, sector)
    if LTP and sym not in LTP:
        flash(T("{sym} is not in the latest price list - check the spelling.").format(sym=sym), ":material/warning:")
    msg = T("Saved: {what} {units} {sym}.").format(what=SIDE_LABEL[side], units=ui.num(units, "g"), sym=sym)
    if p.fees:
        msg += " " + T("Fees {x}.").format(x=npr(p.fees, 2))
    flash(msg)
    s["t_ver"] = s.get("t_ver", 0) + 1


def _trade_tab() -> None:
    prefill = st.session_state.pop("t_prefill", None)
    options = SYMBOL_OPTIONS + ([prefill] if prefill and prefill not in SYMBOL_OPTIONS else [])
    side = st.segmented_control(T("What happened?"), ["BUY", "SELL", "BONUS"], default="BUY", required=True,
                                key=_tk("side"), format_func=SIDE_LABEL.get)
    c = st.columns(3)
    trade_date = c[0].date_input(T("Trade date"), value=date.today(), max_value=date.today(), key=_tk("date"))
    symbol = c[1].selectbox(T("Symbol"), options, index=options.index(prefill) if prefill else None,
                            key=_tk("symbol"), accept_new_options=True, placeholder=T("Search, e.g. NABIL"),
                            help=T("Pick from the downloaded price list, or type a new symbol."))
    units = c[2].number_input(T("Units"), min_value=1.0, step=1.0, value=10.0, key=_tk("units"))
    sym = (symbol or "").strip().upper()
    if sym:
        held = portfolio.held_units(tx, sym, on=trade_date)
        bits = [T("You hold **{n}** units on {d}").format(n=ui.num(held, "g"), d=ui.date(trade_date))]
        if sym in LTP:
            bits.append(T("latest price {p} (market date {d})").format(p=npr(LTP[sym], 2), d=market_date_text(data_info())))
        else:
            bits.append(T("not in the latest price list - check the spelling"))
        st.caption(":material/info: " + " · ".join(bits))

    price, typed_fees, auto = 0.0, 0.0, True
    if side != "BONUS":
        c = st.columns(3, vertical_alignment="bottom")
        price = c[0].number_input(T("Price per unit (Rs.)"), min_value=0.0, step=1.0, value=None,
                                  placeholder=T("From your broker bill"), key=_tk("price")) or 0.0
        typed_fees = c[1].number_input(
            T("Total fees (Rs.)"), min_value=0.0, step=1.0, value=0.0, key=_tk("fees"),
            help=T("Broker commission + SEBON fee + DP charge. Leave at 0 to have them worked out. Don't include capital gains tax - the app estimates it separately."))
        auto = c[2].toggle(T("Work out fees when 0"), value=True, key=_tk("auto"), help=T(fees.RATES_NOTE))
    sectors = db.sectors()
    c = st.columns(2)
    cur = sectors.get(sym, "Unassigned")
    c[0].selectbox(T("Sector"), SECTORS, index=SECTORS.index(cur) if cur in SECTORS else 0,
                   key=_tk(f"sector_{sym}"), disabled=not sym, format_func=SECTOR_NAMES.get)
    c[1].text_input(T("Notes"), placeholder=T("optional"), key=_tk("notes"))

    p = insights.trade_preview(tx, side, sym, trade_date, units, price, typed_fees, auto, ui=ui)
    with st.container(border=True):
        st.markdown("**" + T("Preview") + "**")
        if side == "BONUS":
            st.caption(T("{n} bonus shares are added at Rs. 0 cost, which lowers your average cost.").format(
                n=ui.num(units, "g")))
        elif p.amount is not None:
            if p.fee_breakdown:
                fb = p.fee_breakdown
                fee_help = T("Commission {c} ({r}) + SEBON {s} + DP {d}.").format(
                    c=npr(fb.commission, 2), r=pct(fb.commission_rate * 100, sign=False),
                    s=npr(fb.sebon_fee, 2), d=npr(fb.dp_charge, 2)) + " " + T(fees.RATES_NOTE)
            else:
                fee_help = T("As you entered it.")
            with st.container(horizontal=True, gap="large"):
                st.metric(T("Trade amount"), npr(p.amount, 2), width="content")
                st.metric(T("Fees"), npr(p.fees, 2), width="content", help=fee_help)
                st.metric(T("You pay") if side == "BUY" else T("You receive"), npr(p.cash, 2), width="content")
                if p.sale_pl is not None:
                    st.metric(T("Profit on this sale"), npr(p.sale_pl, sign=True), width="content",
                              help=T("FIFO: your earliest shares are treated as sold first."))
                    st.metric(T("Est. CGT"), npr(p.sale_cgt, 2), width="content", help=T(tax.CGT_NOTE))
        for prob in p.problems:
            st.caption(f":material/error: {prob}")
        for prob in st.session_state.pop("trade_problems", []):
            st.error(prob, icon=":material/error:")
        st.button(T("Save transaction"), type="primary", icon=":material/save:", disabled=not p.ok,
                  on_click=_save_trade, key="t_save")


def _dividend_tab() -> None:
    with st.form("add_dividend", clear_on_submit=True, border=False):
        c = st.columns(3)
        div_date = c[0].date_input(T("Date credited"), value=date.today(), max_value=date.today())
        div_symbol = c[1].selectbox(T("Symbol"), SYMBOL_OPTIONS, index=None, accept_new_options=True,
                                    placeholder=T("Search, e.g. NABIL"), key="div_symbol")
        div_amount = c[2].number_input(T("Amount (Rs.)"), min_value=0.0, step=1.0, value=None,
                                       placeholder=T("Credited to your bank"),
                                       help=T("Enter the amount credited after tax."))
        div_notes = st.text_input(T("Notes"), placeholder=T("optional"), key="div_notes")
        div_submitted = st.form_submit_button(T("Save dividend"), type="primary", icon=":material/save:")
    st.caption(T("Dividends don't change your units or cost. They are added to Total P/L."))
    if div_submitted:
        sym = (div_symbol or "").strip().upper()
        problems = [m for ok, m in ((sym, T("Choose a symbol.")),
                                    ((div_amount or 0) > 0, T("Enter the amount credited (more than Rs. 0).")))
                    if not ok]
        if problems:
            for p in problems:
                st.error(p, icon=":material/error:")
        else:
            # If no units were held on that date, compute_positions reports it on every page.
            db.add_dividend(str(div_date), sym, div_amount, div_notes)
            flash(T("Saved dividend {x} for {sym}.").format(x=npr(div_amount, 2), sym=sym))
            st.rerun()


@st.dialog(T("Delete this transaction?"), icon=":material/delete:")
def confirm_delete(row: dict) -> None:
    if row["side"] == "DIVIDEND":
        what = T("Dividend of {x}").format(x=npr(row["amount"], 2))
    else:
        what = SIDE_LABEL[row["side"]] + " · " + T("{n} units").format(n=fmt_units(row["units"]))
        if row["side"] != "BONUS":
            what += " " + T("at {p}").format(p=npr(row["price"], 2))
    st.markdown(f"**{row['symbol']}** · {ui.date(row['trade_date'])}  \n{what}")
    if row.get("notes"):
        st.caption(row["notes"])
    st.warning(T("This can't be undone. Holdings, profit/loss and tax estimates will be recalculated."),
               icon=":material/warning:")
    with st.container(horizontal=True, horizontal_alignment="right", gap="small"):
        if st.button(T("Cancel")):
            st.rerun()
        if st.button(T("Delete"), type="primary", icon=":material/delete:"):
            db.delete_transaction(int(row["id"]))
            flash(T("Deleted: {what} {sym}.").format(what=SIDE_LABEL[row["side"]], sym=row["symbol"]),
                  ":material/delete:")
            st.rerun()


def _transactions_table() -> None:
    with st.container(border=True):
        st.subheader(T("All transactions"), anchor=False)
        if tx.empty:
            st.caption(T("No transactions yet. Add one above, import from MeroShare, or load the sample data."))
            return
        dates = pd.to_datetime(tx["trade_date"])
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            query = st.text_input(T("Search symbol"), placeholder=T("e.g. NABIL"), key="f_query",
                                  icon=":material/search:", width=220)
            sides = st.pills(T("Type"), list(SIDE_LABEL), selection_mode="multi", key="f_sides",
                             format_func=SIDE_LABEL.get)
            first, last = dates.min().date(), dates.max().date()
            # Key includes the data's date span, so a newly saved trade outside the old range resets it.
            rng = st.date_input(T("Dates"), value=(first, last), key=f"f_dates_{first}_{last}", width=260)
        start, end = (rng[0], rng[1]) if isinstance(rng, tuple) and len(rng) == 2 else (None, None)
        shown = insights.filter_transactions(tx, query, sides, start, end)
        shown = shown.sort_values(["trade_date", "id"], ascending=False).reset_index(drop=True)
        st.caption(T("Showing {a} of {b} · select a row to delete it").format(
            a=ui.num(len(shown), "d"), b=ui.num(len(tx), "d")))
        event = st.dataframe(
            styled_table(shown, money={"price": 2, "fees": 2, "amount": 2}, units=["units"],
                         dates=["trade_date"], labels={"side": SIDE_LABEL}),
            hide_index=True, alt=T("Recorded transactions, newest first"), key="tx_table",
            on_select="rerun", selection_mode="single-row",
            column_config={
                "id": st.column_config.NumberColumn(T("ID"), width="small"),
                "trade_date": T("Date"), "symbol": T("Symbol"), "side": T("Type"), "units": T("Units"),
                "price": T("Price"), "fees": T("Fees"), "amount": T("Dividend"), "notes": T("Notes"),
            })
        picked = [i for i in (event.selection.rows if event else []) if i < len(shown)]
        if st.button(T("Delete selected"), icon=":material/delete:", disabled=not picked):
            confirm_delete(shown.iloc[picked[0]].to_dict())


def page_transactions():
    page_header(T("Transactions"), ":material/receipt_long:",
                T("Record trades, bonus shares and cash dividends. Everything is stored on this computer."),
                show_prices=False)
    t_trade, t_div, t_io, t_sec = st.tabs([":material/swap_horiz: " + T("Add trade"),
                                           ":material/payments: " + T("Record dividend"),
                                           ":material/upload_file: " + T("Import / export"),
                                           ":material/category: " + T("Sectors")])
    with t_trade:
        _trade_tab()
        with st.expander(T("Fee calculator"), icon=":material/calculate:"):
            c = st.columns(2)
            calc_units = c[0].number_input(T("Units"), min_value=1.0, step=1.0, value=100.0, key="calc_units")
            calc_price = c[1].number_input(T("Price per unit (Rs.)"), min_value=0.0, step=1.0, value=500.0,
                                           key="calc_price")
            amount = calc_units * calc_price
            if amount > 0:
                fb = fees.trade_fees(amount)
                st.table(pd.DataFrame({
                    T("Item"): [T("Trade amount"),
                                T("Broker commission ({r})").format(r=pct(fb.commission_rate * 100, sign=False)),
                                T("SEBON fee"), T("DP charge"), T("Total fees"), T("You pay when buying"),
                                T("You receive when selling (before CGT)")],
                    T("Rs."): [npr(amount, 2), npr(fb.commission, 2), npr(fb.sebon_fee, 2),
                               npr(fb.dp_charge, 2), npr(fb.total, 2), npr(amount + fb.total, 2),
                               npr(amount - fb.total, 2)],
                }).set_index(T("Item")))
            st.caption(T(fees.RATES_NOTE))
    with t_div:
        _dividend_tab()
    with t_io:
        st.subheader(T("From MeroShare"), icon=":material/account_balance:", anchor=False)
        st.caption(T("In MeroShare open **My Transaction History**, pick the full date range and export it as CSV. MeroShare has no prices, so you fill in what you paid or received before saving. Its dates are settlement dates (usually 2 trading days after the trade) - edit them if you know the trade date."))
        ms_file = st.file_uploader(T("MeroShare transaction history (CSV)"), type="csv", key="ms_file")
        if ms_file is not None:
            _meroshare_review(ms_file)

        st.subheader(T("From a CSV file"), icon=":material/table_view:", anchor=False)
        st.caption(T("Columns: trade_date, symbol, side (BUY/SELL/BONUS/DIVIDEND), units, price, fees, optional amount, sector and notes. DIVIDEND rows use units 0, price 0 and amount = cash credited after tax."))
        for err in st.session_state.pop("import_errors", []):
            st.error(err, icon=":material/error:")
        up = st.file_uploader(T("CSV file"), type="csv")
        with st.container(horizontal=True, gap="small"):
            if st.button(T("Import file"), icon=":material/upload:", disabled=up is None):
                _import_csv(pd.read_csv(up))
            if SAMPLE_TX.exists() and st.button(T("Load sample transactions"), icon=":material/science:",
                                                help=T("Made-up trades for the demo, marked SAMPLE.")):
                _import_csv(pd.read_csv(SAMPLE_TX))
            if not tx.empty:
                st.download_button(T("Export CSV"), tx.drop(columns=["id"]).to_csv(index=False),
                                   "transactions.csv", "text/csv", icon=":material/download:")
    with t_sec:
        sectors = db.sectors()
        held = valued["symbol"].tolist() if not valued.empty else []
        if not held:
            st.caption(T("Sectors can be set once you hold some stocks."))
        else:
            st.caption(T("Sectors drive the sector allocation chart and the sector risk rule."))
        with st.grid(3, min_column_width=200, gap="small"):
            for s in held:
                cur = sectors.get(s, "Unassigned")
                new = st.selectbox(s, SECTORS, index=SECTORS.index(cur) if cur in SECTORS else 0,
                                   key=f"sec_{s}", format_func=SECTOR_NAMES.get)
                if new != cur:
                    db.set_sector(s, new)
                    flash(T("{s} sector set to {new}.").format(s=s, new=SECTOR_NAMES[new]))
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
        with st.expander(T("{n} rows not imported").format(n=ui.num(len(parsed.skipped), "d")), icon=":material/info:"):
            for s in parsed.skipped:
                st.caption(s)
    rows = parsed.rows.copy()
    if rows.empty:
        st.info(T("No buys, sells or bonus shares found in this file."), icon=":material/info:")
        return
    dup = meroshare.mark_duplicates(rows, tx)
    rows.insert(0, "include", ~dup)
    rows["trade_date"] = pd.to_datetime(rows["trade_date"])
    if dup.any():
        st.warning(T("{n} rows match transactions you already saved, so they are unticked.").format(
            n=ui.num(int(dup.sum()), "d")), icon=":material/warning:")
    edited = st.data_editor(
        rows, key=f"ms_editor_{ms_file.file_id}", hide_index=True, num_rows="fixed",
        disabled=["symbol", "side", "kind", "units"],
        alt=T("MeroShare rows to review before importing"),
        column_config={
            "include": st.column_config.CheckboxColumn(T("Import")),
            "trade_date": st.column_config.DateColumn(T("Date"), required=True),
            "symbol": T("Symbol"), "side": T("Type"),
            "kind": st.column_config.TextColumn(T("Source"), help=T("secondary = bought/sold on NEPSE")),
            "units": st.column_config.NumberColumn(T("Units"), format="%g"),
            "price": st.column_config.NumberColumn(
                T("Price (Rs.)"), min_value=0.0, format="%.2f",
                help=T("What you paid or received per unit. Required for BUY and SELL; ignored for BONUS. For IPO/rights shares use your allotment price.")),
            "fees": st.column_config.NumberColumn(T("Fees (Rs.)"), min_value=0.0, format="%.2f"),
            "notes": T("Notes"),
        })
    auto = st.checkbox(T("Work out fees for NEPSE buys/sells left at 0"), value=True, key="ms_auto",
                       help=T(fees.RATES_NOTE))
    todo = edited[edited["include"]]
    missing = meroshare.missing_prices(todo)
    if not todo.empty and not missing.empty:
        st.caption(":material/edit: " + T("Enter a price for {n} ticked BUY/SELL row(s) to save, e.g. {sym} on {d}.").format(
            n=ui.num(len(missing), "d"), sym=missing.iloc[0]["symbol"], d=ui.date(missing.iloc[0]["trade_date"])))
    if st.button(T("Save {n} ticked rows").format(n=ui.num(len(todo), "d")), type="primary",
                 icon=":material/save:", disabled=todo.empty or not missing.empty):
        final = meroshare.rows_to_save(todo, auto_fees=auto)
        for r in final.itertuples():
            db.add_transaction(r.trade_date, r.symbol, r.side, float(r.units), r.price, r.fees, r.notes)
        flash(T("Imported {n} MeroShare rows. Set sectors on the Sectors tab.").format(n=ui.num(len(final), "d")))
        st.rerun()


def _import_csv(df: pd.DataFrame):
    df.columns = [c.strip().lower() for c in df.columns]
    if "date" in df.columns and "trade_date" not in df.columns:
        df = df.rename(columns={"date": "trade_date"})
    need = {"trade_date", "symbol", "side", "units", "price"}
    if not need.issubset(df.columns):
        st.error(T("CSV needs columns: {cols}").format(cols=", ".join(sorted(need))), icon=":material/error:")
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
            skipped.append(T("Row skipped ({sym} {d}): {err}").format(sym=r.symbol, d=r.trade_date, err=e))
    st.session_state["import_errors"] = skipped
    msg = T("Imported {n} transactions.").format(n=ui.num(n, "d"))
    if skipped:
        msg += " " + T("Skipped {n}.").format(n=ui.num(len(skipped), "d"))
    flash(msg, ":material/warning:" if skipped else ":material/check_circle:")
    st.rerun()


# ============================================================ holdings
HOLD_COLUMNS = {
    "symbol": st.column_config.Column(T("Symbol"), pinned=True),
    "sector": T("Sector"), "units": T("Units"), "avg_cost": T("Avg cost"), "cost_basis": T("Cost"),
    "ltp": st.column_config.Column(T("LTP"), help=T("Latest downloaded price")),
    "market_value": T("Value"), "unrealized_pl": T("Unrealized P/L"), "unrealized_pct": T("Unrealized %"),
    "dividends": st.column_config.Column(T("Dividends"), help=T("Cash credited after tax")),
    "weight_pct": st.column_config.ProgressColumn(T("Weight"), format="%.1f%%", min_value=0, max_value=100),
    "first_buy": T("First buy"),
}


def _stock_detail(sym: str) -> None:
    d = insights.position_detail(sym, tx, res, valued)
    h = d["holding"] or {}
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.subheader(sym, icon=":material/query_stats:", anchor=False, width="content")
            if h.get("sector"):
                st.badge(SECTOR_NAMES.get(h["sector"], h["sector"]), color="gray")
            st.page_link(PAGE_HIST, label=T("Price history"), icon=":material/candlestick_chart:",
                         query_params={"symbol": sym})
            st.page_link(PAGE_WATCH, label=T("Watchlist"), icon=":material/visibility:")
        with st.grid(4, min_column_width=160, gap="small"):
            st.metric(T("Units"), fmt_units(h.get("units")), border=True)
            st.metric(T("Avg cost"), npr(h.get("avg_cost"), 2), border=True)
            st.metric(T("LTP"), npr(h.get("ltp"), 2), border=True)
            st.metric(T("Unrealized P/L"), npr(h.get("unrealized_pl"), sign=True), pct(h.get("unrealized_pct")),
                      border=True)
            st.metric(T("Realized P/L"), npr(d["realized_pl"], sign=True), border=True)
            st.metric(T("Dividends"), npr(d["dividends"]), border=True)
            st.metric(T("Est. CGT so far"), npr(d["est_cgt"]), border=True, help=T(tax.CGT_NOTE))
            st.metric(T("Weight"), pct(h.get("weight_pct"), sign=False), border=True)
        left, right = st.columns([1, 1.4])
        with left:
            st.markdown("**" + T("Open lots") + "** " + T("(sold first → last)"))
            lots = d["lots"]
            st.dataframe(
                styled_table(lots, money={"cost": 0, "cost_per_unit": 2}, units=["units", "held_days",
                                                                                   "long_term_in_days"],
                             dates=["date"]),
                hide_index=True, alt=T("Open FIFO lots for {sym}").format(sym=sym),
                column_config={"date": T("Bought"), "units": T("Units"), "cost": T("Cost"),
                               "cost_per_unit": T("Cost / unit"), "held_days": T("Days held"),
                               "long_term_in_days": st.column_config.Column(
                                   T("Days to long-term"),
                                   help=T("Days until the lot has been held more than {n} days (lower CGT rate). A dash means it already is.").format(
                                       n=ui.num(tax.LONG_TERM_AFTER_DAYS, "d")))})
        with right:
            st.markdown("**" + T("Transactions") + "**")
            st.dataframe(
                styled_table(d["transactions"].drop(columns=["symbol"]),
                             money={"price": 2, "fees": 2, "amount": 2}, units=["units"],
                             dates=["trade_date"], labels={"side": SIDE_LABEL}),
                hide_index=True, alt=T("Transactions for {sym}").format(sym=sym),
                column_config={"id": st.column_config.NumberColumn(T("ID"), width="small"),
                               "trade_date": T("Date"), "side": T("Type"), "units": T("Units"),
                               "price": T("Price"), "fees": T("Fees"), "amount": T("Dividend"),
                               "notes": T("Notes")})


def page_holdings():
    page_header(T("Holdings & P/L"), ":material/account_balance_wallet:",
                T("What you own, what it cost, what it is worth, and what you have earned."))
    if tx.empty:
        empty_state(T("No holdings yet"), T("Add trades on the Transactions page to see them here."))
        return

    with st.container(border=True):
        st.subheader(T("Current holdings"), anchor=False)
        if valued.empty:
            st.caption(T("You don't hold any shares right now."))
        else:
            st.caption(":material/touch_app: " + T("Select a row to see its lots, dividends and history."))
            show = valued[list(HOLD_COLUMNS)]
            event = st.dataframe(
                styled_table(show, money={"avg_cost": 2, "cost_basis": 0, "ltp": 2, "market_value": 0,
                                          "dividends": 0},
                             signed={"unrealized_pl": 0}, pcts=["unrealized_pct"], units=["units"],
                             colored=["unrealized_pl", "unrealized_pct"], dates=["first_buy"],
                             labels={"sector": SECTOR_NAMES}),
                hide_index=True, alt=T("Current holdings with cost, value, profit and dividends"),
                key="hold_table", on_select="rerun", selection_mode="single-row", column_config=HOLD_COLUMNS)
            st.caption(T("Cost uses First-In-First-Out. Buy cost includes fees; bonus shares cost Rs. 0. Dividends are cash credited after tax and do not change units or cost."))
            picked = [i for i in (event.selection.rows if event else []) if i < len(show)]
            if picked:
                _stock_detail(show.iloc[picked[0]]["symbol"])

    left, right = st.columns(2)
    with left, st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader(T("Realized profit / loss"), width="content", anchor=False)
            if not res.realized.empty:
                st.badge(npr(summary["realized_pl"], sign=True),
                         color="green" if summary["realized_pl"] >= 0 else "red")
                st.badge(T("Est. CGT {x}").format(x=npr(summary["estimated_cgt"])), icon=":material/account_balance:",
                         color="gray", help=T(tax.CGT_NOTE))
        if res.realized.empty:
            st.caption(T("No sales yet."))
        else:
            st.dataframe(
                styled_table(res.realized, money={"sell_price": 2, "proceeds": 0, "cost_basis": 0, "est_cgt": 2},
                             signed={"realized_pl": 0}, pcts=["realized_pct"], units=["units"],
                             colored=["realized_pl", "realized_pct"], dates=["date"]),
                hide_index=True, alt=T("Closed sales with realized profit or loss"),
                column_order=["date", "symbol", "units", "sell_price", "proceeds", "cost_basis",
                              "realized_pl", "realized_pct", "est_cgt"],
                column_config={
                    "date": T("Date"), "symbol": T("Symbol"), "units": T("Units"), "sell_price": T("Sell price"),
                    "proceeds": T("Proceeds"), "cost_basis": T("Cost"), "realized_pl": T("Realized P/L"),
                    "realized_pct": T("Realized %"),
                    "est_cgt": st.column_config.Column(T("Est. CGT"), help=T("{s} on gains from shares held {n} days or less, {l} if held longer.").format(
                        s=pct(tax.CGT_RATES["short_term"] * 100, sign=False), n=ui.num(tax.LONG_TERM_AFTER_DAYS, "d"),
                        l=pct(tax.CGT_RATES["long_term"] * 100, sign=False))),
                })
            st.caption(T("Realized P/L is before capital gains tax; after the estimated tax it is {x}.").format(
                x=npr(summary["realized_pl_after_est_cgt"], sign=True)) + " " + T(tax.CGT_NOTE))

    with right, st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.subheader(T("Dividends received"), width="content", anchor=False)
            if not res.dividends.empty:
                st.badge(npr(summary["dividends_received"]), color="green")
        if res.dividends.empty:
            st.caption(T("No cash dividends recorded yet. Add them on the Transactions page."))
        else:
            held_now = set(valued["symbol"]) if not valued.empty else set()
            per_stock = res.dividends.groupby("symbol", as_index=False).agg(
                payments=("amount", "size"), total=("amount", "sum"), last_paid=("date", "max"))
            per_stock["still_held"] = per_stock["symbol"].isin(held_now)
            st.dataframe(
                styled_table(per_stock, money={"total": 2}, units=["payments"], dates=["last_paid"]),
                hide_index=True, alt=T("Cash dividends received per stock"),
                column_config={"symbol": T("Symbol"), "payments": T("Payments"), "total": T("Total"),
                               "last_paid": T("Last credited"),
                               "still_held": st.column_config.CheckboxColumn(T("Still held"))})
            st.caption(T("Amounts credited after tax, including stocks you no longer hold."))


# ============================================================ watchlist
def _wk(name: str) -> str:
    """Versioned key for the add-to-watchlist fields (same fresh-form trick as _tk)."""
    return f"w_{name}_{st.session_state.get('w_ver', 0)}"


def _add_watch() -> None:
    s = st.session_state
    sym = (s.get(_wk("symbol")) or "").strip().upper()
    if not sym:
        s["watch_problem"] = T("Choose a symbol.")
        return
    db.add_watch(sym, s.get(_wk("note")) or "")
    flash(T("Added {sym} to your watchlist.").format(sym=sym), ":material/visibility:")
    s["w_ver"] = s.get("w_ver", 0) + 1


def page_watchlist():
    page_header(T("Watchlist"), ":material/visibility:",
                T("Stocks you're considering but haven't bought - for example a tip. See how they have moved since you added them."))
    with st.container(border=True):
        st.markdown("**" + T("Add a stock") + "**")
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            st.selectbox(T("Symbol"), SYMBOL_OPTIONS, index=None, key=_wk("symbol"), accept_new_options=True,
                         placeholder=T("Search, e.g. NABIL"), width=240)
            st.text_input(T("Note"), placeholder=T("e.g. tip from a friend, Mangsir 2082"), key=_wk("note"))
            st.button(T("Add to watchlist"), icon=":material/add:", type="primary", on_click=_add_watch)
        if st.session_state.get("watch_problem"):
            st.caption(":material/error: " + st.session_state.pop("watch_problem"))
        st.caption(T("The price when added is the latest downloaded price on that day - never estimated."))

    w = insights.watchlist_view(db.watchlist(), prices)
    with st.container(border=True):
        st.subheader(T("Watching"), anchor=False)
        if w.empty:
            st.caption(T("Nothing on your watchlist yet."))
            return
        event = st.dataframe(
            styled_table(w, money={"added_price": 2, "ltp": 2, "low_52w": 2, "high_52w": 2},
                         pcts=["change_pct", "since_added_pct"], colored=["change_pct", "since_added_pct"],
                         dates=["added_on", "market_as_of"]),
            hide_index=True, alt=T("Watched stocks with latest prices"), key="watch_table",
            on_select="rerun", selection_mode="single-row",
            column_config={
                "symbol": st.column_config.Column(T("Symbol"), pinned=True), "note": T("Note"),
                "added_on": T("Added on"), "added_price": T("Price when added"), "ltp": T("LTP"),
                "change_pct": T("Today"), "since_added_pct": T("Since added"),
                "low_52w": T("52-week low"), "high_52w": T("52-week high"),
                "range_pos_pct": st.column_config.ProgressColumn(
                    T("Where in 52-week range"), format="%.0f%%", min_value=0, max_value=100,
                    help=T("0% = at the 52-week low, 100% = at the 52-week high.")),
                "market_as_of": T("Market date"),
            })
        st.caption(T("Prices refresh together with your holdings (sidebar → Refresh prices). The watchlist never suggests buying or selling."))
        picked = [i for i in (event.selection.rows if event else []) if i < len(w)]
        with st.container(horizontal=True, gap="small"):
            sym = w.iloc[picked[0]]["symbol"] if picked else None
            if st.button(T("Record a buy"), icon=":material/shopping_cart:", disabled=not sym,
                         help=T("Opens Add trade with this symbol filled in.")):
                st.session_state["t_prefill"] = sym
                st.session_state["t_ver"] = st.session_state.get("t_ver", 0) + 1
                st.switch_page(PAGE_TX)
            if st.button(T("Price history"), icon=":material/candlestick_chart:", disabled=not sym):
                st.switch_page(PAGE_HIST, query_params={"symbol": sym})
            if st.button(T("Remove"), icon=":material/close:", disabled=not sym):
                db.remove_watch(sym)
                flash(T("Removed {sym} from your watchlist.").format(sym=sym), ":material/close:")
                st.rerun()
        if not picked:
            st.caption(":material/touch_app: " + T("Select a row for more actions."))


# ============================================================ price history
def page_history():
    page_header(T("Price history"), ":material/candlestick_chart:",
                T("Daily prices from MeroLagani, with your own buys, sells and average cost marked."),
                show_prices=False)
    held = valued["symbol"].tolist() if not valued.empty else []
    all_syms = sorted(set(held) | set(SYMBOL_OPTIONS))
    if not all_syms:
        empty_state(T("Nothing to chart yet"), T("Refresh prices or add a holding first."))
        return
    wanted = str(st.query_params.get("symbol", "")).upper()
    with_history = [s for s in held if not db.history(s).empty]
    default = (wanted if wanted in all_syms else with_history[0] if with_history
               else held[0] if held else all_syms[0])
    with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
        sym = st.selectbox(T("Symbol"), all_syms, index=all_syms.index(default), width=240)
        days = st.segmented_control(T("Period"), [90, 180, 365, 730], default=365, required=True,
                                    format_func=lambda d: {90: T("3 months"), 180: T("6 months"),
                                                           365: T("1 year"), 730: T("2 years")}[d])
        download = st.button(T("Download history"), icon=":material/download:")
    if download:
        try:
            with st.spinner(T("Downloading {sym} history from MeroLagani...").format(sym=sym)):
                h = market.fetch_history(sym, int(days))
            if h.empty:
                st.warning(T("Source returned no history for this symbol."), icon=":material/warning:")
            else:
                db.save_history(sym, h, "MeroLagani")
        except market.MarketDataError as e:
            st.error(str(e) + ". " + T("Showing saved history, if any."), icon=":material/error:")

    pos = valued.set_index("symbol").loc[sym].to_dict() if sym in held else None
    if pos:
        st.caption(":material/account_balance_wallet: " + T("You hold **{n}** units at an average cost of **{c}** · LTP {l} · unrealized {u} ({p})").format(
            n=fmt_units(pos["units"]), c=npr(pos["avg_cost"], 2), l=npr(pos["ltp"], 2),
            u=npr(pos["unrealized_pl"], sign=True), p=pct(pos["unrealized_pct"])))

    hist = db.history(sym)
    with st.container(border=True):
        if hist.empty:
            st.caption(T("No saved history yet - click **Download history**."))
        else:
            # datetime.timedelta: pd.Timedelta(days=...) warns under this pandas/NumPy combination.
            cutoff = pd.Timestamp.today().normalize() - timedelta(days=int(days))
            h = hist[hist["date"] >= cutoff].copy()
            if h.empty:
                h = hist.copy()
            h["MA20"] = h["close"].rolling(20).mean()
            h["MA50"] = h["close"].rolling(50).mean()
            st.caption(T("Source: {src} · last trading day in data: {d} · downloaded {dl}").format(
                src=h["source"].iloc[-1], d=ui.date(h["date"].iloc[-1]), dl=to_npt(h["fetched_at"].iloc[-1])))
            fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.75, 0.25],
                                vertical_spacing=0.03)
            fig.add_trace(go.Candlestick(x=h["date"], open=h["open"], high=h["high"], low=h["low"],
                                         close=h["close"], name=sym,
                                         increasing_line_color=GAIN, decreasing_line_color=LOSS),
                          row=1, col=1)
            fig.add_trace(go.Scatter(x=h["date"], y=h["MA20"], name=T("20-day avg"), line=dict(width=2)),
                          row=1, col=1)
            fig.add_trace(go.Scatter(x=h["date"], y=h["MA50"], name=T("50-day avg"), line=dict(width=2)),
                          row=1, col=1)
            fig.add_trace(go.Bar(x=h["date"], y=h["volume"], name=T("Volume"), marker_color="#94A3B8",
                                 showlegend=False), row=2, col=1)
            mine = tx[(tx["symbol"] == sym) & (tx["side"].isin(["BUY", "SELL"]))] if not tx.empty else tx
            for side, color, symb in (("BUY", GAIN, "triangle-up"), ("SELL", LOSS, "triangle-down")):
                m = mine[mine["side"] == side] if not mine.empty else mine
                if not m.empty:
                    fig.add_trace(go.Scatter(x=pd.to_datetime(m["trade_date"]), y=m["price"], mode="markers",
                                             name=T("My buys") if side == "BUY" else T("My sells"),
                                             marker=dict(color=color, size=12, symbol=symb)), row=1, col=1)
            if pos and pos.get("avg_cost"):
                fig.add_hline(y=pos["avg_cost"], line_dash="dot", line_width=1.5, row=1, col=1,
                              annotation_text=T("Your avg cost {x}").format(x=npr(pos["avg_cost"], 2)),
                              annotation_position="top left")
            fig.update_layout(height=560, xaxis_rangeslider_visible=False, margin=dict(l=0, r=0, t=8, b=0),
                              legend=dict(orientation="h", y=1.04, x=0), hovermode="x unified")
            fig.update_yaxes(title_text=T("Rs."), row=1, col=1)
            rs_axis(fig, list(h["low"]) + list(h["high"]), row=1, col=1)
            show_chart(fig, alt=T("{sym} daily candlestick prices with moving averages and volume").format(sym=sym))

            s = risk.stock_stats(h["close"])
            with st.grid(5, min_column_width=150, gap="small"):
                st.metric(T("Period return"), pct(s.get("return_pct")), border=True)
                st.metric(T("Annual volatility"), pct(s.get("annual_volatility_pct"), sign=False), border=True,
                          help=ui.gloss("Volatility"))
                st.metric(T("Max drawdown"), pct(s.get("max_drawdown_pct")), border=True,
                          help=ui.gloss("Max drawdown"))
                st.metric(T("Period high"), npr(s.get("high"), 2), border=True)
                st.metric(T("Period low"), npr(s.get("low"), 2), border=True)

    with st.container(border=True):
        st.subheader(T("Whole-portfolio risk from history"), anchor=False)
        st.caption(T("Downloads history for every holding, then measures volatility and worst fall using today's weights. Used by the risk check and AI insights."))
        if st.button(T("Download history for all holdings"), icon=":material/cloud_download:", disabled=not held):
            download_history(held)
        saved = {s: db.history(s) for s in held}
        closes = {s: h.set_index("date")["close"] for s, h in saved.items() if not h.empty}
        stats = risk.portfolio_history_stats(valued, closes)
        if stats:
            st.session_state["hist_stats"] = stats
            with st.grid(3, min_column_width=180, gap="small"):
                st.metric(T("Annual volatility"), pct(stats["annual_volatility_pct"], sign=False), border=True)
                st.metric(T("Max drawdown"), pct(stats["max_drawdown_pct"]), border=True)
                st.metric(T("Return over {n} days").format(n=ui.num(stats["history_days"], "d")),
                          pct(stats["period_return_pct"]), border=True)
            st.caption(T("Based on: {syms}").format(syms=", ".join(stats["symbols_with_history"])))
        else:
            st.caption(T("Not enough saved history yet."))


# ============================================================ AI
def page_ai():
    page_header(T("AI insights"), ":material/auto_awesome:",
                T("Claude explains your numbers in plain language. It only sees the computed figures shown at the bottom of this page."))
    if valued.empty:
        empty_state(T("Add holdings first"), T("Insights need at least one holding."))
        return
    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    with st.grid(3, min_column_width=180, gap="small"):
        st.metric(T("Rule-based risk level"), LEVEL_TEXT.get(assessment["level"], assessment["level"]), border=True)
        st.metric(T("Risk score"), (ui.num(assessment["score"], "d") + "/" + ui.num(100, "d"))
                  if assessment["score"] is not None else "—", border=True)
        eff = assessment["metrics"].get("effective_holdings")
        st.metric(T("Effective no. of holdings"), ui.num(eff, ".2f") if eff is not None else "—", border=True,
                  help=T("1 ÷ sum of squared weights. Lower means more concentrated."))

    goals = {"Long-term growth": T("Long-term growth"), "Regular dividend income": T("Regular dividend income"),
             "Short-term trading": T("Short-term trading"),
             "Saving for a specific purchase": T("Saving for a specific purchase")}
    horizons = {"Under 1 year": T("Under 1 year"), "1-3 years": T("1-3 years"), "3-5 years": T("3-5 years"),
                "5+ years": T("5+ years")}
    levels = {"Low": T("Low"), "Medium": T("Medium"), "High": T("High")}
    with st.container(border=True):
        st.subheader(T("About you"), icon=":material/person:", anchor=False)
        st.caption(T("Makes the explanation personal. Nothing here changes the numbers."))
        goal = st.selectbox(T("Main goal"), list(goals), format_func=goals.get)
        with st.container(horizontal=True, gap="medium"):
            horizon = st.segmented_control(T("Time horizon"), list(horizons), default="3-5 years", required=True,
                                           format_func=horizons.get)
            tolerance = st.segmented_control(T("Risk tolerance"), list(levels), default="Medium", required=True,
                                             format_func=levels.get)
            language = st.segmented_control(T("Language of the analysis"), ["English", "Nepali"],
                                            default="Nepali" if ui.ne else "English", required=True,
                                            format_func={"English": "English", "Nepali": "नेपाली"}.get)
        extra = st.text_area(T("Anything else Claude should know? (optional)"),
                             placeholder=T("e.g. I want less exposure to banks; I need cash in 2 years"))

    payload = ai.build_payload(summary, valued, res.realized, assessment, data_info(),
                               {"goal": goal, "time_horizon": horizon, "risk_tolerance": tolerance,
                                "notes": extra}, res.dividends)
    if st.button(T("Generate insights"), type="primary", icon=":material/auto_awesome:"):
        try:
            with st.spinner(T("Asking Claude...")):
                st.session_state["ai_text"] = ai.generate_insights(payload, key_input or None, model, language)
        except ai.AIUnavailable as e:
            st.error(str(e), icon=":material/error:")
    if st.session_state.get("ai_text"):
        with st.container(border=True):
            st.markdown(st.session_state["ai_text"])
    with st.expander(T("Exactly what is sent to Claude (computed numbers only)"), icon=":material/data_object:"):
        st.json(payload)


# ============================================================ navigation
PAGE_DASH = st.Page(page_dashboard, title=T("Dashboard"), icon=":material/dashboard:",
                    url_path="dashboard", default=True)
PAGE_HOLD = st.Page(page_holdings, title=T("Holdings & P/L"), icon=":material/account_balance_wallet:",
                    url_path="holdings")
PAGE_TX = st.Page(page_transactions, title=T("Transactions"), icon=":material/receipt_long:",
                  url_path="transactions")
PAGE_WATCH = st.Page(page_watchlist, title=T("Watchlist"), icon=":material/visibility:", url_path="watchlist")
PAGE_HIST = st.Page(page_history, title=T("Price history"), icon=":material/candlestick_chart:",
                    url_path="history")
PAGE_AI = st.Page(page_ai, title=T("AI insights"), icon=":material/auto_awesome:", url_path="insights")

st.navigation({T("Portfolio"): [PAGE_DASH, PAGE_HOLD, PAGE_TX],
               T("Research"): [PAGE_WATCH, PAGE_HIST, PAGE_AI]}).run()
