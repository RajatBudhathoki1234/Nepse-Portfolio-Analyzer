"""Conditional instructions - Phase 3: automatic PAPER trading (virtual money) with risk limits.

Nothing here talks to a broker (TMS), places a real order or moves real money. A "fill" is a simulated
execution at the fresh last traded price (LTP) of a saved download - not a broker fill. The virtual
account lives only in the paper_* tables; the real `transactions` table is never read for or written by it.

Who may execute
- Paper trading is OFF by default (account.enabled = 0) and the emergency stop (halted = 1) blocks every
  automatic execution, buys and sells.
- Each confirmed instruction version needs its own explicit authorization (paper_authorizations). A Phase 2
  instruction without one is never executed; editing an instruction creates a new version, which is not
  authorized.
- Only a trigger detected AFTER its authorization and at most MAX_TRIGGER_AGE ago is executed (in practice:
  triggers from the same monitor run). Older triggers are never executed automatically.

Checks at execution (deterministic Python, no Claude), each refusal stored with a REASONS code:
  emergency stop, enabled, trigger age vs authorization, instruction still the triggered confirmed version,
  buy+sell conflict, a FRESH price again (monitor.freshness) at which the condition is still met, virtual
  holdings for sells, risk limits (max order value, daily traded value, daily realized loss for buys,
  allocation per stock for buys) and virtual cash.

Money (reuses the app's own modules - no new fee or tax maths)
- fees.trade_fees(): broker commission + SEBON fee + DP charge on units x simulated price.
- BUY  cash -= amount + fees.
- SELL cash += amount - fees - estimated CGT; CGT from portfolio.compute_positions() (FIFO lots, the
  sale-date rate period or the Settings override, gains/losses netted within the sale - nepse/tax.py).
- Cost basis, realized and unrealized P/L: portfolio.compute_positions()/value_holdings() on the virtual
  ledger (FIFO). The average cost shown is FIFO cost of the remaining lots / units.
- Cash settles immediately (no T+2) - a documented paper-trading simplification.
- "Daily loss" = the realized P/L after fees and est. CGT of today's sells (Nepal date). At or beyond the
  limit, new buys are refused for the rest of the day; sells are still allowed.

Atomicity: each trigger is decided and written inside one BEGIN IMMEDIATE transaction (order + ledger row +
cash + holdings + log event), under the `paper_trading` job lock. paper_orders.trigger_id is UNIQUE, so a
trigger can produce at most one order, ever. A failure rolls everything back and is then recorded as a
'failed' order with the error.
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from nepse import fees, formatting, portfolio, tax
from nepse import trading_agent as ta

JOB_NAME = "paper_trading"
LOCK_STALE_S = 6 * 3600   # time-only fallback; abandoned locks are recovered by agent.recover_lock (PID check)
DEFAULT_CAPITAL = 100_000.0
MIN_CAPITAL, MAX_CAPITAL = 1_000.0, 10_00_00_000.0
DEFAULT_LIMITS = {"max_order_value": 25_000.0, "max_daily_value": 50_000.0, "max_alloc_pct": 30.0,
                  "max_daily_loss": 5_000.0}
LIMIT_NAMES = {"max_order_value": "Maximum order value (Rs.)", "max_daily_value": "Daily trading limit (Rs.)",
               "max_alloc_pct": "Maximum allocation per stock (%)", "max_daily_loss": "Maximum daily loss (Rs.)"}
MAX_TRIGGER_AGE = timedelta(minutes=30)
RESET_WORD = "RESET"
EPS = 1e-9

FILL_NOTE = "Simulated fill at the last traded price (LTP) of a fresh download - not a broker fill."
SETTLEMENT_NOTE = "Paper cash settles immediately. Real NEPSE trades settle T+2, so real cash would be available later."

# Why an order was filled or refused (English templates; the UI translates them, Nepali in i18n_ne.py).
REASONS = {
    "filled": "Filled (simulated).",
    "disabled": "Paper trading is turned off, so this trigger was not executed.",
    "halted": "Emergency stop is on: no simulated trade runs, including sells.",
    "historical": "This trigger was detected before you authorized paper execution, or is too old. Old triggers are never executed automatically.",
    "version_changed": "The instruction is no longer the confirmed version that triggered.",
    "conflict": "A buy and a sell on {symbol} were met together, so neither was executed.",
    "stale_price": "No fresh price for {symbol} at execution time, so nothing was executed.",
    "condition_not_met": "At the fresh price Rs. {ltp} the condition is no longer met.",
    "no_holdings": "The virtual account holds no {symbol} units.",
    "insufficient_holdings": "The virtual account holds {held} {symbol} units, fewer than the {qty} to sell.",
    "insufficient_cash": "Needs Rs. {need} but only Rs. {cash} virtual cash is available.",
    "order_limit": "Order value Rs. {amount} is above the maximum order value Rs. {limit}.",
    "daily_limit": "Today's traded value would be Rs. {total}, above the daily trading limit Rs. {limit}.",
    "allocation": "{symbol} would be {pct}% of the account, above the maximum {limit}% per stock.",
    "daily_loss": "Today's realized loss after fees and est. CGT is Rs. {loss}, at or above the limit Rs. {limit}. New buys are blocked today; sells are still allowed.",
    "duplicate": "This trigger already has a paper order; a trigger is never executed twice.",
    "busy": "Another paper execution was running, so this trigger was not executed.",
    "error": "The execution failed and was rolled back; nothing changed ({error}).",
}
ORDER_STATUS = {"filled": "Filled", "rejected": "Rejected", "failed": "Failed"}
EVENT_NAMES = {"account_opened": "Account opened", "account_closed": "Account closed (reset)",
               "enabled": "Paper trading turned on", "disabled": "Paper trading turned off",
               "halted": "Emergency stop on", "stop_released": "Emergency stop released",
               "limits_changed": "Risk limits changed", "authorized": "Paper execution authorized",
               "revoked": "Authorization withdrawn", "execution_run": "Execution run",
               "order_filled": "Order filled (simulated)", "order_rejected": "Order rejected",
               "order_failed": "Order failed"}
ERRORS = {
    "confirm": "Type RESET to confirm the reset.",
    "capital": "Starting capital must be from Rs. {min} to Rs. {max}.",
    "limit": "Risk limits must be more than 0, and the allocation per stock at most 100%.",
    "not_active": "Only an active instruction with confirmed terms can be authorized.",
    "not_found": "Instruction {id} was not found.",
}


class PaperError(ValueError):
    def __init__(self, code: str, **params):
        self.code, self.params = code, params
        super().__init__(ERRORS[code].format(**params))

    def text(self, ui=None) -> str:
        return ta.render(ERRORS[self.code], self.params, ui)


def _money(x: float) -> str:
    """Rs. figure for a message parameter (Nepali digit grouping, no 'Rs.')."""
    return formatting.npr(x, 2).replace("Rs. ", "")


def render_reason(code: str, params: dict | str | None, ui=None) -> str:
    if isinstance(params, str):
        params = json.loads(params or "{}")
    params = dict(params or {})
    fresh = params.pop("freshness", None)
    text = ta.render(REASONS.get(code, code), params, ui)
    if fresh:
        from nepse import monitor
        text += " " + ta.render(monitor.REASONS[fresh], {"symbol": params.get("symbol", "—"),
                                                          **params.get("freshness_params", {})}, ui)
    return text


# ------------------------------------------------------------------ helpers
def _ts(v) -> datetime | None:
    if v is None or v == "" or (isinstance(v, float) and pd.isna(v)):
        return None
    t = pd.Timestamp(v)
    return (t.tz_localize("UTC") if t.tzinfo is None else t).to_pydatetime()


@contextmanager
def _tx(conn):
    """One atomic IMMEDIATE transaction (takes SQLite's write lock up front, so two processes cannot
    decide on the same cash at once). Everything inside is rolled back on any exception."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _event(conn, account_id, event: str, details: dict, now: str, actor: str = "user") -> None:
    conn.execute("INSERT INTO paper_events (account_id, at, event, actor, details) VALUES (?,?,?,?,?)",
                 (account_id, now, event, actor, json.dumps(details, default=str)))


