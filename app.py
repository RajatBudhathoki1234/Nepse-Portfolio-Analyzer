"""NEPSE Portfolio Insights - Streamlit dashboard.

Run:  streamlit run app.py

All visible text goes through T() (English / Nepali, see nepse/i18n.py) and all numbers through
npr()/pct()/fmt_units(), which keep Nepali digit grouping and switch to Devanagari digits in Nepali.
"""
from __future__ import annotations

import inspect
import json
import math
from functools import partial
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
from nepse import advisor, ai, breakdown, design, fees, history, i18n, insights, market, meroshare, news, portfolio, rebalance, reports, risk, scenario, statements, tax  # noqa: E402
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
                   layout="wide", initial_sidebar_state=240,
                   menu_items={"Get help": None, "Report a bug": None,
                               "About": "NEPSE Portfolio Insights - educational analysis, not investment advice."})

# ---- design system: page colours/fonts in .streamlit/config.toml, the rest in nepse/design.py.
# Gain / loss colours follow the active appearance. They are never the only signal: every value
# also carries a +/- sign or an arrow, and P/L bars sit either side of zero.
MODE = st.context.theme.type or "light"
TK = design.tokens(MODE)
GAIN, LOSS = TK["gain"], TK["loss"]
ICONS = design.ICONS
st.logo(str(APP_DIR / "assets" / f"logo_{'dark' if MODE == 'dark' else 'light'}.svg"), size="large",
        icon_image=str(APP_DIR / "assets" / "icon.svg"))
# Scoped CSS on public hooks only (`.st-key-<key>` classes of keyed containers): card surfaces for
# containers made with card(), the app bar rule, the violet rule that marks AI-written panels,
# tabular figures, a visible keyboard focus ring and reduced motion.
st.html(f"""<style>
:root {{ --np-surface: {TK['surface']}; --np-surface2: {TK['surface2']}; --np-border: {TK['border']};
        --np-muted: {TK['muted']}; --np-accent: {TK['accent']}; --np-ai: {TK['ai']}; }}
body {{ font-variant-numeric: tabular-nums; }}
[class*="st-key-card_"], [class*="st-key-aipanel_"] {{ background: var(--np-surface); }}
[class*="st-key-card_"] [class*="st-key-card_"] {{ background: var(--np-surface2); }}
[class*="st-key-aipanel_"] {{ border-left: 3px solid var(--np-ai) !important; }}
[class*="st-key-card_stepcurrent_"] {{ border-color: var(--np-accent) !important; }}
.st-key-appbar {{ border-bottom: 1px solid var(--np-border); padding-bottom: 0.45rem; padding-right: 2.25rem; }}
[data-testid="stSidebarHeader"] img {{ height: 2.25rem; max-width: 100%; }}
/* KPI row: 5 across on desktop, 3 + 2 on laptops/tablets, 2 + 2 + 1 (last card full width) on phones */
.st-key-kpis {{ display: grid !important; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 0.6rem; }}
.st-key-kpis [data-testid="stMetricValue"] {{ font-size: clamp(18px, 1.55vw, 24px); }}
.st-key-kpis [data-testid="stMetricValue"] div {{ overflow: visible; text-overflow: clip; }}
@media (max-width: 1100px) {{ .st-key-kpis {{ grid-template-columns: repeat(6, minmax(0, 1fr)); }}
  .st-key-kpis > div {{ grid-column: span 2; }} .st-key-kpis > div:nth-child(n+4) {{ grid-column: span 3; }} }}
@media (max-width: 640px) {{ .st-key-kpis {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  .st-key-kpis > div, .st-key-kpis > div:nth-child(n+4) {{ grid-column: span 1; }}
  .st-key-kpis > div:last-child {{ grid-column: span 2; }}
  .st-key-kpis [data-testid="stMetricValue"] {{ font-size: 18px; }} }}
[class*="st-key-kpirow_"] {{ display: grid !important; gap: 0.6rem;
  grid-template-columns: repeat(auto-fit, minmax({design.KPI_MIN_PX}px, 1fr)); }}
[class*="st-key-kpirow_"] [data-testid="stMetricValue"] div {{ overflow: visible; text-overflow: clip; }}
@media (min-width: 641px) {{ .st-key-kpirow_detail {{ grid-template-columns: repeat(4, minmax(0, 1fr)); }} }}
@media (max-width: 640px) {{ [class*="st-key-kpirow_"] {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
  [class*="st-key-kpirow_"] [data-testid="stMetricValue"] {{ font-size: 18px; }}
  .st-key-appbar_desc {{ display: none; }} }}
.st-key-appbar h1 {{ letter-spacing: -0.015em; padding: 0; }}
.st-key-appbar h1 span[data-testid="stIconMaterial"] {{ color: var(--np-accent); }}
.st-key-kpis [class*="st-key-card_"] {{ padding: 0.7rem 0.85rem; }}
[class*="st-key-card_"] h2 {{ padding-top: 0.1rem; padding-bottom: 0.1rem; }}
/* Streamlit's top bar: transparent and click-through except its own buttons, so the app bar can sit higher */
[data-testid="stHeader"] {{ background: transparent; }}
[data-testid="stHeader"], [data-testid="stHeader"] * {{ pointer-events: none !important; }}
[data-testid="stHeader"] button, [data-testid="stHeader"] a {{ pointer-events: auto !important; }}
[data-testid="stMainBlockContainer"] {{ padding-top: 1.1rem; }}
body:has([data-testid="stExpandSidebarButton"]) [data-testid="stMainBlockContainer"] {{ padding-top: 3.25rem; }}
@media (min-width: 1024px) {{ [data-testid="stMainBlockContainer"] {{ padding-left: 1.75rem; padding-right: 1.75rem; max-width: 1680px; }} }}
:focus-visible {{ outline: 2px solid var(--np-accent) !important; outline-offset: 2px; }}
{'button[kind^="primary"], button[kind^="primary"] p, button[kind^="primary"] span { color: #0B1120 !important; }'
 if MODE == "dark" else ""}
@media (prefers-reduced-motion: reduce) {{
  *, *::before, *::after {{ animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; }} }}
</style>""")

_CARD_N = [0]   # module globals reset on every rerun, so card keys are stable for a given page


def card(key: str | None = None, **kw):
    """A bordered surface card. All cards share one look (surface colour via the `st-key-card_*` hook)."""
    if key is None:
        _CARD_N[0] += 1
        key = f"{_CARD_N[0]}"
    return st.container(border=True, key=key if key.startswith("aipanel_") else f"card_{key}", **kw)


def kpi(label: str, value, delta=None, *, height="stretch", **kw) -> None:
    """A metric on a card surface (replaces st.metric(border=True) so every KPI looks the same)."""
    with card(height=height):
        st.metric(label, value, delta, **kw)


def gloss_help(term: str) -> str:
    """Tooltip for a jargon term: its glossary meaning plus where the full glossary is."""
    return ui.gloss(term) + " " + T("All terms: Glossary, at the top of every page.")


def kpi_row(name: str):
    """A row of kpi() cards on one responsive CSS grid (.st-key-kpirow_*): as many per row as fit at
    >= design.KPI_MIN_PX each - all in one row on desktop, two per row on phones."""
    return st.container(key=f"kpirow_{name}", horizontal=True, gap="small")


def seg(*args, **kw):
    """st.segmented_control that wraps onto a second line on narrow screens instead of clipping."""
    kw.setdefault("wrap", True)
    return st.segmented_control(*args, **kw)


def card_head(title: str, icon: str | None = None):
    """Card title row: heading on the left; returns the row so callers can add actions on the right."""
    row = st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute", gap="small")
    with row:
        st.header(title, icon=icon, anchor=False, width="content")
    return row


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
    for c in colored or []:         # gains/losses never by colour alone: sign + arrow
        fmt[c] = lambda x, base=fmt.get(c, str): design.with_arrow(base(x), x)
    # The grid draws any missing cell as a faint "None" whatever the Styler says, so a formatted column
    # that has gaps is sent as its display text ("—" for missing). Columns without gaps stay numeric
    # (correct sorting); table() right-aligns the text ones.
    text_cols = [c for c in fmt if c in df.columns and df[c].isna().any()]
    orig = df
    if text_cols:
        df = df.copy()
        for c in text_cols:
            df[c] = [fmt[c](x) if not (x is None or (isinstance(x, float) and math.isnan(x))) else "—"
                     for x in df[c]]
    sty = df.style.format({c: f for c, f in fmt.items() if c not in text_cols}, na_rep="—")
    if colored:   # colour from the real numbers (some columns may now hold display text)
        sty = sty.apply(lambda col: [pl_style(v) for v in orig[col.name]], subset=colored)
    sty.np_text_cols = text_cols
    return sty


def table(sty, column_config: dict | None = None, **kw):
    """st.dataframe for a styled_table(): numbers that had to become text stay right-aligned."""
    cfg = dict(column_config or {})
    for c in getattr(sty, "np_text_cols", []):
        cur = cfg.get(c)
        if isinstance(cur, dict):
            cfg[c] = {"width": design.TEXT_NUMBER_COL_PX, **cur, "alignment": "right"}
        else:
            cfg[c] = st.column_config.TextColumn(cur or c, alignment="right", width=design.TEXT_NUMBER_COL_PX)
    return st.dataframe(sty, column_config=cfg, **kw)


def date_col(label: str, with_time: bool = False):
    """Date column with a fixed width: the grid sizes columns before the web font loads and clipped the
    last character ('2025-10-1')."""
    return st.column_config.Column(label, width=design.DATETIME_COL_PX if with_time else design.DATE_COL_PX)


def num_text_col(label: str, help: str | None = None):
    """A column of numbers already formatted as text (lakh grouping / Nepali digits): right-aligned."""
    return st.column_config.TextColumn(label, alignment="right", help=help)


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
    with card(key=f"aipanel_{key}"):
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
                    with card(height="stretch"):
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


def ai_error(e: Exception, key: str) -> None:
    """A Claude failure in plain words (insights.ai_error_kind), what to do next, and the raw message only
    on request. Nothing is saved when a call fails."""
    kind = insights.ai_error_kind(str(e))
    st.error(T(insights.AI_ERROR_HINTS[kind]), title=T("Claude couldn't answer"), icon=ICONS["error"])
    with st.container(horizontal=True, gap="small", vertical_alignment="center"):
        if kind in ("no_key", "auth", "credit"):
            st.page_link(PAGE_SET, label=T("Open Settings"), icon=ICONS["settings"])
        with st.popover(T("Technical details"), type="tertiary", icon=ICONS["info"], key=f"aierr_{key}"):
            st.code(str(e)[:800], language=None, wrap_lines=True)


def ai_off_notice(full: bool = True) -> None:
    """Shown on AI features when no Claude API key is found. Full: a card whose one action opens Settings.
    Inline: one caption next to a disabled AI button."""
    if API_KEY:
        return
    if not full:
        st.caption(ICONS["key_off"] + " " + T("AI is off - add a Claude API key in Settings to use this button. Everything else here works without it."))
        return
    with card(key="aioff", horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        with st.container(gap="xxsmall"):
            st.markdown(f"{ICONS['key_off']} **" + T("AI is off - no Claude API key") + "**")
            st.caption(T("Figures computed from your data still work. To get Claude's explanation, add a key in Settings; it is kept only for this browser session."))
        if st.button(T("Add an API key"), icon=ICONS["key"], type="primary", key="aioff_go"):
            st.switch_page(PAGE_SET)


def ai_send_note(button: str, what: str | None = None) -> None:
    """Under every AI button: nothing leaves the computer until it is pressed, and what is sent then."""
    st.caption(ICONS["lock"] + " " + T("Nothing is sent to Claude until you press **{b}**.").format(b=button) + " "
               + (what or T("Then only the computed figures under \"Exactly what is sent to Claude\" are sent - never your database.")))


def content_legend() -> None:
    """Key for the two kinds of content on AI pages."""
    with st.container(horizontal=True, gap="small", vertical_alignment="center"):
        verified_badge()
        st.caption(T("calculated in Python from your trades and downloaded prices"), width="content")
        st.badge(T("AI interpretation"), icon=ICONS["ai"], color="violet")
        st.caption(T("Claude's reading of those figures - check it against them"), width="content")


def disclaimer() -> None:
    st.caption(ICONS["info"] + " " + T("Educational analysis, not investment advice."))


def advisor_reply(text: str, i: int) -> None:
    """An advisor answer laid out by kind: figures Claude quoted from your data, then its interpretation
    (violet AI panel). Text without the two blocks is shown as interpretation, never as data."""
    parts = design.split_advisor_reply(text)
    if parts["lead"]:
        st.markdown(parts["lead"])
    if parts["data"]:
        with st.container(gap="xxsmall"):
            st.badge(T("From your data"), icon=":material/database:", color="blue",
                     help=T("Figures Claude quoted from the computed data sent with your question. Compare them with the verified figures above."))
            st.markdown(parts["data"])
    with card(key=f"aipanel_adv{i}"):
        st.badge(T("AI interpretation"), icon=ICONS["ai"], color="violet")
        st.markdown(parts["interpretation"] or "—")
    if parts["footer"]:
        st.caption(ICONS["info"] + " " + T(parts["footer"]))


def verified_badge() -> None:
    st.badge(T("Computed from your data"), icon=":material/verified:", color="green")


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
        x=d["weight_pct"], y=[(names or {}).get(v, v) for v in d[label]], orientation="h", marker_color=TK["accent"],
        text=[pct(w, sign=False) for w in d["weight_pct"]], textposition="outside", cliponaxis=False,
        customdata=[npr(v) for v in d["market_value"]],
        hovertemplate="<b>%{y}</b><br>%{customdata}<br>%{text}<extra></extra>"))
    fig.update_xaxes(range=[0, float(d["weight_pct"].max()) * 1.25])
    return hbar_layout(fig, len(d))


