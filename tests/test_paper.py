"""Phase 3: paper trading (virtual money) - execution, fees, CGT, risk limits, authorization, emergency stop,
duplicates, rollback, concurrency, persistence and separation from the real portfolio. No network, no Claude.

Money figures are hand-checked with nepse/fees.py rates (commission 0.36% up to Rs. 50,000, SEBON 0.015%,
DP Rs. 25) and the CGT period from 22 Sep 2026 (short term 5%)."""
import sqlite3
import threading
from datetime import timedelta

import pandas as pd
import pytest

from nepse import monitor, paper, portfolio
from nepse import trading_agent as ta
from nepse.db import PortfolioDB

TODAY = ta.today_npt()
D1, D2, D3 = monitor.next_trading_days(TODAY, 3)


@pytest.fixture
def db(tmp_path):
    d = PortfolioDB(tmp_path / "paper.db")
    d.set_setting("auto_refresh", "0")
    yield d
    d.conn.close()


def instr(db, auth=True, **f):
    base = {"symbol": "NABIL", "side": "BUY", "quantity": 10, "operator": "<=", "target_price": 400.0,
            "start_date": TODAY.isoformat(), "expiry_date": (TODAY + timedelta(days=60)).isoformat()}
    base.update(f)
    if base.get("qty_mode") == "all":
        base["quantity"] = None
    iid = ta.create_draft(db, base)
    c = ta.build_context(db)
    ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    if auth:
        paper.authorize(db, iid)
    return iid


def tick(db, day, prices, hh=13, mm=0, md=None, source="ShareSansar"):
    """Save a snapshot downloaded 2 minutes ago and run the real monitor check at that Nepal time."""
    now = monitor.at_npt(day, hh, mm)
    db.save_snapshot(pd.DataFrame({"symbol": list(prices), "ltp": [float(v) for v in prices.values()]}), source,
                     (md or day).isoformat(), (now - timedelta(minutes=2)).replace(microsecond=0).isoformat())
    return monitor.run_check(db, "manual", now_utc=now)


def on(db, **limits):
    paper.account(db)
    paper.set_enabled(db, True)
    if limits:
        paper.set_limits(db, {**paper.DEFAULT_LIMITS, **limits})


def orders_of(res):
    return (res.get("paper") or {}).get("orders", [])


def acct(db):
    return paper.account(db)


# ------------------------------------------------------------------ defaults and authorization
def test_account_defaults_to_rs_100000_and_is_off(db):
    a = paper.account(db)
    assert a["starting_capital"] == 100_000 and a["cash"] == 100_000
    assert a["enabled"] == 0 and a["halted"] == 0
    assert {k: a[k] for k in paper.DEFAULT_LIMITS} == paper.DEFAULT_LIMITS
    assert paper.events(db)["event"].tolist() == ["account_opened"]


def test_phase2_instruction_without_authorization_is_never_executed(db):
    on(db)
    iid = instr(db, auth=False)
    res = tick(db, D1, {"NABIL": 390})
    assert db.instruction(iid)["status"] == "triggered"                 # Phase 2 still detects it
    assert res["paper"]["unauthorized"] == 1 and orders_of(res) == []
    assert paper.orders(db).empty and acct(db)["cash"] == 100_000


def test_authorized_but_paper_trading_off_by_default_is_rejected_disabled(db):
    instr(db)
    res = tick(db, D1, {"NABIL": 390})
    assert [o["reason"] for o in orders_of(res)] == ["disabled"]
    assert acct(db)["cash"] == 100_000 and paper.ledger(db, acct(db)["id"]).empty


def test_authorization_covers_only_the_confirmed_version(db):
    iid = instr(db)
    assert paper.authorization(db, iid, 1)
    ta.reopen_for_edit(db, iid)
    ta.save_edits(db, iid, {**ta.fields_of(db.instruction(iid)), "target_price": 395.0})
    c = ta.build_context(db)
    ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    assert db.instruction(iid)["version"] == 2 and paper.authorization(db, iid, 2) is None
    on(db)
    res = tick(db, D1, {"NABIL": 390})
    assert res["paper"]["unauthorized"] == 1 and paper.orders(db).empty