def _open_row(conn) -> dict | None:
    r = conn.execute("SELECT * FROM paper_accounts WHERE status = 'open'").fetchone()
    return dict(r) if r else None


def _check_limits(limits: dict) -> dict:
    out = {}
    for k in DEFAULT_LIMITS:
        try:
            v = float(limits[k])
        except (KeyError, TypeError, ValueError):
            raise PaperError("limit") from None
        if not v > 0 or v != v or (k == "max_alloc_pct" and v > 100):
            raise PaperError("limit")
        out[k] = round(v, 2)
    return out


def _check_capital(capital) -> float:
    try:
        c = float(capital)
    except (TypeError, ValueError):
        c = -1.0
    if not MIN_CAPITAL <= c <= MAX_CAPITAL:
        raise PaperError("capital", min=_money(MIN_CAPITAL), max=_money(MAX_CAPITAL))
    return round(c, 2)


def _insert_account(conn, capital: float, limits: dict, now: str) -> int:
    cur = conn.execute(
        "INSERT INTO paper_accounts (status, starting_capital, cash, enabled, halted, max_order_value,"
        " max_daily_value, max_alloc_pct, max_daily_loss, created_at, updated_at) VALUES"
        " ('open', ?, ?, 0, 0, ?, ?, ?, ?, ?, ?)",
        (capital, capital, limits["max_order_value"], limits["max_daily_value"], limits["max_alloc_pct"],
         limits["max_daily_loss"], now, now))
    aid = int(cur.lastrowid)
    _event(conn, aid, "account_opened", {"starting_capital": capital, **limits, "enabled": 0}, now)
    return aid


