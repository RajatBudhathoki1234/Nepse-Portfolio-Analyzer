"""Phase 5: the background agent - Nepal-time scheduling (incl. US daylight saving), preflight guards, retries,
lock recovery with process checks, interrupted runs, restart without duplicates, no replay after sleep, simulated
data refused, emergency stops, notifications (pending / sent / failed / suppressed), task commands (never run),
status evidence, real separate OS processes with Streamlit closed. Isolated temporary databases only; no network;
no Windows notification is shown (send is faked or notifications are off)."""
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from nepse import agent, alerts, market, monitor, paper, tms
from nepse import trading_agent as ta
from nepse.db import PortfolioDB

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "run_conditional_orders.py"
TODAY = ta.today_npt()
D1, D2 = monitor.next_trading_days(TODAY, 2)
UI = __import__("nepse.i18n", fromlist=["UI"]).UI("en")


def at(day, hh, mm=0):
    return monitor.at_npt(day, hh, mm)


@pytest.fixture
def db(tmp_path):
    d = PortfolioDB(tmp_path / "agent.db")
    d.set_setting("auto_refresh", "0")
    yield d
    d.conn.close()


def instr(db, auth=False, **f):
    base = {"symbol": "NABIL", "side": "BUY", "quantity": 10, "operator": "<=", "target_price": 400.0,
            "start_date": TODAY.isoformat(), "expiry_date": (TODAY + timedelta(days=60)).isoformat()}
    base.update(f)
    iid = ta.create_draft(db, base)
    c = ta.build_context(db)
    ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    if auth:
        paper.authorize(db, iid)
    return iid


def snap(db, now, prices, md=None, source="ShareSansar"):
    db.save_snapshot(pd.DataFrame({"symbol": list(prices), "ltp": [float(v) for v in prices.values()]}), source,
                     (md or now.astimezone(agent.NPT).date()).isoformat(),
                     (now - timedelta(minutes=1)).replace(microsecond=0).isoformat())


class Sender:
    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    def __call__(self, title, body):
        self.sent.append((title, body))
        if isinstance(self.ok, Exception):
            raise self.ok
        return self.ok


def live(db, now, send=None, refresh=False, fetch=None, sleeps=None):
    return agent.run_live(db, now, refresh=refresh, fetch=fetch, sleep=(sleeps.append if sleeps is not None else (lambda s: None)),
                          send=send or Sender(), ui=UI)


# ------------------------------------------------------------------ Nepal time, daylight saving, next check
def test_constants_match_the_rest_of_the_app():
    assert agent.TRADING_WEEKDAYS == market.TRADING_WEEKDAYS
    assert agent.WINDOW == (alerts.LIVE_START_NPT, alerts.LIVE_END_NPT) and agent.WINDOW[0] == market.SESSION_OPEN
    assert agent.TASK_NAME == monitor.TASK_NAME != alerts.TASK_NAME


@pytest.mark.parametrize("utc, inside", [
    (datetime(2026, 11, 29, 5, 15, tzinfo=timezone.utc), True),     # Sun 11:00 NPT
    (datetime(2026, 11, 29, 5, 14, tzinfo=timezone.utc), False),    # Sun 10:59
    (datetime(2026, 11, 29, 9, 59, tzinfo=timezone.utc), True),     # Sun 15:44
    (datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc), False),    # Sun 15:45
    (datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc), False),      # Fri
    (datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc), False),      # Sat
    (datetime(2026, 12, 3, 23, 30, tzinfo=timezone.utc), False),    # Thu 18:30 UTC-day / Fri 05:15 NPT
])
def test_window_is_nepal_time(utc, inside):
    assert agent.in_window(utc) is inside


