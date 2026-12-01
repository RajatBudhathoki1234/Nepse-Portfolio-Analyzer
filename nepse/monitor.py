"""Conditional instructions - Phase 2: market monitoring and condition detection.

Deterministic Python only: no Claude call, no broker (TMS), no order, no money. A "trigger" records that
a confirmed condition was seen in saved market data; it is never an order.

What is checked (assess):
- only ACTIVE instructions whose current terms are exactly the confirmed version (edits, drafts, pauses are
  never evaluated); expiry is applied first (trading_agent.expire_due, Nepal dates)
- dates: before the start date -> "scheduled"; after the expiry date -> "expired"
- the price: the latest saved snapshot for the symbol (ShareSansar / MeroLagani, same table the rest of
  the app uses). It may trigger only when it is FRESH:
    * the source reports a market date (market_as_of) - the download time alone is not a market date
    * that market date is the latest scheduled NEPSE session in Nepal time (Sun-Thu 11:00; public holidays
      are not known, so on a holiday prices count as stale and nothing triggers - the safe direction)
    * it was downloaded after that session opened, and during trading hours at most MAX_LIVE_AGE ago
    * it was downloaded after the user confirmed the instruction, and its market date is inside the
      instruction's start / expiry dates
- the condition: LTP <= target or LTP >= target, exactly as confirmed

Duplicates and conflicts: db.record_trigger moves active -> triggered and writes the trigger + audit event in
one transaction, only for the same active confirmed version; (instruction, version) is UNIQUE, so the same
condition can never trigger twice. When a buy and a sell on the same stock are met in the same check, both
triggers are flagged `conflict` (Phase 3 must not act on either without the user).

Every check is logged (monitor_runs) and the latest result per instruction kept (instruction_monitor).
`simulate()` runs the same check on an in-memory copy of the database with prices and a date you choose -
nothing is saved and no real price is ever replaced.
"""
from __future__ import annotations

import os
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

import pandas as pd

from nepse import alerts, market
from nepse import trading_agent as ta

JOB_NAME = "conditional_orders"
LOCK_STALE_S = 6 * 3600   # time-only fallback; abandoned locks are recovered by agent.recover_lock (PID check)
MAX_LIVE_AGE = timedelta(minutes=20)         # during trading hours, an older download is stale
SIM_SOURCE = "Simulated (demo)"
NOTIFY_KEY = "orders_notify"                 # "1" = Windows notification for each new trigger
INTERVAL_KEY = "orders_interval_min"
TASK_NAME = "NEPSE Conditional Orders"       # separate from the alerts task; this module never creates it
MAX_TOASTS = 3

# Display states of an instruction (status + dates + data)
STATE_NAMES = {"scheduled": "Scheduled", "monitoring": "Monitoring", "triggered": "Triggered", "expired": "Expired",
               "paused": "Paused", "draft": "Draft", "cancelled": "Cancelled"}
REASONS = {
    "waiting": "Watching: not met at the latest fresh price.",
    "met": "Condition met at the latest fresh price.",
    "not_started": "Starts on {start}. Not checked before then.",
    "expired": "The expiry date has passed.",
    "no_price": "No saved price for {symbol}. Refresh prices.",
    "no_market_date": "The price source did not say which market day its prices are for, so they are not used.",
    "stale_market_date": "Saved prices are for market date {market_date}, not the latest session ({expected}). Refresh prices (on a public holiday this is expected).",
    "future_market_date": "The saved market date {market_date} is after today in Nepal, so it is not used.",
    "stale_download": "Saved prices were downloaded {downloaded}, too long ago for the current session. Refresh prices.",
    "before_confirmation": "The saved prices were downloaded before you confirmed this instruction. Waiting for a newer download.",
    "outside_window": "The saved price is for market date {market_date}, outside this instruction's dates.",
    "unconfirmed": "The terms differ from the confirmed version, so it is not checked.",
    "paused": "Paused: not checked.",
    "inactive": "Not active: not checked.",
    "triggered": "Condition met and recorded. No order was placed.",
    "simulated_price": "The saved price is simulated (demonstration data), so it is never used outside a demonstration.",
}
STALE_REASONS = {"no_price", "no_market_date", "stale_market_date", "future_market_date", "stale_download",
                 "before_confirmation", "simulated_price"}