# ------------------------------------------------------------------ account and settings
def account(db, create: bool = True) -> dict | None:
    """The open virtual account. The first call creates one with DEFAULT_CAPITAL, turned OFF."""
    row = _open_row(db.conn)
    if row is None and create:
        try:
            with _tx(db.conn):
                if _open_row(db.conn) is None:
                    _insert_account(db.conn, DEFAULT_CAPITAL, DEFAULT_LIMITS, ta.npt_iso())
        except Exception:  # noqa: BLE001 - another process created it first (unique open account)
            pass
        row = _open_row(db.conn)
    return row


def _update_account(db, changes: dict, event: str, details: dict, actor: str = "user") -> dict:
    now = ta.npt_iso()
    acct = account(db)
    with _tx(db.conn):
        sets = ", ".join(f"{k} = ?" for k in changes) + ", updated_at = ?"
        db.conn.execute(f"UPDATE paper_accounts SET {sets} WHERE id = ? AND status = 'open'",
                        (*changes.values(), now, acct["id"]))
        _event(db.conn, acct["id"], event, details, now, actor)
    return account(db)


def set_enabled(db, on: bool) -> dict:
    return _update_account(db, {"enabled": int(bool(on))}, "enabled" if on else "disabled", {})


def emergency_stop(db, on: bool, reason: str = "") -> dict:
    """On: every automatic simulated execution is refused (buys and sells) until released."""
    return _update_account(db, {"halted": int(bool(on))}, "halted" if on else "stop_released",
                           {"reason": reason[:300]} if reason else {})


def set_limits(db, limits: dict) -> dict:
    new = _check_limits(limits)
    old = {k: account(db)[k] for k in DEFAULT_LIMITS}
    return _update_account(db, new, "limits_changed", {"from": old, "to": new})


def reset(db, starting_capital: float, confirmation: str) -> dict:
    """Close the open account (kept, read-only, with all its history) and open a new one with this capital,
    the same risk limits, turned OFF. Needs the word RESET typed by the user."""
    if (confirmation or "").strip() != RESET_WORD:
        raise PaperError("confirm")
    capital = _check_capital(starting_capital)
    old = account(db)
    snap = summary(db, old)
    now = ta.npt_iso()
    with _tx(db.conn):
        db.conn.execute("UPDATE paper_accounts SET status = 'closed', enabled = 0, closed_at = ?, updated_at = ?"
                        " WHERE id = ? AND status = 'open'", (now, now, old["id"]))
        _event(db.conn, old["id"], "account_closed",
               {k: snap[k] for k in ("cash", "holdings_value", "total_value", "realized_pl", "unrealized_pl")}, now)
        _insert_account(db.conn, capital, {k: old[k] for k in DEFAULT_LIMITS}, now)
    return account(db)


def accounts(db) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM paper_accounts ORDER BY id DESC", db.conn)


# ------------------------------------------------------------------ authorization (per confirmed version)
def authorize(db, instruction_id: str, now_utc: datetime | None = None) -> None:
    row = db.instruction(instruction_id)
    if row is None:
        raise PaperError("not_found", id=instruction_id)
    if row["status"] != "active" or row.get("confirmed_version") is None or \
            int(row["confirmed_version"]) != int(row["version"]):
        raise PaperError("not_active")
    now = ta.npt_iso(now_utc)
    v = int(row["version"])
    with _tx(db.conn):
        db.conn.execute(
            "INSERT INTO paper_authorizations (instruction_id, instruction_version, summary, authorized_at)"
            " VALUES (?,?,?,?) ON CONFLICT(instruction_id, instruction_version) DO UPDATE SET"
            " summary = excluded.summary, authorized_at = excluded.authorized_at, revoked_at = NULL",
            (instruction_id, v, row["confirmed_summary"] or ta.summary(ta.fields_of(row)), now))
        _event(db.conn, (_open_row(db.conn) or {}).get("id"), "authorized",
               {"instruction_id": instruction_id, "version": v, "summary": row["confirmed_summary"]}, now)


def revoke(db, instruction_id: str) -> None:
    now = ta.npt_iso()
    with _tx(db.conn):
        n = db.conn.execute("UPDATE paper_authorizations SET revoked_at = ? WHERE instruction_id = ?"
                            " AND revoked_at IS NULL", (now, instruction_id)).rowcount
        if n:
            _event(db.conn, (_open_row(db.conn) or {}).get("id"), "revoked", {"instruction_id": instruction_id}, now)


def authorization(db, instruction_id: str, version) -> dict | None:
    if version is None:
        return None
    r = db.conn.execute("SELECT * FROM paper_authorizations WHERE instruction_id = ? AND instruction_version = ?"
                        " AND revoked_at IS NULL", (instruction_id, int(version))).fetchone()
    return dict(r) if r else None