@pytest.mark.parametrize("npt_day", ["2026-03-09", "2026-11-02"])    # Mondays after US DST starts / ends
def test_us_daylight_saving_never_moves_the_nepal_window(npt_day):
    ny = ZoneInfo("America/New_York")
    day = datetime.fromisoformat(npt_day).date()
    start = datetime.combine(day - timedelta(days=2), datetime.min.time(), ny)   # task ticks from local midnight
    ticks = [start.astimezone(timezone.utc) + timedelta(minutes=5 * i) for i in range(4 * 24 * 12)]
    inside = [t for t in ticks if agent.in_window(t) and t.astimezone(agent.NPT).date() == day]
    assert len(inside) == 57                                                     # 11:00 ... 15:40 every 5 min
    assert inside[0].astimezone(agent.NPT).strftime("%H:%M") == "11:00"
    before = datetime(2026, 3, 5, 5, 15, tzinfo=timezone.utc).astimezone(ny).hour   # 11:00 NPT in local time
    after = datetime(2026, 3, 9, 5, 15, tzinfo=timezone.utc).astimezone(ny).hour
    assert after == before + 1                       # the local clock moved; the Nepal window did not


def test_next_expected_check(db):
    db.set_setting(monitor.INTERVAL_KEY, "10")
    assert agent.next_check(db, at(D1, 13, 2)) == at(D1, 13, 5)                 # next 5-minute task tick
    rid = db.start_monitor_run("scheduled", ta.npt_iso(at(D1, 13, 0)))
    db.finish_monitor_run(rid, ta.npt_iso(at(D1, 13, 0)), "ok")
    assert agent.next_check(db, at(D1, 13, 2)) == at(D1, 13, 10)                # interval 10 minutes
    nxt = agent.next_check(db, at(D1, 16, 0))
    assert nxt.astimezone(agent.NPT).strftime("%H:%M") == "11:00" and nxt > at(D1, 16, 0)
    agent.set_closed_dates(db, [monitor.next_trading_days(D1, 1)[0].isoformat()])
    assert agent.next_check(db, at(D1, 16, 0)).astimezone(agent.NPT).date() == monitor.next_trading_days(D1, 2)[1]
    agent.set_paused(db, True)
    assert agent.next_check(db, at(D1, 13, 2)) is None


# ------------------------------------------------------------------ preflight (production guards)
def test_preflight_guards_and_heartbeats(tmp_path, monkeypatch):
    missing = tmp_path / "none.db"
    assert agent.preflight(missing, at(D1, 12)) == (False, "missing") and not missing.exists()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / "Downloads" / "copy" / "data").mkdir(parents=True)
    dl = tmp_path / "Downloads" / "copy" / "data" / "portfolio.db"
    PortfolioDB(dl).conn.close()
    assert agent.preflight(dl, at(D1, 12))[1] == "downloads"
    named = tmp_path / "my_demo.db"
    PortfolioDB(named).conn.close()
    assert agent.preflight(named, at(D1, 12))[1] == "demo"
    p = tmp_path / "real.db"
    d = PortfolioDB(p)
    d.set_setting("database_kind", "demo")
    assert agent.preflight(p, at(D1, 12)) == (False, "demo")
    d.set_setting("database_kind", "")
    assert agent.preflight(p, at(D1, 10, 59)) == (False, "outside_hours")
    assert agent.read_heartbeat(d)["state"] == "outside_hours" and d.monitor_runs().empty
    agent.set_paused(d, True)
    assert agent.preflight(p, at(D1, 12)) == (False, "paused")
    agent.set_paused(d, False)
    agent.set_closed_dates(d, [D1.isoformat(), "not-a-date"])
    assert agent.closed_dates(d.get_setting(agent.CLOSED_KEY)) == [D1.isoformat()]
    assert agent.preflight(p, at(D1, 12)) == (False, "closed_date")
    assert agent.preflight(p, at(D2, 12)) == (True, "due")
    d.conn.close()


