"""NEPSE Portfolio Insights - Streamlit dashboard.

Run:  streamlit run app.py

All visible text goes through T() (English / Nepali, see nepse/i18n.py) and all numbers through
npr()/pct()/fmt_units(), which keep Nepali digit grouping and switch to Devanagari digits in Nepali.
"""
from __future__ import annotations

import inspect
import json
import math
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots


def _nepse_source_mtimes() -> dict[str, float]:
    out = {}
    for name, mod in list(sys.modules.items()):
        f = getattr(mod, "__file__", None)
        if (name == "nepse" or name.startswith("nepse.")) and f and os.path.exists(f):
            out[name] = os.path.getmtime(f)
    return out


def _drop_stale_nepse_modules() -> bool:
    """Streamlit re-runs this file on every interaction but keeps imported modules. If any nepse/*.py
    changed on disk since it was imported (or this is a server started before this check existed),
    drop ALL nepse modules so the imports below load one consistent, current copy. Without this, new
    app code can call methods the old in-memory classes don't have (e.g. PortfolioDB.has_article)."""
    pkg = sys.modules.get("nepse")
    if pkg is None:
        return False
    seen = getattr(pkg, "_source_mtimes", None)
    now = _nepse_source_mtimes()
    if seen is not None and all(seen.get(n) == t for n, t in now.items() if n in seen):
        return False
    for name in [n for n in sys.modules if n == "nepse" or n.startswith("nepse.")]:
        del sys.modules[name]
    return True


_drop_stale_nepse_modules()
from nepse import advisor, ai, design, fees, history, i18n, insights, market, meroshare, news, portfolio, rebalance, reports, risk, scenario, statements, tax  # noqa: E402
from nepse.db import PortfolioDB  # noqa: E402

sys.modules["nepse"]._source_mtimes = _nepse_source_mtimes()

APP_DIR = Path(__file__).resolve().parent
SAMPLE_TX = APP_DIR / "sample_data" / "sample_transactions.csv"
NPT = "Asia/Kathmandu"
AUTO_REFRESH_AFTER = timedelta(hours=1)
STALE_AFTER = timedelta(days=4)  # NEPSE is closed Fri/Sat + holidays, so allow a few days

SECTORS = ["Unassigned", "Commercial Banks", "Development Banks", "Finance", "Microfinance",
           "Life Insurance", "Non-Life Insurance", "Hydropower", "Manufacturing & Processing",
           "Hotels & Tourism", "Trading", "Investment", "Mutual Fund", "Others"]

LEVEL_BADGE = {"Low": "green", "Moderate": "orange", "High": "red", "Unknown": "gray"}

st.set_page_config(page_title="NEPSE Portfolio Insights", page_icon=":material/candlestick_chart:",
                   layout="wide")
st.logo(str(APP_DIR / "assets" / "logo.svg"), size="large", icon_image=str(APP_DIR / "assets" / "icon.svg"))

# ---- design system: page colours/fonts in .streamlit/config.toml, the rest in nepse/design.py.
# Gain / loss colours follow the active appearance. They are never the only signal: every value
# also carries a +/- sign or an arrow, and P/L bars sit either side of zero.
MODE = st.context.theme.type or "light"
TK = design.tokens(MODE)
GAIN, LOSS = TK["gain"], TK["loss"]
# Minimal CSS, only on public hooks: tabular figures for aligned numbers, and the accent rule that
# marks AI-written panels (containers with key "aipanel_*") apart from computed data.
st.html("""<style>
body { font-variant-numeric: tabular-nums; }
[class*="st-key-aipanel_"] { border-left: 3px solid #6a4ce2 !important; }
[class*="st-key-hero"] h1 { font-size: 2.4rem; letter-spacing: -0.02em; }
</style>""")


# ============================================================ data access
@st.cache_resource
def get_db(db_path: str, code_version: str) -> PortfolioDB:  # noqa: ARG001 - only part of the cache key
    """Cached connection per database file. code_version is nepse/db.py's modified time plus the
    identity of the loaded PortfolioDB class, so a reloaded class always gets a new connection."""
    return PortfolioDB(db_path)


db = get_db(str(os.environ.get("NEPSE_DB_PATH", APP_DIR / "data" / "portfolio.db")),
            f"{Path(inspect.getfile(PortfolioDB)).stat().st_mtime}:{id(PortfolioDB)}")

# ---- language: chosen in the sidebar, remembered in the database
if "lang" not in st.session_state:
    st.session_state["lang"] = db.get_setting("lang", "en")
ui = i18n.UI(st.session_state["lang"])
T, npr, pct, fmt_units = ui.T, ui.npr, ui.pct, ui.units

SIDE_LABEL = {"BUY": T("Buy"), "SELL": T("Sell"), "BONUS": T("Bonus shares"), "DIVIDEND": T("Dividend")}
SEVERITY_BADGE = {"high": ":red-badge[:material/error: " + T("High") + "]",
                  "medium": ":orange-badge[:material/warning: " + T("Medium") + "]",
                  "info": ":blue-badge[:material/info: " + T("Note") + "]"}
SENTIMENT_BADGE = {"positive": "green", "negative": "red", "neutral": "gray"}
LEVEL_TEXT = {"Low": T("Low"), "Moderate": T("Moderate"), "High": T("High"), "Unknown": T("Unknown")}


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
                 dates: list | None = None, labels: dict | None = None, shares: list | None = None):
    """Pandas Styler for display text. Streamlit's number formats have no lakh grouping
    (12,34,567) or Nepali digits, so the text comes from npr(); sorting uses the real numbers."""
    fmt = {}
    for c, d in (money or {}).items():
        fmt[c] = lambda x, d=d: npr(x, d)
    for c, d in (signed or {}).items():
        fmt[c] = lambda x, d=d: npr(x, d, sign=True)
    for c in pcts or []:
        fmt[c] = pct
    for c in shares or []:          # portfolio weights: a share, never signed
        fmt[c] = lambda x: pct(x, sign=False)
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


def show_chart(fig, alt: str, zoom: bool = False) -> None:
    """Every Plotly chart goes through here: shared styling, and a slim toolbar (zoom, pan, reset,
    save) only on time series where zooming helps."""
    design.style_chart(fig, MODE)
    config = {"displaylogo": False, "displayModeBar": "hover" if zoom else False,
              "modeBarButtonsToRemove": ["select2d", "lasso2d", "autoScale2d", "toggleSpikelines"]}
    st.plotly_chart(fig, width="stretch", alt=alt, config=config)


def md_escape(text) -> str:
    """Show untrusted text (headlines, AI summaries) literally in Markdown: no links, images or formatting."""
    out = str(text or "")
    for ch in "\\`*_[]()<>#|!~$":
        out = out.replace(ch, "\\" + ch)
    return out


def ai_panel(text: str, title: str, key: str, note: str | None = None) -> None:
    """Claude output, visually marked as AI interpretation (violet rule + badge) and split into
    section cards when it has '### ' headings. The disclaimer moves to the footer."""
    sections, footer = design.split_ai_sections(text)
    with st.container(border=True, key=f"aipanel_{key}"):
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.markdown(f"**{title}**", width="content")
            st.badge(T("AI interpretation"), icon=":material/auto_awesome:", color="violet")
        st.caption(note or T("Written by Claude from the computed figures on this page. Check it against the verified numbers."))
        titled = [x for x in sections if x[0]]
        if len(titled) >= 2:
            lead = [b for h, b in sections if not h and b]
            if lead:
                st.markdown(lead[0])
            with st.grid(2, min_column_width=300, gap="small"):
                for h, b in titled:
                    with st.container(border=True, height="stretch"):
                        st.markdown(f"**{h}**")
                        st.markdown(b or "—")
        else:
            st.markdown(text if not footer else "\n\n".join(b for _, b in sections))
        if footer:
            st.caption(":material/info: " + T(footer))


def show_payload(payload: dict, title: str, key: str) -> None:
    """What Claude receives, for transparency. Built only while the expander is open (it can be
    thousands of nodes), as a code block that uses the theme's accessible code colours."""
    exp = st.expander(title, icon=":material/data_object:", key=f"payload_{key}", on_change="rerun")
    with exp:
        if exp.open:
            st.code(json.dumps(payload, indent=2, ensure_ascii=False, default=str), language="json", height=420)


def verified_badge() -> None:
    st.badge(T("Computed from your data"), icon=":material/verified:", color="green")