# ------------------------------------------------------------------ reading the virtual account
def ledger(db, account_id: int) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM paper_transactions WHERE account_id = ? ORDER BY id", db.conn,
                             params=(int(account_id),))


def orders(db, account_id: int | None = None, limit: int = 500) -> pd.DataFrame:
    sql, params = "SELECT * FROM paper_orders", []
    if account_id is not None:
        sql, params = sql + " WHERE account_id = ?", [int(account_id)]
    return pd.read_sql_query(sql + " ORDER BY id DESC LIMIT ?", db.conn, params=[*params, int(limit)])


def events(db, limit: int = 500) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM paper_events ORDER BY id DESC LIMIT ?", db.conn, params=(int(limit),))


def holdings_table(db, account_id: int) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM paper_holdings WHERE account_id = ? ORDER BY symbol", db.conn,
                             params=(int(account_id),))


def positions(db, account_id: int, extra: dict | None = None) -> portfolio.PortfolioResult:
    """FIFO positions of the virtual ledger (+ one candidate row), with the CGT override from Settings."""
    tx = ledger(db, account_id)[["id", "trade_date", "symbol", "side", "units", "price", "fees"]]
    if extra:
        tx = pd.concat([tx, pd.DataFrame([extra])], ignore_index=True)
    return portfolio.compute_positions(tx, tax.overrides_from_settings(db.get_setting))


def daily_realized(res: portfolio.PortfolioResult, day: date) -> float:
    """Realized P/L after fees and est. CGT of the sells dated `day` (Nepal date)."""
    r = res.realized
    if r.empty:
        return 0.0
    return float(r.loc[pd.to_datetime(r["date"]).dt.date == day, "net_realized_pl"].sum())


def summary(db, acct: dict | None = None, prices: pd.DataFrame | None = None, today: date | None = None) -> dict:
    """Every figure the Paper trading section shows, computed here (never in the UI)."""
    acct = acct or account(db)
    res = positions(db, acct["id"])
    prices = db.latest_prices() if prices is None else prices
    valued = portfolio.value_holdings(res.holdings, prices)
    s = portfolio.summarize(valued, res.realized)
    led = ledger(db, acct["id"])
    hold_value = s["market_value"]
    total = float(acct["cash"]) + hold_value
    start = float(acct["starting_capital"])
    unreal_rows = valued["unrealized_pl"].dropna() if not valued.empty else pd.Series(dtype=float)
    today = today or ta.today_npt()
    return {
        "account_id": acct["id"], "starting_capital": start, "cash": float(acct["cash"]),
        "holdings_value": hold_value, "total_value": total,
        "realized_pl": s["realized_pl"],                           # after fees, before est. CGT
        "est_cgt": float(led["est_cgt"].sum()) if not led.empty else 0.0,
        "realized_net": s["realized_pl_after_est_cgt"],            # after fees and est. CGT
        "unrealized_pl": s["unrealized_pl"],                       # priced holdings only
        "unrealized_losses": float(unreal_rows[unreal_rows < 0].sum()),
        "fees_paid": float(led["fees"].sum()) if not led.empty else 0.0,
        "return_pct": (total - start) / start * 100 if not s["unpriced_symbols"] else None,
        "unpriced": s["unpriced_symbols"], "realized_today": daily_realized(res, today),
        "valued": valued, "realized": res.realized, "enabled": bool(acct["enabled"]), "halted": bool(acct["halted"]),
        "limits": {k: float(acct[k]) for k in DEFAULT_LIMITS},
    }


# ------------------------------------------------------------------ execution
def _trigger_row(conn, tid: int) -> dict | None:
    r = conn.execute("SELECT * FROM instruction_triggers WHERE id = ?", (int(tid),)).fetchone()
    return dict(r) if r else None


