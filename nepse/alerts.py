"""Portfolio alerts: fixed, configurable rules checked in Python against saved data only.

Every number in an alert is computed here from the same functions the rest of the app uses
(portfolio.value_holdings, risk.concentration / risk.assess, saved news sentiment). No Claude call,
no trade, no estimated price: a holding without a downloaded price is reported as missing and left
out of every price rule.

Two kinds of alert:
  * events (a price move, a portfolio fall, a news article) - the dedupe key contains the market
    date or article id, so the same event is stored once;
  * ongoing conditions (concentration, risk score, target price reached, stale or missing prices)
    - stored once while the condition lasts, marked resolved when a check no longer finds it, and
    able to fire again if it comes back.
"""
from __future__ import annotations

import json
import math
import os
import platform
import subprocess
from datetime import datetime, timedelta, timezone

import pandas as pd

from nepse import market, news, portfolio, risk, tax

SEVERITIES = ("critical", "warning", "info")
STATUSES = ("unread", "read", "acknowledged")
TRIGGERS = ("manual", "scheduled", "script")
CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}
CRITICAL_MULTIPLIER = 2.0            # a fall of twice the threshold or more is critical
CRITICAL_RISK_SCORE = 80             # risk score at or above this (and above the threshold) is critical
CONFIG_KEY = "alerts_config"         # settings table, JSON
SCHEDULE_KEY = "alerts_schedule_npt" # settings table, "HH:MM" Nepal time
DEFAULT_SCHEDULE_NPT = "15:45"       # 45 minutes after the 15:00 close, once sources have final prices
TASK_NAME = "NEPSE Portfolio Alerts"
LOCK_STALE_S = 900

# rule -> defaults. `threshold` is a percent unless stated; limits are (min, max) for the UI and validation.
RULES = {
    "price_drop":           {"enabled": True, "threshold": 5.0,  "limits": (0.5, 50.0)},
    "price_rise":           {"enabled": True, "threshold": 10.0, "limits": (0.5, 50.0)},
    "portfolio_decline":    {"enabled": True, "threshold": 3.0,  "limits": (0.5, 50.0)},
    "stock_concentration":  {"enabled": True, "threshold": 35.0, "limits": (5.0, 100.0)},
    "sector_concentration": {"enabled": True, "threshold": 50.0, "limits": (5.0, 100.0)},
    "risk_score":           {"enabled": True, "threshold": 60.0, "limits": (1.0, 100.0)},   # points of 100
    "target_price":         {"enabled": True},
    "negative_news":        {"enabled": True, "days": 3, "min_confidence": "high", "limits": (1, 30)},
    "stale_data":           {"enabled": True, "days": 4, "limits": (1, 30)},     # days since download
}
# rules whose alerts are ongoing conditions (resolved when they clear)
STATE_RULES = {"stock_concentration", "sector_concentration", "risk_score", "target_price", "stale_data"}

# English message per kind. Placeholder suffixes say how app/script format the value:
#   _spct signed %, _pct %, _rs rupees (2 dp), _n whole number, _t translated text; anything else as is.
MESSAGES = {
    "price_drop": "{symbol} is down {change_spct} since the previous close ({prev_rs} to {ltp_rs}). Rule: a fall of {threshold_pct} or more.",
    "price_rise": "{symbol} is up {change_spct} since the previous close ({prev_rs} to {ltp_rs}). Rule: a rise of {threshold_pct} or more.",
    "portfolio_decline": "Your current priced holdings are down {change_spct} since the previous close ({prev_value_rs} to {value_rs}). Rule: a fall of {threshold_pct} or more.",
    "stock_concentration": "{symbol} is {weight_pct} of your priced portfolio. Rule: above {threshold_pct}.",
    "sector_concentration": "The {sector_t} sector is {weight_pct} of your priced portfolio. Rule: above {threshold_pct}.",
    "risk_score": "Rule-based risk score is {score_n}/100. Rule: {threshold_n} or more.",
    "target_above": "{symbol} last traded at {ltp_rs}, at or above your upper target of {target_rs}.",
    "target_below": "{symbol} last traded at {ltp_rs}, at or below your lower target of {target_rs}.",
    "negative_news": "News classified as negative in tone ({confidence_t} confidence) mentions {symbol}: \"{title}\" ({source}, {date}).",
    "no_prices": "You hold {count_n} stocks but no prices have been downloaded yet, so value and price alerts cannot be checked.",
    "missing_price": "No downloaded price for {symbol}. It is left out of values and price alerts.",
    "stale_prices": "Saved prices were downloaded {age_n} days ago (market date {market_date}). Rule: older than {threshold_n} days.",
}
RULE_NAMES = {
    "price_drop": "Stock price decrease", "price_rise": "Stock price increase",
    "portfolio_decline": "Daily portfolio decline", "stock_concentration": "Single-stock concentration",
    "sector_concentration": "Sector concentration", "risk_score": "Portfolio risk score",
    "target_price": "Target prices", "negative_news": "Negative news sentiment",
    "stale_data": "Missing or stale market data",
}


