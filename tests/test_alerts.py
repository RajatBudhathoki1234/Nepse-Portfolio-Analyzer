"""Portfolio alerts: thresholds (hand-checked numbers), duplicate prevention, storage, locking,
failure handling, scheduling and the standalone script. No network, no Claude."""
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import pytest

from nepse import alerts, i18n
from nepse.db import PortfolioDB, utc_now_iso

ROOT = Path(__file__).parent.parent
NOW = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)


def _db(nabil=(600.0, 650.0), upper=(180.0, 182.0), fetched_at=None):
    """NABIL 100 units @ 500 (Commercial Banks), UPPER 50 @ 200 (Hydropower); prices = (ltp, prev_close)."""
    db = PortfolioDB(":memory:")
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
    db.add_transaction("2025-02-10", "UPPER", "BUY", 50, 200, 0)
    db.set_sector("NABIL", "Commercial Banks")
    db.set_sector("UPPER", "Hydropower")
    rows = {"symbol": [], "ltp": [], "prev_close": []}
    for sym, p in (("NABIL", nabil), ("UPPER", upper)):
        if p:
            rows["symbol"].append(sym), rows["ltp"].append(p[0]), rows["prev_close"].append(p[1])
    if rows["symbol"]:
        db.save_snapshot(pd.DataFrame(rows), "test", "2026-11-26", fetched_at or NOW.isoformat())
    return db


def _eval(db, cfg=None, **kw):
    valued, prices = alerts.portfolio_state(db)
    kw.setdefault("last_fetch", db.last_fetch_info())
    kw.setdefault("now_utc", NOW)
    found, checked = alerts.evaluate(valued, prices, cfg or alerts.default_config(), **kw)
    return {a["dedupe_key"]: a for a in found}, checked


# ------------------------------------------------------------ thresholds (hand-checked)
def test_price_drop_hand_checked_and_critical_at_twice_the_threshold():
    # NABIL 650 -> 600: 600/650 - 1 = -7.6923% (warning, below -5 but above -10)
    found, _ = _eval(_db())
    a = found["price_drop:NABIL:2026-11-26"]
    assert a["params"]["change_spct"] == pytest.approx(-7.6923, abs=1e-4) and a["severity"] == "warning"
    # 650 -> 585 = -10.00% exactly: critical
    found, _ = _eval(_db(nabil=(585.0, 650.0)))
    assert found["price_drop:NABIL:2026-11-26"]["severity"] == "critical"
    # UPPER 182 -> 180 = -1.10%: no alert
    assert not any(k.startswith("price_drop:UPPER") for k in found)


def test_price_drop_threshold_is_inclusive_and_configurable():
    found, _ = _eval(_db(nabil=(570.0, 600.0)))                 # exactly -5.00%
    assert "price_drop:NABIL:2026-11-26" in found
    found, _ = _eval(_db(nabil=(571.0, 600.0)))                 # -4.83%
    assert "price_drop:NABIL:2026-11-26" not in found
    cfg = alerts.default_config()
    cfg["price_drop"]["threshold"] = 4.0
    assert "price_drop:NABIL:2026-11-26" in _eval(_db(nabil=(571.0, 600.0)), cfg)[0]
    cfg["price_drop"]["enabled"] = False
    assert "price_drop:NABIL:2026-11-26" not in _eval(_db(), cfg)[0]


def test_price_rise_ten_percent_is_info():
    found, _ = _eval(_db(upper=(220.0, 200.0)))                 # +10.00%
    a = found["price_rise:UPPER:2026-11-26"]
    assert a["severity"] == "info" and a["params"]["change_spct"] == pytest.approx(10.0)


def test_portfolio_decline_hand_checked():
    # before: 100*650 + 50*182 = 74,100 ; now: 100*600 + 50*180 = 69,000 ; 69000/74100 - 1 = -6.8826%
    found, _ = _eval(_db())
    a = found["portfolio_decline:2026-11-26"]
    assert a["params"]["prev_value_rs"] == 74_100 and a["params"]["value_rs"] == 69_000
    assert a["params"]["change_spct"] == pytest.approx(-6.8826, abs=1e-4) and a["severity"] == "critical"
    found, _ = _eval(_db(nabil=(640.0, 650.0)))                 # 73,000 / 74,100 - 1 = -1.48%
    assert "portfolio_decline:2026-11-26" not in found


