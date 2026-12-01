"""Weekly portfolio report: figures in Python, charts as inline SVG, one self-contained HTML file.

Everything numeric is computed here from saved data (transactions, downloaded daily closes, the
NEPSE index downloaded from the same MeroLagani history endpoint, saved alerts and news sentiment).
Nothing is estimated: a figure without data is shown as "Not available" with the reason.

Weekly return (cash-flow adjusted, time-weighted):
    for each saved trading day t after the start date,
        r_t = (V_t + D_t - CF_t) / V_(t-1) - 1
    V = value of the holdings at that day's saved closes, CF = money put into shares that day
    (buy amount + fees) minus sale proceeds after fees, D = cash dividends credited that day.
    The week's return is the product of (1 + r_t) - 1, so buying or selling does not count as gain.
    Weekly P/L (NPR) = V_end - V_start - sum(CF) + sum(D).

Claude (optional, one call per report, cached) only explains these facts. Any number in its text
that is not in the facts makes the whole AI section be dropped (the rule-based summary stays).
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from nepse import ai, alerts, history, market, news, portfolio, risk, tax

INDEX_SYMBOL = "NEPSE"              # saved in price_history like a stock (source "MeroLagani (index)")
HISTORY_DAYS = 120                  # daily closes downloaded per symbol for charts and returns
TASK_NAME = "NEPSE Weekly Review"
DAY_KEY, TIME_KEY = "weekly_day", "weekly_time_npt"
DEFAULT_DAY, DEFAULT_TIME_NPT = "SAT", "09:00"
DAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
LOCK = "weekly_report"
PROMPT_VERSION = "w1"
NA = "Not available"
REPORT_DIR = Path(__file__).resolve().parent.parent / "data" / "reports"

GAIN, LOSS, ACCENT, MUTED, GRID = "#15803d", "#b91c1c", "#1d4ed8", "#64748b", "#e2e8f0"
PALETTE = ["#1d4ed8", "#0d9488", "#d97706", "#7c3aed", "#db2777", "#0891b2", "#65a30d", "#94a3b8"]


# ------------------------------------------------------------------ returns
@dataclass
class Period:
    start: date | None
    end: date | None
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.start is not None and self.end is not None


def cash_flows(tx: pd.DataFrame) -> pd.DataFrame:
    """Per trade date: money into shares (BUY amount + fees), money out (SELL amount - fees), dividends."""
    cols = ["date", "invest", "proceeds", "dividends"]
    if tx is None or tx.empty:
        return pd.DataFrame(columns=cols)
    t = tx.copy()
    t["date"] = pd.to_datetime(t["trade_date"]).dt.date
    fee = t["fees"].fillna(0)
    t["invest"] = ((t["units"] * t["price"] + fee) * (t["side"] == "BUY")).astype(float)
    t["proceeds"] = ((t["units"] * t["price"] - fee) * (t["side"] == "SELL")).astype(float)
    t["dividends"] = (pd.to_numeric(t["amount"], errors="coerce").fillna(0.0) * (t["side"] == "DIVIDEND")).astype(float)
    return t.groupby("date", as_index=False)[["invest", "proceeds", "dividends"]].sum()[cols]


def pick_period(dates, today: date | None = None) -> Period:
    """End = latest saved trading day (not after today); start = the last saved day at least 7 days earlier."""
    today = today or date.today()
    ds = sorted({pd.Timestamp(d).date() for d in dates if pd.Timestamp(d).date() <= today})
    if not ds:
        return Period(None, None, "no saved daily closes")
    end = ds[-1]
    before = [d for d in ds if d <= end - timedelta(days=7)]
    if not before:
        return Period(None, end, "less than one week of saved daily closes")
    return Period(before[-1], end)


def weekly_return(daily: pd.DataFrame, flows: pd.DataFrame, start: date, end: date) -> dict | None:
    """Time-weighted, cash-flow-adjusted return between two saved days (see module docstring)."""
    if daily is None or daily.empty:
        return None
    d = daily.assign(date=pd.to_datetime(daily["date"]).dt.date).sort_values("date")
    d = d[(d["date"] >= start) & (d["date"] <= end)]
    if d.empty or d.iloc[0]["date"] != start or d.iloc[-1]["date"] != end:
        return None
    f = flows.copy() if flows is not None else pd.DataFrame(columns=["date", "invest", "proceeds", "dividends"])
    growth, prev_day, prev_v = 1.0, start, float(d.iloc[0]["market_value"])
    cf_sum = div_sum = 0.0
    for r in d.iloc[1:].itertuples():
        win = f[(f["date"] > prev_day) & (f["date"] <= r.date)]
        cf = float(win["invest"].sum() - win["proceeds"].sum())
        dv = float(win["dividends"].sum())
        v = float(r.market_value)
        if prev_v > 0:
            growth *= (v + dv - cf) / prev_v
        cf_sum, div_sum, prev_day, prev_v = cf_sum + cf, div_sum + dv, r.date, v
    v0, v1 = float(d.iloc[0]["market_value"]), float(d.iloc[-1]["market_value"])
    return {"start_date": start, "end_date": end, "start_value": v0, "end_value": v1, "net_cash_flow": cf_sum,
            "dividends": div_sum, "pl": v1 - v0 - cf_sum + div_sum, "return_pct": (growth - 1) * 100,
            "days": int(len(d))}


def close_on(series: pd.Series | None, day: date):
    """Last saved close on or before `day` (None if there is none - never interpolated)."""
    if series is None or series.empty:
        return None
    s = series[pd.to_datetime(series.index).date <= day]
    return float(s.iloc[-1]) if not s.empty else None


def price_return(series: pd.Series | None, start: date, end: date):
    a, b = close_on(series, start), close_on(series, end)
    return (b / a - 1) * 100 if a and b is not None else None


# ------------------------------------------------------------------ facts
@dataclass
class Report:
    period: Period
    generated_at: str
    facts: dict
    holdings: pd.DataFrame
    totals: dict
    series: dict = field(default_factory=dict)
    alerts: pd.DataFrame = field(default_factory=pd.DataFrame)
    news: list = field(default_factory=list)
    insights: list = field(default_factory=list)
    ai_text: str | None = None
    ai_note: str = ""
    sources: dict = field(default_factory=dict)
    gaps: list = field(default_factory=list)


def _r(x, n=2):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), n)


def build(db, today: date | None = None, now_utc: datetime | None = None) -> Report:
    """Every figure of the report, from the database only (no network, no AI)."""
    now_utc = now_utc or datetime.now(timezone.utc)
    today = today or now_utc.astimezone(timezone(market.NPT_OFFSET)).date()
    gaps: list[str] = []
    tx = db.transactions()
    res = portfolio.compute_positions(tx, tax.overrides_from_settings(db.get_setting))
    prices = db.latest_prices()
    valued = portfolio.value_holdings(res.holdings, prices, db.sectors(), res.dividends)
    summary = portfolio.summarize(valued, res.realized, res.dividends)
    symbols = sorted(set(tx["symbol"])) if not tx.empty else []
    closes = {}
    for s in symbols:
        h = db.history(s)
        if not h.empty:
            closes[s] = h.set_index("date")["close"]
    ih = db.history(INDEX_SYMBOL)
    index = ih.set_index("date")["close"] if not ih.empty else None
    vh = history.value_history(tx, closes)
    daily = vh.daily
    if vh.missing_symbols:
        gaps.append("No saved daily closes for " + ", ".join(vh.missing_symbols) + " on some days; those days are skipped.")
    port_days = set(pd.to_datetime(daily["date"]).dt.date) if not daily.empty else set()
    idx_days = set(pd.to_datetime(index.index).date) if index is not None else set()
    common = port_days & idx_days
    # benchmark and portfolio must be compared over the SAME dates: use days both have, when there are any
    period = pick_period(sorted(common) if pick_period(sorted(common), today).ok else sorted(port_days), today)
    if not period.ok:
        gaps.append(f"Weekly return not available: {period.reason}.")
    flows = cash_flows(tx)

    week = weekly_return(daily, flows, period.start, period.end) if period.ok else None
    prev = None
    if period.ok:
        pp = pick_period([d for d in daily["date"] if pd.Timestamp(d).date() <= period.start], period.start)
        prev = weekly_return(daily, flows, pp.start, pp.end) if pp.ok else None
    same = lambda a, b: a in idx_days and b in idx_days   # noqa: E731 - an index close on BOTH exact dates
    idx = price_return(index, period.start, period.end) if period.ok and same(period.start, period.end) else None
    idx_prev = (price_return(index, prev["start_date"], prev["end_date"])
                if prev and same(prev["start_date"], prev["end_date"]) else None)
    if index is None:
        gaps.append("NEPSE index history not saved; benchmark comparison not available.")
    elif period.ok and idx is None:
        gaps.append("NEPSE index has no saved close for the reporting dates; benchmark not available.")

    # holdings with weekly price returns
    h = valued.copy()
    if not h.empty:
        h["week_pct"] = [price_return(closes.get(s), period.start, period.end) if period.ok else None for s in h["symbol"]]
        h = h.sort_values("market_value", ascending=False, na_position="last").reset_index(drop=True)
    priced = h[h["ltp"].notna()] if not h.empty else h
    wk = priced.dropna(subset=["week_pct"]) if not priced.empty else priced
    best = wk.loc[wk["week_pct"].idxmax()] if not wk.empty else None
    worst = wk.loc[wk["week_pct"].idxmin()] if not wk.empty else None
    priced_cost = float(priced["cost_basis"].sum()) if not priced.empty else 0.0
    totals = {"market_value": summary["market_value"], "unrealized_pl": summary["unrealized_pl"],
              "unrealized_pct": summary["unrealized_pl"] / priced_cost * 100 if priced_cost else None,
              "week_pct": week["return_pct"] if week else None, "weight_pct": 100.0 if not priced.empty else None}
    if summary["unpriced_symbols"]:
        gaps.append("No downloaded price for " + ", ".join(summary["unpriced_symbols"]) + "; left out of values.")

    hist_stats = risk.portfolio_history_stats(valued, {s: c for s, c in closes.items()})
    assessment = risk.assess(valued, hist_stats)
    conc = assessment.get("metrics", {})
    prev_report = db.previous_weekly_report(str(period.end)) if period.ok else None
    prev_metrics = json.loads(prev_report["metrics"]) if prev_report else {}

    since = str(period.start) if period.ok else str(today - timedelta(days=7))
    al = db.alerts()
    if not al.empty:
        al = al[(al["created_at"].str[:10] >= since)
                | (al["resolved_at"].isna() & (al["status"] != "acknowledged"))].copy()
    news_items = _news(db, h, since)

    info = db.last_fetch_info() or {}
    stale = None
    if info.get("fetched_at"):
        stale = (now_utc - pd.Timestamp(info["fetched_at"]).to_pydatetime()) > timedelta(days=4)
        if stale:
            gaps.append("Latest saved prices are more than 4 days old.")
    facts = {
        "period": {"start": str(period.start) if period.start else None, "end": str(period.end) if period.end else None},
        "holdings_count": int(len(h)),
        "invested": _r(summary["invested_cost"]),
        "market_value": _r(summary["market_value"]),
        "unrealized_pl": _r(summary["unrealized_pl"]), "unrealized_pct": _r(totals["unrealized_pct"]),
        "realized_pl": _r(summary["realized_pl"]), "dividends_received": _r(summary["dividends_received"]),
        "week_pl": _r(week["pl"]) if week else None, "week_return_pct": _r(week["return_pct"]) if week else None,
        "week_net_cash_flow": _r(week["net_cash_flow"]) if week else None,
        "nepse_week_return_pct": _r(idx), "vs_nepse_pct_points": _r(week["return_pct"] - idx) if week and idx is not None else None,
        "prev_week_return_pct": _r(prev["return_pct"]) if prev else None, "prev_nepse_return_pct": _r(idx_prev),
        "best": {"symbol": best["symbol"], "week_pct": _r(best["week_pct"])} if best is not None else None,
        "worst": {"symbol": worst["symbol"], "week_pct": _r(worst["week_pct"])} if worst is not None else None,
        "risk_score": assessment.get("score"), "risk_level": assessment.get("level"),
        "risk_flags": assessment.get("flags", []),
        "prev_risk_score": prev_metrics.get("risk_score"),
        "largest_stock": conc.get("largest_position"), "largest_stock_pct": conc.get("largest_position_pct"),
        "top_sector": conc.get("top_sector"), "top_sector_pct": conc.get("top_sector_pct"),
        "effective_holdings": conc.get("effective_holdings"),
        "thresholds": {"max_single_stock_pct": risk.THRESHOLDS["max_single_stock_pct"],
                       "max_sector_pct": risk.THRESHOLDS["max_sector_pct"], "min_holdings": risk.THRESHOLDS["min_holdings"]},
        "alerts_in_period": int(len(al)) if not al.empty else 0,
        "critical_alerts": int((al["severity"] == "critical").sum()) if not al.empty else 0,
        "warning_alerts": int((al["severity"] == "warning").sum()) if not al.empty else 0,
        "negative_news": sum(1 for n in news_items if n["sentiment"] == "negative"),
        "stale_prices": bool(stale) if stale is not None else None,
        "unpriced": summary["unpriced_symbols"],
    }
    rep = Report(period=period, generated_at=now_utc.replace(microsecond=0).isoformat(), facts=facts,
                 holdings=h, totals=totals, alerts=al, news=news_items, gaps=gaps,
                 sources={"prices": info, "index_last": (str(max(d for d in pd.to_datetime(index.index).date if d <= (period.end or today)))
                                                          if index is not None and any(d <= (period.end or today) for d in pd.to_datetime(index.index).date) else None)})
    rep.series = {"daily": daily, "index": index, "closes": closes, "prev": prev, "week": week, "valued": valued,
                  "flows": flows}
    rep.insights = rule_insights(facts)
    return rep


def _news(db, holdings: pd.DataFrame, since: str) -> list[dict]:
    """Saved articles since `since` that name a holding, with their SAVED sentiment (no AI call)."""
    try:
        arts = db.news_articles(since=since)
    except Exception:  # noqa: BLE001
        return []
    if arts.empty or holdings is None or holdings.empty:
        return []
    ids = list(arts["id"])
    res = news.cached_results(ids, db.get_cached, "Nepali", db.get_cached_many)
    res.update(news.cached_results(ids, db.get_cached, "English", db.get_cached_many))
    frame = news.build_frame(arts, res)
    m = news.match_holdings(frame, holdings, dict(zip(arts["id"], arts["body"])))
    m = m[m["match"] == "direct"]
    by = frame.set_index("id")
    out = []
    for aid, g in m.groupby("id"):
        r = by.loc[aid]
        out.append({"title": str(r["title"]), "source": str(r["source"]), "url": r["url"] if isinstance(r["url"], str) else None,
                    "date": str(r["date"]) if pd.notna(r["date"]) else None, "sentiment": r["sentiment"] or "not analysed",
                    "symbols": sorted(g["symbol"])})
    return sorted(out, key=lambda x: x["date"] or "", reverse=True)[:12]


def _pp(x, sign=True):
    return NA if x is None else (f"{x:+.2f}%" if sign else f"{x:.2f}%")


def rule_insights(f: dict) -> list[tuple[str, str]]:
    """Deterministic summary sentences (title, text) - always in the report, AI or not."""
    out = []
    if f["week_return_pct"] is not None:
        txt = f"Your holdings returned {_pp(f['week_return_pct'])} this week (cash-flow adjusted)"
        if f["vs_nepse_pct_points"] is not None:
            side = "ahead of" if f["vs_nepse_pct_points"] >= 0 else "behind"
            txt += f", {abs(f['vs_nepse_pct_points']):.2f} percentage points {side} the NEPSE index ({_pp(f['nepse_week_return_pct'])})"
        out.append(("Performance", txt + "."))
    else:
        out.append(("Performance", "The weekly return is not available yet: it needs at least one week of saved daily closes."))
    if f["best"] and f["worst"] and f["best"]["symbol"] != f["worst"]["symbol"]:
        out.append(("Movers", f"Best: {f['best']['symbol']} {_pp(f['best']['week_pct'])}. Worst: {f['worst']['symbol']} {_pp(f['worst']['week_pct'])}."))
    t = f["thresholds"]
    if f["largest_stock_pct"] and f["largest_stock_pct"] > t["max_single_stock_pct"]:
        out.append(("Concentration", f"{f['largest_stock']} is {f['largest_stock_pct']:.1f}% of the portfolio (rule: above {t['max_single_stock_pct']:.0f}% is concentrated)."))
    if f["top_sector_pct"] and f["top_sector_pct"] > t["max_sector_pct"]:
        out.append(("Sector", f"{f['top_sector']} is {f['top_sector_pct']:.1f}% of the portfolio (rule: above {t['max_sector_pct']:.0f}%)."))
    if f["risk_score"] is not None:
        chg = "" if f["prev_risk_score"] is None else f" (previous report: {f['prev_risk_score']})"
        out.append(("Risk", f"Rule-based risk score {f['risk_score']}/100, {f['risk_level']}{chg}."))
    if f["critical_alerts"] or f["warning_alerts"]:
        out.append(("Alerts", f"{f['critical_alerts']} critical and {f['warning_alerts']} warning alert(s) in the period."))
    if f["negative_news"]:
        out.append(("News", f"{f['negative_news']} saved article(s) about your holdings were classified as negative in tone."))
    return out


# ------------------------------------------------------------------ AI (one call, cached, validated)
AI_SYSTEM = f"""You explain a weekly NEPSE portfolio report to a retail investor in plain English.
You receive FACTS as JSON, computed by Python. Rules:
- Use only the facts. Never calculate, estimate, round differently or invent any number, price, date or
  reason. Quote numbers exactly as they appear in the facts. If a fact is null, say it is not available.