def test_closure_dates_never_make_old_prices_fresh(db):
    snap(db, at(D1, 15, 10), {"NABIL": 390}, md=D1)                              # D1's closing price
    now = at(D2, 12)
    before = monitor.freshness(monitor.snapshots(db)["NABIL"], now)
    agent.set_closed_dates(db, [D2.isoformat()])
    assert monitor.freshness(monitor.snapshots(db)["NABIL"], now) == before
    assert before[0] == "stale_market_date"


# ------------------------------------------------------------------ retries, failures, locks, recovery
def test_bounded_download_retries(db):
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ConnectionError("offline")
        return type("R", (), {"prices": pd.DataFrame({"symbol": ["NABIL"], "ltp": [450.0]}), "source": "ShareSansar",
                              "market_as_of": D1.isoformat(), "fetched_at": at(D1, 12).isoformat()})()
    r = live(db, at(D1, 12, 1), refresh=True, fetch=flaky, sleeps=sleeps)
    assert len(calls) == 3 and sleeps == list(agent.RETRY_DELAYS) and r["refreshed"] and not r["download_failed"]
    calls.clear(), sleeps.clear()
    r = live(db, at(D1, 12, 6), refresh=True, fetch=lambda: (_ for _ in ()).throw(ConnectionError("down")), sleeps=sleeps)
    assert r["status"] == "ok" and r["download_failed"] and len(r["attempts"]) == 3 and sleeps == [10, 30]
    assert agent.read_heartbeat(db)["state"] == "download_failed"


def test_persistent_failure_notified_once_then_recovered(db):
    s = Sender()
    down = lambda: (_ for _ in ()).throw(ConnectionError("down"))  # noqa: E731
    for mm in (5, 10, 15, 20):
        live(db, at(D1, 12, mm), s, refresh=True, fetch=down)
    titles = [t for t, _ in s.sent]
    assert titles.count("NEPSE monitoring problem") == 1
    snap(db, at(D1, 12, 25), {"NABIL": 450})
    live(db, at(D1, 12, 25), s, refresh=False)
    assert [t for t, _ in s.sent].count("NEPSE monitoring recovered") == 1
    assert json.loads(db.get_setting(agent.FAIL_KEY))["count"] == 0


def test_unsent_failure_notice_is_closed_when_monitoring_recovers(db):
    down = lambda: (_ for _ in ()).throw(ConnectionError("down"))  # noqa: E731
    for mm in (5, 10, 15):
        live(db, at(D1, 12, mm), Sender(ok=False), refresh=True, fetch=down)
    snap(db, at(D1, 12, 30), {"NABIL": 450})
    live(db, at(D1, 12, 30), Sender(), refresh=False)
    n = agent.notifications(db).set_index("kind")
    assert n.loc["failure", "status"] == "suppressed" and "resolved" in n.loc["failure", "detail"]


def test_database_locked_is_retried(db, monkeypatch):
    real, calls, sleeps = monitor.run_check, [], []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            return {"status": "failed", "message": "Check failed: OperationalError: database is locked",
                    "new_triggers": [], "run_id": None}
        return real(*a, **k)
    monkeypatch.setattr(monitor, "run_check", flaky)
    r = live(db, at(D1, 12), sleeps=sleeps)
    assert len(calls) == 2 and sleeps == [agent.LOCKED_DELAY] and r["status"] == "ok"


def _dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def _put_lock(db, name, holder, age_s=3600):
    t = (datetime.now(timezone.utc) - timedelta(seconds=age_s)).replace(microsecond=0).isoformat()
    db.conn.execute("INSERT OR REPLACE INTO job_locks (name, holder, acquired_at) VALUES (?,?,?)", (name, holder, t))
    db.conn.commit()


