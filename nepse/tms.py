"""Conditional instructions - Phase 4: SAFE, MANUAL order preparation for the broker's TMS.

The app prepares an order PREVIEW from a Phase 2 trigger. The investor reviews it, then enters and submits
the order THEMSELVES in TMS. This module never logs in, never types, clicks or reads anything on a TMS page,
never submits an order, and never stores passwords, OTPs, CAPTCHA answers, cookies or tokens.

Why manual (research on 30 Nov 2026, see RESEARCH): no officially authorized retail trading API for NEPSE TMS
was found, and in Aug 2026 SEBON directed NEPSE to identify and block orders placed through AI / automated
tools in TMS. Browser automation of order entry is therefore not assumed to be permitted.

What is checked (deterministic Python, no Claude) when a preview is PREPARED and again immediately before the
investor CONFIRMS the review (`evaluate`):
  emergency stop · not a simulated / demo price (outside the demo database) · the instruction is still the
  triggered confirmed version · no conflict flag · no open opposite-side preview on the same stock · a FRESH
  price (monitor.freshness: the source's market date is the latest NEPSE session...) from the same session as
  the trigger · the condition still met at that price · a whole quantity >= 1 · for sells, not more than your
  RECORDED holding (your trades in this app - not your broker's figure; you must check TMS).
Charges: fees.trade_fees() (unverified built-in rates, labelled). CGT is not estimated for a preview.

Statuses (manual lifecycle, every change audited in tms_events, append-only):
  prepared -> reviewed -> entered ("marked by you as entered in TMS - NOT verified")
  prepared / reviewed -> cancelled | expired (once a newer NEPSE session than its price's has opened)
Nothing here creates a portfolio transaction, and nothing is ever labelled submitted or executed: there is
no broker evidence. A manually typed TMS order number is a note, never evidence.

Future broker API: previews carry a `gateway` ('manual' now). An officially authorized API would add a gateway
object (submit / fetch status with broker evidence) next to ManualGateway and a status for broker-confirmed
orders - preparation, validation and audit stay as they are.

Demo: build_demo() writes an ISOLATED database flagged `tms_demo`; its previews are marked demo, cannot be
marked entered (also a database CHECK) and have no copy text. Outside that database simulated prices are refused.
"""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit

import pandas as pd

from nepse import fees, monitor, portfolio
from nepse import trading_agent as ta

DEFAULT_URL = "https://tms29.nepsetms.com.np/tms/client/dashboard"
APPROVED_DOMAINS = ("nepsetms.com.np",)        # HTTPS hosts equal to / under these only
URL_KEY, HALT_KEY, SESSION_KEY, DEMO_KEY = "tms_url", "tms_halted", "tms_session", "tms_demo"
MIN_LOT = 10                                   # verify with your broker; below it is a warning, not a block
TIMEOUT_S = 10
MAX_REDIRECTS = 5
OPEN_STATUSES = ("prepared", "reviewed")
ORDER_REF_RE = re.compile(r"^[A-Za-z0-9-]{1,30}$")

RESEARCH = [   # checked 30 Nov 2026 (web search); shown in the app and the docs
    {"date": "Aug 2026", "source": "Arthasarokar / ABC News Nepal",
     "url": "https://english.arthasarokar.com/2026/08/securities-board-of-nepal-sebon-directs-nepse-to-improve-system-stop-ai-transactions-2.html",
     "finding": "SEBON directed NEPSE to identify and block orders placed through AI / automated tools in TMS."},
    {"date": "Oct 2026", "source": "Clickmandu",
     "url": "https://english.clickmandu.com/2026/10/11984/",
     "finding": "API integration is planned for a phased intraday-trading rollout; no retail API exists yet."},
    {"date": "Jun 2022", "source": "ShareSansar",
     "url": "https://www.sharesansar.com/newsdetail/nepse-approves-securities-trading-operations-securities-brokers-can-have-their-own-tms-2022-06-17",
     "finding": "Brokers may run their own TMS; no retail trading API resulted."},
]
REGULATORY_NOTE = ("No officially authorized retail trading API for NEPSE TMS was found (checked 30 Nov 2026), and SEBON has "
                   "directed NEPSE to block orders placed by AI or automated tools. This app therefore never logs in to, "
                   "fills in or submits anything on TMS: you enter and submit every order yourself.")