# ------------------------------------------------------------------ settings
def default_config() -> dict:
    return {r: {k: v for k, v in d.items() if k != "limits"} for r, d in RULES.items()}


def check_config(raw) -> dict:
    """Merge a saved / edited config with the defaults; out-of-range or invalid values fall back to the default."""
    out = default_config()
    if not isinstance(raw, dict):
        return out
    for rule, d in out.items():
        given = raw.get(rule)
        if not isinstance(given, dict):
            continue
        if isinstance(given.get("enabled"), bool):
            d["enabled"] = given["enabled"]
        lo, hi = RULES[rule].get("limits", (None, None))
        for k in ("threshold", "days"):
            if k in d and k in given:
                try:
                    v = float(given[k])
                except (TypeError, ValueError):
                    continue
                if math.isfinite(v) and lo <= v <= hi:
                    d[k] = int(v) if k == "days" else v
        if given.get("min_confidence") in CONFIDENCE_ORDER and "min_confidence" in d:
            d["min_confidence"] = given["min_confidence"]
    return out


def load_config(get_setting) -> dict:
    try:
        return check_config(json.loads(get_setting(CONFIG_KEY, "") or "{}"))
    except (TypeError, ValueError):
        return default_config()


def save_config(set_setting, config: dict) -> dict:
    cfg = check_config(config)
    set_setting(CONFIG_KEY, json.dumps(cfg))
    return cfg


# ------------------------------------------------------------------ rules (pure functions)
def _mk(rule, kind, severity, key, params, symbol=None, market_date=None) -> dict:
    return {"rule": rule, "kind": kind, "severity": severity, "dedupe_key": key, "params": params,
            "symbol": symbol, "market_date": market_date, "state": rule in STATE_RULES}


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def change_pct(ltp, prev_close):
    """% change from the previous close, from the two downloaded prices (None if either is missing)."""
    ltp, prev = _num(ltp), _num(prev_close)
    if ltp is None or prev is None or prev <= 0:
        return None
    return round((ltp / prev - 1) * 100, 6)     # rounded so an exact threshold (585 vs 650 = -10%) counts


def market_day(row) -> str | None:
    """Market date the source reported for a snapshot row, else the UTC download date."""
    md = row.get("market_as_of") if isinstance(row, dict) else getattr(row, "market_as_of", None)
    if isinstance(md, str) and md.strip():
        return md.strip()[:10]
    fa = row.get("fetched_at") if isinstance(row, dict) else getattr(row, "fetched_at", None)
    return str(fa)[:10] if isinstance(fa, str) and fa else None