def test_lock_recovery_checks_the_owner_process(db):
    _put_lock(db, monitor.JOB_NAME, f"scheduled:{os.getpid()}:0")              # live Python owner: never released
    assert agent.recover_lock(db, monitor.JOB_NAME) == "active"
    assert db.conn.execute("SELECT 1 FROM job_locks").fetchone()
    pid = _dead_pid()
    alive, _ = agent.process_info(pid)
    assert alive is False
    _put_lock(db, monitor.JOB_NAME, f"scheduled:{pid}:0", age_s=5)            # dead but within the grace period
    assert agent.recover_lock(db, monitor.JOB_NAME) == "active"
    _put_lock(db, monitor.JOB_NAME, f"scheduled:{pid}:0")                     # dead and old: recovered
    assert agent.recover_lock(db, monitor.JOB_NAME) == "recovered"
    assert agent.events(db).iloc[0]["event"] == "lock_recovered"
    _put_lock(db, paper.JOB_NAME, "paper:4242:0")                             # PID reused by another program
    assert agent.recover_lock(db, paper.JOB_NAME, info=lambda p: (True, "notepad.exe")) == "recovered"
    _put_lock(db, paper.JOB_NAME, "weird-holder")
    assert agent.recover_lock(db, paper.JOB_NAME) == "unknown"
    assert agent.process_info(os.getpid())[0] is True and "python" in agent.process_info(os.getpid())[1]


def test_interrupted_run_is_marked_and_does_not_block_the_next_check(db):
    db.conn.execute("INSERT INTO monitor_runs (started_at, trigger, status) VALUES (?, 'scheduled', 'running')",
                    (ta.npt_iso(at(D1, 12, 0)),))
    db.conn.commit()
    _put_lock(db, monitor.JOB_NAME, f"scheduled:{_dead_pid()}:0")
    snap(db, at(D1, 12, 2), {"NABIL": 450})
    r = live(db, at(D1, 12, 2))
    assert r["status"] == "ok"
    st = db.monitor_runs()["status"].tolist()
    assert "interrupted" in st and st[0] == "ok"


def test_another_agent_process_running_is_respected(db):
    _put_lock(db, agent.JOB_NAME, f"agent:{os.getpid()}:0")
    r = live(db, at(D1, 12))
    assert r["status"] == "busy" and db.monitor_runs().empty
    assert agent.status(db, at(D1, 12))["process_running"] is True


# ------------------------------------------------------------------ data safety
def test_restart_never_duplicates_triggers_trades_or_notifications(db, tmp_path):
    instr(db, auth=True)
    paper.account(db)
    paper.set_enabled(db, True)
    snap(db, at(D1, 12), {"NABIL": 395})
    s = Sender()
    live(db, at(D1, 12), s)
    counts = (len(db.triggers()), len(paper.orders(db)), len(agent.notifications(db)), len(s.sent))
    assert counts[:2] == (1, 1)
    db.conn.close()
    again = PortfolioDB(tmp_path / "agent.db")                     # "restart"
    try:
        snap(again, at(D1, 12, 5), {"NABIL": 394})
        live(again, at(D1, 12, 5), s)
        assert (len(again.triggers()), len(paper.orders(again)), len(agent.notifications(again)), len(s.sent)) == counts
        assert again.transactions().empty
    finally:
        again.conn.close()
    db.conn = sqlite3.connect(":memory:")


def test_no_replay_after_sleep_or_shutdown(db):
    instr(db, auth=True)
    paper.account(db)
    paper.set_enabled(db, True)
    snap(db, at(D1, 15, 10), {"NABIL": 390}, md=D1)            # met at yesterday's close, while the PC was asleep
    r = live(db, at(D2, 11, 5), refresh=True, fetch=lambda: (_ for _ in ()).throw(ConnectionError("still offline")))
    assert r["new_triggers"] == [] and paper.orders(db).empty
    snap(db, at(D2, 11, 10), {"NABIL": 420})                   # back online: today's price is not met
    r = live(db, at(D2, 11, 10))
    assert r["new_triggers"] == [] and paper.orders(db).empty