- Never tell the investor to buy, sell or hold a specific stock, and never give price targets. Rebalancing
  may only be discussed as hypothetical considerations (e.g. "a portfolio this concentrated could ...").
- Explain causes only when the facts support them; otherwise say the data does not show why.
- 5 short bullet points starting with "- " and a bold label: performance, benchmark, risks,
  diversification, hypothetical rebalancing considerations, what needs attention. No headings, no tables.
- End with exactly: {ai.DISCLAIMER}"""

_NUM = re.compile(r"(?<![A-Za-z])[-+]?\d[\d,]*(?:\.\d+)?")


def _allowed_numbers(obj) -> set[str]:
    out: set[str] = set()

    def add(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return
        if not math.isfinite(v):
            return
        for n in (0, 1, 2):
            out.add(f"{abs(round(v, n)):.{n}f}".rstrip("0").rstrip(".") if n else str(int(abs(round(v)))))

    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
        elif isinstance(o, bool) or o is None:
            return
        elif isinstance(o, (int, float)):
            add(o)
        elif isinstance(o, str):
            for m in _NUM.findall(o):
                add(m.replace(",", ""))
    walk(obj)
    out.update({"0", "1", "100", "5"})            # "5 points", "100" (score scale), "one"/"zero"
    return out


def check_numbers(text: str, facts: dict) -> list[str]:
    """Numbers in the AI text that do not appear in the facts (empty list = every number is supported)."""
    allowed = _allowed_numbers(facts)
    bad = []
    for m in _NUM.findall(text.replace(ai.DISCLAIMER, "")):
        v = m.replace(",", "").lstrip("+-")
        norm = v.rstrip("0").rstrip(".") if "." in v else v
        if norm not in allowed and v not in allowed:
            bad.append(m)
    return bad


def ai_facts(f: dict) -> dict:
    """The facts as the report shows them (Rs. with Nepali grouping, % with 2 decimals), so Claude quotes
    them exactly as the reader sees them. Claude's numbers are checked against these strings."""
    from nepse.formatting import npr
    rs = lambda v, sign=False: None if v is None else npr(v, 0, sign=sign)   # noqa: E731
    pc = lambda v: None if v is None else f"{v:+.2f}%"                       # noqa: E731
    sh = lambda v: None if v is None else f"{v:.2f}%"                        # noqa: E731
    return {
        "period": f["period"], "holdings_count": f["holdings_count"],
        "invested": rs(f["invested"]), "market_value": rs(f["market_value"]),
        "unrealized_pl": rs(f["unrealized_pl"], True), "unrealized_pct": pc(f["unrealized_pct"]),
        "realized_pl": rs(f["realized_pl"], True), "dividends_received": rs(f["dividends_received"]),
        "week_pl": rs(f["week_pl"], True), "week_return_pct": pc(f["week_return_pct"]),
        "nepse_week_return_pct": pc(f["nepse_week_return_pct"]),
        "vs_nepse_percentage_points": None if f["vs_nepse_pct_points"] is None else f"{f['vs_nepse_pct_points']:+.2f}",
        "prev_week_return_pct": pc(f["prev_week_return_pct"]), "prev_nepse_return_pct": pc(f["prev_nepse_return_pct"]),
        "best_this_week": None if not f["best"] else f"{f['best']['symbol']} {pc(f['best']['week_pct'])}",
        "worst_this_week": None if not f["worst"] else f"{f['worst']['symbol']} {pc(f['worst']['week_pct'])}",
        "risk_score": f["risk_score"], "risk_level": f["risk_level"], "prev_risk_score": f["prev_risk_score"],
        "risk_flags": f["risk_flags"],
        "largest_stock": None if not f["largest_stock"] else f"{f['largest_stock']} {sh(f['largest_stock_pct'])}",
        "largest_sector": None if not f["top_sector"] else f"{f['top_sector']} {sh(f['top_sector_pct'])}",
        "effective_holdings": None if f["effective_holdings"] is None else f"{f['effective_holdings']:.1f}",
        "rules": {"single_stock_above": f"{f['thresholds']['max_single_stock_pct']:.0f}%",
                  "sector_above": f"{f['thresholds']['max_sector_pct']:.0f}%",
                  "min_holdings": f["thresholds"]["min_holdings"]},
        "alerts_in_period": f["alerts_in_period"], "critical_alerts": f["critical_alerts"],
        "warning_alerts": f["warning_alerts"], "negative_news_articles": f["negative_news"],
        "prices_stale": f["stale_prices"], "unpriced_stocks": f["unpriced"],
    }