def test_authorize_needs_an_active_confirmed_instruction_and_revoke_works(db):
    draft = ta.create_draft(db, {"symbol": "NABIL"})
    with pytest.raises(paper.PaperError) as e:
        paper.authorize(db, draft)
    assert e.value.code == "not_active"
    with pytest.raises(paper.PaperError):
        paper.authorize(db, "TI-NOPE")
    iid = instr(db)
    paper.revoke(db, iid)
    assert paper.authorization(db, iid, 1) is None
    on(db)
    assert tick(db, D1, {"NABIL": 390})["paper"]["unauthorized"] == 1


# ------------------------------------------------------------------ buy / sell / sell-all with hand-checked money
def test_buy_hand_checked_fees_cash_holdings_and_evidence(db):
    on(db)
    iid = instr(db)
    res = tick(db, D1, {"NABIL": 398})
    (o,) = orders_of(res)
    # 10 x 398 = 3,980.00; commission 0.36% = 14.33; SEBON 0.015% = 0.60; DP 25 -> fees 39.93
    assert o["status"] == "filled" and o["units"] == 10 and o["price"] == 398 and o["amount"] == 3980.0
    assert (o["commission"], o["sebon_fee"], o["dp_charge"], o["fees"]) == (14.33, 0.6, 25.0, 39.93)
    assert o["cash_after"] == 95_980.07 and acct(db)["cash"] == 95_980.07           # 1,00,000 - 4,019.93
    h = paper.holdings_table(db, acct(db)["id"])
    assert h[["symbol", "units"]].values.tolist() == [["NABIL", 10]] and h["cost_basis"].iloc[0] == pytest.approx(4019.93)
    row = paper.orders(db).iloc[0]
    trig = db.triggers().iloc[0]
    assert row["trigger_id"] == trig["id"] and row["instruction_id"] == iid and row["instruction_version"] == 1
    assert row["market_date"] == D1.isoformat() and row["price_source"] == "ShareSansar" and row["simulated_prices"] == 0
    assert row["trade_date"] == D1.isoformat()
    s = paper.summary(db, today=D1)
    assert s["holdings_value"] == 3980 and s["total_value"] == pytest.approx(99_960.07)
    assert s["unrealized_pl"] == pytest.approx(-39.93) and s["unrealized_losses"] == pytest.approx(-39.93)
    assert s["realized_pl"] == 0 and s["return_pct"] == pytest.approx(-0.03993)


def test_partial_sell_hand_checked_fifo_cgt_and_cash(db):
    on(db)
    instr(db, quantity=50)                                                  # buy 50 <= 400
    instr(db, side="SELL", quantity=20, operator=">=", target_price=450.0)  # sell 20 >= 450
    tick(db, D1, {"NABIL": 398})
    # buy: 19,900 + fees (71.64 + 2.98 + 25 = 99.62) -> cash 80,000.38, FIFO cost 19,999.62
    assert acct(db)["cash"] == 80_000.38
    (o,) = orders_of(tick(db, D2, {"NABIL": 455}))
    # sell 20 x 455 = 9,100; fees 32.76 + 1.36 + 25 = 59.12; proceeds 9,040.88
    # FIFO cost of 20 = 19,999.62 x 20/50 = 7,999.848; gain 1,041.032; CGT 5% (short) = 52.05
    assert (o["amount"], o["fees"], o["est_cgt"]) == (9100.0, 59.12, 52.05)
    assert o["cash_change"] == 8988.83 and acct(db)["cash"] == 88_989.21
    s = paper.summary(db, today=D2)
    assert s["realized_pl"] == pytest.approx(1041.032) and s["est_cgt"] == 52.05
    assert s["realized_net"] == pytest.approx(988.982) and s["realized_today"] == pytest.approx(988.982)
    h = paper.holdings_table(db, acct(db)["id"])
    assert h["units"].iloc[0] == 30 and h["cost_basis"].iloc[0] == pytest.approx(11999.772)
    v = s["valued"].iloc[0]
    assert v["avg_cost"] == pytest.approx(399.9924)                         # FIFO cost / units (display only)


