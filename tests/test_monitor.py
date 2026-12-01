"""Phase 2 condition monitoring: freshness (market date vs download time, Nepal time), hand-checked distance
and progress, one trigger per confirmed version, conflicts, pauses / edits / expiry, logging, locking,
failures, notifications, simulation that saves nothing, the isolated demo, the script and the Phase 1 ->
Phase 2 database upgrade. No network, no Claude."""
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from nepse import i18n, monitor
from nepse import trading_agent as ta
from nepse.db import PortfolioDB, _INSTR_TABLE, _EVENTS_TABLE

ROOT = Path(__file__).parent.parent
NPT = ta.NPT_TZ
TODAY = date(2026, 11, 30)                                   # a Monday (NEPSE trading day)


def npt(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=NPT).astimezone(timezone.utc)


NOW = npt(2026, 11, 30, 13, 0)                               # in the session
CONFIRMED = "2026-11-30T09:00:00+05:45"                      # before every download below


def _db(path=":memory:"):
    db = PortfolioDB(path)
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
    return db


def snap(db, prices: dict, market_date="2026-11-30", fetched=None, source="ShareSansar"):
    fetched = fetched or NOW - timedelta(minutes=2)
    db.save_snapshot(pd.DataFrame({"symbol": list(prices), "ltp": [float(v) for v in prices.values()]}), source,
                     market_date, fetched.replace(microsecond=0).isoformat())


def active(db, confirmed_at=CONFIRMED, **f):
    base = {"symbol": "NABIL", "side": "BUY", "quantity": 100, "operator": "<=", "target_price": 400.0,
            "start_date": "2026-11-30", "expiry_date": "2026-12-30"}
    base.update(f)
    iid = ta.create_draft(db, base)
    c = ta.build_context(db, TODAY)
    ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    db.conn.execute("UPDATE trade_instructions SET confirmed_at = ? WHERE id = ?", (confirmed_at, iid))
    db.conn.commit()
    return iid


def check(db, now=NOW, **kw):
    return monitor.run_check(db, "manual", now_utc=now, **kw)


# ------------------------------------------------------------------ Nepal-time session and freshness
@pytest.mark.parametrize("now, expected", [
    (npt(2026, 11, 30, 12, 0), date(2026, 11, 30)),          # Monday in session
    (npt(2026, 11, 30, 10, 59), date(2026, 11, 29)),         # Monday before 11:00 -> Sunday (a trading day)
    (npt(2026, 11, 29, 11, 0), date(2026, 11, 29)),          # Sunday is a trading day
    (npt(2026, 11, 28, 14, 0), date(2026, 11, 26)),          # Saturday -> Thursday
    (npt(2026, 11, 27, 14, 0), date(2026, 11, 26)),          # Friday -> Thursday
    (datetime(2026, 11, 30, 5, 0, tzinfo=timezone.utc), date(2026, 11, 29)),   # 05:00 UTC = 10:45 NPT
])
def test_expected_session_date_is_nepal_time(now, expected):
    assert monitor.expected_session_date(now) == expected


def fr(market_date, fetched, now=NOW):
    return monitor.freshness({"market_as_of": market_date, "fetched_at": fetched.isoformat() if fetched else None}, now)[0]


def test_freshness_rules():
    assert fr("2026-11-30", NOW - timedelta(minutes=5)) is None
    assert fr("2026-11-30", NOW - timedelta(minutes=21)) == "stale_download"        # > 20 min in the session
    assert fr("2026-11-30", npt(2026, 11, 30, 14, 30), now=npt(2026, 11, 30, 17, 0)) is None   # after the close
    assert fr("2026-11-30", npt(2026, 11, 30, 10, 30), now=npt(2026, 11, 30, 17, 0)) == "stale_download"  # before open
    # the real case seen on 30 Nov: downloaded Monday 12:55 NPT, but the source still said 27 Nov
    assert fr("2026-11-27", npt(2026, 11, 30, 12, 55), now=npt(2026, 11, 30, 13, 0)) == "stale_market_date"
    assert fr(None, NOW) == "no_market_date"                                        # download time is not a market date
    assert fr("2026-12-01", NOW) == "future_market_date"
    assert monitor.freshness(None, NOW)[0] == "no_price"
    # Saturday: Thursday's close is the latest session
    assert fr("2026-11-26", npt(2026, 11, 26, 15, 40), now=npt(2026, 11, 28, 10, 0)) is None