def test_stock_and_sector_concentration_hand_checked():
    # NABIL 60,000 of 69,000 = 86.957% ; UPPER 9,000 = 13.04%
    found, checked = _eval(_db())
    assert found["stock_concentration:NABIL"]["params"]["weight_pct"] == pytest.approx(86.9565, abs=1e-4)
    assert "stock_concentration:UPPER" not in found
    assert found["sector_concentration:Commercial Banks"]["params"]["weight_pct"] == pytest.approx(86.96, abs=0.01)
    assert {"stock_concentration", "sector_concentration"} <= checked


def test_unassigned_stocks_are_not_one_fake_sector():
    db = _db()
    db.set_sector("NABIL", "Unassigned")
    db.set_sector("UPPER", "Unassigned")
    found, _ = _eval(db)
    assert not any(k.startswith("sector_concentration") for k in found)


def test_risk_score_threshold_and_critical_level():
    found, _ = _eval(_db(), risk_score=59)
    assert "risk_score" not in found
    assert _eval(_db(), risk_score=60)[0]["risk_score"]["severity"] == "warning"
    assert _eval(_db(), risk_score=80)[0]["risk_score"]["severity"] == "critical"


def test_target_prices_above_and_below():
    db = _db()
    db.set_target("NABIL", 600, None)            # LTP 600 >= 600
    db.set_target("UPPER", None, 185)            # LTP 180 <= 185
    found, _ = _eval(db, targets=db.targets())
    assert found["target_above:NABIL:600"]["severity"] == "info"
    assert found["target_below:UPPER:185"]["severity"] == "warning"
    with pytest.raises(ValueError):
        db.set_target("NABIL", 500, 600)         # lower must be below upper
    with pytest.raises(ValueError):
        db.set_target("NABIL", None, None)


def test_missing_and_stale_prices():
    found, _ = _eval(_db(upper=None))
    assert found["missing_price:UPPER"]["severity"] == "warning"
    assert "price_drop:UPPER:2026-11-26" not in found          # never priced, never guessed
    found, _ = _eval(_db(nabil=None, upper=None))
    assert found["no_prices"]["severity"] == "critical" and len(found) == 1
    old = (NOW - timedelta(days=5)).isoformat()
    found, _ = _eval(_db(fetched_at=old))
    assert found["stale_prices"]["params"]["age_n"] == 5


def test_negative_news_uses_saved_results_and_confidence_filter():
    db = _db()
    db.add_article({"id": "a1", "source": "ShareSansar", "title": "NABIL faces penalty", "published_at": "2026-11-25",
                    "body": "", "fetched_at": utc_now_iso()})
    db.add_article({"id": "a2", "source": "ShareSansar", "title": "UPPER project delayed", "published_at": "2026-11-25",
                    "body": "", "fetched_at": utc_now_iso()})
    from nepse import news
    db.save_cached(news.cache_key("a1", "English"), {"sentiment": "negative", "confidence": "high", "symbols": ["NABIL"]})
    db.save_cached(news.cache_key("a2", "English"), {"sentiment": "negative", "confidence": "medium", "symbols": []})
    valued, _ = alerts.portfolio_state(db)
    items = alerts.negative_news(db, valued, 3, NOW)
    assert {(i["id"], i["symbol"]) for i in items} == {("a1", "NABIL"), ("a2", "UPPER")}
    found, _ = _eval(db, news_items=items)                       # default: high confidence only
    assert "negative_news:a1:NABIL" in found and "negative_news:a2:UPPER" not in found
    assert alerts.negative_news(db, valued, 3, NOW + timedelta(days=10)) == []   # too old