def test_simulated_prices_never_trigger_in_production(db):
    instr(db, auth=True)
    paper.account(db)
    paper.set_enabled(db, True)
    snap(db, at(D1, 12), {"NABIL": 390}, source=monitor.SIM_SOURCE)
    r = live(db, at(D1, 12))
    assert r["new_triggers"] == [] and paper.orders(db).empty
    assert db.monitor_state()[db.instructions().iloc[0]["id"]]["last_reason"] == "simulated_price"


def test_emergency_stops_are_separate_and_respected(db):
    instr(db, auth=True)
    paper.account(db)
    paper.set_enabled(db, True)
    paper.emergency_stop(db, True)
    tms.set_halt(db, True)
    snap(db, at(D1, 12), {"NABIL": 395})
    s = Sender()
    live(db, at(D1, 12), s)
    assert paper.orders(db)["reason"].tolist() == ["halted"]
    kinds = set(agent.notifications(db)["kind"])
    assert "paper_rejected" in kinds and "tms_ready" not in kinds
    paper.emergency_stop(db, False)
    assert tms.halted(db)                                       # one stop never releases the other


def test_tms_opportunity_is_notified_but_tms_is_never_touched(db):
    instr(db)                                                   # not paper-authorized
    snap(db, at(D1, 12), {"NABIL": 395})
    live(db, at(D1, 12))
    assert set(agent.notifications(db)["kind"]) == {"condition_met", "tms_ready"}
    assert tms.preparations(db).empty and tms.events(db).empty and tms.connection_checks(db).empty
    import inspect
    src = inspect.getsource(agent)
    for banned in ("open_tms", "webbrowser", "check_reachability", "tms.prepare(", "playwright", "requests.post"):
        assert banned not in src


# ------------------------------------------------------------------ notifications
def _events(db, n):
    for i in range(n):
        instr(db, symbol=f"SYM{i}", target_price=100.0)
    snap(db, at(D1, 12), {f"SYM{i}": 90 for i in range(n)})


def test_cap_per_check_suppresses_the_rest_with_one_summary(db):
    _events(db, 3)                                              # 3 conditions + 3 TMS opportunities
    s = Sender()
    live(db, at(D1, 12), s)
    st = agent.notifications(db)["status"].value_counts().to_dict()
    assert len(s.sent) == agent.MAX_PER_RUN + 1 and st["sent"] == 4 and st["suppressed"] == 3
    assert s.sent[-1][0] == "NEPSE: 3 more updates"


def test_failed_notification_retried_once_after_a_pause_never_spammed(db):
    _events(db, 1)
    bad = Sender(ok=False)
    live(db, at(D1, 12), bad)
    n = agent.notifications(db)
    assert set(n["status"]) == {"failed"} and set(n["attempts"]) == {1}
    agent.deliver(db, bad, at(D1, 12, 5), UI)                   # too soon: no retry
    assert set(agent.notifications(db)["attempts"]) == {1}
    agent.deliver(db, bad, at(D1, 12, 15), UI)                  # one retry
    agent.deliver(db, bad, at(D1, 12, 30), UI)                  # never a third
    assert set(agent.notifications(db)["attempts"]) == {2} and len(bad.sent) == 4


def test_send_exception_and_interrupted_send_are_failed_not_repeated(db):
    _events(db, 1)
    live(db, at(D1, 12), Sender(ok=RuntimeError("no toast")))
    assert "RuntimeError" in agent.notifications(db).iloc[0]["detail"]
    db.conn.execute("UPDATE agent_notifications SET status = 'sending', last_attempt_at = ?",
                    (ta.npt_iso(at(D1, 12)),))
    db.conn.commit()
    s = Sender()
    agent.deliver(db, s, at(D1, 12, 20), UI)
    n = agent.notifications(db)
    assert s.sent == [] and set(n["status"]) == {"failed"} and n.iloc[0]["detail"].startswith("interrupted")