STATUS_NAMES = {"prepared": "Prepared - review needed", "reviewed": "Reviewed - enter it yourself in TMS",
                "entered": "Marked by you as entered in TMS (not verified)", "cancelled": "Cancelled",
                "expired": "Expired"}
TRANSITIONS = {("prepared", "reviewed"): "reviewed", ("prepared", "cancelled"): "cancelled",
               ("reviewed", "cancelled"): "cancelled", ("reviewed", "entered"): "marked_entered",
               ("prepared", "expired"): "expired", ("reviewed", "expired"): "expired"}
EVENT_NAMES = {"prepared": "Preview prepared", "prepare_refused": "Preparation refused", "reviewed": "Review confirmed",
               "revalidation_failed": "Re-check failed", "marked_entered": "Marked by you as entered (not verified)",
               "cancelled": "Cancelled", "expired": "Expired", "halted": "Emergency stop on",
               "stop_released": "Emergency stop released", "url_changed": "TMS address changed",
               "opened": "TMS opened in your browser", "session_reported": "Login status reported by you",
               "reachability": "Website checked"}
REACH_NAMES = {"reachable": "Website reachable", "http_error": "Website answered with an error",
               "timeout": "No answer (timed out)", "unreachable": "Cannot reach the website",
               "tls_error": "Security certificate problem", "blocked": "Redirected to an address that is not approved",
               "not_checked": "Not checked yet"}
RECOVERY = {
    "reachable": "The website answered. This does NOT mean you are logged in - log in yourself in your browser.",
    "http_error": "The website answered with error {code}. TMS may be under maintenance or busy. Try again later or contact your broker.",
    "timeout": "The website did not answer in time. Check your internet connection and try again; TMS is often slow at the market open.",
    "unreachable": "The website could not be reached. Check your internet connection, the TMS address, and whether TMS is down.",
    "tls_error": "The website's security certificate could not be verified. Do not log in; check the address and contact your broker.",
    "blocked": "The website redirected to an address outside the approved broker domains, so the app stopped. Check the TMS address.",
    "not_checked": "Press Check website. Then log in to TMS yourself in your browser.",
}
SESSION_NAMES = {"unknown": "Not reported", "logged_in": "Logged in (reported by you)",
                 "logged_out": "Logged out (reported by you)", "expired": "Session expired (reported by you)"}
SESSION_HELP = {
    "unknown": "The app cannot see your TMS login. Tell it what you see in your browser.",
    "logged_in": "Reported by you. The app cannot check it; TMS sessions expire after inactivity.",
    "logged_out": "Log in to TMS yourself in your browser (username, password and any CAPTCHA/OTP are entered only there).",
    "expired": "Your TMS session expired. Log in again in your browser; nothing in this app needs to change.",
}
URL_ERRORS = {"not_https": "The TMS address must start with https://.",
              "credentials": "The address must not contain a username or password.",
              "domain": "Only approved broker addresses are allowed ({domains}).",
              "port": "The address must use the standard HTTPS port."}