# ------------------------------------------------------------ storage, duplicates, statuses
def test_run_twice_stores_each_event_once_and_keeps_transactions():
    db = _db()
    before = db.transactions().copy()
    r1 = alerts.run_check(db, "manual", now_utc=NOW)
    r2 = alerts.run_check(db, "manual", now_utc=NOW)
    assert r1["status"] == r2["status"] == "ok"
    assert r1["new"] > 0 and r2["new"] == 0
    assert len(db.alerts()) == r1["new"]
    pd.testing.assert_frame_equal(db.transactions(), before)


def test_condition_resolves_when_it_clears_and_can_fire_again():
    db = _db()
    alerts.run_check(db, "manual", now_utc=NOW)
    assert db.alerts()["dedupe_key"].eq("stock_concentration:NABIL").sum() == 1
    cfg = alerts.default_config()
    cfg["stock_concentration"]["threshold"] = 95.0
    alerts.save_config(db.set_setting, cfg)
    r = alerts.run_check(db, "manual", now_utc=NOW)
    a = db.alerts()
    assert r["resolved"] >= 1 and a.loc[a["dedupe_key"] == "stock_concentration:NABIL", "resolved_at"].notna().all()
    alerts.save_config(db.set_setting, alerts.default_config())
    alerts.run_check(db, "manual", now_utc=NOW)
    assert db.alerts()["dedupe_key"].eq("stock_concentration:NABIL").sum() == 2   # a new event


def test_rule_that_cannot_be_checked_keeps_its_open_alerts():
    db = _db()
    alerts.run_check(db, "manual", now_utc=NOW)
    db.conn.execute("DELETE FROM price_snapshots")                # no prices: concentration unknown
    db.conn.commit()
    alerts.run_check(db, "manual", now_utc=NOW)
    a = db.alerts()
    assert a.loc[a["dedupe_key"] == "stock_concentration:NABIL", "resolved_at"].isna().all()
    assert "no_prices" in set(a["dedupe_key"])


def test_statuses_filters_and_unread_count():
    db = _db()
    alerts.run_check(db, "manual", now_utc=NOW)
    a = db.alerts()
    n = len(a)
    assert db.unread_alert_count() == n
    first = int(a.iloc[0]["id"])
    db.set_alert_status([first], "read")
    db.set_alert_status([int(a.iloc[1]["id"])], "acknowledged")
    assert db.unread_alert_count() == n - 2
    assert len(db.alerts(status=["acknowledged"])) == 1
    assert set(db.alerts(symbols=["NABIL"])["symbol"]) == {"NABIL"}
    assert set(db.alerts(severity=["critical"])["severity"]) <= {"critical"}
    today = utc_now_iso()[:10]
    assert len(db.alerts(start=today, end=today)) == n and db.alerts(end="2000-01-01").empty
    with pytest.raises(ValueError):
        db.set_alert_status([first], "deleted")


def test_acknowledged_event_does_not_come_back():
    db = _db()
    alerts.run_check(db, "manual", now_utc=NOW)
    db.set_alert_status(list(db.alerts()["id"]), "acknowledged")
    assert alerts.run_check(db, "manual", now_utc=NOW)["new"] == 0


def test_config_validation_falls_back_to_defaults():
    cfg = alerts.check_config({"price_drop": {"threshold": 500, "enabled": "yes"},
                               "stale_data": {"days": "abc"}, "negative_news": {"min_confidence": "maybe"},
                               "risk_score": {"threshold": 70}})
    assert cfg["price_drop"] == {"enabled": True, "threshold": 5.0}
    assert cfg["stale_data"]["days"] == 4 and cfg["negative_news"]["min_confidence"] == "high"
    assert cfg["risk_score"]["threshold"] == 70
    db = PortfolioDB(":memory:")
    db.set_setting(alerts.CONFIG_KEY, "not json")
    assert alerts.load_config(db.get_setting) == alerts.default_config()


# ------------------------------------------------------------ locking and failures
def test_overlapping_runs_are_prevented():
    db = _db()
    assert db.acquire_alert_lock("other")
    assert not db.acquire_alert_lock("me")
    r = alerts.run_check(db, "manual", now_utc=NOW)
    assert r["status"] == "skipped" and db.alerts().empty
    assert db.last_alert_run()["status"] == "skipped"
    db.release_alert_lock("other")
    assert alerts.run_check(db, "manual", now_utc=NOW)["status"] == "ok"


