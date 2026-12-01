"""Trading agent, Phase 1: conditional instructions are read (Claude, faked here), checked (Python),
stored with an audit trail and managed. No network, no real Claude calls, nothing is ever executed."""
import json
import re
import sqlite3
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from nepse import ai, i18n, market
from nepse import trading_agent as ta
from nepse.db import PortfolioDB

TODAY = date(2026, 11, 30)
EX1 = "Buy 100 NABIL shares if the price reaches Rs. 400 between November 10 and December 30, 2026."
EX2 = "Sell all my NABIL shares if the price reaches Rs. 600 anytime in 2027."


# ------------------------------------------------------------------ helpers
class FakeClient:
    """Stands in for anthropic.Anthropic: returns a fixed reply and records what was sent."""

    def __init__(self, reply, stop_reason="end_turn", raise_exc=None):
        self.reply, self.stop_reason, self.raise_exc, self.sent = reply, stop_reason, raise_exc, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.sent.append(kw)
        if self.raise_exc:
            raise self.raise_exc
        text = self.reply if isinstance(self.reply, str) else json.dumps(self.reply)
        return SimpleNamespace(content=[SimpleNamespace(text=text)], stop_reason=self.stop_reason)


def item(**kw):
    base = {"symbol": "NABIL", "side": "BUY", "qty_mode": "fixed", "quantity": 100, "target_price": 400,
            "operator": "unclear", "start_date": "2026-11-10", "expiry_date": "2026-12-30", "assumptions": []}
    base.update(kw)
    return base


def parse(text, *items, **kw):
    return ta.parse_instructions(text, TODAY, client=FakeClient({"instructions": list(items), "note": ""}, **kw))


def _db(path=":memory:", ltp=None):
    db = PortfolioDB(path)
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
    if ltp is not None:
        db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [ltp], "prev_close": [ltp]}), "test",
                         "2026-11-27", "2026-11-27T10:00:00+00:00")
    return db


def good(**kw):
    f = {"symbol": "NABIL", "side": "BUY", "qty_mode": "fixed", "quantity": 100, "operator": "<=",
         "target_price": 400.0, "start_date": "2026-11-30", "expiry_date": "2026-12-30"}
    f.update(kw)
    return f


def ctx(db, today=TODAY):
    return ta.build_context(db, today)


def codes(issues):
    return {i.code for i in issues}


def activate(db, iid, today=TODAY):
    c = ctx(db, today)
    ws = ta.warnings(ta.validate(ta.fields_of(db.instruction(iid)), c, iid))
    return ta.confirm(db, iid, {w.key for w in ws}, c)


# ------------------------------------------------------------------ Nepal time
def test_timestamps_and_dates_are_nepal_time():
    assert ta.NPT_OFFSET == market.NPT_OFFSET
    # 18:30 UTC on 29 Nov is 00:15 on 30 Nov in Kathmandu (UTC+05:45)
    assert ta.npt_iso(datetime(2026, 11, 29, 18, 30, tzinfo=timezone.utc)) == "2026-11-30T00:15:00+05:45"
    assert ta.npt_iso().endswith("+05:45")


# ------------------------------------------------------------------ the direction is never guessed
@pytest.mark.parametrize("text, expected", [
    (EX1, set()), (EX2, set()), ("Buy if it hits Rs. 400", set()), ("Buy NABIL at 400", set()),
    ("Buy if the price falls to Rs. 400 or below", {"<="}), ("Sell when it rises above 600", {">="}),
    ("Buy if price is less than 400", {"<="}), ("Sell if price >= 600", {">="}),
    ("NABIL रु. ४०० भन्दा कम भएमा किन्नुहोस्", {"<="}), ("NABIL रु. ६०० भन्दा बढी भएमा बेच्नुहोस्", {">="}),
    ("NABIL को मूल्य ४०० पुगेमा किन्नुहोस्", set()),
    ("Buy if it falls below 400 or rises above 600", {"<=", ">="}),
])
def test_stated_directions(text, expected):
    assert ta.stated_directions(text) == expected


