"""Conditional instructions - Phase 5: the autonomous BACKGROUND agent (Windows Task Scheduler, no Streamlit,
no Claude, never TMS).

`scripts/run_conditional_orders.py --live` runs every 5 minutes. Each invocation:
  1. preflight()  - sqlite only (no pandas): refuses a missing database, anything under the Downloads folder and
     demonstration databases; writes a HEARTBEAT (the only evidence the task fires outside market hours); stops
     when paused (master pause), outside Sun-Thu 11:00-15:45 Nepal time, or on a closure date you entered.
  2. run_live()   - the agent lock (PID-checked recovery of abandoned locks), runs left 'running' by a killed
     process are marked 'interrupted', the chosen interval, a price download with bounded retries, then the
     existing monitor.run_check (expiry, freshness, triggers, AUTHORIZED paper trades) with database-lock retries,
     the failure streak, and notifications.
Nothing is ever caught up: after sleep / shutdown the first check downloads new prices; older prices are stale by
monitor.freshness, and paper trading only executes triggers of the same run (<= 30 min old). Closure dates only
skip runs - they never change which session counts as the latest, so they cannot make old prices fresh.
Simulated prices are refused outside demo runs (monitor.freshness allow_simulated=False).

Time: everything is computed from UTC in Nepal time (UTC+05:45, no daylight saving); the computer's time zone and
US daylight saving cannot move the window. The task repeats every 5 minutes from a one-time start with no end, so
there is no local-midnight reset either.

Locks: a lock is released only when its process is gone (Windows: OpenProcess / GetExitCodeProcess) or the PID now
belongs to a non-Python program (PID reuse), and only after LOCK_GRACE_S. A live Python owner is never touched.

Notifications (agent_notifications): one row per event key (UNIQUE), pending -> sending -> sent | failed |
suppressed. 'sent' = Windows accepted the request (PowerShell exit 0); the app cannot confirm it was displayed.
At most MAX_PER_RUN per run (the rest suppressed + one summary), a failed one is retried once after RETRY_AFTER,
an attempt interrupted mid-send is never retried (outcome unknown). Private mode hides symbols and amounts.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

NPT = timezone(timedelta(hours=5, minutes=45), "NPT")
JOB_NAME = "agent_live"
TASK_NAME = "NEPSE Conditional Orders"      # separate from the existing alerts and weekly tasks
TASK_REPEAT_MIN = 5
LOCK_STALE_S = 6 * 3600                     # time-only fallback (another computer); PID check is the normal path
LOCK_GRACE_S = 60
TRADING_WEEKDAYS = (6, 0, 1, 2, 3)          # Sun-Thu (same as market.TRADING_WEEKDAYS; a test checks)
WINDOW = ((11, 0), (15, 45))                # session 11:00-15:00 + settle (same as alerts.LIVE_*; a test checks)
RETRY_DELAYS = (10, 30)                     # 3 download attempts, < 1 minute in total
LOCKED_RETRIES, LOCKED_DELAY = 2, 5
FAILURE_STREAK = 3
MAX_PER_RUN = 3
MAX_ATTEMPTS = 2
RETRY_AFTER = timedelta(minutes=10)
RECENT = timedelta(hours=24)
EVIDENCE_MAX_AGE = timedelta(minutes=2 * TASK_REPEAT_MIN + 2)

HEARTBEAT_KEY, PAUSE_KEY, CLOSED_KEY = "agent_heartbeat", "agent_paused", "agent_closed_dates"
DETAILS_KEY, FAIL_KEY, SINCE_KEY, KIND_KEY = "agent_notify_details", "agent_failures", "agent_notify_since", "database_kind"

REFUSALS = {
    "missing": "The database file does not exist: {path}. The agent never creates one.",
    "downloads": "Refused: {path} is inside the Downloads folder (the original copy). Use this project's database.",
    "demo": "Refused: {path} is a demonstration database. Scheduled (production) mode never uses demo data.",
    "clock": "--now is for testing only and is refused for this project's real database.",
}
HEARTBEAT_STATES = {"outside_hours": "Outside NEPSE hours (Nepal time) - not checked",
                    "closed_date": "Closure date you entered - not checked", "paused": "Paused by you - not checked",
                    "refused_demo": "Refused: demonstration database", "busy": "Another agent process was running",
                    "waiting_interval": "Waiting for the chosen interval", "checking": "Checking",
                    "ok": "Check finished", "failed": "Check failed", "download_failed": "Price download failed"}
AGENT_STATES = {"paused": "Paused", "checking": "Checking now (process running)",
                "active": "Active - recent heartbeat", "stale": "No recent heartbeat", "never": "Never run"}
NOTE_STATUS = {"pending": "Waiting", "sending": "Sending (outcome unknown)",
               "sent": "Accepted by Windows (display not confirmed)", "failed": "Could not be shown",
               "suppressed": "Not shown"}
NOTE_KINDS = {"condition_met": "Condition met", "paper_filled": "Paper trade filled", "paper_rejected": "Paper trade rejected",
              "tms_ready": "TMS preview available", "expired": "Instruction expired", "failure": "Monitoring failure",
              "recovered": "Monitoring recovered", "summary": "Summary"}
NOTE_TEXT = {
    "condition_met": ("Condition met: {symbol}", "{summary} Price Rs. {price}, market date {date}. No real order was placed."),
    "paper_filled": ("Paper trade: {side} {symbol}", "Simulated {side} of {units} {symbol} at Rs. {price} with virtual money. Virtual cash Rs. {cash}."),
    "paper_rejected": ("Paper trade rejected: {symbol}", "{reason}"),
    "tms_ready": ("Order preview available: {symbol}", "You can prepare a manual TMS order preview for {id}. Nothing was sent to TMS."),
    "expired": ("Instruction expired: {symbol}", "{id} passed its expiry date (Nepal time)."),
    "failure": ("NEPSE monitoring problem", "{n} checks in a row had problems: {error}"),
    "recovered": ("NEPSE monitoring recovered", "Checks are working again."),
    "summary": ("NEPSE: {n} more updates", "Open the Trading agent page to see them."),
}
PRIVATE_TITLE = "NEPSE Portfolio Insights"
PRIVATE_BODY = {
    "condition_met": "A trading condition was met. Open the app for details.",
    "paper_filled": "A paper trade was recorded. Open the app for details.",
    "paper_rejected": "A paper trade was not executed. Open the app for details.",
    "tms_ready": "A manual order preview can be prepared. Open the app for details.",
    "expired": "An instruction expired. Open the app for details.",
    "failure": "Background monitoring has problems. Open the app for details.",
    "recovered": "Background monitoring is working again.",
    "summary": "There are more updates. Open the app for details.",
}
PRIORITY = {"paper_filled": 0, "paper_rejected": 1, "condition_met": 2, "tms_ready": 3, "failure": 4, "expired": 5,
            "recovered": 6, "summary": 7}           # what is shown first when the per-check limit applies
SENSITIVE = {"condition_met", "paper_filled", "paper_rejected", "tms_ready", "expired"}


# ------------------------------------------------------------------ small helpers (no pandas)
def npt(now_utc: datetime) -> datetime:
    return now_utc.astimezone(NPT)


def iso(now_utc: datetime) -> str:
    return npt(now_utc).replace(microsecond=0).isoformat()


def _ts(v) -> datetime | None:
    if not v:
        return None
    t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def in_window(now_utc: datetime) -> bool:
    n = npt(now_utc)
    return n.weekday() in TRADING_WEEKDAYS and WINDOW[0] <= (n.hour, n.minute) < WINDOW[1]


def scrub(text) -> str:
    """Remove anything that looks like a credential or a URL query from a log message."""
    t = str(text or "")
    t = re.sub(r"sk-ant-[A-Za-z0-9_\-]+", "sk-ant-***", t)
    t = re.sub(r"(?i)\b(api[_-]?key|token|password|passwd|secret|authorization|cookie|otp|session)(\s*[=:]\s*)\S+",
               r"\1\2***", t)
    t = re.sub(r"(https?://[^\s?#'\"]+)[?#][^\s'\"]*", r"\1", t)
    return t


def closed_dates(raw) -> list[str]:
    """Valid ISO dates from the setting (JSON list). Anything else is ignored."""
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    out = set()
    for x in items if isinstance(items, list) else []:
        try:
            out.add(date.fromisoformat(str(x)[:10]).isoformat())
        except ValueError:
            pass
    return sorted(out)


def set_closed_dates(db, dates) -> list[str]:
    clean = closed_dates(json.dumps([str(d) for d in dates]))
    db.set_setting(CLOSED_KEY, json.dumps(clean))
    event(db, "closed_dates_changed", {"dates": clean})
    return clean


def set_paused(db, on: bool) -> None:
    db.set_setting(PAUSE_KEY, "1" if on else "0")
    event(db, "paused" if on else "resumed", {})


def _set(conn, key: str, value: str) -> None:
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, value))
    conn.commit()


def _get(conn, key: str, default=None):
    try:
        r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return default
    return r[0] if r else default


def write_heartbeat(conn, now_utc: datetime, state: str, detail: str = "") -> None:
    _set(conn, HEARTBEAT_KEY, json.dumps({"at": iso(now_utc), "state": state, "pid": os.getpid(),
                                          "detail": scrub(detail)[:300]}))


def is_demo_db(get) -> bool:
    return get(KIND_KEY) == "demo" or get("tms_demo") == "1"


def mark_demo(db) -> None:
    db.set_setting(KIND_KEY, "demo")


def path_refusal(db_path) -> str | None:
    p = Path(db_path).resolve()
    if not p.exists():
        return "missing"
    downloads = (Path.home() / "Downloads").resolve()
    if downloads == p or downloads in p.parents:
        return "downloads"
    if "demo" in p.name.lower():          # older demo files have no marker inside
        return "demo"
    return None


def preflight(db_path, now_utc: datetime) -> tuple[bool, str]:
    """Cheap gate before anything heavy (runs every 5 minutes, all day). (proceed, state)."""
    ref = path_refusal(db_path)
    if ref:
        return False, ref
    p = Path(db_path).resolve()
    conn = sqlite3.connect(f"file:{p.as_posix()}?mode=rw", uri=True, timeout=15)
    try:
        get = lambda k, d=None: _get(conn, k, d)  # noqa: E731
        if is_demo_db(get):
            write_heartbeat(conn, now_utc, "refused_demo")
            return False, "demo"
        if get(PAUSE_KEY) == "1":
            write_heartbeat(conn, now_utc, "paused")
            return False, "paused"
        if not in_window(now_utc):
            write_heartbeat(conn, now_utc, "outside_hours")
            return False, "outside_hours"
        if npt(now_utc).date().isoformat() in closed_dates(get(CLOSED_KEY)):
            write_heartbeat(conn, now_utc, "closed_date")
            return False, "closed_date"
        return True, "due"
    except sqlite3.Error as e:
        return False, "db_error:" + scrub(e)[:100]
    finally:
        conn.close()


def event(db, name: str, details: dict, now_utc: datetime | None = None) -> None:
    with db.conn:
        db.conn.execute("INSERT INTO agent_events (at, event, details) VALUES (?,?,?)",
                        (iso(now_utc or datetime.now(timezone.utc)), name, json.dumps(details, default=str)))


# ------------------------------------------------------------------ process ownership and lock recovery
def process_info(pid: int) -> tuple[bool, str | None]:
    """(alive, executable name). Windows: OpenProcess + GetExitCodeProcess + QueryFullProcessImageName."""
    if pid <= 0:
        return False, None
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False, None
        except PermissionError:
            return True, None
        return True, None
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, int(pid))            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5, None         # access denied = exists, owned by someone else
    try:
        code = wintypes.DWORD()
        if not k.GetExitCodeProcess(h, ctypes.byref(code)):
            return True, None
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        name = os.path.basename(buf.value).lower() if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)) else None
        return code.value == 259, name                    # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def recover_lock(db, name: str, now_utc: datetime | None = None, info=process_info) -> str:
    """'free' | 'active' | 'recovered' | 'unknown'. Releases a lock ONLY if its owner process is gone (or the PID
    now belongs to a non-Python program) and the lock is older than LOCK_GRACE_S. Never a live Python owner."""
    now_utc = now_utc or datetime.now(timezone.utc)
    row = db.conn.execute("SELECT holder, acquired_at FROM job_locks WHERE name = ?", (name,)).fetchone()
    if row is None:
        return "free"
    m = re.match(r"^[^:]+:(\d+):", row["holder"] or "")
    if not m:
        return "unknown"
    pid = int(m.group(1))
    alive, exe = info(pid)
    if alive and (exe is None or "python" in exe):
        return "active"
    acquired = _ts(row["acquired_at"])
    if acquired and (datetime.now(timezone.utc) - acquired).total_seconds() < LOCK_GRACE_S:
        return "active"
    with db.conn:
        n = db.conn.execute("DELETE FROM job_locks WHERE name = ? AND holder = ?", (name, row["holder"])).rowcount
    if n:
        event(db, "lock_recovered", {"lock": name, "pid": pid, "process_alive": alive, "process": exe}, now_utc)
    return "recovered" if n else "free"


def lock_owner_running(db, name: str = JOB_NAME, info=process_info) -> bool:
    row = db.conn.execute("SELECT holder FROM job_locks WHERE name = ?", (name,)).fetchone()
    m = re.match(r"^[^:]+:(\d+):", row["holder"] or "") if row else None
    if not m:
        return False
    alive, exe = info(int(m.group(1)))
    return alive and (exe is None or "python" in exe)


def mark_interrupted(db, now_utc: datetime) -> int:
    """Checks left 'running' by a process that ended (lock free) become 'interrupted' - nothing is redone."""
    from nepse import monitor
    if db.conn.execute("SELECT 1 FROM job_locks WHERE name = ?", (monitor.JOB_NAME,)).fetchone():
        return 0
    with db.conn:
        n = db.conn.execute(
            "UPDATE monitor_runs SET status = 'interrupted', finished_at = ?, message = COALESCE(message, '') || ?"
            " WHERE status = 'running'", (iso(now_utc), " Interrupted: the process ended before this check finished; "
                                          "nothing was redone.")).rowcount
    if n:
        event(db, "runs_interrupted", {"count": n}, now_utc)
    return n


# ------------------------------------------------------------------ one background invocation
def fetch_with_retry(fetch, sleep, attempts: list, delays=RETRY_DELAYS):
    def wrapped():
        last = None
        for i in range(len(delays) + 1):
            try:
                r = fetch()
                attempts.append("ok")
                return r
            except Exception as e:  # noqa: BLE001 - any download failure is retried a bounded number of times
                last = e
                attempts.append(scrub(f"{type(e).__name__}: {e}")[:200])
                if i < len(delays):
                    sleep(delays[i])
        raise last
    return wrapped


def heartbeat(db, now_utc: datetime, state: str, detail: str = "") -> None:
    write_heartbeat(db.conn, now_utc, state, detail)


def run_live(db, now_utc: datetime | None = None, refresh: bool = True, fetch=None, sleep=_time.sleep, send=None,
             ui=None, trigger: str = "scheduled", allow_simulated: bool = False) -> dict:
    """One background check (after preflight). Never raises for ordinary failures."""
    from nepse import i18n, market, monitor, paper
    now_utc = now_utc or datetime.now(timezone.utc)
    db.conn.execute("PRAGMA busy_timeout = 15000")
    ui = ui or i18n.UI(db.get_setting("lang", "en"))
    recover_lock(db, JOB_NAME, now_utc)
    holder = f"agent:{os.getpid()}:{datetime.now(timezone.utc).timestamp()}"
    if db.get_setting(PAUSE_KEY, "0") == "1":
        heartbeat(db, now_utc, "paused")
        return {"status": "paused", "message": "Background monitoring is paused."}
    if not db.acquire_job_lock(JOB_NAME, holder, LOCK_STALE_S):
        heartbeat(db, now_utc, "busy")
        return {"status": "busy", "message": "Another agent process is running; this one stopped."}
    try:
        for name in (monitor.JOB_NAME, paper.JOB_NAME):
            recover_lock(db, name, now_utc)
        mark_interrupted(db, now_utc)
        due, why = monitor.due_for_live_run(db, now_utc, trigger)
        if not due:
            heartbeat(db, now_utc, "waiting_interval", why)
            return {"status": "waiting", "message": why}
        heartbeat(db, now_utc, "checking")
        attempts: list = []
        wrapped = fetch_with_retry(fetch or market.fetch_latest_prices, sleep, attempts)
        for k in range(LOCKED_RETRIES + 1):
            r = monitor.run_check(db, trigger, refresh=refresh, fetch=wrapped, now_utc=now_utc,
                                  holder=f"{trigger}:{os.getpid()}:{datetime.now(timezone.utc).timestamp()}",
                                  allow_simulated=allow_simulated)
            if r["status"] == "failed" and "locked" in r["message"].lower() and k < LOCKED_RETRIES:
                sleep(LOCKED_DELAY)
                continue
            break
        download_failed = refresh and r["status"] == "ok" and not r.get("refreshed")
        problem = r["status"] == "failed" or download_failed
        _failure_streak(db, now_utc, r, problem, ui)
        collect(db, now_utc, ui)
        sent = deliver(db, send, now_utc, ui)
        state = "failed" if r["status"] == "failed" else "download_failed" if download_failed else \
            ("busy" if r["status"] == "skipped" else "ok")
        heartbeat(db, now_utc, state, r["message"])
        return {**r, "attempts": attempts, "download_failed": download_failed, "notifications": sent,
                "message": scrub(r["message"])}
    except Exception as e:  # noqa: BLE001 - recorded, never crash the scheduled task
        heartbeat(db, now_utc, "failed", f"{type(e).__name__}: {e}")
        event(db, "agent_error", {"error": scrub(f"{type(e).__name__}: {e}")[:300]}, now_utc)
        return {"status": "failed", "message": scrub(f"{type(e).__name__}: {e}")}
    finally:
        db.release_job_lock(JOB_NAME, holder)


def _failure_streak(db, now_utc, r, problem: bool, ui) -> None:
    try:
        st = json.loads(db.get_setting(FAIL_KEY, "{}") or "{}")
    except ValueError:
        st = {}
    if problem:
        st["count"] = int(st.get("count", 0)) + 1
        st.setdefault("first_run", r.get("run_id"))
        st["error"] = scrub(r.get("message"))[:160]
        if st["count"] >= FAILURE_STREAK and not st.get("notified"):
            _queue(db, f"failure:{st['first_run']}", "failure", now_utc, ui, n=st["count"], error=st["error"])
            st["notified"] = True
    else:
        if st.get("notified"):
            with db.conn:   # an unsent problem notice is outdated once checks work again
                db.conn.execute("UPDATE agent_notifications SET status = 'suppressed', detail = 'resolved before it"
                                " could be shown' WHERE key = ? AND status IN ('pending','failed')",
                                (f"failure:{st.get('first_run')}",))
            _queue(db, f"recovered:{st.get('first_run')}", "recovered", now_utc, ui)
        st = {"count": 0}
    db.set_setting(FAIL_KEY, json.dumps(st))


# ------------------------------------------------------------------ notifications
def _text(kind: str, ui, details: bool, **params) -> tuple[str, str]:
    if not details and kind in SENSITIVE:
        return ui.T(PRIVATE_TITLE), ui.T(PRIVATE_BODY[kind])
    title, body = NOTE_TEXT[kind]
    return ui.T(title).format(**params), ui.T(body).format(**params)


def _queue(db, key: str, kind: str, now_utc: datetime, ui, **params) -> bool:
    details = db.get_setting(DETAILS_KEY, "1") == "1"
    title, body = _text(kind, ui, details, **params)
    with db.conn:
        n = db.conn.execute("INSERT OR IGNORE INTO agent_notifications (key, kind, created_at, status, title, body)"
                            " VALUES (?,?,?,?,?,?)", (key, kind, iso(now_utc), "pending", title[:200], body[:400])).rowcount
    return n == 1


def collect(db, now_utc: datetime, ui) -> int:
    """Queue notifications for events since the agent's first run (never older history) and the last 24 hours."""
    from nepse import monitor, paper, tms
    from nepse import trading_agent as ta
    since = db.get_setting(SINCE_KEY)
    if not since:
        since = iso(now_utc)
        db.set_setting(SINCE_KEY, since)
    cutoff = max(since, iso(now_utc - RECENT))
    money = lambda x: ui.npr(x, 2).replace("Rs. ", "").replace("रु. ", "")  # noqa: E731
    n = 0
    session = monitor.expected_session_date(now_utc).isoformat()
    demo = is_demo_db(db.get_setting)
    for t in db.conn.execute("SELECT * FROM instruction_triggers WHERE detected_at >= ? ORDER BY id", (cutoff,)).fetchall():
        t = dict(t)
        if not t["notified"]:
            n += _queue(db, f"trigger:{t['id']}", "condition_met", now_utc, ui, symbol=t["symbol"],
                        summary=ta.summary(t, ui).split(",")[0] + ".", price=money(t["market_price"]),
                        date=ui.date(t["market_date"]))
        ready = (not t["conflict"] and (demo or not t["simulated"]) and not tms.halted(db)
                 and str(t["market_date"])[:10] == session
                 and not db.conn.execute("SELECT 1 FROM tms_preparations WHERE trigger_id = ?", (t["id"],)).fetchone())
        if ready:
            n += _queue(db, f"tms:{t['id']}", "tms_ready", now_utc, ui, symbol=t["symbol"], id=t["instruction_id"])
    for o in db.conn.execute("SELECT * FROM paper_orders WHERE created_at >= ? ORDER BY id", (cutoff,)).fetchall():
        o = dict(o)
        if o["status"] == "filled":
            n += _queue(db, f"paper:{o['id']}", "paper_filled", now_utc, ui, side=ui.T("Buy" if o["side"] == "BUY" else "Sell"),
                        symbol=o["symbol"], units=ui.units(o["units"]), price=money(o["price"]), cash=money(o["cash_after"]))
        else:
            n += _queue(db, f"paper:{o['id']}", "paper_rejected", now_utc, ui, symbol=o["symbol"],
                        reason=paper.render_reason(o["reason"], o["reason_params"], ui))
    # an instruction expires the day after its expiry date: only recent ones, and none from before the first run
    floor = (min(npt(now_utc).date(), date.fromisoformat(since[:10])) - timedelta(days=1)).isoformat()
    floor = max(floor, (npt(now_utc).date() - timedelta(days=1)).isoformat())
    for e in db.conn.execute("SELECT id, symbol FROM trade_instructions WHERE status = 'expired' AND expiry_date >= ?",
                             (floor,)).fetchall():
        n += _queue(db, f"expired:{e['id']}", "expired", now_utc, ui, id=e["id"], symbol=e["symbol"])
    return n