def test_stale_lock_from_a_crashed_run_is_taken_over():
    db = _db()
    db.conn.execute("INSERT INTO alert_lock (id, holder, acquired_at) VALUES (1, 'crashed', '2000-01-01T00:00:00+00:00')")
    db.conn.commit()
    assert alerts.run_check(db, "manual", now_utc=NOW)["status"] == "ok"


def test_price_download_failure_is_recorded_and_saved_prices_used():
    db = _db()

    def boom():
        raise ConnectionError("network down")
    r = alerts.run_check(db, "script", refresh=True, fetch=boom, now_utc=NOW)
    assert r["status"] == "ok" and not r["refreshed"] and "Price download failed" in r["message"]
    assert r["new"] > 0


def test_unexpected_error_is_recorded_and_lock_released(monkeypatch):
    db = _db()
    monkeypatch.setattr(alerts, "evaluate", lambda *a, **k: 1 / 0)
    r = alerts.run_check(db, "script", now_utc=NOW)
    assert r["status"] == "failed" and "ZeroDivisionError" in r["message"]
    run = db.last_alert_run()
    assert run["status"] == "failed" and run["finished_at"]
    assert db.acquire_alert_lock("next")                         # lock was released


# ------------------------------------------------------------ scheduling (Nepal time)
def test_npt_schedule_converts_to_the_computer_clock():
    # 15:45 NPT = 10:00 UTC, same weekday
    assert alerts.npt_to_local("15:45", timezone.utc)[0] == ("SUN", "10:00")
    # 03:00 NPT is 21:15 UTC the day before
    assert alerts.npt_to_local("03:00", timezone.utc)[0] == ("SAT", "21:15")
    cmd = alerts.schtasks_command("py.exe", "run_alerts.py", "x.db", "15:45", timezone(timedelta(hours=5, minutes=45)))
    assert "/D SUN,MON,TUE,WED,THU" in cmd and "/ST 15:45" in cmd and "--scheduled" in cmd


def test_schedule_command_respects_the_schtasks_261_character_limit():
    from nepse.db import DEFAULT_DB_PATH
    py = r"C:\Users\someone\AppData\Local\Programs\Python\Python312\python.exe"
    script = str(ROOT / "scripts" / "run_alerts.py")
    cmd = alerts.schtasks_command(py, script, str(DEFAULT_DB_PATH), "15:45", timezone.utc)
    assert cmd.startswith("schtasks") and "--db" not in cmd                 # default database: no --db
    tr = cmd.split('/TR "', 1)[1].rsplit('" /F', 1)[0].replace('\\"', '"')
    assert len(tr) <= alerts.SCHTASKS_TR_MAX
    long_db = "C:\\" + "very_long_folder_name\\" * 8 + "portfolio.db"
    cmd = alerts.schtasks_command(py, script, long_db, "15:45", timezone.utc)
    assert cmd.startswith("Register-ScheduledTask") and long_db in cmd and "-At 10:00" in cmd
    assert "-DaysOfWeek Sunday,Monday,Tuesday,Wednesday,Thursday" in cmd


def test_scheduled_run_only_after_close_and_once_per_session():
    db = _db()
    thu_before = datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc)      # Thu 13:45 NPT, still open
    due, why = alerts.due_for_scheduled_run(db, thu_before)
    assert due  # the last settled close is Wednesday's, never checked yet
    thu_after = datetime(2026, 11, 26, 10, 0, tzinfo=timezone.utc)      # Thu 15:45 NPT
    assert alerts.due_for_scheduled_run(db, thu_after)[0]
    run = db.start_run("scheduled")
    db.finish_run(run, "ok")
    db.conn.execute("UPDATE alert_runs SET started_at = ? WHERE id = ?", (thu_after.isoformat(), run))
    db.conn.commit()
    assert not alerts.due_for_scheduled_run(db, thu_after + timedelta(hours=2))[0]