def test_claude_direction_kept_only_when_the_text_states_exactly_that_direction():
    assert ta.reconcile_operator("<=", EX1) is None                       # "reaches": ask the user
    assert ta.reconcile_operator(">=", "Sell when it rises above 600") == ">="
    assert ta.reconcile_operator("<=", "Sell when it rises above 600") is None   # disagrees with the words
    assert ta.reconcile_operator("unclear", "Buy if it falls to 400") is None
    assert ta.reconcile_operator("<=", "falls below 400 or rises above 600") is None


# ------------------------------------------------------------------ Claude reading (faked) + Python checks
def test_example_one_buy_with_reaches_needs_a_direction():
    res = parse(EX1, item(operator="<="))                 # even if Claude picks a direction, "reaches" is unclear
    d = res.drafts[0]
    assert d.fields == {"symbol": "NABIL", "side": "BUY", "qty_mode": "fixed", "quantity": 100, "operator": None,
                        "target_price": 400.0, "start_date": "2026-11-10", "expiry_date": "2026-12-30"}
    assert "operator_unclear" in codes(d.issues)


def test_example_two_sell_all_is_stored_as_dynamic_quantity():
    res = parse(EX2, item(side="SELL", qty_mode="all", quantity=None, target_price=600, operator=">=",
                          start_date="2027-01-01", expiry_date="2027-12-31"))
    f = res.drafts[0].fields
    assert f["qty_mode"] == "all" and f["quantity"] is None and f["operator"] is None
    assert (f["start_date"], f["expiry_date"]) == ("2027-01-01", "2027-12-31")


def test_only_the_sentence_and_date_are_sent_and_prompt_forbids_advice():
    client = FakeClient({"instructions": [], "note": "Not an instruction."})
    res = ta.parse_instructions("Should I buy NABIL?", TODAY, client=client)
    assert res.drafts == [] and res.note == "Not an instruction."
    sent = client.sent[0]
    assert sent["messages"][0]["content"] == ("Today's date (Nepal): 2026-11-30\n\nInstruction text:\n<<<\n"
                                              "Should I buy NABIL?\n>>>")
    assert "never give advice" in sent["system"]
    assert sent["output_config"]["format"]["schema"] == ta.PARSE_SCHEMA


def test_missing_start_defaults_to_today_but_missing_expiry_stays_missing():
    d = parse("Buy 10 NABIL if it falls to 400", item(quantity=10, start_date=None, expiry_date=None)).drafts[0]
    assert d.fields["start_date"] == "2026-11-30" and d.fields["expiry_date"] is None
    assert d.fields["operator"] is None  # Claude said unclear


def test_bikram_sambat_dates_are_never_converted():
    d = parse("Buy 10 NABIL if it falls to 400 by 2083 Poush 15",
              item(quantity=10, start_date=None, expiry_date=None)).drafts[0]
    assert d.fields["start_date"] is None and d.fields["expiry_date"] is None
    assert "bs_date" in codes(ta.text_checks(d.fields, "by 2083 Poush 15"))


@pytest.mark.parametrize("reply, stop", [
    ("this is not json", "end_turn"),
    ({"instructions": "oops", "note": ""}, "end_turn"),
    (["a", "list"], "end_turn"),
    ({"instructions": [item()], "note": ""}, "max_tokens"),
])
def test_malformed_ai_replies_raise_ai_unavailable(reply, stop):
    with pytest.raises(ai.AIUnavailable):
        ta.parse_instructions(EX1, TODAY, client=FakeClient(reply, stop_reason=stop))


def test_api_failure_and_refusal_raise_ai_unavailable():
    with pytest.raises(ai.AIUnavailable, match="Claude API call failed"):
        ta.parse_instructions(EX1, TODAY, client=FakeClient({}, raise_exc=ConnectionError("network down")))
    with pytest.raises(ai.AIUnavailable, match="declined"):
        ta.parse_instructions(EX1, TODAY, client=FakeClient({"instructions": [], "note": ""}, stop_reason="refusal"))