# ------------------------------------------------------------------ hand-checked numbers
def test_progress_and_distance_hand_checked():
    assert monitor.progress(450, 425, 400, "<=") == 0.5          # (450 - 425) / (450 - 400)
    assert monitor.progress(450, 460, 400, "<=") == 0.0          # moved away: clamped
    assert monitor.progress(450, 390, 400, "<=") == 1.0
    assert monitor.progress(500, 550, 600, ">=") == 0.5          # (550 - 500) / (600 - 500)
    assert monitor.progress(None, 425, 400, "<=") is None
    db = _db()
    iid = active(db)
    snap(db, {"NABIL": 450})
    a = monitor.assess(db.instruction(iid), monitor.snapshots(db)["NABIL"], NOW)
    assert a["distance_pct"] == pytest.approx(-11.1111, abs=1e-4)   # 400 / 450 - 1
    assert a["state"] == "monitoring" and a["reason"] == "waiting" and not a["met"]


@pytest.mark.parametrize("op, target, ltp, met", [("<=", 400, 400, True), ("<=", 400, 400.01, False),
                                                  (">=", 600, 600, True), (">=", 600, 599.99, False)])
def test_condition_boundaries_are_inclusive(op, target, ltp, met):
    assert monitor.condition_met(ltp, op, target) is met


# ------------------------------------------------------------------ triggering
def test_trigger_once_with_market_and_download_times_kept_apart():
    db = _db()
    iid = active(db)
    snap(db, {"NABIL": 398}, fetched=NOW - timedelta(minutes=3))
    r = check(db)
    assert r["status"] == "ok" and [t["instruction_id"] for t in r["new_triggers"]] == [iid]
    row = db.instruction(iid)
    assert row["status"] == "triggered"
    t = db.triggers().iloc[0]
    assert (t["market_price"], t["market_date"], t["price_source"]) == (398.0, "2026-11-30", "ShareSansar")
    assert t["downloaded_at"] == (NOW - timedelta(minutes=3)).isoformat() and t["detected_at"].endswith("+05:45")
    assert t["instruction_version"] == 1 and not t["conflict"] and not t["simulated"]
    ev = db.instruction_events(iid).iloc[-1]
    assert (ev["event"], ev["actor"], ev["from_status"], ev["to_status"]) == ("triggered", "system", "active", "triggered")
    assert "No order was placed" in json.loads(ev["details"])["note"]
    # a later check, even at an even better price, never triggers it again
    snap(db, {"NABIL": 390}, fetched=NOW + timedelta(minutes=3))
    assert check(db, NOW + timedelta(minutes=5))["new_triggers"] == []
    assert len(db.triggers()) == 1
    # triggered is final: no pause, edit or resume
    for fn in (ta.pause, ta.reopen_for_edit, ta.resume, ta.cancel):
        with pytest.raises(ta.InstructionError):
            fn(db, iid)
    with pytest.raises(sqlite3.DatabaseError):
        db.conn.execute("UPDATE trade_instructions SET status = 'active' WHERE id = ?", (iid,))


def test_stale_prices_never_trigger():
    db = _db()
    iid = active(db)
    snap(db, {"NABIL": 350}, market_date="2026-11-27", fetched=NOW - timedelta(minutes=1))
    r = check(db)
    assert r["new_triggers"] == [] and r["reasons"] == {"stale_market_date": 1}
    assert db.instruction(iid)["status"] == "active"
    assert db.monitor_state()[iid]["last_reason"] == "stale_market_date"