NOTIFY_TEXT = {
    "title": "NEPSE condition met: {symbol}",
    "body": "{summary} Price Rs. {price}, market date {date}. No order was placed.",
    "conflict": "A buy and a sell for {symbol} were both met. Review them - nothing was placed.",
    "more": "{n} more conditions met. Open the Trading agent page.",
}
RUN_STATUS = {"ok": "Succeeded", "failed": "Failed", "skipped": "Skipped", "running": "Running",
              "interrupted": "Interrupted"}


# ------------------------------------------------------------------ time and freshness (Nepal time)
def _npt(now_utc: datetime) -> datetime:
    return now_utc.astimezone(ta.NPT_TZ)


def _ts(v) -> datetime | None:
    if v is None or (isinstance(v, float) and pd.isna(v)) or v == "":
        return None
    t = pd.Timestamp(v)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return t.to_pydatetime()


def expected_session_date(now_utc: datetime) -> date:
    """Market date of the latest scheduled NEPSE session that has opened (Nepal time, Sun-Thu 11:00)."""
    npt = _npt(now_utc)
    d = npt.date()
    if npt.weekday() in market.TRADING_WEEKDAYS and (npt.hour, npt.minute) >= market.SESSION_OPEN:
        return d
    d -= timedelta(days=1)
    while d.weekday() not in market.TRADING_WEEKDAYS:
        d -= timedelta(days=1)
    return d


def session_open_utc(d: date) -> datetime:
    return datetime.combine(d, time(*market.SESSION_OPEN), ta.NPT_TZ).astimezone(timezone.utc)


def freshness(snap: dict | None, now_utc: datetime, allow_simulated: bool = True) -> tuple[str | None, dict]:
    """(None, {}) when the snapshot may trigger, else (reason code, message params). With allow_simulated=False
    (every non-demo check) a price labelled simulated is refused."""
    if not snap:
        return "no_price", {}
    if not allow_simulated and str(snap.get("source") or "").startswith("Simulated"):
        return "simulated_price", {}
    md_raw = str(snap.get("market_as_of") or "").strip()[:10]
    try:
        md = date.fromisoformat(md_raw)
    except ValueError:
        return "no_market_date", {}
    expected = expected_session_date(now_utc)
    if md > _npt(now_utc).date():
        return "future_market_date", {"market_date": md.isoformat()}
    if md < expected:
        return "stale_market_date", {"market_date": md.isoformat(), "expected": expected.isoformat()}
    fetched = _ts(snap.get("fetched_at"))
    if fetched is None or fetched < session_open_utc(md) or fetched > now_utc + timedelta(minutes=5) or (
            market.trading_session(now_utc)["open"] and now_utc - fetched > MAX_LIVE_AGE):
        return "stale_download", {"downloaded": ta.npt_iso(fetched)[:16].replace("T", " ") + " NPT" if fetched else "—"}
    return None, {}


# ------------------------------------------------------------------ one instruction
def progress(baseline, ltp, target, op) -> float | None:
    """Share of the way from the first fresh price seen after confirmation to the target (0..1)."""
    if baseline is None or ltp is None or target is None or op not in ta.OPERATORS:
        return None
    if (op == "<=" and baseline <= target) or (op == ">=" and baseline >= target):
        return 1.0
    v = (baseline - ltp) / (baseline - target) if op == "<=" else (ltp - baseline) / (target - baseline)
    return max(0.0, min(1.0, float(v)))


def condition_met(ltp: float, op: str, target: float) -> bool:
    return ltp <= target if op == "<=" else ltp >= target


