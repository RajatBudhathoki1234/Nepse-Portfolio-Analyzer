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


# ------------------------------------------------------------ cash dividends (checked by hand)
def with_amount(rows):
    return pd.DataFrame(rows, columns=["id", "trade_date", "symbol", "side", "units", "price",
                                       "fees", "amount"])


# 2025-07-20: 165 NABIL units held (100 + 50 + 15 bonus) x Rs. 10 per share = Rs. 1,650 credited
HAND_CHECK_DIV = pd.concat([
    HAND_CHECK.assign(amount=None),
    with_amount([(5, "2025-07-20", "NABIL", "DIVIDEND", 0, 0, 0, 1_650)]),
], ignore_index=True)


def test_dividend_does_not_change_units_or_cost_and_adds_to_total_pl():
    res = portfolio.compute_positions(HAND_CHECK_DIV)
    assert res.errors == []
    h = res.holdings.iloc[0]
    assert h["units"] == pytest.approx(45)
    assert h["cost_basis"] == pytest.approx(16_872)
    assert h["avg_cost"] == pytest.approx(16_872 / 45)
    assert res.realized.iloc[0]["realized_pl"] == pytest.approx(10_252)
    assert res.dividends["amount"].sum() == pytest.approx(1_650)

    prices = pd.DataFrame({"symbol": ["NABIL"], "ltp": [550.0], "prev_close": [540.0]})
    v = portfolio.value_holdings(res.holdings, prices, {}, res.dividends)
    assert v.loc[0, "dividends"] == pytest.approx(1_650)
    assert v.loc[0, "unrealized_pl"] == pytest.approx(7_878)       # unchanged by the dividend
    s = portfolio.summarize(v, res.realized, res.dividends)
    assert s["dividends_received"] == pytest.approx(1_650)
    assert s["total_pl"] == pytest.approx(19_780)                  # 7,878 + 10,252 + 1,650


def test_dividend_on_fully_sold_stock_still_counts():
    # NTC: buy 10 x 900 = 9,000; sell 10 x 950 = 9,500 -> realized +500; dividend Rs. 95
    tx = with_amount([(1, "2025-01-01", "NTC", "BUY", 10, 900, 0, None),
                      (2, "2025-03-01", "NTC", "DIVIDEND", 0, 0, 0, 95),
                      (3, "2025-05-01", "NTC", "SELL", 10, 950, 0, None)])
    res = portfolio.compute_positions(tx)
    assert res.holdings.empty
    v = portfolio.value_holdings(res.holdings, pd.DataFrame(columns=["symbol", "ltp", "prev_close"]))
    s = portfolio.summarize(v, res.realized, res.dividends)
    assert s["realized_pl"] == pytest.approx(500)
    assert s["dividends_received"] == pytest.approx(95)
    assert s["total_pl"] == pytest.approx(595)


def test_dividend_with_no_units_held_is_counted_but_flagged():
    res = portfolio.compute_positions(with_amount([(1, "2025-01-01", "XYZ", "DIVIDEND", 0, 0, 0, 50)]))
    assert res.dividends["amount"].sum() == 50
    assert "no units held" in res.errors[0]


def test_db_dividend_roundtrip():
    db = PortfolioDB(":memory:")
    db.add_transaction("2025-01-10", "NABIL", "BUY", 10, 500, 5)
    db.add_dividend("2025-06-01", "nabil", 95.0, "after tax")
    tx = db.transactions()
    d = tx[tx["side"] == "DIVIDEND"].iloc[0]
    assert d["symbol"] == "NABIL" and d["amount"] == 95.0 and d["units"] == 0
    assert pd.isna(tx[tx["side"] == "BUY"].iloc[0]["amount"])
    res = portfolio.compute_positions(tx)
    assert res.holdings.iloc[0]["units"] == 10 and res.holdings.iloc[0]["cost_basis"] == 5_005
    with pytest.raises(ValueError):
        db.add_dividend("2025-06-01", "NABIL", 0)
    with pytest.raises(ValueError):
        db.add_transaction("2025-06-01", "NABIL", "DIVIDEND", 1, 95)