def pl_chart(priced: pd.DataFrame):
    """Unrealized P/L per holding: losses left of zero, gains right, signed labels on every bar."""
    d = priced.sort_values("unrealized_pl")
    vals = d["unrealized_pl"]
    # Short % labels keep bars readable on phones; the rupee amount is in the tooltip.
    fig = go.Figure(go.Bar(
        x=vals, y=d["symbol"], orientation="h", text=[pct(p) for p in d["unrealized_pct"]], textposition="outside",
        cliponaxis=False, marker_color=[GAIN if v >= 0 else LOSS for v in vals],
        customdata=[npr(v, sign=True) for v in vals],
        hovertemplate="<b>%{y}</b><br>%{customdata} (%{text})<extra></extra>"))
    lo, hi = float(min(vals.min(), 0)), float(max(vals.max(), 0))
    span = max(abs(lo), abs(hi)) or 1.0
    fig.update_xaxes(range=[lo - (span * 0.45 if lo < 0 else 0), hi + (span * 0.45 if hi > 0 else 0)],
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


def _download_symbol(sym: str, days: int) -> bool:
    """Download and save one symbol's daily history. Shows the problem and returns False if it fails."""
    try:
        with st.spinner(T("Downloading {sym} history from MeroLagani...").format(sym=sym)):
            h = market.fetch_history(sym, int(days))
    except market.MarketDataError as e:
        st.error(str(e) + ". " + T("Showing saved history, if any."), icon=ICONS["error"])
        return False
    if h.empty:
        st.warning(T("Source returned no history for this symbol."), icon=ICONS["warning"])
        return False
    db.save_history(sym, h, "MeroLagani")
    return True


@st.cache_data(show_spinner=False, max_entries=8)
def _load_state(db_path: str, version: tuple, cgt_override: tuple = ()):  # noqa: ARG001 - cache keys
    """Portfolio state, recomputed only when the database changes (see PortfolioDB.data_version)
    or the CGT override from Settings changes (passed in, so no settings query here)."""
    tx = db.transactions()
    res = portfolio.compute_positions(tx, dict(cgt_override))   # own CGT rates from Settings, if any
    prices = db.latest_prices()
    sectors = db.sectors()
    valued = portfolio.value_holdings(res.holdings, prices, sectors, res.dividends)
    summary = portfolio.summarize(valued, res.realized, res.dividends)
    return tx, res, prices, valued, summary


def db_version() -> tuple:
    """Cache key for data read from the DB: which connection object (a code reload opens a new one,
    whose counters restart at zero) plus its write counters."""
    return (id(db), *db.data_version())


def cgt_rates() -> dict:
    """The optional CGT override from Settings ({} = the dated rates in nepse/tax.py). Read from the
    database once per session, like the model; the Settings callbacks keep it in sync."""
    if "cgt_override" not in st.session_state:
        st.session_state["cgt_override"] = tax.overrides_from_settings(db.get_setting)
    return dict(st.session_state["cgt_override"])


def load_state():
    return _load_state(str(db.path), db_version(), tuple(sorted(cgt_rates().items())))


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

SESSION = market.trading_session()
SESSION_TEXT = {"session": T("In trading hours"), "before": T("Before trading hours"),
                "after": T("After trading hours"), "weekend": T("Market closed today (Fri/Sat)")}


def _refresh_clicked() -> None:
    """Header Refresh button callback: runs before the script, so the page loads the new prices."""
    st.session_state.pop("price_error", None)
    refresh_prices()


tx, res, prices, valued, summary = load_state()
SYMBOL_OPTIONS = sorted(set(prices["symbol"] if not prices.empty else [])
                        | set(tx["symbol"] if not tx.empty else []))
LTP = prices.set_index("symbol")["ltp"].to_dict() if not prices.empty else {}
SECTOR_NAMES = {s: T(s) for s in SECTORS}


# ============================================================ shared page pieces
def page_header(title: str, icon: str, subtitle: str, show_prices: bool = True, status: str | None = None) -> None:
    """App bar shown on every page: title, market session, price freshness and source (market date
    reported by the source + download time), Refresh and the glossary - one compact block.
    `status` (Dashboard) replaces the static subtitle with one computed sentence in full-contrast text."""
    d = data_info()
    with st.container(key="appbar", gap="xxsmall"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute",
                          gap="small"):
            st.title(title, icon=icon, anchor=False, width="content")
            with st.container(horizontal=True, vertical_alignment="center", gap="small", width="content"):
                st.badge(T("Market open") if SESSION["open"] else T("Market closed"),
                         icon=":material/radio_button_checked:" if SESSION["open"] else ":material/do_not_disturb_on:",
                         color="green" if SESSION["open"] else "gray",
                         help=T("{state} · {t} Nepal time").format(state=SESSION_TEXT[SESSION["reason"]],
                                                                  t=ui.digits(SESSION["npt"].strftime("%H:%M")))
                         + ". " + T("From the regular schedule (Sun-Thu, 11:00-15:00). Public holidays are not known to the app."))
                if "source" not in d:
                    st.badge(T("No prices yet"), icon=":material/cloud_off:", color="orange")
                elif d["is_stale"]:
                    st.badge(T("Stale prices"), icon=":material/schedule:", color="orange")
                else:
                    st.badge(T("Prices up to date"), icon=":material/check_circle:", color="green")
                st.button(T("Refresh prices"), icon=":material/refresh:", key="hdr_refresh", type="secondary",
                          on_click=_refresh_clicked, help=T("Download the latest prices (ShareSansar, MeroLagani as backup)."))
                with st.popover(T("Glossary"), icon=":material/help:", type="tertiary"):
                    # one Markdown block, not one element per term: this popover is built on every page run
                    st.markdown("\n\n".join(f"**{term}** - {meaning}" for term, meaning in ui.glossary.items()))
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute",
                          gap="small"):
            if status:
                st.markdown(ICONS["insight"] + " " + status, width="content")
            else:   # static page description: hidden on phones (CSS) to save ~40 px above the content
                with st.container(key="appbar_desc", width="content"):
                    st.caption(subtitle, width="content")
            if "source" in d:
                line = T("{src} · market date **{md}** · downloaded {dl}").format(
                    src=d["source"], md=market_date_text(d), dl=d["downloaded_at"])
                if d["is_stale"]:
                    line += " · " + T("refresh before relying on these")
                st.caption(":material/database: " + line, width="content")
            else:
                st.caption(T("Values show cost only. Use **Refresh prices** to download today's prices."), width="content")
    if st.session_state.get("price_error"):
        if "source" in d:
            body = T("Your last saved prices (market date {md}) are still shown; nothing was changed. This is usually a short problem with the price website or your internet connection.").format(md=market_date_text(d))
        else:
            body = T("No prices are saved yet, so values show \"—\" until a download works. This is usually a short problem with the price website or your internet connection.")
        st.error(body, title=T("Couldn't download new prices"), icon=ICONS["error"])
        with st.container(horizontal=True, gap="small", vertical_alignment="center"):
            st.button(T("Try again"), icon=ICONS["refresh"], type="primary", key="hdr_retry", on_click=_refresh_clicked)
            with st.popover(T("Technical details"), type="tertiary", icon=ICONS["info"], key="price_err_details"):
                st.code(st.session_state["price_error"][:800], language=None, wrap_lines=True)
    if res.errors:
        st.error("\n".join(f"- {e}" for e in res.errors), title=T("Check your transactions"),
                 icon=":material/error:")
    # With no price list at all, prices_missing() explains it on the page; this warning is for symbols the
    # downloaded list does not contain (usually a spelling problem).
    if show_prices and summary["unpriced_symbols"] and not prices.empty:
        st.warning(T("No price found for: {syms}. These are excluded from market value and P/L totals (we never guess a price). Check the symbol spelling.").format(
            syms=", ".join(summary["unpriced_symbols"])), icon=":material/warning:")


def price_status() -> None:
    """Price source / market date / download time (Settings page)."""
    d = data_info()
    if "source" in d:
        st.caption(T("{src} · market date **{md}** · downloaded {dl}").format(
            src=d["source"], md=market_date_text(d), dl=d["downloaded_at"]))
    else:
        st.caption(T("Values show cost only. Use **Refresh prices** to download today's prices."))


def empty_state(title: str, body: str, icon: str = ICONS["empty"], action: tuple | None = None,
                key: str = "empty") -> bool:
    """'Nothing here yet' panel: icon + title, why it is empty, and at most ONE primary next step.

    action = (kind, label, icon, target):
      ("page", ..., st.Page)  -> switch to that page
      ("call", ..., callable) -> run it as the button's callback
      ("button", ..., None)   -> return True on click, so the caller can do the work inline (with a spinner)
    """
    clicked = False
    with card(key=key, horizontal_alignment="center", gap="small"):
        st.header(title, icon=icon, anchor=False, width="content")
        st.caption(body, text_alignment="center")
        if action:
            kind, label, a_icon, target = action
            if kind == "call":
                st.button(label, icon=a_icon, type="primary", key=f"{key}_go", on_click=target)
            else:
                clicked = st.button(label, icon=a_icon, type="primary", key=f"{key}_go")
                if clicked and kind == "page":
                    st.switch_page(target)
    return clicked


def holdings_next_step() -> tuple:
    """The one thing to do when a page needs (priced) holdings: get started, add a trade, or download prices."""
    if tx.empty:
        return ("page", T("Open the get-started guide"), ICONS["next"], PAGE_DASH)
    if valued.empty:
        return ("page", T("Add a trade"), ICONS["add"], PAGE_TX)
    return ("call", T("Refresh prices"), ICONS["refresh"], _refresh_clicked)


def no_priced_holdings() -> bool:
    """True when you hold shares but none of them has a downloaded price (values are unknown, not zero)."""
    return not valued.empty and valued["market_value"].notna().sum() == 0