def assess(row: dict, snap: dict | None, now_utc: datetime, mon: dict | None = None,
           allow_simulated: bool = True) -> dict:
    """Deterministic verdict for one instruction at `now_utc`. Never raises for a complete row."""
    status = row.get("status")
    out = {"state": status, "reason": "inactive", "params": {}, "met": False, "usable": False,
           "ltp": None, "market_date": None, "downloaded_at": None, "source": None,
           "distance_pct": None, "progress": None, "baseline": None}
    target, op = row.get("target_price"), row.get("operator")
    if snap:
        ltp = float(snap["ltp"])
        out.update(ltp=ltp, market_date=str(snap.get("market_as_of") or "")[:10] or None,
                   downloaded_at=snap.get("fetched_at"), source=snap.get("source"))
        if target:
            out["distance_pct"] = (float(target) / ltp - 1) * 100 if ltp > 0 else None
    if mon and row.get("confirmed_version") is not None and int(mon.get("version") or -1) == int(row["confirmed_version"]):
        out["baseline"] = mon.get("baseline_price")
    out["progress"] = progress(out["baseline"], out["ltp"], target, op)
    if status == "triggered":
        out["reason"], out["progress"] = "triggered", 1.0
        return out
    if status == "paused":
        out["reason"] = "paused"
        return out
    if status != "active":
        return out
    today = _npt(now_utc).date()
    start, expiry = date.fromisoformat(row["start_date"]), date.fromisoformat(row["expiry_date"])
    if row.get("confirmed_version") is None or int(row["version"]) != int(row["confirmed_version"]):
        out.update(state="monitoring", reason="unconfirmed")
        return out
    if today > expiry:
        out.update(state="expired", reason="expired")
        return out
    if today < start:
        out.update(state="scheduled", reason="not_started", params={"start": start.isoformat()})
        return out
    out["state"] = "monitoring"
    reason, params = freshness(snap, now_utc, allow_simulated)
    if reason:
        out.update(reason=reason, params={"symbol": row["symbol"], **params})
        return out
    md = date.fromisoformat(out["market_date"])
    confirmed = _ts(row.get("confirmed_at"))
    if confirmed and _ts(snap.get("fetched_at")) < confirmed:
        out.update(reason="before_confirmation")
        return out
    if not start <= md <= expiry:
        out.update(reason="outside_window", params={"market_date": md.isoformat()})
        return out
    out["usable"] = True
    out["met"] = condition_met(out["ltp"], op, float(target))
    out["reason"] = "met" if out["met"] else "waiting"
    if out["baseline"] is None:
        out["progress"] = progress(out["ltp"], out["ltp"], target, op)
    return out


def snapshots(db) -> dict[str, dict]:
    p = db.latest_prices()
    return {} if p.empty else {str(r["symbol"]): r for r in p.to_dict("records")}


# ------------------------------------------------------------------ one check of every active instruction
def _refresh(db, fetch, now_utc) -> tuple[bool, str]:
    try:
        r = (fetch or market.fetch_latest_prices)()
        if alerts.same_as_saved(r.prices, r.market_as_of, db.latest_prices(), db.last_fetch_info(), now_utc=now_utc):
            return True, f"Prices from {r.source} unchanged since the last download."
        db.save_snapshot(r.prices, r.source, r.market_as_of, r.fetched_at)
        return True, f"Prices downloaded from {r.source} (market date {r.market_as_of or 'not shown'})."
    except Exception as e:  # noqa: BLE001 - network / parse failure: check on saved prices
        from nepse.agent import scrub
        return False, f"Price download failed ({scrub(e)[:200]}); saved prices were used."