def _safe_send(send, title, body) -> tuple[bool, str]:
    try:
        return bool(send(title, body)), ""
    except Exception as e:  # noqa: BLE001
        return False, scrub(f"{type(e).__name__}: {e}")[:200]


def deliver(db, send, now_utc: datetime, ui, max_per_run: int = MAX_PER_RUN) -> dict:
    """Send pending notifications (and failed ones once more after RETRY_AFTER). Returns counts by outcome."""
    from nepse import alerts, monitor
    send = send or alerts.toast
    now_s = iso(now_utc)
    out = {"sent": 0, "failed": 0, "suppressed": 0}
    with db.conn:   # an attempt that never finished: the outcome is unknown, so it is not repeated
        db.conn.execute("UPDATE agent_notifications SET status = 'failed', detail = ? WHERE status = 'sending' AND"
                        " last_attempt_at < ?", ("interrupted while sending - outcome unknown, not repeated",
                                                 iso(now_utc - RETRY_AFTER)))
        db.conn.execute("UPDATE agent_notifications SET attempts = ? WHERE status = 'failed' AND detail LIKE"
                        " 'interrupted while sending%'", (MAX_ATTEMPTS,))
    rows = db.conn.execute(
        "SELECT * FROM agent_notifications WHERE status = 'pending' OR (status = 'failed' AND attempts < ? AND"
        " last_attempt_at <= ?) ORDER BY id", (MAX_ATTEMPTS, iso(now_utc - RETRY_AFTER))).fetchall()
    rows = sorted(rows, key=lambda r: (PRIORITY.get(r["kind"], 9), r["id"]))
    if db.get_setting(monitor.NOTIFY_KEY, "1") != "1":
        with db.conn:
            db.conn.execute("UPDATE agent_notifications SET status = 'suppressed', detail = 'notifications are off'"
                            " WHERE status = 'pending'")
        return {**out, "suppressed": sum(r["status"] == "pending" for r in rows)}
    tried = 0
    for r in rows:
        if tried >= max_per_run:
            if r["status"] == "pending":
                with db.conn:
                    db.conn.execute("UPDATE agent_notifications SET status = 'suppressed', detail = 'limit per check'"
                                    " WHERE id = ? AND status = 'pending'", (r["id"],))
                out["suppressed"] += 1
            continue
        with db.conn:
            claimed = db.conn.execute("UPDATE agent_notifications SET status = 'sending', attempts = attempts + 1,"
                                      " last_attempt_at = ? WHERE id = ? AND status = ?", (now_s, r["id"], r["status"])).rowcount
        if not claimed:
            continue                              # another process took it
        tried += 1
        ok, err = _safe_send(send, r["title"], r["body"])
        with db.conn:
            db.conn.execute("UPDATE agent_notifications SET status = ?, detail = ? WHERE id = ?",
                            ("sent" if ok else "failed", "" if ok else (err or "Windows did not accept it"), r["id"]))
        out["sent" if ok else "failed"] += 1
        if ok and r["key"].startswith("trigger:"):
            db.mark_triggers_notified([int(r["key"].split(":")[1])])
    if out["suppressed"]:
        key = f"summary:{now_s}"
        if _queue(db, key, "summary", now_utc, ui, n=ui.num(out["suppressed"], "d")):
            r = db.conn.execute("SELECT * FROM agent_notifications WHERE key = ?", (key,)).fetchone()
            with db.conn:
                db.conn.execute("UPDATE agent_notifications SET status = 'sending', attempts = 1, last_attempt_at = ?"
                                " WHERE id = ?", (now_s, r["id"]))
            ok, err = _safe_send(send, r["title"], r["body"])
            with db.conn:
                db.conn.execute("UPDATE agent_notifications SET status = ?, attempts = ?, detail = ? WHERE id = ?",
                                ("sent" if ok else "failed", MAX_ATTEMPTS, err, r["id"]))
    return out


