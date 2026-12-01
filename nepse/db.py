"""Local SQLite storage for transactions, sectors, price snapshots and price history."""
from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "portfolio.db"

VALID_SIDES = ("BUY", "SELL", "BONUS", "DIVIDEND")

# DIVIDEND rows: units = price = fees = 0 and `amount` = cash credited to the bank (after tax).
# Every other row: units > 0 and amount is NULL.
_TX_TABLE = """
CREATE TABLE IF NOT EXISTS {name} (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date  TEXT    NOT NULL,              -- YYYY-MM-DD
    symbol      TEXT    NOT NULL,
    side        TEXT    NOT NULL CHECK (side IN ('BUY','SELL','BONUS','DIVIDEND')),
    units       REAL    NOT NULL CHECK (units >= 0),
    price       REAL    NOT NULL CHECK (price >= 0),
    fees        REAL    NOT NULL DEFAULT 0 CHECK (fees >= 0),
    amount      REAL,
    notes       TEXT    DEFAULT '',
    created_at  TEXT    NOT NULL,
    CHECK ((side = 'DIVIDEND' AND units = 0 AND price = 0 AND fees = 0 AND amount > 0)
        OR (side <> 'DIVIDEND' AND units > 0 AND amount IS NULL))
);
"""

SCHEMA = _TX_TABLE.format(name="transactions") + """
CREATE TABLE IF NOT EXISTS symbols (
    symbol  TEXT PRIMARY KEY,
    sector  TEXT NOT NULL DEFAULT 'Unassigned'
);
CREATE TABLE IF NOT EXISTS price_snapshots (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol        TEXT NOT NULL,
    ltp           REAL NOT NULL,
    prev_close    REAL,
    change_pct    REAL,
    high_52w      REAL,
    low_52w       REAL,
    source        TEXT NOT NULL,
    market_as_of  TEXT,          -- date/time the SOURCE says the data is for (may be NULL)
    fetched_at    TEXT NOT NULL  -- when this app downloaded it (UTC ISO)
);
CREATE INDEX IF NOT EXISTS idx_snap_symbol ON price_snapshots(symbol, fetched_at);
CREATE TABLE IF NOT EXISTS watchlist (
    symbol            TEXT PRIMARY KEY,
    added_on          TEXT NOT NULL,     -- YYYY-MM-DD
    note              TEXT DEFAULT '',
    added_price       REAL,              -- saved LTP when added (NULL if none was downloaded)
    added_price_date  TEXT               -- market date that price is for, per the source
);
CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_cache (     -- saved AI results, so the same PDF is not re-processed
    cache_key   TEXT PRIMARY KEY,          -- e.g. sha256 of the PDF + page selection + kind
    value       TEXT NOT NULL,             -- JSON
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS news_articles (   -- downloaded or hand-entered news, one row per article
    id            TEXT PRIMARY KEY,           -- sha256 of the normalised URL (or source+title+date if no URL)
    source        TEXT NOT NULL,
    url           TEXT,                       -- original article link (NULL for manual entries without one)
    title         TEXT NOT NULL,
    published_at  TEXT,                       -- date/time the SOURCE shows; NULL if not shown
    language      TEXT,                       -- 'en' / 'ne'
    body          TEXT NOT NULL DEFAULT '',   -- article text (untrusted), truncated
    fetched_at    TEXT NOT NULL,
    manual        INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS price_history (
    symbol      TEXT NOT NULL,
    date        TEXT NOT NULL,
    open        REAL, high REAL, low REAL, close REAL NOT NULL, volume REAL,
    source      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (symbol, date)
);
CREATE TABLE IF NOT EXISTS alerts (          -- portfolio alerts (nepse/alerts.py); one row per event
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,              -- UTC ISO
    rule         TEXT NOT NULL,              -- key of alerts.RULES / message kind
    kind         TEXT NOT NULL,              -- message template (alerts.MESSAGES)
    severity     TEXT NOT NULL CHECK (severity IN ('info','warning','critical')),
    symbol       TEXT,
    dedupe_key   TEXT NOT NULL,
    params       TEXT NOT NULL DEFAULT '{}', -- JSON: the computed figures the message shows
    market_date  TEXT,
    state        INTEGER NOT NULL DEFAULT 0, -- 1 = ongoing condition (resolved when it clears)
    status       TEXT NOT NULL DEFAULT 'unread' CHECK (status IN ('unread','read','acknowledged')),
    status_at    TEXT,
    resolved_at  TEXT,
    run_id       INTEGER
);
-- the same event is stored once: at most one open (unresolved) alert per dedupe key
CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_open ON alerts(dedupe_key) WHERE resolved_at IS NULL;
CREATE TABLE IF NOT EXISTS alert_targets (   -- user-defined target prices
    symbol      TEXT PRIMARY KEY,
    above       REAL,                         -- alert when LTP >= this
    below       REAL,                         -- alert when LTP <= this
    note        TEXT DEFAULT '',
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alert_runs (      -- every alert check: when, how, result
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    trigger           TEXT NOT NULL,          -- manual / scheduled / script
    status            TEXT NOT NULL,          -- running / ok / failed / skipped
    new_alerts        INTEGER NOT NULL DEFAULT 0,
    resolved_alerts   INTEGER NOT NULL DEFAULT 0,
    prices_refreshed  INTEGER NOT NULL DEFAULT 0,
    message           TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS alert_lock (      -- one row while a check runs (stops overlapping runs)
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    holder       TEXT NOT NULL,
    acquired_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS weekly_reports (  -- one row per reporting week (nepse/weekly.py)
    week_end      TEXT PRIMARY KEY,           -- last market date in the week (YYYY-MM-DD)
    week_start    TEXT NOT NULL,              -- comparison date (last close a week earlier)
    generated_at  TEXT NOT NULL,
    status        TEXT NOT NULL,              -- ok / partial
    path          TEXT NOT NULL,              -- the saved HTML file
    ai_used       INTEGER NOT NULL DEFAULT 0,
    metrics       TEXT NOT NULL DEFAULT '{}', -- JSON snapshot of the computed figures
    message       TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS report_runs (     -- every weekly-report run, including skips and failures
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    trigger      TEXT NOT NULL,               -- manual / scheduled / script
    status       TEXT NOT NULL,               -- running / ok / partial / failed / skipped
    week_end     TEXT,
    message      TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS job_locks (       -- one row per running job (stops overlapping runs)
    name         TEXT PRIMARY KEY,
    holder       TEXT NOT NULL,
    acquired_at  TEXT NOT NULL
);
"""