def run_check(db, trigger: str = "manual", refresh: bool = False, fetch=None, now_utc: datetime | None = None,
              holder: str | None = None, allow_simulated: bool | None = None) -> dict:
    """Lock, optionally download prices, expire, check every active instruction, record triggers, log the run.
    Never raises. Returns {'status', 'run_id', 'checked', 'expired', 'new_triggers', 'reasons', 'message'}.
    Simulated prices count only in demo runs (allow_simulated defaults to trigger == 'demo')."""
    now_utc = now_utc or datetime.now(timezone.utc)
    allow_simulated = (trigger == "demo") if allow_simulated is None else allow_simulated
    from nepse import agent
    agent.recover_lock(db, JOB_NAME, now_utc)        # only a lock whose process is gone (PID check)
    now_s = ta.npt_iso(now_utc)
    holder = holder or f"{trigger}:{os.getpid()}:{datetime.now(timezone.utc).timestamp()}"
    base = {"checked": 0, "expired": 0, "new_triggers": [], "reasons": {}, "refreshed": False, "paper": None}
    if not db.acquire_job_lock(JOB_NAME, holder, LOCK_STALE_S):
        msg = "Another condition check is already running; this one was skipped."
        return {**base, "status": "skipped", "run_id": db.start_monitor_run(trigger, now_s, "skipped", msg),
                "message": msg}
    rid = db.start_monitor_run(trigger, now_s)
    notes, new, refreshed, expired, rows = [], [], False, 0, []
    try:
        if refresh:
            refreshed, note = _refresh(db, fetch, now_utc)
            notes.append(note)
        expired = ta.expire_due(db, _npt(now_utc).date())
        snaps, mon = snapshots(db), db.monitor_state()
        rows = db.instructions(["active"]).to_dict("records")
        met, reasons = [], defaultdict(int)
        for r in rows:
            a = assess(r, snaps.get(r["symbol"]), now_utc, mon.get(r["id"]), allow_simulated)
            reasons[a["reason"]] += 1
            baseline, bdate = a["baseline"], (mon.get(r["id"]) or {}).get("baseline_market_date")
            if baseline is None and a["usable"]:
                baseline, bdate = a["ltp"], a["market_date"]
            db.upsert_monitor({"instruction_id": r["id"], "version": int(r["confirmed_version"] or r["version"]),
                               "baseline_price": baseline, "baseline_market_date": bdate if baseline is not None else None,
                               "last_checked_at": now_s, "last_state": a["state"], "last_reason": a["reason"],
                               "last_price": a["ltp"], "last_market_date": a["market_date"],
                               "last_downloaded_at": a["downloaded_at"], "last_source": a["source"]})
            if a["met"]:
                met.append((r, a))
        sides = defaultdict(set)
        for r, _ in met:
            sides[r["symbol"]].add(r["side"])
        for r, a in met:
            others = [x["id"] for x, _ in met if x["symbol"] == r["symbol"] and x["side"] != r["side"]]
            t = {"symbol": r["symbol"], "side": r["side"], "qty_mode": r["qty_mode"], "quantity": r["quantity"],
                 "operator": r["operator"], "target_price": float(r["target_price"]), "market_price": a["ltp"],
                 "market_date": a["market_date"], "price_source": a["source"], "downloaded_at": a["downloaded_at"],
                 "simulated": int(str(a["source"] or "").startswith("Simulated")),
                 "conflict": int(len(sides[r["symbol"]]) > 1), "conflict_with": ",".join(others) or None, "run_id": rid}
            details = {"market_price": a["ltp"], "market_date": a["market_date"], "price_source": a["source"],
                       "downloaded_at": a["downloaded_at"], "version": int(r["confirmed_version"]),
                       "conflict_with": others, "note": "Condition detected only. No order was placed."}
            tid = db.record_trigger(r["id"], int(r["confirmed_version"]), t, now_s, details)
            if tid:
                new.append({**t, "id": tid, "instruction_id": r["id"]})
                db.upsert_monitor({**db.monitor_state()[r["id"]], "last_state": "triggered", "last_reason": "triggered"})
        info = db.last_fetch_info() or {}
        msg = " ".join(notes + [f"{len(rows)} active instruction(s) checked, {len(new)} triggered, {expired} expired."])
        if any(t["conflict"] for t in new):
            msg += " Conflicting buy and sell conditions were met together; both are flagged."
        if new:   # Phase 3: only AUTHORIZED triggers of THIS run are paper-executed (virtual money, never raises)
            from nepse import paper
            base["paper"] = paper.process(db, new, now_utc, run_id=rid, allow_simulated=allow_simulated)
            if base["paper"]["message"] and base["paper"]["orders"]:
                msg += " " + base["paper"]["message"]
        db.finish_monitor_run(rid, ta.npt_iso(), "ok", checked=len(rows), triggered=len(new), expired=expired,
                              refreshed=int(refreshed), market_date=info.get("market_as_of"),
                              price_source=info.get("source"), message=msg)
        return {**base, "status": "ok", "run_id": rid, "checked": len(rows), "expired": expired, "new_triggers": new,
                "reasons": dict(reasons), "refreshed": refreshed, "message": msg}
    except Exception as e:  # noqa: BLE001 - record every failure, never crash the caller
        msg = " ".join(notes + [f"Check failed: {type(e).__name__}: {str(e)[:300]}"])
        db.finish_monitor_run(rid, ta.npt_iso(), "failed", checked=len(rows), triggered=len(new), expired=expired,
                              refreshed=int(refreshed), message=msg)
        return {**base, "status": "failed", "run_id": rid, "new_triggers": new, "message": msg}
    finally:
        db.release_job_lock(JOB_NAME, holder)


# ------------------------------------------------------------------ notifications (Windows)
def notify_triggers(triggers: list[dict], ui, send=None) -> int:
    """One Windows notification per new trigger (conflicts first, at most MAX_TOASTS, then a summary)."""
    send = send or alerts.toast
    items = sorted(triggers, key=lambda t: -int(t.get("conflict") or 0))
    sent = 0
    for t in items[:MAX_TOASTS]:
        title = ui.T(NOTIFY_TEXT["title"]).format(symbol=t["symbol"])
        if t.get("conflict"):
            body = ui.T(NOTIFY_TEXT["conflict"]).format(symbol=t["symbol"])
        else:
            body = ui.T(NOTIFY_TEXT["body"]).format(summary=ta.summary(t, ui), price=ui.npr(t["market_price"], 2)
                                                    .replace("Rs. ", "").replace("रु. ", ""), date=ui.date(t["market_date"]))
        sent += bool(send(title, body))
    if len(items) > MAX_TOASTS:
        sent += bool(send(ui.T(NOTIFY_TEXT["title"]).format(symbol="NEPSE"),
                          ui.T(NOTIFY_TEXT["more"]).format(n=ui.num(len(items) - MAX_TOASTS, "d"))))
    return sent