def evaluate(valued: pd.DataFrame, prices: pd.DataFrame, config: dict, *, targets: pd.DataFrame | None = None,
             news_items: list[dict] | None = None, risk_score: float | None = None,
             last_fetch: dict | None = None, now_utc: datetime | None = None) -> tuple[list[dict], set[str]]:
    """All alerts the current data triggers, and the set of ongoing-condition rules that could be checked
    (only those may be resolved - a rule that could not be checked, e.g. no prices, keeps its open alerts)."""
    cfg = check_config(config)
    now_utc = now_utc or datetime.now(timezone.utc)
    out: list[dict] = []
    checked: set[str] = set()
    held = valued[valued["units"] > 0] if valued is not None and not valued.empty else pd.DataFrame()
    snap = prices.set_index("symbol") if prices is not None and not prices.empty else pd.DataFrame()

    # ---- missing / stale market data
    if cfg["stale_data"]["enabled"]:
        checked.add("stale_data")
        if not held.empty and snap.empty:
            out.append(_mk("stale_data", "no_prices", "critical", "no_prices", {"count_n": len(held)}))
        elif not held.empty:
            for s in sorted(held.loc[held["ltp"].isna(), "symbol"]):
                out.append(_mk("stale_data", "missing_price", "warning", f"missing_price:{s}", {"symbol": s}, s))
        if last_fetch and last_fetch.get("fetched_at"):
            age = (now_utc - pd.Timestamp(last_fetch["fetched_at"]).to_pydatetime()).total_seconds() / 86400
            if age > cfg["stale_data"]["days"]:
                out.append(_mk("stale_data", "stale_prices", "warning", "stale_prices",
                               {"age_n": math.floor(age), "threshold_n": cfg["stale_data"]["days"],
                                "market_date": last_fetch.get("market_as_of") or "—"}))

    priced = held[held["ltp"].notna() & (held["market_value"] > 0)] if not held.empty else held

    # ---- per-stock price moves (events, one per symbol per market date)
    for r in priced.itertuples() if not priced.empty else []:
        if r.symbol not in snap.index:
            continue
        row = snap.loc[r.symbol]
        day = market_day(row)
        ch = change_pct(row["ltp"], row.get("prev_close"))
        if ch is None:
            continue
        params = {"symbol": r.symbol, "change_spct": ch, "prev_rs": float(row["prev_close"]),
                  "ltp_rs": float(row["ltp"])}
        t = cfg["price_drop"]["threshold"]
        if cfg["price_drop"]["enabled"] and ch <= -t:
            sev = "critical" if ch <= -t * CRITICAL_MULTIPLIER else "warning"
            out.append(_mk("price_drop", "price_drop", sev, f"price_drop:{r.symbol}:{day}",
                           {**params, "threshold_pct": t}, r.symbol, day))
        t = cfg["price_rise"]["threshold"]
        if cfg["price_rise"]["enabled"] and ch >= t:
            out.append(_mk("price_rise", "price_rise", "info", f"price_rise:{r.symbol}:{day}",
                           {**params, "threshold_pct": t}, r.symbol, day))

    # ---- whole-portfolio daily fall (current holdings, previous close vs latest price)
    if cfg["portfolio_decline"]["enabled"] and not priced.empty and not snap.empty:
        both = priced[priced["prev_close"].notna() & (priced["prev_close"] > 0)]
        if not both.empty:
            prev_value = float((both["units"] * both["prev_close"]).sum())
            value = float((both["units"] * both["ltp"]).sum())
            ch = round((value / prev_value - 1) * 100, 6) if prev_value > 0 else None
            t = cfg["portfolio_decline"]["threshold"]
            if ch is not None and ch <= -t:
                days = [market_day(snap.loc[s]) for s in both["symbol"] if s in snap.index]
                day = max((d for d in days if d), default=None)
                sev = "critical" if ch <= -t * CRITICAL_MULTIPLIER else "warning"
                out.append(_mk("portfolio_decline", "portfolio_decline", sev, f"portfolio_decline:{day}",
                               {"change_spct": ch, "prev_value_rs": prev_value, "value_rs": value,
                                "threshold_pct": t}, None, day))

    # ---- concentration (risk.concentration weights; stocks without a sector are not one fake sector)
    conc = risk.concentration(priced) if not priced.empty else {}
    if conc:
        w = priced.set_index("symbol")["market_value"] / priced["market_value"].sum() * 100
        if cfg["stock_concentration"]["enabled"]:
            checked.add("stock_concentration")
            t = cfg["stock_concentration"]["threshold"]
            for s, pct in w.sort_values(ascending=False).items():
                if pct > t:
                    out.append(_mk("stock_concentration", "stock_concentration", "warning",
                                   f"stock_concentration:{s}", {"symbol": s, "weight_pct": float(pct),
                                                                "threshold_pct": t}, s))
        if cfg["sector_concentration"]["enabled"]:
            checked.add("sector_concentration")
            t = cfg["sector_concentration"]["threshold"]
            for sec, pct in conc["sector_weights_pct"].items():
                if sec != "Unassigned" and pct > t:
                    out.append(_mk("sector_concentration", "sector_concentration", "warning",
                                   f"sector_concentration:{sec}", {"sector_t": sec, "weight_pct": float(pct),
                                                                   "threshold_pct": t}))

    # ---- rule-based risk score (risk.assess, fixed THRESHOLDS)
    if cfg["risk_score"]["enabled"] and risk_score is not None:
        checked.add("risk_score")
        t = cfg["risk_score"]["threshold"]
        if risk_score >= t:
            sev = "critical" if risk_score >= max(CRITICAL_RISK_SCORE, t) else "warning"
            out.append(_mk("risk_score", "risk_score", sev, "risk_score",
                           {"score_n": int(risk_score), "threshold_n": int(t)}))

    # ---- user target prices (any symbol with a downloaded price)
    if cfg["target_price"]["enabled"] and targets is not None and not targets.empty and not snap.empty:
        checked.add("target_price")
        for tr in targets.itertuples():
            if tr.symbol not in snap.index:
                continue
            ltp = float(snap.loc[tr.symbol, "ltp"])
            up, lo = _num(tr.above), _num(tr.below)
            if up is not None and ltp >= up:
                out.append(_mk("target_price", "target_above", "info", f"target_above:{tr.symbol}:{up:g}",
                               {"symbol": tr.symbol, "ltp_rs": ltp, "target_rs": up}, tr.symbol))
            if lo is not None and ltp <= lo:
                out.append(_mk("target_price", "target_below", "warning", f"target_below:{tr.symbol}:{lo:g}",
                               {"symbol": tr.symbol, "ltp_rs": ltp, "target_rs": lo}, tr.symbol))

    # ---- negative news already classified and saved (never a new Claude call here)
    if cfg["negative_news"]["enabled"]:
        min_c = CONFIDENCE_ORDER[cfg["negative_news"]["min_confidence"]]
        for n in news_items or []:
            if CONFIDENCE_ORDER.get(n.get("confidence"), -1) >= min_c:
                out.append(_mk("negative_news", "negative_news", "warning", f"negative_news:{n['id']}:{n['symbol']}",
                               {"symbol": n["symbol"], "title": n["title"][:160], "source": n["source"],
                                "date": n.get("date") or "—", "confidence_t": n["confidence"]}, n["symbol"]))
    return out, checked


