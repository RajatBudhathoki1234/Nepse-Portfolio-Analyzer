"""Trading agent page (AppTest): Phase 1 notice, no-key manual flow, Claude flow with a stubbed reply,
malformed reply, review -> confirm, manage, history and Nepali. No network, no real Claude calls."""
import json
import sys

import pytest

from nepse import trading_agent as ta
from test_frontend_ui import _btn, _texts, make  # noqa: F401 - `make` is the shared pytest fixture

PAGE = "page_trading_agent"


@pytest.fixture(autouse=True)
def _restore_claude_helpers(monkeypatch):
    """AppTest runs app.py in this process, so the stubs below patch the real nepse.ai module. Undo them
    after each test so later test files see the real call_claude / find_api_key."""
    mod = sys.modules["nepse.ai"]
    monkeypatch.setattr(mod, "call_claude", mod.call_claude)
    monkeypatch.setattr(mod, "find_api_key", mod.find_api_key)


def _stub(reply) -> tuple:
    """Lines run before app.py: every Claude call returns `reply` (text) without touching the network."""
    text = reply if isinstance(reply, str) else json.dumps(reply)
    return ("from types import SimpleNamespace as _NS",
            f"ai.call_claude = lambda *a, **k: _NS(content=[_NS(text={text!r})], stop_reason='end_turn')")


def _titles(elements) -> list[str]:
    return [e.proto.title for e in elements]


def test_phase1_notice_and_ai_off_manual_flow(make):
    run, db = make("noprices")
    at = run(PAGE)
    assert "Monitoring only - no orders are placed" in _titles(at.warning)
    assert "does not mean an order was submitted" in _texts(at)
    assert _btn(at, "ta_go").proto.disabled                       # no API key
    _btn(at, "ta_blank").click().run()
    assert not at.exception
    rows = db.instructions()
    assert len(rows) == 1 and rows["status"].iloc[0] == "draft" and rows["parsed_by"].iloc[0] == "manual"
    assert at.session_state["ta_view"] == "review"
    assert "Fix these before activating" in _titles(at.error)
    assert "Choose the stock symbol." in _texts(at)
    activate = [b for b in at.button if b.label == "Activate"]
    assert activate and activate[0].proto.disabled              # errors: activation locked


def test_claude_reading_creates_draft_with_unclear_direction(make):
    reply = {"instructions": [{"symbol": "NABIL", "side": "BUY", "qty_mode": "fixed", "quantity": 100,
                               "target_price": 400, "operator": "<=", "start_date": "2026-11-10",
                               "expiry_date": "2026-12-30", "assumptions": []}], "note": ""}
    run, db = make("noprices", key="sk-test", extra=_stub(reply))
    at = run(PAGE, ta_text="Buy 100 NABIL shares if the price reaches Rs. 400 between November 10 and December 30, 2026.")
    _btn(at, "ta_go").click().run()
    assert not at.exception
    row = db.instructions().iloc[0]
    assert row["parsed_by"] == "claude" and row["operator"] is None and row["quantity"] == 100
    assert at.session_state["ta_view"] == "review"
    assert "does not say whether the price must fall to or rise to Rs. 400.00" in _texts(at)


def test_malformed_claude_reply_saves_nothing(make):
    run, db = make("noprices", key="sk-test", extra=_stub("this is not json"))
    at = run(PAGE, ta_text="Buy 100 NABIL if it falls to 400 by 30 December 2026")
    _btn(at, "ta_go").click().run()
    assert not at.exception
    assert db.instructions().empty
    assert "Claude couldn't answer" in _titles(at.error)


def test_review_confirm_then_pause_resume_cancel(make):
    run, db = make("noprices")
    iid = ta.create_draft(db, {"symbol": "NABIL", "side": "BUY", "quantity": 10, "operator": "<=",
                               "target_price": 400, "start_date": ta.today_npt().isoformat(),
                               "expiry_date": "2027-01-31"})
    at = run(PAGE, ta_view="review")
    k = f"{iid}_1"
    assert "Buy 10 units of NABIL when its price is at or below Rs. 400.00" in _texts(at)
    # Activate without ticking "I have read the summary" is refused
    [b for b in at.button if b.label == "Activate"][0].click().run()
    assert db.instruction(iid)["status"] == "draft"
    at.checkbox(key=f"ta_ok_{k}").check()
    for cb in at.checkbox:
        if cb.key and cb.key.startswith(f"ta_ack_{k}_"):
            cb.check()
    [b for b in at.button if b.label == "Activate"][0].click().run()
    assert not at.exception
    assert db.instruction(iid)["status"] == "active"
    at = run(PAGE, ta_view="manage")
    assert "Watched against downloaded prices; no order is ever sent." in _texts(at)
    _btn(at, f"ta_pause_{iid}").click().run()
    assert db.instruction(iid)["status"] == "paused"
    _btn(at, f"ta_resume_{iid}").click().run()
    assert db.instruction(iid)["status"] == "active"
    _btn(at, f"ta_cxl_go_{iid}").click().run()
    assert db.instruction(iid)["status"] == "cancelled"
    assert list(db.instruction_events(iid)["event"]) == ["created", "confirmed", "paused", "resumed", "cancelled"]


def test_edit_from_manage_returns_to_draft(make):
    run, db = make("noprices")
    iid = ta.create_draft(db, {"symbol": "NABIL", "side": "BUY", "quantity": 10, "operator": "<=",
                               "target_price": 400, "start_date": ta.today_npt().isoformat(),
                               "expiry_date": "2027-01-31"})
    c = ta.build_context(db)
    ta.confirm(db, iid, {w.key for w in ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))}, c)
    at = run(PAGE, ta_view="manage")
    _btn(at, f"ta_edit_{iid}").click().run()
    assert not at.exception
    assert db.instruction(iid)["status"] == "draft" and at.session_state["ta_view"] == "review"


def test_history_shows_audit_trail_and_copy(make):
    run, db = make("noprices")
    iid = ta.create_draft(db, {"symbol": "NABIL", "side": "BUY", "quantity": 10, "operator": "<=",
                               "target_price": 400, "start_date": ta.today_npt().isoformat(),
                               "expiry_date": "2027-01-31"})
    ta.cancel(db, iid)
    at = run(PAGE, ta_view="history")
    assert "Audit trail" in [s.value for s in at.subheader]
    assert len(at.dataframe) == 1
    assert _btn(at, f"ta_resume_{iid}") is None and _btn(at, f"ta_edit_{iid}") is None   # closed: no way back
    _btn(at, f"ta_copy_{iid}").click().run()
    assert not at.exception
    drafts = db.instructions(["draft"])
    assert len(drafts) == 1 and drafts["id"].iloc[0] != iid


def test_page_in_nepali(make):
    run, db = make("noprices")
    ta.create_draft(db, {"symbol": "NABIL", "side": "SELL", "qty_mode": "all", "operator": ">=",
                         "target_price": 600, "start_date": "2027-01-01", "expiry_date": "2027-12-31"})
    at = run(PAGE, lang="ne", ta_view="review")
    assert not at.exception
    text = _texts(at)
    assert "रु. ६००.००" in text and "सबै कित्ता बिक्री" in text
    assert "निगरानी मात्र - कुनै अर्डर राखिँदैन" in _titles(at.warning)