def _decide(db, acct: dict | None, t: dict, auth: dict, now_utc: datetime,
            allow_simulated: bool = False) -> tuple[str, str, dict, dict]:
    """(status, reason, params, fill) for one trigger. Reads only; writes nothing."""
    from nepse import monitor
    sym, side = t["symbol"], t["side"]
    if acct is None or not acct["enabled"]:
        return "rejected", "disabled", {}, {}
    if acct["halted"]:
        return "rejected", "halted", {}, {}
    det, authd = _ts(t["detected_at"]), _ts(auth["authorized_at"])
    if authd is None or det is None or authd > det or now_utc - det > MAX_TRIGGER_AGE or det > now_utc + timedelta(minutes=5):
        return "rejected", "historical", {}, {}
    ins = db.instruction(t["instruction_id"])
    if not ins or ins["status"] != "triggered" or int(ins["version"]) != int(t["instruction_version"]) \
            or int(ins["confirmed_version"] or -1) != int(t["instruction_version"]):
        return "rejected", "version_changed", {}, {}
    if t["conflict"]:
        return "rejected", "conflict", {"symbol": sym}, {}
    snap = monitor.snapshots(db).get(sym)
    why, wp = monitor.freshness(snap, now_utc, allow_simulated)
    if why:
        return "rejected", "stale_price", {"symbol": sym, "freshness": why, "freshness_params": wp}, {}
    ltp = round(float(snap["ltp"]), 2)
    if not monitor.condition_met(ltp, t["operator"], float(t["target_price"])):
        return "rejected", "condition_not_met", {"ltp": _money(ltp)}, {}
    res = positions(db, acct["id"])
    h = res.holdings.set_index("symbol")["units"].to_dict() if not res.holdings.empty else {}
    held = float(h.get(sym, 0.0))
    if side == "SELL" and held <= EPS:
        return "rejected", "no_holdings", {"symbol": sym}, {}
    qty = held if t["qty_mode"] == "all" else float(t["quantity"])
    if side == "SELL" and qty > held + EPS:
        return "rejected", "insufficient_holdings", {"symbol": sym, "held": ta._fmt_units(held),
                                                     "qty": ta._fmt_units(qty)}, {}
    amount = round(qty * ltp, 2)
    fb = fees.trade_fees(amount)
    cash, today = float(acct["cash"]), ta.now_npt().date() if now_utc is None else now_utc.astimezone(ta.NPT_TZ).date()
    lim = {k: float(acct[k]) for k in DEFAULT_LIMITS}
    if side == "BUY":
        loss = -daily_realized(res, today)
        if loss >= lim["max_daily_loss"] - EPS:
            return "rejected", "daily_loss", {"loss": _money(loss), "limit": _money(lim["max_daily_loss"])}, {}
    if amount > lim["max_order_value"] + EPS:
        return "rejected", "order_limit", {"amount": _money(amount), "limit": _money(lim["max_order_value"])}, {}
    traded = db.conn.execute("SELECT COALESCE(SUM(amount), 0) FROM paper_orders WHERE account_id = ? AND"
                             " status = 'filled' AND trade_date = ?", (acct["id"], today.isoformat())).fetchone()[0]
    if float(traded) + amount > lim["max_daily_value"] + EPS:
        return "rejected", "daily_limit", {"total": _money(float(traded) + amount), "limit": _money(lim["max_daily_value"])}, {}
    cgt = 0.0
    if side == "BUY":
        need = round(amount + fb.total, 2)
        if need > cash + EPS:
            return "rejected", "insufficient_cash", {"need": _money(need), "cash": _money(cash)}, {}
        ltps = {k: float(v["ltp"]) for k, v in monitor.snapshots(db).items()}
        others = sum(u * ltps[s] for s, u in h.items() if s != sym and s in ltps)
        mine = (held + qty) * ltp
        total_after = cash - need + others + mine
        share = mine / total_after * 100 if total_after > 0 else 100.0
        if share > lim["max_alloc_pct"] + EPS:
            return "rejected", "allocation", {"symbol": sym, "pct": f"{share:.1f}", "limit": f"{lim['max_alloc_pct']:g}"}, {}
        change = -need
    else:
        probe = positions(db, acct["id"], {"id": 10 ** 12, "trade_date": today.isoformat(), "symbol": sym,
                                            "side": "SELL", "units": qty, "price": ltp, "fees": fb.total})
        row = probe.realized[probe.realized["tx_id"] == 10 ** 12]
        cgt = float(row["est_cgt"].iloc[0]) if not row.empty else 0.0
        change = round(amount - fb.total - cgt, 2)
        if cash + change < -EPS:
            return "rejected", "insufficient_cash", {"need": _money(-change), "cash": _money(cash)}, {}
    fill = {"units": qty, "price": ltp, "amount": amount, "commission": fb.commission, "sebon_fee": fb.sebon_fee,
            "dp_charge": fb.dp_charge, "fees": fb.total, "est_cgt": cgt, "cash_change": round(change, 2),
            "cash_after": round(cash + change, 2), "trade_date": today.isoformat(),
            "source": snap.get("source"), "market_date": str(snap.get("market_as_of"))[:10],
            "downloaded_at": snap.get("fetched_at")}
    return "filled", "filled", {}, fill


ORDER_COLS = ["account_id", "trigger_id", "instruction_id", "instruction_version", "created_at", "trade_date",
              "symbol", "side", "qty_mode", "requested_qty", "status", "reason", "reason_params", "units", "price",
              "amount", "commission", "sebon_fee", "dp_charge", "fees", "est_cgt", "cash_change", "cash_after",
              "market_price", "market_date", "price_source", "downloaded_at", "simulated_prices", "run_id"]