def test_sell_all_sells_every_virtual_unit_and_clears_the_holding(db):
    on(db)
    instr(db, quantity=50)
    instr(db, side="SELL", qty_mode="all", operator=">=", target_price=470.0)
    tick(db, D1, {"NABIL": 398})
    (o,) = orders_of(tick(db, D2, {"NABIL": 480}))
    # 50 x 480 = 24,000; fees 86.40 + 3.60 + 25 = 115.00; proceeds 23,885; gain 3,885.38; CGT 5% = 194.27
    assert o["units"] == 50 and o["fees"] == 115.0 and o["est_cgt"] == 194.27
    assert acct(db)["cash"] == pytest.approx(80_000.38 + 23_885 - 194.27)
    assert paper.holdings_table(db, acct(db)["id"]).empty
    s = paper.summary(db, today=D2)
    assert s["total_value"] == pytest.approx(100_000 + s["realized_net"])     # all cash again


def test_fifo_paper_figures_match_the_shared_portfolio_engine(db):
    on(db)
    instr(db, quantity=50)
    instr(db, side="SELL", quantity=20, operator=">=", target_price=450.0)
    tick(db, D1, {"NABIL": 398})
    tick(db, D2, {"NABIL": 455})
    led = paper.ledger(db, acct(db)["id"])
    res = portfolio.compute_positions(led[["id", "trade_date", "symbol", "side", "units", "price", "fees"]])
    assert res.realized["est_cgt"].sum() == pytest.approx(led["est_cgt"].sum())
    assert acct(db)["cash"] == pytest.approx(100_000 - (19_900 + 99.62) + (9_100 - 59.12) - 52.05)


# ------------------------------------------------------------------ refusals
def test_insufficient_cash(db):
    paper.reset(db, 1_000, "RESET")
    on(db)
    (o,) = orders_of((instr(db), tick(db, D1, {"NABIL": 398}))[1])
    assert o["reason"] == "insufficient_cash" and acct(db)["cash"] == 1_000
    assert "4,019.93" in paper.render_reason(o["reason"], o["params"])


def test_insufficient_and_missing_virtual_holdings(db):
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)            # REAL holding: never used for paper
    on(db)
    instr(db, side="SELL", quantity=5, operator=">=", target_price=450.0)
    (o,) = orders_of(tick(db, D1, {"NABIL": 460}))
    assert o["reason"] == "no_holdings"
    instr(db, symbol="UPPER", quantity=10, target_price=200.0)
    instr(db, symbol="UPPER", side="SELL", quantity=20, operator=">=", target_price=210.0)
    tick(db, D1, {"UPPER": 190}, mm=5)
    (o,) = orders_of(tick(db, D2, {"UPPER": 215}))
    assert o["reason"] == "insufficient_holdings" and o["params"]["held"] == "10"


def _trigger_without_paper(db, monkeypatch, day, prices, **f):
    """Record a trigger with paper execution switched out, to test execute_trigger on its own."""
    monkeypatch.setattr(paper, "process", lambda *a, **k: {"status": "ok", "orders": [], "unauthorized": 0, "message": ""})
    instr(db, **f)
    tick(db, day, prices)
    monkeypatch.undo()
    return int(db.triggers().iloc[0]["id"])


def test_stale_price_at_execution_is_rejected(db, monkeypatch):
    on(db)
    tid = _trigger_without_paper(db, monkeypatch, D2, {"NABIL": 390})
    now = monitor.at_npt(D2, 13, 1)
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [390.0]}), "ShareSansar", D1.isoformat(),
                     (now - timedelta(minutes=1)).isoformat())          # newer download, previous session's date
    o = paper.execute_trigger(db, tid, now)
    assert o["status"] == "rejected" and o["reason"] == "stale_price"
    assert "not the latest session" in paper.render_reason(o["reason"], o["params"])


