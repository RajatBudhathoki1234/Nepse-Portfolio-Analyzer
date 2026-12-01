"""Holdings table columns + Grand Total, checked against numbers worked out by hand.

Sale date 30 Nov 2026 -> rate period "From 22 Sep 2026": short term 5%, long term 3.75%.
Fees (nepse/fees.py): commission 0.36% up to Rs. 50,000, 0.33% up to Rs. 5,00,000, min Rs. 10;
SEBON 0.015%; DP Rs. 25.

AAA 100 @ 500 bought 10 Jan 2025 (long term), LTP 600, prev 590, dividends Rs. 500
    value 60,000; prev value 59,000; day +1,000 (+1.6949%); unrealized +10,000 (+20%)
    charges 198 + 9 + 25 = 232.00; proceeds 59,768; gain 9,768 x 3.75% = 366.30
    net liquidation 60,000 - 232 - 366.30 = 59,401.70; total return 10,500 (+21%)
BBB 50 @ 200 bought 1 Jun 2026 (short), LTP 180, prev 182 -> loss: CGT 0
    value 9,000; prev 9,100; day -100; charges 32.40 + 1.35 + 25 = 58.75; net 8,941.25
CCC 10 @ 100 bought 1 Oct 2026 (short), LTP 220, NO previous close
    value 2,200; charges 10 (minimum) + 0.33 + 25 = 35.33; gain 2,164.67 - 1,000 = 1,164.67
    x 5% = 58.2335 -> 58.23; net 2,200 - 35.33 - 58.23 = 2,106.44
DDD 5 @ 100, no price at all -> every price-based figure blank, left out of those totals

Totals: cost 61,500 (all) ; value 71,200 ; priced cost 61,000 ; unrealized 10,200 (16.7213%)
        prev value 68,100 (AAA + BBB) ; day +900 (1.3216%) ; dividends 500 ; total return 10,700 (17.5410%)
        charges 326.08 ; CGT 424.53 ; net liquidation 70,449.39
"""
import pandas as pd
import pytest

from nepse import portfolio
from nepse.db import PortfolioDB


def _table():
    db = PortfolioDB(":memory:")
    db.add_transaction("2025-01-10", "AAA", "BUY", 100, 500, 0)
    db.add_transaction("2026-06-01", "BBB", "BUY", 50, 200, 0)
    db.add_transaction("2026-10-01", "CCC", "BUY", 10, 100, 0)
    db.add_transaction("2026-10-02", "DDD", "BUY", 5, 100, 0)
    db.add_dividend("2025-08-01", "AAA", 500)
    db.set_sector("AAA", "Commercial Banks")
    res = portfolio.compute_positions(db.transactions())
    prices = pd.DataFrame({"symbol": ["AAA", "BBB", "CCC"], "ltp": [600.0, 180.0, 220.0],
                           "prev_close": [590.0, 182.0, None]})
    valued = portfolio.value_holdings(res.holdings, prices, db.sectors(), res.dividends)
    rows, total = portfolio.holdings_table(valued, res.lots, "2026-11-30")
    return rows.set_index("symbol"), total


def test_per_stock_columns_hand_checked():
    t, _ = _table()
    a = t.loc["AAA"]
    assert (a["prev_value"], a["market_value"], a["day_change"]) == (59_000, 60_000, 1_000)
    assert a["day_pct"] == pytest.approx(1.6949, abs=1e-4)
    assert a["sell_charges"] == pytest.approx(232.00) and a["est_cgt"] == pytest.approx(366.30)
    assert a["net_liquidation"] == pytest.approx(59_401.70)
    assert a["total_return"] == 10_500 and a["total_return_pct"] == pytest.approx(21.0)
    assert a["weight_pct"] == pytest.approx(60_000 / 71_200 * 100)
    b = t.loc["BBB"]
    assert b["day_change"] == -100 and b["est_cgt"] == 0
    assert b["sell_charges"] == pytest.approx(58.75) and b["net_liquidation"] == pytest.approx(8_941.25)
    c = t.loc["CCC"]
    assert pd.isna(c["prev_value"]) and pd.isna(c["day_change"]) and pd.isna(c["day_pct"])
    assert c["sell_charges"] == pytest.approx(35.33) and c["est_cgt"] == pytest.approx(58.23)
    assert c["net_liquidation"] == pytest.approx(2_106.44)


def test_unpriced_stock_is_blank_never_guessed():
    t, total = _table()
    d = t.loc["DDD"]
    for col in ("ltp", "market_value", "day_change", "unrealized_pl", "total_return", "sell_charges",
                "est_cgt", "net_liquidation", "weight_pct"):
        assert pd.isna(d[col]), col
    assert d["cost_basis"] == 500 and total["unpriced"] == ["DDD"] and total["no_prev_close"] == ["CCC"]


def test_grand_total_uses_portfolio_formulas():
    _, tot = _table()
    assert tot["cost_basis"] == 61_500 and tot["priced_cost"] == 61_000
    assert tot["market_value"] == 71_200 and tot["unrealized_pl"] == 10_200
    assert tot["unrealized_pct"] == pytest.approx(16.7213, abs=1e-4)           # not 20 - 10 + 120
    assert tot["prev_value"] == 68_100 and tot["day_change"] == 900
    assert tot["day_pct"] == pytest.approx(1.3216, abs=1e-4)                  # not 1.69 + (-1.10)
    assert tot["dividends"] == 500 and tot["total_return"] == 10_700
    assert tot["total_return_pct"] == pytest.approx(17.5410, abs=1e-4)
    assert tot["weight_pct"] == 100
    assert tot["sell_charges"] == pytest.approx(326.08) and tot["est_cgt"] == pytest.approx(424.53)
    assert tot["net_liquidation"] == pytest.approx(70_449.39)


def test_settings_override_and_mixed_lots_are_netted_within_the_stock():
    # EEE: 10 @ 100 on 2025-01-01 (long, gain) + 10 @ 300 on 2026-11-01 (short, loss); LTP 250
    db = PortfolioDB(":memory:")
    db.add_transaction("2025-01-01", "EEE", "BUY", 10, 100, 0)
    db.add_transaction("2026-11-01", "EEE", "BUY", 10, 300, 0)
    res = portfolio.compute_positions(db.transactions())
    valued = portfolio.value_holdings(res.holdings, pd.DataFrame({"symbol": ["EEE"], "ltp": [250.0],
                                                                  "prev_close": [250.0]}), {}, res.dividends)
    rows, tot = portfolio.holdings_table(valued, res.lots, "2026-11-30", rates={"long_term": 0.10})
    r = rows.iloc[0]
    # 5,000: commission 18 + SEBON 0.75 + DP 25 = 43.75; proceeds 4,956.25, 2,478.125 per lot
    # long +1,478.125, short -521.875 -> net 956.25 all long-term at the 10% override = 95.625 -> 95.62 (exact half, rounded half-to-even like every CGT figure)
    assert r["sell_charges"] == pytest.approx(43.75)
    assert r["est_cgt"] == pytest.approx(95.62)
    assert tot["day_change"] == 0 and tot["day_pct"] == 0


def test_no_holdings_gives_empty_table():
    rows, tot = portfolio.holdings_table(pd.DataFrame(), None, "2026-11-30")
    assert rows.empty and tot == {}