def notifications(db, limit: int = 200):
    import pandas as pd
    return pd.read_sql_query("SELECT * FROM agent_notifications ORDER BY id DESC LIMIT ?", db.conn, params=(limit,))


def events(db, limit: int = 200):
    import pandas as pd
    return pd.read_sql_query("SELECT * FROM agent_events ORDER BY id DESC LIMIT ?", db.conn, params=(limit,))


# ------------------------------------------------------------------ status (evidence only)
def read_heartbeat(db) -> dict | None:
    try:
        hb = json.loads(db.get_setting(HEARTBEAT_KEY, "") or "null")
    except ValueError:
        return None
    return hb if isinstance(hb, dict) and hb.get("at") else None


def next_check(db, now_utc: datetime) -> datetime | None:
    """When the next real check is expected (Nepal time), or None while paused."""
    from nepse import monitor
    if db.get_setting(PAUSE_KEY, "0") == "1":
        return None
    closed = set(closed_dates(db.get_setting(CLOSED_KEY)))
    interval = timedelta(minutes=monitor.live_interval(db.get_setting))
    last = db.last_monitor_run(trigger="scheduled")
    tick = lambda t: t + timedelta(seconds=(-t.timestamp()) % (TASK_REPEAT_MIN * 60))  # noqa: E731 - task ticks
    cand = now_utc
    if last and last["status"] not in ("skipped", "interrupted"):
        cand = max(cand, _ts(last["started_at"]) + interval - timedelta(seconds=45))
    cand = tick(cand.replace(microsecond=0))
    for _ in range(30):
        n = npt(cand)
        if in_window(cand) and n.date().isoformat() not in closed:
            return cand
        d = n.date() if (n.hour, n.minute) < WINDOW[0] else n.date() + timedelta(days=1)
        while d.weekday() not in TRADING_WEEKDAYS or d.isoformat() in closed:
            d += timedelta(days=1)
        cand = datetime.combine(d, time(*WINDOW[0]), NPT).astimezone(timezone.utc)
    return None