def test_condition_no_longer_met_at_execution_is_rejected(db, monkeypatch):
    on(db)
    tid = _trigger_without_paper(db, monkeypatch, D1, {"NABIL": 390})
    now = monitor.at_npt(D1, 13, 1)
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [410.0]}), "ShareSansar", D1.isoformat(),
                     (now - timedelta(seconds=30)).isoformat())
    assert paper.execute_trigger(db, tid, now)["reason"] == "condition_not_met"


def test_historical_triggers_are_never_executed(db, monkeypatch):
    on(db)
    tid = _trigger_without_paper(db, monkeypatch, D1, {"NABIL": 390})
    late = monitor.at_npt(D1, 13, 40)                                       # 40 minutes after detection
    assert paper.execute_trigger(db, tid, late)["reason"] == "historical"
    # authorized AFTER detection: also historical
    db2 = db
    tid2 = _trigger_without_paper(db2, monkeypatch, D2, {"NABIL": 380}, target_price=385.0)
    t = db.triggers().iloc[0]
    db.conn.execute("UPDATE paper_authorizations SET authorized_at = ? WHERE instruction_id = ?",
                    (ta.npt_iso(monitor.at_npt(D2, 14)), t["instruction_id"]))
    db.conn.commit()
    assert paper.execute_trigger(db, tid2, monitor.at_npt(D2, 13, 1))["reason"] == "historical"


def test_conflicting_buy_and_sell_are_both_rejected(db):
    on(db)
    instr(db, symbol="NICA", quantity=10, target_price=520.0)
    instr(db, symbol="NICA", side="SELL", quantity=10, operator=">=", target_price=510.0)
    res = tick(db, D1, {"NICA": 515})
    assert sorted(o["reason"] for o in orders_of(res)) == ["conflict", "conflict"]
    assert acct(db)["cash"] == 100_000


def test_max_order_value(db):
    on(db)
    instr(db, quantity=100)                                                 # 39,800 > 25,000
    (o,) = orders_of(tick(db, D1, {"NABIL": 398}))
    assert o["reason"] == "order_limit"


def test_daily_trading_limit_uses_the_nepal_day(db):
    on(db, max_daily_value=30_000)
    instr(db, quantity=50)                                                  # 19,900
    instr(db, symbol="UPPER", quantity=60, target_price=180.0)              # 10,680 -> 30,580 > 30,000
    tick(db, D1, {"NABIL": 398})
    (o,) = orders_of(tick(db, D1, {"UPPER": 178}, mm=10))
    assert o["reason"] == "daily_limit" and "30,580.00" in paper.render_reason(o["reason"], o["params"])
    instr(db, symbol="UPPER", quantity=60, target_price=181.0)              # next Nepal day: allowed again
    (o,) = orders_of(tick(db, D2, {"UPPER": 178}))
    assert o["status"] == "filled"


def test_max_allocation_per_stock(db):
    on(db, max_alloc_pct=15)
    instr(db, quantity=50)                                                  # 19,900 of ~99,900 = 19.9%
    (o,) = orders_of(tick(db, D1, {"NABIL": 398}))
    assert o["reason"] == "allocation" and o["params"]["pct"] == "19.9"


def test_daily_loss_blocks_buys_but_allows_sells(db):
    on(db)
    instr(db, quantity=50)                                                  # D1: buy 50 NABIL @ 398
    instr(db, symbol="UPPER", quantity=20, target_price=200.0)              # D1: buy 20 UPPER @ 195
    instr(db, side="SELL", qty_mode="all", operator="<=", target_price=300.0)   # stop-loss sell all NABIL
    tick(db, D1, {"NABIL": 398, "UPPER": 195})
    (o,) = orders_of(tick(db, D2, {"NABIL": 300}))
    # 50 x 300 = 15,000 - fees 81.25 = 14,918.75; cost 19,999.62 -> loss 5,080.87 (no CGT on a loss)
    assert o["status"] == "filled" and o["est_cgt"] == 0
    assert paper.summary(db, today=D2)["realized_today"] == pytest.approx(-5080.87)
    instr(db, symbol="HDL", quantity=5, target_price=900.0)
    instr(db, symbol="UPPER", side="SELL", quantity=20, operator=">=", target_price=205.0)
    (o,) = orders_of(tick(db, D2, {"HDL": 880}, hh=14))
    assert o["reason"] == "daily_loss"
    (o,) = orders_of(tick(db, D2, {"UPPER": 210}, hh=14, mm=10))
    assert o["status"] == "filled"                                          # sells still allowed
    instr(db, symbol="HDL", quantity=5, target_price=899.0)                 # next Nepal day: buys allowed
    (o,) = orders_of(tick(db, D3, {"HDL": 880}))
    assert o["status"] == "filled"