# Conditional trading instructions (nepse/trading_agent.py, nepse/monitor.py). Timestamps are Nepal time with
# offset (+05:45); start/expiry are Nepal calendar dates. A draft may be incomplete; every other status needs
# full terms. Phase 2 adds 'triggered' (a condition was seen in market data - never an order). Templates so
# _migrate_instruction_tables() can rebuild a Phase 1 table (SQLite cannot change a CHECK in place).
_INSTR_TABLE = """
CREATE TABLE IF NOT EXISTS {name} (
    id                 TEXT PRIMARY KEY,              -- e.g. TI-7F3A21BC
    status             TEXT NOT NULL DEFAULT 'draft'
                       CHECK (status IN ('draft','active','paused','cancelled','expired','triggered')),
    symbol             TEXT,
    side               TEXT CHECK (side IS NULL OR side IN ('BUY','SELL')),
    qty_mode           TEXT NOT NULL DEFAULT 'fixed' CHECK (qty_mode IN ('fixed','all')),
    quantity           INTEGER CHECK (quantity IS NULL OR quantity > 0),   -- NULL when qty_mode = 'all'
    operator           TEXT CHECK (operator IS NULL OR operator IN ('<=','>=')),
    target_price       REAL CHECK (target_price IS NULL OR target_price > 0),
    start_date         TEXT,                          -- YYYY-MM-DD, Nepal time
    expiry_date        TEXT,                          -- YYYY-MM-DD, Nepal time, inclusive
    source_text        TEXT NOT NULL DEFAULT '',      -- what the user typed
    parsed_by          TEXT NOT NULL DEFAULT 'manual',-- claude / manual / copy
    ai_raw             TEXT,                          -- Claude's extraction as returned (JSON), for audit
    version            INTEGER NOT NULL DEFAULT 1,    -- +1 on every edit of the terms
    confirmed_version  INTEGER,                       -- the version the user confirmed
    confirmed_summary  TEXT,                          -- the exact sentence shown when confirming
    confirmed_at       TEXT,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    status_at          TEXT NOT NULL,
    CHECK (qty_mode = 'fixed' OR (quantity IS NULL AND (side IS NULL OR side = 'SELL'))),
    CHECK (status = 'draft' OR (symbol IS NOT NULL AND side IS NOT NULL AND operator IS NOT NULL
           AND target_price IS NOT NULL AND start_date IS NOT NULL AND expiry_date IS NOT NULL
           AND expiry_date >= start_date AND (qty_mode = 'all' OR quantity IS NOT NULL)))
);
"""
_EVENTS_TABLE = """
CREATE TABLE IF NOT EXISTS {name} (               -- append-only audit trail
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    instruction_id  TEXT NOT NULL REFERENCES trade_instructions(id),
    at              TEXT NOT NULL,                 -- Nepal time with offset
    event           TEXT NOT NULL CHECK (event IN
                    ('created','edited','confirmed','paused','resumed','cancelled','expired','triggered')),
    from_status     TEXT,
    to_status       TEXT NOT NULL,
    actor           TEXT NOT NULL DEFAULT 'user',  -- user / system
    details         TEXT NOT NULL DEFAULT '{{}}'   -- JSON: text, AI output, changes, summary confirmed...
);
"""
SCHEMA += _INSTR_TABLE.format(name="trade_instructions") + _EVENTS_TABLE.format(name="instruction_events") + """
CREATE INDEX IF NOT EXISTS idx_instr_status ON trade_instructions(status, symbol);
CREATE INDEX IF NOT EXISTS idx_instr_events ON instruction_events(instruction_id, id);
CREATE TRIGGER IF NOT EXISTS instruction_events_no_update BEFORE UPDATE ON instruction_events
BEGIN SELECT RAISE(ABORT, 'instruction_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS instruction_events_no_delete BEFORE DELETE ON instruction_events
BEGIN SELECT RAISE(ABORT, 'instruction_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trade_instructions_no_delete BEFORE DELETE ON trade_instructions
BEGIN SELECT RAISE(ABORT, 'instructions are cancelled, never deleted'); END;
CREATE TRIGGER IF NOT EXISTS trade_instructions_final BEFORE UPDATE ON trade_instructions
WHEN OLD.status IN ('cancelled','expired','triggered')
BEGIN SELECT RAISE(ABORT, 'cancelled, expired and triggered instructions cannot change'); END;
-- Phase 2 monitoring (nepse/monitor.py). A trigger records that a confirmed condition was seen in saved
-- market data. It is NOT an order: nothing is sent to a broker. One trigger per confirmed version, ever.
CREATE TABLE IF NOT EXISTS instruction_triggers (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    instruction_id       TEXT NOT NULL REFERENCES trade_instructions(id),
    instruction_version  INTEGER NOT NULL,         -- the confirmed version that was met
    detected_at          TEXT NOT NULL,            -- Nepal time with offset (when this app noticed)
    symbol               TEXT NOT NULL,
    side                 TEXT NOT NULL,
    qty_mode             TEXT NOT NULL,
    quantity             INTEGER,                  -- NULL for "all" (decided at any future execution)
    operator             TEXT NOT NULL,
    target_price         REAL NOT NULL,
    market_price         REAL NOT NULL,            -- LTP from the saved snapshot
    market_date          TEXT NOT NULL,            -- the date the SOURCE reports for that price
    price_source         TEXT NOT NULL,
    downloaded_at        TEXT NOT NULL,            -- when this app downloaded it (as saved, UTC)
    simulated            INTEGER NOT NULL DEFAULT 0,
    conflict             INTEGER NOT NULL DEFAULT 0,  -- 1 = an opposite trade on the same stock was met too
    conflict_with        TEXT,
    notified             INTEGER NOT NULL DEFAULT 0,
    run_id               INTEGER,
    UNIQUE (instruction_id, instruction_version)
);
CREATE TRIGGER IF NOT EXISTS instruction_triggers_no_delete BEFORE DELETE ON instruction_triggers
BEGIN SELECT RAISE(ABORT, 'trigger history is never deleted'); END;
CREATE TABLE IF NOT EXISTS instruction_monitor (  -- latest check per instruction (one row each)
    instruction_id        TEXT PRIMARY KEY REFERENCES trade_instructions(id),
    version               INTEGER NOT NULL,        -- confirmed version the baseline belongs to
    baseline_price        REAL,                    -- first fresh price seen after confirmation (progress bar)
    baseline_market_date  TEXT,
    last_checked_at       TEXT NOT NULL,           -- Nepal time with offset
    last_state            TEXT NOT NULL,
    last_reason           TEXT NOT NULL,
    last_price            REAL,
    last_market_date      TEXT,
    last_downloaded_at    TEXT,
    last_source           TEXT
);
CREATE TABLE IF NOT EXISTS monitor_runs (         -- every monitoring check, including skips and failures
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT NOT NULL,                   -- Nepal time with offset
    finished_at   TEXT,
    trigger       TEXT NOT NULL,                   -- manual / script / scheduled / demo
    status        TEXT NOT NULL,                   -- running / ok / failed / skipped
    checked       INTEGER NOT NULL DEFAULT 0,
    triggered     INTEGER NOT NULL DEFAULT 0,
    expired       INTEGER NOT NULL DEFAULT 0,
    refreshed     INTEGER NOT NULL DEFAULT 0,
    market_date   TEXT,
    price_source  TEXT,
    message       TEXT DEFAULT ''
);
"""

