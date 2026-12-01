"""Trading agent page, Phase 4 (AppTest): TMS orders (manual) section in English and Nepali - reachability vs
self-reported login, Open TMS (mocked default browser), Check website (mocked network), prepare -> review
(checklist + re-check) -> copy details -> mark entered (not verified), emergency stop, demo database.
No network, no real browser, nothing submitted."""
import webbrowser

import requests

from nepse import monitor, tms
from test_frontend_ui import _btn, _texts, make  # noqa: F401 - `make` is the shared pytest fixture
from test_monitor_ui import _active, _fresh

PAGE = "page_trading_agent"


class _Resp:
    status_code, headers = 200, {}


def test_tms_section_separates_reachability_from_login_in_both_languages(make, monkeypatch):
    run, db = make("noprices")
    at = run(PAGE, ta_view="tms")
    text = _texts(at)
    assert "Real money - you enter and submit every order yourself" in [e.proto.title for e in at.error]
    assert "Not checked yet" in text and "Not reported" in text
    assert "a reachable website does not mean you are logged in" in text
    assert "No pending order preview." in text
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Resp())
    _btn(at, "tms_check").click().run()
    at = run(PAGE, ta_view="tms")
    assert "Website reachable" in _texts(at) and "Not reported" in _texts(at)       # reachable != logged in
    at = run(PAGE, lang="ne", ta_view="tms")
    assert not at.exception and "वेबसाइटमा पुग्न सकियो" in _texts(at)


def test_open_tms_uses_the_default_browser(make, monkeypatch):
    run, db = make("noprices")
    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda u, *a, **k: opened.append(u) or True)
    at = run(PAGE, ta_view="tms")
    _btn(at, "tms_open").click().run()
    assert opened == [tms.DEFAULT_URL] and tms.events(db).iloc[0]["event"] == "opened"


def test_prepare_review_copy_and_mark_entered_from_the_page(make):
    run, db = make("noprices")
    md, _ = _fresh(db, {"NABIL": 450.0})
    _active(db, md)                                        # BUY 10 NABIL <= 400
    _fresh(db, {"NABIL": 395.0})
    monitor.run_check(db, "manual")
    tid = int(db.triggers().iloc[0]["id"])
    at = run(PAGE, ta_view="tms")
    assert "Conditions met today - ready to prepare" in [s.value for s in at.subheader]
    _btn(at, f"tms_prep_{tid}").click().run()
    pid = int(tms.preparations(db).iloc[0]["id"])
    at = run(PAGE, ta_view="tms")
    assert "Prepared - review needed" in _texts(at)
    assert "Rs. 4,000.00" in at.dataframe[0].value["value"].tolist()      # 10 x limit Rs. 400
    _btn(at, f"tms_rev_{pid}").click().run()                # checklist not ticked -> refused
    assert tms.preparation(db, pid)["status"] == "prepared" and "Tick every review item" in _texts(at)
    at = run(PAGE, ta_view="tms")
    for k in tms.CHECKLIST:
        at.checkbox(key=f"tms_ack_{pid}_{k}").check()
    _btn(at, f"tms_rev_{pid}").click().run()
    assert tms.preparation(db, pid)["status"] == "reviewed"
    at = run(PAGE, ta_view="tms")
    code = [c.value for c in at.code]
    assert code and "NOT submitted" in code[0] and "Quantity: 10" in code[0]
    at.text_input(key=f"tms_ref_{pid}").set_value("A-1")
    _btn(at, f"tms_ent_{pid}").click().run()
    p = tms.preparation(db, pid)
    assert p["status"] == "entered" and p["order_ref"] == "A-1"
    assert db.transactions()["symbol"].tolist() == ["NABIL", "UPPER"]       # real ledger unchanged
    at = run(PAGE, ta_view="tms")
    hist = [d.value for d in at.dataframe if "status" in d.value.columns][0]
    assert hist["status"].tolist() == ["Marked by you as entered in TMS (not verified)"]


def test_emergency_stop_from_the_page_blocks_preparation(make):
    run, db = make("noprices")
    md, _ = _fresh(db, {"NABIL": 450.0})
    _active(db, md)
    _fresh(db, {"NABIL": 395.0})
    monitor.run_check(db, "manual")
    tid = int(db.triggers().iloc[0]["id"])
    at = run(PAGE, ta_view="tms")
    _btn(at, "tms_halt").click().run()
    assert tms.halted(db)
    at = run(PAGE, ta_view="tms")
    _btn(at, f"tms_prep_{tid}").click().run()
    assert tms.preparations(db).empty and "Emergency stop is on" in _texts(at)


def test_demo_database_previews_are_marked_and_not_copyable(make, tmp_path, monkeypatch):
    run, _ = make("noprices")
    path = tmp_path / "tdemo.db"
    tms.build_demo(path, log=lambda *_: None)
    monkeypatch.setenv("NEPSE_DB_PATH", str(path))
    at = run(PAGE, ta_view="tms")
    text = _texts(at)
    assert "isolated TMS demonstration database" in text
    assert not at.code                                     # nothing to copy in the demo