def status(db, now_utc: datetime | None = None, info=process_info) -> dict:
    """Everything the Automation Status card shows - each item from its own evidence."""
    from nepse import market, monitor, paper, tms
    now_utc = now_utc or datetime.now(timezone.utc)
    hb = read_heartbeat(db)
    hb_age = now_utc - _ts(hb["at"]) if hb else None
    running = lock_owner_running(db, JOB_NAME, info)
    if db.get_setting(PAUSE_KEY, "0") == "1":
        state = "paused"
    elif running:
        state = "checking"
    elif hb and -timedelta(minutes=2) <= hb_age <= EVIDENCE_MAX_AGE:   # a future-dated heartbeat is not evidence
        state = "active"
    else:
        state = "stale" if hb else "never"
    last_try = db.last_monitor_run(trigger="scheduled")
    last_ok = db.last_monitor_run(status="ok", trigger="scheduled")    # a COMPLETED check (maybe on saved prices)
    dl = db.conn.execute("SELECT MAX(started_at) FROM monitor_runs WHERE refreshed = 1").fetchone()[0]
    saved_at = (db.last_fetch_info() or {}).get("fetched_at")             # a download that saved new prices
    downloads = [t for t in (_ts(dl), _ts(saved_at)) if t]
    info_ = db.last_fetch_info() or {}
    session = market.trading_session(now_utc)
    today = npt(now_utc).date().isoformat()
    confirmed = str(info_.get("market_as_of") or "")[:10] == today and not str(info_.get("source") or "").startswith("Simulated")
    acct = paper.account(db, create=False)
    q = lambda sql, *p: db.conn.execute(sql, p).fetchone()[0]  # noqa: E731
    return {
        "state": state, "heartbeat": hb, "process_running": running,
        "last_attempt": last_try, "last_success": last_ok, "next_check": next_check(db, now_utc),
        "last_download": max(downloads) if downloads else None,
        "interval": monitor.live_interval(db.get_setting), "paused": db.get_setting(PAUSE_KEY, "0") == "1",
        "schedule_open": session["open"], "schedule_reason": session["reason"], "exchange_confirmed_today": confirmed,
        "closed_today": today in closed_dates(db.get_setting(CLOSED_KEY)),
        "active_instructions": q("SELECT COUNT(*) FROM trade_instructions WHERE status = 'active'"),
        "triggers_today": q("SELECT COUNT(*) FROM instruction_triggers WHERE substr(detected_at, 1, 10) = ?", today),
        "paper_filled": q("SELECT COUNT(*) FROM paper_orders WHERE status = 'filled'"),
        "paper_rejected": q("SELECT COUNT(*) FROM paper_orders WHERE status <> 'filled'"),
        "errors_24h": q("SELECT COUNT(*) FROM monitor_runs WHERE status IN ('failed','interrupted') AND started_at >= ?",
                        iso(now_utc - RECENT)),
        "paper_halted": bool(acct and acct["halted"]), "tms_halted": tms.halted(db),
        "notify_on": db.get_setting(monitor.NOTIFY_KEY, "1") == "1", "details_on": db.get_setting(DETAILS_KEY, "1") == "1",
        "closed_dates": closed_dates(db.get_setting(CLOSED_KEY)),
    }