# Validation results: level 'error' blocks, 'warning' must be read, 'ok' passed, 'info' always shown.
CHECKS = {
    "halted": ("error", "Emergency stop is on: order previews cannot be prepared or confirmed."),
    "simulated_price": ("error", "This trigger or price is simulated (demo), so it can never become a real order preview."),
    "version_changed": ("error", "The instruction is no longer the triggered, confirmed version."),
    "conflict_flag": ("error", "A buy and a sell on {symbol} were met together. Resolve the conflict first."),
    "opposite_open": ("error", "Preview #{other} is an open opposite order on {symbol}."),
    "stale_price": ("error", "No fresh price for {symbol}, so the order cannot be prepared or confirmed."),
    "trigger_old": ("error", "The trigger is from market date {date}, not the current session ({md}). Old triggers are never prepared."),
    "condition_not_met": ("error", "At the latest fresh price Rs. {ltp} the condition is no longer met."),
    "bad_quantity": ("error", "The quantity must be a whole number from 1 to {max}."),
    "no_holding": ("error", "Your recorded trades show no {symbol} units to sell."),
    "fractional_holding": ("error", "Your recorded holding of {held} {symbol} units is not a whole number. TMS orders need whole units."),
    "more_than_held": ("error", "The sell is {qty} units but your recorded holding is {held}."),
    "quantity_changed": ("error", "The quantity is now {qty}, not {old} as prepared. Cancel and prepare again."),
    "min_lot": ("warning", "{qty} units is below the usual minimum lot of {lot}. Check with your broker."),
    "same_side_open": ("warning", "Preview #{other} is another open order on {symbol}."),
    "ok_version": ("ok", "Confirmed instruction version {version}."),
    "ok_conflict": ("ok", "No conflicting instruction or open preview."),
    "ok_price": ("ok", "Fresh price Rs. {ltp} ({source}, market date {md})."),
    "ok_condition": ("ok", "The condition is still met at that price."),
    "ok_quantity": ("ok", "Quantity {qty} units."),
    "broker_check": ("info", "Recorded holding {held} units comes from your trades in this app, not from your broker. Check your available shares (sells) or buying power and collateral (buys) in TMS."),
}
CHECKLIST = {
    "broker_balance": "I will check my available shares or buying power and collateral in TMS. The app's holdings are from my recorded trades, not my broker.",
    "manual_entry": "I will enter the symbol, buy or sell, quantity and price myself in TMS and check them before submitting.",
    "estimates": "I understand the charges are estimates with unverified rates, and tax is not included.",
    "no_submission": "I understand this app does not submit, track or verify orders.",
}
ERRORS = {
    "not_found": "Preview or trigger {id} was not found.",
    "duplicate": "Trigger {id} already has an order preview. A trigger is prepared once only.",
    "refused": "The order preview was not prepared. See the reasons.",
    "transition": "Preview #{id} is {status}; this step is not possible.",
    "unacknowledged": "Tick every review item before confirming.",
    "revalidation": "The re-check before confirming failed. Nothing was confirmed.",
    "expired": "Preview #{id} was for market date {date} and has expired.",
    "demo": "This is a demonstration preview. It can never be marked as entered.",
    "order_ref": "The TMS order number may only contain letters, digits and dashes (up to 30).",
    "url": "That TMS address is not allowed.",
    "changed": "Preview #{id} was changed elsewhere. Reload and try again.",
}
NOT_EVIDENCE = "Marked by the user. Not verified by the broker; not evidence of submission or execution."


class TmsError(ValueError):
    def __init__(self, code: str, issues: list | None = None, **params):
        self.code, self.params, self.issues = code, params, issues or []
        super().__init__(ERRORS[code].format(**params))

    def text(self, ui=None) -> str:
        return ta.render(ERRORS[self.code], self.params, ui)


# ------------------------------------------------------------------ gateways (future broker API plugs in here)
class ManualGateway:
    """The only gateway today: the investor enters and submits the order in TMS by hand."""
    name = "manual"
    can_submit = False
    can_verify = False

    def submit(self, preview: dict):
        raise NotImplementedError("Orders are entered by the investor in TMS. This app never submits orders.")


GATEWAYS = {"manual": ManualGateway()}


# ------------------------------------------------------------------ helpers
@contextmanager
def _tx(conn):
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _event(conn, prep_id, event: str, details: dict, now: str, frm=None, to=None, actor: str = "user") -> None:
    conn.execute("INSERT INTO tms_events (preparation_id, at, event, from_status, to_status, actor, details)"
                 " VALUES (?,?,?,?,?,?,?)", (prep_id, now, event, frm, to, actor, json.dumps(details, default=str)))


def _log(db, event: str, details: dict, prep_id=None, actor: str = "user") -> None:
    with _tx(db.conn):
        _event(db.conn, prep_id, event, details, ta.npt_iso(), actor=actor)


def render_check(c: dict, ui=None) -> str:
    params = dict(c.get("params") or {})
    fresh = params.pop("freshness", None)
    text = ta.render(CHECKS[c["code"]][1], params, ui)
    if fresh:
        text += " " + ta.render(monitor.REASONS[fresh], {"symbol": params.get("symbol", "—"),
                                                          **params.get("freshness_params", {})}, ui)
    return text


def _money(x: float) -> str:
    from nepse import formatting
    return formatting.npr(x, 2).replace("Rs. ", "")


# ------------------------------------------------------------------ approved address, opening, reachability
def check_url(url: str) -> tuple[str | None, str | None]:
    """(clean https URL without query/fragment, None) or (None, URL_ERRORS code)."""
    try:
        u = urlsplit((url or "").strip())
        port = u.port
    except ValueError:
        return None, "domain"
    if u.scheme != "https":
        return None, "not_https"
    if u.username or u.password or "@" in u.netloc:
        return None, "credentials"
    host = (u.hostname or "").lower().rstrip(".")
    if not host or not any(host == d or host.endswith("." + d) for d in APPROVED_DOMAINS):
        return None, "domain"
    if port not in (None, 443):
        return None, "port"
    return urlunsplit(("https", host, u.path or "/", "", "")), None