OLD_TX_SCHEMA = """
CREATE TABLE transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, trade_date TEXT NOT NULL, symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY','SELL','BONUS')),
    units REAL NOT NULL CHECK (units > 0), price REAL NOT NULL CHECK (price >= 0),
    fees REAL NOT NULL DEFAULT 0 CHECK (fees >= 0), notes TEXT DEFAULT '', created_at TEXT NOT NULL);
"""


def test_old_database_is_backed_up_and_migrated(tmp_path):
    import sqlite3
    path = tmp_path / "portfolio.db"
    con = sqlite3.connect(path)
    con.executescript(OLD_TX_SCHEMA)
    con.execute("INSERT INTO transactions VALUES (7, '2025-01-10', 'NABIL', 'BUY', 10, 500, 5, 'x', 'now')")
    con.commit()
    con.close()

    db = PortfolioDB(path)
    assert (tmp_path / "portfolio.db.bak").exists()
    tx = db.transactions()
    assert tx.loc[0, "id"] == 7 and tx.loc[0, "notes"] == "x"
    db.add_dividend("2025-06-01", "NABIL", 95)
    assert db.add_transaction("2025-07-01", "NABIL", "BUY", 1, 500) > 7   # ids keep counting up
    db.conn.close()
    assert len(PortfolioDB(path).transactions()) == 3                      # reopen: no re-migration


def test_ai_payload_includes_dividends():
    from nepse import ai
    res = portfolio.compute_positions(HAND_CHECK_DIV)
    prices = pd.DataFrame({"symbol": ["NABIL"], "ltp": [550.0], "prev_close": [540.0]})
    v = portfolio.value_holdings(res.holdings, prices, {}, res.dividends)
    s = portfolio.summarize(v, res.realized, res.dividends)
    p = ai.build_payload(s, v, res.realized, {}, {}, {}, res.dividends)
    assert p["summary"]["dividends_received"] == 1_650
    assert p["dividends_by_symbol"] == {"NABIL": 1_650}
    assert p["holdings"][0]["dividends"] == 1_650


def test_sample_csv_dividends_are_valid():
    sample = pd.read_csv(Path(__file__).parent.parent / "sample_data" / "sample_transactions.csv")
    res = portfolio.compute_positions(sample.reset_index().rename(columns={"index": "id"}))
    assert res.errors == []
    assert res.dividends["amount"].sum() == pytest.approx(1_045 + 380)


# ------------------------------------------------------------ Rs. formatting (checked by hand)
@pytest.mark.parametrize("value, decimals, sign, expected", [
    (999, 0, False, "Rs. 999"),
    (1_000, 0, False, "Rs. 1,000"),
    (1_00_000, 0, False, "Rs. 1,00,000"),               # one lakh, not 100,000
    (12_34_567, 0, False, "Rs. 12,34,567"),
    (1_23_45_678.9, 2, False, "Rs. 1,23,45,678.90"),    # one crore and more
    (-24_750, 0, False, "-Rs. 24,750"),
    (19_780, 0, True, "+Rs. 19,780"),
    (0, 0, True, "Rs. 0"),
    (-0.4, 0, True, "Rs. 0"),                           # rounds to zero: no stray minus
    (float("nan"), 0, False, "—"),
    (None, 0, False, "—"),
])
def test_npr_uses_nepali_digit_grouping(value, decimals, sign, expected):
    from nepse.formatting import npr
    assert npr(value, decimals, sign=sign) == expected


def test_pct_and_units_formatting():
    from nepse.formatting import fmt_units, pct
    assert pct(6.0606) == "+6.06%" and pct(-25) == "-25.00%" and pct(None) == "—"
    assert fmt_units(150) == "150" and fmt_units(1_25_000) == "1,25,000"
    assert fmt_units(0) == "—" and fmt_units(2.5) == "2.5"