# ------------------------------------------------------------------ Windows Task Scheduler (commands only)
def _ps(s: str) -> str:
    return str(s).replace("'", "''")


def task_commands(python_exe: str, project_dir, db_path, name: str = TASK_NAME) -> dict:
    """PowerShell commands for the user to review and run. This app NEVER runs them. Absolute paths: this project's
    script and working directory, pythonw.exe, and the database. Refuses Downloads / demo databases."""
    from nepse import alerts
    project = Path(project_dir).resolve()
    db = Path(db_path).resolve()
    ref = path_refusal(db)
    if ref in ("downloads", "demo"):
        raise ValueError(REFUSALS[ref].format(path=db))
    pyw = Path(alerts.pythonw_for(str(Path(python_exe).resolve())))
    script = project / "scripts" / "run_conditional_orders.py"
    args = f'"{script}" --live --db "{db}"'
    n = _ps(name)
    return {
        "install": (f"$a = New-ScheduledTaskAction -Execute '{_ps(pyw)}' -Argument '{_ps(args)}' -WorkingDirectory '{_ps(project)}'; "
                    f"$t = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes {TASK_REPEAT_MIN}); "
                    "$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) "
                    "-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries; "
                    f"Register-ScheduledTask -TaskName '{n}' -Action $a -Trigger $t -Settings $s "
                    "-Description 'NEPSE conditional instructions: checks every 5 minutes; works only in NEPSE hours (Nepal time). Paper trades only; never TMS.'"),
        "status": (f"Get-ScheduledTask -TaskName '{n}' | Format-List TaskName,State; "
                   f"Get-ScheduledTaskInfo -TaskName '{n}' | Format-List LastRunTime,LastTaskResult,NextRunTime,NumberOfMissedRuns; "
                   f"(Get-ScheduledTask -TaskName '{n}').Actions | Format-List Execute,Arguments,WorkingDirectory"),
        "run": f"Start-ScheduledTask -TaskName '{n}'",
        "disable": f"Disable-ScheduledTask -TaskName '{n}'",
        "enable": f"Enable-ScheduledTask -TaskName '{n}'",
        "remove": f"Unregister-ScheduledTask -TaskName '{n}' -Confirm:$false",
        "python": str(pyw), "script": str(script), "db": str(db), "project": str(project),
    }


