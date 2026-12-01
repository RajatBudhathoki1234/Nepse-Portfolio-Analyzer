"""Trading agent page, Phase 2 (AppTest): latest price / target / distance / progress / state on each card,
Check conditions now, trigger history and monitoring log, both languages. No network, no Claude."""
from datetime import datetime, timedelta, timezone

import pandas as pd

from nepse import monitor
from nepse import trading_agent as ta
from test_frontend_ui import _btn, _texts, make  # noqa: F401 - `make` is the shared pytest fixture

PAGE = "page_trading_agent"


def _fresh(db, prices):
    """A snapshot that is fresh NOW (real clock): market date = latest NEPSE session, downloaded now."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    md = monitor.expected_session_date(now)
    db.save_snapshot(pd.DataFrame({"symbol": list(prices), "ltp": list(prices.values())}), "ShareSansar",
                     md.isoformat(), now.isoformat())
    return md, now


def _active(db, md, **f):
    base = {"symbol": "NABIL", "side": "BUY", "quantity": 10, "operator": "<=", "target_price": 400.0,
            "start_date": md.isoformat(), "expiry_date": (ta.today_npt() + timedelta(days=30)).isoformat()}
    base.update(f)
    iid = ta.create_draft(db, base)
    c = ta.build_context(db)
    ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    early = ta.npt_iso(datetime.now(timezone.utc) - timedelta(hours=2))
    db.conn.execute("UPDATE trade_instructions SET confirmed_at = ? WHERE id = ?", (early, iid))
    db.conn.commit()
    return iid


def test_monitoring_cards_and_check_conditions_now(make):
    run, db = make("noprices")
    md, _ = _fresh(db, {"NABIL": 450.0, "UPPER": 170.0})
    waiting = _active(db, md)                                            # BUY NABIL <= 400 at 450: watching
    met = _active(db, md, symbol="UPPER", target_price=180.0)            # BUY UPPER <= 180 at 170: met
    at = run(PAGE, ta_view="manage")
    text = _texts(at)
    assert "Monitoring only - no orders are placed" in [w.proto.title for w in at.warning]
    assert "Latest price" in text and "Distance to target" in text and "-11.11%" in text   # 400 / 450 - 1
    assert "Not checked yet." in text and "Condition met now" in text
    assert _btn(at, "ta_check") is not None
    _btn(at, "ta_check").click().run()
    assert not at.exception
    assert db.instruction(met)["status"] == "triggered" and db.instruction(waiting)["status"] == "active"
    assert len(db.triggers()) == 1 and db.monitor_runs().iloc[0]["trigger"] == "manual"
    at = run(PAGE, ta_view="manage")
    assert "Last checked" in _texts(at) and "Watching: not met at the latest fresh price." in _texts(at)


def test_triggers_and_logs_view_in_both_languages(make):
    run, db = make("noprices")
    md, _ = _fresh(db, {"NABIL": 390.0})
    iid = _active(db, md)
    monitor.run_check(db, "manual")
    at = run(PAGE, ta_view="triggers")
    assert not at.exception
    assert [s.value for s in at.subheader][:2] == ["Trigger history", "Monitoring log"]
    assert len(at.dataframe) == 2 and iid in at.dataframe[0].value["instruction"].tolist()
    at = run(PAGE, lang="ne", ta_view="history")
    assert not at.exception and "सर्त पूरा भयो" in _texts(at)
