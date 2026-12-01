"""Phase 4: manual TMS order preparation. Mocked network and browser only - nothing reaches a real website,
nothing is submitted, no portfolio transaction is created. Charges hand-checked with nepse/fees.py
(commission 0.36% up to Rs. 50,000, SEBON 0.015%, DP Rs. 25)."""
import inspect
import sqlite3
import threading
from datetime import timedelta

import pandas as pd
import pytest
import requests

from nepse import monitor, paper, tms
from nepse import trading_agent as ta
from nepse.db import PortfolioDB

TODAY = ta.today_npt()
D1, D2 = monitor.next_trading_days(TODAY, 2)


@pytest.fixture
def db(tmp_path):
    d = PortfolioDB(tmp_path / "tms.db")
    d.set_setting("auto_refresh", "0")
    yield d
    d.conn.close()


def instr(db, **f):
    base = {"symbol": "NABIL", "side": "BUY", "quantity": 10, "operator": "<=", "target_price": 400.0,
            "start_date": TODAY.isoformat(), "expiry_date": (TODAY + timedelta(days=60)).isoformat()}
    base.update(f)
    if base.get("qty_mode") == "all":
        base["quantity"] = None
    iid = ta.create_draft(db, base)
    c = ta.build_context(db)
    ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    return iid


def snap(db, day, prices, hh=13, mm=0, md=None, source="ShareSansar"):
    now = monitor.at_npt(day, hh, mm)
    db.save_snapshot(pd.DataFrame({"symbol": list(prices), "ltp": [float(v) for v in prices.values()]}), source,
                     (md or day).isoformat(), (now - timedelta(minutes=2)).replace(microsecond=0).isoformat())
    return now


def trigger(db, day, prices, hh=13, mm=0, **f):
    """Confirm an instruction, save a fresh snapshot and run the real monitor. Returns (trigger id, now)."""
    instr(db, **f)
    now = snap(db, day, prices, hh, mm)
    res = monitor.run_check(db, "manual", now_utc=now)
    return int(res["new_triggers"][-1]["id"]), now


def codes(e):
    return [c["code"] for c in e.value.issues]


def later(now, minutes=1):
    return now + timedelta(minutes=minutes)


# ------------------------------------------------------------------ approved address, browser, reachability
@pytest.mark.parametrize("url, err", [
    ("https://tms29.nepsetms.com.np/tms/client/dashboard?token=abc#x", None),
    ("https://TMS29.NEPSETMS.COM.NP/tms/", None),
    ("http://tms29.nepsetms.com.np/tms/", "not_https"),
    ("https://user:secret@tms29.nepsetms.com.np/", "credentials"),
    ("https://tms29.nepsetms.com.np:8443/", "port"),
    ("https://nepsetms.com.np.evil.example/", "domain"),
    ("https://xnepsetms.com.np/", "domain"),
    ("https://203.0.113.5/tms/", "domain"),
    ("javascript:alert(1)", "not_https"),
    ("", "not_https"),
])
def test_only_approved_https_broker_addresses(url, err):
    clean, e = tms.check_url(url)
    assert e == err
    if err is None:
        assert clean.startswith("https://tms29.nepsetms.com.np/tms/") and "?" not in clean and "#" not in clean


def test_url_setting_default_save_and_refusal(db):
    assert tms.get_url(db) == tms.DEFAULT_URL
    with pytest.raises(tms.TmsError):
        tms.set_url(db, "https://phishing.example/tms")
    assert tms.get_url(db) == tms.DEFAULT_URL
    assert tms.set_url(db, "https://tms58.nepsetms.com.np/tms/client/dashboard?x=1") == \
        "https://tms58.nepsetms.com.np/tms/client/dashboard"
    db.set_setting(tms.URL_KEY, "http://bad.example")            # tampered setting falls back to the default
    assert tms.get_url(db) == tms.DEFAULT_URL


def test_open_tms_uses_the_default_browser_with_the_approved_address(db):
    opened = []
    assert tms.open_tms(db, opener=lambda u: opened.append(u) or True)
    assert opened == [tms.DEFAULT_URL]
    ev = tms.events(db).iloc[0]
    assert ev["event"] == "opened" and "token" not in ev["details"] and "tms29.nepsetms.com.np" in ev["details"]


class Resp:
    def __init__(self, code, location=None):
        self.status_code, self.headers = code, ({"Location": location} if location else {})