def get_url(db) -> str:
    clean, _ = check_url(db.get_setting(URL_KEY, DEFAULT_URL) or DEFAULT_URL)
    return clean or DEFAULT_URL


def set_url(db, url: str) -> str:
    clean, err = check_url(url)
    if err:
        raise TmsError("url")
    db.set_setting(URL_KEY, clean)
    _log(db, "url_changed", {"host": urlsplit(clean).hostname, "path": urlsplit(clean).path})
    return clean


def open_tms(db, opener=None) -> bool:
    """Open the approved TMS address in the user's DEFAULT browser (nothing is automated there)."""
    import webbrowser
    url = get_url(db)
    if check_url(url)[1]:
        raise TmsError("url")
    ok = bool((opener or webbrowser.open)(url))
    _log(db, "opened", {"host": urlsplit(url).hostname, "ok": ok})
    return ok


def check_reachability(db, get=None, now_utc: datetime | None = None) -> dict:
    """Is the TMS WEBSITE reachable? One anonymous request (no cookies, no credentials); redirects are followed
    only inside the approved domains. This says nothing about whether the user is logged in."""
    import requests
    get = get or requests.get
    url, code, state, msg = get_url(db), None, "unreachable", ""
    host = urlsplit(url).hostname
    try:
        for _ in range(MAX_REDIRECTS + 1):
            r = get(url, timeout=TIMEOUT_S, allow_redirects=False,
                    headers={"User-Agent": "NEPSE-Portfolio-Insights reachability check"})
            code = int(r.status_code)
            if code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                nxt, err = check_url(urljoin(url, r.headers["Location"]))
                if err:
                    state, msg = "blocked", "redirect outside the approved domains"
                    break
                url = nxt
                continue
            state = "reachable" if code < 400 else "http_error"
            break
        else:
            state, msg = "http_error", "too many redirects"
    except requests.exceptions.SSLError as e:
        state, msg = "tls_error", type(e).__name__
    except requests.exceptions.Timeout as e:
        state, msg = "timeout", type(e).__name__
    except requests.exceptions.RequestException as e:
        state, msg = "unreachable", type(e).__name__
    at = ta.npt_iso(now_utc)
    with _tx(db.conn):
        db.conn.execute("INSERT INTO tms_connection_checks (at, host, state, http_status, message) VALUES (?,?,?,?,?)",
                        (at, host, state, code, msg[:200]))
    return {"state": state, "http_status": code, "at": at, "host": host, "message": msg}