def _insert_order(conn, acct_id, t: dict, status: str, reason: str, params: dict, fill: dict, now_s: str,
                  run_id) -> int:
    row = {**{k: fill.get(k) for k in ("units", "price", "amount", "commission", "sebon_fee", "dp_charge", "fees",
                                       "est_cgt", "cash_change", "cash_after")},
           "account_id": acct_id, "trigger_id": int(t["id"]), "instruction_id": t["instruction_id"],
           "instruction_version": int(t["instruction_version"]), "created_at": now_s,
           "trade_date": fill.get("trade_date") or now_s[:10], "symbol": t["symbol"], "side": t["side"],
           "qty_mode": t["qty_mode"], "requested_qty": t["quantity"], "status": status, "reason": reason,
           "reason_params": json.dumps(params, default=str), "market_price": t["market_price"],
           "market_date": t["market_date"], "price_source": t["price_source"], "downloaded_at": t["downloaded_at"],
           "simulated_prices": int(bool(t["simulated"]) or str(fill.get("source") or "").startswith("Simulated")),
           "run_id": run_id}
    cur = conn.execute(f"INSERT INTO paper_orders ({', '.join(ORDER_COLS)}) VALUES ({', '.join('?' * len(ORDER_COLS))})",
                       [row[c] for c in ORDER_COLS])
    return int(cur.lastrowid)


def _apply_fill(db, acct: dict, t: dict, order_id: int, fill: dict, now_s: str) -> None:
    """Ledger row + cash + holdings for one fill (called inside the order's transaction)."""
    c = db.conn
    c.execute("INSERT INTO paper_transactions (account_id, order_id, trade_date, symbol, side, units, price, fees,"
              " est_cgt, cash_after, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (acct["id"], order_id, fill["trade_date"], t["symbol"], t["side"], fill["units"], fill["price"],
               fill["fees"], fill["est_cgt"], fill["cash_after"], now_s))
    n = c.execute("UPDATE paper_accounts SET cash = ?, updated_at = ? WHERE id = ? AND status = 'open' AND"
                  " abs(cash - ?) < 0.005", (fill["cash_after"], now_s, acct["id"], acct["cash"])).rowcount
    if n != 1:
        raise RuntimeError("virtual cash changed during execution")
    res = positions(db, acct["id"])
    row = res.holdings[res.holdings["symbol"] == t["symbol"]] if not res.holdings.empty else res.holdings
    if row.empty:
        c.execute("DELETE FROM paper_holdings WHERE account_id = ? AND symbol = ?", (acct["id"], t["symbol"]))
    else:
        c.execute("INSERT INTO paper_holdings (account_id, symbol, units, cost_basis, updated_at) VALUES (?,?,?,?,?)"
                  " ON CONFLICT(account_id, symbol) DO UPDATE SET units = excluded.units,"
                  " cost_basis = excluded.cost_basis, updated_at = excluded.updated_at",
                  (acct["id"], t["symbol"], float(row["units"].iloc[0]), round(float(row["cost_basis"].iloc[0]), 6), now_s))


def execute_trigger(db, trigger_id: int, now_utc: datetime | None = None, run_id=None,
                    allow_simulated: bool = False) -> dict:
    """Decide and record ONE trigger atomically. Returns {'status', 'reason', 'order_id', ...}.
    'skipped' = not authorized (nothing written); 'duplicate' = an order for it already exists."""
    now_utc = now_utc or datetime.now(timezone.utc)
    now_s = ta.npt_iso(now_utc)
    t = _trigger_row(db.conn, trigger_id)
    if t is None:
        return {"status": "skipped", "reason": "not_found", "trigger_id": trigger_id}
    auth = authorization(db, t["instruction_id"], t["instruction_version"])
    if auth is None:
        return {"status": "skipped", "reason": "not_authorized", "trigger_id": trigger_id}
    base = {"trigger_id": int(trigger_id), "instruction_id": t["instruction_id"], "symbol": t["symbol"], "side": t["side"]}
    try:
        with _tx(db.conn):
            if db.conn.execute("SELECT 1 FROM paper_orders WHERE trigger_id = ?", (int(trigger_id),)).fetchone():
                return {**base, "status": "duplicate", "reason": "duplicate"}
            acct = _open_row(db.conn)
            status, reason, params, fill = _decide(db, acct, t, auth, now_utc, allow_simulated)
            oid = _insert_order(db.conn, acct["id"] if acct else None, t, status, reason, params, fill, now_s, run_id)
            if status == "filled":
                _apply_fill(db, acct, t, oid, fill, now_s)
            _event(db.conn, acct["id"] if acct else None, "order_" + status,
                   {"order_id": oid, "trigger_id": int(trigger_id), "instruction_id": t["instruction_id"],
                    "version": int(t["instruction_version"]), "reason": reason, "params": params,
                    **{k: fill.get(k) for k in ("units", "price", "amount", "fees", "est_cgt", "cash_after")}},
                   now_s, "system")
        return {**base, "status": status, "reason": reason, "params": params, "order_id": oid, **fill}
    except Exception as e:  # noqa: BLE001 - rolled back above; record the failure (once) and carry on
        err = f"{type(e).__name__}: {str(e)[:200]}"
        try:
            with _tx(db.conn):
                if db.conn.execute("SELECT 1 FROM paper_orders WHERE trigger_id = ?", (int(trigger_id),)).fetchone():
                    return {**base, "status": "duplicate", "reason": "duplicate"}
                acct = _open_row(db.conn)
                oid = _insert_order(db.conn, acct["id"] if acct else None, t, "failed", "error", {"error": err}, {},
                                    now_s, run_id)
                _event(db.conn, acct["id"] if acct else None, "order_failed",
                       {"order_id": oid, "trigger_id": int(trigger_id), "error": err}, now_s, "system")
        except Exception:  # noqa: BLE001
            oid = None
        return {**base, "status": "failed", "reason": "error", "params": {"error": err}, "order_id": oid}