# ------------------------------------------------------------ trade fees (checked by hand)
@pytest.mark.parametrize("amount, rate, commission, sebon, total", [
    (50_000, 0.0036, 180.00, 7.50, 212.50),          # 100 x 500, top of the first slab
    (1_20_000, 0.0033, 396.00, 18.00, 439.00),       # 200 x 600
    (200, 0.0036, 10.00, 0.03, 35.03),               # 0.72 commission -> Rs. 10 minimum
    (25_00_000, 0.0027, 6_750.00, 375.00, 7_150.00),  # 25 lakh, fourth slab
])
def test_trade_fees_match_hand_calculation(amount, rate, commission, sebon, total):
    from nepse import fees
    f = fees.trade_fees(amount)
    assert f.commission_rate == rate
    assert f.commission == pytest.approx(commission)
    assert f.sebon_fee == pytest.approx(sebon)
    assert f.dp_charge == 25
    assert f.total == pytest.approx(total)


def test_trade_fees_reject_zero_amount():
    from nepse import fees
    with pytest.raises(ValueError):
        fees.trade_fees(0)


# ------------------------------------------------------------ CGT estimate (checked by hand)
def test_cgt_estimate_splits_lots_by_holding_period():
    tx = tx_frame([(1, "2024-01-01", "NABIL", "BUY", 100, 500, 0),    # held 609 days -> long term
                   (2, "2025-06-01", "NABIL", "BUY", 100, 600, 0),    # held 92 days  -> short term
                   (3, "2025-09-01", "NABIL", "SELL", 150, 700, 0)])  # proceeds 1,05,000
    r = portfolio.compute_positions(tx).realized.iloc[0]
    assert r["gain_long"] == pytest.approx(20_000)    # 100 x 700 - 50,000
    assert r["gain_short"] == pytest.approx(5_000)    # 50 x 700 - 50 x 600
    assert r["realized_pl"] == pytest.approx(25_000)
    assert r["est_cgt"] == pytest.approx(1_375)       # 20,000 x 5% + 5,000 x 7.5%


def test_cgt_estimate_ignores_the_losing_part():
    tx = tx_frame([(1, "2023-01-01", "NTC", "BUY", 10, 100, 0),       # long, gain +1,000
                   (2, "2025-06-01", "NTC", "BUY", 10, 300, 0),       # short, loss -1,000
                   (3, "2025-09-01", "NTC", "SELL", 20, 200, 0)])
    r = portfolio.compute_positions(tx).realized.iloc[0]
    assert r["realized_pl"] == pytest.approx(0)
    assert r["est_cgt"] == pytest.approx(50)          # 1,000 x 5%; the loss pays nothing


def test_cgt_on_hand_check_example_and_summary():
    res = portfolio.compute_positions(HAND_CHECK)
    r = res.realized.iloc[0]
    assert r["gain_short"] + r["gain_long"] == pytest.approx(r["realized_pl"])
    assert r["est_cgt"] == pytest.approx(768.90)       # all short term: 10,252 x 7.5%
    v = portfolio.value_holdings(res.holdings, pd.DataFrame({"symbol": ["NABIL"], "ltp": [550.0],
                                                             "prev_close": [540.0]}))
    s = portfolio.summarize(v, res.realized)
    assert s["estimated_cgt"] == pytest.approx(768.90)
    assert s["realized_pl_after_est_cgt"] == pytest.approx(10_252 - 768.90)
    assert s["total_pl"] == pytest.approx(7_878 + 10_252)   # the estimate is never subtracted


def test_long_term_boundary():
    from nepse import tax
    assert not tax.is_long_term(365) and tax.is_long_term(366)