def task_info(expected: dict | None = None, name: str = TASK_NAME, run=None) -> dict:
    """What Windows Task Scheduler says (read-only query). installed / enabled / points_here are separate facts."""
    import platform
    import subprocess
    run = run or subprocess.run
    if platform.system() != "Windows" and run is subprocess.run:
        return {"installed": None, "detail": "Task Scheduler is only available on Windows."}
    try:
        p = run(["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"], capture_output=True, text=True, timeout=8)
    except Exception as e:  # noqa: BLE001
        return {"installed": None, "detail": scrub(e)[:200]}
    if p.returncode != 0:
        return {"installed": False, "detail": ""}
    f = {}
    for line in p.stdout.splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip() not in f:
            f[k.strip()] = v.strip()
    to_run = f.get("Task To Run", "")
    disabled = "disabled" in (f.get("Scheduled Task State", "") + f.get("Status", "")).lower()
    points = None
    if expected:
        norm = lambda s: os.path.normcase(str(s)).replace('"', "")  # noqa: E731
        points = all(norm(expected[k]) in norm(to_run) for k in ("script", "db")) and "--live" in to_run
    return {"installed": True, "enabled": not disabled, "points_here": points, "task_to_run": to_run,
            "last_run": f.get("Last Run Time"), "last_result": f.get("Last Result"), "next_run": f.get("Next Run Time"),
            "detail": ""}