def fake_get(*responses):
    calls = []

    def get(url, **kw):
        calls.append((url, kw))
        r = responses[len(calls) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    return get, calls


@pytest.mark.parametrize("responses, state, code", [
    ((Resp(200),), "reachable", 200),
    ((Resp(503),), "http_error", 503),
    ((Resp(302, "/tms/login"), Resp(200)), "reachable", 200),
    ((Resp(302, "https://evil.example/steal"),), "blocked", 302),
    ((requests.exceptions.Timeout("slow"),), "timeout", None),
    ((requests.exceptions.SSLError("bad cert"),), "tls_error", None),
    ((requests.exceptions.ConnectionError("dns"),), "unreachable", None),
])
def test_reachability_states_with_mocked_network(db, responses, state, code):
    get, calls = fake_get(*responses)
    r = tms.check_reachability(db, get=get)
    assert (r["state"], r["http_status"]) == (state, code)
    assert len(calls) == len(responses)                       # never followed a redirect outside the domains
    for url, kw in calls:
        assert tms.check_url(url)[1] is None
        assert kw["allow_redirects"] is False and not {"cookies", "auth", "data", "json"} & set(kw)
    assert tms.last_reachability(db)["state"] == state
    assert tms.session(db)["state"] == "unknown"              # reachable never means logged in


def test_login_status_is_self_reported_and_does_not_last_overnight(db):
    assert tms.session(db)["state"] == "unknown"
    tms.set_session(db, "logged_in")
    assert tms.session(db)["state"] == "logged_in"
    assert tms.session(db, TODAY + timedelta(days=1))["state"] == "unknown"
    tms.set_session(db, "expired")
    assert tms.session(db)["state"] == "expired"
    with pytest.raises(ValueError):
        tms.set_session(db, "hacked")


# ------------------------------------------------------------------ preparation
def test_prepare_buy_preview_with_hand_checked_charges(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    pid = tms.prepare(db, tid, later(now))
    p = tms.preparation(db, pid)
    # 10 x Rs. 400 (limit = confirmed target) = 4,000; commission 14.40 + SEBON 0.60 + DP 25 = 40.00
    assert (p["status"], p["side"], p["quantity"], p["limit_price"], p["ltp"]) == ("prepared", "BUY", 10, 400.0, 398.0)
    assert (p["amount"], p["commission"], p["sebon_fee"], p["dp_charge"], p["fees"]) == (4000.0, 14.4, 0.6, 25.0, 40.0)
    assert p["market_date"] == p["valid_on"] == D1.isoformat() and p["gateway"] == "manual" and p["demo"] == 0
    assert p["instruction_version"] == 1 and p["trigger_id"] == tid
    import json
    codes_ = {c["code"] for c in json.loads(p["checks"])}
    assert {"ok_version", "ok_conflict", "ok_price", "ok_condition", "ok_quantity", "broker_check"} <= codes_
    assert db.transactions().empty                                # no portfolio transaction
    assert tms.events(db)["event"].tolist() == ["prepared"]


def test_stale_price_is_refused_and_logged(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now, 40))                      # in session, download now > 20 min old
    assert codes(e) == ["stale_price"]
    assert tms.preparations(db).empty and tms.events(db).iloc[0]["event"] == "prepare_refused"


def test_old_trigger_is_never_prepared(db):
    tid, _ = trigger(db, D1, {"NABIL": 398})
    now = snap(db, D2, {"NABIL": 398})
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert "trigger_old" in codes(e)


def test_condition_no_longer_met_is_refused(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    snap(db, D1, {"NABIL": 405}, mm=1)
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now, 2))
    assert codes(e) == ["condition_not_met"]


def test_conflicting_instructions_are_refused(db):
    db.add_transaction("2025-01-10", "NICA", "BUY", 50, 400, 0)
    instr(db, symbol="NICA", quantity=10, target_price=520.0)
    tid, now = trigger(db, D1, {"NICA": 515}, symbol="NICA", side="SELL", quantity=10, operator=">=", target_price=510.0)
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert "conflict_flag" in codes(e)


def test_open_opposite_preview_blocks_and_same_side_warns(db):
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
    buy, now = trigger(db, D1, {"NABIL": 398})
    tms.prepare(db, buy, later(now))
    sell, now2 = trigger(db, D1, {"NABIL": 398}, mm=5, side="SELL", quantity=10, operator="<=", target_price=399.0)
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, sell, later(now2))
    assert codes(e) == ["opposite_open"]
    buy2, now3 = trigger(db, D1, {"NABIL": 397}, mm=10, quantity=20, target_price=398.0)
    pid = tms.prepare(db, buy2, later(now3))
    assert "same_side_open" in tms.preparation(db, pid)["checks"]