def gauge(score, title: str = "", height: int = 190) -> None:
    show_chart(design.risk_gauge(score, MODE, title, height),
               alt=T("Risk score gauge: {x} out of 100").format(x="—" if score is None else ui.num(score, "d")))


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
    fig.update_xaxes(range=[lo - (span * 1.15 if lo < 0 else 0), hi + (span * 1.4 if hi > 0 else 0)],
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


@st.cache_data(show_spinner=False, max_entries=8)
def _load_state(db_path: str, version: tuple):  # noqa: ARG001 - version is the cache key
    """Portfolio state, recomputed only when the database changes (see PortfolioDB.data_version)."""
    tx = db.transactions()
    res = portfolio.compute_positions(tx)
    prices = db.latest_prices()
    sectors = db.sectors()
    valued = portfolio.value_holdings(res.holdings, prices, sectors, res.dividends)
    summary = portfolio.summarize(valued, res.realized, res.dividends)
    return tx, res, prices, valued, summary


def db_version() -> tuple:
    """Cache key for data read from the DB: which connection object (a code reload opens a new one,
    whose counters restart at zero) plus its write counters."""
    return (id(db), *db.data_version())


def load_state():
    return _load_state(str(db.path), db_version())


@st.cache_data(show_spinner=False, max_entries=16)
def _saved_closes(db_path: str, version: tuple, symbols: tuple) -> dict:  # noqa: ARG001
    """Saved daily closes per symbol (only real downloaded prices), cached until the DB changes."""
    out = {}
    for s in symbols:
        h = db.history(s)
        if not h.empty:
            out[s] = h.set_index("date")["close"]
    return out


def saved_closes(symbols) -> dict:
    return _saved_closes(str(db.path), db_version(), tuple(sorted(symbols)))


_DATA_INFO: dict = {}   # module globals reset on every rerun, so this memo lives for one script run


def data_info() -> dict:
    ver = db.conn.total_changes
    if ver not in _DATA_INFO:
        _DATA_INFO.clear()
        _DATA_INFO[ver] = _data_info()
    return _DATA_INFO[ver]


def _data_info() -> dict:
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

# ---- AI settings: one lookup shared by every AI feature. The key lives only in this browser
# session (a plain session value, so it survives page changes); it is never shown or saved.
st.session_state.setdefault("api_key_value", "")
if "model_value" not in st.session_state:          # read from the DB once per session, not every rerun
    st.session_state["model_value"] = db.get_setting("model", ai.DEFAULT_MODEL)
API_KEY, KEY_SOURCE = ai.find_api_key(st.session_state["api_key_value"] or None)
model = st.session_state["model_value"]
KEY_SOURCES = {"sidebar": T("Settings (this session only)"), "environment variable": T("environment variable"),
               "Windows environment variable": T("Windows environment variable"),
               "Streamlit secrets": T("Streamlit secrets")}

info = db.last_fetch_info()
if "auto_refreshed" not in st.session_state:
    st.session_state["auto_refreshed"] = True
    if db.get_setting("auto_refresh", "1") == "1" and market.should_auto_refresh(pd.Timestamp(info["fetched_at"]).to_pydatetime() if info else None,
                                  min_age=AUTO_REFRESH_AFTER):
        refresh_prices(quiet=True)

with st.sidebar:
    session = market.trading_session()
    SESSION_TEXT = {"session": T("In trading hours"), "before": T("Before trading hours"),
                    "after": T("After trading hours"), "weekend": T("Market closed today (Fri/Sat)")}
    with st.container(border=True, gap="small"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown("**" + T("NEPSE market") + "**", width="content")
            st.badge(T("Open") if session["open"] else T("Closed"),
                     icon=":material/radio_button_checked:" if session["open"] else ":material/do_not_disturb_on:",
                     color="green" if session["open"] else "gray")
        st.caption(T("{state} · {t} Nepal time").format(state=SESSION_TEXT[session["reason"]],
                                                      t=ui.digits(session["npt"].strftime("%H:%M"))),
                   help=T("From the regular schedule (Sun-Thu, 11:00-15:00). Public holidays are not known to the app."))
        di = data_info()
        if "source" in di:
            if di["is_stale"]:
                st.badge(T("Prices stale - over 4 days old"), icon=":material/schedule:", color="orange")
            else:
                st.badge(T("Prices up to date"), icon=":material/check_circle:", color="green")
            st.caption(T("**Source:** {src}  \n**Market date (per source):** {md}  \n**Downloaded:** {dl}").format(
                src=di["source"], md=market_date_text(di), dl=di["downloaded_at"]))
        else:
            st.badge(T("No prices yet"), icon=":material/cloud_off:", color="orange")
            st.caption(T("Click **Refresh prices** to download today's prices."))
        if st.button(T("Refresh prices"), icon=":material/refresh:", width="stretch"):
            st.session_state.pop("price_error", None)
            refresh_prices()
    if st.session_state.get("price_error"):
        st.error(st.session_state["price_error"][:400], title=T("Refresh failed - showing last saved prices"),
                 icon=":material/error:")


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
        st.header(T("Welcome - let's set up your portfolio"), icon=":material/waving_hand:", anchor=False)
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
def portfolio_value_history() -> tuple[history.ValueHistory, list[str]]:
    traded = sorted(set(tx.loc[tx["side"] != "DIVIDEND", "symbol"])) if not tx.empty else []
    return cached_value_history(tx, saved_closes(traded)), traded


SPARK_DAYS = 60


def spark(vh: history.ValueHistory, col: str) -> list | None:
    """Last SPARK_DAYS saved trading days of one value-history column (real closes only), or None."""
    if vh.daily.empty or col not in vh.daily:
        return None
    vals = vh.daily[col].tail(SPARK_DAYS).round(2).tolist()
    return vals if len(vals) >= 5 else None


def _value_over_time(vh: history.ValueHistory, traded: list[str]) -> None:
    with st.container(border=True):
        st.header(T("Portfolio value over time"), icon=":material/show_chart:", anchor=False)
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
                                 line=dict(width=2, dash="dot", color=TK["neutral"]),
                                 customdata=[npr(v) for v in d["cost"]],
                                 hovertemplate="%{customdata}<extra>" + T("Invested (cost)") + "</extra>"))
        fig.add_trace(go.Scatter(x=d["date"], y=d["market_value"], name=T("Market value"), mode="lines",
                                 line=dict(width=2.5, color=TK["categorical"][0]),
                                 customdata=[npr(v) for v in d["market_value"]],
                                 hovertemplate="%{customdata}<extra>" + T("Market value") + "</extra>"))
        fig.update_layout(height=320, margin=dict(l=0, r=8, t=8, b=0), hovermode="x unified",
                          legend=dict(orientation="h", y=1.08, x=0))
        rs_axis(fig, list(d["cost"]) + list(d["market_value"]))
        show_chart(fig, alt=T("Market value of your holdings and what they cost, day by day"), zoom=True)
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


def _performers(ranked: list[dict], title: str, icon: str) -> None:
    with st.container(border=True, height="stretch"):
        st.markdown(f"**{title}**")
        if not ranked:
            st.caption(T("Needs downloaded prices."))
            return
        for r in ranked:
            tone = "green" if r["unrealized_pct"] > 0 else "red" if r["unrealized_pct"] < 0 else "gray"
            st.markdown(f"{icon} **{r['symbol']}** :{tone}[**{pct(r['unrealized_pct'])}**]  \n"
                        f":gray[{npr(r['unrealized_pl'], sign=True)} · {pct(r['weight_pct'], sign=False)} "
                        f"{T('of portfolio')}]")


def _intelligence_panel(assessment: dict) -> None:
    with st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown("**" + T("Portfolio intelligence") + "**", width="content")
            st.badge(LEVEL_TEXT.get(assessment["level"], assessment["level"]),
                     color=LEVEL_BADGE.get(assessment["level"], "gray"), icon=":material/shield:")
        gauge(assessment["score"], height=170)
        flags = assessment["flag_details"]
        if flags:
            for f in sorted(flags, key=lambda f: -f["points"])[:2]:
                st.markdown(f"{SEVERITY_BADGE[f['severity']]} {f['text']}")
            if len(flags) > 2:
                st.caption(T("{n} more rule-based flags on Risk & rebalancing.").format(n=ui.num(len(flags) - 2, "d")))
        else:
            st.caption(":material/check_circle: " + T("No rule-based risk flags."))
        if st.session_state.get("ai_text"):
            sections, _ = design.split_ai_sections(st.session_state["ai_text"])
            first = next((b for h, b in sections if b), "")
            if first:
                with st.container(key="aipanel_dash"):
                    st.badge(T("AI interpretation"), icon=":material/auto_awesome:", color="violet")
                    st.caption(first[:280] + ("…" if len(first) > 280 else ""))
        with st.container(horizontal=True, gap="small"):
            st.page_link(PAGE_REB, label=T("Risk & rebalancing"), icon=":material/balance:")
            st.page_link(PAGE_AI, label=T("AI insights"), icon=":material/auto_awesome:")