def ai_summary(rep: Report, db, api_key: str | None, model: str = ai.DEFAULT_MODEL, client=None) -> tuple[str | None, str]:
    """(text, note). One cached call per distinct set of facts; the text is dropped if it fails validation."""
    shown = ai_facts(rep.facts)
    payload = json.dumps(shown, sort_keys=True, default=str, ensure_ascii=False)
    key = f"weekly:{PROMPT_VERSION}:{model}:" + hashlib.sha256(payload.encode()).hexdigest()
    cached = db.get_cached(key)
    if cached:
        return cached["text"], "Saved AI summary reused (same figures, no new API call)."
    if not (api_key or client):
        return None, "No Claude API key; the rule-based summary is shown instead."
    try:
        resp = ai.call_claude(AI_SYSTEM, "FACTS:\n" + payload, api_key, model, max_tokens=2000, client=client)
        text = ai.response_text(resp)
        if getattr(resp, "stop_reason", None) == "max_tokens":
            return None, "Claude's text was cut off before the end, so it was not used; the rule-based summary is shown instead."
    except Exception as e:  # noqa: BLE001
        return None, f"Claude was not available ({str(e)[:160]}); the rule-based summary is shown instead."
    bad = check_numbers(text, shown)
    if bad:
        return None, ("Claude's text was not used because it contained numbers that are not in the computed "
                      f"figures ({', '.join(bad[:5])}); the rule-based summary is shown instead.")
    text = ai.with_disclaimer(text)
    db.save_cached(key, {"text": text, "model": model})
    return text, f"Written by Claude ({model}) from the computed figures; every number was checked against them."