# ------------------------------------------------------------ MeroShare import
def test_parse_meroshare_history_fixture():
    from nepse import meroshare
    parsed = meroshare.parse_transaction_history(pd.read_csv(FIX / "meroshare_history.csv"))
    rows = parsed.rows
    assert list(zip(rows["symbol"], rows["side"], rows["kind"], rows["units"])) == [
        ("NABIL", "BUY", "secondary", 100), ("UPPER", "BUY", "ipo", 10),
        ("NABIL", "BONUS", "bonus", 10), ("NABIL", "SELL", "secondary", 30),
        ("NICA", "BUY", "rights", 25)]
    assert rows["price"].isna().all()                  # MeroShare has no prices: never guessed
    assert len(parsed.skipped) == 2                    # the merger and the ON-CR with no quantity
    assert "CA-Merger" in parsed.skipped[0]


def test_meroshare_rejects_other_files_and_marks_duplicates():
    from nepse import meroshare
    with pytest.raises(ValueError, match="MeroShare"):
        meroshare.parse_transaction_history(pd.DataFrame({"a": [1]}))
    rows = meroshare.parse_transaction_history(pd.read_csv(FIX / "meroshare_history.csv")).rows
    existing = tx_frame([(1, "2025-01-14", "NABIL", "BUY", 100, 500, 0)])
    assert meroshare.mark_duplicates(rows, existing).tolist() == [True, False, False, False, False]


def test_meroshare_rows_to_save_orders_prices_and_fees():
    from nepse import meroshare
    rows = meroshare.parse_transaction_history(pd.read_csv(FIX / "meroshare_history.csv")).rows
    with pytest.raises(ValueError):
        meroshare.rows_to_save(rows)                  # prices still blank -> refuses to save
    rows.loc[rows["side"] != "BONUS", "price"] = [500.0, 100.0, 600.0, 100.0]   # NABIL, UPPER, NABIL sell, NICA
    # same-day buy entered after a sell must still be saved first
    rows = pd.concat([rows, pd.DataFrame([{"trade_date": rows.loc[3, "trade_date"], "symbol": "NABIL",
                                           "side": "BUY", "kind": "secondary", "units": 5.0,
                                           "price": 590.0, "fees": 40.0, "notes": ""}])],
                     ignore_index=True)
    out = meroshare.rows_to_save(rows, auto_fees=True)
    sell_day = out[out["trade_date"] == "2025-10-16"]
    assert list(sell_day["side"]) == ["BUY", "SELL"]
    fees_by = {(r.symbol, r.side, r.units): r.fees for r in out.itertuples()}
    assert fees_by[("NABIL", "BUY", 100)] == pytest.approx(212.50)   # 50,000: 180 + 7.50 + 25
    assert fees_by[("NABIL", "SELL", 30)] == pytest.approx(92.50)    # 18,000: 64.80 + 2.70 + 25
    assert fees_by[("NABIL", "BUY", 5)] == 40.0                      # typed fees are kept
    assert fees_by[("UPPER", "BUY", 10)] == 0.0                      # IPO: no broker fees added
    assert out.loc[out["side"] == "BONUS", "price"].tolist() == [0.0]
    res = portfolio.compute_positions(out.assign(id=range(len(out))))
    assert res.errors == []
    nabil = res.holdings.set_index("symbol").loc["NABIL"]
    assert nabil["units"] == pytest.approx(85)        # 100 + 10 bonus + 5 - 30


# ------------------------------------------------------------ UI logic (nepse/insights.py)
def test_remaining_lots_and_units_held_on_a_date():
    res = portfolio.compute_positions(HAND_CHECK)
    lots = res.lots[res.lots["symbol"] == "NABIL"].reset_index(drop=True)
    assert list(lots["units"]) == [30, 15]               # 30 left of lot 2, then the 15 bonus
    assert lots.loc[0, "cost"] == pytest.approx(16_872)  # 28,120 - 11,248
    assert lots.loc[1, "cost"] == 0
    assert portfolio.held_units(HAND_CHECK, "NABIL", on="2025-09-14") == 165   # before the sale
    assert portfolio.held_units(HAND_CHECK, "NABIL") == 45