def test_a_trigger_is_prepared_once_even_concurrently(db, tmp_path):
    tid, now = trigger(db, D1, {"NABIL": 398})
    conns = [PortfolioDB(tmp_path / "tms.db") for _ in range(4)]
    out, gate = [], threading.Barrier(4)

    def go(c):
        gate.wait()
        try:
            out.append(tms.prepare(c, tid, later(now)))
        except tms.TmsError as e:
            out.append(e.code)
    th = [threading.Thread(target=go, args=(c,)) for c in conns]
    [t.start() for t in th]
    [t.join() for t in th]
    for c in conns:
        c.conn.close()
    assert sorted(map(str, out)).count("duplicate") == 3 and len(tms.preparations(db)) == 1
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert e.value.code == "duplicate"


def test_emergency_stop_blocks_preparing_and_confirming(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    tms.set_halt(db, True, "test")
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert "halted" in codes(e)
    tms.set_halt(db, False)
    pid = tms.prepare(db, tid, later(now))
    tms.set_halt(db, True)
    with pytest.raises(tms.TmsError) as e:
        tms.confirm_review(db, pid, tms.CHECKLIST, later(now, 2))
    assert "halted" in codes(e) and tms.preparation(db, pid)["status"] == "prepared"
    assert {"halted", "stop_released", "revalidation_failed"} <= set(tms.events(db)["event"])


def test_invalid_quantities_and_recorded_holdings(db):
    tid, now = trigger(db, D1, {"NABIL": 610}, side="SELL", qty_mode="all", operator=">=", target_price=600.0)
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert codes(e) == ["no_holding"]
    db.add_transaction("2025-01-10", "UPPER", "BUY", 10.5, 200, 0)          # fractional recorded holding
    tid, now = trigger(db, D1, {"UPPER": 260}, mm=5, symbol="UPPER", side="SELL", qty_mode="all",
                       operator=">=", target_price=250.0)
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert codes(e) == ["fractional_holding"]
    db.add_transaction("2025-01-10", "HDL", "BUY", 5, 900, 0)
    tid, now = trigger(db, D1, {"HDL": 1010}, mm=10, symbol="HDL", side="SELL", quantity=8,
                       operator=">=", target_price=1000.0)
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert codes(e) == ["more_than_held"]
    t = {**tms._trigger(db, tid), "side": "BUY", "quantity": 0}
    for bad in (0, 2.5, None, ta.MAX_UNITS + 1):
        ev = tms.evaluate(db, {**t, "quantity": bad}, later(now))
        assert "bad_quantity" in [c["code"] for c in ev["checks"]] and not ev["ok"]


def test_below_minimum_lot_is_a_warning_not_a_block(db):
    tid, now = trigger(db, D1, {"NABIL": 398}, quantity=5)
    pid = tms.prepare(db, tid, later(now))
    assert "min_lot" in tms.preparation(db, pid)["checks"]


def test_simulated_triggers_never_become_real_previews(db):
    instr(db)
    now = snap(db, D1, {"NABIL": 398}, source=monitor.SIM_SOURCE)
    assert monitor.run_check(db, "manual", now_utc=now)["new_triggers"] == []   # Phase 5: never outside a demo run
    tid = int(monitor.run_check(db, "demo", now_utc=later(now))["new_triggers"][0]["id"])
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, later(now))
    assert "simulated_price" in codes(e)
    assert tms.triggers_ready(db, later(now)).empty                 # not even offered