def negative_news(db, held: pd.DataFrame, days: int, now_utc: datetime | None = None) -> list[dict]:
    """Saved articles from the last `days` days whose SAVED sentiment is negative and that name a held
    stock directly. Uses only cached classification results (English, then Nepali)."""
    now_utc = now_utc or datetime.now(timezone.utc)
    if held is None or held.empty:
        return []
    since = (now_utc - timedelta(days=days)).date().isoformat()
    arts = db.news_articles(since=since)
    if arts.empty:
        return []
    ids = list(arts["id"])
    results = news.cached_results(ids, db.get_cached, "Nepali", db.get_cached_many)
    results.update(news.cached_results(ids, db.get_cached, "English", db.get_cached_many))
    frame = news.build_frame(arts, results)
    neg = frame[frame["sentiment"] == "negative"]
    if neg.empty:
        return []
    m = news.match_holdings(neg, held, dict(zip(arts["id"], arts["body"])))
    m = m[m["match"] == "direct"]
    by_id = neg.set_index("id")
    return [{"id": r.id, "symbol": r.symbol, "title": str(by_id.loc[r.id, "title"]),
             "source": str(by_id.loc[r.id, "source"]), "confidence": by_id.loc[r.id, "confidence"],
             "date": str(by_id.loc[r.id, "date"]) if pd.notna(by_id.loc[r.id, "date"]) else None}
            for r in m.itertuples()]