def test_task_status_reports_missing_and_active():
    class P:
        def __init__(self, rc, out=""):
            self.returncode, self.stdout, self.stderr = rc, out, "ERROR: not found"
    if alerts.platform.system() != "Windows":
        pytest.skip("Task Scheduler is Windows only")
    assert alerts.task_status(run=lambda *a, **k: P(1))["state"] == "missing"
    out = "Status: Ready\nNext Run Time: 30/11/2026 10:00:00\nScheduled Task State: Enabled\n"
    st = alerts.task_status(run=lambda *a, **k: P(0, out))
    assert st["state"] == "active" and st["next_run"].startswith("30/11/2026")


# ------------------------------------------------------------ display and script
def test_render_in_both_languages():
    db = _db()
    found, _ = _eval(db)
    a = found["price_drop:NABIL:2026-11-26"]
    en = alerts.render(a, i18n.UI("en"))
    assert en == ("NABIL is down -7.69% since the previous close (Rs. 650.00 to Rs. 600.00). "
                  "Rule: a fall of 5.00% or more.")
    ne = alerts.render(a, i18n.UI("ne"))
    assert "-७.६९%" in ne and "रु. ६५०.००" in ne


def test_standalone_script_on_a_copy_of_demo_style_data(tmp_path, capsys):
    import importlib.util
    dbp = tmp_path / "demo.db"
    src = _db()
    dst = __import__("sqlite3").connect(str(dbp))
    src.conn.backup(dst)
    dst.close()
    spec = importlib.util.spec_from_file_location("run_alerts", ROOT / "scripts" / "run_alerts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--db", str(dbp), "--no-refresh"]) == 0
    out = capsys.readouterr().out
    assert "ok:" in out and "NABIL" in out
    assert mod.main(["--db", str(dbp), "--no-refresh"]) == 0
    assert "0 new" in capsys.readouterr().out
    assert mod.main(["--db", str(dbp), "--print-schedule"]) == 0
    out = capsys.readouterr().out
    assert "schtasks /Create" in out or "Register-ScheduledTask" in out


# ------------------------------------------------------------ live monitoring (during NEPSE hours)
SUN_NOON_NPT = datetime(2026, 11, 29, 6, 15, tzinfo=timezone.utc)      # Sunday 12:00 Nepal time


def test_live_window_is_nepal_trading_hours():
    assert alerts.in_live_window(SUN_NOON_NPT)
    assert alerts.in_live_window(datetime(2026, 11, 29, 5, 15, tzinfo=timezone.utc))      # 11:00 NPT opens
    assert not alerts.in_live_window(datetime(2026, 11, 29, 5, 14, tzinfo=timezone.utc))  # 10:59
    assert alerts.in_live_window(datetime(2026, 11, 29, 9, 59, tzinfo=timezone.utc))      # 15:44 settle window
    assert not alerts.in_live_window(datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc))  # 15:45
    assert not alerts.in_live_window(datetime(2026, 11, 27, 6, 15, tzinfo=timezone.utc))  # Friday


def test_live_run_respects_the_chosen_interval():
    db = _db()
    assert alerts.due_for_live_run(db, SUN_NOON_NPT)[0]
    rid = db.start_run("scheduled")
    db.finish_run(rid, "ok")
    db.conn.execute("UPDATE alert_runs SET started_at = ? WHERE id = ?", (SUN_NOON_NPT.isoformat(), rid))
    db.conn.commit()
    assert not alerts.due_for_live_run(db, SUN_NOON_NPT + timedelta(minutes=3))[0]
    assert alerts.due_for_live_run(db, SUN_NOON_NPT + timedelta(minutes=5))[0]
    db.set_setting(alerts.INTERVAL_KEY, "15")
    assert not alerts.due_for_live_run(db, SUN_NOON_NPT + timedelta(minutes=10))[0]
    db.set_setting(alerts.INTERVAL_KEY, "7")                                   # not offered: default 5
    assert alerts.live_interval(db.get_setting) == 5