def prices_missing() -> None:
    """Shown instead of zeros when none of the holdings has a downloaded price. One action: Refresh prices."""
    with card(key="pricesmissing", horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        with st.container(gap="xxsmall"):
            title = T("No prices downloaded yet") if prices.empty else T("No price found for any of your holdings")
            st.markdown(f"{ICONS['prices']} **{title}**")
            st.caption(T("Value, unrealized profit/loss and today's change need downloaded prices, so they show \"—\" - never a guess. What you invested, realized profit and dividends are shown."))
        st.button(T("Refresh prices"), icon=ICONS["refresh"], type="primary", key="pm_refresh", on_click=_refresh_clicked)


def _step_head(n: int, state: str, title: str) -> None:
    """Step number + state badge (words and icon, never colour alone) + step title."""
    badge = {"done": (T("Done"), "green", ICONS["done"]),
             "current": (T("Do this now"), "blue", ICONS["next"]),
             "todo": (T("Next"), "gray", None)}[state]
    st.badge(T("Step {n}").format(n=ui.num(n, "d")) + " · " + badge[0], color=badge[1], icon=badge[2])
    st.markdown("**" + title + "**")


def get_started() -> None:
    """First-run guide on the Dashboard while there are no transactions. Each step is marked done /
    current / to do (insights.onboarding_steps); only the current step's button is primary. The card
    disappears as soon as a trade exists."""
    steps = {s["key"]: s["state"] for s in insights.onboarding_steps(not prices.empty, not tx.empty)}
    done, total = insights.onboarding_progress([{"state": v} for v in steps.values()])
    kind = lambda key: "primary" if steps[key] == "current" else "secondary"  # noqa: E731
    with card(key="getstarted"):
        with card_head(T("Get started"), ":material/rocket_launch:"):
            st.badge(T("{d} of {n} done").format(d=ui.num(done, "d"), n=ui.num(total, "d")), color="blue")
        st.caption(T("Three steps to see your whole portfolio in one place: value, profit/loss, dividends and a risk check. Your trades stay on this computer."))
        with st.grid(3, min_column_width=230, gap="small"):
            with card(key=f"step{steps['prices']}_prices", height="stretch"):
                _step_head(1, steps["prices"], T("Download today's prices"))
                if steps["prices"] == "done":
                    st.caption(T("{n} prices saved from {src} (market date {d}).").format(
                        n=ui.num(len(prices), "d"), src=data_info().get("source", ""), d=market_date_text(data_info())))
                else:
                    st.caption(T("Free end-of-day prices from ShareSansar (MeroLagani as backup). Takes a few seconds."))
                    st.button(T("Refresh prices"), icon=ICONS["refresh"], type=kind("prices"), key="gs_refresh",
                              on_click=_refresh_clicked)
            with card(key=f"step{steps['trades']}_trades", height="stretch"):
                _step_head(2, steps["trades"], T("Add your trades"))
                st.caption(T("Try the made-up sample portfolio, import your MeroShare history, or type a trade."))
                if SAMPLE_TX.exists() and st.button(T("Load sample trades"), icon=ICONS["sample"], type=kind("trades"),
                                                    key="gs_sample", help=T("Made-up trades for the demo, marked SAMPLE.")):
                    _import_csv(pd.read_csv(SAMPLE_TX))
                with st.container(horizontal=True, gap="small", vertical_alignment="center"):
                    if st.button(T("Import from MeroShare"), icon=ICONS["import"], type="tertiary", key="gs_import"):
                        st.session_state["tx_open_import"] = True
                        st.switch_page(PAGE_TX)
                    st.page_link(PAGE_TX, label=T("Type a trade"), icon=":material/edit:")
            with card(key=f"step{steps['dashboard']}_dashboard", height="stretch"):
                _step_head(3, steps["dashboard"], T("Read your dashboard"))
                st.caption(T("Value, profit/loss, dividends, tax estimate and the risk check appear here as soon as you have trades. This guide then disappears."))


# ============================================================ dashboard
def portfolio_value_history() -> tuple[history.ValueHistory, list[str]]:
    traded = sorted(set(tx.loc[tx["side"] != "DIVIDEND", "symbol"])) if not tx.empty else []
    return cached_value_history(tx, saved_closes(traded)), traded


SPARK_DAYS = 60
SPANS = {"1M": 30, "3M": 91, "6M": 182, "1Y": 365, "ALL": None}


def spark(vh: history.ValueHistory, col: str) -> list | None:
    """Last SPARK_DAYS saved trading days of one value-history column (real closes only), or None."""
    if vh.daily.empty or col not in vh.daily:
        return None
    vals = vh.daily[col].tail(SPARK_DAYS).round(2).tolist()
    return vals if len(vals) >= 5 else None


def donut_chart(df: pd.DataFrame, label: str, top: int = 6):
    """Allocation donut: the `top` largest slices, the rest grouped as 'Others' (neutral grey)."""
    d = df.sort_values("market_value", ascending=False)
    if len(d) > top + 1:
        rest = d.iloc[top:]
        d = pd.concat([d.iloc[:top], pd.DataFrame({label: [T("Others")], "market_value": [rest["market_value"].sum()],
                                                    "weight_pct": [rest["weight_pct"].sum()]})])
    colors = [TK["categorical"][i % 8] for i in range(len(d))]
    if str(d[label].iloc[-1]) == T("Others"):
        colors[-1] = TK["neutral"]
    fig = go.Figure(go.Pie(
        labels=d[label], values=d["market_value"], hole=0.64, sort=False, direction="clockwise",
        marker=dict(colors=colors, line=dict(color=TK["surface"], width=2)), textinfo="none",
        customdata=[[npr(v), pct(w, sign=False)] for v, w in zip(d["market_value"], d["weight_pct"])],
        hovertemplate="<b>%{label}</b><br>%{customdata[0]}<br>%{customdata[1]}<extra></extra>"))
    fig.update_layout(height=230, margin=dict(l=0, r=0, t=4, b=4), showlegend=True,
                      legend=dict(orientation="v", x=1.0, xanchor="left", y=0.5, yanchor="middle", font=dict(size=11)),
                      annotations=[dict(text=f"<b>{ui.num(len(df), 'd')}</b><br>{T('holdings')}", x=0.5, y=0.5,
                                        showarrow=False, font=dict(size=13, color=TK["text"]))])
    return fig


def value_chart(d: pd.DataFrame, height: int = 300):
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=d["date"], y=d["cost"], name=T("Invested (cost)"), mode="lines",
                             line=dict(width=1.6, dash="dot", color=TK["muted"]),
                             customdata=[npr(v) for v in d["cost"]],
                             hovertemplate="%{customdata}<extra>" + T("Invested (cost)") + "</extra>"))
    fig.add_trace(go.Scatter(x=d["date"], y=d["market_value"], name=T("Market value"), mode="lines",
                             line=dict(width=2.4, color=TK["accent"]), fill="tonexty",
                             fillcolor="rgba(56,189,248,0.10)" if MODE == "dark" else "rgba(3,105,161,0.08)",
                             customdata=[npr(v) for v in d["market_value"]],
                             hovertemplate="%{customdata}<extra>" + T("Market value") + "</extra>"))
    fig.update_layout(height=height, margin=dict(l=0, r=8, t=8, b=0), hovermode="x unified",
                      legend=dict(orientation="h", y=1.06, x=0))
    rs_axis(fig, list(d["cost"]) + list(d["market_value"]))
    return fig


def _performance_card(vh: history.ValueHistory, traded: list[str], priced: pd.DataFrame) -> None:
    has_hist = not vh.daily.empty
    with card(key="perf", height="stretch"):
        head = card_head(T("Performance"), ":material/show_chart:")
        views = {"value": T("Value over time"), "pl": T("P/L by holding")}
        with head:
            view = seg(T("Chart"), list(views), format_func=views.get, required=True,
                                        default="value" if has_hist else "pl", key="dash_view",
                                        label_visibility="collapsed")
        if view == "pl":
            if priced.empty:
                st.caption(T("Charts appear once prices are downloaded."))
                return
            show_chart(pl_chart(priced), alt=T("Unrealized profit or loss in rupees for each holding"))
            note = T("Unrealized profit / loss of each holding at the latest downloaded price, vs its FIFO cost.")
            if not has_hist:
                note += " " + T("Value over time needs saved daily prices - download them under Value over time.")
            st.caption(note)
            return
        if not has_hist:
            with st.container(horizontal_alignment="center", gap="small"):
                st.space("medium")
                st.markdown("**" + T("No saved daily prices yet") + "**", text_alignment="center")
                st.caption(T("Download daily closing prices for your stocks to see how your portfolio value has changed. Nothing is estimated."),
                           text_alignment="center")
                if st.button(T("Download price history"), icon=":material/cloud_download:", key="vh_dl_all",
                             type="primary"):
                    download_history(traded)
                    st.rerun()
                st.space("medium")
            return
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute", gap="small"):
            with st.container(horizontal=True, gap="small", width="content"):
                for label, days in ((T("1W"), 7), (T("1M"), 30), (T("3M"), 91)):
                    ch = history.period_change(vh.daily, days)
                    if ch is None:
                        st.badge(f"{label} —", color="gray", help=T("Not enough saved history for this period yet."))
                        continue
                    v = ch["profit_change"]
                    st.badge(f"{label} {npr(v, sign=True)}", color="green" if v > 0 else "red" if v < 0 else "gray",
                             icon=":material/arrow_upward:" if v > 0 else ":material/arrow_downward:" if v < 0 else None,
                             help=T("Change in your total profit/loss since {d}. New money you put in doesn't count as profit; market value changed by {v} over the same time.").format(
                                 d=ui.date(ch["then_date"]), v=npr(ch["value_change"], sign=True)))
            span = seg(T("Range"), list(SPANS), default="6M", required=True, key="vh_span",
                                        label_visibility="collapsed",
                                        format_func={"1M": T("1M"), "3M": T("3M"), "6M": T("6M"), "1Y": T("1Y"),
                                                     "ALL": T("All")}.get)
        d = vh.daily.assign(date=pd.to_datetime(vh.daily["date"]))
        if SPANS[span]:
            d = d[d["date"] >= d["date"].max() - timedelta(days=SPANS[span])]
        show_chart(value_chart(d), alt=T("Market value of your holdings and what they cost, day by day"), zoom=True)
        notes = []
        if vh.skipped_days:
            notes.append(T("{n} day(s) left out because a stock you held had no saved price for them.").format(
                n=ui.num(vh.skipped_days, "d")))
        if vh.missing_symbols:
            notes.append(T("No saved history yet for: {syms}.").format(syms=", ".join(vh.missing_symbols)))
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.caption(" ".join(notes + [T("Built only from saved daily closing prices - never estimated.")]))
            if vh.missing_symbols and st.button(T("Download missing history"), icon=":material/cloud_download:",
                                                key="vh_dl_missing", type="tertiary"):
                download_history(vh.missing_symbols)
                st.rerun()


def _stat(label: str, value: str, help: str | None = None) -> None:
    with st.container(gap="xxsmall"):
        st.caption(label, help=help)
        st.markdown(f"**{value}**")


def risk_rules_text() -> str:
    t = risk.THRESHOLDS
    return T("one stock above {a}%, one sector above {b}%, fewer than {n} holdings, a holding down more than {l}%, yearly volatility above {v}%, a fall from peak beyond {d}%").format(
        a=ui.num(t["max_single_stock_pct"], "g"), b=ui.num(t["max_sector_pct"], "g"), n=ui.num(t["min_holdings"], "d"),
        l=ui.num(abs(t["big_loss_pct"]), "g"), v=ui.num(t["high_volatility_pct"], "g"),
        d=ui.num(abs(t["deep_drawdown_pct"]), "g"))


def risk_score_block(score, level: str, label: str, help: str | None = None) -> None:
    """Compact score: number + level badge + thin 0-100 meter (replaces the big gauge)."""
    with st.container(horizontal=True, vertical_alignment="bottom", horizontal_alignment="distribute", gap="small"):
        st.metric(label, (ui.num(score, "d") + " / " + ui.num(100, "d")) if score is not None else "—", help=help,
                  width="content")
        st.badge(LEVEL_TEXT.get(level, level), color=LEVEL_BADGE.get(level, "gray"), icon=":material/shield:")
    show_chart(design.risk_meter(score, MODE),
               alt=T("Risk score gauge: {x} out of 100").format(x="—" if score is None else ui.num(score, "d")))


def _risk_card(assessment: dict) -> None:
    m = assessment["metrics"]
    with card(key="risk", height="stretch"):
        card_head(T("Portfolio risk"), ":material/shield:")
        risk_score_block(assessment["score"], assessment["level"], T("Rule-based risk score"),
                         help=T("From fixed rules, not AI: {rules}.").format(rules=risk_rules_text()))
        with st.grid(2, min_column_width=120, gap="small"):
            _stat(T("Largest stock"), f"{m.get('largest_position')} · {pct(m.get('largest_position_pct'), sign=False)}"
                  if m.get("largest_position") else "—")
            top_sec = m.get("top_sector")
            _stat(T("Top sector"), f"{SECTOR_NAMES.get(top_sec, top_sec)} · {pct(m.get('top_sector_pct'), sign=False)}"
                  if top_sec else "—")
            eff = m.get("effective_holdings")
            _stat(T("Effective no. of holdings"), ui.num(eff, ".1f") if eff is not None else "—",
                  help=T("1 ÷ sum of squared weights. Lower means more concentrated."))
            _stat(T("Holdings"), ui.num(summary["holdings_count"], "d"))
        flags = sorted(assessment["flag_details"], key=lambda f: -f["points"])
        if flags:
            for f in flags[:2]:
                st.markdown(f"{SEVERITY_BADGE[f['severity']]} {f['text']}")
        else:
            st.caption(":material/check_circle: " + T("No rule-based risk flags."))
        with st.container(horizontal=True, gap="small"):
            more = f" (+{ui.num(len(flags) - 2, 'd')})" if len(flags) > 2 else ""
            st.page_link(PAGE_REB, label=T("Risk & rebalancing") + more, icon=":material/balance:")
            st.page_link(PAGE_SCEN, label=T("Scenario simulator"), icon=":material/science:")


def _movers(ranked: dict) -> None:
    with card(key="movers", height="stretch"):
        card_head(T("Leaders and laggards"), ":material/leaderboard:")
        for title, key in ((T("Best performers"), "best_by_return_pct"), (T("Weakest performers"), "worst_by_return_pct")):
            st.caption(title)
            rows = ranked[key]
            if not rows:
                st.caption("—")
            for r in rows:
                v = r["unrealized_pct"]
                tone = "green" if v > 0 else "red" if v < 0 else "gray"
                arrow = ":material/arrow_upward:" if v > 0 else ":material/arrow_downward:" if v < 0 else ""
                with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center",
                                  gap="small"):
                    st.markdown(f"**{r['symbol']}** :gray[{pct(r['weight_pct'], sign=False)}]", width="content")
                    st.markdown(f":{tone}[{arrow} **{pct(v)}**] :gray[{npr(r['unrealized_pl'], sign=True)}]",
                                width="content")


def _insights_card() -> None:
    with card(key="insights", height="stretch"):
        with card_head(T("Key insights"), ":material/lightbulb:"):
            verified_badge()
        for icon, text in insights.headline(summary, valued, ui=ui):
            st.markdown(f"{icon} {text}")
        if st.session_state.get("ai_text"):
            sections, _ = design.split_ai_sections(st.session_state["ai_text"])
            first = next((b for h, b in sections if b), "")
            if first:
                with card(key="aipanel_dash"):
                    st.badge(T("AI interpretation"), icon=":material/auto_awesome:", color="violet")
                    st.caption(first[:280] + ("…" if len(first) > 280 else ""))
        st.page_link(PAGE_AI, label=T("AI insights"), icon=":material/auto_awesome:")


def _news_card() -> None:
    with card(key="news", height="stretch"):
        with card_head(T("Market news"), ":material/newspaper:"):
            st.page_link(PAGE_NEWS, label=T("All"), icon=":material/arrow_forward:")
        try:
            arts = db.news_articles().head(4)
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


def _recent_card() -> None:
    with card(key="recent", height="stretch"):
        with card_head(T("Recent transactions"), ":material/receipt_long:"):
            st.page_link(PAGE_TX, label=T("All"), icon=":material/arrow_forward:")
        # A compact list instead of a 5-column table: nothing is clipped in a one-third-width card or on phones.
        for r in tx.sort_values(["trade_date", "id"], ascending=False).head(6).itertuples():
            if r.side == "DIVIDEND":
                detail = npr(r.amount, 2)
            else:
                detail = T("{n} units").format(n=fmt_units(r.units))
                if r.side != "BONUS":        # bonus shares have no price: never 'Rs. 0.00'
                    detail += " " + T("at {p}").format(p=npr(r.price, 2))
            with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center",
                              gap="small"):
                st.markdown(f"**{r.symbol}** · {SIDE_LABEL[r.side]}  \n:gray[{detail}]", width="content")
                st.caption(ui.date(r.trade_date), width="content")