# ------------------------------------------------------------------ review, manual entry, expiry
def test_review_needs_every_checklist_item_and_a_passing_recheck(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    pid = tms.prepare(db, tid, later(now))
    assert tms.order_text(tms.preparation(db, pid)) is None          # nothing to copy before review
    with pytest.raises(tms.TmsError) as e:
        tms.confirm_review(db, pid, ["broker_balance"], later(now, 2))
    assert e.value.code == "unacknowledged"
    with pytest.raises(tms.TmsError) as e:                           # price now stale -> nothing confirmed
        tms.confirm_review(db, pid, tms.CHECKLIST, later(now, 30))
    assert e.value.code == "revalidation" and "stale_price" in codes(e)
    assert tms.preparation(db, pid)["status"] == "prepared"
    now2 = snap(db, D1, {"NABIL": 399}, mm=31)
    p = tms.confirm_review(db, pid, tms.CHECKLIST, later(now2))
    assert p["status"] == "reviewed" and p["ltp"] == 399
    text = tms.order_text(p)
    for s in ("NOT submitted", "Symbol: NABIL", "Transaction type: Buy", "Quantity: 10", "Rs. 400.00",
              "Rs. 4,000.00", "Rs. 40.00", "unverified rates", f"{p['instruction_id']} v1", "buying power"):
        assert s in text


def test_sell_all_quantity_change_fails_the_recheck(db):
    db.add_transaction("2025-01-10", "NABIL", "BUY", 30, 500, 0)
    tid, now = trigger(db, D1, {"NABIL": 610}, side="SELL", qty_mode="all", operator=">=", target_price=600.0)
    pid = tms.prepare(db, tid, later(now))
    assert tms.preparation(db, pid)["quantity"] == 30
    db.add_transaction("2025-02-10", "NABIL", "BUY", 10, 500, 0)
    with pytest.raises(tms.TmsError) as e:
        tms.confirm_review(db, pid, tms.CHECKLIST, later(now, 2))
    assert "quantity_changed" in codes(e)


def test_marked_entered_is_never_execution_evidence(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    pid = tms.prepare(db, tid, later(now))
    with pytest.raises(tms.TmsError):
        tms.mark_entered(db, pid, "", later(now, 2))                 # must be reviewed first
    tms.confirm_review(db, pid, tms.CHECKLIST, later(now, 2))
    with pytest.raises(tms.TmsError) as e:
        tms.mark_entered(db, pid, "12;DROP TABLE", later(now, 3))
    assert e.value.code == "order_ref"
    tms.mark_entered(db, pid, "2026120100012345", later(now, 3))
    p = tms.preparation(db, pid)
    assert p["status"] == "entered" and p["order_ref"] == "2026120100012345"
    assert "not verified" in tms.STATUS_NAMES["entered"]
    ev = tms.events(db).iloc[0]
    assert ev["event"] == "marked_entered" and '"verified": false' in ev["details"]
    assert db.transactions().empty                                   # no portfolio transaction, ever
    assert not {"submitted", "executed", "filled"} & set(tms.STATUS_NAMES)
    with pytest.raises(sqlite3.DatabaseError):
        db.conn.execute("UPDATE tms_preparations SET status = 'reviewed' WHERE id = ?", (pid,))
    db.conn.rollback()


def test_previews_expire_after_their_market_date(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    pid = tms.prepare(db, tid, later(now))
    assert tms.expire_due(db, monitor.at_npt(D1, 23, 0)) == 0          # same evening: still valid
    assert tms.expire_due(db, monitor.at_npt(D2, 10, 59)) == 0         # next morning before the open: still valid
    assert tms.expire_due(db, monitor.at_npt(D2, 11, 0)) == 1          # a newer session opened: expired
    with pytest.raises(tms.TmsError) as e:
        tms.confirm_review(db, pid, tms.CHECKLIST, later(now, 2))
    assert e.value.code in ("expired", "transition")
    assert tms.preparation(db, pid)["status"] == "expired"


def test_cancel_and_audit_trail_is_append_only(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    pid = tms.prepare(db, tid, later(now))
    tms.cancel(db, pid, "changed my mind")
    assert tms.preparation(db, pid)["status"] == "cancelled"
    for sql in ("UPDATE tms_events SET event = 'x'", "DELETE FROM tms_events", "DELETE FROM tms_preparations"):
        with pytest.raises(sqlite3.DatabaseError):
            db.conn.execute(sql)
        db.conn.rollback()


# ------------------------------------------------------------------ safety: no submission, no secrets, separation
def test_no_code_path_can_submit_or_automate_tms():
    gw = tms.GATEWAYS["manual"]
    assert gw.can_submit is False and gw.can_verify is False
    with pytest.raises(NotImplementedError):
        gw.submit({})
    src = inspect.getsource(tms)
    for banned in ("playwright", "selenium", ".fill(", ".click(", ".type(", "requests.post", "cookies=",
                   "send_keys", "captcha_answer"):
        assert banned not in src.lower(), banned


def test_no_secrets_are_ever_stored(db):
    tid, now = trigger(db, D1, {"NABIL": 398})
    pid = tms.prepare(db, tid, later(now))
    tms.confirm_review(db, pid, tms.CHECKLIST, later(now, 2))
    tms.mark_entered(db, pid, "ABC-1", later(now, 3))
    tms.open_tms(db, opener=lambda u: True)
    tms.set_session(db, "logged_in")
    get, _ = fake_get(Resp(200))
    tms.check_reachability(db, get=get)
    blob = " ".join(str(v) for t in ("tms_preparations", "tms_events", "tms_connection_checks", "settings")
                    for row in db.conn.execute(f"SELECT * FROM {t}") for v in tuple(row)).lower()
    for word in ("password", "otp", "captcha", "cookie", "token", "secret", "bearer"):
        assert word not in blob, word


def test_paper_trading_and_real_preparation_stay_separate(db):
    instr(db)
    paper.authorize(db, db.instructions().iloc[0]["id"])
    paper.account(db)
    paper.set_enabled(db, True)
    now = snap(db, D1, {"NABIL": 398})
    res = monitor.run_check(db, "manual", now_utc=now)
    assert res["paper"]["orders"][0]["status"] == "filled"
    assert tms.preparations(db).empty                                # a paper fill never creates a preview
    before = (paper.account(db)["cash"], len(paper.orders(db)), len(paper.ledger(db, paper.account(db)["id"])))
    pid = tms.prepare(db, res["new_triggers"][0]["id"], later(now))
    assert tms.preparation(db, pid)["status"] == "prepared"
    assert (paper.account(db)["cash"], len(paper.orders(db)), len(paper.ledger(db, paper.account(db)["id"]))) == before
    assert db.transactions().empty
    assert "paper_" not in inspect.getsource(tms)


# ------------------------------------------------------------------ demo, migration, translations
def test_isolated_demo_previews_are_never_actionable(tmp_path, monkeypatch):
    out = tms.build_demo(tmp_path / "tdemo.db", log=lambda *_: None)
    assert len(out["previews"]) == 3 and "demo" in out["refusals"]
    d = PortfolioDB(tmp_path / "tdemo.db")
    try:
        p = tms.preparations(d)
        assert set(p["demo"]) == {1} and "entered" not in set(p["status"])
        reviewed = p[p["status"] == "reviewed"].iloc[0].to_dict()
        assert tms.order_text(reviewed) is None
        with pytest.raises(sqlite3.IntegrityError):
            d.conn.execute("UPDATE tms_preparations SET status = 'entered' WHERE id = ?", (int(reviewed["id"]),))
        d.conn.rollback()
    finally:
        d.conn.close()
    from nepse.db import DEFAULT_DB_PATH
    with pytest.raises(ValueError):
        tms.build_demo(DEFAULT_DB_PATH)
    monkeypatch.setenv("NEPSE_DB_PATH", str(tmp_path / "mine.db"))
    with pytest.raises(ValueError):
        tms.build_demo(tmp_path / "mine.db")


def test_database_with_paper_tables_is_backed_up_before_tms_tables(tmp_path):
    p = tmp_path / "p3.db"
    PortfolioDB(p).conn.close()
    c = sqlite3.connect(p)
    c.executescript("DROP TRIGGER tms_events_no_update; DROP TRIGGER tms_events_no_delete; DROP TRIGGER tms_prep_no_delete;"
                    "DROP TRIGGER tms_prep_final; DROP TABLE tms_events; DROP TABLE tms_preparations;"
                    "DROP TABLE tms_connection_checks;")
    c.close()
    PortfolioDB(p).conn.close()
    assert len(list(tmp_path.glob("p3.db*.bak"))) == 1
    PortfolioDB(p).conn.close()
    assert len(list(tmp_path.glob("p3.db*.bak"))) == 1


def test_every_tms_message_has_a_nepali_translation():
    import re

    from nepse.i18n_ne import NE
    strings = ({v for d in (tms.STATUS_NAMES, tms.EVENT_NAMES, tms.REACH_NAMES, tms.RECOVERY, tms.SESSION_NAMES,
                            tms.SESSION_HELP, tms.URL_ERRORS, tms.CHECKLIST, tms.ERRORS) for v in d.values()}
               | {v[1] for v in tms.CHECKS.values()} | set(tms.ORDER_TEXT) | {tms.REGULATORY_NOTE, tms.NOT_EVIDENCE}
               | {r["finding"] for r in tms.RESEARCH})
    assert sorted(s for s in strings if s not in NE) == []
    ph = lambda s: sorted(re.findall(r"\{(\w*)\}", s))  # noqa: E731
    assert [s for s in strings if ph(s) != ph(NE[s])] == []


def test_script_tms_demo_uses_its_own_file(tmp_path, capsys):
    from test_monitor import _script
    assert _script().main(["--tms-demo", "--demo-db", str(tmp_path / "td.db")]) == 0
    out = capsys.readouterr().out
    assert "not actionable" in out and "never be marked as entered" in out and (tmp_path / "td.db").exists()