def test_notifications_off_and_private_mode(db):
    _events(db, 1)
    db.set_setting(monitor.NOTIFY_KEY, "0")
    s = Sender()
    live(db, at(D1, 12), s)
    assert s.sent == [] and set(agent.notifications(db)["status"]) == {"suppressed"}
    db.set_setting(monitor.NOTIFY_KEY, "1")
    db.set_setting(agent.DETAILS_KEY, "0")
    instr(db, symbol="HDL", target_price=900.0)
    snap(db, at(D1, 12, 5), {"HDL": 880})
    live(db, at(D1, 12, 5), s)
    assert s.sent and all("HDL" not in t + b and "880" not in b for t, b in s.sent)
    assert s.sent[0][0] == agent.PRIVATE_TITLE
    assert "not confirmed" in agent.NOTE_STATUS["sent"]


def test_a_notification_is_claimed_by_one_process_only(db):
    _events(db, 1)
    agent.collect(db, at(D1, 12), UI)
    a, b = Sender(), Sender()
    agent.deliver(db, a, at(D1, 12), UI)
    agent.deliver(db, b, at(D1, 12), UI)
    assert len(a.sent) == 0 and len(b.sent) == 0                 # nothing queued yet (no trigger)
    snap(db, at(D1, 12), {"SYM0": 90})
    monitor.run_check(db, "scheduled", now_utc=at(D1, 12))
    agent.collect(db, at(D1, 12), UI)
    agent.deliver(db, a, at(D1, 12), UI)
    agent.deliver(db, b, at(D1, 12), UI)
    assert len(a.sent) >= 1 and b.sent == []


def test_secrets_are_scrubbed_from_logs(db):
    assert agent.scrub("key sk-ant-api03-SECRET and password=hunter2 https://x.np/a?token=abc") == \
        "key sk-ant-*** and password=*** https://x.np/a"
    leak = lambda: (_ for _ in ()).throw(ConnectionError("fail api_key=sk-ant-XYZ https://s.np/p?token=T0K"))  # noqa: E731
    live(db, at(D1, 12), refresh=True, fetch=leak)
    blob = json.dumps([list(map(str, r)) for t in ("monitor_runs", "settings", "agent_events", "agent_notifications")
                       for r in db.conn.execute(f"SELECT * FROM {t}")])
    assert "sk-ant-XYZ" not in blob and "T0K" not in blob


# ------------------------------------------------------------------ Task Scheduler commands and status
def test_task_commands_use_absolute_project_paths_and_are_never_run(tmp_path, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not run a command"))
    real = ROOT / "data" / "portfolio.db"
    c = agent.task_commands(sys.executable, ROOT, real)
    assert c["db"] == str(real.resolve()) and Path(c["script"]).is_absolute() and c["python"].lower().endswith(".exe")
    assert "Downloads" not in json.dumps(c)
    i = c["install"]
    for s in ("Register-ScheduledTask -TaskName 'NEPSE Conditional Orders'", "-Once", "-RepetitionInterval (New-TimeSpan -Minutes 5)",
              "-MultipleInstances IgnoreNew", "-StartWhenAvailable", f"-WorkingDirectory '{ROOT.resolve()}'",
              "--live --db", str(real.resolve())):
        assert s in i, s
    assert "-Force" not in i and "schtasks" not in i
    assert c["remove"].endswith("-Confirm:$false") and "Disable-ScheduledTask" in c["disable"]
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / "Downloads").mkdir()
    for bad in (tmp_path / "Downloads" / "portfolio.db", tmp_path / "agent_demo.db"):
        bad.touch()
        with pytest.raises(ValueError):
            agent.task_commands(sys.executable, ROOT, bad)
    quoted = agent.task_commands(sys.executable, tmp_path / "it's", tmp_path / "p.db")
    assert "it''s" in quoted["install"]