def test_emergency_stop_blocks_buys_and_sells_until_released(db):
    on(db)
    instr(db, quantity=50)
    tick(db, D1, {"NABIL": 398})
    paper.emergency_stop(db, True, "test")
    instr(db, side="SELL", quantity=10, operator=">=", target_price=450.0)
    (o,) = orders_of(tick(db, D2, {"NABIL": 460}))
    assert o["reason"] == "halted"
    paper.emergency_stop(db, False)
    instr(db, side="SELL", quantity=10, operator=">=", target_price=455.0)
    (o,) = orders_of(tick(db, D2, {"NABIL": 460}, mm=10))
    assert o["status"] == "filled"
    assert {"halted", "stop_released"} <= set(paper.events(db)["event"])


# ------------------------------------------------------------------ duplicates, rollback, concurrency, persistence
def test_a_trigger_executes_at_most_once(db):
    on(db)
    instr(db)
    res = tick(db, D1, {"NABIL": 398})
    tid = orders_of(res)[0]["trigger_id"]
    now = monitor.at_npt(D1, 13, 1)
    assert paper.execute_trigger(db, tid, now)["status"] == "duplicate"
    assert paper.process(db, [tid], now)["orders"][0]["status"] == "duplicate"
    assert len(paper.orders(db)) == 1 and len(paper.ledger(db, acct(db)["id"])) == 1
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("INSERT INTO paper_orders (trigger_id, instruction_id, instruction_version, created_at,"
                        " trade_date, symbol, side, qty_mode, status, reason) SELECT trigger_id, instruction_id,"
                        " instruction_version, created_at, trade_date, symbol, side, qty_mode, status, reason"
                        " FROM paper_orders")
    db.conn.rollback()