def test_junk_items_are_cleaned_not_crashing_and_capped_at_five():
    junk = item(symbol="NA BIL!", side="HOLD", quantity="lots", target_price=-5, start_date="2026-02-30",
                expiry_date=12345, operator="==")
    res = parse(EX1, junk, "not a dict", *[item()] * 7)
    assert len(res.drafts) == 5
    f, iss = res.drafts[0].fields, codes(res.drafts[0].issues)
    assert f["symbol"] is None and f["side"] is None and f["quantity"] is None and f["target_price"] is None
    assert f["start_date"] is None and f["operator"] is None
    assert {"bad_symbol", "bad_quantity", "bad_price", "bad_date", "operator_unclear"} <= iss


def test_normalize_never_raises_on_any_input():
    for raw in (None, [], "text", {"quantity": float("nan")}, {"quantity": 10.5}, {"quantity": 0},
                {"target_price": float("inf")}, {"target_price": "12,00"}, {"start_date": "tomorrow"}):
        f, _ = ta.normalize(raw)
        assert set(f) == set(ta.FIELDS)
    assert ta.normalize({"quantity": "100", "target_price": "400.555", "symbol": " nabil "})[0] | {} == {
        **{k: None for k in ta.FIELDS}, "qty_mode": "fixed", "quantity": 100, "target_price": 400.56, "symbol": "NABIL"}


def test_numbers_claude_returns_must_appear_in_the_text():
    db = _db()
    # Claude "misread" 100 as 1000 and Rs. 400 as 450: both flagged; the symbol is in the text
    iid = ta.create_draft(db, good(quantity=1000, target_price=450), EX1, "claude",
                          ai_raw=item(quantity=1000, target_price=450, operator="unclear"))
    row = db.instruction(iid)
    found = {i.key for i in ta.review_issues(row, ta.fields_of(row), ctx(db))}
    assert {"number_not_in_text:quantity", "number_not_in_text:target_price"} <= found
    assert "symbol_not_in_text:symbol" not in found
    # once the user corrects the number, the cross-check no longer applies to that field
    ta.save_edits(db, iid, good(quantity=100, target_price=450))
    row = db.instruction(iid)
    found = {i.key for i in ta.review_issues(row, ta.fields_of(row), ctx(db))}
    assert "number_not_in_text:quantity" not in found and "number_not_in_text:target_price" in found


def test_company_name_mapping_is_flagged_for_review():
    issues = ta.text_checks(good(symbol="NIMB"), "Buy 100 Nepal Investment Mega Bank if it falls to 400 by 2026-12-30")
    assert "symbol_not_in_text" in codes(issues)
    assert "symbol_not_in_text" not in codes(ta.text_checks(good(), "Buy 100 Nabil Bank shares at 400"))


def test_year_less_dates_are_flagged():
    assert "year_assumed" in codes(ta.text_checks(good(), "Buy 100 NABIL if it falls to 400 by December 30"))
    assert "year_assumed" not in codes(ta.text_checks(good(), EX1))


def test_reaches_draft_shows_unclear_wording_until_user_chooses():
    db = _db()
    iid = ta.create_draft(db, good(operator=None, start_date="2026-11-10"), EX1, "claude", ai_raw=item())
    row = db.instruction(iid)
    found = codes(ta.review_issues(row, ta.fields_of(row), ctx(db)))
    assert "operator_unclear" in found and "missing_operator" not in found
    ta.save_edits(db, iid, good(operator="<=", start_date="2026-11-10"))
    row = db.instruction(iid)
    found = codes(ta.review_issues(row, ta.fields_of(row), ctx(db)))
    assert "operator_unclear" not in found and "start_past" in found   # 10 Nov is before 30 Nov