def test_trade_preview_sell_matches_fifo_hand_check():
    from nepse import insights
    before = HAND_CHECK.iloc[:3]                         # the two buys and the bonus
    p = insights.trade_preview(before, "SELL", "nabil", "2025-09-15", 120, 600, typed_fees=300)
    assert p.ok and p.held == 165
    assert p.cash == pytest.approx(71_700)               # 120 x 600 - 300
    assert p.sale_pl == pytest.approx(10_252)
    assert p.sale_cgt == pytest.approx(768.90)


def test_trade_preview_buy_auto_fees_and_problems():
    from nepse import insights
    p = insights.trade_preview(HAND_CHECK, "BUY", "NTC", "2025-10-01", 100, 500)
    assert p.fees == pytest.approx(212.50) and p.cash == pytest.approx(50_212.50)
    oversell = insights.trade_preview(HAND_CHECK, "SELL", "NABIL", "2025-10-01", 50, 600)
    assert not oversell.ok and "You hold 45 units of NABIL" in oversell.problems[0]
    bonus = insights.trade_preview(HAND_CHECK, "BONUS", "NABIL", "2025-10-01", 5, 0)
    assert bonus.ok and bonus.amount is None
    assert "Enter the price" in insights.trade_preview(HAND_CHECK, "BUY", "X", "2025-10-01", 5, 0).problems[0]


def test_headline_sentences_use_only_computed_numbers():
    from nepse import insights
    res = portfolio.compute_positions(HAND_CHECK)
    v = portfolio.value_holdings(res.holdings, pd.DataFrame({"symbol": ["NABIL"], "ltp": [550.0],
                                                             "prev_close": [540.0]}), {})
    lines = [text for _, text in insights.headline(portfolio.summarize(v, res.realized), v)]
    assert lines[0] == ("You're **up Rs. 18,130** overall (unrealized +Rs. 7,878, "
                        "realized +Rs. 10,252, dividends Rs. 0).")      # 7,878 + 10,252
    assert lines[1] == "Since the previous close your holdings are up Rs. 450."   # (550-540) x 45
    assert lines[2] == ("**NABIL** is your biggest holding at 100.0% of priced value - "
                        "above the 25% guideline.")
    assert len(lines) == 3                                # one priced stock: no best/weakest line


def test_filter_transactions_and_position_detail():
    from nepse import insights
    f = insights.filter_transactions(HAND_CHECK, query="nab", sides=["BUY", "BONUS"],
                                     start="2025-02-01", end="2025-12-31")
    assert list(f["id"]) == [2, 3]
    assert insights.filter_transactions(HAND_CHECK, query="XYZ").empty
    res = portfolio.compute_positions(HAND_CHECK)
    v = portfolio.value_holdings(res.holdings, pd.DataFrame(columns=["symbol", "ltp", "prev_close"]))
    d = insights.position_detail("nabil", HAND_CHECK, res, v, today="2026-03-05")
    assert d["realized_pl"] == pytest.approx(10_252) and len(d["lots"]) == 2
    assert list(d["lots"]["held_days"]) == [365, 277]     # lot 2 from 2025-03-05, bonus 2025-06-01
    assert list(d["lots"]["long_term_in_days"]) == [1, 89]  # long term once held MORE than 365 days
    assert list(d["transactions"]["id"]) == [4, 3, 2, 1]  # newest first


# ------------------------------------------------------------ value over time (checked by hand)
def _closes(d):
    return {s: pd.Series(v, index=pd.to_datetime(list(idx))) for s, (idx, v) in d.items()}


VH_TX = tx_frame([(1, "2025-01-01", "A", "BUY", 10, 100, 0),     # cost 1,000
                  (2, "2025-01-03", "B", "BUY", 5, 200, 0),      # cost 1,000
                  (3, "2025-01-06", "A", "SELL", 5, 115, 0)])    # realized 5 x 115 - 500 = +75
VH_CLOSES = _closes({"A": (["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06"], [100, 110, 120, 115]),
                     "B": (["2025-01-03", "2025-01-06"], [210, 220])})