def test_task_info_distinguishes_installed_enabled_and_pointing_here():
    exp = {"script": r"C:\Desk\proj\scripts\run_conditional_orders.py", "db": r"C:\Desk\proj\data\portfolio.db"}

    def fake(text, rc=0):
        return lambda *a, **k: type("P", (), {"returncode": rc, "stdout": text, "stderr": ""})()
    other = ("TaskName: \\NEPSE Conditional Orders\nStatus: Ready\nTask To Run: \"pythonw.exe\" "
             "\"C:\\Users\\u\\Downloads\\x\\scripts\\run_conditional_orders.py\" --live\nScheduled Task State: Enabled\n")
    i = agent.task_info(exp, run=fake(other))
    assert (i["installed"], i["enabled"], i["points_here"]) == (True, True, False)
    mine = other.replace("C:\\Users\\u\\Downloads\\x", "C:\\Desk\\proj").replace("--live", '--live --db "C:\\Desk\\proj\\data\\portfolio.db"')
    assert agent.task_info(exp, run=fake(mine.replace("Enabled", "Disabled")))["enabled"] is False
    assert agent.task_info(exp, run=fake(mine))["points_here"] is True
    assert agent.task_info(exp, run=fake("", rc=1))["installed"] is False


def test_status_is_evidence_only(db):
    s = agent.status(db, at(D1, 12))
    assert s["state"] == "never" and not s["process_running"]
    agent.heartbeat(db, at(D1, 12), "outside_hours")
    assert agent.status(db, at(D1, 12, 5))["state"] == "active"
    assert agent.status(db, at(D1, 13))["state"] == "stale"
    assert agent.status(db, at(D1, 11))["state"] == "stale"                  # heartbeat from the future: no evidence
    _put_lock(db, agent.JOB_NAME, f"agent:{_dead_pid()}:0")
    assert agent.status(db, at(D1, 13))["process_running"] is False
    agent.set_paused(db, True)
    assert agent.status(db, at(D1, 12, 5))["state"] == "paused"
    snap(db, at(D1, 12), {"NABIL": 450}, source=monitor.SIM_SOURCE)
    assert agent.status(db, at(D1, 12, 5))["exchange_confirmed_today"] is False
    snap(db, at(D1, 12, 1), {"NABIL": 450})
    assert agent.status(db, at(D1, 12, 5))["exchange_confirmed_today"] is True