def process(db, triggers, now_utc: datetime | None = None, run_id=None, holder: str | None = None,
            allow_simulated: bool = False) -> dict:
    """Execute the authorized triggers among `triggers` (trigger dicts with 'id', or ids) - called by
    monitor.run_check with the triggers it has just recorded. Never raises."""
    now_utc = now_utc or datetime.now(timezone.utc)
    ids = [int(t["id"] if isinstance(t, dict) else t) for t in triggers]
    out = {"status": "ok", "orders": [], "unauthorized": 0, "message": ""}
    if not ids:
        return out
    try:
        rows = {i: t for i in ids if (t := _trigger_row(db.conn, i))
                and authorization(db, t["instruction_id"], t["instruction_version"])}
        # fixed order: sells first (they free cash, and their realized loss counts before any buy), then by id
        auth_ids = sorted(rows, key=lambda i: (rows[i]["side"] != "SELL", i))
        out["unauthorized"] = len(ids) - len(auth_ids)
        if not auth_ids:
            out["message"] = "Paper trading: no trigger was authorized for paper execution."
            return out
        holder = holder or f"paper:{os.getpid()}:{datetime.now(timezone.utc).timestamp()}"
        from nepse import agent
        agent.recover_lock(db, JOB_NAME, now_utc)
        if not db.acquire_job_lock(JOB_NAME, holder, LOCK_STALE_S):
            now_s = ta.npt_iso(now_utc)
            for i in auth_ids:
                t = _trigger_row(db.conn, i)
                try:
                    with _tx(db.conn):
                        if not db.conn.execute("SELECT 1 FROM paper_orders WHERE trigger_id = ?", (i,)).fetchone():
                            acct = _open_row(db.conn)
                            _insert_order(db.conn, acct["id"] if acct else None, t, "rejected", "busy", {}, {}, now_s, run_id)
                except Exception:  # noqa: BLE001
                    pass
                out["orders"].append({"trigger_id": i, "status": "rejected", "reason": "busy"})
            out.update(status="skipped", message="Paper trading: another execution was running; triggers not executed.")
            return out
        try:
            account(db)
            for i in auth_ids:
                out["orders"].append(execute_trigger(db, i, now_utc, run_id, allow_simulated))
            n = {s: sum(o["status"] == s for o in out["orders"]) for s in ("filled", "rejected", "failed")}
            out["message"] = (f"Paper trading (virtual money): {n['filled']} filled, {n['rejected']} rejected, "
                              f"{n['failed']} failed.")
            with _tx(db.conn):
                _event(db.conn, (_open_row(db.conn) or {}).get("id"), "execution_run",
                       {"run_id": run_id, **n, "unauthorized": out["unauthorized"]}, ta.npt_iso(now_utc), "system")
        finally:
            db.release_job_lock(JOB_NAME, holder)
    except Exception as e:  # noqa: BLE001 - paper problems never break the monitor run
        out.update(status="failed", message=f"Paper trading failed: {type(e).__name__}: {str(e)[:200]}")
    return out