def test_prices_downloaded_before_confirmation_do_not_count():
    db = _db()
    iid = active(db, confirmed_at="2026-11-30T12:59:00+05:45")
    snap(db, {"NABIL": 350}, fetched=npt(2026, 11, 30, 12, 50))        # downloaded 12:50, confirmed 12:59
    assert check(db)["reasons"] == {"before_confirmation": 1}
    assert db.instruction(iid)["status"] == "active"


def test_scheduled_future_year_instruction_triggers_in_its_year():
    db = _db()
    iid = active(db, side="SELL", qty_mode="all", quantity=None, operator=">=", target_price=600.0,
                 start_date="2027-01-01", expiry_date="2027-12-31")
    snap(db, {"NABIL": 650})
    r = check(db)
    assert r["reasons"] == {"not_started": 1} and r["new_triggers"] == []
    jan = npt(2027, 1, 3, 13, 0)                                        # Sunday 3 Jan 2027, in session
    snap(db, {"NABIL": 610}, market_date="2027-01-03", fetched=jan - timedelta(minutes=1))
    r = check(db, jan)
    assert [t["instruction_id"] for t in r["new_triggers"]] == [iid]
    t = db.triggers().iloc[0]
    assert t["qty_mode"] == "all" and pd.isna(t["quantity"])           # "sell all" stays dynamic


def test_market_date_outside_the_window_does_not_count():
    db = _db()
    iid = active(db, start_date="2026-11-30", expiry_date="2026-12-30")
    later = npt(2026, 12, 31, 13, 0)
    snap(db, {"NABIL": 390}, market_date="2026-12-31", fetched=later - timedelta(minutes=1))
    r = check(db, later)
    assert r["expired"] == 1 and r["new_triggers"] == []               # expired first, never triggered
    assert db.instruction(iid)["status"] == "expired"


def test_many_instructions_at_once_and_paused_ones_skipped():
    db = _db()
    a = active(db)                                                      # BUY NABIL <= 400  -> met at 398
    b = active(db, symbol="UPPER", quantity=10, target_price=180.0)     # BUY UPPER <= 180  -> not met at 190
    c = active(db, symbol="HDL", quantity=5, target_price=900.0)        # met, but paused
    d = active(db, symbol="NICA", quantity=5, operator=">=", target_price=500.0)   # met (510)
    ta.pause(db, c)
    snap(db, {"NABIL": 398, "UPPER": 190, "HDL": 800, "NICA": 510})
    r = check(db)
    assert sorted(t["instruction_id"] for t in r["new_triggers"]) == sorted([a, d])
    assert r["checked"] == 3 and db.instruction(b)["status"] == "active" and db.instruction(c)["status"] == "paused"
    ta.resume(db, c, TODAY)
    snap(db, {"HDL": 800}, fetched=NOW + timedelta(minutes=1))
    assert [t["instruction_id"] for t in check(db, NOW + timedelta(minutes=2))["new_triggers"]] == [c]


def test_opposite_conditions_met_together_are_flagged_as_conflict():
    db = _db()
    buy = active(db, symbol="NICA", quantity=10, target_price=520.0)
    sell = active(db, symbol="NICA", side="SELL", quantity=10, operator=">=", target_price=510.0)
    snap(db, {"NICA": 515})
    r = check(db)
    got = {t["instruction_id"]: t for t in r["new_triggers"]}
    assert set(got) == {buy, sell} and all(t["conflict"] == 1 for t in got.values())
    assert got[buy]["conflict_with"] == sell and got[sell]["conflict_with"] == buy
    assert "Conflicting" in r["message"]