def test_value_history_matches_hand_calculation():
    from nepse import history
    vh = history.value_history(VH_TX.assign(amount=None), VH_CLOSES)
    d = vh.daily.set_index("date")
    day = lambda s: pd.Timestamp(s).date()   # noqa: E731
    assert d.loc[day("2025-01-01"), "market_value"] == pytest.approx(1_000)        # 10 x 100
    assert d.loc[day("2025-01-02"), "unrealized_pl"] == pytest.approx(100)         # 10 x 110 - 1,000
    assert d.loc[day("2025-01-03"), "market_value"] == pytest.approx(2_250)        # 10 x 120 + 5 x 210
    r = d.loc[day("2025-01-06")]
    assert r["market_value"] == pytest.approx(1_675)      # 5 x 115 + 5 x 220
    assert r["cost"] == pytest.approx(1_500)              # 500 left of A + 1,000 of B
    assert r["realized_pl"] == pytest.approx(75)
    assert r["total_pl"] == pytest.approx(250)            # 175 unrealized + 75 realized
    assert vh.skipped_days == 0 and vh.missing_symbols == []


def test_value_history_skips_days_without_a_real_price_and_counts_dividends():
    from nepse import history
    closes = dict(VH_CLOSES, B=pd.Series([220], index=pd.to_datetime(["2025-01-06"])))   # no B close on 01-03
    tx = pd.concat([VH_TX.assign(amount=None),
                    pd.DataFrame([{"id": 4, "trade_date": "2025-01-06", "symbol": "B", "side": "DIVIDEND",
                                   "units": 0, "price": 0, "fees": 0, "amount": 30}])], ignore_index=True)
    vh = history.value_history(tx, closes)
    dates = [str(x) for x in vh.daily["date"]]
    assert "2025-01-03" not in dates and vh.skipped_days == 1 and vh.missing_symbols == ["B"]
    assert vh.daily.iloc[-1]["total_pl"] == pytest.approx(280)     # 250 + Rs. 30 dividend


def test_period_change_compares_profit_not_new_money():
    from nepse import history
    daily = history.value_history(VH_TX.assign(amount=None), VH_CLOSES).daily
    ch = history.period_change(daily, 3)          # 2025-01-06 vs last day on/before 2025-01-03
    assert str(ch["then_date"]) == "2025-01-03"
    assert ch["value_change"] == pytest.approx(1_675 - 2_250)    # fell: half of A was sold
    assert ch["profit_change"] == pytest.approx(250 - 250)       # but profit didn't change
    assert history.period_change(daily, 30) is None              # not enough history


# ------------------------------------------------------------ watchlist + settings
def test_watchlist_price_when_added_comes_from_saved_snapshot():
    from nepse import insights
    db = PortfolioDB(":memory:")
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [500.0]}), "ShareSansar", "2026-11-20")
    db.add_watch("nabil", "tip from a friend", on="2026-11-20")
    db.add_watch("NEWCO", "", on="2026-11-20")                 # no saved price -> NULL, never guessed
    db.add_watch("NABIL", "updated note")                       # re-adding keeps the original price/date
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [550.0], "prev_close": [540.0],
                                   "high_52w": [600.0], "low_52w": [400.0]}), "ShareSansar", "2026-11-25")
    w = db.watchlist().set_index("symbol")
    assert w.loc["NABIL", "added_price"] == 500 and w.loc["NABIL", "note"] == "updated note"
    assert w.loc["NABIL", "added_on"] == "2026-11-20" and pd.isna(w.loc["NEWCO", "added_price"])
    v = insights.watchlist_view(db.watchlist(), db.latest_prices()).set_index("symbol")
    assert v.loc["NABIL", "since_added_pct"] == pytest.approx(10)          # 550 / 500 - 1
    assert v.loc["NABIL", "change_pct"] == pytest.approx(10 / 540 * 100)   # (550 - 540) / 540
    assert v.loc["NABIL", "range_pos_pct"] == pytest.approx(75)            # (550 - 400) / (600 - 400)
    assert pd.isna(v.loc["NEWCO", "ltp"]) and pd.isna(v.loc["NEWCO", "since_added_pct"])
    db.remove_watch("newco")
    assert list(db.watchlist()["symbol"]) == ["NABIL"]