# ------------------------------------------------------------------ one check, end to end
def portfolio_state(db) -> tuple[pd.DataFrame, pd.DataFrame]:
    """valued holdings + latest prices, exactly as the app computes them."""
    tx = db.transactions()
    res = portfolio.compute_positions(tx, tax.overrides_from_settings(db.get_setting))
    prices = db.latest_prices()
    return portfolio.value_holdings(res.holdings, prices, db.sectors(), res.dividends), prices


def run_check(db, trigger: str = "manual", refresh: bool = False, fetch=None,
              now_utc: datetime | None = None, holder: str | None = None) -> dict:
    """Lock, (optionally) download prices, evaluate, store new alerts, resolve cleared ones, log the run.

    Returns {'status': ok|failed|skipped, 'run_id', 'new', 'resolved', 'refreshed', 'message'}.
    Never raises: failures are recorded in alert_runs and returned."""
    holder = holder or f"{trigger}:{os.getpid()}:{datetime.now(timezone.utc).timestamp()}"
    if not db.acquire_alert_lock(holder, LOCK_STALE_S):
        msg = "Another alert check is already running; this one was skipped."
        rid = db.start_run(trigger, "skipped", msg)
        return {"status": "skipped", "run_id": rid, "new": 0, "resolved": 0, "refreshed": False, "message": msg,
                "new_alerts": []}
    rid = db.start_run(trigger)
    notes, refreshed, new, added = [], False, 0, []
    try:
        if refresh:
            try:
                r = (fetch or market.fetch_latest_prices)()
                if same_as_saved(r.prices, r.market_as_of, db.latest_prices(), db.last_fetch_info(), now_utc=now_utc):
                    notes.append(f"Prices from {r.source} unchanged since the last download; nothing new saved.")
                else:
                    db.save_snapshot(r.prices, r.source, r.market_as_of, r.fetched_at)
                    notes.append(f"Prices downloaded from {r.source} (market date {r.market_as_of or 'not shown'}).")
                refreshed = True
            except Exception as e:  # noqa: BLE001 - network/parse failure: keep going on saved prices
                notes.append(f"Price download failed ({str(e)[:200]}); saved prices were used.")
        cfg = load_config(db.get_setting)
        valued, prices = portfolio_state(db)
        held = valued[valued["units"] > 0] if not valued.empty else valued
        score = None
        if cfg["risk_score"]["enabled"] and not held.empty:
            closes = {s: h.set_index("date")["close"] for s in held["symbol"] if not (h := db.history(s)).empty}
            score = risk.assess(valued, risk.portfolio_history_stats(valued, closes)).get("score")
        items = []
        if cfg["negative_news"]["enabled"]:
            try:
                items = negative_news(db, held, cfg["negative_news"]["days"], now_utc)
            except Exception as e:  # noqa: BLE001 - news problems must not stop price alerts
                notes.append(f"News check skipped ({str(e)[:200]}).")
        found, checked = evaluate(valued, prices, cfg, targets=db.targets(), news_items=items,
                                  risk_score=score, last_fetch=db.last_fetch_info(), now_utc=now_utc)
        added = [a for a in found if db.add_alert(a, rid)]
        new = len(added)
        resolved = db.resolve_alerts(checked, {a["dedupe_key"] for a in found})
        msg = " ".join(notes + [f"{len(found)} alert condition(s) found, {new} new."])
        db.finish_run(rid, "ok", new, resolved, refreshed, msg)
        return {"status": "ok", "run_id": rid, "new": new, "resolved": resolved, "refreshed": refreshed,
                "message": msg, "new_alerts": added}
    except Exception as e:  # noqa: BLE001 - record every failure, never crash the caller
        msg = " ".join(notes + [f"Check failed: {type(e).__name__}: {str(e)[:300]}"])
        db.finish_run(rid, "failed", new, 0, refreshed, msg)
        return {"status": "failed", "run_id": rid, "new": new, "resolved": 0, "refreshed": refreshed, "message": msg,
                "new_alerts": added}
    finally:
        db.release_alert_lock(holder)