def test_unconfirmed_changes_are_never_evaluated_and_record_trigger_is_compare_and_set():
    db = _db()
    iid = active(db)
    ta.reopen_for_edit(db, iid)                                         # back to draft: not monitored
    snap(db, {"NABIL": 350})
    assert check(db)["checked"] == 0 and db.triggers().empty
    # a row whose version differs from the confirmed one is reported, never triggered
    row = {**db.instruction(iid), "status": "active", "version": 2, "confirmed_version": 1}
    assert monitor.assess(row, monitor.snapshots(db)["NABIL"], NOW)["reason"] == "unconfirmed"
    iid2 = active(db, quantity=7)
    t = {"symbol": "NABIL", "side": "BUY", "qty_mode": "fixed", "quantity": 7, "operator": "<=", "target_price": 400.0,
         "market_price": 350.0, "market_date": "2026-11-30", "price_source": "x", "downloaded_at": "x"}
    assert db.record_trigger(iid2, 2, t, ta.npt_iso(NOW), {}) is None   # wrong version: refused
    assert db.record_trigger(iid2, 1, t, ta.npt_iso(NOW), {}) is not None
    assert db.record_trigger(iid2, 1, t, ta.npt_iso(NOW), {}) is None   # already triggered: refused
    with pytest.raises(sqlite3.IntegrityError):                         # and the table itself refuses a duplicate
        db.conn.execute("INSERT INTO instruction_triggers (instruction_id, instruction_version, detected_at, symbol,"
                        " side, qty_mode, operator, target_price, market_price, market_date, price_source,"
                        " downloaded_at) VALUES (?, 1, 'n', 'NABIL', 'BUY', 'fixed', '<=', 400, 350, 'd', 's', 'd')",
                        (iid2,))


def test_baseline_and_last_check_are_kept_per_instruction():
    db = _db()
    iid = active(db)
    snap(db, {"NABIL": 450})
    check(db)
    m = db.monitor_state()[iid]
    assert (m["baseline_price"], m["baseline_market_date"], m["last_state"], m["last_reason"]) == (
        450.0, "2026-11-30", "monitoring", "waiting")
    assert m["last_checked_at"] == "2026-11-30T13:00:00+05:45"
    snap(db, {"NABIL": 425}, fetched=NOW + timedelta(minutes=4))
    check(db, NOW + timedelta(minutes=5))
    a = monitor.assess(db.instruction(iid), monitor.snapshots(db)["NABIL"], NOW + timedelta(minutes=5),
                       db.monitor_state()[iid])
    assert a["baseline"] == 450.0 and a["progress"] == 0.5             # baseline stays the first fresh price


# ------------------------------------------------------------------ logging, locking, failures, refresh
def test_every_run_is_logged_including_skips_and_failures(monkeypatch):
    db = _db()
    active(db)
    snap(db, {"NABIL": 450})
    check(db)
    assert db.acquire_job_lock(monitor.JOB_NAME, "someone else")
    r = check(db)
    assert r["status"] == "skipped"
    db.release_job_lock(monitor.JOB_NAME, "someone else")
    monkeypatch.setattr(db, "latest_prices", lambda: (_ for _ in ()).throw(RuntimeError("disk")))
    r = check(db)
    assert r["status"] == "failed" and "disk" in r["message"]
    runs = db.monitor_runs()
    assert list(runs["status"]) == ["failed", "skipped", "ok"]
    assert runs.iloc[-1]["checked"] == 1 and runs.iloc[-1]["market_date"] == "2026-11-30"
    assert db.acquire_job_lock(monitor.JOB_NAME, "next")                 # lock released after the failure


def test_refresh_downloads_then_checks_and_a_failed_download_falls_back():
    from nepse.market import PriceResult
    db = _db()
    iid = active(db)
    fetch = lambda: PriceResult(pd.DataFrame({"symbol": ["NABIL"], "ltp": [399.0], "prev_close": [410.0]}),  # noqa: E731
                                "ShareSansar", "2026-11-30", (NOW - timedelta(minutes=1)).isoformat())
    r = check(db, refresh=True, fetch=fetch)
    assert r["refreshed"] and [t["instruction_id"] for t in r["new_triggers"]] == [iid]
    db2 = _db()
    active(db2)
    r = check(db2, refresh=True, fetch=lambda: (_ for _ in ()).throw(OSError("offline")))
    assert r["status"] == "ok" and "download failed" in r["message"] and r["reasons"] == {"no_price": 1}