# ------------------------------------------------------------------ live runs (scheduled script)
def live_interval(get_setting) -> int:
    try:
        v = int(get_setting(INTERVAL_KEY, str(alerts.DEFAULT_INTERVAL)))
    except (TypeError, ValueError):
        return alerts.DEFAULT_INTERVAL
    return v if v in alerts.INTERVALS else alerts.DEFAULT_INTERVAL


def due_for_live_run(db, now_utc: datetime | None = None, trigger: str = "scheduled") -> tuple[bool, str]:
    """Sun-Thu 11:00-15:45 Nepal time and at least the chosen interval since the last scheduled check."""
    now_utc = now_utc or datetime.now(timezone.utc)
    if not alerts.in_live_window(now_utc):
        return False, "Outside Sun-Thu 11:00-15:45 Nepal time."
    last = db.last_monitor_run(trigger=trigger)
    gap = timedelta(minutes=live_interval(db.get_setting)) - timedelta(seconds=45)
    if last and last["status"] not in ("skipped", "interrupted") and now_utc - _ts(last["started_at"]) < gap:
        return False, "Checked less than the chosen interval ago."
    return True, ""


# ------------------------------------------------------------------ simulation (nothing saved)
def simulate(db, prices: dict[str, float], now_utc: datetime, market_date: date | None = None) -> dict:
    """Run the real check on an in-memory COPY of the database with simulated prices (labelled SIM_SOURCE)
    and a simulated Nepal date/time. The real database, prices and instructions are never changed."""
    from nepse.db import PortfolioDB
    mem = PortfolioDB(":memory:")
    try:
        db.conn.backup(mem.conn)
        md = market_date or _npt(now_utc).date()
        if prices:
            mem.save_snapshot(pd.DataFrame({"symbol": list(prices), "ltp": [float(v) for v in prices.values()]}),
                              SIM_SOURCE, md.isoformat(), now_utc.astimezone(timezone.utc).replace(microsecond=0).isoformat())
        before = {r["id"]: r for r in mem.instructions(["active"]).to_dict("records")}
        res = run_check(mem, "demo", now_utc=now_utc)
        snaps, mon = snapshots(mem), mem.monitor_state()
        rows = []
        for iid in before:
            r = mem.instruction(iid)
            a = assess(r, snaps.get(r["symbol"]), now_utc, mon.get(iid))
            m = mon.get(iid) or {}
            rows.append({"id": iid, "status": r["status"], "state": a["state"] if r["status"] != "triggered" else "triggered",
                         "reason": m.get("last_reason", a["reason"]) if r["status"] != "expired" else "expired",
                         "params": a["params"], "ltp": a["ltp"], "target_price": r["target_price"],
                         "distance_pct": a["distance_pct"], "summary": ta.summary(ta.fields_of(r)),
                         "fields": ta.fields_of(r)})
        return {"run": res, "rows": rows}
    finally:
        mem.conn.close()


# ------------------------------------------------------------------ isolated demonstration database
def next_trading_days(after: date, n: int) -> list[date]:
    out, d = [], after
    while len(out) < n:
        d += timedelta(days=1)
        if d.weekday() in market.TRADING_WEEKDAYS:
            out.append(d)
    return out


def at_npt(d: date, hh: int = 13, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), ta.NPT_TZ).astimezone(timezone.utc)


