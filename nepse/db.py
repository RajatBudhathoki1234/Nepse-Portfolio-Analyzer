"""Local SQLite storage for transactions, sectors, price snapshots and price history."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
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
CREATE TABLE IF NOT EXISTS price_history (
    symbol      TEXT NOT NULL,
    date        TEXT NOT NULL,
    open        REAL, high REAL, low REAL, close REAL NOT NULL, volume REAL,
    source      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (symbol, date)
);
"""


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
        self.conn.executescript(SCHEMA)
        self.conn.commit()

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
