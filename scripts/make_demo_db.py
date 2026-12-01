"""Build an isolated demo database for presentations: data/demo.db (git-ignored).

    python scripts/make_demo_db.py                 # copy saved market data from data/portfolio.db
    python scripts/make_demo_db.py --from other.db # or from another database
    $env:NEPSE_DB_PATH = "data/demo.db"; streamlit run app.py

What goes in:
- the made-up SAMPLE trades from sample_data/sample_transactions.csv (12 rows, marked SAMPLE);
- market data that was really downloaded earlier (price snapshots, daily price history, sectors,
  news articles and their saved sentiment results) copied from the source database, if it exists.
  Nothing is generated or estimated: with no source database the demo simply has no prices until
  you click Refresh prices.
What never goes in: your own transactions, watchlist or settings.
Automatic price download is switched off in the demo so it opens instantly, even offline.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nepse.db import PortfolioDB  # noqa: E402

MARKET_TABLES = ("price_snapshots", "price_history", "symbols", "news_articles")


def build(target: Path, source: Path | None) -> dict:
    if target.exists():
        target.unlink()
    db = PortfolioDB(target)                     # creates the current schema
    db.set_setting("database_kind", "demo")      # scheduled (production) mode refuses it
    db.set_setting("auto_refresh", "0")
    copied = {}
    if source and source.exists():
        db.conn.execute("ATTACH DATABASE ? AS src", (str(source),))
        for t in MARKET_TABLES:
            cols = [r[1] for r in db.conn.execute(f"PRAGMA main.table_info({t})")]
            src_cols = {r[1] for r in db.conn.execute(f"PRAGMA src.table_info({t})")}
            keep = ", ".join(c for c in cols if c in src_cols)
            db.conn.execute(f"INSERT OR REPLACE INTO main.{t} ({keep}) SELECT {keep} FROM src.{t}")
            copied[t] = db.conn.execute(f"SELECT COUNT(*) FROM main.{t}").fetchone()[0]
        # saved news sentiment / daily summaries only (no other AI results)
        db.conn.execute("INSERT OR REPLACE INTO main.ai_cache SELECT * FROM src.ai_cache "
                        "WHERE cache_key LIKE 'news:%' OR cache_key LIKE 'newsday:%'")
        copied["ai_cache (news only)"] = db.conn.execute("SELECT COUNT(*) FROM main.ai_cache").fetchone()[0]
        db.conn.commit()
        db.conn.execute("DETACH DATABASE src")
    tx = pd.read_csv(ROOT / "sample_data" / "sample_transactions.csv")
    for r in tx.itertuples(index=False):
        notes = "" if pd.isna(r.notes) else str(r.notes)
        if r.side == "DIVIDEND":
            db.add_dividend(str(r.trade_date), r.symbol, float(r.amount), notes)
        else:
            db.add_transaction(str(r.trade_date), r.symbol, r.side, float(r.units), float(r.price),
                               float(r.fees or 0), notes)
        if isinstance(r.sector, str) and r.sector:
            db.set_sector(r.symbol, r.sector)
    copied["sample transactions"] = len(tx)
    return copied


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="source", default=str(ROOT / "data" / "portfolio.db"))
    ap.add_argument("--to", dest="target", default=str(ROOT / "data" / "demo.db"))
    a = ap.parse_args()
    for k, v in build(Path(a.target), Path(a.source)).items():
        print(f"{k}: {v}")
    print(f"Demo database ready: {a.target}")