# ------------------------------------------------------------------ validation (hand-checked)
def test_errors_block_activation():
    db = _db()
    c = ctx(db)
    assert codes(ta.errors(ta.validate(good(expiry_date=None), c))) == {"missing_expiry"}
    assert "expiry_before_start" in codes(ta.validate(good(start_date="2026-12-31", expiry_date="2026-12-30"), c))
    assert "expiry_past" in codes(ta.validate(good(start_date="2026-11-01", expiry_date="2026-11-29"), c))
    assert "expiry_past" not in codes(ta.validate(good(expiry_date="2026-11-30"), c))      # expiry day counts
    assert "all_on_buy" in codes(ta.validate(good(qty_mode="all", quantity=None), c))
    assert "missing_quantity" in codes(ta.validate(good(quantity=None), c))
    assert "missing_operator" in codes(ta.validate(good(operator=None), c))
    # 3 years = round(365.25 * 3) = 1096 days: 30 Nov 2029 is day 1096 (allowed), 1 Dec 2029 is not
    assert "window_too_long" not in codes(ta.validate(good(expiry_date="2029-11-30"), c))
    assert "window_too_long" in codes(ta.validate(good(expiry_date="2029-12-01"), c))
    blank = ta.validate(ta.normalize({})[0], c)
    assert codes(ta.errors(blank)) == {"missing_symbol", "missing_side", "missing_quantity", "missing_price",
                                       "missing_operator", "missing_start", "missing_expiry"}


def test_holdings_warnings_for_sells():
    db = _db()                                              # holds 100 NABIL
    c = ctx(db)
    assert "sell_more_than_held" in codes(ta.validate(good(side="SELL", quantity=150, operator=">="), c))
    assert "sell_more_than_held" not in codes(ta.validate(good(side="SELL", quantity=100, operator=">="), c))
    assert "no_holding" in codes(ta.validate(good(symbol="UPPER", side="SELL", operator=">="), c))
    assert "unknown_symbol" in codes(ta.validate(good(symbol="ZZZZ"), c))
    assert "unknown_symbol" not in codes(ta.validate(good(), c))
    assert ta.errors(ta.validate(good(side="SELL", qty_mode="all", quantity=None, operator=">="), c)) == []


def test_saved_price_checks_hand_checked():
    c = ctx(_db(ltp=380.0))
    # BUY <= 400 with last saved price 380: already true
    met = [i for i in ta.validate(good(), c) if i.code == "condition_met_now"]
    assert met and met[0].params == {"ltp": "380.00", "date": "2026-11-27"}
    assert "condition_met_now" not in codes(ta.validate(good(target_price=370.0), c))
    # 600 / 380 - 1 = 57.9% away (> 50%): warn; 560 / 380 - 1 = 47.4%: no warning
    assert "far_from_price" in codes(ta.validate(good(side="SELL", operator=">=", target_price=600.0), c))
    assert "far_from_price" not in codes(ta.validate(good(side="SELL", operator=">=", target_price=560.0), c))
    assert "condition_met_now" not in codes(ta.validate(good(), ctx(_db())))   # no saved price: no claim


def test_long_window_and_past_start():
    c = ctx(_db())
    assert "long_window" in codes(ta.validate(good(expiry_date="2027-12-31"), c))       # 396 days
    assert "long_window" not in codes(ta.validate(good(expiry_date="2027-11-30"), c))   # 365 days
    assert "start_past" in codes(ta.validate(good(start_date="2026-11-10"), c))


# ------------------------------------------------------------------ duplicates and conflicts
def test_duplicate_same_side_and_opposite_conflicts():
    db = _db()
    a = ta.create_draft(db, good())                                       # BUY <= 400, 30 Nov - 30 Dec
    c = ctx(db)
    dup = ta.find_conflicts(good(), c)
    assert [(i.code, i.params["other"]) for i in dup] == [("duplicate", a)]
    assert codes(ta.find_conflicts(good(quantity=50), c)) == {"same_side_overlap"}
    # SELL >= 350 can be true together with BUY <= 400 (any price 350-400)
    assert codes(ta.find_conflicts(good(side="SELL", operator=">=", target_price=350.0), c)) == {"opposite_conflict"}
    # bracket: BUY <= 400 and SELL >= 600 can never both be true - no warning
    assert ta.find_conflicts(good(side="SELL", operator=">=", target_price=600.0), c) == []
    # boundary: SELL >= 400 meets BUY <= 400 exactly at Rs. 400
    assert codes(ta.find_conflicts(good(side="SELL", operator=">=", target_price=400.0), c)) == {"opposite_conflict"}
    # dates that do not overlap never conflict
    assert ta.find_conflicts(good(start_date="2027-01-01", expiry_date="2027-01-31"), c) == []
    # an instruction is not compared with itself
    assert ta.find_conflicts(good(), c, self_id=a) == []