def last_reachability(db) -> dict:
    r = db.conn.execute("SELECT * FROM tms_connection_checks ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else {"state": "not_checked", "http_status": None, "at": None}


def connection_checks(db, limit: int = 50) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM tms_connection_checks ORDER BY id DESC LIMIT ?", db.conn, params=(limit,))


def set_session(db, state: str) -> None:
    """The user's OWN report of their TMS login (the app cannot see it)."""
    if state not in SESSION_NAMES:
        raise ValueError(state)
    db.set_setting(SESSION_KEY, f"{state}|{ta.npt_iso()}")
    _log(db, "session_reported", {"state": state})


def session(db, today: date | None = None) -> dict:
    """{'state', 'at'}; a report from an earlier Nepal day counts as 'unknown' (sessions do not last overnight)."""
    raw = db.get_setting(SESSION_KEY, "") or ""
    state, _, at = raw.partition("|")
    if state not in SESSION_NAMES or not at or at[:10] != (today or ta.today_npt()).isoformat():
        return {"state": "unknown", "at": None}
    return {"state": state, "at": at}


def halted(db) -> bool:
    return db.get_setting(HALT_KEY, "0") == "1"


def set_halt(db, on: bool, reason: str = "") -> None:
    db.set_setting(HALT_KEY, "1" if on else "0")
    _log(db, "halted" if on else "stop_released", {"reason": reason[:300]} if reason else {})


def is_demo(db) -> bool:
    return db.get_setting(DEMO_KEY, "0") == "1"


# ------------------------------------------------------------------ validation (prepare AND confirm)
def _trigger(db, tid) -> dict | None:
    r = db.conn.execute("SELECT * FROM instruction_triggers WHERE id = ?", (int(tid),)).fetchone()
    return dict(r) if r else None


def evaluate(db, t: dict, now_utc: datetime, exclude_prep: int | None = None) -> dict:
    """Every check for one trigger at `now_utc`. Returns {'checks', 'ok', 'figures'}; reads only."""
    checks = []
    add = lambda code, **p: checks.append({"level": CHECKS[code][0], "code": code, "params": p})  # noqa: E731
    sym, side, demo = t["symbol"], t["side"], is_demo(db)
    if halted(db):
        add("halted")
    if t["simulated"] and not demo:
        add("simulated_price")
    ins = db.instruction(t["instruction_id"])
    v = int(t["instruction_version"])
    if not ins or ins["status"] != "triggered" or int(ins["version"]) != v or int(ins["confirmed_version"] or -1) != v:
        add("version_changed")
    else:
        add("ok_version", version=v)
    if t["conflict"]:
        add("conflict_flag", symbol=sym)
    others = db.conn.execute("SELECT id, side FROM tms_preparations WHERE symbol = ? AND status IN ('prepared','reviewed')"
                             " AND id <> ?", (sym, exclude_prep or -1)).fetchall()
    for o in others:
        add("opposite_open" if o["side"] != side else "same_side_open", other=o["id"], symbol=sym)
    if not t["conflict"] and not others:
        add("ok_conflict")
    snap = monitor.snapshots(db).get(sym)
    why, wp = monitor.freshness(snap, now_utc)
    ltp = md = None
    if why:
        add("stale_price", symbol=sym, freshness=why, freshness_params=wp)
    else:
        ltp, md = round(float(snap["ltp"]), 2), str(snap["market_as_of"])[:10]
        if str(snap.get("source") or "").startswith("Simulated") and not demo and not t["simulated"]:
            add("simulated_price")
        add("ok_price", ltp=_money(ltp), md=md, source=snap.get("source"))
        if str(t["market_date"])[:10] != md:
            add("trigger_old", date=t["market_date"], md=md)
        if monitor.condition_met(ltp, t["operator"], float(t["target_price"])):
            add("ok_condition")
        else:
            add("condition_not_met", ltp=_money(ltp))
    tx = db.transactions()
    res = portfolio.compute_positions(tx) if not tx.empty else None
    h = res.holdings.set_index("symbol")["units"].to_dict() if res is not None and not res.holdings.empty else {}
    held = float(h.get(sym, 0.0))
    qty = held if t["qty_mode"] == "all" else t["quantity"]
    qty_ok = qty is not None and float(qty).is_integer() and 1 <= float(qty) <= ta.MAX_UNITS
    if side == "SELL" and held <= 0:
        add("no_holding", symbol=sym)
    elif side == "SELL" and t["qty_mode"] == "all" and not float(held).is_integer():
        add("fractional_holding", held=ta._fmt_units(held), symbol=sym)
    elif not qty_ok:
        add("bad_quantity", max=f"{ta.MAX_UNITS:,}")
    elif side == "SELL" and float(qty) > held:
        add("more_than_held", qty=ta._fmt_units(qty), held=ta._fmt_units(held))
    else:
        add("ok_quantity", qty=ta._fmt_units(qty))
        if float(qty) < MIN_LOT:
            add("min_lot", qty=ta._fmt_units(qty), lot=MIN_LOT)
    add("broker_check", held=ta._fmt_units(held))
    figures = {}
    if qty_ok:
        q, limit = int(qty), round(float(t["target_price"]), 2)
        amount = round(q * limit, 2)
        fb = fees.trade_fees(amount)
        figures = {"quantity": q, "limit_price": limit, "amount": amount, "commission": fb.commission,
                   "sebon_fee": fb.sebon_fee, "dp_charge": fb.dp_charge, "fees": fb.total, "recorded_holding": held,
                   "ltp": ltp, "market_date": md, "price_source": (snap or {}).get("source"),
                   "downloaded_at": (snap or {}).get("fetched_at")}
    return {"checks": checks, "ok": not any(c["level"] == "error" for c in checks), "figures": figures}


def _errors(ev: dict) -> list[dict]:
    return [c for c in ev["checks"] if c["level"] == "error"]


# ------------------------------------------------------------------ store (every change audited)
def preparation(db, prep_id) -> dict | None:
    r = db.conn.execute("SELECT * FROM tms_preparations WHERE id = ?", (int(prep_id),)).fetchone()
    return dict(r) if r else None


def preparations(db, statuses: list[str] | None = None) -> pd.DataFrame:
    sql, params = "SELECT * FROM tms_preparations", []
    if statuses:
        sql, params = sql + f" WHERE status IN ({', '.join('?' * len(statuses))})", list(statuses)
    return pd.read_sql_query(sql + " ORDER BY id DESC", db.conn, params=params)


def events(db, limit: int = 500) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM tms_events ORDER BY id DESC LIMIT ?", db.conn, params=(limit,))


def triggers_ready(db, now_utc: datetime | None = None) -> pd.DataFrame:
    """Triggers from the current NEPSE session that have no preview yet (simulated ones only in the demo)."""
    now_utc = now_utc or datetime.now(timezone.utc)
    md = monitor.expected_session_date(now_utc).isoformat()
    sim = "" if is_demo(db) else " AND t.simulated = 0"
    return pd.read_sql_query(
        "SELECT t.* FROM instruction_triggers t LEFT JOIN tms_preparations p ON p.trigger_id = t.id"
        f" WHERE p.id IS NULL AND substr(t.market_date, 1, 10) = ?{sim} ORDER BY t.id DESC", db.conn, params=(md,))


PREP_COLS = ["trigger_id", "instruction_id", "instruction_version", "gateway", "demo", "status", "symbol", "side",
             "qty_mode", "quantity", "limit_price", "ltp", "market_date", "price_source", "downloaded_at", "amount",
             "commission", "sebon_fee", "dp_charge", "fees", "recorded_holding", "valid_on", "checks", "created_at",
             "updated_at", "status_at"]


def prepare(db, trigger_id: int, now_utc: datetime | None = None) -> int:
    """Create ONE order preview for a trigger after every check passes. Raises TmsError otherwise (the refusal
    and its reasons are logged). Nothing is sent anywhere."""
    now_utc = now_utc or datetime.now(timezone.utc)
    now = ta.npt_iso(now_utc)
    expire_due(db, now_utc)
    t = _trigger(db, trigger_id)
    if t is None:
        raise TmsError("not_found", id=trigger_id)
    with _tx(db.conn):
        if db.conn.execute("SELECT 1 FROM tms_preparations WHERE trigger_id = ?", (int(trigger_id),)).fetchone():
            raise TmsError("duplicate", id=trigger_id)
        ev = evaluate(db, t, now_utc)
        if ev["ok"]:
            f = ev["figures"]
            row = {**f, "trigger_id": int(trigger_id), "instruction_id": t["instruction_id"],
                   "instruction_version": int(t["instruction_version"]), "gateway": "manual", "demo": int(is_demo(db)),
                   "status": "prepared", "symbol": t["symbol"], "side": t["side"], "qty_mode": t["qty_mode"],
                   "valid_on": f["market_date"], "checks": json.dumps(ev["checks"], default=str),
                   "created_at": now, "updated_at": now, "status_at": now}
            cur = db.conn.execute(f"INSERT INTO tms_preparations ({', '.join(PREP_COLS)}) VALUES "
                                  f"({', '.join('?' * len(PREP_COLS))})", [row[c] for c in PREP_COLS])
            pid = int(cur.lastrowid)
            _event(db.conn, pid, "prepared", {"trigger_id": int(trigger_id), "figures": f, "checks": ev["checks"],
                                              "gateway": "manual", "demo": row["demo"]}, now, None, "prepared")
    if not ev["ok"]:
        _log(db, "prepare_refused", {"trigger_id": int(trigger_id), "checks": _errors(ev)})
        raise TmsError("refused", _errors(ev))
    return pid


def _move(db, p: dict, to: str, now: str, details: dict, changes: dict | None = None, actor: str = "user") -> None:
    event = TRANSITIONS.get((p["status"], to))
    if event is None:
        raise TmsError("transition", id=p["id"], status=p["status"])
    changes = changes or {}
    sets = ", ".join([f"{k} = ?" for k in changes] + ["status = ?", "updated_at = ?", "status_at = ?"])
    with _tx(db.conn):
        n = db.conn.execute(f"UPDATE tms_preparations SET {sets} WHERE id = ? AND status = ?",
                            (*changes.values(), to, now, now, p["id"], p["status"])).rowcount
        if n != 1:
            raise TmsError("changed", id=p["id"])
        _event(db.conn, p["id"], event, details, now, p["status"], to, actor)


def _get(db, prep_id) -> dict:
    p = preparation(db, prep_id)
    if p is None:
        raise TmsError("not_found", id=prep_id)
    return p


def confirm_review(db, prep_id: int, acknowledged, now_utc: datetime | None = None) -> dict:
    """prepared -> reviewed, only with every checklist item ticked AND a full re-check passing right now
    (fresh price, condition, quantity, holdings, conflicts, emergency stop, version)."""
    now_utc = now_utc or datetime.now(timezone.utc)
    now = ta.npt_iso(now_utc)
    expire_due(db, now_utc)
    p = _get(db, prep_id)
    if p["status"] == "expired":
        raise TmsError("expired", id=p["id"], date=p["valid_on"])
    if p["status"] != "prepared":
        raise TmsError("transition", id=p["id"], status=p["status"])
    if set(CHECKLIST) - set(acknowledged or []):
        raise TmsError("unacknowledged")
    ev = evaluate(db, _trigger(db, p["trigger_id"]), now_utc, exclude_prep=p["id"])
    f = ev["figures"]
    if f and f["quantity"] != int(p["quantity"]):
        ev["checks"].append({"level": "error", "code": "quantity_changed",
                             "params": {"qty": f["quantity"], "old": int(p["quantity"])}})
        ev["ok"] = False
    if f and f.get("market_date") and f["market_date"] != p["valid_on"]:
        ev["checks"].append({"level": "error", "code": "trigger_old",
                             "params": {"date": p["valid_on"], "md": f["market_date"]}})
        ev["ok"] = False
    if not ev["ok"]:
        _log(db, "revalidation_failed", {"checks": _errors(ev)}, p["id"])
        raise TmsError("revalidation", _errors(ev))
    _move(db, p, "reviewed", now, {"checks": ev["checks"], "ltp": f["ltp"], "market_date": f["market_date"],
                                   "acknowledged": sorted(CHECKLIST)}, {"ltp": f["ltp"], "checks": json.dumps(ev["checks"])})
    return preparation(db, prep_id)


def mark_entered(db, prep_id: int, order_ref: str = "", now_utc: datetime | None = None) -> None:
    """The USER says they entered the reviewed order in TMS. Recorded as exactly that - never as submitted
    or executed. An optional TMS order number is a note, not evidence."""
    now_utc = now_utc or datetime.now(timezone.utc)
    expire_due(db, now_utc)
    p = _get(db, prep_id)
    if p["demo"]:
        raise TmsError("demo")
    if p["status"] == "expired":
        raise TmsError("expired", id=p["id"], date=p["valid_on"])
    ref = (order_ref or "").strip()
    if ref and not ORDER_REF_RE.match(ref):
        raise TmsError("order_ref")
    _move(db, p, "entered", ta.npt_iso(now_utc), {"order_ref": ref or None, "verified": False, "note": NOT_EVIDENCE},
          {"order_ref": ref or None})


def cancel(db, prep_id: int, reason: str = "") -> None:
    p = _get(db, prep_id)
    _move(db, p, "cancelled", ta.npt_iso(), {"reason": reason[:300]} if reason else {})


def expire_due(db, now_utc: datetime | None = None) -> int:
    """A preview is valid for the NEPSE session whose prices it used: once a newer session has opened (Nepal time),
    its price is no longer fresh and it expires (e.g. prepared in the evening -> valid until 11:00 next session)."""
    cutoff = monitor.expected_session_date(now_utc or datetime.now(timezone.utc)).isoformat()
    n = 0
    for r in db.conn.execute("SELECT * FROM tms_preparations WHERE status IN ('prepared','reviewed') AND valid_on < ?",
                             (cutoff,)).fetchall():
        try:
            _move(db, dict(r), "expired", ta.npt_iso(), {"reason": f"market date {r['valid_on']} passed"}, actor="system")
            n += 1
        except TmsError:
            pass
    return n


ORDER_TEXT = ("NEPSE order to enter yourself in TMS (prepared, NOT submitted by this app)", "Symbol", "Transaction type",
              "Buy", "Sell", "Quantity", "Limit price (your target)", "Latest saved price", "market date",
              "Transaction value", "Estimated charges (unverified rates, tax not included)", "Instruction", "Preview",
              "valid on", "Check available shares or buying power in TMS before you submit.")


def order_text(p: dict, ui=None) -> str | None:
    """Plain text to copy while entering the order BY HAND in TMS. Only for a reviewed, non-demo preview."""
    if p["status"] != "reviewed" or p["demo"]:
        return None
    T = ui.T if ui else (lambda s: s)
    m = (lambda x: ui.npr(x, 2)) if ui else (lambda x: "Rs. " + _money(x))
    side = T("Buy") if p["side"] == "BUY" else T("Sell")
    lines = [T("NEPSE order to enter yourself in TMS (prepared, NOT submitted by this app)"),
             f"{T('Symbol')}: {p['symbol']}", f"{T('Transaction type')}: {side}",
             f"{T('Quantity')}: {int(p['quantity'])}", f"{T('Limit price (your target)')}: {m(p['limit_price'])}",
             f"{T('Latest saved price')}: {m(p['ltp'])} ({p['price_source']}, {T('market date')} {p['market_date']})",
             f"{T('Transaction value')}: {m(p['amount'])}",
             f"{T('Estimated charges (unverified rates, tax not included)')}: {m(p['fees'])}",
             f"{T('Instruction')}: {p['instruction_id']} v{p['instruction_version']} · {T('Preview')} #{p['id']} · "
             f"{T('valid on')} {p['valid_on']}",
             T("Check available shares or buying power in TMS before you submit.")]
    return "\n".join(lines)


# ------------------------------------------------------------------ isolated demonstration
def build_demo(path, today: date | None = None, log=print) -> dict:
    """ISOLATED demo database (refuses the real one), flagged `tms_demo`: simulated prices trigger sample
    instructions, previews are prepared and one is reviewed. Demo previews are not actionable: no copy text,
    and marking one as entered is refused (also by a database CHECK)."""
    from pathlib import Path

    from nepse.db import DEFAULT_DB_PATH, PortfolioDB
    path = Path(path).resolve()
    if path in {Path(DEFAULT_DB_PATH).resolve(), Path(os.environ.get("NEPSE_DB_PATH", DEFAULT_DB_PATH)).resolve()}:
        raise ValueError("The demo never uses your portfolio database. Choose another file.")
    for p in (path, path.with_name(path.name + "-journal")):
        if p.exists():
            p.unlink()
    db = PortfolioDB(path)
    db.set_setting("auto_refresh", "0")
    db.set_setting(DEMO_KEY, "1")
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0, "demo")
    today = today or ta.today_npt()
    day = monitor.next_trading_days(today, 1)[0]
    end = (today + timedelta(days=30)).isoformat()
    specs = [dict(symbol="NABIL", side="SELL", quantity=20, operator=">=", target_price=550),
             dict(symbol="UPPER", side="BUY", quantity=50, operator="<=", target_price=180),
             dict(symbol="HDL", side="BUY", quantity=5, operator="<=", target_price=900)]
    for f in specs:
        iid = ta.create_draft(db, {**f, "start_date": today.isoformat(), "expiry_date": end}, "TMS demo", "manual")
        c = ta.build_context(db, today)
        ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    now = monitor.at_npt(day)
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL", "UPPER", "HDL"], "ltp": [560.0, 175.0, 880.0]}),
                     monitor.SIM_SOURCE, day.isoformat(), (now - timedelta(minutes=2)).isoformat())
    res = monitor.run_check(db, "demo", now_utc=now)
    out = {"path": str(path), "previews": [], "refusals": []}
    for t in res["new_triggers"]:
        try:
            pid = prepare(db, t["id"], now)
            out["previews"].append(pid)
            log(f"Demo preview #{pid}: {t['side']} {t['symbol']} (simulated price, not actionable)")
        except TmsError as e:
            out["refusals"].append(e.code)
            log(f"Refused for trigger {t['id']}: " + "; ".join(render_check(c) for c in e.issues))
    if out["previews"]:
        confirm_review(db, out["previews"][0], CHECKLIST, now + timedelta(minutes=1))
        try:
            mark_entered(db, out["previews"][0], "12345")
        except TmsError as e:
            log(f"Marking a demo preview as entered is refused: {e}")
            out["refusals"].append(e.code)
    log(f"Real transactions unchanged: {len(db.transactions())}. Demo database: {path}")
    db.conn.close()
    return out