# Phase 3 paper trading (nepse/paper.py). VIRTUAL money only: these tables never touch `transactions`.
# Orders, transactions and events are append-only; an account is closed (never deleted) on reset.
PAPER_SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_accounts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    status            TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
    starting_capital  REAL NOT NULL CHECK (starting_capital > 0),
    cash              REAL NOT NULL CHECK (cash >= 0),        -- a negative balance is refused by the database
    enabled           INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0,1)),   -- off until the user turns it on
    halted            INTEGER NOT NULL DEFAULT 0 CHECK (halted IN (0,1)),    -- emergency stop
    max_order_value   REAL NOT NULL CHECK (max_order_value > 0),
    max_daily_value   REAL NOT NULL CHECK (max_daily_value > 0),
    max_alloc_pct     REAL NOT NULL CHECK (max_alloc_pct > 0 AND max_alloc_pct <= 100),
    max_daily_loss    REAL NOT NULL CHECK (max_daily_loss > 0),
    created_at        TEXT NOT NULL,                          -- Nepal time with offset
    updated_at        TEXT NOT NULL,
    closed_at         TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_paper_one_open ON paper_accounts(status) WHERE status = 'open';
CREATE TABLE IF NOT EXISTS paper_authorizations (  -- explicit opt-in per confirmed instruction version
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    instruction_id       TEXT NOT NULL REFERENCES trade_instructions(id),
    instruction_version  INTEGER NOT NULL,
    summary              TEXT NOT NULL,             -- the confirmed sentence the user authorized
    authorized_at        TEXT NOT NULL,
    revoked_at           TEXT,
    UNIQUE (instruction_id, instruction_version)
);
CREATE TABLE IF NOT EXISTS paper_holdings (        -- virtual units and FIFO cost, updated with every fill
    account_id  INTEGER NOT NULL REFERENCES paper_accounts(id),
    symbol      TEXT NOT NULL,
    units       REAL NOT NULL CHECK (units >= 0),
    cost_basis  REAL NOT NULL CHECK (cost_basis >= 0),
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);
CREATE TABLE IF NOT EXISTS paper_orders (          -- one decision per trigger, ever (filled / rejected / failed)
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id           INTEGER REFERENCES paper_accounts(id),
    trigger_id           INTEGER NOT NULL UNIQUE REFERENCES instruction_triggers(id),
    instruction_id       TEXT NOT NULL,
    instruction_version  INTEGER NOT NULL,
    created_at           TEXT NOT NULL,             -- Nepal time with offset
    trade_date           TEXT NOT NULL,             -- Nepal date of the simulated execution
    symbol               TEXT NOT NULL,
    side                 TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
    qty_mode             TEXT NOT NULL,
    requested_qty        INTEGER,                   -- NULL for "sell all"
    status               TEXT NOT NULL CHECK (status IN ('filled','rejected','failed')),
    reason               TEXT NOT NULL,             -- paper.REASONS code ('filled' when filled)
    reason_params        TEXT NOT NULL DEFAULT '{}',
    units                REAL,                      -- filled units (NULL unless filled)
    price                REAL,                      -- SIMULATED fill = fresh LTP, not a broker fill
    amount               REAL,
    commission           REAL,
    sebon_fee            REAL,
    dp_charge            REAL,
    fees                 REAL,
    est_cgt              REAL,
    cash_change          REAL,
    cash_after           REAL,
    market_price         REAL,                      -- trigger evidence
    market_date          TEXT,
    price_source         TEXT,
    downloaded_at        TEXT,
    simulated_prices     INTEGER NOT NULL DEFAULT 0,
    run_id               INTEGER
);
CREATE TABLE IF NOT EXISTS paper_transactions (    -- virtual ledger, one row per fill
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  INTEGER NOT NULL REFERENCES paper_accounts(id),
    order_id    INTEGER NOT NULL UNIQUE REFERENCES paper_orders(id),
    trade_date  TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
    units       REAL NOT NULL CHECK (units > 0),
    price       REAL NOT NULL CHECK (price > 0),
    fees        REAL NOT NULL,
    est_cgt     REAL NOT NULL DEFAULT 0,
    cash_after  REAL NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_events (          -- execution log + every setting change (append-only)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  INTEGER,
    at          TEXT NOT NULL,
    event       TEXT NOT NULL,
    actor       TEXT NOT NULL DEFAULT 'user',
    details     TEXT NOT NULL DEFAULT '{}'
);
CREATE TRIGGER IF NOT EXISTS paper_orders_no_update BEFORE UPDATE ON paper_orders
BEGIN SELECT RAISE(ABORT, 'paper orders are append-only'); END;
CREATE TRIGGER IF NOT EXISTS paper_orders_no_delete BEFORE DELETE ON paper_orders
BEGIN SELECT RAISE(ABORT, 'paper orders are append-only'); END;
CREATE TRIGGER IF NOT EXISTS paper_tx_no_update BEFORE UPDATE ON paper_transactions
BEGIN SELECT RAISE(ABORT, 'paper transactions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS paper_tx_no_delete BEFORE DELETE ON paper_transactions
BEGIN SELECT RAISE(ABORT, 'paper transactions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS paper_events_no_update BEFORE UPDATE ON paper_events
BEGIN SELECT RAISE(ABORT, 'paper events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS paper_events_no_delete BEFORE DELETE ON paper_events
BEGIN SELECT RAISE(ABORT, 'paper events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS paper_accounts_no_delete BEFORE DELETE ON paper_accounts
BEGIN SELECT RAISE(ABORT, 'paper accounts are closed, never deleted'); END;
CREATE TRIGGER IF NOT EXISTS paper_accounts_closed_final BEFORE UPDATE ON paper_accounts
WHEN OLD.status = 'closed'
BEGIN SELECT RAISE(ABORT, 'a closed paper account cannot change'); END;
"""
SCHEMA += PAPER_SCHEMA

# Phase 4 manual TMS order preparation (nepse/tms.py). A preparation is a PREVIEW for the user to enter by hand in
# the broker's TMS - the app never submits it and never stores passwords, OTPs, CAPTCHA answers or tokens.
# 'entered' only means the USER said they entered it; it is never execution evidence.
TMS_SCHEMA = """
CREATE TABLE IF NOT EXISTS tms_preparations (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger_id           INTEGER NOT NULL UNIQUE REFERENCES instruction_triggers(id),   -- one preview per trigger, ever
    instruction_id       TEXT NOT NULL,
    instruction_version  INTEGER NOT NULL,
    gateway              TEXT NOT NULL DEFAULT 'manual' CHECK (gateway IN ('manual')),  -- a future broker API adds a value
    demo                 INTEGER NOT NULL DEFAULT 0 CHECK (demo IN (0,1)),
    status               TEXT NOT NULL CHECK (status IN ('prepared','reviewed','entered','cancelled','expired')),
    symbol               TEXT NOT NULL,
    side                 TEXT NOT NULL CHECK (side IN ('BUY','SELL')),
    qty_mode             TEXT NOT NULL,
    quantity             INTEGER NOT NULL CHECK (quantity > 0),
    limit_price          REAL NOT NULL CHECK (limit_price > 0),   -- the confirmed target price
    ltp                  REAL NOT NULL,                           -- latest saved price at preparation
    market_date          TEXT NOT NULL,                           -- the date the SOURCE reports
    price_source         TEXT NOT NULL,
    downloaded_at        TEXT NOT NULL,
    amount               REAL NOT NULL,                           -- quantity x limit price
    commission           REAL NOT NULL,
    sebon_fee            REAL NOT NULL,
    dp_charge            REAL NOT NULL,
    fees                 REAL NOT NULL,
    recorded_holding     REAL,                                    -- from YOUR recorded trades, not the broker
    valid_on             TEXT NOT NULL,                           -- Nepal market date the preview is valid for
    checks               TEXT NOT NULL DEFAULT '[]',              -- validation results (JSON)
    order_ref            TEXT,                                    -- typed by the user; NOT evidence
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    status_at            TEXT NOT NULL,
    CHECK (status <> 'entered' OR demo = 0)
);
CREATE TABLE IF NOT EXISTS tms_events (            -- append-only audit trail (preparation_id NULL = settings / stop)
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    preparation_id  INTEGER,
    at              TEXT NOT NULL,
    event           TEXT NOT NULL,
    from_status     TEXT,
    to_status       TEXT,
    actor           TEXT NOT NULL DEFAULT 'user',
    details         TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS tms_connection_checks ( -- website REACHABILITY only (never login status)
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    host         TEXT NOT NULL,
    state        TEXT NOT NULL,
    http_status  INTEGER,
    message      TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS tms_events_no_update BEFORE UPDATE ON tms_events
BEGIN SELECT RAISE(ABORT, 'tms_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS tms_events_no_delete BEFORE DELETE ON tms_events
BEGIN SELECT RAISE(ABORT, 'tms_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS tms_prep_no_delete BEFORE DELETE ON tms_preparations
BEGIN SELECT RAISE(ABORT, 'order previews are cancelled, never deleted'); END;
CREATE TRIGGER IF NOT EXISTS tms_prep_final BEFORE UPDATE ON tms_preparations
WHEN OLD.status IN ('entered','cancelled','expired')
BEGIN SELECT RAISE(ABORT, 'entered, cancelled and expired previews cannot change'); END;
"""
SCHEMA += TMS_SCHEMA

# Phase 5 background agent (nepse/agent.py). Notifications: one row per event key (UNIQUE, so a restart never
# repeats one); 'sent' only means Windows accepted the request (PowerShell exit 0) - display is not confirmed.
AGENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_notifications (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    key              TEXT NOT NULL UNIQUE,         -- e.g. trigger:12, paper:5, failure:40
    kind             TEXT NOT NULL,
    created_at       TEXT NOT NULL,                -- Nepal time with offset
    status           TEXT NOT NULL CHECK (status IN ('pending','sending','sent','failed','suppressed')),
    attempts         INTEGER NOT NULL DEFAULT 0,
    last_attempt_at  TEXT,
    title            TEXT NOT NULL,                -- exactly what is / was shown (generic in private mode)
    body             TEXT NOT NULL,
    detail           TEXT NOT NULL DEFAULT ''      -- why failed / suppressed
);
CREATE TABLE IF NOT EXISTS agent_events (          -- append-only: lock recoveries, interrupted runs, refusals
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       TEXT NOT NULL,
    event    TEXT NOT NULL,
    details  TEXT NOT NULL DEFAULT '{}'
);
CREATE TRIGGER IF NOT EXISTS agent_events_no_update BEFORE UPDATE ON agent_events
BEGIN SELECT RAISE(ABORT, 'agent_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_events_no_delete BEFORE DELETE ON agent_events
BEGIN SELECT RAISE(ABORT, 'agent_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS agent_notifications_no_delete BEFORE DELETE ON agent_notifications
BEGIN SELECT RAISE(ABORT, 'notification history is never deleted'); END;
"""
SCHEMA += AGENT_SCHEMA

INSTRUCTION_COLUMNS = ("symbol", "side", "qty_mode", "quantity", "operator", "target_price", "start_date",
                       "expiry_date", "version", "confirmed_version", "confirmed_summary", "confirmed_at")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class PortfolioDB:
    def __init__(self, path: str | Path = DEFAULT_DB_PATH):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._migrate_transactions()
        self._migrate_instruction_tables()
        self._backup_before_paper_tables()
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _backup_file(self) -> None:
        if str(self.path) == ":memory:":
            return
        bak = self.path.with_name(self.path.name + ".bak")
        if bak.exists():
            bak = self.path.with_name(f"{self.path.name}.{datetime.now().strftime('%Y%m%d%H%M%S')}.bak")
        dst = sqlite3.connect(str(bak))
        try:
            self.conn.backup(dst)
        finally:
            dst.close()

    def _backup_before_paper_tables(self) -> None:
        """Phases 3 and 4 add tables only (no existing table changes). An existing database is still backed up
        once, the first time the paper-trading or TMS-preparation tables are created in it."""
        names = {r[0] for r in self.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "transactions" in names and not {"paper_accounts", "tms_preparations", "agent_notifications"} <= names:
            self._backup_file()

    def _migrate_instruction_tables(self) -> None:
        """Phase 1 -> Phase 2: rebuild trade_instructions / instruction_events so their CHECKs allow
        'triggered' (after backing the file up). Every row is copied with its id; triggers and indexes
        are recreated by SCHEMA."""
        row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'trade_instructions'").fetchone()
        if row is None or "'triggered'" in row["sql"]:
            return
        self._backup_file()
        self.conn.executescript(
            "BEGIN;"
            "DROP TRIGGER IF EXISTS trade_instructions_final; DROP TRIGGER IF EXISTS trade_instructions_no_delete;"
            "DROP TRIGGER IF EXISTS instruction_events_no_update; DROP TRIGGER IF EXISTS instruction_events_no_delete;"
            + _INSTR_TABLE.format(name="trade_instructions_new")
            + "INSERT INTO trade_instructions_new SELECT * FROM trade_instructions;"
              "DROP TABLE trade_instructions;"
              "ALTER TABLE trade_instructions_new RENAME TO trade_instructions;"
            + _EVENTS_TABLE.format(name="instruction_events_new")
            + "INSERT INTO instruction_events_new SELECT * FROM instruction_events;"
              "DROP TABLE instruction_events;"
              "ALTER TABLE instruction_events_new RENAME TO instruction_events;"
              "COMMIT;")

    def _migrate_transactions(self) -> None:
        """Upgrade a pre-dividend `transactions` table in place (after backing the file up).

        SQLite cannot change a CHECK constraint, so the table is rebuilt and every row is
        copied with its original id.
        """
        row = self.conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'transactions'").fetchone()
        if row is None or "DIVIDEND" in row["sql"]:
            return
        if str(self.path) != ":memory:":
            bak = self.path.with_name(self.path.name + ".bak")
            if bak.exists():
                bak = self.path.with_name(
                    f"{self.path.name}.{datetime.now().strftime('%Y%m%d%H%M%S')}.bak")
            dst = sqlite3.connect(str(bak))
            try:
                self.conn.backup(dst)
            finally:
                dst.close()
        self.conn.executescript(
            "BEGIN;"
            + _TX_TABLE.format(name="transactions_new")
            + "INSERT INTO transactions_new (id, trade_date, symbol, side, units, price, fees,"
              " notes, created_at)"
              " SELECT id, trade_date, symbol, side, units, price, fees, notes, created_at"
              " FROM transactions;"
              "DROP TABLE transactions;"
              "ALTER TABLE transactions_new RENAME TO transactions;"
              "COMMIT;")

    # ---------- transactions ----------
    def add_transaction(self, trade_date: str, symbol: str, side: str, units: float,
                        price: float, fees: float = 0.0, notes: str = "") -> int:
        symbol = symbol.strip().upper()
        side = side.strip().upper()
        if side == "DIVIDEND":
            raise ValueError("record dividends with add_dividend(date, symbol, amount)")
        if side not in VALID_SIDES:
            raise ValueError(f"side must be one of {VALID_SIDES}")
        if not symbol:
            raise ValueError("symbol is required")
        if side == "BONUS":
            price = 0.0
        pd.Timestamp(trade_date)  # raises if not a valid date
        cur = self.conn.execute(
            "INSERT INTO transactions (trade_date, symbol, side, units, price, fees, notes, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (str(pd.Timestamp(trade_date).date()), symbol, side, float(units), float(price),
             float(fees), notes or "", utc_now_iso()),
        )
        self.conn.execute("INSERT OR IGNORE INTO symbols (symbol) VALUES (?)", (symbol,))
        self.conn.commit()
        return int(cur.lastrowid)

    def add_dividend(self, trade_date: str, symbol: str, amount: float, notes: str = "") -> int:
        """Cash dividend credited to the bank (after tax). Does not change units or cost."""
        symbol = symbol.strip().upper()
        if not symbol:
            raise ValueError("symbol is required")
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            raise ValueError("dividend amount must be a number") from None
        if not amount > 0:  # also rejects NaN
            raise ValueError("dividend amount must be greater than 0")
        day = str(pd.Timestamp(trade_date).date())  # raises if not a valid date
        cur = self.conn.execute(
            "INSERT INTO transactions (trade_date, symbol, side, units, price, fees, amount, notes,"
            " created_at) VALUES (?,?,'DIVIDEND',0,0,0,?,?,?)",
            (day, symbol, amount, notes or "", utc_now_iso()),
        )
        self.conn.execute("INSERT OR IGNORE INTO symbols (symbol) VALUES (?)", (symbol,))
        self.conn.commit()
        return int(cur.lastrowid)

    def delete_transaction(self, tx_id: int) -> None:
        self.conn.execute("DELETE FROM transactions WHERE id = ?", (int(tx_id),))
        self.conn.commit()

    def transactions(self) -> pd.DataFrame:
        df = pd.read_sql_query(
            "SELECT id, trade_date, symbol, side, units, price, fees, amount, notes FROM transactions"
            " ORDER BY trade_date, id", self.conn)
        return df

    # ---------- sectors ----------
    def set_sector(self, symbol: str, sector: str) -> None:
        symbol = symbol.strip().upper()
        sector = (sector or "").strip() or "Unassigned"
        self.conn.execute(
            "INSERT INTO symbols (symbol, sector) VALUES (?, ?)"
            " ON CONFLICT(symbol) DO UPDATE SET sector = excluded.sector", (symbol, sector))
        self.conn.commit()

    def sectors(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT symbol, sector FROM symbols").fetchall()
        return {r["symbol"]: r["sector"] for r in rows}

    # ---------- price snapshots ----------
    def save_snapshot(self, prices: pd.DataFrame, source: str, market_as_of: str | None,
                      fetched_at: str | None = None) -> int:
        fetched_at = fetched_at or utc_now_iso()
        rows = []
        for r in prices.itertuples(index=False):
            rows.append((r.symbol, float(r.ltp), _f(getattr(r, "prev_close", None)),
                         _f(getattr(r, "change_pct", None)), _f(getattr(r, "high_52w", None)),
                         _f(getattr(r, "low_52w", None)), source, market_as_of, fetched_at))
        self.conn.executemany(
            "INSERT INTO price_snapshots (symbol, ltp, prev_close, change_pct, high_52w, low_52w,"
            " source, market_as_of, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()
        return len(rows)

    def latest_prices(self) -> pd.DataFrame:
        """Most recent stored snapshot per symbol (never invented - only what was downloaded)."""
        return pd.read_sql_query(
            """
            SELECT s.symbol, s.ltp, s.prev_close, s.change_pct, s.high_52w, s.low_52w,
                   s.source, s.market_as_of, s.fetched_at
            FROM price_snapshots s
            JOIN (SELECT symbol, MAX(id) AS max_id FROM price_snapshots GROUP BY symbol) m
              ON s.id = m.max_id
            """, self.conn)

    def last_fetch_info(self) -> dict | None:
        row = self.conn.execute(
            "SELECT source, market_as_of, fetched_at FROM price_snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    # ---------- watchlist ----------
    def add_watch(self, symbol: str, note: str = "", on: str | None = None) -> None:
        """Add (or update the note of) a watched symbol. The 'price when added' is the latest
        SAVED snapshot price for it - never fetched or guessed here; NULL if none exists."""
        symbol = symbol.strip().upper()
        if not symbol:
            raise ValueError("symbol is required")
        day = str(pd.Timestamp(on).date()) if on else str(datetime.now().date())   # local date
        row = self.conn.execute(
            "SELECT ltp, market_as_of FROM price_snapshots WHERE symbol = ? ORDER BY id DESC LIMIT 1",
            (symbol,)).fetchone()
        self.conn.execute(
            "INSERT INTO watchlist (symbol, added_on, note, added_price, added_price_date) VALUES (?,?,?,?,?)"
            " ON CONFLICT(symbol) DO UPDATE SET note = excluded.note",
            (symbol, day, note or "", row["ltp"] if row else None, row["market_as_of"] if row else None))
        self.conn.commit()

    def remove_watch(self, symbol: str) -> None:
        self.conn.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol.strip().upper(),))
        self.conn.commit()

    def watchlist(self) -> pd.DataFrame:
        return pd.read_sql_query(
            "SELECT symbol, added_on, note, added_price, added_price_date FROM watchlist ORDER BY symbol",
            self.conn)

    # ---------- settings ----------
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?)"
                          " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))
        self.conn.commit()

    # ---------- saved AI results ----------
    def get_cached(self, key: str):
        import json
        row = self.conn.execute("SELECT value FROM ai_cache WHERE cache_key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None

    def get_cached_many(self, keys: list[str]) -> dict:
        """Several saved AI results in one query: {key: value} for the keys that exist."""
        import json
        out = {}
        keys = list(keys)
        for i in range(0, len(keys), 500):            # stay under SQLite's parameter limit
            chunk = keys[i:i + 500]
            rows = self.conn.execute(f"SELECT cache_key, value FROM ai_cache WHERE cache_key IN ({','.join('?' * len(chunk))})",
                                     chunk).fetchall()
            out.update({r["cache_key"]: json.loads(r["value"]) for r in rows})
        return out

    def data_version(self) -> tuple[int, int]:
        """Changes when any write happens: this connection's own writes (total_changes) or another
        connection's commits (PRAGMA data_version). Used as a cache key by the UI."""
        return self.conn.total_changes, self.conn.execute("PRAGMA data_version").fetchone()[0]

    def save_cached(self, key: str, value) -> None:
        import json
        self.conn.execute("INSERT INTO ai_cache (cache_key, value, created_at) VALUES (?, ?, ?)"
                          " ON CONFLICT(cache_key) DO UPDATE SET value = excluded.value,"
                          " created_at = excluded.created_at", (key, json.dumps(value, default=str), utc_now_iso()))
        self.conn.commit()

    # ---------- news ----------
    def add_article(self, article: dict) -> bool:
        """Insert one article; returns False (and changes nothing) if its id is already stored."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO news_articles (id, source, url, title, published_at, language, body,"
            " fetched_at, manual) VALUES (?,?,?,?,?,?,?,?,?)",
            (article["id"], article["source"], article.get("url"), article["title"], article.get("published_at"),
             article.get("language"), article.get("body") or "", article.get("fetched_at") or utc_now_iso(),
             int(bool(article.get("manual")))))
        self.conn.commit()
        return cur.rowcount == 1

    def has_article(self, article_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM news_articles WHERE id = ?", (article_id,)).fetchone() is not None

    def news_articles(self, since: str | None = None) -> pd.DataFrame:
        q = "SELECT * FROM news_articles"
        params: tuple = ()
        if since:
            q += " WHERE COALESCE(published_at, fetched_at) >= ?"
            params = (since,)
        return pd.read_sql_query(q + " ORDER BY COALESCE(published_at, fetched_at) DESC", self.conn, params=params)

    def delete_article(self, article_id: str) -> None:
        self.conn.execute("DELETE FROM news_articles WHERE id = ?", (article_id,))
        self.conn.commit()

    # ---------- price history ----------
    def save_history(self, symbol: str, hist: pd.DataFrame, source: str) -> int:
        fetched_at = utc_now_iso()
        rows = [(symbol.upper(), str(pd.Timestamp(r.date).date()), _f(r.open), _f(r.high),
                 _f(r.low), float(r.close), _f(r.volume), source, fetched_at)
                for r in hist.itertuples(index=False)]
        self.conn.executemany(
            "INSERT OR REPLACE INTO price_history (symbol, date, open, high, low, close, volume,"
            " source, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()
        return len(rows)

    # ---------- alerts ----------
    def add_alert(self, a: dict, run_id: int | None = None) -> bool:
        """Store one alert; False (nothing stored) if the same event is already open (dedupe_key)."""
        import json
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO alerts (created_at, rule, kind, severity, symbol, dedupe_key, params,"
            " market_date, state, run_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (utc_now_iso(), a["rule"], a["kind"], a["severity"], a.get("symbol"), a["dedupe_key"],
             json.dumps(a.get("params") or {}, ensure_ascii=False, default=str), a.get("market_date"),
             int(bool(a.get("state"))), run_id))
        self.conn.commit()
        return cur.rowcount == 1

    def resolve_alerts(self, rules: set[str], current_keys: set[str]) -> int:
        """Mark open ongoing-condition alerts of `rules` resolved when their key is no longer current."""
        rows = self.conn.execute(
            f"SELECT id, dedupe_key FROM alerts WHERE resolved_at IS NULL AND state = 1"
            f" AND rule IN ({','.join('?' * len(rules))})", tuple(rules)).fetchall() if rules else []
        ids = [r["id"] for r in rows if r["dedupe_key"] not in current_keys]
        if ids:
            self.conn.execute(f"UPDATE alerts SET resolved_at = ? WHERE id IN ({','.join('?' * len(ids))})",
                              (utc_now_iso(), *ids))
            self.conn.commit()
        return len(ids)

    def alerts(self, status: list[str] | None = None, severity: list[str] | None = None,
               symbols: list[str] | None = None, start: str | None = None, end: str | None = None,
               limit: int | None = None) -> pd.DataFrame:
        """Stored alerts, newest first. `start`/`end` = YYYY-MM-DD on the UTC created_at date."""
        q, p = "SELECT * FROM alerts WHERE 1=1", []
        for col, vals in (("status", status), ("severity", severity), ("symbol", symbols)):
            if vals:
                q += f" AND {col} IN ({','.join('?' * len(vals))})"
                p += list(vals)
        if start:
            q += " AND substr(created_at, 1, 10) >= ?"
            p.append(str(start))
        if end:
            q += " AND substr(created_at, 1, 10) <= ?"
            p.append(str(end))
        q += " ORDER BY id DESC" + (f" LIMIT {int(limit)}" if limit else "")
        return pd.read_sql_query(q, self.conn, params=p)

    def set_alert_status(self, ids, status: str) -> None:
        if status not in ("unread", "read", "acknowledged"):
            raise ValueError("status must be unread, read or acknowledged")
        ids = [int(i) for i in ids]
        if ids:
            self.conn.execute(f"UPDATE alerts SET status = ?, status_at = ? WHERE id IN ({','.join('?' * len(ids))})",
                              (status, utc_now_iso(), *ids))
            self.conn.commit()

    def unread_alert_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM alerts WHERE status = 'unread'").fetchone()[0]

    def set_target(self, symbol: str, above: float | None, below: float | None, note: str = "") -> None:
        symbol = symbol.strip().upper()
        if not symbol:
            raise ValueError("symbol is required")
        above, below = _f(above), _f(below)
        if above is None and below is None:
            raise ValueError("enter an upper or a lower target price")
        if any(v is not None and v <= 0 for v in (above, below)):
            raise ValueError("target prices must be above Rs. 0")
        if above is not None and below is not None and below >= above:
            raise ValueError("the lower target must be below the upper target")
        self.conn.execute(
            "INSERT INTO alert_targets (symbol, above, below, note, updated_at) VALUES (?,?,?,?,?)"
            " ON CONFLICT(symbol) DO UPDATE SET above = excluded.above, below = excluded.below,"
            " note = excluded.note, updated_at = excluded.updated_at",
            (symbol, above, below, note or "", utc_now_iso()))
        self.conn.commit()

    def remove_target(self, symbol: str) -> None:
        self.conn.execute("DELETE FROM alert_targets WHERE symbol = ?", (symbol.strip().upper(),))
        self.conn.commit()

    def targets(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT symbol, above, below, note, updated_at FROM alert_targets ORDER BY symbol",
                                 self.conn)

    def start_run(self, trigger: str, status: str = "running", message: str = "") -> int:
        now = utc_now_iso()
        cur = self.conn.execute(
            "INSERT INTO alert_runs (started_at, finished_at, trigger, status, message) VALUES (?,?,?,?,?)",
            (now, None if status == "running" else now, trigger, status, message))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, new_alerts: int = 0, resolved: int = 0,
                   prices_refreshed: bool = False, message: str = "") -> None:
        self.conn.execute(
            "UPDATE alert_runs SET finished_at = ?, status = ?, new_alerts = ?, resolved_alerts = ?,"
            " prices_refreshed = ?, message = ? WHERE id = ?",
            (utc_now_iso(), status, int(new_alerts), int(resolved), int(bool(prices_refreshed)), message[:2000],
             int(run_id)))
        self.conn.commit()

    def alert_runs(self, limit: int = 20) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM alert_runs ORDER BY id DESC LIMIT ?", self.conn, params=(int(limit),))

    def last_alert_run(self, status: str | None = None, trigger: str | None = None) -> dict | None:
        q, p = "SELECT * FROM alert_runs WHERE 1=1", []
        if status:
            q, p = q + " AND status = ?", p + [status]
        if trigger:
            q, p = q + " AND trigger = ?", p + [trigger]
        row = self.conn.execute(q + " ORDER BY id DESC LIMIT 1", p).fetchone()
        return dict(row) if row else None

    def acquire_alert_lock(self, holder: str, stale_after_s: int = 900) -> bool:
        """Atomic across processes: only one check holds the lock. A lock older than `stale_after_s`
        (a crashed run) is taken over."""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_after_s)).replace(microsecond=0).isoformat()
        with self.conn:
            self.conn.execute("DELETE FROM alert_lock WHERE acquired_at < ?", (cutoff,))
            cur = self.conn.execute("INSERT OR IGNORE INTO alert_lock (id, holder, acquired_at) VALUES (1, ?, ?)",
                                    (holder, utc_now_iso()))
        return cur.rowcount == 1

    def release_alert_lock(self, holder: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM alert_lock WHERE id = 1 AND holder = ?", (holder,))

    # ---------- weekly reports ----------
    def acquire_job_lock(self, name: str, holder: str, stale_after_s: int = 1800) -> bool:
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_after_s)).replace(microsecond=0).isoformat()
        with self.conn:
            self.conn.execute("DELETE FROM job_locks WHERE name = ? AND acquired_at < ?", (name, cutoff))
            cur = self.conn.execute("INSERT OR IGNORE INTO job_locks (name, holder, acquired_at) VALUES (?, ?, ?)",
                                    (name, holder, utc_now_iso()))
        return cur.rowcount == 1

    def release_job_lock(self, name: str, holder: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM job_locks WHERE name = ? AND holder = ?", (name, holder))

    def start_report_run(self, trigger: str, status: str = "running", message: str = "") -> int:
        now = utc_now_iso()
        cur = self.conn.execute("INSERT INTO report_runs (started_at, finished_at, trigger, status, message)"
                                " VALUES (?,?,?,?,?)", (now, None if status == "running" else now, trigger, status, message))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_report_run(self, run_id: int, status: str, week_end: str | None = None, message: str = "") -> None:
        self.conn.execute("UPDATE report_runs SET finished_at = ?, status = ?, week_end = ?, message = ? WHERE id = ?",
                          (utc_now_iso(), status, week_end, message[:2000], int(run_id)))
        self.conn.commit()

    def report_runs(self, limit: int = 20) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM report_runs ORDER BY id DESC LIMIT ?", self.conn, params=(int(limit),))

    def save_weekly_report(self, week_end: str, week_start: str, status: str, path: str, ai_used: bool,
                           metrics: dict, message: str = "") -> None:
        import json
        self.conn.execute(
            "INSERT INTO weekly_reports (week_end, week_start, generated_at, status, path, ai_used, metrics, message)"
            " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(week_end) DO UPDATE SET week_start = excluded.week_start,"
            " generated_at = excluded.generated_at, status = excluded.status, path = excluded.path,"
            " ai_used = excluded.ai_used, metrics = excluded.metrics, message = excluded.message",
            (week_end, week_start, utc_now_iso(), status, path, int(bool(ai_used)),
             json.dumps(metrics, default=str), message[:2000]))
        self.conn.commit()

    def weekly_reports(self) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM weekly_reports ORDER BY week_end DESC", self.conn)

    def weekly_report(self, week_end: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM weekly_reports WHERE week_end = ?", (week_end,)).fetchone()
        return dict(row) if row else None

    def previous_weekly_report(self, before: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM weekly_reports WHERE week_end < ? ORDER BY week_end DESC LIMIT 1",
                                (before,)).fetchone()
        return dict(row) if row else None

    # ---------- conditional trading instructions (logic and rules: nepse/trading_agent.py) ----------
    def _instr_event(self, instruction_id: str, event: str, from_status, to_status: str, now: str,
                     actor: str, details: dict) -> None:
        self.conn.execute(
            "INSERT INTO instruction_events (instruction_id, at, event, from_status, to_status, actor, details)"
            " VALUES (?,?,?,?,?,?,?)",
            (instruction_id, now, event, from_status, to_status, actor, json.dumps(details, default=str)))

    def insert_instruction(self, fields: dict, source_text: str, parsed_by: str, ai_raw: str | None,
                           now: str, details: dict) -> str:
        """New draft + its 'created' event in one transaction. Returns the new unique id."""
        for _ in range(20):
            new_id = "TI-" + secrets.token_hex(4).upper()
            if self.conn.execute("SELECT 1 FROM trade_instructions WHERE id = ?", (new_id,)).fetchone() is None:
                break
        else:  # pragma: no cover - 4 billion ids
            raise RuntimeError("could not allocate an instruction id")
        cols = list(INSTRUCTION_COLUMNS[:8])
        with self.conn:
            self.conn.execute(
                f"INSERT INTO trade_instructions (id, status, {', '.join(cols)}, source_text, parsed_by, ai_raw,"
                " created_at, updated_at, status_at) VALUES (?, 'draft', " + ", ".join("?" * len(cols))
                + ", ?, ?, ?, ?, ?, ?)",
                (new_id, *[fields.get(c) for c in cols], source_text or "", parsed_by, ai_raw, now, now, now))
            self._instr_event(new_id, "created", None, "draft", now, "user", details)
        return new_id

    def update_instruction(self, instruction_id: str, expected_status: str, new_status: str, changes: dict,
                           event: str, now: str, details: dict, actor: str = "user") -> bool:
        """Compare-and-set: applies only if the row still has `expected_status`, and writes the audit event
        in the same transaction. Returns False if the row changed meanwhile (nothing written)."""
        bad = set(changes) - set(INSTRUCTION_COLUMNS)
        if bad:
            raise ValueError(f"not an instruction column: {sorted(bad)}")
        sets = [f"{c} = ?" for c in changes] + ["status = ?", "updated_at = ?"]
        vals = [*changes.values(), new_status, now]
        if new_status != expected_status:
            sets.append("status_at = ?")
            vals.append(now)
        with self.conn:
            cur = self.conn.execute(f"UPDATE trade_instructions SET {', '.join(sets)} WHERE id = ? AND status = ?",
                                    (*vals, instruction_id, expected_status))
            if cur.rowcount != 1:
                return False
            self._instr_event(instruction_id, event, expected_status, new_status, now, actor, details)
        return True

    def instruction(self, instruction_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM trade_instructions WHERE id = ?", (instruction_id,)).fetchone()
        return dict(row) if row else None

    def instructions(self, statuses: list[str] | None = None) -> pd.DataFrame:
        sql, params = "SELECT * FROM trade_instructions", []
        if statuses:
            sql += f" WHERE status IN ({', '.join('?' * len(statuses))})"
            params = list(statuses)
        df = pd.read_sql_query(sql + " ORDER BY created_at DESC, id", self.conn, params=params)
        if not df.empty:   # whole units stay ints ("all" rows keep None, not NaN)
            df["quantity"] = df["quantity"].astype(object).where(df["quantity"].notna(), None)
            df["quantity"] = [int(q) if q is not None else None for q in df["quantity"]]
        return df

    def instruction_events(self, instruction_id: str | None = None) -> pd.DataFrame:
        sql, params = "SELECT * FROM instruction_events", ()
        if instruction_id:
            sql, params = sql + " WHERE instruction_id = ?", (instruction_id,)
        return pd.read_sql_query(sql + " ORDER BY id", self.conn, params=params)

    # ---------- Phase 2 monitoring (rules: nepse/monitor.py) ----------
    def record_trigger(self, instruction_id: str, version: int, t: dict, now: str, details: dict) -> int | None:
        """Active -> triggered + one trigger row + the audit event, in ONE transaction, and only if the row is
        still active with exactly this confirmed version (so an edit, pause or cancel in between wins, and a
        second trigger for the same version is impossible). Returns the trigger id, or None."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE trade_instructions SET status = 'triggered', updated_at = ?, status_at = ?"
                " WHERE id = ? AND status = 'active' AND version = ? AND confirmed_version = ?",
                (now, now, instruction_id, version, version))
            if cur.rowcount != 1:
                return None
            cols = ["instruction_id", "instruction_version", "detected_at", "symbol", "side", "qty_mode", "quantity",
                    "operator", "target_price", "market_price", "market_date", "price_source", "downloaded_at",
                    "simulated", "conflict", "conflict_with", "run_id"]
            vals = {"simulated": 0, "conflict": 0, **t, "instruction_id": instruction_id,
                    "instruction_version": version, "detected_at": now}
            cur = self.conn.execute(f"INSERT INTO instruction_triggers ({', '.join(cols)}) VALUES "
                                    f"({', '.join('?' * len(cols))})", [vals.get(c) for c in cols])
            self._instr_event(instruction_id, "triggered", "active", "triggered", now, "system", details)
        return int(cur.lastrowid)

    def mark_triggers_notified(self, ids) -> None:
        ids = [int(i) for i in ids]
        if ids:
            self.conn.execute(f"UPDATE instruction_triggers SET notified = 1 WHERE id IN ({', '.join('?' * len(ids))})", ids)
            self.conn.commit()

    def triggers(self, limit: int = 500) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM instruction_triggers ORDER BY id DESC LIMIT ?", self.conn,
                                 params=(limit,))

    def upsert_monitor(self, row: dict) -> None:
        cols = ["instruction_id", "version", "baseline_price", "baseline_market_date", "last_checked_at",
                "last_state", "last_reason", "last_price", "last_market_date", "last_downloaded_at", "last_source"]
        self.conn.execute(
            f"INSERT INTO instruction_monitor ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
            " ON CONFLICT(instruction_id) DO UPDATE SET "
            + ", ".join(f"{c} = excluded.{c}" for c in cols[1:]), [row.get(c) for c in cols])
        self.conn.commit()

    def monitor_state(self) -> dict[str, dict]:
        return {r["instruction_id"]: dict(r) for r in self.conn.execute("SELECT * FROM instruction_monitor")}

    def start_monitor_run(self, trigger: str, now: str, status: str = "running", message: str = "") -> int:
        cur = self.conn.execute("INSERT INTO monitor_runs (started_at, trigger, status, message) VALUES (?,?,?,?)",
                                (now, trigger, status, message))
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_monitor_run(self, run_id: int, now: str, status: str, **fields) -> None:
        allowed = {"checked", "triggered", "expired", "refreshed", "market_date", "price_source", "message"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        sets = ", ".join(["finished_at = ?", "status = ?"] + [f"{k} = ?" for k in fields])
        self.conn.execute(f"UPDATE monitor_runs SET {sets} WHERE id = ?", (now, status, *fields.values(), run_id))
        self.conn.commit()

    def monitor_runs(self, limit: int = 50) -> pd.DataFrame:
        return pd.read_sql_query("SELECT * FROM monitor_runs ORDER BY id DESC LIMIT ?", self.conn, params=(limit,))

    def last_monitor_run(self, status: str | None = None, trigger: str | None = None) -> dict | None:
        sql, params = "SELECT * FROM monitor_runs WHERE 1 = 1", []
        if status:
            sql, params = sql + " AND status = ?", params + [status]
        if trigger:
            sql, params = sql + " AND trigger = ?", params + [trigger]
        row = self.conn.execute(sql + " ORDER BY id DESC LIMIT 1", params).fetchone()
        return dict(row) if row else None

    def history(self, symbol: str) -> pd.DataFrame:
        df = pd.read_sql_query(
            "SELECT date, open, high, low, close, volume, source, fetched_at FROM price_history"
            " WHERE symbol = ? ORDER BY date", self.conn, params=(symbol.upper(),))
        if not df.empty:
            df["date"] = pd.to_datetime(df["date"])
        return df


def _f(x):
    try:
        if x is None or pd.isna(x):
            return None
        return float(x)
    except (TypeError, ValueError):
        return None