def same_as_saved(new: pd.DataFrame, market_as_of, saved: pd.DataFrame, last_fetch: dict | None,
                  max_age: timedelta = timedelta(hours=12), now_utc: datetime | None = None) -> bool:
    """True when a download has exactly the saved prices (same market date, same LTP and previous close
    for every symbol) and the saved snapshot is recent - live checks then do not store a duplicate
    snapshot every few minutes after the close. An old snapshot is always re-saved so its download
    time (used by the stale-data rule) stays honest."""
    if saved is None or saved.empty or not last_fetch or new is None or new.empty:
        return False
    now_utc = now_utc or datetime.now(timezone.utc)
    if now_utc - pd.Timestamp(last_fetch["fetched_at"]).to_pydatetime() > max_age:
        return False
    if (market_as_of or None) != (last_fetch.get("market_as_of") or None):
        return False
    cols = ["symbol", "ltp", "prev_close"]
    a = new.reindex(columns=cols).set_index("symbol").sort_index()
    b = saved.reindex(columns=cols).set_index("symbol").sort_index()
    if list(a.index) != list(b.index):
        return False
    # numbers first, then fill blanks: same values as before without pandas' object-downcasting FutureWarning
    return bool(((a.astype(float).fillna(-1) - b.astype(float).fillna(-1)).abs() < 1e-9).all().all())


# ------------------------------------------------------------------ live monitoring during the session
LIVE_START_NPT = (11, 0)                 # NEPSE opens 11:00 Nepal time
LIVE_END_NPT = (15, 45)                  # close 15:00 + settle time, so final prices are checked too
INTERVAL_KEY = "alerts_interval_min"
INTERVALS = (5, 10, 15, 30)              # minutes between live checks
DEFAULT_INTERVAL = 5
NOTIFY_KEY = "alerts_notify"             # "1" = Windows notification for each new alert
LIVE_TASK_REPEAT_MIN = 5                 # the task fires every 5 minutes; the script skips runs it does not need


def in_live_window(now_utc: datetime | None = None) -> bool:
    """Sun-Thu 11:00-15:45 Nepal time (regular schedule; public holidays are not known)."""
    npt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone(market.NPT_OFFSET))
    return npt.weekday() in market.TRADING_WEEKDAYS and LIVE_START_NPT <= (npt.hour, npt.minute) < LIVE_END_NPT


def live_interval(get_setting) -> int:
    try:
        v = int(get_setting(INTERVAL_KEY, str(DEFAULT_INTERVAL)))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL
    return v if v in INTERVALS else DEFAULT_INTERVAL


def due_for_live_run(db, now_utc: datetime | None = None) -> tuple[bool, str]:
    now_utc = now_utc or datetime.now(timezone.utc)
    if not in_live_window(now_utc):
        return False, "Outside Sun-Thu 11:00-15:45 Nepal time."
    last = db.last_alert_run(trigger="scheduled")
    gap = timedelta(minutes=live_interval(db.get_setting)) - timedelta(seconds=45)   # tolerate timer jitter
    if last and last["status"] != "skipped" and now_utc - pd.Timestamp(last["started_at"]).to_pydatetime() < gap:
        return False, "Checked less than the chosen interval ago."
    return True, ""


# Windows notification text (translated; tests check the Nepali entries)
NOTIFY_TEXT = {"title": "NEPSE alert: {severity}", "more": "{n} more new alerts. Open Portfolio alerts to see them."}
_SEV_NAME = {"critical": "Critical", "warning": "Warning", "info": "Information"}
MAX_TOASTS = 3


def _toast_script(title: str, body: str) -> str:
    q = lambda s: s.replace("'", "''")   # noqa: E731 - PowerShell single-quoted string
    return ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
            "$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
            "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
            "$t = $x.GetElementsByTagName('text');"
            f"$t.Item(0).AppendChild($x.CreateTextNode('{q(title)}')) > $null;"
            f"$t.Item(1).AppendChild($x.CreateTextNode('{q(body)}')) > $null;"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
            "'{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe')"
            ".Show([Windows.UI.Notifications.ToastNotification]::new($x))")


def toast(title: str, body: str, run=subprocess.run) -> bool:
    """Windows desktop notification (built-in PowerShell, no extra package). False if it cannot be shown."""
    if platform.system() != "Windows":
        return False
    import base64
    enc = base64.b64encode(_toast_script(title, body[:300]).encode("utf-16-le")).decode()
    try:
        p = run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
                capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001 - a notification must never break a check
        return False
    return p.returncode == 0


