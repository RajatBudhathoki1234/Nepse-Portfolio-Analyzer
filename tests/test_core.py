"""Tests for the parts that must be right: the money math and the price parsing.

Run:  python -m pytest -q
The HTML fixtures mimic the ShareSansar / MeroLagani page layouts; they are test data only,
the app never uses them as prices.
"""
from pathlib import Path

import pandas as pd
import pytest

from nepse import market, portfolio, risk
from nepse.db import PortfolioDB

FIX = Path(__file__).parent / "fixtures"


def tx_frame(rows):
    return pd.DataFrame(rows, columns=["id", "trade_date", "symbol", "side", "units", "price", "fees"])


# ------------------------------------------------------------ FIFO math (checked by hand)
HAND_CHECK = tx_frame([
    (1, "2025-01-10", "NABIL", "BUY", 100, 500, 200),    # cost 50,200
    (2, "2025-03-05", "NABIL", "BUY", 50, 560, 120),     # cost 28,120
    (3, "2025-06-01", "NABIL", "BONUS", 15, 0, 0),       # cost 0
    (4, "2025-09-15", "NABIL", "SELL", 120, 600, 300),   # proceeds 71,700
])


def test_fifo_realized_pl_matches_hand_calculation():
    res = portfolio.compute_positions(HAND_CHECK)
    r = res.realized.iloc[0]
    # FIFO: 100 units from lot 1 (50,200) + 20 of 50 units from lot 2 (28,120 * 20/50 = 11,248)
    assert r["cost_basis"] == pytest.approx(61_448)
    assert r["proceeds"] == pytest.approx(71_700)
    assert r["realized_pl"] == pytest.approx(10_252)


def test_remaining_holding_and_unrealized():
    res = portfolio.compute_positions(HAND_CHECK)
    h = res.holdings.iloc[0]
    assert h["units"] == pytest.approx(45)              # 30 left from lot 2 + 15 bonus
    assert h["cost_basis"] == pytest.approx(16_872)     # 28,120 - 11,248
    assert h["avg_cost"] == pytest.approx(16_872 / 45)
    prices = pd.DataFrame({"symbol": ["NABIL"], "ltp": [550.0], "prev_close": [540.0]})
    v = portfolio.value_holdings(res.holdings, prices, {"NABIL": "Commercial Banks"})
    assert v.loc[0, "market_value"] == pytest.approx(24_750)
    assert v.loc[0, "unrealized_pl"] == pytest.approx(7_878)
    assert v.loc[0, "day_change"] == pytest.approx(450)
    s = portfolio.summarize(v, res.realized)
    assert s["total_pl"] == pytest.approx(7_878 + 10_252)


def test_oversell_is_rejected_not_silently_accepted():
    tx = tx_frame([(1, "2025-01-01", "NTC", "BUY", 10, 900, 0),
                   (2, "2025-02-01", "NTC", "SELL", 25, 950, 0)])
    res = portfolio.compute_positions(tx)
    assert res.realized.empty
    assert res.holdings.iloc[0]["units"] == 10
    assert "only 10 units held" in res.errors[0]


def test_missing_price_is_not_guessed():
    res = portfolio.compute_positions(tx_frame([(1, "2025-01-01", "XYZ", "BUY", 10, 100, 0)]))
    v = portfolio.value_holdings(res.holdings, pd.DataFrame(columns=["symbol", "ltp", "prev_close"]))
    assert pd.isna(v.loc[0, "market_value"])
    s = portfolio.summarize(v, res.realized)
    assert s["unpriced_symbols"] == ["XYZ"]
    assert s["market_value"] == 0


# ------------------------------------------------------------ parsing
def test_parse_sharesansar_fixture():
    prices, as_of = market.parse_sharesansar((FIX / "sharesansar.html").read_text())
    assert as_of == "2026-11-25"
    adbl = prices.set_index("symbol").loc["ADBL"]
    assert adbl["ltp"] == 342.00
    assert adbl["prev_close"] == 343.00
    assert adbl["high_52w"] == 360.00
    assert len(prices) == 24


def test_parse_merolagani_fixture():
    prices, as_of = market.parse_merolagani((FIX / "merolagani.html").read_text())
    assert as_of == "2026-11-24 15:00:00"
    assert prices.set_index("symbol").loc["ADBLD83", "ltp"] == 1025.00


def test_page_without_table_raises():
    with pytest.raises(market.MarketDataError):
        market.parse_sharesansar("<html><body>Maintenance</body></html>")


def test_parse_history_json():
    payload = {"t": [1762116238, 1762202698], "o": [491.52, 490.48], "h": [491.52, 492.38],
               "l": [483.81, 485.81], "c": [486.76, 488.67], "v": [33330.0, 32079.0], "s": "ok"}
    df = market.parse_history_json(payload)
    assert list(df["close"]) == [486.76, 488.67]
    assert market.parse_history_json({"s": "no_data"}).empty


# ------------------------------------------------------------ database
def test_db_roundtrip_and_latest_snapshot():
    db = PortfolioDB(":memory:")
    db.add_transaction("2025-01-10", "nabil", "buy", 10, 500, 5)
    db.set_sector("NABIL", "Commercial Banks")
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [500.0]}), "ShareSansar", "2026-11-24")
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [510.0]}), "ShareSansar", "2026-11-25")
    tx = db.transactions()
    assert tx.loc[0, "symbol"] == "NABIL" and tx.loc[0, "side"] == "BUY"
    latest = db.latest_prices()
    assert latest.loc[0, "ltp"] == 510.0 and latest.loc[0, "market_as_of"] == "2026-11-25"
    assert db.sectors()["NABIL"] == "Commercial Banks"


# ------------------------------------------------------------ risk rules
def test_risk_flags_concentration():
    valued = pd.DataFrame({
        "symbol": ["NABIL", "NICA", "UPPER"], "sector": ["Banks", "Banks", "Hydro"],
        "market_value": [70_000.0, 20_000.0, 10_000.0], "unrealized_pct": [5.0, -25.0, 2.0],
    })
    out = risk.assess(valued)
    text = " ".join(out["flags"])
    assert "NABIL is 70.0%" in text                # single-stock rule
    assert "Banks sector is 90.0%" in text          # sector rule
    assert "Only 3 priced holdings" in text         # diversification rule
    assert "NICA is down -25.0%" in text            # loss rule
    assert out["level"] == "High"