def test_live_runs_only_in_nepse_hours_and_at_the_chosen_interval():
    db = _db()
    assert monitor.due_for_live_run(db, npt(2026, 11, 28, 13, 0))[0] is False     # Saturday
    assert monitor.due_for_live_run(db, npt(2026, 11, 30, 16, 0))[0] is False     # after 15:45
    assert monitor.due_for_live_run(db, NOW)[0] is True
    monitor.run_check(db, "scheduled", now_utc=NOW)
    db.conn.execute("UPDATE monitor_runs SET started_at = ?", (ta.npt_iso(NOW),))
    db.conn.commit()
    assert monitor.due_for_live_run(db, NOW + timedelta(minutes=2))[0] is False
    assert monitor.due_for_live_run(db, NOW + timedelta(minutes=5))[0] is True


# ------------------------------------------------------------------ notifications
def test_notifications_say_no_order_was_placed():
    sent = []
    send = lambda title, body: sent.append((title, body)) or True  # noqa: E731
    t = {"symbol": "NABIL", "side": "BUY", "qty_mode": "fixed", "quantity": 100, "operator": "<=",
         "target_price": 400.0, "start_date": None, "expiry_date": None, "market_price": 398.0,
         "market_date": "2026-11-30", "conflict": 0}
    assert monitor.notify_triggers([t], i18n.UI("en"), send) == 1
    assert sent[0][0] == "NEPSE condition met: NABIL"
    assert "Price Rs. 398.00, market date 2026-11-30. No order was placed." in sent[0][1]
    sent.clear()
    monitor.notify_triggers([t] * 3 + [{**t, "conflict": 1, "symbol": "NICA"}] + [t], i18n.UI("en"), send)
    assert len(sent) == 4 and "NICA" in sent[0][1] and sent[-1][1] == "2 more conditions met. Open the Trading agent page."
    sent.clear()
    monitor.notify_triggers([t], i18n.UI("ne"), send)
    assert "कुनै अर्डर राखिएको छैन" in sent[0][1] and "३९८.००" in sent[0][1]


# ------------------------------------------------------------------ simulation and demo (isolated)
def test_simulation_never_changes_the_real_database(tmp_path):
    db = _db(tmp_path / "real.db")
    iid = active(db)
    snap(db, {"NABIL": 450})
    before = [pd.read_sql_query(f"SELECT * FROM {t}", db.conn) for t in
              ("price_snapshots", "trade_instructions", "instruction_events", "instruction_triggers", "monitor_runs")]
    out = monitor.simulate(db, {"NABIL": 395.0}, npt(2026, 12, 1, 13, 0), date(2026, 12, 1))
    assert [t["instruction_id"] for t in out["run"]["new_triggers"]] == [iid]
    assert out["rows"][0]["status"] == "triggered" and out["run"]["new_triggers"][0]["simulated"] == 1
    after = [pd.read_sql_query(f"SELECT * FROM {t}", db.conn) for t in
             ("price_snapshots", "trade_instructions", "instruction_events", "instruction_triggers", "monitor_runs")]
    for b, a in zip(before, after):
        pd.testing.assert_frame_equal(b, a)
    assert db.instruction(iid)["status"] == "active"


def test_demo_is_isolated_and_replays_the_timeline(tmp_path, monkeypatch):
    from nepse import db as dbmod
    with pytest.raises(ValueError):
        monitor.build_demo(dbmod.DEFAULT_DB_PATH, log=lambda *_: None)
    monkeypatch.setenv("NEPSE_DB_PATH", str(tmp_path / "mine.db"))
    with pytest.raises(ValueError):
        monitor.build_demo(tmp_path / "mine.db", log=lambda *_: None)
    steps = monitor.build_demo(tmp_path / "demo.db", today=TODAY, log=lambda *_: None)
    assert [s["triggered"] for s in steps] == [[], ["A"], ["D (conflict)", "E (conflict)"], [], ["C"], ["B"]]
    assert steps[-1]["statuses"] == {"A": "triggered", "B": "triggered", "C": "triggered", "D": "triggered",
                                     "E": "triggered", "F": "expired"}
    demo = PortfolioDB(tmp_path / "demo.db")
    assert set(demo.latest_prices()["source"]) == {monitor.SIM_SOURCE} and demo.triggers()["simulated"].all()