def test_cancelled_instructions_do_not_count_as_conflicts():
    db = _db()
    a = ta.create_draft(db, good())
    ta.cancel(db, a)
    assert ta.find_conflicts(good(), ctx(db)) == []


def test_combined_open_sells_exceeding_holding_hand_checked():
    db = _db()                                                            # holds 100
    ta.create_draft(db, good(side="SELL", quantity=60, operator=">=", target_price=600.0))
    c = ctx(db)
    # 60 + 50 = 110 > 100
    w = [i for i in ta.find_conflicts(good(side="SELL", quantity=50, operator=">=", target_price=650.0), c)
         if i.code == "combined_sells_exceed"]
    assert w and w[0].params == {"symbol": "NABIL", "total": "110", "held": "100"}
    # 60 + 40 = 100: fine
    assert "combined_sells_exceed" not in codes(
        ta.find_conflicts(good(side="SELL", quantity=40, operator=">=", target_price=650.0), c))


# ------------------------------------------------------------------ store, lifecycle and audit trail
def test_unique_ids_and_many_simultaneous_instructions():
    db = _db()
    ids = [ta.create_draft(db, good(target_price=300.0 + i)) for i in range(40)]
    assert len(set(ids)) == 40 and all(re.fullmatch(r"TI-[0-9A-F]{8}", i) for i in ids)
    for i in ids[:3]:
        activate(db, i)
    assert sorted(db.instructions(["active"])["id"]) == sorted(ids[:3])
    assert len(db.instructions(["draft"])) == 37


def test_confirmation_requires_no_errors_and_every_warning_ticked():
    db = _db()
    bad = ta.create_draft(db, good(expiry_date=None))
    with pytest.raises(ta.InstructionError) as e:
        ta.confirm(db, bad, set(), ctx(db))
    assert e.value.code == "invalid" and codes(e.value.issues) == {"missing_expiry"}
    warn = ta.create_draft(db, good(side="SELL", quantity=150, operator=">=", target_price=600.0))
    with pytest.raises(ta.InstructionError) as e:
        ta.confirm(db, warn, set(), ctx(db))
    assert e.value.code == "unacknowledged" and "sell_more_than_held" in codes(e.value.issues)
    assert db.instruction(warn)["status"] == "draft"
    text = ta.confirm(db, warn, {"sell_more_than_held:quantity"}, ctx(db))
    row = db.instruction(warn)
    assert row["status"] == "active" and row["confirmed_summary"] == text and row["confirmed_version"] == 1
    assert text == "Sell 150 units of NABIL when its price is at or above Rs. 600.00, from 2026-11-30 to 2026-12-30 (Nepal time)."
    ev = db.instruction_events(warn)
    details = json.loads(ev.iloc[-1]["details"])
    assert details["acknowledged_warnings"] == ["sell_more_than_held:quantity"] and details["summary"] == text


def test_full_lifecycle_is_audited_in_nepal_time():
    db = _db()
    iid = ta.create_draft(db, good(), "typed text", "manual")
    activate(db, iid)
    ta.pause(db, iid)
    ta.resume(db, iid, TODAY)
    ta.save_edits(db, iid, good(quantity=50))               # active -> draft, version 2, confirmation cleared
    row = db.instruction(iid)
    assert row["status"] == "draft" and row["version"] == 2 and row["confirmed_at"] is None
    activate(db, iid)
    assert db.instruction(iid)["confirmed_version"] == 2
    ta.reopen_for_edit(db, iid)
    ta.cancel(db, iid, "changed my mind")
    ev = db.instruction_events(iid)
    assert list(ev["event"]) == ["created", "confirmed", "paused", "resumed", "edited", "confirmed", "edited", "cancelled"]
    assert list(zip(ev["from_status"].fillna(""), ev["to_status"]))[:4] == [
        ("", "draft"), ("draft", "active"), ("active", "paused"), ("paused", "active")]
    assert all(str(a).endswith("+05:45") for a in ev["at"])
    edited = json.loads(ev.iloc[4]["details"])
    assert edited["changes"] == {"quantity": [100, 50]} and edited["from_status"] == "active"
    assert json.loads(ev.iloc[-1]["details"]) == {"reason": "changed my mind"}
    assert json.loads(ev.iloc[0]["details"])["text"] == "typed text"