def page_dashboard():
    k = assessment = status = None
    if not valued.empty:     # computed once, before the header, and reused below
        k = portfolio.kpi_figures(summary, valued, tx)
        assessment = risk.assess(valued, st.session_state.get("hist_stats"))
        status = insights.dashboard_status(summary, k["total_return_pct"], len(assessment["flag_details"]), ui=ui)
    page_header(T("Dashboard"), ":material/dashboard:", T("Your whole portfolio at a glance."), status=status)
    if tx.empty:
        get_started()
        return
    if valued.empty:
        empty_state(T("You don't hold any shares right now"),
                    T("Your realized profit and dividends are on Holdings & P/L. Record a new buy to start again."),
                    ICONS["empty"], ("page", T("Open Holdings & P/L"), ICONS["next"], PAGE_HOLD), key="dash_empty")
        return

    s = summary
    vh, traded = portfolio_value_history()
    spark_help = " " + T("Line: last {n} saved trading days.").format(n=ui.num(SPARK_DAYS, "d"))
    sp_value, sp_cost = spark(vh, "market_value"), spark(vh, "cost")
    unknown = no_priced_holdings()          # value / unrealized / today are unknown, not Rs. 0
    if unknown:
        prices_missing()

    # Row 1 - five KPI cards (sparklines only from saved real closes)
    with st.container(key="kpis", horizontal=True, gap="small"):   # CSS grid: 5 / 3+2 / 2+2+1
        kpi(T("Portfolio value"), "—" if unknown else npr(s["market_value"]),
            pct(s["unrealized_pct"]) if s["unrealized_pl"] and not unknown else None,
            delta_description=T("vs cost"), chart_data=sp_value, chart_type="area",
            help=T("Holdings at the latest downloaded prices. Stocks without a price are left out.")
            + (spark_help if sp_value else ""))
        kpi(T("Invested"), npr(s["invested_cost"]),
            T("{n} holdings").format(n=ui.num(s["holdings_count"], "d")), delta_color="off", delta_arrow="off",
            chart_data=sp_cost, chart_type="line",
            help=T("Invested in current holdings") + ": " + T("What the shares you hold now cost, including fees (FIFO).")
            + (spark_help if sp_cost else ""))
        # sales with a profit: show what is left after the estimated tax - but without any price the
        # card must keep saying it is realized + dividends only (the after-tax figure stays in the help)
        if s["estimated_cgt"] > 0 and not unknown:
            pl_delta = T("After est. CGT {x}").format(x=npr(s["total_pl_after_est_cgt"], sign=True))
        else:
            pl_delta = T("Realized + dividends only") if unknown else T("Unrealized {x}").format(x=npr(s["unrealized_pl"], sign=True))
        kpi(T("Total profit / loss"), npr(s["total_pl"], sign=True), pl_delta,
            delta_color="off", delta_arrow="off",
            help=T("Unrealized {u} + realized {r} + dividends {d}, after fees and before tax. Estimated capital gains tax on sales: {x}; after it: {n}.").format(
                u="—" if unknown else npr(s["unrealized_pl"], sign=True), r=npr(s["realized_pl"], sign=True),
                d=npr(s["dividends_received"]), x=npr(s["estimated_cgt"]), n=npr(s["total_pl_after_est_cgt"], sign=True)))
        kpi(T("Total return"), pct(k["total_return_pct"]) if k["total_return_pct"] is not None else "—",
            T("Realized + dividends only") if unknown else T("on {x} put in").format(x=npr(k["money_in"])),
            delta_color="off", delta_arrow="off",
            help=T("Total profit / loss ÷ everything you paid for shares you bought (price × units + fees). Not annualised."))
        kpi(T("Today's change"), "—" if unknown else npr(s["day_change"], sign=True),
            pct(k["day_change_pct"]) if k["day_change_pct"] is not None and not unknown else None,
            help=T("Change in value of your priced holdings since the previous close reported by the price source."))

    # Row 2 - performance (65%) and risk overview (35%)
    priced = valued[valued["market_value"].notna()]
    left, right = st.columns([65, 35], gap="small")
    with left:
        _performance_card(vh, traded, priced)
    with right:
        _risk_card(assessment)

    if not priced.empty:   # with no priced holding, prices_missing() above already says what to do
        # Row 3 - composition
        with st.grid(3, min_column_width=300, gap="small"):
            with card(key="alloc_stock", height="stretch"):
                card_head(T("Allocation by stock"), ":material/donut_large:")
                show_chart(donut_chart(priced, "symbol"), alt=T("Share of portfolio value by stock"))
            with card(key="alloc_sector", height="stretch"):
                card_head(T("Allocation by sector"), ":material/category:")
                sec = priced.groupby("sector", as_index=False)[["market_value", "weight_pct"]].sum()
                show_chart(allocation_chart(sec, "sector", SECTOR_NAMES), alt=T("Share of portfolio value by sector"))
            _movers(advisor.rankings(valued, 3))

    # Row 4 - intelligence
    with st.grid(3, min_column_width=300, gap="small"):
        _insights_card()
        _news_card()
        _recent_card()


# ============================================================ transactions
TERM_LABEL = {"short": T("Short term"), "long": T("Long term")}


def rate_text(r: float) -> str:
    return ui.digits(f"{r * 100:.4g}%")