# ------------------------------------------------------------------ isolated demonstration
def build_demo(path, today: date | None = None, log=print) -> dict:
    """ISOLATED demo (refuses the real database): replays a simulated trading day through run_live with fake
    downloads and a fake notifier - outside hours, interval, retries, failure streak, trigger, authorized paper
    fill, TMS preview opportunity, expiry, crash recovery, restart without duplicates, pause."""
    from nepse import monitor, paper
    from nepse import trading_agent as ta
    from nepse.db import DEFAULT_DB_PATH, PortfolioDB
    path = Path(path).resolve()
    if path in {Path(DEFAULT_DB_PATH).resolve(), Path(os.environ.get("NEPSE_DB_PATH", DEFAULT_DB_PATH)).resolve()}:
        raise ValueError("The demo never uses your portfolio database. Choose another file.")
    for p in (path, path.with_name(path.name + "-journal")):
        if p.exists():
            p.unlink()
    db = PortfolioDB(path)
    mark_demo(db)
    db.set_setting("auto_refresh", "0")
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0, "demo")
    today = today or ta.today_npt()
    day = monitor.next_trading_days(today, 1)[0]
    shown = []

    def send(title, body):
        ok = not (len(shown) == 1)          # the 2nd attempt fails: shows retry and the 'failed' state
        shown.append((title, body, ok))
        log(f"    notification {'accepted' if ok else 'FAILED'}: {title} - {body}")
        return ok
    specs = [("A", dict(symbol="NABIL", side="BUY", quantity=10, operator="<=", target_price=400), True),
             ("B", dict(symbol="UPPER", side="BUY", quantity=50, operator="<=", target_price=180), False),
             ("C", dict(symbol="HDL", side="BUY", quantity=5, operator="<=", target_price=500), False)]
    ids = {}
    for k, f, auth in specs:
        exp = today if k == "C" else today + timedelta(days=30)
        iid = ta.create_draft(db, {**f, "start_date": today.isoformat(), "expiry_date": exp.isoformat()}, "agent demo")
        c = ta.build_context(db, today)
        ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
        if auth:
            paper.authorize(db, iid)
        ids[k] = iid
        log(f"{k} {iid}{' (paper authorized)' if auth else ''}: {ta.summary(ta.fields_of(db.instruction(iid)))}")
    paper.account(db)
    paper.set_enabled(db, True)
    prices = {"NABIL": 430.0, "UPPER": 190.0, "HDL": 950.0}
    fail, cur = {"on": False}, {}

    def fetch():
        if fail["on"]:
            raise ConnectionError("simulated internet failure (demo)")
        return _DemoFetch(prices, day, cur["now"] - timedelta(minutes=1))

    out = []

    def step(label, hh, mm, action=None):
        now = cur["now"] = monitor.at_npt(day, hh, mm)
        log(f"[{npt(now):%Y-%m-%d %H:%M} NPT] {label}")
        if action:
            action()
        if not in_window(now):
            heartbeat(db, now, "outside_hours")
            res = {"status": "outside_hours"}
        elif db.get_setting(PAUSE_KEY, "0") == "1":
            heartbeat(db, now, "paused")
            res = {"status": "paused"}
        else:
            res = run_live(db, now, refresh=True, fetch=fetch, sleep=lambda s: log(f"    (retry after {s} s)"),
                           send=send, trigger="demo", allow_simulated=True)
        log(f"    -> {res['status']}" + (f": {res.get('message', '')[:160]}" if res.get("message") else ""))
        out.append({"label": label, "now": now, "result": res})
        return res

    step("before the session opens", 10, 30)
    step("first check: prices away from the targets", 11, 5)
    step("2 minutes later: the interval is not reached", 11, 7)
    fail["on"] = True
    for mm in (10, 15, 20):
        step("internet down: 3 download attempts", 11, mm)
    fail["on"] = False
    prices.update({"NABIL": 398.0, "UPPER": 178.0})

    def crash():
        db.conn.execute("INSERT OR REPLACE INTO job_locks (name, holder, acquired_at) VALUES (?, ?, ?)",
                        (monitor.JOB_NAME, "scheduled:999999:0", "2026-01-01T00:00:00+00:00"))
        db.conn.execute("INSERT INTO monitor_runs (started_at, trigger, status, message) VALUES (?, 'demo', 'running', '')",
                        (iso(monitor.at_npt(day, 11, 22)),))
        db.conn.commit()
    step("a killed process left its lock and a 'running' check; prices fall", 11, 25, crash)
    step("restart: same prices - no duplicate trigger, trade or notification", 11, 30)
    step("paused by you", 11, 35, lambda: set_paused(db, True))
    set_paused(db, False)
    step("resumed: checks continue, nothing is repeated", 11, 45)
    s = status(db, monitor.at_npt(day, 11, 46))
    log(f"\nTriggers: {len(db.triggers())}, paper orders: {len(paper.orders(db))}, notifications: "
        f"{dict(notifications(db)['status'].value_counts())}, real transactions: {len(db.transactions())} (unchanged).")
    log(f"Agent state: {s['state']}; interrupted runs recovered: "
        f"{int((db.monitor_runs()['status'] == 'interrupted').sum())}; lock recoveries: "
        f"{int((events(db)['event'] == 'lock_recovered').sum())}.")
    db.conn.close()
    return {"steps": out, "notifications": shown, "ids": ids}


class _DemoFetch:
    """The shape monitor._refresh reads from a download (prices DataFrame, source, market date, time)."""

    def __init__(self, prices: dict, day: date, fetched: datetime):
        import pandas as pd
        self.prices = pd.DataFrame({"symbol": list(prices), "ltp": list(prices.values())})
        self.source = "Simulated (demo)"
        self.market_as_of = day.isoformat()
        self.fetched_at = fetched.astimezone(timezone.utc).replace(microsecond=0).isoformat()