# ------------------------------------------------------------------ isolated demonstration
def build_demo(path, today: date | None = None, log=print) -> list[dict]:
    """ISOLATED demo database at `path` (refuses the real one): a virtual account of Rs. 1,00,000 turned on,
    authorized and unauthorized instructions, and a simulated timeline replayed through monitor.run_check
    (fill, rejection by a risk limit, unauthorized trigger, conflict, sell, stale price, sell-all, emergency
    stop). Every price is labelled 'Simulated (demo)'."""
    from pathlib import Path

    from nepse import monitor
    from nepse.db import DEFAULT_DB_PATH, PortfolioDB
    path = Path(path).resolve()
    if path in {Path(DEFAULT_DB_PATH).resolve(), Path(os.environ.get("NEPSE_DB_PATH", DEFAULT_DB_PATH)).resolve()}:
        raise ValueError("The demo never uses your portfolio database. Choose another file.")
    for p in (path, path.with_name(path.name + "-journal")):
        if p.exists():
            p.unlink()
    db = PortfolioDB(path)
    db.set_setting("auto_refresh", "0")
    db.set_setting("database_kind", "demo")       # scheduled (production) mode refuses it
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0, "demo (real-portfolio side, never touched)")
    today = today or ta.today_npt()
    d1, d2, d3, d4, d5 = monitor.next_trading_days(today, 5)
    end = (today + timedelta(days=60)).isoformat()
    specs = {
        "A": (dict(symbol="NABIL", side="BUY", quantity=50, operator="<=", target_price=400, start_date=today), True),
        "B": (dict(symbol="UPPER", side="BUY", quantity=200, operator="<=", target_price=180, start_date=today), True),
        "C": (dict(symbol="HDL", side="BUY", quantity=10, operator="<=", target_price=900, start_date=today), False),
        "D": (dict(symbol="NICA", side="BUY", quantity=10, operator="<=", target_price=520, start_date=d3), True),
        "E": (dict(symbol="NICA", side="SELL", quantity=10, operator=">=", target_price=510, start_date=d3), True),
        "F": (dict(symbol="NABIL", side="SELL", quantity=20, operator=">=", target_price=450, start_date=d3), True),
        "G": (dict(symbol="NABIL", side="SELL", qty_mode="all", operator=">=", target_price=470, start_date=d4), True),
        "H": (dict(symbol="UPPER", side="BUY", quantity=50, operator="<=", target_price=175, start_date=d5), True),
    }
    ids = {}
    for k, (f, auth) in specs.items():
        f = {**f, "start_date": f["start_date"].isoformat(), "expiry_date": end}
        iid = ta.create_draft(db, f, f"paper demo instruction {k}", "manual")
        c = ta.build_context(db, today)
        ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
        if auth:
            authorize(db, iid)
        ids[k] = iid
        log(f"{k} {iid} ({'authorized' if auth else 'NOT authorized'}): {ta.summary(ta.fields_of(db.instruction(iid)))}")
    account(db)
    set_enabled(db, True)
    names = {v: k for k, v in ids.items()}
    steps = [
        ("prices away from every target", d1, d1, {"NABIL": 430, "UPPER": 190, "HDL": 950, "NICA": 600}, None),
        ("NABIL 398: A buys 50 (Rs. 19,900). UPPER 178: B (Rs. 35,600) is above the max order value. "
         "HDL 880: C triggers but is not authorized", d2, d2, {"NABIL": 398, "UPPER": 178, "HDL": 880}, None),
        ("NICA 515: buy D and sell E both met - conflict, neither executes. NABIL 455: F sells 20",
         d3, d3, {"NICA": 515, "NABIL": 455}, None),
        ("NABIL 480 but the source still reports the previous session: stale, nothing triggers", d4, d3,
         {"NABIL": 480}, None),
        ("NABIL 480 with today's market date: G sells all 30 remaining units", d4, d4, {"NABIL": 480}, None),
        ("emergency stop on; UPPER 170: H triggers and is refused", d5, d5, {"UPPER": 170}, "halt"),
    ]
    out = []
    for label, day, md, px, action in steps:
        if action == "halt":
            emergency_stop(db, True, "demo")
        now = monitor.at_npt(day)
        db.save_snapshot(pd.DataFrame({"symbol": list(px), "ltp": [float(v) for v in px.values()]}), monitor.SIM_SOURCE,
                         md.isoformat(), (now - timedelta(minutes=2)).replace(microsecond=0).isoformat())
        res = monitor.run_check(db, "demo", now_utc=now)
        paper_orders = (res.get("paper") or {}).get("orders", [])
        acct = account(db)
        log(f"\n[{ta.npt_iso(now)[:16].replace('T', ' ')} NPT, market date {md}] {label}")
        log(f"  triggered: {', '.join(sorted(names[t['instruction_id']] for t in res['new_triggers'])) or 'none'}")
        for o in paper_orders:
            k = names.get(o.get("instruction_id"), "?")
            if o["status"] == "filled":
                log(f"  paper {k}: FILLED {o['side']} {o['units']:g} {o['symbol']} @ Rs. {o['price']:,.2f}  fees Rs. "
                    f"{o['fees']:,.2f}  est. CGT Rs. {o['est_cgt']:,.2f}  cash after Rs. {o['cash_after']:,.2f}")
            else:
                log(f"  paper {k}: {o['status'].upper()} - {render_reason(o['reason'], o.get('params'))}")
        log(f"  virtual cash Rs. {acct['cash']:,.2f}")
        out.append({"label": label, "now": now, "result": res, "orders": paper_orders, "cash": acct["cash"]})
    s = summary(db, prices=db.latest_prices())
    log(f"\nAccount: start Rs. {s['starting_capital']:,.2f}, cash Rs. {s['cash']:,.2f}, realized after fees "
        f"Rs. {s['realized_pl']:,.2f}, est. CGT Rs. {s['est_cgt']:,.2f}. Real transactions: {len(db.transactions())} (unchanged).")
    db.conn.close()
    return out
