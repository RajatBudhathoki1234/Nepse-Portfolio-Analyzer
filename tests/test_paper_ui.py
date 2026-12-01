"""Trading agent page, Phase 3 (AppTest): Paper trading section in English and Nepali, authorize, enable,
emergency stop, risk limits, reset with typed confirmation; and the header price badge now uses the same
freshness rule as the condition monitor. No network, no Claude."""
from datetime import datetime, timedelta, timezone

import pandas as pd

from nepse import monitor, paper
from test_frontend_ui import _btn, _texts, make  # noqa: F401 - `make` is the shared pytest fixture
from test_monitor_ui import _active, _fresh

PAGE = "page_trading_agent"


def test_paper_section_renders_off_by_default_in_both_languages(make):
    run, db = make("noprices")
    at = run(PAGE, ta_view="paper")
    text = _texts(at)
    assert "Paper trading - simulated, not real orders" in [i.proto.title for i in at.info]
    for label in ("Starting capital", "Available cash", "Holdings value", "Total value", "Portfolio return",
                  "Realized P/L", "Unrealized P/L", "Unrealized losses"):
        assert label in [m.label for m in at.metric]
    assert "Rs. 1,00,000.00" in [m.value for m in at.metric]
    assert [t.value for t in at.toggle if t.key == "pp_enabled"] == [False]
    assert {"Risk settings", "Execution log", "Virtual holdings", "Fees and tax breakdown"} <= {s.value for s in at.subheader}
    assert "No active instruction. Confirm one first." in text
    at = run(PAGE, lang="ne", ta_view="paper")
    assert "सुरुको पुँजी" in [m.label for m in at.metric] and "रु. १,००,०००.००" in [m.value for m in at.metric]


def test_authorize_enable_execute_and_emergency_stop_from_the_page(make):
    run, db = make("noprices")
    md, _ = _fresh(db, {"NABIL": 450.0})
    iid = _active(db, md)                                   # BUY 10 NABIL <= 400
    at = run(PAGE, ta_view="paper")
    _btn(at, f"pp_auth_{iid}").click().run()
    assert paper.authorization(db, iid, 1)
    at.toggle(key="pp_enabled").set_value(True).run()
    assert paper.account(db)["enabled"] == 1
    _fresh(db, {"NABIL": 395.0})
    at = run(PAGE, ta_view="manage")
    _btn(at, "ta_check").click().run()
    assert not at.exception
    o = paper.orders(db)
    assert o["status"].tolist() == ["filled"] and o["units"].tolist() == [10]
    assert db.transactions()["symbol"].tolist() == ["NABIL", "UPPER"]          # real ledger unchanged
    at = run(PAGE, ta_view="paper")
    assert "Simulated orders and transactions" in [s.value for s in at.subheader]
    assert len(at.dataframe) >= 3                                               # holdings, orders, log
    _btn(at, "pp_halt").click().run()
    assert paper.account(db)["halted"] == 1
    at = run(PAGE, ta_view="paper")
    assert _btn(at, "pp_release") is not None


def test_risk_limits_and_reset_with_typed_confirmation(make):
    run, db = make("noprices")
    at = run(PAGE, ta_view="paper")
    at.number_input(key="pp_lim_max_order_value").set_value(40_000.0)
    at.button(key=[b.key for b in at.button if b.key and "FormSubmitter:pp_limits" in b.key][0]).click().run()
    assert paper.account(db)["max_order_value"] == 40_000
    old = paper.account(db)["id"]
    at.text_input(key="pp_reset_word").set_value("yes")
    _btn(at, "pp_reset").click().run()
    assert paper.account(db)["id"] == old and "Type RESET to confirm the reset." in _texts(at)
    at.number_input(key="pp_capital").set_value(250_000.0)
    at.text_input(key="pp_reset_word").set_value("RESET")
    _btn(at, "pp_reset").click().run()
    a = paper.account(db)
    assert a["id"] != old and a["cash"] == 250_000 and a["enabled"] == 0


def _header(at) -> str:
    return "\n".join(m.value for m in at.markdown)


def test_header_badge_agrees_with_the_monitor_freshness_rule(make):
    run, db = make("noprices")
    now = datetime.now(timezone.utc).replace(microsecond=0)
    prev = monitor.expected_session_date(now) - timedelta(days=1)
    while prev.weekday() not in (6, 0, 1, 2, 3):
        prev -= timedelta(days=1)
    # downloaded a minute ago (the old 4-day rule said "up to date"), but for the PREVIOUS session
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [500.0]}), "ShareSansar", prev.isoformat(),
                     (now - timedelta(minutes=1)).isoformat())
    assert monitor.freshness(db.last_fetch_info(), now)[0] == "stale_market_date"
    h = _header(run("page_dashboard"))
    assert "Stale prices" in h and "Prices up to date" not in h
    _fresh(db, {"NABIL": 500.0})
    assert monitor.freshness(db.last_fetch_info(), datetime.now(timezone.utc))[0] is None
    h = _header(run("page_dashboard"))
    assert "Prices up to date" in h and "Stale prices" not in h