def test_identical_download_is_not_saved_again():
    db = _db(fetched_at=SUN_NOON_NPT.isoformat())
    saved = db.latest_prices()
    same = saved[["symbol", "ltp", "prev_close"]].copy()
    assert alerts.same_as_saved(same, "2026-11-26", saved, db.last_fetch_info(), now_utc=SUN_NOON_NPT)
    moved = same.assign(ltp=same["ltp"] + [1, 0])
    assert not alerts.same_as_saved(moved, "2026-11-26", saved, db.last_fetch_info(), now_utc=SUN_NOON_NPT)
    assert not alerts.same_as_saved(same, "2026-11-29", saved, db.last_fetch_info(), now_utc=SUN_NOON_NPT)
    assert not alerts.same_as_saved(same, "2026-11-26", saved, db.last_fetch_info(),
                                    now_utc=SUN_NOON_NPT + timedelta(days=1))   # old: re-save, honest age

    class R:
        prices, source, market_as_of, fetched_at = same, "test", "2026-11-26", SUN_NOON_NPT.isoformat()
    n = len(db.conn.execute("SELECT id FROM price_snapshots").fetchall())
    r = alerts.run_check(db, "scheduled", refresh=True, fetch=lambda: R, now_utc=SUN_NOON_NPT)
    assert r["status"] == "ok" and "unchanged" in r["message"]
    assert len(db.conn.execute("SELECT id FROM price_snapshots").fetchall()) == n


def test_new_alerts_are_returned_and_notified_most_severe_first():
    db = _db()
    r = alerts.run_check(db, "scheduled", now_utc=NOW)
    assert len(r["new_alerts"]) == r["new"] > 0
    sent = []
    n = alerts.notify_new(r["new_alerts"], i18n.UI("en"), send=lambda t, b: sent.append((t, b)) or True)
    assert n == len(sent) == min(r["new"], alerts.MAX_TOASTS) + (r["new"] > alerts.MAX_TOASTS)
    assert sent[0][0] == "NEPSE alert: Critical"                      # portfolio -6.88% is critical
    if r["new"] > alerts.MAX_TOASTS:
        assert "more new alerts" in sent[-1][1]
    assert alerts.run_check(db, "scheduled", now_utc=NOW)["new_alerts"] == []   # nothing new, nothing sent


def test_notification_failure_never_breaks(monkeypatch):
    def boom(*a, **k):
        raise OSError("no powershell")
    monkeypatch.setattr(alerts.platform, "system", lambda: "Windows")
    assert alerts.toast("t", "b", run=boom) is False


def _script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_alerts_live", ROOT / "scripts" / "run_alerts.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_live_script_outside_hours_exits_without_touching_the_database(tmp_path):
    dbp = tmp_path / "never.db"
    assert _script().main(["--live", "--db", str(dbp)], now_utc=datetime(2026, 11, 27, 6, 15, tzinfo=timezone.utc)) == 0
    assert not dbp.exists()


def test_live_script_in_hours_downloads_checks_and_notifies(tmp_path, monkeypatch, capsys):
    from nepse import market
    dbp = tmp_path / "live.db"
    dst = __import__("sqlite3").connect(str(dbp))
    _db().conn.backup(dst)
    dst.close()

    class R:
        prices = pd.DataFrame({"symbol": ["NABIL", "UPPER"], "ltp": [560.0, 180.0], "prev_close": [600.0, 182.0]})
        source, market_as_of, fetched_at = "test", "2026-11-29", SUN_NOON_NPT.isoformat()
    monkeypatch.setattr(market, "fetch_latest_prices", lambda: R)
    toasts = []
    monkeypatch.setattr(alerts, "toast", lambda t, b, **k: toasts.append(t) or True)
    mod = _script()
    assert mod.main(["--live", "--db", str(dbp)], now_utc=SUN_NOON_NPT) == 0
    out = capsys.readouterr().out
    assert "NABIL is down -6.67%" in out and toasts                  # 600 -> 560, downloaded this run
    assert mod.main(["--live", "--db", str(dbp)], now_utc=SUN_NOON_NPT + timedelta(minutes=2)) == 0
    assert capsys.readouterr().out == ""                             # interval not reached: silent
    db = PortfolioDB(dbp)
    assert db.last_alert_run()["trigger"] == "scheduled" and len(db.alert_runs()) == 1