def notify_new(new_alerts: list[dict], ui, send=None) -> int:
    """One notification per new alert, most severe first (at most MAX_TOASTS, then one summary)."""
    send = send or toast
    order = {s: i for i, s in enumerate(SEVERITIES)}
    items = sorted(new_alerts, key=lambda a: order.get(a["severity"], 9))
    sent = 0
    for a in items[:MAX_TOASTS]:
        title = ui.T(NOTIFY_TEXT["title"]).format(severity=ui.T(_SEV_NAME[a["severity"]]))
        sent += bool(send(title, render(a, ui)))
    if len(items) > MAX_TOASTS:
        title = ui.T(NOTIFY_TEXT["title"]).format(severity=ui.T(_SEV_NAME[items[MAX_TOASTS]["severity"]]))
        sent += bool(send(title, ui.T(NOTIFY_TEXT["more"]).format(n=ui.num(len(items) - MAX_TOASTS, "d"))))
    return sent


def live_task_command(pythonw_exe: str, script: str, db_path: str | None, task_name: str = TASK_NAME) -> str:
    """Task that fires every 5 minutes all day; the script itself keeps to Nepal trading hours, so the
    time zone and daylight saving of this computer cannot shift the window."""
    from nepse.db import DEFAULT_DB_PATH
    if db_path and os.path.normcase(os.path.abspath(db_path)) == os.path.normcase(str(DEFAULT_DB_PATH)):
        db_path = None
    args = f'"{script}" --live' + (f' --db "{db_path}"' if db_path else "")
    if len(f'"{pythonw_exe}" {args}') <= SCHTASKS_TR_MAX:
        tr = f'\\"{pythonw_exe}\\" ' + args.replace('"', '\\"')
        return (f'schtasks /Create /TN "{task_name}" /SC DAILY /ST 00:00 /RI {LIVE_TASK_REPEAT_MIN} /DU 24:00 '
                f'/TR "{tr}" /F')
    ps_args = args.replace("'", "''")
    return (f"$t = New-ScheduledTaskTrigger -Daily -At 00:00; "
            f"$t.Repetition = (New-ScheduledTaskTrigger -Once -At 00:00 -RepetitionInterval "
            f"(New-TimeSpan -Minutes {LIVE_TASK_REPEAT_MIN}) -RepetitionDuration (New-TimeSpan -Hours 24)).Repetition; "
            f"Register-ScheduledTask -TaskName '{task_name}' -Force -Trigger $t "
            f"-Action (New-ScheduledTaskAction -Execute '{pythonw_exe}' -Argument '{ps_args}')")


def pythonw_for(python_exe: str) -> str:
    """pythonw.exe next to python.exe (no console window every few minutes), if it exists."""
    w = os.path.join(os.path.dirname(python_exe), "pythonw.exe")
    return w if os.path.exists(w) else python_exe


def due_for_scheduled_run(db, now_utc: datetime | None = None) -> tuple[bool, str]:
    """A scheduled run only works after a trading session has closed (Nepal time) and only once per
    session, so the Task Scheduler entry may fire late, twice, or on a computer in another time zone."""
    now_utc = now_utc or datetime.now(timezone.utc)
    close = market.last_session_close(now_utc) + market.SETTLE_AFTER_CLOSE
    if now_utc < close:
        return False, "Final prices for the latest session are not out yet (Nepal time); nothing to check."
    last = db.last_alert_run("ok", "scheduled")
    if last and pd.Timestamp(last["started_at"]).to_pydatetime() >= close:
        return False, "Already checked after the latest session close."
    return True, ""