# ------------------------------------------------------------------ the script as a separate OS process
def _proc(args, env_extra=None):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", **(env_extra or {})}
    env.pop("NEPSE_DB_PATH", None)
    return subprocess.Popen([sys.executable, str(SCRIPT), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, cwd=str(ROOT), env=env)


def _ready_db(tmp_path):
    p = tmp_path / "proc.db"
    d = PortfolioDB(p)
    d.set_setting(monitor.NOTIFY_KEY, "0")               # no real Windows notification during tests
    d.add_transaction("2025-01-10", "UPPER", "BUY", 10, 200, 0)
    instr(d, auth=True)
    paper.account(d)
    paper.set_enabled(d, True)
    snap(d, at(D1, 12), {"NABIL": 395})
    before = d.transactions().to_dict("records")
    d.conn.close()
    return p, before


def test_background_agent_runs_as_its_own_process_without_streamlit_or_claude(tmp_path):
    p, before = _ready_db(tmp_path)
    code = ("import runpy, sys; sys.argv = [sys.argv[1], '--live', '--no-refresh', '--now', sys.argv[2], '--db', sys.argv[3]]\n"
            "try:\n    runpy.run_path(sys.argv[0], run_name='__main__')\nexcept SystemExit as e:\n    rc = e.code\n"
            "print('RC', rc, 'streamlit' in sys.modules, 'anthropic' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code, str(SCRIPT), at(D1, 12).isoformat(), str(p)], capture_output=True,
                         text=True, cwd=str(ROOT), env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=120)
    assert "RC 0 False False" in out.stdout, out.stdout + out.stderr
    d = PortfolioDB(p)
    try:
        assert len(d.triggers()) == 1 and paper.orders(d)["status"].tolist() == ["filled"]
        assert d.transactions().to_dict("records") == before              # real portfolio unchanged
        assert d.monitor_runs().iloc[0]["trigger"] == "scheduled"
    finally:
        d.conn.close()


def test_concurrent_agent_processes_execute_once(tmp_path):
    p, before = _ready_db(tmp_path)
    procs = [_proc(["--live", "--no-refresh", "--now", at(D1, 12).isoformat(), "--db", str(p)]) for _ in range(4)]
    outs = [pr.communicate(timeout=180) for pr in procs]
    assert all(pr.returncode == 0 for pr in procs), outs
    d = PortfolioDB(p)
    try:
        assert len(d.triggers()) == 1 and len(paper.orders(d)) == 1 and len(paper.ledger(d, paper.account(d)["id"])) == 1
        assert d.transactions().to_dict("records") == before
        assert not d.conn.execute("SELECT 1 FROM job_locks").fetchone()             # every lock released
    finally:
        d.conn.close()


def test_script_refusals(tmp_path):
    from test_monitor import _script
    s = _script()
    real = ROOT / "data" / "portfolio.db"
    assert s.main(["--live", "--now", at(D1, 12).isoformat(), "--db", str(real)]) == 1
    demo = tmp_path / "x.db"
    PortfolioDB(demo).set_setting("database_kind", "demo")
    assert s.main(["--live", "--db", str(demo)], now_utc=at(D1, 12)) == 1
    assert s.main(["--live", "--db", str(tmp_path / "missing.db")], now_utc=at(D1, 12)) == 1
    assert not (tmp_path / "missing.db").exists()


def test_agent_demo_is_isolated(tmp_path, capsys):
    from test_monitor import _script
    assert _script().main(["--agent-demo", "--demo-db", str(tmp_path / "ad.db")]) == 0
    out = capsys.readouterr().out
    assert "lock recoveries: 1" in out and "real transactions: 1 (unchanged)" in out
    d = PortfolioDB(tmp_path / "ad.db")
    try:
        assert len(d.triggers()) == 2 and len(paper.orders(d)) == 1
        assert agent.preflight(tmp_path / "ad.db", at(D1, 12)) == (False, "demo")     # never usable in production
    finally:
        d.conn.close()
    from nepse.db import DEFAULT_DB_PATH
    with pytest.raises(ValueError):
        agent.build_demo(DEFAULT_DB_PATH)


def test_database_is_backed_up_before_agent_tables(tmp_path):
    p = tmp_path / "p4.db"
    PortfolioDB(p).conn.close()
    c = sqlite3.connect(p)
    c.executescript("DROP TRIGGER agent_events_no_update; DROP TRIGGER agent_events_no_delete;"
                    "DROP TRIGGER agent_notifications_no_delete; DROP TABLE agent_events; DROP TABLE agent_notifications;")
    c.close()
    PortfolioDB(p).conn.close()
    assert len(list(tmp_path.glob("p4.db*.bak"))) == 1


def test_agent_tables_are_protected(db):
    agent.event(db, "x", {})
    for sql in ("UPDATE agent_events SET event = 'y'", "DELETE FROM agent_events"):
        with pytest.raises(sqlite3.DatabaseError):
            db.conn.execute(sql)
        db.conn.rollback()


def test_every_agent_message_has_a_nepali_translation():
    import re

    from nepse.i18n_ne import NE
    strings = ({v for d in (agent.HEARTBEAT_STATES, agent.AGENT_STATES, agent.NOTE_STATUS, agent.NOTE_KINDS,
                            agent.PRIVATE_BODY, agent.REFUSALS) for v in d.values()}
               | {x for v in agent.NOTE_TEXT.values() for x in v} | {agent.PRIVATE_TITLE}
               | set(monitor.REASONS.values()) | set(monitor.RUN_STATUS.values()))
    assert sorted(s for s in strings if s not in NE) == []
    ph = lambda s: sorted(re.findall(r"\{(\w*)\}", s))  # noqa: E731
    assert [s for s in strings if ph(s) != ph(NE[s])] == []