def test_settings_roundtrip():
    db = PortfolioDB(":memory:")
    assert db.get_setting("lang", "en") == "en"
    db.set_setting("lang", "ne")
    db.set_setting("lang", "en")
    assert db.get_setting("lang") == "en"


# ------------------------------------------------------------ Nepali interface
def _ui_strings():
    """Every literal passed to T()/ui.T() in app.py and nepse/insights.py, plus strings
    translated by value (constants, sector names, the two day-change sentences)."""
    import ast
    from nepse import fees, tax
    root = Path(__file__).parent.parent
    out = set()
    for f in ("app.py", "nepse/insights.py"):
        for node in ast.walk(ast.parse((root / f).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
                if name == "T" and isinstance(node.args[0].value, str):
                    out.add(node.args[0].value)
    sectors = ["Unassigned", "Commercial Banks", "Development Banks", "Finance", "Microfinance",
               "Life Insurance", "Non-Life Insurance", "Hydropower", "Manufacturing & Processing",
               "Hotels & Tourism", "Trading", "Investment", "Mutual Fund", "Others"]
    return out | {fees.RATES_NOTE, tax.CGT_NOTE, *sectors,
                  "Since the previous close your holdings are up {x}.",
                  "Since the previous close your holdings are down {x}."}


def test_every_ui_string_has_a_nepali_translation_with_same_placeholders():
    import re
    from nepse.i18n_ne import NE
    strings = _ui_strings()
    missing = sorted(s for s in strings if s not in NE)
    assert missing == [], f"{len(missing)} strings have no Nepali translation: {missing[:5]}"
    ph = lambda s: sorted(re.findall(r"\{(\w*)\}", s))   # noqa: E731
    bad = [s for s in strings if ph(s) != ph(NE[s]) or s.count("**") != NE[s].count("**")]
    assert bad == [], f"placeholder/markdown mismatch in: {bad[:3]}"


def test_nepali_number_formatting_and_sentences():
    from nepse import i18n, insights
    ne = i18n.UI("ne")
    assert ne.npr(12_34_567) == "रु. १२,३४,५६७"           # Nepali digits, lakh grouping kept
    assert ne.npr(-24_750, sign=True) == "-रु. २४,७५०"
    assert ne.npr(None) == "—" and ne.pct(6.0606) == "+६.०६%"
    assert ne.date("2025-09-15") == "२०२५-०९-१५"
    assert i18n.UI("en").npr(12_34_567) == "Rs. 12,34,567"
    assert ne.T("Buy") == "खरिद" and ne.T("no such string") == "no such string"   # falls back to English
    res = portfolio.compute_positions(HAND_CHECK)
    v = portfolio.value_holdings(res.holdings, pd.DataFrame({"symbol": ["NABIL"], "ltp": [550.0],
                                                             "prev_close": [540.0]}), {})
    first = insights.headline(portfolio.summarize(v, res.realized), v, ui=ne)[0][1]
    assert first == "समग्रमा तपाईं **रु. १८,१३० नाफामा** हुनुहुन्छ (अप्राप्त +रु. ७,८७८, प्राप्त +रु. १०,२५२, लाभांश रु. ०)।"
    p = insights.trade_preview(HAND_CHECK, "SELL", "NABIL", "2025-10-01", 50, 600, ui=ne)
    assert p.problems[0] == "२०२५-१०-०१ मा तपाईंसँग NABIL को ४५ कित्ता मात्र छ, त्यसैले ५० कित्ता बेच्न मिल्दैन।"
    assert set(ne.glossary) and "अप्राप्त नाफा/नोक्सान" in ne.glossary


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
    # UI severities mirror the rule points; the plain `flags` list is unchanged
    assert [d["text"] for d in out["flag_details"]] == out["flags"]
    assert [d["severity"] for d in out["flag_details"]] == ["high", "high", "medium", "medium"]
    assert out["score"] == 25 + 20 + 15 + 5