def test_ai_output_is_kept_for_audit():
    db = _db()
    raw = item(operator="unclear")
    iid = ta.create_draft(db, good(operator=None), EX1, "claude", ai_raw=raw, assumptions=["year from text"])
    assert json.loads(db.instruction(iid)["ai_raw"]) == raw
    created = json.loads(db.instruction_events(iid).iloc[0]["details"])
    assert created["ai_output"] == raw and created["assumptions"] == ["year from text"] and created["parsed_by"] == "claude"


def test_disallowed_transitions_are_refused():
    db = _db()
    iid = ta.create_draft(db, good())
    for fn in (ta.pause, ta.resume, ta.reopen_for_edit):
        with pytest.raises(ta.InstructionError) as e:
            fn(db, iid)
        assert e.value.code == "transition"
    activate(db, iid)
    with pytest.raises(ta.InstructionError):
        ta.confirm(db, iid, set(), ctx(db))                   # already active
    with pytest.raises(ta.InstructionError) as e:
        ta.get(db, "TI-00000000")
    assert e.value.code == "not_found"


def test_cancelled_and_expired_can_never_become_active_again():
    db = _db()
    a = ta.create_draft(db, good())
    ta.cancel(db, a)
    for fn, args in ((ta.resume, ()), (ta.pause, ()), (ta.cancel, ()), (ta.reopen_for_edit, ()),
                     (ta.save_edits, (good(quantity=5),)), (ta.confirm, (set(),))):
        with pytest.raises(ta.InstructionError) as e:
            fn(db, a, *args)
        assert e.value.code in ("terminal", "transition")
    # the database itself refuses, even bypassing the Python rules
    with pytest.raises(sqlite3.DatabaseError, match="cannot change"):
        db.conn.execute("UPDATE trade_instructions SET status = 'active' WHERE id = ?", (a,))
    # the only way forward is a new instruction with a new id
    b = ta.copy_as_new(db, a)
    assert b != a and db.instruction(b)["status"] == "draft" and db.instruction(a)["status"] == "cancelled"
    assert json.loads(db.instruction_events(b).iloc[0]["details"])["copied_from"] == a


def test_expiry_marks_live_instructions_expired_but_not_drafts():
    db = _db()
    act = ta.create_draft(db, good(expiry_date="2026-12-05"))
    activate(db, act)
    paused = ta.create_draft(db, good(expiry_date="2026-12-06", quantity=7))
    activate(db, paused)
    ta.pause(db, paused)
    draft = ta.create_draft(db, good(expiry_date="2026-12-05", quantity=9))
    assert ta.expire_due(db, date(2026, 12, 5)) == 0                  # expiry day itself still counts
    assert ta.expire_due(db, date(2026, 12, 6)) == 1                  # active one expired
    assert db.instruction(act)["status"] == "expired" and db.instruction(draft)["status"] == "draft"
    ev = db.instruction_events(act).iloc[-1]
    assert ev["event"] == "expired" and ev["actor"] == "system"
    # resuming a paused instruction after its expiry expires it instead
    with pytest.raises(ta.InstructionError) as e:
        ta.resume(db, paused, date(2026, 12, 7))
    assert e.value.code == "terminal" and db.instruction(paused)["status"] == "expired"
    with pytest.raises(ta.InstructionError):
        ta.confirm(db, draft, set(), ctx(db, date(2026, 12, 6)))     # draft cannot be activated with a past expiry


def test_audit_trail_is_append_only_and_instructions_are_never_deleted():
    db = _db()
    iid = ta.create_draft(db, good())
    for sql in ("UPDATE instruction_events SET event = 'confirmed'", "DELETE FROM instruction_events",
                "DELETE FROM trade_instructions"):
        with pytest.raises(sqlite3.DatabaseError):
            db.conn.execute(sql)
    assert len(db.instruction_events(iid)) == 1 and db.instruction(iid) is not None