# ------------------------------------------------------------------ display
def render(alert, ui) -> str:
    """Message text in the UI language; numbers formatted by `ui` (i18n.UI)."""
    a = alert if isinstance(alert, dict) else alert._asdict()
    p = a.get("params") or {}
    if isinstance(p, str):
        p = json.loads(p or "{}")
    vals = {}
    for k, v in p.items():
        if k.endswith("_spct"):
            vals[k] = ui.pct(v, sign=True)
        elif k.endswith("_pct"):
            vals[k] = ui.pct(v, sign=False)
        elif k.endswith("_rs"):
            vals[k] = ui.npr(v, 2)
        elif k.endswith("_n"):
            vals[k] = ui.num(int(v), "d")
        elif k.endswith("_t"):
            vals[k] = ui.T(str(v).capitalize() if k == "confidence_t" else str(v))
        elif k in ("market_date", "date") and v and v != "—":
            vals[k] = ui.date(v)
        else:
            vals[k] = str(v)
    try:
        return ui.T(MESSAGES[a["kind"]]).format(**vals)
    except (KeyError, IndexError):
        return MESSAGES.get(a["kind"], a["kind"])


# ------------------------------------------------------------------ Windows Task Scheduler
def npt_to_local(hhmm: str, local_tz=None) -> list[tuple[str, str]]:
    """[(local weekday code, local HH:MM)] for each NEPSE trading day at `hhmm` Nepal time."""
    h, m = (int(x) for x in hhmm.split(":"))
    npt = timezone(market.NPT_OFFSET)
    base = datetime(2026, 11, 29, h, m, tzinfo=npt)          # a Sunday
    codes = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
    out = []
    for i in range(5):                                       # Sun..Thu in Nepal
        loc = (base + timedelta(days=i)).astimezone(local_tz)
        out.append((codes[loc.weekday()], loc.strftime("%H:%M")))
    return out


def schtasks_command(python_exe: str, script: str, db_path: str | None, hhmm_npt: str = DEFAULT_SCHEDULE_NPT,
                     local_tz=None) -> str:
    """Command that creates the weekly task. The default database needs no --db (the script's default).
    schtasks limits /TR to 261 characters, so a longer command line is given as PowerShell
    Register-ScheduledTask instead (no such limit)."""
    from nepse.db import DEFAULT_DB_PATH
    days = npt_to_local(hhmm_npt, local_tz)
    if db_path and os.path.normcase(os.path.abspath(db_path)) == os.path.normcase(str(DEFAULT_DB_PATH)):
        db_path = None
    args = f'"{script}" --scheduled' + (f' --db "{db_path}"' if db_path else "")
    tr = f'\\"{python_exe}\\" ' + args.replace('"', '\\"')
    if len(f'"{python_exe}" {args}') <= SCHTASKS_TR_MAX:
        return (f'schtasks /Create /TN "{TASK_NAME}" /SC WEEKLY /D {",".join(d for d, _ in days)} '
                f'/ST {days[0][1]} /TR "{tr}" /F')
    names = {"SUN": "Sunday", "MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday", "THU": "Thursday",
             "FRI": "Friday", "SAT": "Saturday"}
    ps_args = args.replace("'", "''")
    return (f"Register-ScheduledTask -TaskName '{TASK_NAME}' -Force "
            f"-Action (New-ScheduledTaskAction -Execute '{python_exe}' -Argument '{ps_args}') "
            f"-Trigger (New-ScheduledTaskTrigger -Weekly -DaysOfWeek {','.join(names[d] for d, _ in days)} "
            f"-At {days[0][1]})")


SCHTASKS_TR_MAX = 261


def task_status(name: str = TASK_NAME, run=subprocess.run) -> dict:
    """Is the schedule ACTIVE in Windows Task Scheduler? {'state': active|disabled|missing|unknown, ...}."""
    if platform.system() != "Windows":
        return {"state": "unknown", "detail": "Task Scheduler is only available on Windows."}
    try:
        p = run(["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"], capture_output=True, text=True,
                timeout=8)
    except Exception as e:  # noqa: BLE001
        return {"state": "unknown", "detail": str(e)[:200]}
    if p.returncode != 0:
        return {"state": "missing", "detail": (p.stderr or p.stdout or "").strip()[:200]}
    fields = {}
    for line in p.stdout.splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip() not in fields:
            fields[k.strip()] = v.strip()
    disabled = fields.get("Scheduled Task State", "").lower() == "disabled" or fields.get("Status", "").lower() == "disabled"
    return {"state": "disabled" if disabled else "active", "next_run": fields.get("Next Run Time"),
            "last_run": fields.get("Last Run Time"), "last_result": fields.get("Last Result"), "detail": ""}
