"""Trading agent page, Phase 5 (AppTest): Automation section in English and Nepali - evidence-only status, separate
installed / enabled / points-here / activity / process badges, schedule vs exchange-confirmed market status, master
pause, interval, notification switches, closure dates, notification history, task commands shown (never run).
Windows Task Scheduler is faked; no notification is shown."""
from datetime import datetime, timezone

from nepse import agent, monitor
from test_frontend_ui import _texts, make  # noqa: F401 - `make` is the shared pytest fixture

PAGE = "page_trading_agent"


def _no_task(monkeypatch, info=None):
    monkeypatch.setattr(agent, "task_info", lambda expected=None, **k: info or {"installed": False, "detail": ""})


def _badges(at) -> str:
    return "\n".join(m.value for m in at.markdown)


def test_automation_section_shows_evidence_only_in_both_languages(make, monkeypatch):
    run, db = make("noprices")
    _no_task(monkeypatch)
    at = run(PAGE, ta_view="automation")
    b, text = _badges(at), _texts(at)
    assert "Never run" in b and "Task installed: No" in b and "Process running now: No" in b
    assert "Checking now" not in b and "Active - recent heartbeat" not in b            # nothing claimed without evidence
    assert "not confirmed by the exchange" in text and "Paper emergency stop: Off" in b and "TMS emergency stop: Off" in b
    assert any("Register-ScheduledTask" in c.value for c in at.code)                     # shown for review only
    agent.heartbeat(db, datetime.now(timezone.utc), "outside_hours")
    at = run(PAGE, ta_view="automation")
    assert "Active - recent heartbeat" in _badges(at)
    at = run(PAGE, lang="ne", ta_view="automation")
    assert not at.exception and "पृष्ठभूमि एजेन्ट" in _texts(at)


def test_task_pointing_elsewhere_is_flagged(make, monkeypatch):
    run, _ = make("noprices")
    _no_task(monkeypatch, {"installed": True, "enabled": True, "points_here": False, "last_run": "x", "last_result": "0",
                           "next_run": "y"})
    at = run(PAGE, ta_view="automation")
    assert "Points to this project and database: No" in _badges(at)
    assert any("runs a different script or database" in w.value for w in at.warning)


def test_controls_pause_interval_notifications_and_closure_dates(make, monkeypatch):
    run, db = make("noprices")
    _no_task(monkeypatch)
    at = run(PAGE, ta_view="automation")
    at.toggle(key="agent_pause").set_value(True).run()
    assert db.get_setting(agent.PAUSE_KEY) == "1"
    at.selectbox(key="agent_interval").set_value(15).run()
    assert db.get_setting(monitor.INTERVAL_KEY) == "15"
    at.toggle(key="agent_details").set_value(False).run()
    assert db.get_setting(agent.DETAILS_KEY) == "0"
    at.text_input(key="agent_closed").set_value("2026-12-25, nonsense").run()
    assert agent.closed_dates(db.get_setting(agent.CLOSED_KEY)) == ["2026-12-25"]
    assert "were not valid" in _texts(at)
    at = run(PAGE, ta_view="automation")
    assert "Paused" in _badges(at)


def test_notification_history_never_claims_delivery(make, monkeypatch):
    run, db = make("noprices")
    _no_task(monkeypatch)
    with db.conn:
        db.conn.execute("INSERT INTO agent_notifications (key, kind, created_at, status, attempts, title, body) VALUES"
                        " ('t:1', 'condition_met', '2026-12-01T12:00:00+05:45', 'sent', 1, 'Condition met: NABIL', 'x'),"
                        " ('t:2', 'condition_met', '2026-12-01T12:00:00+05:45', 'failed', 2, 'Condition met: UPPER', 'y')")
    at = run(PAGE, ta_view="automation")
    hist = [d.value for d in at.dataframe if "attempts" in d.value.columns][0]
    assert hist["status"].tolist() == ["Could not be shown", "Accepted by Windows (display not confirmed)"]