def _recent_activity() -> None:
    left = right = st.grid(2, min_column_width=340, gap="medium")
    with left, st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown("**" + T("Recent transactions") + "**", width="content")
            st.page_link(PAGE_TX, label=T("All"), icon=":material/arrow_forward:")
        recent = tx.sort_values(["trade_date", "id"], ascending=False).head(5).copy()
        # Dividends and bonus shares have no trade price; show "—" rather than Rs. 0.00.
        recent["price"] = [("—" if side in ("DIVIDEND", "BONUS") else npr(p, 2))
                           for side, p in zip(recent["side"], recent["price"])]
        st.dataframe(styled_table(recent[["trade_date", "symbol", "side", "units", "price"]],
                                  units=["units"], dates=["trade_date"],
                                  labels={"side": SIDE_LABEL}),
                     hide_index=True, width="stretch", alt=T("Your five most recent transactions"),
                     column_config={"trade_date": T("Date"), "symbol": T("Symbol"), "side": T("Type"),
                                    "units": T("Units"), "price": T("Price")})
    with right, st.container(border=True, height="stretch"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown("**" + T("Market news") + "**", width="content")
            st.page_link(PAGE_NEWS, label=T("All"), icon=":material/arrow_forward:")
        try:
            arts = db.news_articles().head(5)
        except Exception:  # noqa: BLE001 - the dashboard must not fail because of the news table
            arts = pd.DataFrame()
        if arts.empty:
            st.caption(T("No news saved yet. Download it on News sentiment."))
            return
        lang = "Nepali" if ui.ne else "English"
        cached = news.cached_results(list(arts["id"]), db.get_cached, lang, db.get_cached_many)   # saved results only - no API call
        for r in arts.itertuples():
            sent = cached.get(r.id, {}).get("sentiment")
            badge = f":{SENTIMENT_BADGE[sent]}-badge[{T(sent.capitalize())}] " if sent else ""
            when = ui.date(str(r.published_at)[:10]) if r.published_at else "—"
            link = f" · [{T('Open')}]({r.url})" if r.url else ""
            st.markdown(f"{badge}{md_escape(r.title)}  \n:gray[{md_escape(r.source)} · {when}]{link}")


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
    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    vh, traded = portfolio_value_history()
    sp_value = spark(vh, "market_value")
    sp_unreal = spark(vh, "unrealized_pl")
    sp_cost = spark(vh, "cost")
    spark_help = " " + T("Line: last {n} saved trading days.").format(n=ui.num(SPARK_DAYS, "d")) if sp_value else ""
    hero = intel = st.grid(2, min_column_width=340, gap="medium")
    with hero, st.container(border=True, height="stretch", key="hero"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.caption(T("Portfolio value"), width="content")
            verified_badge()
        st.title(npr(s["market_value"]), anchor=False)
        if sp_value:
            st.metric(T("Market value, last {n} saved trading days").format(n=ui.num(SPARK_DAYS, "d")),
                      "", chart_data=sp_value, chart_type="area", label_visibility="collapsed", height=70)
        dc = s["day_change"]
        with st.container(horizontal=True, gap="small"):
            st.badge(T("{x} since previous close").format(x=npr(dc, sign=True)),
                     icon=":material/arrow_upward:" if dc > 0 else ":material/arrow_downward:" if dc < 0
                     else ":material/remove:",
                     color="green" if dc > 0 else "red" if dc < 0 else "gray")
            tp = s["total_pl"]
            st.badge(T("Total P/L {x}").format(x=npr(tp, sign=True)),
                     icon=":material/trending_up:" if tp >= 0 else ":material/trending_down:",
                     color="green" if tp > 0 else "red" if tp < 0 else "gray")
        for icon, text in insights.headline(s, valued, ui=ui):
            st.markdown(f"{icon} {text}")
    with intel:
        _intelligence_panel(assessment)

    with st.grid(4, min_column_width=190, gap="small"):
        st.metric(T("Invested in current holdings"), npr(s["invested_cost"]), border=True, height="stretch",
                  help=T("What the shares you hold now cost, including fees (FIFO).") + spark_help,
                  chart_data=sp_cost, chart_type="line")
        st.metric(T("Unrealized P/L"), npr(s["unrealized_pl"], sign=True),
                  pct(s["unrealized_pct"]) if s["unrealized_pl"] else None,
                  border=True, height="stretch", help=ui.gloss("Unrealized P/L") + spark_help,
                  chart_data=sp_unreal, chart_type="area")
        st.metric(T("Realized P/L"), npr(s["realized_pl"], sign=True), border=True, height="stretch",
                  help=ui.gloss("Realized P/L") + " " + T("Estimated capital gains tax on these sales: {x} (an estimate, not deducted).").format(
                      x=npr(s["estimated_cgt"])),
                  delta=T("Est. tax {x}").format(x=npr(s["estimated_cgt"])) if s["estimated_cgt"] else None,
                  delta_color="off", delta_arrow="off")
        st.metric(T("Dividends received"), npr(s["dividends_received"]), border=True, height="stretch",
                  help=ui.gloss("Dividends"))

    _value_over_time(vh, traded)

    priced = valued[valued["market_value"].notna()]
    if priced.empty:
        st.info(T("Charts appear once prices are downloaded."), icon=":material/info:")
    else:
        left = right = st.grid(2, min_column_width=340, gap="medium")
        with left, st.container(border=True, height="stretch"):
            st.markdown("**" + T("Allocation by stock") + "**")
            show_chart(allocation_chart(priced, "symbol"), alt=T("Share of portfolio value by stock"))
        with right, st.container(border=True, height="stretch"):
            st.markdown("**" + T("Allocation by sector") + "**")
            sec = priced.groupby("sector", as_index=False)[["market_value", "weight_pct"]].sum()
            show_chart(allocation_chart(sec, "sector", SECTOR_NAMES), alt=T("Share of portfolio value by sector"))
        ranked = advisor.rankings(valued, 3)
        pl_col = st.container()
        best_col = worst_col = st.grid(2, min_column_width=260, gap="medium")
        with pl_col, st.container(border=True, height="stretch"):
            st.markdown("**" + T("Unrealized profit / loss by holding") + "**")
            show_chart(pl_chart(priced), alt=T("Unrealized profit or loss in rupees for each holding"))
        with best_col:
            _performers(ranked["best_by_return_pct"], T("Best performers"), ":material/north_east:")
        with worst_col:
            _performers(ranked["worst_by_return_pct"], T("Weakest performers"), ":material/south_east:")

    _recent_activity()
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
        st.header(T("All transactions"), anchor=False)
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
        shown["notes"] = shown["notes"].fillna("")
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
        st.header(T("From MeroShare"), icon=":material/account_balance:", anchor=False)
        st.caption(T("In MeroShare open **My Transaction History**, pick the full date range and export it as CSV. MeroShare has no prices, so you fill in what you paid or received before saving. Its dates are settlement dates (usually 2 trading days after the trade) - edit them if you know the trade date."))
        ms_file = st.file_uploader(T("MeroShare transaction history (CSV)"), type="csv", key="ms_file")
        if ms_file is not None:
            _meroshare_review(ms_file)

        st.header(T("From a CSV file"), icon=":material/table_view:", anchor=False)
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
            st.header(sym, icon=":material/query_stats:", anchor=False, width="content")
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
        st.header(T("Current holdings"), anchor=False)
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
            st.header(T("Realized profit / loss"), width="content", anchor=False)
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
            st.header(T("Dividends received"), width="content", anchor=False)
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
        st.header(T("Watching"), anchor=False)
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
            fig.add_trace(go.Scatter(x=h["date"], y=h["MA20"], name=T("20-day avg"), line=dict(width=2, color=TK["categorical"][0])),
                          row=1, col=1)
            fig.add_trace(go.Scatter(x=h["date"], y=h["MA50"], name=T("50-day avg"), line=dict(width=2, color=TK["categorical"][6])),
                          row=1, col=1)
            fig.add_trace(go.Bar(x=h["date"], y=h["volume"], name=T("Volume"), marker_color=TK["neutral"],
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
            fig.update_layout(height=580, xaxis_rangeslider_visible=False, margin=dict(l=0, r=0, t=40, b=0),
                              legend=dict(orientation="h", y=1.04, x=0.35), hovermode="x unified")
            fig.update_xaxes(rangeselector=design.range_buttons({"1M": T("1 month"), "3M": T("3 months"),
                                                                 "6M": T("6 months"), "1Y": T("1 year"), "ALL": T("All")}),
                             row=1, col=1)
            fig.update_yaxes(title_text=T("Rs."), row=1, col=1)
            rs_axis(fig, list(h["low"]) + list(h["high"]), row=1, col=1)
            show_chart(fig, alt=T("{sym} daily candlestick prices with moving averages and volume").format(sym=sym),
                       zoom=True)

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
        st.header(T("Whole-portfolio risk from history"), anchor=False)
        st.caption(T("Downloads history for every holding, then measures volatility and worst fall using today's weights. Used by the risk check and AI insights."))
        if st.button(T("Download history for all holdings"), icon=":material/cloud_download:", disabled=not held):
            download_history(held)
        closes = saved_closes(held)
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
    verified_badge()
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
        st.header(T("About you"), icon=":material/person:", anchor=False)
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
                st.session_state["ai_text"] = ai.generate_insights(payload, API_KEY, model, language)
        except ai.AIUnavailable as e:
            st.error(str(e), icon=":material/error:")
    if st.session_state.get("ai_text"):
        ai_panel(st.session_state["ai_text"], T("Portfolio analysis"), "insights")
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p1")


# ============================================================ AI advisor (chat)
def _ask(q: str) -> None:
    st.session_state["adv_pending"] = q


def page_advisor():
    page_header(T("AI advisor"), ":material/forum:",
                T("Ask about your own portfolio. Every figure is calculated in Python; Claude only explains it."))
    if valued.empty:
        empty_state(T("Add holdings first"), T("The advisor needs at least one holding."))
        return
    di = data_info()
    if "source" not in di:
        st.warning(T("No market prices downloaded yet, so the advisor can only discuss cost, realized P/L and dividends."),
                   icon=":material/cloud_off:")
    payload = advisor.facts(summary, valued, res.realized, risk.assess(valued, st.session_state.get("hist_stats")),
                            di, res.dividends)
    rk = payload["rankings"]
    with st.container(border=True):
        st.markdown("**" + T("Verified figures (calculated in Python)") + "**")
        with st.grid(4, min_column_width=160, gap="small"):
            st.metric(T("Market value"), npr(summary["market_value"]), border=True)
            st.metric(T("Total P/L"), npr(summary["total_pl"], sign=True), border=True)
            for label, key in ((T("Best performer"), "best_by_return_pct"), (T("Worst performer"), "worst_by_return_pct")):
                top = rk[key][0] if rk[key] else None
                st.metric(label, top["symbol"] if top else "—", border=True,
                          delta=pct(top["unrealized_pct"]) if top else None)

    msgs = st.session_state.setdefault("adv_msgs", [])
    with st.container(horizontal=True, gap="small"):
        for q in advisor.SUGGESTED:
            st.button(T(q), on_click=_ask, args=(T(q),), icon=":material/lightbulb:", type="secondary")
        if msgs:
            st.button(T("Clear chat"), on_click=msgs.clear, icon=":material/delete_sweep:", type="tertiary")
    for m in msgs:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
    prompt = st.chat_input(T("Ask about your portfolio...")) or st.session_state.pop("adv_pending", None)
    if prompt:
        msgs.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            try:
                with st.spinner(T("Asking Claude...")):
                    text = st.write_stream(advisor.stream_reply(msgs, payload, API_KEY, model))
                msgs.append({"role": "assistant", "content": text})
            except ai.AIUnavailable as e:
                msgs.pop()
                st.error(str(e), icon=":material/error:")
    st.caption(T("**From your data** = figures calculated by this app. **Interpretation** = Claude's opinion. Educational analysis, not investment advice."))
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p2")


# ============================================================ financial statement analyzer
@st.cache_data(show_spinner=False, max_entries=5)
def _load_pdf(data: bytes) -> statements.PdfInfo:
    return statements.load_pdf(data)


@st.cache_data(show_spinner=False, max_entries=5)
def _subset_pdf(data: bytes, pages: tuple) -> bytes:
    return statements.subset_pdf(data, list(pages))


def _stmt_amount(metric: str, v) -> str:
    return "—" if v is None or pd.isna(v) else npr(v, 2 if metric in statements.PER_SHARE else 0)


def _stmt_chart(fig_df: pd.DataFrame, metrics: list[str], raw: dict, title: str) -> None:
    d = fig_df[fig_df["metric"].isin(metrics) & fig_df["current"].notna()]
    if d.empty:
        return
    with st.container(border=True):
        st.markdown(f"**{title}**")
        bars = [go.Bar(name=raw.get("previous_period_label") or T("Previous"), x=d["label"], y=d["previous"],
                       customdata=[_stmt_amount(m, v) for m, v in zip(d["metric"], d["previous"])]),
                go.Bar(name=raw.get("period_label") or T("Current"), x=d["label"], y=d["current"],
                       customdata=[_stmt_amount(m, v) for m, v in zip(d["metric"], d["current"])])]
        fig = go.Figure(bars)
        fig.update_traces(hovertemplate="%{x}: %{customdata}<extra></extra>")
        fig.update_layout(barmode="group", height=320, margin=dict(l=0, r=8, t=4, b=4), barcornerradius=4,
                          legend=dict(orientation="h", y=1.1))
        rs_axis(fig, pd.concat([d["current"], d["previous"]]).tolist() + [0])
        show_chart(fig, title)


def page_statements():
    page_header(T("Financial statements"), ":material/description:",
                T("Upload a company's annual or quarterly report (PDF). Claude reads the figures; Python checks each one against its page and calculates the ratios."),
                show_prices=False)
    up = st.file_uploader(T("Financial report (PDF)"), type="pdf")
    if not up:
        with st.grid(3, min_column_width=220, gap="small"):
            for icon, head, body in ((":material/upload_file:", T("1. Upload"), T("An annual or quarterly report as a PDF with selectable text.")),
                                     (":material/auto_awesome:", T("2. Claude extracts"), T("Revenue, profit, EPS, assets, equity and cash flows, each with its page number and a quote.")),
                                     (":material/verified:", T("3. Python checks"), T("Each number is checked on its page; ratios and growth are calculated in Python."))):
                with st.container(border=True, height="stretch"):
                    st.markdown(f"**{icon} {head}**")
                    st.caption(body)
        st.info(T("Tip: annual reports are long. Choose only the financial statement pages to keep the cost low."),
                icon=":material/lightbulb:")
        return
    data = up.getvalue()
    try:
        info = _load_pdf(data)
        spec = st.text_input(T("Pages to analyse"), key="stmt_pages_" + info.sha256[:10],
                             placeholder=T("e.g. 5-20, 31 (blank = all pages, max 100)"))
        pages = statements.parse_pages(spec, info.n_pages)
    except statements.StatementError as e:
        st.error(str(e), icon=":material/error:")
        return
    st.caption(T("{n} pages in the file · {k} selected").format(n=ui.num(info.n_pages, "d"), k=ui.num(len(pages), "d")))
    if not any(info.page_texts[p - 1].strip() for p in pages):
        st.warning(T("No text layer on these pages (scanned PDF?). Claude can still read them, but figures cannot be checked against the page."),
                   icon=":material/warning:")

    key = statements.cache_key(info, pages, "extract")
    raw = db.get_cached(key)
    if raw is None:
        if not st.button(T("Extract figures with Claude"), type="primary", icon=":material/auto_awesome:"):
            return
        try:
            with st.spinner(T("Claude is reading the report. This can take a minute...")):
                raw = statements.extract(_subset_pdf(data, tuple(pages)), API_KEY, model)
            db.save_cached(key, raw)
        except ai.AIUnavailable as e:
            st.error(str(e), icon=":material/error:")
            return
    else:
        st.caption(":material/database: " + T("Saved result for this file and pages loaded. No new API cost."))

    fig_df = statements.build_figures(raw, pages, info.page_texts)
    rat, gro = statements.ratios(fig_df), statements.growth(fig_df)
    st.header(f"{raw.get('company') or T('Unknown company')} · {raw.get('period_label') or '—'}", anchor=False)
    st.caption(T("Report: {t} · compared with: {p} · amounts converted to Rs. from the report's unit ({u})").format(
        t=raw.get("report_type", "—"), p=raw.get("previous_period_label") or "—", u=raw.get("unit", "—")))
    if raw.get("notes"):
        st.info(raw["notes"], icon=":material/info:")

    check_text = {"verified": "✅ " + T("Found on page"), "not found on page": "⚠️ " + T("Not found on that page"),
                  "no text on page": "⚠️ " + T("Page has no text to check"),
                  "no page given": "⚠️ " + T("No page given"), "missing": "— " + T("Not in report")}
    st.markdown("#### :material/description: " + T("Reported figures (from the PDF)"))
    st.caption(T("Copied from the report by Claude. ✅ means Python found the number on the cited page. Check ⚠️ rows in the PDF."))
    st.dataframe(pd.DataFrame({
        T("Item"): fig_df["label"],
        T("Current"): [_stmt_amount(m, v) for m, v in zip(fig_df["metric"], fig_df["current"])],
        T("Previous"): [_stmt_amount(m, v) for m, v in zip(fig_df["metric"], fig_df["previous"])],
        T("Page"): [ui.num(int(p), "d") if pd.notna(p) else "—" for p in fig_df["page"]],
        T("Check"): fig_df["check"].map(check_text), T("Printed line"): fig_df["quote"]}),
        hide_index=True, width="stretch")

    st.markdown("#### :material/calculate: " + T("Calculated by Python"))
    fmt = lambda v: "—" if v is None or pd.isna(v) else ui.num(v, ".2f")  # noqa: E731
    c1, c2 = st.columns([3, 2])
    c1.dataframe(pd.DataFrame({T("Ratio"): rat["ratio"], T("Formula"): rat["formula"],
                               T("Current"): rat["current"].map(fmt), T("Previous"): rat["previous"].map(fmt)}),
                 hide_index=True, width="stretch")
    c2.dataframe(pd.DataFrame({T("Item"): gro["label"], T("Growth vs previous"): gro["growth_pct"].map(pct)}),
                 hide_index=True, width="stretch")
    if gro.empty:
        c2.caption(T("No previous-period figures in the report, so growth cannot be calculated."))
    _stmt_chart(fig_df, ["revenue", "net_interest_income", "operating_profit", "net_profit"], raw,
                T("Income: current vs previous"))
    _stmt_chart(fig_df, ["total_assets", "total_liabilities", "total_equity"], raw,
                T("Balance sheet: current vs previous"))

    st.markdown("#### :material/auto_awesome: " + T("AI interpretation"))
    payload = statements.analysis_payload(raw, fig_df, rat, gro)
    lang = "Nepali" if ui.ne else "English"
    skey = statements.cache_key(info, pages, "summary:" + lang)
    summary_text = db.get_cached(skey)
    if summary_text is None and st.button(T("Write executive summary"), icon=":material/summarize:"):
        try:
            with st.spinner(T("Asking Claude...")):
                summary_text = statements.summarize(payload, API_KEY, model, lang)
            db.save_cached(skey, summary_text)
        except ai.AIUnavailable as e:
            st.error(str(e), icon=":material/error:")
    if summary_text:
        ai_panel(summary_text, T("Executive summary"), "statement",
                 T("Written by Claude from the figures extracted above. Check each figure against its cited page."))

    st.markdown("#### :material/forum: " + T("Ask about this report"))
    hist_key = "stmt_chat_" + info.sha256[:10]
    msgs = st.session_state.setdefault(hist_key, [])
    if msgs:
        st.button(T("Clear chat"), on_click=msgs.clear, icon=":material/delete_sweep:", type="tertiary",
                  key="stmt_clear")
    for m in msgs:
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
            if m.get("pages"):
                st.caption(T("Pages cited: {p}").format(p=", ".join(ui.num(p, "d") for p in m["pages"])))
    q = st.chat_input(T("e.g. What was the net profit and how did it change?"))
    if q:
        msgs.append({"role": "user", "content": q})
        try:
            with st.spinner(T("Asking Claude...")):
                text, cited = statements.ask(_subset_pdf(data, tuple(pages)), msgs, pages, API_KEY, model)
            msgs.append({"role": "assistant", "content": text, "pages": cited})
        except ai.AIUnavailable as e:
            msgs.pop()
            st.error(str(e), icon=":material/error:")
        st.rerun()
    show_payload(payload, T("Exactly what is sent to Claude for the summary (computed numbers only)"), "stmt")


# ============================================================ scenario simulator
def _sc_reset() -> None:
    st.session_state.pop("sc_explain", None)


def page_scenario():
    page_header(T("Scenario simulator"), ":material/science:",
                T("Describe a what-if in plain words. Claude turns it into price changes; Python does all the maths."))
    priced = valued[valued["ltp"].notna()] if not valued.empty else valued
    if priced.empty:
        empty_state(T("Add priced holdings first"),
                    T("The simulator needs at least one holding with a downloaded price."))
        return
    syms, secs = sorted(priced["symbol"]), sorted(priced["sector"].unique())

    by_sector = priced.groupby("sector")["market_value"].sum().sort_values(ascending=False)
    top_sector = next((x for x in by_sector.index if x != "Unassigned"), None)
    top_stock = priced.sort_values("market_value", ascending=False)["symbol"].iloc[0]
    presets = {"mkt-10": (T("Whole market -10%"), [("all", "", -10.0)]),
               "mkt-20": (T("Whole market -20%"), [("all", "", -20.0)]),
               "mkt+10": (T("Whole market +10%"), [("all", "", 10.0)]),
               "stock-25": (T("{x} -25%").format(x=top_stock), [("symbol", top_stock, -25.0)])}
    if top_sector:
        presets["sector-15"] = (T("{x} sector -15%").format(x=T(top_sector)), [("sector", top_sector, -15.0)])

    def _apply_preset() -> None:
        key = st.session_state.get("sc_preset")
        if key in presets:
            st.session_state["sc_rows"] = pd.DataFrame(presets[key][1], columns=["scope", "target", "pct"])
            st.session_state.pop("sc_editor", None)
            st.session_state.pop("sc_parse", None)
            _sc_reset()

    with st.container(border=True):
        st.pills(T("Quick scenarios"), list(presets), format_func=lambda k: presets[k][0], key="sc_preset",
                 on_change=_apply_preset, help=T("One click fills the price changes below. No API key needed."))
        text = st.text_area(T("Or describe your own"), key="sc_text",
                            placeholder=T("e.g. banks fall 15%, hydropower rises 10%, NABIL drops 25%"))
        if st.button(T("Convert with Claude"), type="primary", icon=":material/auto_awesome:",
                     disabled=not text.strip()):
            try:
                with st.spinner(T("Asking Claude...")):
                    out = scenario.parse_scenario(text, syms, secs, API_KEY, model)
                st.session_state["sc_rows"] = pd.DataFrame(out["shocks"], columns=["scope", "target", "pct"])
                st.session_state["sc_parse"] = out
                st.session_state.pop("sc_editor", None)
                _sc_reset()
            except ai.AIUnavailable as e:
                st.error(str(e), icon=":material/error:")
        out = st.session_state.get("sc_parse")
        if out and out["unmatched"]:
            st.warning(T("Not in your priced holdings, so ignored: {x}").format(x=", ".join(out["unmatched"])),
                       icon=":material/warning:")
        if out and out["note"]:
            st.caption(out["note"])

    st.header(T("Price changes"), icon=":material/tune:", anchor=False)
    st.caption(T("Check or edit these rows before anything is calculated (this works without an API key). "
                 "If rows overlap, the most specific wins: stock, then sector, then all."))
    rows = st.session_state.get("sc_rows", pd.DataFrame(columns=["scope", "target", "pct"]))
    edited = st.data_editor(
        rows, num_rows="dynamic", key="sc_editor", width="stretch", on_change=_sc_reset,
        column_config={
            "scope": st.column_config.SelectboxColumn(T("Applies to"), options=list(scenario.SCOPES), required=True),
            "target": st.column_config.SelectboxColumn(T("Stock or sector"), options=[""] + syms + secs),
            "pct": st.column_config.NumberColumn(T("Price change %"), min_value=-100, max_value=500, step=0.5,
                                                 required=True)})
    shocks, errors = scenario.validate(edited.to_dict("records"), syms, secs)
    for e in errors:
        st.warning(e, icon=":material/warning:")
    if not shocks:
        st.info(T("Add at least one price change to see the result."), icon=":material/info:")
        return

    res = scenario.apply(valued, shocks)
    s = res.summary
    if res.excluded:
        st.caption(T("Left out (no downloaded price): {x}").format(x=", ".join(res.excluded)))
    with st.grid(3, min_column_width=180, gap="small"):
        st.metric(T("Value now"), npr(s["value_before"]), border=True)
        st.metric(T("Value in this scenario"), npr(s["value_after"]), border=True,
                  delta=npr(s["value_change"], sign=True) + " (" + pct(s["value_change_pct"]) + ")")
        st.metric(T("Unrealized P/L in this scenario"), npr(s["unrealized_pl_after"], sign=True), border=True,
                  delta=npr(s["unrealized_pl_after"] - s["unrealized_pl_before"], sign=True))

    t = res.table.sort_values("value_change")
    with st.container(border=True):
        st.markdown("**" + T("Change in value by holding") + "**")
        fig = go.Figure(go.Bar(x=t["value_change"], y=t["symbol"], orientation="h",
                               marker_color=[GAIN if v >= 0 else LOSS for v in t["value_change"]],
                               customdata=[npr(v, sign=True) for v in t["value_change"]],
                               hovertemplate="%{y}: %{customdata}<extra></extra>"))
        show_chart(hbar_layout(fig, len(t)), T("Change in value by holding"))
    with st.container(border=True):
        st.markdown("**" + T("Weight before and after") + "**")
        w = res.table.sort_values("new_weight_pct")
        fig = go.Figure([go.Bar(name=T("Now"), x=w["weight_pct"], y=w["symbol"], orientation="h"),
                         go.Bar(name=T("Scenario"), x=w["new_weight_pct"], y=w["symbol"], orientation="h")])
        hbar_layout(fig, 2 * len(w)).update_layout(showlegend=True, barmode="group")
        fig.update_xaxes(showticklabels=True, ticksuffix="%")
        show_chart(fig, T("Weight before and after"))

    st.dataframe(styled_table(res.table, money={"ltp": 2, "new_ltp": 2, "market_value": 0, "new_value": 0},
                              signed={"value_change": 0, "unrealized_pl": 0, "new_unrealized_pl": 0},
                              pcts=["shock_pct"], shares=["weight_pct", "new_weight_pct"], units=["units"],
                              colored=["value_change", "new_unrealized_pl"]),
                 hide_index=True, width="stretch",
                 column_config={"symbol": T("Symbol"), "sector": T("Sector"), "units": T("Units"),
                                "ltp": T("LTP"), "shock_pct": T("Price change %"), "new_ltp": T("Scenario price"),
                                "market_value": T("Value now"), "new_value": T("Scenario value"),
                                "value_change": T("Change"), "unrealized_pl": T("Unrealized P/L"),
                                "new_unrealized_pl": T("Scenario unrealized P/L"), "weight_pct": T("Weight"),
                                "new_weight_pct": T("Scenario weight")})
    rb, ra = res.risk_before, res.risk_after
    st.markdown(T("**Rule-based risk:** {a} → {b} (score {x} → {y})").format(
        a=LEVEL_TEXT.get(rb["level"], rb["level"]), b=LEVEL_TEXT.get(ra["level"], ra["level"]),
        x=ui.num(rb["score"] or 0, "d"), y=ui.num(ra["score"] or 0, "d")))

    payload = scenario.explain_payload(res, shocks, st.session_state.get("sc_text", ""), data_info())
    if st.button(T("Explain with Claude"), icon=":material/auto_awesome:"):
        try:
            with st.spinner(T("Asking Claude...")):
                st.session_state["sc_explain"] = scenario.explain_scenario(
                    payload, API_KEY, model, "Nepali" if ui.ne else "English")
        except ai.AIUnavailable as e:
            st.error(str(e), icon=":material/error:")
    if st.session_state.get("sc_explain"):
        ai_panel(st.session_state["sc_explain"], T("What this scenario means"), "scenario",
                 T("Hypothetical scenario you chose, not a forecast. Written by Claude from the computed figures above."))
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p3")


# ============================================================ risk & rebalancing
def _rb_save(key: str) -> None:
    db.set_setting(key, st.session_state[key])
    st.session_state.pop("rb_explain", None)


def page_rebalance():
    page_header(T("Risk & rebalancing"), ":material/balance:",
                T("Python scores your risk and builds rule-based hypothetical rebalancing plans; Claude explains them. No trade is ever placed."))
    priced, excluded = rebalance.priced_holdings(valued)
    if priced.empty:
        empty_state(T("Add priced holdings first"),
                    T("Rebalancing needs at least one holding with a downloaded price."))
        return
    if excluded:
        st.warning(T("Left out (no downloaded price): {x}").format(x=", ".join(excluded)), icon=":material/warning:")

    horizons = {"Under 1 year": T("Under 1 year"), "1-3 years": T("1-3 years"), "3-5 years": T("3-5 years"),
                "5+ years": T("5+ years")}
    levels = {"Low": T("Low"), "Medium": T("Medium"), "High": T("High")}
    for k, d in (("rb_tolerance", "Medium"), ("rb_horizon", "3-5 years")):
        if k not in st.session_state:
            st.session_state[k] = db.get_setting(k, d)
    with st.container(border=True):
        with st.container(horizontal=True, gap="medium"):
            tolerance = st.segmented_control(T("Risk tolerance"), list(levels), key="rb_tolerance", required=True,
                                             format_func=levels.get, on_change=_rb_save, args=("rb_tolerance",))
            horizon = st.segmented_control(T("Time horizon"), list(horizons), key="rb_horizon", required=True,
                                           format_func=horizons.get, on_change=_rb_save, args=("rb_horizon",))
        lim = rebalance.profile_limits(tolerance, horizon)
        st.caption(T("Your limits: at most {a}% in one stock, {b}% in one sector, at least {n} holdings.").format(
            a=ui.num(lim["max_stock_pct"], "g"), b=ui.num(lim["max_sector_pct"], "g"), n=ui.num(lim["min_holdings"], "d")))

    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    score = rebalance.risk_score(valued, assessment, tolerance, horizon)
    current = rebalance.allocation_metrics(priced["symbol"], priced["sector"], priced["market_value"])
    g_col = m_col = st.grid(2, min_column_width=320, gap="medium")   # top-aligned: no re-centring jump
    with g_col, st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.markdown("**" + T("Risk score for your profile") + "**", width="content",
                        help=T("Rule-based score plus points for breaking your profile limits. Every point is listed below."))
            st.badge(LEVEL_TEXT.get(score["level"], score["level"]), color=LEVEL_BADGE.get(score["level"], "gray"))
        gauge(score["score"], height=180)
    with m_col, st.grid(2, min_column_width=180, gap="small"):
        st.metric(T("Rule-based score"), (ui.num(score["base_score"], "d") + "/" + ui.num(100, "d"))
                  if score["base_score"] is not None else "—", border=True, height="stretch")
        st.metric(T("Points for your profile"), "+" + ui.num(score["profile_points"], "d"), border=True, height="stretch")
        st.metric(T("Largest stock"), f"{current.get('largest_position', '—')} "
                  f"{pct(current.get('largest_position_pct'), sign=False)}", border=True, height="stretch")
        st.metric(T("Effective no. of holdings"), ui.num(current.get("effective_holdings") or 0, ".2f"), border=True,
                  height="stretch", help=T("1 ÷ sum of squared weights. Lower means more concentrated."))
    with st.expander(T("How the risk score is calculated"), icon=":material/calculate:"):
        comp = pd.DataFrame(score["components"])
        if not comp.empty:
            comp["value"] = comp["value"].astype(str)
            st.dataframe(comp[["rule", "value", "points"]], hide_index=True, width="stretch",
                         column_config={"rule": T("Rule"), "value": T("Your value"), "points": T("Points")})
        for f in assessment["flag_details"]:
            st.markdown(SEVERITY_BADGE[f["severity"]] + " " + f["text"])

    st.header(T("Hypothetical rebalancing"), icon=":material/tune:", anchor=False)
    names = {"cap": T("Cap to profile limits"), "equal": T("Equal weight"), "sector": T("Sector-balanced"),
             "custom": T("My own targets")}
    descr = {"cap": T("Trims stocks and sectors above your limits and spreads the excess over the rest."),
             "equal": T("Gives every priced holding the same weight."),
             "sector": T("Gives every sector the same weight, split by current weights inside each sector."),
             "custom": T("Start from the cap strategy and edit the target % yourself.")}
    with st.container(border=True):
        with st.container(horizontal=True, gap="medium"):
            strat = st.segmented_control(T("Strategy"), list(names), default="cap", required=True,
                                         format_func=names.get, key="rb_strategy")
            cash = st.number_input(T("Extra cash to invest (Rs.)"), min_value=0.0, value=0.0, step=1000.0,
                                   key="rb_cash")
        st.caption(descr[strat])
        comparison = rebalance.compare_strategies(valued, lim, cash)
        if strat == "custom":
            start = comparison["cap"]["targets"].round(2)
            edited = st.data_editor(pd.DataFrame({"symbol": start.index, "target_pct": start.values}),
                                    hide_index=True, disabled=["symbol"], key="rb_custom",
                                    column_config={"symbol": T("Symbol"),
                                                   "target_pct": st.column_config.NumberColumn(
                                                       T("Target %"), min_value=0.0, max_value=100.0, format="%.2f")})
            targets, errors = rebalance.validate_targets(edited.to_dict("records"), list(priced["symbol"]))
            for e in errors:
                st.error(e, icon=":material/error:")
            if errors:
                return
            plan = rebalance.plan_trades(valued, targets, cash)
            tr = plan.trades
            comparison["custom"] = {
                "targets": pd.Series(targets), "notes": [], "plan": plan,
                "metrics_after": rebalance.allocation_metrics(tr["symbol"], tr["sector"], tr["value_after"]),
                "breaches_after": rebalance.breaches(tr["symbol"], tr["sector"], tr["weight_after_pct"], lim)}
        sel = comparison[strat]
        plan = sel["plan"]
        for n in sel["notes"] + plan.warnings:
            st.warning(n, icon=":material/warning:")

    t = plan.trades
    with st.grid(2, min_column_width=380, gap="medium"):
        with st.container(border=True, height="stretch"):
            st.markdown("**" + T("Allocation by stock: now vs after hypothetical trades") + "**")
            w = t.sort_values("weight_pct")
            fig = go.Figure([go.Bar(name=T("Now"), x=w["weight_pct"], y=w["symbol"], orientation="h",
                                    marker_color=TK["neutral"]),
                             go.Bar(name=T("Target"), x=w["target_pct"], y=w["symbol"], orientation="h",
                                    marker_color=TK["categorical"][1]),
                             go.Bar(name=T("After trades"), x=w["weight_after_pct"], y=w["symbol"], orientation="h",
                                    marker_color=TK["categorical"][0])])
            fig.add_vline(x=lim["max_stock_pct"], line_dash="dot", annotation_text=T("Your limit"),
                          annotation_position="bottom right")
            fig.update_layout(barmode="group", height=max(240, 60 + 60 * len(w)), margin=dict(l=0, r=8, t=24, b=4),
                              legend=dict(orientation="h", y=1.08), xaxis_ticksuffix="%")
            show_chart(fig, T("Grouped bars of each stock's weight now, target and after hypothetical trades."))
        with st.container(border=True):
            st.markdown("**" + T("Allocation by sector") + "**")
            sec = t.groupby("sector")[["weight_pct", "weight_after_pct"]].sum().sort_values("weight_pct")
            fig = go.Figure([go.Bar(name=T("Now"), x=sec["weight_pct"], y=[T(s) for s in sec.index], orientation="h",
                                    marker_color=TK["neutral"]),
                             go.Bar(name=T("After trades"), x=sec["weight_after_pct"], y=[T(s) for s in sec.index],
                                    orientation="h", marker_color=TK["categorical"][0])])
            fig.add_vline(x=lim["max_sector_pct"], line_dash="dot", annotation_text=T("Your limit"),
                          annotation_position="bottom right")
            fig.update_layout(barmode="group", height=max(240, 60 + 60 * len(sec)), margin=dict(l=0, r=8, t=24, b=4),
                              legend=dict(orientation="h", y=1.08), xaxis_ticksuffix="%")
            show_chart(fig, T("Grouped bars of each sector's weight now and after hypothetical trades."))

    side = {"BUY": T("Buy"), "SELL": T("Sell"), "—": "—"}
    st.markdown("**" + T("Hypothetical trades and estimated costs") + "**")
    st.dataframe(styled_table(t[["symbol", "side", "trade_units", "ltp", "amount", "commission", "sebon_fee",
                                 "dp_charge", "fees", "weight_pct", "target_pct", "weight_after_pct", "flag"]],
                              money={"ltp": 2, "amount": 2, "commission": 2, "sebon_fee": 2, "dp_charge": 2,
                                     "fees": 2},
                              shares=["weight_pct", "target_pct", "weight_after_pct"], units=["trade_units"],
                              labels={"side": side}),
                 hide_index=True, width="stretch",
                 column_config={"symbol": T("Symbol"), "side": T("Action"), "trade_units": T("Units"),
                                "ltp": T("LTP"), "amount": T("Amount"), "commission": T("Broker commission"),
                                "sebon_fee": T("SEBON fee"), "dp_charge": T("DP charge"), "fees": T("Total fees"),
                                "weight_pct": T("Weight now"), "target_pct": T("Target %"),
                                "weight_after_pct": T("Weight after"), "flag": T("Check")})
    sm = plan.summary
    with st.grid(4, min_column_width=190, gap="small"):
        st.metric(T("Hypothetical sales"), npr(sm["sell_amount"]), border=True)
        st.metric(T("Hypothetical buys"), npr(sm["buy_amount"]), border=True)
        st.metric(T("Estimated fees"), npr(sm["total_fees"], 2), border=True)
        st.metric(T("Cash left over"), npr(sm["cash_left_over"], 2), border=True)
    with st.container(border=True):
        st.markdown("**:material/rule: " + T("Assumptions and limitations") + "**")
        for line in (T("Hypothetical illustration only. No trade is placed by this app."),
                     T("Capital gains tax on the hypothetical sales is NOT included. Selling at a profit would also incur tax."),
                     T("NEPSE normally requires orders of at least {n} units (smaller quantities use the odd-lot facility). Check the current rule with your broker.").format(n=ui.num(rebalance.MIN_LOT_UNITS, "d")),
                     T(fees.RATES_NOTE),
                     T("Strategies only reweight stocks you already hold; they are rules, not recommendations.")):
            st.markdown(f"- {line}")

    profile = {"risk_tolerance": tolerance, "time_horizon": horizon}
    payload = rebalance.explain_payload(profile, score, assessment, comparison, strat, data_info(), excluded)
    if st.button(T("Explain with Claude"), type="primary", icon=":material/auto_awesome:", key="rb_explain_btn"):
        try:
            with st.spinner(T("Asking Claude...")):
                st.session_state["rb_explain"] = rebalance.explain(payload, API_KEY, model,
                                                                   "Nepali" if ui.ne else "English")
        except ai.AIUnavailable as e:
            st.error(str(e), icon=":material/error:")
    if st.session_state.get("rb_explain"):
        ai_panel(st.session_state["rb_explain"], T("Strategy explanation"), "rebalance")
    report = rebalance.report_markdown(profile, score, assessment, comparison, strat, data_info(), excluded,
                                       st.session_state.get("rb_explain"),
                                       to_npt(datetime.now(timezone.utc).isoformat()))
    with st.container(border=True, horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        with st.container(gap="small"):
            st.markdown("**:material/description: " + T("Risk assessment report") + "**")
            st.caption(T("Profile, score breakdown, strategy comparison, hypothetical trades and fees, limitations{x}.").format(
                x=T(", and Claude's explanation") if st.session_state.get("rb_explain") else ""))
        st.download_button(T("Download risk report (.md)"), report.encode("utf-8"),
                           file_name=f"risk_report_{date.today().isoformat()}.md", mime="text/markdown",
                           icon=":material/download:", type="primary")
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p4")


# ============================================================ news sentiment
NEWS_COLORS = {"positive": GAIN, "negative": LOSS, "neutral": "#94A3B8"}
MAX_ANALYZE_PER_CLICK = 20   # caps Claude calls per click (4 batches of 5)


def _news_download(sources: list[str]) -> None:
    msgs = []
    with st.spinner(T("Downloading news (robots.txt is checked; about 1 second between requests)...")):
        for s in sources:
            try:
                r = news.fetch_source(s, db.has_article)
                saved = sum(db.add_article(a) for a in r.new)
            except sqlite3.Error as e:
                msgs.append((T("{s}: could not save articles ({e}).").format(s=s, e=e), ":material/error:"))
                continue
            if r.error:
                msgs.append((r.error, ":material/error:"))
            else:
                msgs.append((T("{s}: {n} new, {d} already saved.").format(s=s, n=ui.num(saved, "d"),
                                                                          d=ui.num(r.duplicates, "d")),
                             ":material/check_circle:"))
            if r.blocked:
                msgs.append((T("{s}: {n} articles skipped because robots.txt does not allow them.").format(
                    s=s, n=ui.num(len(r.blocked), "d")), ":material/block:"))
    st.session_state["news_msgs"] = msgs


def _news_manual_form() -> None:
    with st.expander(T("Add news manually (e.g. a NEPSE notice, or when download fails)"), icon=":material/edit_note:"):
        st.link_button(T("Open NEPSE notices"), news.NEPSE_NOTICES_URL, icon=":material/open_in_new:")
        with st.form("news_manual", clear_on_submit=True, border=False):
            title = st.text_input(T("Headline"))
            c = st.columns(3)
            source = c[0].text_input(T("Source"), value="NEPSE notice")
            url = c[1].text_input(T("Link (optional)"), placeholder="https://")
            when = c[2].date_input(T("Publication date"), value=date.today(), max_value=date.today())
            body = st.text_area(T("Article text (English or Nepali)"), height=150)
            if st.form_submit_button(T("Save article"), icon=":material/save:"):
                try:
                    a = news.manual_article(title, source, body, url, when.isoformat())
                except ValueError as e:
                    st.error(T(str(e)), icon=":material/error:")
                    return
                if db.add_article(a):
                    st.success(T("Article saved."), icon=":material/check_circle:")
                else:
                    st.info(T("This article is already saved."), icon=":material/info:")


def page_news():
    try:
        _page_news()
    except sqlite3.Error as e:
        st.error(T("The news page could not read or save its data ({e}). Try again, or restart the app.").format(e=e),
                 icon=":material/error:")


def _page_news():
    page_header(T("News sentiment"), ":material/newspaper:",
                T("Recent NEPSE news from ShareSansar and MeroLagani (or your own). Claude classifies the tone; Python matches it to your holdings."))
    st.caption(T(news.NOT_A_PREDICTION))
    with st.container(border=True, horizontal=True, vertical_alignment="bottom", gap="medium"):
        sources = st.multiselect(T("Sources"), list(news.SOURCES), default=list(news.SOURCES))
        if st.button(T("Download latest news"), icon=":material/download:", disabled=not sources):
            _news_download(sources)
    for msg, icon in st.session_state.get("news_msgs", []):
        st.caption(f"{msg}")
    _news_manual_form()

    arts = db.news_articles()
    if arts.empty:
        empty_state(T("No news saved yet"), T("Download the latest news or add an article manually."))
        return
    language = "Nepali" if ui.ne else "English"
    ids = list(arts["id"])
    results = news.cached_results(ids, db.get_cached, language, db.get_cached_many)
    pending = [i for i in ids if i not in results]
    if pending:
        n = min(len(pending), MAX_ANALYZE_PER_CLICK)
        calls = -(-n // news.BATCH_SIZE)
        st.info(T("{n} articles are not analysed yet. Analysing {k} now takes {c} Claude calls; saved results are never sent again.").format(
            n=ui.num(len(pending), "d"), k=ui.num(n, "d"), c=ui.num(calls, "d")), icon=":material/info:")
        if st.button(T("Analyse with Claude"), type="primary", icon=":material/auto_awesome:"):
            todo = arts[arts["id"].isin(pending[:n])].to_dict("records")
            known = set(prices["symbol"]) if not prices.empty else set()
            known |= set(valued["symbol"]) if not valued.empty else set()
            try:
                with st.spinner(T("Asking Claude...")):
                    stats = news.analyze(todo, db.get_cached, db.save_cached, known, SECTORS, API_KEY, model, language)
                flash(T("{a} analysed, {e} problems.").format(a=ui.num(stats["analyzed"], "d"),
                                                                 e=ui.num(len(stats["errors"]), "d")))
                st.session_state["news_errors"] = stats["errors"]
            except ai.AIUnavailable as e:
                st.error(str(e), icon=":material/error:")
            else:
                st.rerun()
    for e in st.session_state.get("news_errors", []):
        st.caption(":material/warning: " + e)

    frame = news.build_frame(arts, results)
    holdings = valued[["symbol", "sector"]] if not valued.empty else pd.DataFrame(columns=["symbol", "sector"])
    matches = news.match_holdings(frame, holdings, dict(zip(arts["id"], arts["body"])))

    dates = frame["date"].dropna()
    with st.container(border=True, horizontal=True, gap="small"):
        f_sym = st.multiselect(T("Company"), sorted(set(holdings["symbol"]) | {s for l in frame["symbols"] for s in l}))
        f_sec = st.multiselect(T("Sector"), sorted({s for l in frame["sectors"] for s in l}), format_func=T)
        f_sent = st.multiselect(T("Sentiment"), list(news.SENTIMENTS), format_func=lambda s: T(s.capitalize()))
        f_src = st.multiselect(T("Source"), sorted(frame["source"].unique()))
        rng = st.date_input(T("Dates"), value=(dates.min(), dates.max()) if not dates.empty else (),
                            key=f"news_dates_{len(frame)}", width=260)
    start, end = (rng if isinstance(rng, tuple) and len(rng) == 2 else (None, None))
    view = news.filter_frame(frame, f_sym, f_sec, f_sent, f_src, start, end, matches)
    st.caption(T("Showing {n} of {t} articles ({a} analysed).").format(
        n=ui.num(len(view), "d"), t=ui.num(len(frame), "d"), a=ui.num(int(frame["analyzed"].sum()), "d")))

    analysed = view[view["analyzed"]]
    counts = analysed["sentiment"].value_counts()
    n_an = len(analysed)
    share = lambda k: pct(counts.get(k, 0) / n_an * 100, sign=False) if n_an else None  # noqa: E731
    with st.grid(4, min_column_width=150, gap="small"):
        st.metric(T("Articles analysed"), ui.num(n_an, "d") + " / " + ui.num(len(view), "d"), border=True, height="stretch")
        st.metric(":material/trending_up: " + T("Positive"), ui.num(int(counts.get("positive", 0)), "d"), share("positive"),
                  delta_color="off", delta_arrow="off", border=True, height="stretch")
        st.metric(":material/trending_down: " + T("Negative"), ui.num(int(counts.get("negative", 0)), "d"), share("negative"),
                  delta_color="off", delta_arrow="off", border=True, height="stretch")
        st.metric(":material/trending_flat: " + T("Neutral"), ui.num(int(counts.get("neutral", 0)), "d"), share("neutral"),
                  delta_color="off", delta_arrow="off", border=True, height="stretch")
    daily = news.daily_counts(view)
    if not daily.empty:
        with st.grid(2, min_column_width=340, gap="medium"):
            with st.container(border=True, height="stretch"):
                st.markdown("**" + T("Sentiment by day") + "**")
                days = [ui.date(d) for d in daily["date"]]   # categorical axis: one bar per day, no clock times
                fig = go.Figure([go.Bar(name=T(s.capitalize()), x=days, y=daily[s],
                                        marker_color=NEWS_COLORS[s]) for s in news.SENTIMENTS])
                fig.update_layout(barmode="stack", height=280, margin=dict(l=0, r=8, t=8, b=4), bargap=0.45,
                                  legend=dict(orientation="h", y=1.1, traceorder="normal"))
                fig.update_xaxes(type="category")
                show_chart(fig, T("Stacked bars: number of positive, negative and neutral articles per day."))
            sec = view[view["analyzed"]].explode("sectors").dropna(subset=["sectors"])
            if not sec.empty:
                with st.container(border=True):
                    st.markdown("**" + T("Sentiment by sector") + "**")
                    c = (sec.groupby(["sectors", "sentiment"]).size().unstack(fill_value=0)
                         .reindex(columns=list(news.SENTIMENTS), fill_value=0))
                    fig = go.Figure([go.Bar(name=T(s.capitalize()), y=[T(x) for x in c.index], x=c[s],
                                            orientation="h", marker_color=NEWS_COLORS[s]) for s in news.SENTIMENTS])
                    fig.update_layout(barmode="stack", height=max(220, 60 + 34 * len(c)),
                                      margin=dict(l=0, r=8, t=8, b=4), bargap=0.45,
                                      legend=dict(orientation="h", y=1.1, traceorder="normal"))
                    show_chart(fig, T("Stacked bars: article sentiment counts per sector."))

    sent_label = {s: T(s.capitalize()) for s in news.SENTIMENTS}
    mine = matches[matches["id"].isin(view["id"])].merge(view, on="id")
    st.header(T("News about your holdings"), icon=":material/account_balance_wallet:", anchor=False)
    if mine.empty:
        st.caption(T("No article in this view mentions a stock you hold or its sector."))
    else:
        match_text = {"direct": T("Named in article"), "sector": T("Same sector")}
        cards = mine.sort_values(["match", "published_at"], ascending=[True, False]).drop_duplicates("id").head(6)
        with st.grid(3, min_column_width=280, gap="small"):
            for r in cards.itertuples():
                with st.container(border=True, height="stretch", gap="small"):
                    with st.container(horizontal=True, gap="small"):
                        if r.sentiment:
                            st.badge(sent_label[r.sentiment], color=SENTIMENT_BADGE[r.sentiment])
                        else:
                            st.badge(T("Not analysed"), color="gray")
                        held = sorted(set(mine.loc[mine["id"] == r.id, "symbol"]))
                        st.badge(", ".join(held) + " · " + match_text[r.match], icon=":material/account_balance_wallet:",
                                 color="blue")
                    st.markdown("**" + md_escape(r.title) + "**")
                    if r.summary:
                        st.caption(md_escape(r.summary))
                    when = ui.date(str(r.published_at)[:10]) if r.published_at else "—"
                    st.caption(f"{md_escape(r.source)} · {when}")
                    if r.url:
                        st.link_button(T("Read original"), r.url, icon=":material/open_in_new:", type="tertiary")
        m = mine.assign(match=mine["match"].map(match_text),
                        sentiment=mine["sentiment"].map(sent_label).fillna(T("Not analysed")))
        with st.expander(T("All matches as a table ({n})").format(n=ui.num(len(m), "d")), icon=":material/table_rows:"):
            st.dataframe(m[["symbol", "match", "date", "source", "title", "sentiment", "summary", "url"]],
                         hide_index=True, width="stretch",
                         column_config={"symbol": T("Symbol"), "match": T("Match"), "date": T("Date"),
                                        "source": T("Source"), "title": T("Headline"), "sentiment": T("Sentiment"),
                                        "summary": T("Summary"),
                                        "url": st.column_config.LinkColumn(T("Original"), display_text=T("Open"))})

    st.header(T("All articles"), icon=":material/list:", anchor=False)
    t = view.assign(sentiment=view["sentiment"].map(sent_label).fillna(T("Not analysed")),
                    confidence=view["confidence"].map(lambda c: T(c.capitalize()) if c else "—"),
                    symbols=view["symbols"].map(", ".join), sectors=view["sectors"].map(lambda l: ", ".join(T(x) for x in l)))
    st.dataframe(t[["published_at", "source", "title", "sentiment", "confidence", "summary", "reason",
                    "symbols", "sectors", "url"]], hide_index=True, width="stretch",
                 column_config={"published_at": T("Published"), "source": T("Source"), "title": T("Headline"),
                                "sentiment": T("Sentiment"), "confidence": T("Confidence"), "summary": T("Summary"),
                                "reason": T("Why this sentiment"), "symbols": T("Symbols"), "sectors": T("Sectors"),
                                "url": st.column_config.LinkColumn(T("Original"), display_text=T("Open"))})

    st.header(T("Daily market sentiment summary"), icon=":material/today:", anchor=False)
    days = sorted(daily["date"], reverse=True) if not daily.empty else []
    if not days:
        st.caption(T("Analyse some articles first."))
        return
    day = st.selectbox(T("Day"), days, format_func=ui.date)
    payload = news.daily_payload(day, view, matches, holdings)
    hit = db.get_cached(news.daily_key(payload, language))
    if hit:
        ai_panel(hit["text"], T("Daily market sentiment summary"), "newsday", T("Saved summary - no new Claude call."))
    elif st.button(T("Summarise this day with Claude"), icon=":material/auto_awesome:"):
        try:
            with st.spinner(T("Asking Claude...")):
                text, _ = news.daily_summary(payload, db.get_cached, db.save_cached, API_KEY, model, language)
            ai_panel(text, T("Daily market sentiment summary"), "newsday")
        except (ai.AIUnavailable, news.NewsError) as e:
            st.error(str(e), icon=":material/error:")
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p5")


# ============================================================ reports
def _csv(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8-sig")   # BOM so Excel shows Nepali text correctly


def page_reports():
    page_header(T("Reports"), ":material/summarize:",
                T("Download your portfolio as a report or as spreadsheets. Everything here is computed from your own data - no AI, nothing estimated."))
    if tx.empty:
        empty_state(T("Nothing to report yet"), T("Add transactions first."))
        return
    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    stamp = to_npt(datetime.now(timezone.utc).isoformat())
    today = date.today().isoformat()
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            with st.container(gap="small"):
                st.markdown("**:material/description: " + T("Portfolio report") + "**")
                st.caption(T("Summary, every holding, realized sales and the rule-based risk check, with the price source and date."))
            st.download_button(T("Download report (.md)"),
                               reports.portfolio_report(summary, valued, res.realized, assessment, data_info(), stamp).encode("utf-8"),
                               file_name=f"portfolio_report_{today}.md", mime="text/markdown",
                               icon=":material/download:", type="primary")
        verified_badge()
        with st.grid(4, min_column_width=160, gap="small"):
            st.metric(T("Portfolio value"), npr(summary["market_value"]), border=True)
            st.metric(T("Total profit / loss"), npr(summary["total_pl"], sign=True), border=True)
            st.metric(T("Holdings"), ui.num(summary["holdings_count"], "d"), border=True)
            st.metric(T("Risk score"), (ui.num(assessment["score"], "d") + "/" + ui.num(100, "d"))
                      if assessment["score"] is not None else "—", border=True)

    with st.container(border=True):
        st.markdown("**:material/table_view: " + T("Spreadsheets (CSV)") + "**")
        st.caption(T("Open in Excel or Google Sheets."))
        with st.container(horizontal=True, gap="small"):
            exports = [(T("Holdings"), valued, "holdings"), (T("Realized sales"), res.realized, "realized_sales"),
                       (T("Dividends"), res.dividends, "dividends"),
                       (T("Transactions"), tx.drop(columns=["id"], errors="ignore"), "transactions")]
            for label, df, name in exports:
                st.download_button(label, _csv(df), file_name=f"{name}_{today}.csv", mime="text/csv",
                                   icon=":material/download:", disabled=df is None or df.empty, key=f"csv_{name}")

    with st.container(border=True, horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        with st.container(gap="small"):
            st.markdown("**:material/balance: " + T("Risk assessment report") + "**")
            st.caption(T("Made on Risk & rebalancing for the profile and strategy you choose there."))
        st.page_link(PAGE_REB, label=T("Open Risk & rebalancing"), icon=":material/arrow_forward:")


# ============================================================ settings
def _pref(widget_key: str, setting: str, state_key: str | None = None) -> None:
    """Save a Settings widget to the database (and mirror it into a non-widget session key)."""
    v = st.session_state[widget_key]
    db.set_setting(setting, v if isinstance(v, str) else ("1" if v is True else "0" if v is False else str(v)))
    if state_key:
        st.session_state[state_key] = v


def _set_api_key() -> None:
    st.session_state["api_key_value"] = st.session_state["set_api_key"]   # session only, never saved


def page_settings():
    page_header(T("Settings"), ":material/settings:",
                T("Preferences are saved on this computer. The API key is kept only for this browser session."),
                show_prices=False)
    left, right = st.columns(2, gap="medium")
    with left:
        with st.container(border=True):
            st.markdown("**:material/translate: " + T("Language") + "**")
            st.segmented_control("Language / भाषा", list(i18n.LANGS), format_func=i18n.LANGS.get, required=True,
                                 default=st.session_state["lang"], key="set_lang",
                                 on_change=_pref, args=("set_lang", "lang", "lang"))
            st.caption(T("Numbers switch to Nepali digits with Nepali grouping (रु. १२,३४,५६७)."))
        with st.container(border=True):
            st.markdown("**:material/key: " + T("Claude API") + "**")
            st.text_input(T("API key"), type="password", key="set_api_key", value=st.session_state["api_key_value"],
                          placeholder=T("uses ANTHROPIC_API_KEY if blank"), on_change=_set_api_key)
            if API_KEY:
                st.badge(T("API key found: {src}").format(src=KEY_SOURCES[KEY_SOURCE]), icon=":material/check:",
                         color="green")
            else:
                st.badge(T("No API key found. AI features are off; everything else works."),
                         icon=":material/warning:", color="orange")
            st.text_input(T("Model"), value=st.session_state["model_value"], key="set_model",
                          on_change=_pref, args=("set_model", "model", "model_value"))
            st.caption(T("Claude only receives the computed figures shown at the bottom of each AI page."))
    with right:
        with st.container(border=True):
            st.markdown("**:material/balance: " + T("Default risk profile") + "**")
            st.caption(T("Used by Risk & rebalancing. You can still change it there."))
            levels = {"Low": T("Low"), "Medium": T("Medium"), "High": T("High")}
            horizons = {"Under 1 year": T("Under 1 year"), "1-3 years": T("1-3 years"), "3-5 years": T("3-5 years"),
                        "5+ years": T("5+ years")}
            st.segmented_control(T("Risk tolerance"), list(levels), format_func=levels.get, required=True,
                                 default=db.get_setting("rb_tolerance", "Medium"), key="set_tol",
                                 on_change=_pref, args=("set_tol", "rb_tolerance", "rb_tolerance"))
            st.segmented_control(T("Time horizon"), list(horizons), format_func=horizons.get, required=True,
                                 default=db.get_setting("rb_horizon", "3-5 years"), key="set_hor",
                                 on_change=_pref, args=("set_hor", "rb_horizon", "rb_horizon"))
        with st.container(border=True):
            st.markdown("**:material/monitoring: " + T("Market data") + "**")
            st.toggle(T("Download prices automatically when the app opens"),
                      value=db.get_setting("auto_refresh", "1") == "1", key="set_auto",
                      on_change=_pref, args=("set_auto", "auto_refresh"),
                      help=T("Only when prices could have changed: during trading hours, or if the saved prices are from before the last close."))
            price_status()
        with st.container(border=True):
            st.markdown("**:material/contrast: " + T("Appearance") + "**")
            st.caption(T("Light or dark: open the ⋮ menu at the top right → Settings → Theme. By default the app follows your system."))
    with st.container(border=True):
        st.markdown("**:material/info: " + T("About this app") + "**")
        st.caption(T("Prices come only from ShareSansar / MeroLagani downloads and are never estimated. All numbers are computed in Python; Claude only explains them and never recommends buying or selling a specific stock."))
        st.caption(T("Educational analysis, not investment advice."))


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
PAGE_ADV = st.Page(page_advisor, title=T("AI advisor"), icon=":material/forum:", url_path="advisor")
PAGE_SCEN = st.Page(page_scenario, title=T("Scenario simulator"), icon=":material/science:", url_path="scenario")
PAGE_REB = st.Page(page_rebalance, title=T("Risk & rebalancing"), icon=":material/balance:", url_path="rebalance")
PAGE_NEWS = st.Page(page_news, title=T("News sentiment"), icon=":material/newspaper:", url_path="news")
PAGE_STMT = st.Page(page_statements, title=T("Financial statements"), icon=":material/description:", url_path="statements")

PAGE_SET = st.Page(page_settings, title=T("Settings"), icon=":material/settings:", url_path="settings")
PAGE_REP = st.Page(page_reports, title=T("Reports"), icon=":material/summarize:", url_path="reports")

with st.sidebar:   # footer under the market card; page objects exist only from here on
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.caption((":material/check_circle: " + T("AI ready")) if API_KEY else (":material/key_off: " + T("AI off - no API key")),
                   width="content")
        st.page_link(PAGE_SET, label=T("Settings"), icon=":material/settings:")
    st.caption(T("Educational analysis, not investment advice."))

st.navigation({T("Overview"): [PAGE_DASH],
               T("Portfolio management"): [PAGE_HOLD, PAGE_TX, PAGE_WATCH],
               T("Market intelligence"): [PAGE_HIST, PAGE_NEWS],
               T("AI intelligence"): [PAGE_AI, PAGE_ADV],
               T("Risk management"): [PAGE_REB, PAGE_SCEN],
               T("Research and reports"): [PAGE_STMT, PAGE_REP],
               T("Settings"): [PAGE_SET]}, expanded=True).run()