# ------------------------------------------------------------------ SVG charts (no external library)
def _e(s) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def _fmt_rs(v, dec=0) -> str:
    from nepse.formatting import npr
    return npr(v, dec)


def line_chart(series: list[tuple[str, list, str]], title: str, y_suffix: str = "", w=760, h=260, dashed=()) -> str:
    """series: [(name, [(date, value)], colour)]. Gaps are not filled."""
    pts = [(d, v) for _, s, _ in series for d, v in s if v is not None]
    if len(pts) < 2:
        return f'<div class="empty">{_e(title)}: not enough saved data for a chart.</div>'
    xs = sorted({pd.Timestamp(d) for d, _ in pts})
    x0, x1 = xs[0], xs[-1]
    vals = [v for _, v in pts]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.08 or abs(hi) * 0.02 or 1
    lo, hi = lo - pad, hi + pad
    L, R, T, B = 64, 16, 30, 34
    sx = lambda d: L + (pd.Timestamp(d) - x0).days / max((x1 - x0).days, 1) * (w - L - R)   # noqa: E731
    sy = lambda v: T + (hi - v) / (hi - lo) * (h - T - B)                                    # noqa: E731
    g = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{_e(title)}" class="chart">',
         f'<text x="{L}" y="18" class="ct">{_e(title)}</text>']
    for i in range(5):
        v = lo + (hi - lo) * i / 4
        y = sy(v)
        lab = f"{v:,.0f}" if abs(hi) >= 1000 else f"{v:.1f}"
        g.append(f'<line x1="{L}" x2="{w - R}" y1="{y:.1f}" y2="{y:.1f}" class="grid"/>'
                 f'<text x="{L - 6}" y="{y + 4:.1f}" class="ax" text-anchor="end">{lab}{_e(y_suffix)}</text>')
    for i in range(5):
        d = x0 + (x1 - x0) * i / 4
        g.append(f'<text x="{sx(d):.1f}" y="{h - 12}" class="ax" text-anchor="middle">{d:%d %b}</text>')
    lx = w - R - 190 * len(series)
    for name, s, col in series:
        s = [(d, v) for d, v in s if v is not None]
        if len(s) < 2:
            continue
        path = " ".join(f"{'M' if i == 0 else 'L'}{sx(d):.1f},{sy(v):.1f}" for i, (d, v) in enumerate(s))
        dash = ' stroke-dasharray="5 4"' if name in dashed else ""
        g.append(f'<path d="{path}" fill="none" stroke="{col}" stroke-width="2.2"{dash}/>')
        g.append(f'<rect x="{lx}" y="10" width="12" height="3" fill="{col}"/>'
                 f'<text x="{lx + 16}" y="15" class="ax">{_e(name)}</text>')
        lx += 190
    g.append("</svg>")
    return "".join(g)


def hbar_chart(items: list[tuple[str, float | None]], title: str, suffix="%", threshold=None, signed=True,
               w=760, row=26) -> str:
    items = [(k, v) for k, v in items if v is not None]
    if not items:
        return f'<div class="empty">{_e(title)}: not available.</div>'
    h = 40 + row * len(items) + 20
    L, R = 130, 70
    vmax = max([abs(v) for _, v in items] + [abs(threshold or 0)]) or 1
    neg = signed and any(v < 0 for _, v in items)
    zero = L + (w - L - R) / 2 if neg else L
    scale = ((w - L - R) / 2 if neg else (w - L - R)) / vmax
    g = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{_e(title)}" class="chart">',
         f'<text x="{L}" y="18" class="ct">{_e(title)}</text>']
    for i, (k, v) in enumerate(items):
        y = 34 + i * row
        col = (GAIN if v >= 0 else LOSS) if signed else PALETTE[0]
        x = zero if v >= 0 else zero + v * scale
        g.append(f'<text x="{L - 8}" y="{y + 15}" class="ax" text-anchor="end">{_e(k)}</text>'
                 f'<rect x="{x:.1f}" y="{y + 3}" width="{max(abs(v) * scale, 1):.1f}" height="{row - 9}" rx="3" fill="{col}"/>'
                 f'<text x="{(zero + v * scale + (6 if v >= 0 else -6)):.1f}" y="{y + 15}" class="sv" '
                 f'text-anchor="{"start" if v >= 0 else "end"}">{v:+.2f}{suffix}</text>' if signed else
                 f'<text x="{L - 8}" y="{y + 15}" class="ax" text-anchor="end">{_e(k)}</text>'
                 f'<rect x="{x:.1f}" y="{y + 3}" width="{max(abs(v) * scale, 1):.1f}" height="{row - 9}" rx="3" fill="{col}"/>'
                 f'<text x="{zero + v * scale + 6:.1f}" y="{y + 15}" class="sv">{v:.1f}{suffix}</text>')
    g.append(f'<line x1="{zero:.1f}" x2="{zero:.1f}" y1="30" y2="{h - 16}" stroke="{MUTED}"/>')
    if threshold is not None:
        tx = zero + threshold * scale
        g.append(f'<line x1="{tx:.1f}" x2="{tx:.1f}" y1="30" y2="{h - 16}" stroke="{LOSS}" stroke-dasharray="3 3"/>'
                 f'<text x="{tx + 4:.1f}" y="{h - 4}" class="ax" fill="{LOSS}">rule {threshold:g}{suffix}</text>')
    g.append("</svg>")
    return "".join(g)