# ------------------------------------------------------------------ the standalone script
def _script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_conditional_orders", ROOT / "scripts" / "run_conditional_orders.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_script_checks_notifies_and_never_creates_tasks(tmp_path, capsys, monkeypatch):
    path = tmp_path / "p.db"
    db = _db(path)
    iid = active(db)
    snap(db, {"NABIL": 398})
    sent = []
    s = _script()
    assert s.main(["--db", str(path), "--no-refresh"], now_utc=NOW, send=lambda t, b: sent.append(t) or True) == 0
    assert iid in capsys.readouterr().out and sent == ["NEPSE condition met: NABIL"]
    assert PortfolioDB(path).triggers()["notified"].tolist() == [1]
    # --live outside NEPSE hours exits at once without logging
    n = len(PortfolioDB(path).monitor_runs())
    assert s.main(["--db", str(path), "--live"], now_utc=npt(2026, 11, 28, 13, 0)) == 0
    assert len(PortfolioDB(path).monitor_runs()) == n
    # --print-schedule only prints (no schtasks call)
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not run a command"))
    assert s.main(["--db", str(path), "--print-schedule"]) == 0
    out = capsys.readouterr().out
    assert "NEPSE Conditional Orders" in out and "run_conditional_orders.py" in out and "--live" in out
    assert "NEPSE Portfolio Alerts" not in out


def test_script_demo_uses_its_own_file(tmp_path, capsys):
    assert _script().main(["--demo", "--demo-db", str(tmp_path / "d.db")]) == 0
    assert "Simulated (demo)" in capsys.readouterr().out and (tmp_path / "d.db").exists()


# ------------------------------------------------------------------ Phase 1 -> Phase 2 database upgrade
def test_phase1_database_is_upgraded_with_backup_and_data_kept(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    old_instr = _INSTR_TABLE.format(name="trade_instructions").replace(",'triggered'", "")
    old_events = _EVENTS_TABLE.format(name="instruction_events").replace(",'triggered'", "")
    c.executescript(old_instr + old_events)
    c.execute("INSERT INTO trade_instructions (id, status, symbol, side, qty_mode, quantity, operator, target_price,"
              " start_date, expiry_date, version, confirmed_version, confirmed_at, created_at, updated_at, status_at)"
              " VALUES ('TI-OLD', 'active', 'NABIL', 'BUY', 'fixed', 100, '<=', 400, '2026-11-30', '2026-12-30',"
              " 1, 1, ?, 'n', 'n', 'n')", (CONFIRMED,))
    c.execute("INSERT INTO instruction_events (instruction_id, at, event, to_status) VALUES ('TI-OLD', 'n', 'created', 'draft')")
    c.commit()
    c.close()
    db = PortfolioDB(path)
    assert (tmp_path / "old.db.bak").exists()
    assert "'triggered'" in db.conn.execute("SELECT sql FROM sqlite_master WHERE name = 'trade_instructions'").fetchone()[0]
    assert db.instruction("TI-OLD")["target_price"] == 400.0 and len(db.instruction_events("TI-OLD")) == 1
    with pytest.raises(sqlite3.DatabaseError):                         # append-only triggers recreated
        db.conn.execute("DELETE FROM instruction_events")
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
    snap(db, {"NABIL": 399})
    assert [t["instruction_id"] for t in check(db)["new_triggers"]] == ["TI-OLD"]
    db.conn.close()
    PortfolioDB(path)                                                  # opening again is a no-op


def test_monitor_messages_have_nepali_translations():
    import re
    from nepse.i18n_ne import NE
    strings = (set(monitor.REASONS.values()) | set(monitor.STATE_NAMES.values()) | set(monitor.NOTIFY_TEXT.values())
               | set(monitor.RUN_STATUS.values()) | {"Manual", "Script", "Scheduled", "Demo", "Disabled", "Missing"})
    assert sorted(s for s in strings if s not in NE) == []
    ph = lambda s: sorted(re.findall(r"\{(\w*)\}", s))  # noqa: E731
    assert [s for s in strings if ph(s) != ph(NE[s])] == []