def build_demo(path, today: date | None = None, log=print) -> list[dict]:
    """Create an ISOLATED demo database at `path` (refuses the real portfolio database), confirm sample
    instructions and replay a simulated timeline of prices and dates through run_check. Returns one dict
    per step. Every simulated price is saved with source SIM_SOURCE in that file only."""
    from pathlib import Path

    from nepse.db import DEFAULT_DB_PATH, PortfolioDB
    path = Path(path).resolve()
    real = {Path(DEFAULT_DB_PATH).resolve(), Path(os.environ.get("NEPSE_DB_PATH", DEFAULT_DB_PATH)).resolve()}
    if path in real:
        raise ValueError("The demo never uses your portfolio database. Choose another file.")
    for p in (path, path.with_name(path.name + "-journal")):
        if p.exists():
            p.unlink()
    db = PortfolioDB(path)
    db.set_setting("auto_refresh", "0")
    db.set_setting("database_kind", "demo")       # scheduled (production) mode refuses it
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0, "demo")
    db.add_transaction("2025-02-10", "UPPER", "BUY", 50, 200, 0, "demo")
    today = today or ta.today_npt()
    d1, d2, d3, d4, d5 = next_trading_days(today, 5)
    ny = next_trading_days(date(today.year + 1, 1, 1) - timedelta(days=1), 1)[0]
    specs = {
        "A": dict(symbol="NABIL", side="BUY", quantity=100, operator="<=", target_price=400, start_date=today,
                  expiry_date=today + timedelta(days=30)),
        "B": dict(symbol="NABIL", side="SELL", qty_mode="all", operator=">=", target_price=600,
                  start_date=date(today.year + 1, 1, 1), expiry_date=date(today.year + 1, 12, 31)),
        "C": dict(symbol="UPPER", side="BUY", quantity=50, operator="<=", target_price=180, start_date=today,
                  expiry_date=today + timedelta(days=60)),
        "D": dict(symbol="NICA", side="BUY", quantity=10, operator="<=", target_price=520, start_date=d3,
                  expiry_date=today + timedelta(days=60)),
        "E": dict(symbol="NICA", side="SELL", quantity=10, operator=">=", target_price=510, start_date=d3,
                  expiry_date=today + timedelta(days=60)),
        "F": dict(symbol="HDL", side="BUY", quantity=10, operator="<=", target_price=900, start_date=today,
                  expiry_date=d2),
    }
    ids = {}
    for k, f in specs.items():
        f = {**f, "start_date": f["start_date"].isoformat(), "expiry_date": f["expiry_date"].isoformat()}
        iid = ta.create_draft(db, f, f"demo instruction {k}", "manual")
        c = ta.build_context(db, today)
        ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
        ids[k] = iid
        log(f"{k} {iid}: {ta.summary(ta.fields_of(db.instruction(iid)))}")
    steps = [
        ("prices well away from the targets; D/E not started; B starts next year", d1, d1,
         {"NABIL": 455, "UPPER": 190, "NICA": 600, "HDL": 1000}),
        ("NABIL falls to 398: A is met", d2, d2, {"NABIL": 398, "UPPER": 185, "NICA": 600, "HDL": 980}),
        ("NABIL 395 again: A does not trigger twice. NICA 515: buy (<= 520) and sell (>= 510) both met: conflict. "
         "F expired yesterday", d3, d3, {"NABIL": 395, "UPPER": 182, "NICA": 515, "HDL": 850}),
        ("UPPER 175 but the source still reports the previous session's market date: stale, nothing triggers", d4, d3,
         {"UPPER": 175}),
        ("UPPER 178 with today's market date: C is met", d4, d4, {"UPPER": 178}),
        ("next year: NABIL 610 - B (sell all, future-year instruction) is met", ny, ny, {"NABIL": 610}),
    ]
    out = []
    for label, day, md, px in steps:
        now = at_npt(day)
        db.save_snapshot(pd.DataFrame({"symbol": list(px), "ltp": [float(v) for v in px.values()]}), SIM_SOURCE,
                         md.isoformat(), (now - timedelta(minutes=2)).replace(microsecond=0).isoformat())
        res = run_check(db, "demo", now_utc=now)
        names = {v: k for k, v in ids.items()}
        trig = sorted(names[t["instruction_id"]] + (" (conflict)" if t["conflict"] else "") for t in res["new_triggers"])
        statuses = {k: db.instruction(v)["status"] for k, v in ids.items()}
        log(f"\n[{ta.npt_iso(now)[:16].replace('T', ' ')} NPT, market date {md}] {label}")
        log(f"  prices: {px}")
        log(f"  triggered now: {', '.join(trig) or 'none'}   expired now: {res['expired']}")
        log("  statuses: " + ", ".join(f"{k}={s}" for k, s in statuses.items()))
        out.append({"label": label, "now": now, "market_date": md, "prices": px, "result": res, "statuses": statuses,
                    "triggered": trig})
    db.conn.close()
    return out