def group_bars(groups: list[tuple[str, list[tuple[str, float | None, str]]]], title: str, w=760, h=240) -> str:
    """Week vs previous week, portfolio vs NEPSE. Missing values are labelled, not drawn as 0."""
    vals = [v for _, bars in groups for _, v, _ in bars if v is not None]
    if not vals:
        return f'<div class="empty">{_e(title)}: not available.</div>'
    vmax = max(abs(v) for v in vals) or 1
    L, T, B = 50, 34, 40
    mid = T + (h - T - B) / 2
    scale = (h - T - B) / 2 / vmax
    gw = (w - L - 20) / len(groups)
    g = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{_e(title)}" class="chart">',
         f'<text x="{L}" y="18" class="ct">{_e(title)}</text>',
         f'<line x1="{L}" x2="{w - 20}" y1="{mid:.1f}" y2="{mid:.1f}" stroke="{MUTED}"/>']
    for gi, (gname, bars) in enumerate(groups):
        bw = gw / (len(bars) + 1.2)
        for bi, (bname, v, col) in enumerate(bars):
            x = L + gi * gw + bw * (bi + 0.6)
            if v is None:
                g.append(f'<text x="{x + bw / 2:.1f}" y="{mid - 6:.1f}" class="ax" text-anchor="middle">n/a</text>')
            else:
                y = mid - max(v, 0) * scale
                g.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw * 0.9:.1f}" height="{max(abs(v) * scale, 1):.1f}" rx="3" fill="{col}"/>'
                         f'<text x="{x + bw * 0.45:.1f}" y="{(y - 5) if v >= 0 else (mid + abs(v) * scale + 13):.1f}" '
                         f'class="sv" text-anchor="middle">{v:+.2f}%</text>')
            g.append(f'<text x="{x + bw * 0.45:.1f}" y="{h - 22}" class="ax" text-anchor="middle">{_e(bname)}</text>')
        g.append(f'<text x="{L + gi * gw + gw / 2:.1f}" y="{h - 6}" class="ct2" text-anchor="middle">{_e(gname)}</text>')
    g.append("</svg>")
    return "".join(g)


def donut(items: list[tuple[str, float]], title: str, w=360, h=250) -> str:
    items = [(k, v) for k, v in items if v and v > 0]
    if not items:
        return f'<div class="empty">{_e(title)}: not available.</div>'
    items = sorted(items, key=lambda x: -x[1])
    if len(items) > 7:
        items = items[:6] + [("Others", sum(v for _, v in items[6:]))]
    total = sum(v for _, v in items)
    cx, cy, r, rw = 95, 135, 78, 26
    g = [f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{_e(title)}" class="chart">',
         f'<text x="10" y="18" class="ct">{_e(title)}</text>']
    a0 = -math.pi / 2
    for i, (k, v) in enumerate(items):
        a1 = a0 + v / total * 2 * math.pi
        col = PALETTE[i % len(PALETTE)]
        if len(items) == 1:
            g.append(f'<circle cx="{cx}" cy="{cy}" r="{r - rw / 2}" fill="none" stroke="{col}" stroke-width="{rw}"/>')
        else:
            large = 1 if a1 - a0 > math.pi else 0
            p = lambda a, rr: (cx + rr * math.cos(a), cy + rr * math.sin(a))   # noqa: E731
            (x0, y0), (x1, y1) = p(a0, r), p(a1, r)
            (x2, y2), (x3, y3) = p(a1, r - rw), p(a0, r - rw)
            g.append(f'<path d="M{x0:.1f},{y0:.1f} A{r},{r} 0 {large} 1 {x1:.1f},{y1:.1f} L{x2:.1f},{y2:.1f} '
                     f'A{r - rw},{r - rw} 0 {large} 0 {x3:.1f},{y3:.1f} Z" fill="{col}" stroke="#fff" stroke-width="1.5"/>')
        g.append(f'<rect x="200" y="{44 + i * 26}" width="11" height="11" rx="2" fill="{col}"/>'
                 f'<text x="217" y="{54 + i * 26}" class="ax">{_e(k[:16])} {v / total * 100:.1f}%</text>')
        a0 = a1
    g.append(f'<text x="{cx}" y="{cy + 5}" class="ct2" text-anchor="middle">{len(items)}</text></svg>')
    return "".join(g)


# ------------------------------------------------------------------ HTML
CSS = """
:root{--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--card:#fff;--bg:#f8fafc;--accent:#1d4ed8;--gain:#15803d;--loss:#b91c1c;--soft:#eff6ff}
@media (prefers-color-scheme:dark){:root{--ink:#e2e8f0;--muted:#94a3b8;--line:#1e293b;--card:#0f172a;--bg:#020617;--accent:#60a5fa;--gain:#4ade80;--loss:#f87171;--soft:#172554}
 .chart{background:#fff;border-radius:8px}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 -apple-system,"Segoe UI",Inter,Roboto,Helvetica,Arial,sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:1080px;margin:0 auto;padding:24px 16px 48px}
header.top{border-bottom:3px solid var(--accent);padding-bottom:14px;margin-bottom:18px;display:flex;flex-wrap:wrap;gap:12px;justify-content:space-between;align-items:flex-end}
.brand{font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--accent);font-size:12px}
h1{margin:2px 0 4px;font-size:28px;letter-spacing:-.02em}h2{font-size:18px;margin:30px 0 10px;padding-bottom:6px;border-bottom:1px solid var(--line)}
.meta{color:var(--muted);font-size:13px}.meta b{color:var(--ink)}
.pill{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:600}
.pill.ok{background:#dcfce7;color:#166534}.pill.warn{background:#fef3c7;color:#92400e}.pill.bad{background:#fee2e2;color:#991b1b}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px}
.lbl{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.04em}.val{font-size:21px;font-weight:700;margin-top:2px}
.sub{color:var(--muted);font-size:12px}.pos{color:var(--gain)}.neg{color:var(--loss)}
.summary{background:var(--soft);border-left:4px solid var(--accent);border-radius:8px;padding:12px 16px}
.summary li{margin:6px 0}.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}
svg.chart{width:100%;height:auto;display:block}.ct{font:600 13px sans-serif;fill:#0f172a}.ct2{font:600 12px sans-serif;fill:#0f172a}
.ax{font:11px sans-serif;fill:#475569}.sv{font:600 11px sans-serif;fill:#0f172a}.grid{stroke:#e2e8f0}
table{border-collapse:collapse;width:100%;font-size:13px;background:var(--card)}th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{background:var(--bg);color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.03em}
th:nth-child(-n+2),td:nth-child(-n+2){text-align:left}tr.total td{font-weight:700;background:var(--soft);border-top:2px solid var(--accent)}
.scroll{overflow-x:auto;border:1px solid var(--line);border-radius:12px}
.sev{font-weight:700;font-size:11px;text-transform:uppercase}.sev.critical{color:var(--loss)}.sev.warning{color:#b45309}.sev.info{color:var(--accent)}
.empty{color:var(--muted);padding:18px;border:1px dashed var(--line);border-radius:8px;text-align:center}
.ai{border-left:4px solid #7c3aed;background:var(--card);border-radius:8px;padding:10px 16px}.ai .tag{color:#7c3aed;font-weight:700;font-size:12px}
.note{color:var(--muted);font-size:12px}a{color:var(--accent)}
.btn{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:8px;padding:7px 12px;cursor:pointer;font-weight:600}
@media print{body{background:#fff;color:#000}.btn{display:none}.panel,.card,table,svg{break-inside:avoid}h2{break-after:avoid}.scroll{overflow:visible;border:0}
 @page{size:A4;margin:12mm}.wrap{max-width:none;padding:0}}
@media (max-width:640px){h1{font-size:22px}.val{font-size:18px}}
"""


def _cls(v) -> str:
    return "" if v is None else ("pos" if v > 0 else "neg" if v < 0 else "")


def _kpi(label, value, sub="", cls="") -> str:
    return f'<div class="card"><div class="lbl">{_e(label)}</div><div class="val {cls}">{_e(value)}</div><div class="sub">{_e(sub)}</div></div>'


def _rs(v, sign=False, dec=0):
    from nepse.formatting import npr
    return NA if v is None else npr(v, dec, sign=sign)