def show_breakdown(b, key: str) -> None:
    """Itemised BUY/SELL figures, the CGT per purchase lot, and the formulas (nepse/breakdown.py)."""
    fmt = {"money": lambda x: npr(x, 2), "signed": lambda x: npr(x, 2, sign=True), "pct": pct}
    rows = []
    for ln in b.lines:
        v = fmt[ln.kind](ln.value)
        rows.append({"item": f"**{ln.label}**" if ln.total else ln.label, "value": f"**{v}**" if ln.total else v})
    st.table(pd.DataFrame(rows), hide_index=True, hide_header=True, border="horizontal",
             alt=T("Buy breakdown") if b.side == "BUY" else T("Sell breakdown"))
    if b.side == "SELL" and b.lots is not None and not b.lots.empty:
        st.markdown("**" + T("CGT by purchase lot") + "** " + T("(estimate)"))
        lots = b.lots.drop(columns=["tx_id", "symbol"]).assign(rate=[rate_text(r) for r in b.lots["rate"]])
        table(styled_table(lots, money={"cost": 2, "proceeds": 2, "est_cgt": 2}, signed={"lot_pl": 2},
                           units=["units", "holding_days"], dates=["buy_date", "sell_date"],
                           labels={"term": TERM_LABEL}),
              hide_index=True, alt=T("Capital gains tax for each purchase lot sold"), key=f"lots_{key}",
              column_config={"buy_date": date_col(T("Bought")), "sell_date": date_col(T("Sold")),
                             "units": T("Units"), "cost": T("Cost"), "proceeds": T("Share of proceeds"),
                             "holding_days": T("Days held"), "term": T("Holding"), "rate": T("Rate"),
                             "lot_pl": T("Profit / loss"), "est_cgt": T("Est. CGT")})
    with st.expander(T("View calculation breakdown"), icon=":material/calculate:", key=f"steps_{key}"):
        st.markdown("\n".join(f"{i}. {step}" for i, step in enumerate(b.steps, 1)))
        for note in b.notes:
            st.caption(note)
        if b.side == "SELL":
            st.caption(T("Short term = held 365 days or less, long term = held more than 365 days. The rates depend on the sale date (see Settings). No CGT when the sale as a whole makes a loss or breaks even.")
                       + " " + T(tax.CGT_NOTE))
        st.caption(T(fees.RATES_NOTE))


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
                               bool(s.get(_tk("auto"), True)), ui=ui, rates=cgt_rates())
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
    side = seg(T("What happened?"), ["BUY", "SELL", "BONUS"], default="BUY", required=True,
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

    p = insights.trade_preview(tx, side, sym, trade_date, units, price, typed_fees, auto, ui=ui, rates=cgt_rates())
    with card():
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
                    st.metric(T("Profit before tax"), npr(p.sale_pl, sign=True), width="content",
                              help=T("FIFO: your earliest shares are treated as sold first."))
                    st.metric(T("Est. CGT"), npr(p.sale_cgt, 2), width="content", help=T(tax.CGT_NOTE))
                    st.metric(T("Net realized P/L"), npr(p.sale_net_pl, sign=True), width="content",
                              help=T("Profit before tax minus the estimated CGT."))
            if p.breakdown is not None:
                show_breakdown(p.breakdown, "preview")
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


def tx_display(df: pd.DataFrame) -> pd.DataFrame:
    """Display copy of transaction rows: dividends and bonus shares have no trade price or fee, and only
    dividends have an amount - those cells show "—", never Rs. 0.00. The stored data is unchanged."""
    out = df.copy()
    if "notes" in out:
        out["notes"] = out["notes"].fillna("")
    no_price = out["side"].isin(["DIVIDEND", "BONUS"])
    out["price"] = out["price"].astype(float).mask(no_price)
    out["fees"] = out["fees"].astype(float).mask(no_price & (out["fees"].fillna(0) == 0))
    out["amount"] = pd.to_numeric(out["amount"], errors="coerce").mask(out["side"] != "DIVIDEND")
    return out


def _transactions_table() -> None:
    with card():
        st.header(T("All transactions"), anchor=False)
        if tx.empty:
            empty_state(T("No transactions yet"),
                        T("Add one above, import your MeroShare history on Import / export, or load the sample data there."),
                        ":material/receipt_long:", key="tx_empty")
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
        shown = tx_display(shown)
        # Attach calculated tax by transaction ID, without changing saved records.
        sales = res.realized.set_index("tx_id")
        shown["est_cgt"] = shown["id"].map(sales["est_cgt"])
        shown["net_realized_pl"] = shown["id"].map(sales["net_realized_pl"])
        # Notes is wide and comes last, so the CGT columns are visible without scrolling sideways.
        shown = shown[[c for c in shown.columns if c != "notes"] + ["notes"]]
        st.caption(T("Showing {a} of {b} · select a row to see its breakdown or delete it").format(
            a=ui.num(len(shown), "d"), b=ui.num(len(tx), "d")))
        event = table(
            styled_table(shown, money={"price": 2, "fees": 2, "amount": 2, "est_cgt": 2},
                         signed={"net_realized_pl": 2}, units=["units"],
                         dates=["trade_date"], labels={"side": SIDE_LABEL}),
            hide_index=True, alt=T("Recorded transactions, newest first"), key="tx_table",
            on_select="rerun", selection_mode="single-row",
            column_config={
                "id": st.column_config.NumberColumn(T("ID"), width="small"),
                "trade_date": date_col(T("Date")), "symbol": T("Symbol"), "side": T("Type"), "units": T("Units"),
                "price": T("Price"), "fees": T("Fees"), "amount": T("Dividend"), "notes": T("Notes"),
                "est_cgt": T("Est. CGT"), "net_realized_pl": T("Net realized P/L"),
            })
        picked = [i for i in (event.selection.rows if event else []) if i < len(shown)]
        if st.button(T("Delete selected"), icon=":material/delete:", disabled=not picked):
            confirm_delete(shown.iloc[picked[0]].to_dict())
    if picked:
        _saved_breakdown(tx[tx["id"] == int(shown.iloc[picked[0]]["id"])].iloc[0].to_dict())


def _saved_breakdown(row: dict) -> None:
    """Breakdown card for the transaction selected in the table (stored values, not the display copy)."""
    with card(key="tx_breakdown"):
        card_head(T("{what} {sym} on {d}").format(what=SIDE_LABEL[row["side"]], sym=row["symbol"],
                                                  d=ui.date(row["trade_date"])), ":material/receipt:")
        b = breakdown.for_transaction(row, res.realized, res.sale_lots, ui=ui)
        if b is None:
            st.caption({"BONUS": T("Bonus shares are added at Rs. 0 cost - there are no fees or tax to break down."),
                        "DIVIDEND": T("Dividends are recorded as the cash credited after tax - there is nothing to break down.")}
                       .get(row["side"], T("This sale was ignored because more units were sold than held, so there is no breakdown.")))
            return
        show_breakdown(b, "saved")


def page_transactions():
    page_header(T("Transactions"), ":material/receipt_long:",
                T("Record trades, bonus shares and cash dividends. Everything is stored on this computer."),
                show_prices=False)
    tab_labels = [":material/swap_horiz: " + T("Add trade"), ":material/payments: " + T("Record dividend"),
                  ":material/upload_file: " + T("Import / export"), ":material/category: " + T("Sectors")]
    # "Import from MeroShare" on the get-started card opens the Import tab directly.
    t_trade, t_div, t_io, t_sec = st.tabs(
        tab_labels, default=tab_labels[2] if st.session_state.pop("tx_open_import", False) else None)
    with t_trade, card(key="addtrade"):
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
    with t_div, card(key="adddiv"):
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
                st.download_button(T("Export CSV"), lambda d=tx: d.drop(columns=["id"]).to_csv(index=False),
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
# Most important first (what it is worth, how it is doing, how big it is), so phones see them without scrolling.
HOLD_COLUMNS = {
    "symbol": st.column_config.Column(T("Symbol"), pinned=True),
    "market_value": T("Value"), "unrealized_pl": T("Unrealized P/L"), "unrealized_pct": T("Unrealized %"),
    "weight_pct": st.column_config.ProgressColumn(T("Weight"), format="%.1f%%", min_value=0, max_value=100,
                                                  help=gloss_help("Weight")),
    "units": T("Units"), "avg_cost": T("Avg cost"),
    "ltp": st.column_config.Column(T("LTP"), help=gloss_help("LTP")),
    "cost_basis": T("Cost"),
    "dividends": st.column_config.Column(T("Dividends"), help=T("Cash credited after tax")),
    "sector": T("Sector"),
    "first_buy": date_col(T("First buy")),
}


def _stock_detail(sym: str) -> None:
    d = insights.position_detail(sym, tx, res, valued)
    h = d["holding"] or {}
    with card():
        with st.container(horizontal=True, vertical_alignment="center", gap="small"):
            st.header(sym, icon=":material/query_stats:", anchor=False, width="content")
            if h.get("sector"):
                st.badge(SECTOR_NAMES.get(h["sector"], h["sector"]), color="gray")
            st.page_link(PAGE_HIST, label=T("Price history"), icon=":material/candlestick_chart:",
                         query_params={"symbol": sym})
            st.page_link(PAGE_WATCH, label=T("Watchlist"), icon=":material/visibility:")
        with kpi_row("detail"):
            kpi(T("Units"), fmt_units(h.get("units")))
            kpi(T("Avg cost"), npr(h.get("avg_cost"), 2))
            kpi(T("LTP"), npr(h.get("ltp"), 2))
            kpi(T("Unrealized P/L"), npr(h.get("unrealized_pl"), sign=True), pct(h.get("unrealized_pct")))
            kpi(T("Realized P/L"), npr(d["realized_pl"], sign=True))
            kpi(T("Dividends"), npr(d["dividends"]))
            kpi(T("Est. CGT so far"), npr(d["est_cgt"]), help=T(tax.CGT_NOTE))
            kpi(T("Weight"), pct(h.get("weight_pct"), sign=False))
        left, right = st.columns([1, 1.4])
        with left:
            st.markdown("**" + T("Open lots") + "** " + T("(sold first → last)"))
            lots = d["lots"]
            table(
                styled_table(lots, money={"cost": 0, "cost_per_unit": 2}, units=["units", "held_days",
                                                                                   "long_term_in_days"],
                             dates=["date"]),
                hide_index=True, alt=T("Open FIFO lots for {sym}").format(sym=sym),
                column_config={"date": date_col(T("Bought")), "units": T("Units"), "cost": T("Cost"),
                               "cost_per_unit": T("Cost / unit"), "held_days": T("Days held"),
                               "long_term_in_days": st.column_config.Column(
                                   T("Days to long-term"),
                                   help=T("Days until the lot has been held more than {n} days (lower CGT rate). A dash means it already is.").format(
                                       n=ui.num(tax.LONG_TERM_AFTER_DAYS, "d")))})
        with right:
            st.markdown("**" + T("Transactions") + "**")
            table(
                styled_table(tx_display(d["transactions"].drop(columns=["symbol"])),
                             money={"price": 2, "fees": 2, "amount": 2}, units=["units"],
                             dates=["trade_date"], labels={"side": SIDE_LABEL}),
                hide_index=True, alt=T("Transactions for {sym}").format(sym=sym),
                column_config={"id": st.column_config.NumberColumn(T("ID"), width="small"),
                               "trade_date": date_col(T("Date")), "side": T("Type"), "units": T("Units"),
                               "price": T("Price"), "fees": T("Fees"), "amount": T("Dividend"),
                               "notes": T("Notes")})


def page_holdings():
    page_header(T("Holdings & P/L"), ":material/account_balance_wallet:",
                T("What you own, what it cost, what it is worth, and what you have earned."))
    if tx.empty:
        empty_state(T("No holdings yet"),
                    T("Download prices and add your trades with the three-step guide on the Dashboard, or load the made-up sample portfolio to look around."),
                    ":material/account_balance_wallet:", holdings_next_step(), key="hold_empty")
        return

    unknown = no_priced_holdings()
    if unknown:
        prices_missing()
    with kpi_row("holdings"):
        kpi(T("Portfolio value"), "—" if unknown else npr(summary["market_value"]))
        kpi(T("Invested"), npr(summary["invested_cost"]))
        kpi(T("Unrealized P/L"), "—" if unknown else npr(summary["unrealized_pl"], sign=True),
            pct(summary["unrealized_pct"]) if summary["unrealized_pl"] and not unknown else None,
            help=gloss_help("Unrealized P/L"))
        kpi(T("Realized P/L"), npr(summary["realized_pl"], sign=True), help=gloss_help("Realized P/L"))
        kpi(T("Dividends received"), npr(summary["dividends_received"]), help=gloss_help("Dividends"))
    with card():
        st.header(T("Current holdings"), anchor=False)
        if valued.empty:
            st.caption(T("You don't hold any shares right now."))
        else:
            st.caption(":material/touch_app: " + T("Largest holding first. Select a row to see its lots, dividends and history; click a column header to sort."))
            show = valued[list(HOLD_COLUMNS)].sort_values("market_value", ascending=False,
                                                          na_position="last").reset_index(drop=True)
            event = table(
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

    left, right = st.columns([3, 2], gap="small")
    with left, card(height="stretch"):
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
            table(
                styled_table(res.realized, money={"sell_price": 2, "proceeds": 0, "cost_basis": 0, "est_cgt": 2},
                             signed={"realized_pl": 0, "net_realized_pl": 0}, pcts=["realized_pct", "net_pct"],
                             units=["units"], colored=["realized_pl", "realized_pct", "net_realized_pl", "net_pct"],
                             dates=["date"]),
                hide_index=True, alt=T("Closed sales with realized profit or loss"),
                column_order=["date", "symbol", "units", "sell_price", "proceeds", "cost_basis",
                              "realized_pl", "realized_pct", "est_cgt", "net_realized_pl", "net_pct"],
                column_config={
                    "date": date_col(T("Date")), "symbol": T("Symbol"), "units": T("Units"), "sell_price": T("Sell price"),
                    "proceeds": T("Proceeds"), "cost_basis": T("Cost"), "realized_pl": T("Realized P/L"),
                    "realized_pct": T("Realized %"),
                    "est_cgt": st.column_config.Column(T("Est. CGT"), help=T("Rate by holding period (365 days or less / more than 365 days) and by the sale date's rate period (Settings). Gains and losses within a sale are netted first; a sale with an overall loss pays nothing.")),
                    "net_realized_pl": st.column_config.Column(T("Net P/L"), help=T("Realized P/L minus the estimated CGT.")),
                    "net_pct": T("Net %"),
                })
            st.caption(T("Realized P/L is after fees and before capital gains tax; after the estimated tax it is {x}.").format(
                x=npr(summary["realized_pl_after_est_cgt"], sign=True)) + " " + T("See each sale's breakdown on Transactions.") + " " + T(tax.CGT_NOTE))

    with right, card(height="stretch"):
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
            table(
                styled_table(per_stock, money={"total": 2}, units=["payments"], dates=["last_paid"]),
                hide_index=True, alt=T("Cash dividends received per stock"),
                column_config={"symbol": T("Symbol"), "payments": T("Payments"), "total": T("Total"),
                               "last_paid": date_col(T("Last credited")),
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
    with card():
        card_head(T("Add a stock"))
        with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
            st.selectbox(T("Symbol"), SYMBOL_OPTIONS, index=None, key=_wk("symbol"), accept_new_options=True,
                         placeholder=T("Search, e.g. NABIL"), width=240)
            st.text_input(T("Note"), placeholder=T("e.g. tip from a friend, Mangsir 2082"), key=_wk("note"))
            st.button(T("Add to watchlist"), icon=":material/add:", type="primary", on_click=_add_watch)
        if st.session_state.get("watch_problem"):
            st.caption(":material/error: " + st.session_state.pop("watch_problem"))
        st.caption(T("The price when added is the latest downloaded price on that day - never estimated."))

    w = insights.watchlist_view(db.watchlist(), prices)
    with card():
        st.header(T("Watching"), anchor=False)
        if w.empty:
            empty_state(T("Nothing on your watchlist yet"),
                        T("Heard a tip? Add the symbol above to follow its price from today without buying it. The watchlist never tells you to buy or sell."),
                        ICONS["watch"], key="watch_empty")
            return
        event = table(
            styled_table(w, money={"added_price": 2, "ltp": 2, "low_52w": 2, "high_52w": 2},
                         pcts=["change_pct", "since_added_pct"], colored=["change_pct", "since_added_pct"],
                         dates=["added_on", "market_as_of"]),
            hide_index=True, alt=T("Watched stocks with latest prices"), key="watch_table",
            on_select="rerun", selection_mode="single-row",
            column_config={
                "symbol": st.column_config.Column(T("Symbol"), pinned=True), "note": T("Note"),
                "added_on": date_col(T("Added on")), "added_price": T("Price when added"), "ltp": T("LTP"),
                "change_pct": T("Today"), "since_added_pct": T("Since added"),
                "low_52w": T("52-week low"), "high_52w": T("52-week high"),
                "range_pos_pct": st.column_config.ProgressColumn(
                    T("Where in 52-week range"), format="%.0f%%", min_value=0, max_value=100,
                    help=T("0% = at the 52-week low, 100% = at the 52-week high.")),
                "market_as_of": date_col(T("Market date")),
            })
        st.caption(T("Prices refresh together with your holdings (Refresh prices at the top of every page). The watchlist never suggests buying or selling."))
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
        empty_state(T("Nothing to chart yet"), T("Download today's prices or add a holding first."), ICONS["chart"],
                    ("call", T("Refresh prices"), ICONS["refresh"], _refresh_clicked), key="hist_empty")
        return
    wanted = str(st.query_params.get("symbol", "")).upper()
    with_history = list(saved_closes(held))
    default = (wanted if wanted in all_syms else with_history[0] if with_history
               else held[0] if held else all_syms[0])
    with st.container(horizontal=True, vertical_alignment="bottom", gap="small"):
        sym = st.selectbox(T("Symbol"), all_syms, index=all_syms.index(default), width=240)
        days = seg(T("Period"), [90, 180, 365, 730], default=365, required=True,
                                    format_func=lambda d: {90: T("3 months"), 180: T("6 months"),
                                                           365: T("1 year"), 730: T("2 years")}[d])
        download = st.button(T("Download history"), icon=ICONS["download"])
    if download:
        _download_symbol(sym, days)

    pos = valued.set_index("symbol").loc[sym].to_dict() if sym in held else None
    if pos:
        st.caption(":material/account_balance_wallet: " + T("You hold **{n}** units at an average cost of **{c}** · LTP {l} · unrealized {u} ({p})").format(
            n=fmt_units(pos["units"]), c=npr(pos["avg_cost"], 2), l=npr(pos["ltp"], 2),
            u=npr(pos["unrealized_pl"], sign=True), p=pct(pos["unrealized_pct"])))

    hist = db.history(sym)
    if hist.empty:
        if empty_state(T("No saved price history for {sym}").format(sym=sym),
                       T("Download daily prices from MeroLagani to see the chart, your own buys and sells, and the period statistics. Nothing is estimated."),
                       ICONS["history"], ("button", T("Download {sym} history").format(sym=sym), ICONS["history"], None),
                       key="hist_none") and _download_symbol(sym, days):
            st.rerun()
    else:
        with card():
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
            fig.update_layout(height=540, xaxis_rangeslider_visible=False, margin=dict(l=0, r=0, t=40, b=0),
                              legend=dict(orientation="h", y=1.04, x=0.35), hovermode="x unified")
            fig.update_xaxes(rangeselector=design.range_buttons({"1M": T("1 month"), "3M": T("3 months"),
                                                                 "6M": T("6 months"), "1Y": T("1 year"), "ALL": T("All")}),
                             row=1, col=1)
            fig.update_yaxes(title_text=T("Rs."), row=1, col=1)
            rs_axis(fig, list(h["low"]) + list(h["high"]) + ([pos["avg_cost"]] if pos and pos.get("avg_cost") else []),
                    row=1, col=1)
            show_chart(fig, alt=T("{sym} daily candlestick prices with moving averages and volume").format(sym=sym),
                       zoom=True)

            s = risk.stock_stats(h["close"])
            with kpi_row("histstock"):
                kpi(T("Period return"), pct(s.get("return_pct")))
                kpi(T("Annual volatility"), pct(s.get("annual_volatility_pct"), sign=False),
                          help=gloss_help("Volatility"))
                kpi(T("Max drawdown"), pct(s.get("max_drawdown_pct")),
                          help=gloss_help("Max drawdown"))
                kpi(T("Period high"), npr(s.get("high"), 2))
                kpi(T("Period low"), npr(s.get("low"), 2))

    with card():
        st.header(T("Whole-portfolio risk from history"), anchor=False)
        st.caption(T("Downloads history for every holding, then measures volatility and worst fall using today's weights. Used by the risk check and AI insights."))
        stats = risk.portfolio_history_stats(valued, saved_closes(held))
        # The card's one action; primary while there is nothing to show yet.
        if st.button(T("Download history for all holdings"), icon=ICONS["history"], disabled=not held,
                     type="secondary" if stats else "primary", key="hist_all"):
            download_history(held)
            st.rerun()
        if stats:
            st.session_state["hist_stats"] = stats
            with kpi_row("histport"):
                kpi(T("Annual volatility"), pct(stats["annual_volatility_pct"], sign=False))
                kpi(T("Max drawdown"), pct(stats["max_drawdown_pct"]))
                kpi(T("Return over {n} days").format(n=ui.num(stats["history_days"], "d")),
                          pct(stats["period_return_pct"]))
            st.caption(T("Based on: {syms}").format(syms=", ".join(stats["symbols_with_history"])))
        else:
            st.caption(T("Not enough saved history yet. Download it with the button above - it needs daily prices for your holdings; nothing is estimated."))


# ============================================================ AI
def page_ai():
    page_header(T("AI insights"), ":material/auto_awesome:",
                T("Claude explains your numbers in plain language. It only sees the computed figures shown at the bottom of this page."))
    if valued.empty:
        empty_state(T("Add holdings first"), T("AI insights explain your own portfolio, so they need at least one holding."),
                    ICONS["ai"], holdings_next_step(), key="ai_empty")
        return
    ai_off_notice()
    content_legend()
    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    goals = {"Long-term growth": T("Long-term growth"), "Regular dividend income": T("Regular dividend income"),
             "Short-term trading": T("Short-term trading"),
             "Saving for a specific purchase": T("Saving for a specific purchase")}
    horizons = {"Under 1 year": T("Under 1 year"), "1-3 years": T("1-3 years"), "3-5 years": T("3-5 years"),
                "5+ years": T("5+ years")}
    levels = {"Low": T("Low"), "Medium": T("Medium"), "High": T("High")}
    left, right = st.columns([3, 2], gap="small")
    with left, card(key="ai_profile", height="stretch"):
        st.header(T("About you"), icon=":material/person:", anchor=False)
        st.caption(T("Makes the explanation personal. Nothing here changes the numbers."))
        goal = st.selectbox(T("Main goal"), list(goals), format_func=goals.get)
        with st.container(horizontal=True, gap="medium"):
            horizon = seg(T("Time horizon"), list(horizons), default="3-5 years", required=True,
                                           format_func=horizons.get)
            tolerance = seg(T("Risk tolerance"), list(levels), default="Medium", required=True,
                                             format_func=levels.get)
        language = seg(T("Language of the analysis"), ["English", "Nepali"],
                                        default="Nepali" if ui.ne else "English", required=True,
                                        format_func={"English": "English", "Nepali": "नेपाली"}.get)
        extra = st.text_area(T("Anything else Claude should know? (optional)"), height=90,
                             placeholder=T("e.g. I want less exposure to banks; I need cash in 2 years"))
    payload = ai.build_payload(summary, valued, res.realized, assessment, data_info(),
                               {"goal": goal, "time_horizon": horizon, "risk_tolerance": tolerance,
                                "notes": extra}, res.dividends)
    with right, card(key="ai_inputs", height="stretch"):
        with card_head(T("What Claude receives"), ":material/verified:"):
            verified_badge()
        risk_score_block(assessment["score"], assessment["level"], T("Risk score"),
                         help=T("From fixed rules, not AI: {rules}.").format(rules=risk_rules_text()))
        eff = assessment["metrics"].get("effective_holdings")
        with st.grid(2, min_column_width=120, gap="small"):
            _stat(T("Portfolio value"), "—" if no_priced_holdings() else npr(summary["market_value"]))
            _stat(T("Total profit / loss"), npr(summary["total_pl"], sign=True))
            _stat(T("Holdings"), ui.num(summary["holdings_count"], "d"))
            _stat(T("Effective no. of holdings"), ui.num(eff, ".2f") if eff is not None else "—",
                  help=T("1 ÷ sum of squared weights. Lower means more concentrated."))
        st.caption(T("Claude explains these computed figures. It never calculates prices or recommends buying or selling a stock."))
        generate = st.button(T("Generate insights"), type="primary", icon=ICONS["ai"], width="stretch",
                             disabled=not API_KEY, help=None if API_KEY else T("No API key found. AI features are off; everything else works."))
        ai_send_note(T("Generate insights"))
    if generate:
        try:
            with st.spinner(T("Asking Claude...")):
                st.session_state["ai_text"] = ai.generate_insights(payload, API_KEY, model, language)
        except ai.AIUnavailable as e:
            ai_error(e, "e0")
    if st.session_state.get("ai_text"):
        ai_panel(st.session_state["ai_text"], T("Portfolio analysis"), "insights")
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p1")
    disclaimer()


# ============================================================ AI advisor (chat)
def _ask(q: str) -> None:
    st.session_state["adv_pending"] = q


def page_advisor():
    page_header(T("AI advisor"), ":material/forum:",
                T("Ask about your own portfolio. Every figure is calculated in Python; Claude only explains it."))
    if valued.empty:
        empty_state(T("Add holdings first"), T("The advisor answers questions about your own portfolio, so it needs at least one holding."),
                    ":material/forum:", holdings_next_step(), key="adv_empty")
        return
    ai_off_notice()
    content_legend()
    di = data_info()
    if "source" not in di:
        st.warning(T("No market prices downloaded yet, so the advisor can only discuss cost, realized P/L and dividends."),
                   icon=":material/cloud_off:")
    payload = advisor.facts(summary, valued, res.realized, risk.assess(valued, st.session_state.get("hist_stats")),
                            di, res.dividends)
    rk = payload["rankings"]
    with card(key="adv_facts"):
        with card_head(T("Verified figures"), ICONS["computed"]):
            verified_badge()
        with kpi_row("advisor"):
            kpi(T("Market value"), "—" if no_priced_holdings() else npr(summary["market_value"]))
            kpi(T("Total P/L"), npr(summary["total_pl"], sign=True))
            for label, key in ((T("Best performer"), "best_by_return_pct"), (T("Worst performer"), "worst_by_return_pct")):
                top = rk[key][0] if rk[key] else None
                kpi(label, top["symbol"] if top else "—",
                          delta=pct(top["unrealized_pct"]) if top else None)

    msgs = st.session_state.setdefault("adv_msgs", [])
    st.caption(T("Suggested questions - one click sends the question and the verified figures to Claude:"))
    with st.container(horizontal=True, gap="small"):
        for q in advisor.SUGGESTED:
            st.button(T(q), on_click=_ask, args=(T(q),), icon=":material/lightbulb:", type="secondary",
                      disabled=not API_KEY)
        if msgs:
            st.button(T("Clear chat"), on_click=msgs.clear, icon=":material/delete_sweep:", type="tertiary")
    for i, m in enumerate(msgs):
        with st.chat_message(m["role"]):
            if m["role"] == "assistant":
                advisor_reply(m["content"], i)
            else:
                st.markdown(m["content"])
    st.caption(ICONS["lock"] + " " + T("Nothing is sent to Claude until you click a suggested question or send a message. Each message sends your question, this chat and the verified figures - never your database."))
    prompt = st.chat_input(T("Ask about your portfolio...") if API_KEY else T("Add a Claude API key in Settings to chat"),
                           disabled=not API_KEY) or st.session_state.pop("adv_pending", None)
    if prompt:
        msgs.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            try:
                with st.spinner(T("Asking Claude...")):
                    text = st.write_stream(advisor.stream_reply(msgs, payload, API_KEY, model))
                msgs.append({"role": "assistant", "content": text})
                st.rerun()      # redraw the answer split into 'From your data' and 'AI interpretation'
            except ai.AIUnavailable as e:
                msgs.pop()
                ai_error(e, "e1")
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p2")
    disclaimer()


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
    with card():
        card_head(title)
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
    ai_off_notice()
    up = st.file_uploader(T("Financial report (PDF)"), type="pdf", max_upload_size=statements.MAX_BYTES // (1024 * 1024))
    if not up:
        with st.grid(3, min_column_width=220, gap="small"):
            for icon, head, body in ((":material/upload_file:", T("1. Upload"), T("An annual or quarterly report as a PDF with selectable text.")),
                                     (":material/auto_awesome:", T("2. Claude extracts"), T("Revenue, profit, EPS, assets, equity and cash flows, each with its page number and a quote.")),
                                     (":material/verified:", T("3. Python checks"), T("Each number is checked on its page; ratios and growth are calculated in Python."))):
                with card(height="stretch"):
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
        clicked = st.button(T("Extract figures with Claude"), type="primary", icon=ICONS["ai"], disabled=not API_KEY)
        ai_send_note(T("Extract figures with Claude"), T("Then only the pages you selected are sent; the result is saved, so the same pages are never sent twice."))
        if not clicked:
            return
        try:
            with st.spinner(T("Claude is reading the report. This can take a minute...")):
                raw = statements.extract(_subset_pdf(data, tuple(pages)), API_KEY, model)
            db.save_cached(key, raw)
        except ai.AIUnavailable as e:
            ai_error(e, "e2")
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
    st.header(T("Reported figures (from the PDF)"), icon=":material/description:", anchor=False)
    st.caption(T("Copied from the report by Claude. ✅ means Python found the number on the cited page. Check ⚠️ rows in the PDF."))
    st.dataframe(pd.DataFrame({
        T("Item"): fig_df["label"],
        T("Current"): [_stmt_amount(m, v) for m, v in zip(fig_df["metric"], fig_df["current"])],
        T("Previous"): [_stmt_amount(m, v) for m, v in zip(fig_df["metric"], fig_df["previous"])],
        T("Page"): [ui.num(int(p), "d") if pd.notna(p) else "—" for p in fig_df["page"]],
        T("Check"): fig_df["check"].map(check_text), T("Printed line"): fig_df["quote"]}),
        hide_index=True, width="stretch", alt=T("Figures read from the report, with page and check"),
        column_config={T("Current"): num_text_col(T("Current")), T("Previous"): num_text_col(T("Previous")),
                       T("Page"): num_text_col(T("Page"))})

    st.header(T("Calculated by Python"), icon=":material/calculate:", anchor=False)
    fmt = lambda v: "—" if v is None or pd.isna(v) else ui.num(v, ".2f")  # noqa: E731
    c1, c2 = st.columns([3, 2])
    c1.dataframe(pd.DataFrame({T("Ratio"): rat["ratio"], T("Formula"): rat["formula"],
                               T("Current"): rat["current"].map(fmt), T("Previous"): rat["previous"].map(fmt)}),
                 hide_index=True, width="stretch", alt=T("Ratios calculated in Python"),
                 column_config={T("Current"): num_text_col(T("Current")), T("Previous"): num_text_col(T("Previous"))})
    c2.dataframe(pd.DataFrame({T("Item"): gro["label"], T("Growth vs previous"): gro["growth_pct"].map(
                     lambda v: design.with_arrow(pct(v), v))}),
                 hide_index=True, width="stretch", alt=T("Growth compared with the previous period"),
                 column_config={T("Growth vs previous"): num_text_col(T("Growth vs previous"))})
    if gro.empty:
        c2.caption(T("No previous-period figures in the report, so growth cannot be calculated."))
    _stmt_chart(fig_df, ["revenue", "net_interest_income", "operating_profit", "net_profit"], raw,
                T("Income: current vs previous"))
    _stmt_chart(fig_df, ["total_assets", "total_liabilities", "total_equity"], raw,
                T("Balance sheet: current vs previous"))

    st.header(T("AI interpretation"), icon=ICONS["ai"], anchor=False)
    payload = statements.analysis_payload(raw, fig_df, rat, gro)
    lang = "Nepali" if ui.ne else "English"
    skey = statements.cache_key(info, pages, "summary:" + lang)
    summary_text = db.get_cached(skey)
    if summary_text is None:
        ai_send_note(T("Write executive summary"))
    if summary_text is None and st.button(T("Write executive summary"), icon=":material/summarize:", disabled=not API_KEY):
        try:
            with st.spinner(T("Asking Claude...")):
                summary_text = statements.summarize(payload, API_KEY, model, lang)
            db.save_cached(skey, summary_text)
        except ai.AIUnavailable as e:
            ai_error(e, "e3")
    if summary_text:
        ai_panel(summary_text, T("Executive summary"), "statement",
                 T("Written by Claude from the figures extracted above. Check each figure against its cited page."))

    st.header(T("Ask about this report"), icon=":material/forum:", anchor=False)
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
    q = st.chat_input(T("e.g. What was the net profit and how did it change?") if API_KEY
                      else T("Add a Claude API key in Settings to ask questions"), disabled=not API_KEY)
    if q:
        msgs.append({"role": "user", "content": q})
        try:
            with st.spinner(T("Asking Claude...")):
                text, cited = statements.ask(_subset_pdf(data, tuple(pages)), msgs, pages, API_KEY, model)
            msgs.append({"role": "assistant", "content": text, "pages": cited})
        except ai.AIUnavailable as e:
            msgs.pop()
            ai_error(e, "e4")
        st.rerun()
    show_payload(payload, T("Exactly what is sent to Claude for the summary (computed numbers only)"), "stmt")
    disclaimer()


# ============================================================ scenario simulator
def _sc_reset() -> None:
    st.session_state.pop("sc_explain", None)


def page_scenario():
    page_header(T("Scenario simulator"), ":material/science:",
                T("Describe a what-if in plain words. Claude turns it into price changes; Python does all the maths."))
    priced = valued[valued["ltp"].notna()] if not valued.empty else valued
    if priced.empty:
        empty_state(T("Add priced holdings first"),
                    T("The simulator needs at least one holding with a downloaded price."), ":material/science:",
                    holdings_next_step(), key="sc_empty")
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

    with card():
        st.pills(T("Quick scenarios"), list(presets), format_func=lambda k: presets[k][0], key="sc_preset",
                 on_change=_apply_preset, help=T("One click fills the price changes below. No API key needed."))
        text = st.text_area(T("Or describe your own"), key="sc_text",
                            placeholder=T("e.g. banks fall 15%, hydropower rises 10%, NABIL drops 25%"))
        convert = st.button(T("Convert with Claude"), type="primary", icon=ICONS["ai"],
                            disabled=not text.strip() or not API_KEY)
        if API_KEY:
            ai_send_note(T("Convert with Claude"), T("Then only your sentence and the names of your stocks and sectors are sent."))
        else:
            ai_off_notice(full=False)
        if convert:
            try:
                with st.spinner(T("Asking Claude...")):
                    out = scenario.parse_scenario(text, syms, secs, API_KEY, model)
                st.session_state["sc_rows"] = pd.DataFrame(out["shocks"], columns=["scope", "target", "pct"])
                st.session_state["sc_parse"] = out
                st.session_state.pop("sc_editor", None)
                _sc_reset()
            except ai.AIUnavailable as e:
                ai_error(e, "e5")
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
    with kpi_row("scenario"):
        kpi(T("Value now"), npr(s["value_before"]))
        kpi(T("Value in this scenario"), npr(s["value_after"]),
                  delta=npr(s["value_change"], sign=True) + " (" + pct(s["value_change_pct"]) + ")")
        kpi(T("Unrealized P/L in this scenario"), npr(s["unrealized_pl_after"], sign=True),
                  delta=npr(s["unrealized_pl_after"] - s["unrealized_pl_before"], sign=True))

    t = res.table.sort_values("value_change")
    with card():
        card_head(T("Change in value by holding"))
        fig = go.Figure(go.Bar(x=t["value_change"], y=t["symbol"], orientation="h",
                               marker_color=[GAIN if v >= 0 else LOSS for v in t["value_change"]],
                               customdata=[npr(v, sign=True) for v in t["value_change"]],
                               hovertemplate="%{y}: %{customdata}<extra></extra>"))
        show_chart(hbar_layout(fig, len(t)), T("Change in value by holding"))
    with card():
        card_head(T("Weight before and after"))
        w = res.table.sort_values("new_weight_pct")
        fig = go.Figure([go.Bar(name=T("Now"), x=w["weight_pct"], y=w["symbol"], orientation="h"),
                         go.Bar(name=T("Scenario"), x=w["new_weight_pct"], y=w["symbol"], orientation="h")])
        hbar_layout(fig, 2 * len(w)).update_layout(showlegend=True, barmode="group")
        fig.update_xaxes(showticklabels=True, ticksuffix="%")
        show_chart(fig, T("Weight before and after"))

    table(styled_table(res.table, money={"ltp": 2, "new_ltp": 2, "market_value": 0, "new_value": 0},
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
    explain = st.button(T("Explain with Claude"), icon=ICONS["ai"], disabled=not API_KEY, key="sc_explain_btn")
    if API_KEY:
        ai_send_note(T("Explain with Claude"))
    else:
        ai_off_notice(full=False)
    if explain:
        try:
            with st.spinner(T("Asking Claude...")):
                st.session_state["sc_explain"] = scenario.explain_scenario(
                    payload, API_KEY, model, "Nepali" if ui.ne else "English")
        except ai.AIUnavailable as e:
            ai_error(e, "e6")
    if st.session_state.get("sc_explain"):
        ai_panel(st.session_state["sc_explain"], T("What this scenario means"), "scenario",
                 T("Hypothetical scenario you chose, not a forecast. Written by Claude from the computed figures above."))
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p3")
    disclaimer()


# ============================================================ risk & rebalancing
@st.cache_data(show_spinner=False, max_entries=16)
def compare_strategies(valued_df: pd.DataFrame, limits: tuple, cash: float) -> dict:
    """The three rule-based strategies are pure functions of holdings, limits and cash; cache them
    (the input frame is part of the key, so any new trade or price recomputes)."""
    return rebalance.compare_strategies(valued_df, dict(limits), cash)


def _rb_save(key: str) -> None:
    db.set_setting(key, st.session_state[key])
    st.session_state.pop("rb_explain", None)


def page_rebalance():
    page_header(T("Risk & rebalancing"), ":material/balance:",
                T("Python scores your risk and builds rule-based hypothetical rebalancing plans; Claude explains them. No trade is ever placed."))
    priced, excluded = rebalance.priced_holdings(valued)
    if priced.empty:
        empty_state(T("Add priced holdings first"),
                    T("Rebalancing needs at least one holding with a downloaded price."), ":material/balance:",
                    holdings_next_step(), key="rb_empty")
        return
    if excluded:
        st.warning(T("Left out (no downloaded price): {x}").format(x=", ".join(excluded)), icon=":material/warning:")

    horizons = {"Under 1 year": T("Under 1 year"), "1-3 years": T("1-3 years"), "3-5 years": T("3-5 years"),
                "5+ years": T("5+ years")}
    levels = {"Low": T("Low"), "Medium": T("Medium"), "High": T("High")}
    for k, d in (("rb_tolerance", "Medium"), ("rb_horizon", "3-5 years")):
        if k not in st.session_state:
            st.session_state[k] = db.get_setting(k, d)
    with card():
        with st.container(horizontal=True, gap="medium"):
            tolerance = seg(T("Risk tolerance"), list(levels), key="rb_tolerance", required=True,
                                             format_func=levels.get, on_change=_rb_save, args=("rb_tolerance",))
            horizon = seg(T("Time horizon"), list(horizons), key="rb_horizon", required=True,
                                           format_func=horizons.get, on_change=_rb_save, args=("rb_horizon",))
        lim = rebalance.profile_limits(tolerance, horizon)
        st.caption(T("Your limits: at most {a}% in one stock, {b}% in one sector, at least {n} holdings.").format(
            a=ui.num(lim["max_stock_pct"], "g"), b=ui.num(lim["max_sector_pct"], "g"), n=ui.num(lim["min_holdings"], "d")))

    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    score = rebalance.risk_score(valued, assessment, tolerance, horizon)
    current = rebalance.allocation_metrics(priced["symbol"], priced["sector"], priced["market_value"])
    with card(key="rb_score"):
        left, right = st.columns([2, 3], gap="medium", vertical_alignment="center")
        with left:
            risk_score_block(score["score"], score["level"], T("Risk score for your profile"),
                             help=T("Rule-based score plus points for breaking your profile limits. Every point is listed below."))
        with right, st.grid(4, min_column_width=130, gap="small"):
            _stat(T("Rule-based score"), (ui.num(score["base_score"], "d") + " / " + ui.num(100, "d"))
                  if score["base_score"] is not None else "—")
            _stat(T("Points for your profile"), "+" + ui.num(score["profile_points"], "d"))
            _stat(T("Largest stock"), f"{current.get('largest_position', '—')} "
                  f"{pct(current.get('largest_position_pct'), sign=False)}")
            _stat(T("Effective no. of holdings"), ui.num(current.get("effective_holdings") or 0, ".2f"),
                  help=T("1 ÷ sum of squared weights. Lower means more concentrated."))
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
    with card():
        with st.container(horizontal=True, gap="medium"):
            strat = seg(T("Strategy"), list(names), default="cap", required=True,
                                         format_func=names.get, key="rb_strategy")
            cash = st.number_input(T("Extra cash to invest (Rs.)"), min_value=0.0, value=0.0, step=1000.0,
                                   key="rb_cash")
        st.caption(descr[strat])
        comparison = compare_strategies(valued, tuple(sorted(lim.items())), cash)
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
        with card(height="stretch"):
            card_head(T("Allocation by stock: now vs after hypothetical trades"))
            w = t.sort_values("weight_pct")
            fig = go.Figure([go.Bar(name=T("Now"), x=w["weight_pct"], y=w["symbol"], orientation="h",
                                    marker_color=TK["neutral"]),
                             go.Bar(name=T("Target"), x=w["target_pct"], y=w["symbol"], orientation="h",
                                    marker_color=TK["categorical"][1]),
                             go.Bar(name=T("After trades"), x=w["weight_after_pct"], y=w["symbol"], orientation="h",
                                    marker_color=TK["categorical"][0])])
            fig.add_vline(x=lim["max_stock_pct"], line_dash="dot", annotation_text=T("Your limit"),
                          annotation_position="bottom right")
            fig.update_layout(barmode="group", height=max(240, 70 + 42 * len(w)), margin=dict(l=0, r=8, t=36, b=4),
                              legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0), xaxis_ticksuffix="%")
            show_chart(fig, T("Grouped bars of each stock's weight now, target and after hypothetical trades."))
        with card(height="stretch"):
            card_head(T("Allocation by sector"))
            sec = t.groupby("sector")[["weight_pct", "weight_after_pct"]].sum().sort_values("weight_pct")
            fig = go.Figure([go.Bar(name=T("Now"), x=sec["weight_pct"], y=[T(s) for s in sec.index], orientation="h",
                                    marker_color=TK["neutral"]),
                             go.Bar(name=T("After trades"), x=sec["weight_after_pct"], y=[T(s) for s in sec.index],
                                    orientation="h", marker_color=TK["categorical"][0])])
            fig.add_vline(x=lim["max_sector_pct"], line_dash="dot", annotation_text=T("Your limit"),
                          annotation_position="bottom right")
            fig.update_layout(barmode="group", height=max(240, 70 + 42 * len(sec)), margin=dict(l=0, r=8, t=36, b=4),
                              legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0), xaxis_ticksuffix="%")
            show_chart(fig, T("Grouped bars of each sector's weight now and after hypothetical trades."))

    side = {"BUY": T("Buy"), "SELL": T("Sell"), "—": "—"}
    with card(key="rb_trades"):
        card_head(T("Hypothetical trades and estimated costs"))
        table(styled_table(t[["symbol", "side", "trade_units", "ltp", "amount", "commission", "sebon_fee",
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
    with kpi_row("rebalance"):
        kpi(T("Hypothetical sales"), npr(sm["sell_amount"]))
        kpi(T("Hypothetical buys"), npr(sm["buy_amount"]))
        kpi(T("Estimated fees"), npr(sm["total_fees"], 2))
        kpi(T("Cash left over"), npr(sm["cash_left_over"], 2))
    with card():
        card_head(T("Assumptions and limitations"), ":material/rule:")
        for line in (T("Hypothetical illustration only. No trade is placed by this app."),
                     T("Capital gains tax on the hypothetical sales is NOT included. Selling at a profit would also incur tax."),
                     T("NEPSE normally requires orders of at least {n} units (smaller quantities use the odd-lot facility). Check the current rule with your broker.").format(n=ui.num(rebalance.MIN_LOT_UNITS, "d")),
                     T(fees.RATES_NOTE),
                     T("Strategies only reweight stocks you already hold; they are rules, not recommendations.")):
            st.markdown(f"- {line}")

    profile = {"risk_tolerance": tolerance, "time_horizon": horizon}
    payload = rebalance.explain_payload(profile, score, assessment, comparison, strat, data_info(), excluded)
    explain = st.button(T("Explain with Claude"), type="primary", icon=ICONS["ai"], key="rb_explain_btn",
                        disabled=not API_KEY)
    if API_KEY:
        ai_send_note(T("Explain with Claude"))
    else:
        ai_off_notice(full=False)
    if explain:
        try:
            with st.spinner(T("Asking Claude...")):
                st.session_state["rb_explain"] = rebalance.explain(payload, API_KEY, model,
                                                                   "Nepali" if ui.ne else "English")
        except ai.AIUnavailable as e:
            ai_error(e, "e7")
    if st.session_state.get("rb_explain"):
        ai_panel(st.session_state["rb_explain"], T("Strategy explanation"), "rebalance")
    # Built only when the button is clicked (download_button runs the callable on click, on another
    # thread), so every input that reads the session or the database is evaluated now.
    report = partial(rebalance.report_markdown, profile, score, assessment, comparison, strat, data_info(), excluded,
                     st.session_state.get("rb_explain"), to_npt(datetime.now(timezone.utc).isoformat()))
    with card(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        with st.container(gap="small"):
            card_head(T("Risk assessment report"), ":material/description:")
            st.caption(T("Profile, score breakdown, strategy comparison, hypothetical trades and fees, limitations{x}.").format(
                x=T(", and Claude's explanation") if st.session_state.get("rb_explain") else ""))
        st.download_button(T("Download risk report (.md)"), lambda: report().encode("utf-8"),
                           file_name=f"risk_report_{date.today().isoformat()}.md", mime="text/markdown",
                           icon=":material/download:", type="primary")
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p4")
    disclaimer()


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
    with card(horizontal=True, vertical_alignment="bottom", gap="medium"):
        sources = st.pills(T("Sources"), list(news.SOURCES), default=list(news.SOURCES), selection_mode="multi",
                           key="news_sources")
        if st.button(T("Download latest news"), icon=":material/download:", disabled=not sources):
            _news_download(sources)
    for msg, icon in st.session_state.get("news_msgs", []):
        st.caption(f"{msg}")
    _news_manual_form()

    arts = db.news_articles()
    if arts.empty:
        if empty_state(T("No news saved yet"),
                       T("Download recent headlines from ShareSansar and MeroLagani (robots.txt is respected), or add an article by hand above."),
                       ICONS["news"], ("button", T("Download latest news"), ICONS["download"], None), key="news_empty"):
            _news_download(list(news.SOURCES))
            st.rerun()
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
        analyse = st.button(T("Analyse with Claude"), type="primary", icon=ICONS["ai"], disabled=not API_KEY)
        if API_KEY:
            ai_send_note(T("Analyse with Claude"), T("Then the headline and text of those articles are sent (treated as untrusted data); each result is saved and never sent again."))
        else:
            ai_off_notice(full=False)
        if analyse:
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
                ai_error(e, "e8")
            else:
                st.rerun()
    for e in st.session_state.get("news_errors", []):
        st.caption(":material/warning: " + e)

    frame = news.build_frame(arts, results)
    holdings = valued[["symbol", "sector"]] if not valued.empty else pd.DataFrame(columns=["symbol", "sector"])
    matches = news.match_holdings(frame, holdings, dict(zip(arts["id"], arts["body"])))

    dates = frame["date"].dropna()
    with card(horizontal=True, gap="small"):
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
    with kpi_row("news"):
        kpi(T("Articles analysed"), ui.num(n_an, "d") + " / " + ui.num(len(view), "d"))
        kpi(":material/trending_up: " + T("Positive"), ui.num(int(counts.get("positive", 0)), "d"), share("positive"),
                  delta_color="off", delta_arrow="off")
        kpi(":material/trending_down: " + T("Negative"), ui.num(int(counts.get("negative", 0)), "d"), share("negative"),
                  delta_color="off", delta_arrow="off")
        kpi(":material/trending_flat: " + T("Neutral"), ui.num(int(counts.get("neutral", 0)), "d"), share("neutral"),
                  delta_color="off", delta_arrow="off")
    daily = news.daily_counts(view)
    if not daily.empty:
        with st.grid(2, min_column_width=340, gap="medium"):
            with card(height="stretch"):
                card_head(T("Sentiment by day"))
                days = [ui.date(d) for d in daily["date"]]   # categorical axis: one bar per day, no clock times
                fig = go.Figure([go.Bar(name=T(s.capitalize()), x=days, y=daily[s],
                                        marker_color=NEWS_COLORS[s]) for s in news.SENTIMENTS])
                fig.update_layout(barmode="stack", height=280, margin=dict(l=0, r=8, t=8, b=4), bargap=0.45,
                                  legend=dict(orientation="h", y=1.1, traceorder="normal"))
                fig.update_xaxes(type="category")
                if len(days) < 6:
                    fig.update_traces(width=0.3)
                show_chart(fig, T("Stacked bars: number of positive, negative and neutral articles per day."))
            sec = view[view["analyzed"]].explode("sectors").dropna(subset=["sectors"])
            if not sec.empty:
                with card():
                    card_head(T("Sentiment by sector"))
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
                with card(height="stretch", gap="small"):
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
                         column_config={"symbol": T("Symbol"), "match": T("Match"), "date": date_col(T("Date")),
                                        "source": T("Source"), "title": T("Headline"), "sentiment": T("Sentiment"),
                                        "summary": T("Summary"),
                                        "url": st.column_config.LinkColumn(T("Original"), display_text=T("Open"))})

    st.header(T("All articles"), icon=":material/list:", anchor=False)
    t = view.assign(sentiment=view["sentiment"].map(sent_label).fillna(T("Not analysed")),
                    confidence=view["confidence"].map(lambda c: T(c.capitalize()) if c else "—"),
                    symbols=view["symbols"].map(", ".join), sectors=view["sectors"].map(lambda l: ", ".join(T(x) for x in l)))
    st.dataframe(t[["published_at", "source", "title", "sentiment", "confidence", "summary", "reason",
                    "symbols", "sectors", "url"]], hide_index=True, width="stretch",
                 column_config={"published_at": date_col(T("Published"), with_time=True), "source": T("Source"), "title": T("Headline"),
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
    elif API_KEY and st.button(T("Summarise this day with Claude"), icon=ICONS["ai"]):
        try:
            with st.spinner(T("Asking Claude...")):
                text, _ = news.daily_summary(payload, db.get_cached, db.save_cached, API_KEY, model, language)
            ai_panel(text, T("Daily market sentiment summary"), "newsday")
        except (ai.AIUnavailable, news.NewsError) as e:
            ai_error(e, "e9")
    if not hit:
        ai_send_note(T("Summarise this day with Claude")) if API_KEY else ai_off_notice(full=False)
    show_payload(payload, T("Exactly what is sent to Claude (computed numbers only)"), "p5")
    disclaimer()


# ============================================================ reports
def _csv(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8-sig")   # BOM so Excel shows Nepali text correctly


def page_reports():
    page_header(T("Reports"), ":material/summarize:",
                T("Download your portfolio as a report or as spreadsheets. Everything here is computed from your own data - no AI, nothing estimated."))
    if tx.empty:
        empty_state(T("Nothing to report yet"), T("Reports are built only from your own trades. Add some with the get-started guide on the Dashboard."),
                    ":material/summarize:", holdings_next_step(), key="rep_empty")
        return
    assessment = risk.assess(valued, st.session_state.get("hist_stats"))
    stamp = to_npt(datetime.now(timezone.utc).isoformat())
    today = date.today().isoformat()
    with card():
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            with st.container(gap="small"):
                card_head(T("Portfolio report"), ":material/description:")
                st.caption(T("Summary, every holding, realized sales and the rule-based risk check, with the price source and date."))
            make_report = partial(reports.portfolio_report, summary, valued, res.realized, assessment, data_info(), stamp)
            st.download_button(T("Download report (.md)"), lambda: make_report().encode("utf-8"),   # built on click
                               file_name=f"portfolio_report_{today}.md", mime="text/markdown",
                               icon=":material/download:", type="primary")
        verified_badge()
        with kpi_row("reports"):
            kpi(T("Portfolio value"), "—" if no_priced_holdings() else npr(summary["market_value"]))
            kpi(T("Total profit / loss"), npr(summary["total_pl"], sign=True))
            kpi(T("Holdings"), ui.num(summary["holdings_count"], "d"))
            kpi(T("Risk score"), (ui.num(assessment["score"], "d") + " / " + ui.num(100, "d"))
                      if assessment["score"] is not None else "—")

    with card():
        card_head(T("Spreadsheets (CSV)"), ":material/table_view:")
        st.caption(T("Open in Excel or Google Sheets."))
        with st.container(horizontal=True, gap="small"):
            exports = [(T("Holdings"), valued, "holdings"), (T("Realized sales"), res.realized, "realized_sales"),
                       (T("Dividends"), res.dividends, "dividends"),
                       (T("Transactions"), tx.drop(columns=["id"], errors="ignore"), "transactions")]
            for label, df, name in exports:
                st.download_button(label, lambda d=df: _csv(d), file_name=f"{name}_{today}.csv", mime="text/csv",
                                   icon=":material/download:", disabled=df is None or df.empty, key=f"csv_{name}")

    with card(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
        with st.container(gap="small"):
            card_head(T("Risk assessment report"), ":material/balance:")
            st.caption(T("Made on Risk & rebalancing for the profile and strategy you choose there."))
        st.page_link(PAGE_REB, label=T("Open Risk & rebalancing"), icon=":material/arrow_forward:")


# ============================================================ settings
def _pref(widget_key: str, setting: str, state_key: str | None = None) -> None:
    """Save a Settings widget to the database (and mirror it into a non-widget session key)."""
    v = st.session_state[widget_key]
    db.set_setting(setting, v if isinstance(v, str) else ("1" if v is True else "0" if v is False else str(v)))
    if state_key:
        st.session_state[state_key] = v


def _save_cgt_override(widget_key: str, setting: str) -> None:
    """Number-input callback: an empty box removes that override (back to the dated rates)."""
    v = st.session_state[widget_key]
    db.set_setting(setting, "" if v is None else str(v))
    st.session_state["cgt_override"] = tax.overrides_from_settings(db.get_setting)


def _reset_cgt_rates() -> None:
    """Button callback: remove your own rates, so every sale uses the dated rates (nepse/tax.py)."""
    for key in tax.SETTING_KEYS.values():
        db.set_setting(key, "")
        # Drop the widget's state so it is rebuilt from the saved value; writing it here as well as
        # passing value= to number_input makes Streamlit warn on every reset.
        st.session_state.pop(f"set_{key}", None)
    st.session_state["cgt_override"] = {}


def _set_api_key() -> None:
    st.session_state["api_key_value"] = st.session_state["set_api_key"]   # session only, never saved


def page_settings():
    page_header(T("Settings"), ":material/settings:",
                T("Preferences are saved on this computer. The API key is kept only for this browser session."),
                show_prices=False)
    left, right = st.columns(2, gap="medium")
    with left:
        with card():
            card_head(T("Language"), ":material/translate:")
            seg("Language / भाषा", list(i18n.LANGS), format_func=i18n.LANGS.get, required=True,
                                 default=st.session_state["lang"], key="set_lang",
                                 on_change=_pref, args=("set_lang", "lang", "lang"))
            st.caption(T("Numbers switch to Nepali digits with Nepali grouping (रु. १२,३४,५६७)."))
        with card():
            card_head(T("Claude API"), ":material/key:")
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
        with card():
            card_head(T("Default risk profile"), ":material/balance:")
            st.caption(T("Used by Risk & rebalancing. You can still change it there."))
            levels = {"Low": T("Low"), "Medium": T("Medium"), "High": T("High")}
            horizons = {"Under 1 year": T("Under 1 year"), "1-3 years": T("1-3 years"), "3-5 years": T("3-5 years"),
                        "5+ years": T("5+ years")}
            seg(T("Risk tolerance"), list(levels), format_func=levels.get, required=True,
                                 default=db.get_setting("rb_tolerance", "Medium"), key="set_tol",
                                 on_change=_pref, args=("set_tol", "rb_tolerance", "rb_tolerance"))
            seg(T("Time horizon"), list(horizons), format_func=horizons.get, required=True,
                                 default=db.get_setting("rb_horizon", "3-5 years"), key="set_hor",
                                 on_change=_pref, args=("set_hor", "rb_horizon", "rb_horizon"))
        with card():
            card_head(T("Market data"), ":material/monitoring:")
            st.toggle(T("Download prices automatically when the app opens"),
                      value=db.get_setting("auto_refresh", "1") == "1", key="set_auto",
                      on_change=_pref, args=("set_auto", "auto_refresh"),
                      help=T("Only when prices could have changed: during trading hours, or if the saved prices are from before the last close."))
            price_status()
        with card():
            card_head(T("Capital gains tax (estimate)"), ":material/account_balance:")
            st.caption(T("Built-in rates for resident individuals. Each sale uses the period that contains its sale date. They were typed in by hand - verify them against the Nepal Gazette and your broker bill."))
            today_period = tax.period_for(date.today())
            st.table(pd.DataFrame([{
                T("Sale dates"): T(p.label) + (" · " + T("today") if p == today_period else ""),
                T("365 days or less"): rate_text(p.short_term), T("More than 365 days"): rate_text(p.long_term)}
                for p in tax.RATE_PERIODS]), hide_index=True, border="horizontal",
                alt=T("Capital gains tax rates by sale date"))
            own = cgt_rates()
            st.markdown("**" + T("Your own rates (optional)") + "**")
            c = st.columns(2)
            for col, k, label in ((c[0], "short_term", T("Held 365 days or less (%)")),
                                  (c[1], "long_term", T("Held more than 365 days (%)"))):
                key = tax.SETTING_KEYS[k]
                col.number_input(label, min_value=0.0, max_value=tax.MAX_RATE * 100, step=0.5, format="%.2f",
                                 value=round(own[k] * 100, 4) if k in own else None, key=f"set_{key}",
                                 placeholder=T("Dated rates"), on_change=_save_cgt_override, args=(f"set_{key}", key))
            st.caption(T("Leave empty to use the dated rates above. A rate you enter here replaces the built-in rate for every sale, old and new. CGT is worked out per sale: gains and losses of its lots are added up first, and a sale with an overall loss pays nothing."))
            st.button(T("Use built-in rates"), icon=":material/restart_alt:", on_click=_reset_cgt_rates,
                      key="set_cgt_reset", disabled=not own)
        with card():
            card_head(T("Appearance"), ":material/contrast:")
            st.caption(T("Light or dark: open the ⋮ menu at the top right and choose System, Light or Dark. Dark is the designed default; System follows your device."))
    with card():
        card_head(T("About this app"), ":material/info:")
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

with st.sidebar:   # compact footer under the navigation; page objects exist only from here on
    with card(key="sb_status", gap="xsmall"):
        with st.container(horizontal=True, vertical_alignment="center", horizontal_alignment="distribute"):
            st.caption("**" + T("NEPSE market") + "**", width="content")
            st.badge(T("Open") if SESSION["open"] else T("Closed"), color="green" if SESSION["open"] else "gray")
        st.caption(T("{state} · {t} Nepal time").format(state=SESSION_TEXT[SESSION["reason"]],
                                                      t=ui.digits(SESSION["npt"].strftime("%H:%M"))))
        st.caption((":material/check_circle: " + T("AI ready")) if API_KEY
                   else (":material/key_off: " + T("AI off - no API key")))
    st.caption(T("Educational analysis, not investment advice."))

st.navigation({T("Overview"): [PAGE_DASH],
               T("Portfolio"): [PAGE_HOLD, PAGE_TX, PAGE_WATCH],
               T("Market research"): [PAGE_HIST, PAGE_NEWS],
               T("AI intelligence"): [PAGE_AI, PAGE_ADV, PAGE_STMT],
               T("Risk management"): [PAGE_REB, PAGE_SCEN],
               T("Reports and settings"): [PAGE_REP, PAGE_SET]}, expanded=True).run()