def test_database_refuses_incomplete_non_draft_rows():
    db = _db()
    with pytest.raises(sqlite3.IntegrityError):
        db.conn.execute("INSERT INTO trade_instructions (id, status, created_at, updated_at, status_at)"
                        " VALUES ('TI-X', 'active', 'n', 'n', 'n')")
    with pytest.raises(sqlite3.IntegrityError):   # "all" with a buy
        db.conn.execute("INSERT INTO trade_instructions (id, side, qty_mode, created_at, updated_at, status_at)"
                        " VALUES ('TI-Y', 'BUY', 'all', 'n', 'n', 'n')")


def test_status_change_is_compare_and_set():
    db = _db()
    iid = ta.create_draft(db, good())
    ok = db.update_instruction(iid, expected_status="active", new_status="paused", changes={}, event="paused",
                               now=ta.npt_iso(), details={})
    assert ok is False and db.instruction(iid)["status"] == "draft" and len(db.instruction_events(iid)) == 1
    with pytest.raises(ValueError):
        db.update_instruction(iid, "draft", "draft", {"status": "active"}, "edited", ta.npt_iso(), {})


def test_instructions_survive_an_app_restart(tmp_path):
    path = tmp_path / "portfolio.db"
    db = _db(path)
    iid = ta.create_draft(db, good())
    activate(db, iid)
    db.conn.close()
    again = PortfolioDB(path)                                 # schema creation is idempotent
    row = again.instruction(iid)
    assert row["status"] == "active" and row["quantity"] == 100 and row["target_price"] == 400.0
    assert list(again.instruction_events(iid)["event"]) == ["created", "confirmed"]


def test_unchanged_save_writes_no_event():
    db = _db()
    iid = ta.create_draft(db, good())
    assert ta.save_edits(db, iid, good()) == "draft"
    assert len(db.instruction_events(iid)) == 1 and db.instruction(iid)["version"] == 1


# ------------------------------------------------------------------ summary and languages
def test_summary_sentences():
    assert ta.summary(good()) == ("Buy 100 units of NABIL when its price is at or below Rs. 400.00, "
                                  "from 2026-11-30 to 2026-12-30 (Nepal time).")
    assert ta.summary(good(side="SELL", qty_mode="all", quantity=None, operator=">=", target_price=600.0,
                           start_date="2027-01-01", expiry_date="2027-12-31")) == (
        "Sell all NABIL units you hold at that moment when its price is at or above Rs. 600.00, "
        "from 2027-01-01 to 2027-12-31 (Nepal time).")
    assert "—" in ta.summary(ta.normalize({})[0])
    ne = ta.summary(good(quantity=1200, target_price=1234.5), i18n.UI("ne"))
    assert "१,२००" in ne and "१,२३४.५०" in ne and "बराबर वा कम" in ne and "खरिद" in ne


def test_every_trading_agent_message_has_a_nepali_translation():
    from nepse.i18n_ne import NE
    strings = (set(ta.MESSAGES.values()) | set(ta.REFUSALS.values()) | set(ta.SUMMARY.values())
               | set(ta.SUMMARY_WORDS.values()) | set(ta.STATUS_NAMES.values()) | set(ta.EVENT_NAMES.values())
               | {"quantity", "price", "unknown"})
    assert sorted(s for s in strings if s not in NE) == []
    ph = lambda s: sorted(re.findall(r"\{(\w*)\}", s))  # noqa: E731
    assert [s for s in strings if ph(s) != ph(NE[s])] == []
    assert set(ta.MESSAGES) >= ta.ERROR_CODES


def test_messages_render_in_nepali_with_translated_status():
    i = ta.Issue("duplicate", "", {"other": "TI-1", "status": "active"})
    assert i.text() == "This is the same as instruction TI-1 (active)."
    assert i.text(i18n.UI("ne")) == "यो निर्देशन TI-1 (सक्रिय) जस्तै हो।"
    e = ta.InstructionError("terminal", id="TI-1", status="cancelled")
    assert "रद्द" in e.text(i18n.UI("ne")) and "cancelled" in str(e)