def _md_bullets(text: str) -> str:
    """Escaped AI text -> list items; **bold** kept, nothing else interpreted."""
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.strip("*_ ") == ai.DISCLAIMER:
            continue
        line = line[2:] if line.startswith(("- ", "* ")) else line
        esc = _e(line)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", esc)
        items.append(f"<li>{esc}</li>")
    return "<ul>" + "".join(items) + "</ul>"


def render_html(rep: Report) -> str:
    f, p = rep.facts, rep.period
    npt = pd.Timestamp(rep.generated_at).tz_convert("Asia/Kathmandu").strftime("%Y-%m-%d %H:%M")
    info = rep.sources.get("prices") or {}
    stale = f["stale_prices"]
    fresh = ('<span class="pill bad">No prices downloaded</span>' if stale is None else
             '<span class="pill warn">Prices are stale</span>' if stale else '<span class="pill ok">Prices up to date</span>')
    period_txt = f"{p.start} to {p.end}" if p.ok else f"Not available ({p.reason})"
    out = [f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<title>Weekly Portfolio Report - {_e(p.end or "")}</title><style>{CSS}</style></head><body><div class="wrap">',
           '<header class="top"><div><div class="brand">NEPSE Portfolio Insights</div><h1>Weekly Portfolio Report</h1>'
           f'<div class="meta">Reporting period <b>{_e(period_txt)}</b> &middot; {f["holdings_count"]} holdings</div>'
           f'<div class="meta">Generated <b>{_e(npt)} NPT</b> &middot; latest market date <b>{_e(info.get("market_as_of") or NA)}</b> '
           f'({_e(info.get("source") or "no source")}) &middot; {fresh}</div></div>'
           '<button class="btn" onclick="window.print()">Print / Save as PDF</button></header>']

    out.append('<h2>Executive summary</h2><div class="summary"><ul>' +
               "".join(f"<li><b>{_e(t)}:</b> {_e(x)}</li>" for t, x in rep.insights) + "</ul></div>")

    wr, ix, vs = f["week_return_pct"], f["nepse_week_return_pct"], f["vs_nepse_pct_points"]
    best, worst = f["best"], f["worst"]
    out.append('<h2>Key performance indicators</h2><div class="cards">' + "".join([
        _kpi("Total investment", _rs(f["invested"]), "cost of shares held (FIFO, incl. fees)"),
        _kpi("Market value", _rs(f["market_value"]), "at latest downloaded prices"),
        _kpi("Weekly P/L", _rs(f["week_pl"], sign=True), "after buys/sells, incl. dividends", _cls(f["week_pl"])),
        _kpi("Weekly return", _pp(wr), "time-weighted, cash-flow adjusted", _cls(wr)),
        _kpi("NEPSE index", _pp(ix), "same dates", _cls(ix)),
        _kpi("vs NEPSE", NA if vs is None else f"{vs:+.2f} pp", "outperformed" if vs and vs > 0 else "underperformed" if vs and vs < 0 else "", _cls(vs)),
        _kpi("Unrealized P/L", _rs(f["unrealized_pl"], sign=True), _pp(f["unrealized_pct"]), _cls(f["unrealized_pl"])),
        _kpi("Realized P/L", _rs(f["realized_pl"], sign=True), "all sales, before CGT", _cls(f["realized_pl"])),
        _kpi("Best this week", f"{best['symbol']} {_pp(best['week_pct'])}" if best else NA, "price return", _cls(best["week_pct"]) if best else ""),
        _kpi("Worst this week", f"{worst['symbol']} {_pp(worst['week_pct'])}" if worst else NA, "price return", _cls(worst["week_pct"]) if worst else ""),
        _kpi("Risk score", NA if f["risk_score"] is None else f"{f['risk_score']}/100", f["risk_level"] or ""),
    ]) + "</div>")

    # performance
    daily, index = rep.series.get("daily"), rep.series.get("index")
    charts = []
    if daily is not None and not daily.empty and index is not None:
        d = daily.assign(date=pd.to_datetime(daily["date"])).sort_values("date").tail(60)
        # cash-flow adjusted portfolio index (base 100) vs NEPSE (base 100) from the same first date
        flows = cash_flows_from(rep)
        lvl, base_day, out_pts = 100.0, None, []
        prev_v = prev_day = None
        for r in d.itertuples():
            day = r.date.date()
            if prev_v:
                w = flows[(flows["date"] > prev_day) & (flows["date"] <= day)]
                lvl *= (r.market_value + w["dividends"].sum() - (w["invest"].sum() - w["proceeds"].sum())) / prev_v
            out_pts.append((day, lvl))
            prev_v, prev_day = r.market_value, day
            base_day = base_day or day
        i0 = close_on(index, base_day) if base_day else None
        idx_pts = [(dd, close_on(index, dd) / i0 * 100) for dd, _ in out_pts] if i0 else []
        charts.append(line_chart([("Portfolio (cash-flow adjusted)", out_pts, ACCENT), ("NEPSE index", idx_pts, "#d97706")],
                                 "Portfolio vs NEPSE index (base 100)"))
    else:
        charts.append('<div class="empty">Portfolio vs NEPSE: needs saved daily closes and NEPSE index history.</div>')
    charts.append(group_bars([("This week", [("Portfolio", wr, ACCENT), ("NEPSE", ix, "#d97706")]),
                              ("Previous week", [("Portfolio", f["prev_week_return_pct"], ACCENT),
                                                 ("NEPSE", f["prev_nepse_return_pct"], "#d97706")])],
                             "Weekly return comparison"))
    if daily is not None and not daily.empty:
        d = daily.assign(date=pd.to_datetime(daily["date"])).sort_values("date").tail(90)
        charts.append(line_chart([("Market value", list(zip(d["date"], d["market_value"])), ACCENT),
                                  ("Cost basis", list(zip(d["date"], d["cost"])), MUTED)],
                                 "Portfolio value over time (NPR, saved closes)", dashed=("Cost basis",)))
    h = rep.holdings
    if not h.empty:
        charts.append(hbar_chart(sorted([(r.symbol, r.week_pct) for r in h.itertuples()], key=lambda x: -(x[1] or -1e9)),
                                 "Weekly price return by stock (%)"))
    prev_txt = ("Previous week: portfolio " + _pp(f["prev_week_return_pct"]) + ", NEPSE " + _pp(f["prev_nepse_return_pct"]) + ".")
    out.append('<h2>Performance analysis</h2><div class="panel">' + "".join(charts) + f'<p class="note">{_e(prev_txt)} '
               'Weekly return = chained daily (value + dividends - net money put in) / previous value; buying or selling does not count as gain.</p></div>')

    # allocation
    priced = h[h["ltp"].notna()] if not h.empty else h
    if not priced.empty:
        sec = priced.groupby("sector")["market_value"].sum()
        out.append('<h2>Portfolio allocation</h2><div class="grid2"><div class="panel">' +
                   donut(list(zip(priced["symbol"], priced["market_value"])), "By stock") + '</div><div class="panel">' +
                   donut(list(sec.items()), "By sector") + "</div></div>")
        t = f["thresholds"]
        eff = f["effective_holdings"]
        div_txt = ("well spread" if eff and eff >= t["min_holdings"] else "concentrated") if eff else NA
        out.append('<div class="cards" style="margin-top:10px">' + "".join([
            _kpi("Largest stock", f"{f['largest_stock']} {f['largest_stock_pct']:.1f}%" if f["largest_stock"] else NA, f"rule: above {t['max_single_stock_pct']:.0f}%",
                 "neg" if (f["largest_stock_pct"] or 0) > t["max_single_stock_pct"] else ""),
            _kpi("Largest sector", f"{f['top_sector']} {f['top_sector_pct']:.1f}%" if f["top_sector"] else NA, f"rule: above {t['max_sector_pct']:.0f}%",
                 "neg" if (f["top_sector_pct"] or 0) > t["max_sector_pct"] else ""),
            _kpi("Effective holdings", NA if eff is None else f"{eff:.1f}", f"diversification: {div_txt} (1 / sum of squared weights)"),
        ]) + "</div>")
        out.append('<div class="panel" style="margin-top:10px">' + hbar_chart(
            [(k, float(v / sec.sum() * 100)) for k, v in sec.sort_values(ascending=False).items()],
            "Sector allocation (% of portfolio)", threshold=t["max_sector_pct"], signed=False) + "</div>")

    # holdings table
    out.append('<h2>Holdings</h2>')
    if h.empty:
        out.append('<div class="empty">No holdings.</div>')
    else:
        rows = []
        for r in h.itertuples():
            rows.append("<tr>" + "".join([
                f"<td><b>{_e(r.symbol)}</b></td>", f"<td>{_e(r.sector)}</td>", f"<td>{r.units:,.0f}</td>",
                f"<td>{_rs(r.avg_cost, dec=2)}</td>", f"<td>{_rs(r.ltp if pd.notna(r.ltp) else None, dec=2)}</td>",
                f"<td>{_rs(r.market_value if pd.notna(r.market_value) else None)}</td>",
                f'<td class="{_cls(r.unrealized_pl if pd.notna(r.unrealized_pl) else None)}">{_rs(r.unrealized_pl if pd.notna(r.unrealized_pl) else None, sign=True)}</td>',
                f'<td class="{_cls(r.unrealized_pct if pd.notna(r.unrealized_pct) else None)}">{_pp(r.unrealized_pct if pd.notna(r.unrealized_pct) else None)}</td>',
                f'<td class="{_cls(r.week_pct)}">{_pp(r.week_pct)}</td>',
                f"<td>{_pp(r.weight_pct if pd.notna(r.weight_pct) else None, sign=False)}</td>"]) + "</tr>")
        t = rep.totals
        rows.append('<tr class="total"><td>Total</td><td></td><td></td><td></td><td></td>'
                    f'<td>{_rs(t["market_value"])}</td><td class="{_cls(t["unrealized_pl"])}">{_rs(t["unrealized_pl"], sign=True)}</td>'
                    f'<td class="{_cls(t["unrealized_pct"])}">{_pp(t["unrealized_pct"])}</td>'
                    f'<td class="{_cls(t["week_pct"])}">{_pp(t["week_pct"])}</td><td>{_pp(t["weight_pct"], sign=False)}</td></tr>')
        out.append('<div class="scroll"><table><thead><tr><th>Symbol</th><th>Sector</th><th>Units</th><th>Avg cost</th>'
                   '<th>Close</th><th>Market value</th><th>P/L</th><th>P/L %</th><th>Week %</th><th>Weight %</th></tr></thead>'
                   f'<tbody>{"".join(rows)}</tbody></table></div>'
                   '<p class="note">Close = latest downloaded price. Week % = price change over the reporting period; the total row shows '
                   'the portfolio\'s cash-flow adjusted weekly return. P/L % total = total P/L / cost of priced holdings.</p>')

    # risk
    chg = "" if f["prev_risk_score"] is None or f["risk_score"] is None else f" ({f['risk_score'] - f['prev_risk_score']:+d} vs previous report)"
    flags = "".join(f"<li>{_e(x)}</li>" for x in f["risk_flags"]) or "<li>No rule-based risk flags.</li>"
    out.append(f'<h2>Risk assessment</h2><div class="cards">{_kpi("Risk score", NA if f["risk_score"] is None else str(f["risk_score"]) + "/100", (f["risk_level"] or "") + chg)}'
               f'{_kpi("Single-stock rule", "above " + str(int(f["thresholds"]["max_single_stock_pct"])) + "%", "largest " + _pp(f["largest_stock_pct"], sign=False))}'
               f'{_kpi("Sector rule", "above " + str(int(f["thresholds"]["max_sector_pct"])) + "%", "largest " + _pp(f["top_sector_pct"], sign=False))}</div>'
               f'<div class="panel" style="margin-top:10px"><b>Threshold violations and flags</b><ul>{flags}</ul></div>')

    # alerts
    al = rep.alerts
    out.append("<h2>Portfolio alerts</h2>")
    if al is None or al.empty:
        out.append('<div class="empty">No alerts in the period and no unresolved conditions.</div>')
    else:
        from nepse import i18n
        ui = i18n.UI("en")
        rows = "".join(f'<tr><td><span class="sev {_e(r.severity)}">{_e(r.severity)}</span></td><td>{_e(r.symbol or "-")}</td>'
                       f'<td style="text-align:left;white-space:normal">{_e(alerts.render(r, ui))}</td>'
                       f'<td>{_e(str(r.created_at)[:10])}</td><td>{"open" if not isinstance(r.resolved_at, str) else "cleared"}</td></tr>'
                       for r in al.sort_values("severity", key=lambda s: s.map({"critical": 0, "warning": 1, "info": 2})).head(25).itertuples())
        out.append('<div class="scroll"><table><thead><tr><th>Severity</th><th>Stock</th><th style="text-align:left">Alert and threshold</th>'
                   f'<th>Date</th><th>Condition</th></tr></thead><tbody>{rows}</tbody></table></div>')

    # news
    out.append("<h2>News and sentiment</h2>")
    if not rep.news:
        out.append('<div class="empty">No saved news about your holdings in the period.</div>')
    else:
        rows = []
        for n in rep.news:
            title = _e(n["title"])
            link = (f'<a href="{_e(n["url"])}" rel="noopener noreferrer nofollow" target="_blank">{title}</a>'
                    if n.get("url") and str(n["url"]).startswith(("https://", "http://")) else title)
            s = n["sentiment"]
            rows.append(f'<tr><td>{_e(n["date"] or "-")}</td><td>{_e(", ".join(n["symbols"]))}</td>'
                        f'<td style="text-align:left;white-space:normal">{link}</td><td>{_e(n["source"])}</td>'
                        f'<td class="{"neg" if s == "negative" else "pos" if s == "positive" else ""}">{_e(s)}</td></tr>')
        out.append('<div class="scroll"><table><thead><tr><th>Date</th><th>Stocks</th><th style="text-align:left">Headline</th><th>Source</th>'
                   f'<th>Tone</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
                   '<p class="note">Article text is third-party content shown as data. Tone was classified earlier on the News page '
                   '(saved result, no new AI call); it describes the article, not a price forecast.</p>')

    # AI
    out.append("<h2>Advisor insights</h2>")
    if rep.ai_text:
        out.append(f'<div class="ai"><div class="tag">AI-WRITTEN EXPLANATION OF THE FIGURES ABOVE</div>{_md_bullets(rep.ai_text)}'
                   f'<p class="note">{_e(rep.ai_note)}</p></div>')
    else:
        out.append(f'<div class="empty">{_e(rep.ai_note or "AI summary not requested.")}</div>')

    # sources
    gaps = "".join(f"<li>{_e(g)}</li>" for g in rep.gaps) or "<li>None found.</li>"
    out.append('<h2>Data sources and limitations</h2><div class="panel note"><ul>'
               f'<li>Prices: {_e(info.get("source") or "none")} (market date {_e(info.get("market_as_of") or NA)}, downloaded {_e(info.get("fetched_at") or NA)} UTC). '
               f'Daily closes and NEPSE index: MeroLagani (latest saved index date {_e(rep.sources.get("index_last") or NA)}). Prices are never estimated.</li>'
               '<li>Returns: time-weighted and cash-flow adjusted (see the note under Performance). Stock week % is the price change only. '
               'Days without a saved close for every held stock are skipped, never filled in. Daily bars use the existing '
               'MeroLagani date conversion, which can label a session one day late; the portfolio and the index use the same dates.</li>'
               '<li>Fees and CGT rates are built into the app and should be checked against your broker bill.</li>'
               '<li>AI: at most one Claude call per report, given only the computed figures; its numbers are checked against them.</li>'
               f'<li>Missing or stale data:<ul>{gaps}</ul></li>'
               f'<li><b>{_e(ai.DISCLAIMER)}</b> No trade is ever placed by this app.</li></ul></div>')
    out.append("</div></body></html>")
    return "".join(out)