def test_failure_mid_execution_rolls_back_everything(db, monkeypatch):
    on(db)
    tid = _trigger_without_paper(db, monkeypatch, D1, {"NABIL": 398})
    real = paper._apply_fill

    def boom(db_, acct_, t, oid, fill, now_s):
        db_.conn.execute("INSERT INTO paper_transactions (account_id, order_id, trade_date, symbol, side, units,"
                         " price, fees, cash_after, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (acct_["id"], oid, "2026-01-01", "NABIL", "BUY", 1, 1, 0, 0, now_s))
        raise RuntimeError("disk full (simulated)")
    monkeypatch.setattr(paper, "_apply_fill", boom)
    o = paper.execute_trigger(db, tid, monitor.at_npt(D1, 13, 1))
    monkeypatch.setattr(paper, "_apply_fill", real)
    assert o["status"] == "failed" and "disk full" in o["params"]["error"]
    assert paper.ledger(db, acct(db)["id"]).empty and acct(db)["cash"] == 100_000
    assert paper.holdings_table(db, acct(db)["id"]).empty
    row = paper.orders(db).iloc[0]
    assert row["status"] == "failed" and row["reason"] == "error"                # recorded once, never retried
    assert paper.execute_trigger(db, tid, monitor.at_npt(D1, 13, 2))["status"] == "duplicate"
    assert "order_failed" in set(paper.events(db)["event"])


def test_two_processes_cannot_execute_the_same_trigger(db, monkeypatch, tmp_path):
    on(db)
    tid = _trigger_without_paper(db, monkeypatch, D1, {"NABIL": 398})
    now = monitor.at_npt(D1, 13, 1)
    conns = [PortfolioDB(tmp_path / "paper.db") for _ in range(4)]
    out, gate = [], threading.Barrier(4)

    def go(c):
        gate.wait()
        out.append(paper.execute_trigger(c, tid, now)["status"])
    th = [threading.Thread(target=go, args=(c,)) for c in conns]
    [t.start() for t in th]
    [t.join() for t in th]
    for c in conns:
        c.conn.close()
    assert sorted(out) == ["duplicate"] * 3 + ["filled"]
    assert len(paper.ledger(db, acct(db)["id"])) == 1 and acct(db)["cash"] == 95_980.07


def test_job_lock_held_elsewhere_refuses_without_executing(db, monkeypatch):
    on(db)
    tid = _trigger_without_paper(db, monkeypatch, D1, {"NABIL": 398})
    assert db.acquire_job_lock(paper.JOB_NAME, "someone-else", 300)
    r = paper.process(db, [tid], monitor.at_npt(D1, 13, 1))
    assert r["status"] == "skipped" and paper.orders(db).iloc[0]["reason"] == "busy"
    assert acct(db)["cash"] == 100_000


def test_virtual_account_persists_across_reopen(db, tmp_path):
    on(db)
    instr(db)
    tick(db, D1, {"NABIL": 398})
    db.conn.close()
    again = PortfolioDB(tmp_path / "paper.db")
    try:
        a = paper.account(again)
        assert a["cash"] == 95_980.07 and a["enabled"] == 1
        assert len(paper.orders(again)) == 1 and paper.holdings_table(again, a["id"])["units"].tolist() == [10]
    finally:
        again.conn.close()
    db.conn = sqlite3.connect(str(tmp_path / "paper.db"))                     # let the fixture close something


def test_audit_tables_are_append_only_and_cash_can_never_go_negative(db):
    on(db)
    instr(db)
    tick(db, D1, {"NABIL": 398})
    for sql in ("UPDATE paper_orders SET price = 1", "DELETE FROM paper_orders", "UPDATE paper_transactions SET units = 1",
                "DELETE FROM paper_transactions", "UPDATE paper_events SET event = 'x'", "DELETE FROM paper_events",
                "DELETE FROM paper_accounts", "UPDATE paper_accounts SET cash = -1"):
        with pytest.raises(sqlite3.DatabaseError):
            db.conn.execute(sql)
        db.conn.rollback()


# ------------------------------------------------------------------ settings and reset
def test_limits_validation_and_logging(db):
    for bad in ({**paper.DEFAULT_LIMITS, "max_alloc_pct": 120}, {**paper.DEFAULT_LIMITS, "max_order_value": 0},
                {"max_order_value": 1}):
        with pytest.raises(paper.PaperError):
            paper.set_limits(db, bad)
    paper.set_limits(db, {**paper.DEFAULT_LIMITS, "max_order_value": 40_000})
    assert acct(db)["max_order_value"] == 40_000
    assert paper.events(db).iloc[0]["event"] == "limits_changed"


def test_reset_needs_confirmation_keeps_history_and_opens_a_new_account_turned_off(db):
    on(db, max_order_value=30_000)
    instr(db)
    tick(db, D1, {"NABIL": 398})
    old = acct(db)
    with pytest.raises(paper.PaperError):
        paper.reset(db, 50_000, "reset please")
    with pytest.raises(paper.PaperError):
        paper.reset(db, 10, "RESET")
    new = paper.reset(db, 50_000, "RESET")
    assert new["id"] != old["id"] and new["cash"] == 50_000 and new["enabled"] == 0 and new["max_order_value"] == 30_000
    assert paper.holdings_table(db, new["id"]).empty and paper.orders(db, new["id"]).empty
    assert len(paper.orders(db, old["id"])) == 1                              # old account kept with its history
    assert paper.accounts(db).set_index("id").loc[old["id"], "status"] == "closed"
    with pytest.raises(sqlite3.DatabaseError):
        db.conn.execute("UPDATE paper_accounts SET cash = 1 WHERE id = ?", (old["id"],))
    db.conn.rollback()


# ------------------------------------------------------------------ separation from the real portfolio
def test_paper_trading_never_touches_the_real_portfolio(db):
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
    before = db.transactions().to_dict("records")
    on(db)
    instr(db, quantity=50)
    instr(db, side="SELL", qty_mode="all", operator=">=", target_price=470.0)
    tick(db, D1, {"NABIL": 398})
    tick(db, D2, {"NABIL": 480})
    assert len(paper.ledger(db, acct(db)["id"])) == 2
    assert db.transactions().to_dict("records") == before                     # real ledger byte-for-byte
    real = portfolio.compute_positions(db.transactions()).holdings
    assert real["units"].tolist() == [100]                                    # real NABIL untouched by sell-all
    import inspect
    src = inspect.getsource(paper)
    assert "add_transaction(" not in src.split("def build_demo")[0]
    assert "INTO transactions" not in src and "FROM transactions" not in src


def test_simulator_shows_paper_outcomes_without_saving(db):
    on(db)
    instr(db)
    out = monitor.simulate(db, {"NABIL": 398}, monitor.at_npt(D1), D1)
    assert [o["status"] for o in out["run"]["paper"]["orders"]] == ["filled"]
    assert paper.orders(db).empty and acct(db)["cash"] == 100_000 and db.triggers().empty


def test_isolated_demo_runs_end_to_end_and_refuses_the_real_database(tmp_path, monkeypatch):
    lines = []
    steps = paper.build_demo(tmp_path / "pdemo.db", log=lines.append)
    assert steps[-1]["cash"] == pytest.approx(103_194.15)
    reasons = [sorted(o["reason"] for o in s["orders"]) for s in steps]
    assert reasons == [[], ["filled", "order_limit"], ["conflict", "conflict", "filled"], [], ["filled"], ["halted"]]
    assert any("NOT authorized" in x for x in lines)
    from nepse.db import DEFAULT_DB_PATH
    with pytest.raises(ValueError):
        paper.build_demo(DEFAULT_DB_PATH)
    monkeypatch.setenv("NEPSE_DB_PATH", str(tmp_path / "mine.db"))
    with pytest.raises(ValueError):
        paper.build_demo(tmp_path / "mine.db")


def test_existing_database_is_backed_up_once_before_paper_tables_are_added(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE transactions (id INTEGER PRIMARY KEY, trade_date TEXT, symbol TEXT, side TEXT"
                    " CHECK (side IN ('BUY','SELL','BONUS','DIVIDEND')), units REAL, price REAL, fees REAL,"
                    " amount REAL, notes TEXT, created_at TEXT);")
    c.close()
    PortfolioDB(p).conn.close()
    baks = list(tmp_path.glob("old.db*.bak"))
    assert len(baks) == 1
    PortfolioDB(p).conn.close()
    assert len(list(tmp_path.glob("old.db*.bak"))) == 1


def test_every_paper_message_has_a_nepali_translation():
    import re

    from nepse.i18n_ne import NE
    strings = (set(paper.REASONS.values()) | set(paper.ORDER_STATUS.values()) | set(paper.EVENT_NAMES.values())
               | set(paper.ERRORS.values()) | set(paper.LIMIT_NAMES.values()) | {paper.FILL_NOTE, paper.SETTLEMENT_NOTE})
    assert sorted(s for s in strings if s not in NE) == []
    ph = lambda s: sorted(re.findall(r"\{(\w*)\}", s))  # noqa: E731
    assert [s for s in strings if ph(s) != ph(NE[s])] == []


def test_script_paper_demo_uses_its_own_file(tmp_path, capsys):
    from test_monitor import _script
    assert _script().main(["--paper-demo", "--demo-db", str(tmp_path / "pd.db")]) == 0
    out = capsys.readouterr().out
    assert "FILLED BUY 50 NABIL" in out and "virtual money only" in out and (tmp_path / "pd.db").exists()


def test_sells_are_processed_before_buys_in_one_run(db):
    on(db)
    instr(db, quantity=50)
    tick(db, D1, {"NABIL": 398})
    instr(db, symbol="UPPER", quantity=10, target_price=200.0)              # created first...
    instr(db, side="SELL", quantity=10, operator=">=", target_price=450.0)  # ...but the sell goes first
    res = tick(db, D2, {"NABIL": 460, "UPPER": 190})
    assert [o["side"] for o in orders_of(res)] == ["SELL", "BUY"]