def cash_flows_from(rep: Report) -> pd.DataFrame:
    return rep.series.get("flows") if rep.series.get("flows") is not None else pd.DataFrame(
        columns=["date", "invest", "proceeds", "dividends"])


# ------------------------------------------------------------------ run end to end
def run_weekly(db, trigger: str = "manual", refresh: bool = True, use_ai: bool = True, api_key: str | None = None,
               model: str = ai.DEFAULT_MODEL, force: bool = False, out_dir: Path | None = None,
               now_utc: datetime | None = None, fetch_prices=None, fetch_history=None, client=None) -> dict:
    """Lock -> download -> compute -> (AI) -> HTML -> save + log. Never raises; never changes transactions.
    Returns {'status': ok|partial|failed|skipped, 'path', 'week_end', 'message'}."""
    holder = f"{trigger}:{os.getpid()}:{datetime.now(timezone.utc).timestamp()}"
    if not db.acquire_job_lock(LOCK, holder):
        msg = "Another weekly report is being generated; this run was skipped."
        db.start_report_run(trigger, "skipped", msg)
        return {"status": "skipped", "path": None, "week_end": None, "message": msg}
    rid = db.start_report_run(trigger)
    notes, partial = [], False
    try:
        if refresh:
            try:
                r = (fetch_prices or market.fetch_latest_prices)()
                if not alerts.same_as_saved(r.prices, r.market_as_of, db.latest_prices(), db.last_fetch_info(), now_utc=now_utc):
                    db.save_snapshot(r.prices, r.source, r.market_as_of, r.fetched_at)
            except Exception as e:  # noqa: BLE001
                partial = True
                notes.append(f"Latest prices could not be downloaded ({str(e)[:120]}); saved prices used.")
            tx = db.transactions()
            held = portfolio.compute_positions(tx).holdings
            syms = sorted(set(held["symbol"]) | {INDEX_SYMBOL}) if not held.empty else [INDEX_SYMBOL]
            failed = []
            for s in syms:
                try:
                    hist = (fetch_history or market.fetch_history)(s, HISTORY_DAYS)
                    if hist is not None and not hist.empty:
                        db.save_history(s, hist, "MeroLagani (index)" if s == INDEX_SYMBOL else "MeroLagani")
                except Exception:  # noqa: BLE001
                    failed.append(s)
            if failed:
                partial = True
                notes.append("Daily history could not be downloaded for " + ", ".join(failed) + "; saved history used.")
        rep = build(db, now_utc=now_utc)
        if not rep.period.ok:
            partial = True
        week_end = str(rep.period.end or (now_utc or datetime.now(timezone.utc)).date())
        existing = db.weekly_report(week_end)
        if existing and not force and Path(existing["path"]).exists():
            msg = f"A report for the week ending {week_end} already exists ({existing['path']}); use force to rebuild."
            db.finish_report_run(rid, "skipped", week_end, msg)
            return {"status": "skipped", "path": existing["path"], "week_end": week_end, "message": msg}
        if use_ai:
            rep.ai_text, rep.ai_note = ai_summary(rep, db, api_key, model, client)
            if rep.ai_text is None:
                partial = True
        else:
            rep.ai_note = "AI summary switched off for this run; the rule-based summary above is complete."
        if rep.facts["nepse_week_return_pct"] is None:
            partial = True
        html_text = render_html(rep)
        out = Path(out_dir or REPORT_DIR)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"weekly_portfolio_{week_end}.html"
        path.write_text(html_text, encoding="utf-8")
        status = "partial" if partial else "ok"
        msg = " ".join(notes + [f"Report saved: {path.name}."] + ([rep.ai_note] if rep.ai_note else []))
        metrics = {k: rep.facts[k] for k in ("market_value", "invested", "week_return_pct", "nepse_week_return_pct",
                                              "vs_nepse_pct_points", "risk_score", "risk_level", "largest_stock_pct",
                                              "top_sector_pct", "unrealized_pl", "week_pl")}
        db.save_weekly_report(week_end, str(rep.period.start or ""), status, str(path), bool(rep.ai_text), metrics, msg)
        db.finish_report_run(rid, status, week_end, msg)
        return {"status": status, "path": str(path), "week_end": week_end, "message": msg}
    except Exception as e:  # noqa: BLE001
        msg = " ".join(notes + [f"Report failed: {type(e).__name__}: {str(e)[:300]}"])
        db.finish_report_run(rid, "failed", None, msg)
        return {"status": "failed", "path": None, "week_end": None, "message": msg}
    finally:
        db.release_job_lock(LOCK, holder)


def due_for_scheduled_run(db, now_utc: datetime | None = None) -> tuple[bool, str]:
    """A scheduled run is skipped when a report was already generated in the last 6 days."""
    now_utc = now_utc or datetime.now(timezone.utc)
    reps = db.weekly_reports()
    if not reps.empty:
        last = pd.Timestamp(reps["generated_at"].max()).to_pydatetime()
        if now_utc - last < timedelta(days=6):
            return False, f"A weekly report was already generated on {last:%Y-%m-%d}."
    return True, ""


# ------------------------------------------------------------------ Windows Task Scheduler
def npt_to_local(day: str, hhmm: str, local_tz=None) -> tuple[str, str]:
    """Nepal day + time -> (weekday code, HH:MM) on this computer's clock."""
    h, m = (int(x) for x in hhmm.split(":"))
    base = datetime(2026, 11, 29, h, m, tzinfo=timezone(market.NPT_OFFSET)) + timedelta(days=DAYS.index(day))  # 29 Nov 2026 = Sunday
    loc = base.astimezone(local_tz)
    return ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"][loc.weekday()], loc.strftime("%H:%M")


def schedule_command(pythonw_exe: str, script: str, db_path: str | None, day: str = DEFAULT_DAY,
                     hhmm: str = DEFAULT_TIME_NPT, local_tz=None) -> str:
    from nepse.db import DEFAULT_DB_PATH
    if db_path and os.path.normcase(os.path.abspath(db_path)) == os.path.normcase(str(DEFAULT_DB_PATH)):
        db_path = None
    d, t = npt_to_local(day, hhmm, local_tz)
    args = f'"{script}" --scheduled' + (f' --db "{db_path}"' if db_path else "")
    if len(f'"{pythonw_exe}" {args}') <= alerts.SCHTASKS_TR_MAX:
        tr = f'\\"{pythonw_exe}\\" ' + args.replace('"', '\\"')
        return f'schtasks /Create /TN "{TASK_NAME}" /SC WEEKLY /D {d} /ST {t} /TR "{tr}" /F'
    names = dict(zip(["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"],
                     ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]))
    return (f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Force "
            f"-Action (New-ScheduledTaskAction -Execute '{pythonw_exe}' -Argument '{args.replace(chr(39), chr(39) * 2)}') "
            f"-Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek {names[d]} -At {t})")
