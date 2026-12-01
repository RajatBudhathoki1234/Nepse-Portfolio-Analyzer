"""Phase 6: end-to-end workflow on ISOLATED databases.

sentence -> Claude reading (faked client) -> Python validation -> human confirmation -> background agent (the real
script entry point, --live) -> condition triggered on a fresh price -> authorized paper execution OR manual TMS
preview -> notification -> audit history. Also: internet failure with stale prices, restart, simultaneous processes,
emergency stops, expiry. No network, no real notification, no real order, the real-portfolio table never changes.
Money hand-checked with nepse/fees.py (0.36% commission up to Rs. 50,000, 0.015% SEBON, Rs. 25 DP) and the CGT
period from 22 Sep 2026 (short term 5%)."""
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
import pytest

from nepse import agent, monitor, paper, tms
from nepse import trading_agent as ta
from nepse.db import PortfolioDB
from test_trading_agent import FakeClient

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "run_conditional_orders.py"
TODAY = ta.today_npt()
D1, D2 = monitor.next_trading_days(TODAY, 2)
END = TODAY + timedelta(days=30)


def at(day, hh, mm=0):
    return monitor.at_npt(day, hh, mm)


class Sender:
    def __init__(self):
        self.sent = []

    def __call__(self, title, body):
        self.sent.append(title)
        return True


def _script():
    import importlib.util
    spec = importlib.util.spec_from_file_location("run_conditional_orders_e2e", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def agent_run(path, now, send):
    """The scheduled task's own entry point: run_conditional_orders.py --live (prices already saved: --no-refresh)."""
    return _script().main(["--live", "--no-refresh", "--now", now.isoformat(), "--db", str(path)], send=send)


def snap(db, now, prices, md=None):
    db.save_snapshot(pd.DataFrame({"symbol": list(prices), "ltp": [float(v) for v in prices.values()]}), "ShareSansar",
                     (md or now.astimezone(agent.NPT).date()).isoformat(),
                     (now - timedelta(minutes=1)).replace(microsecond=0).isoformat())


def from_sentence(db, text, item):
    """Claude only reads the sentence (faked); Python validates; the user confirms (every warning ticked)."""
    res = ta.parse_instructions(text, TODAY, client=FakeClient({"instructions": [item], "note": ""}))
    d = res.drafts[0]
    iid = ta.create_draft(db, d.fields, text, "claude", ai_raw=d.raw, assumptions=d.assumptions, issues=d.issues)
    row = db.instruction(iid)
    issues = ta.review_issues(row, ta.fields_of(row), ta.build_context(db))
    assert ta.errors(issues) == [], [i.code for i in issues]
    ta.confirm(db, iid, {w.key for w in ta.warnings(issues)})
    return iid


def item(symbol, side, qty, op, price, qty_mode="fixed"):
    return {"symbol": symbol, "side": side, "qty_mode": qty_mode, "quantity": qty, "target_price": price,
            "operator": op, "start_date": TODAY.isoformat(), "expiry_date": END.isoformat(), "assumptions": []}


@pytest.fixture
def world(tmp_path):
    p = tmp_path / "e2e.db"
    db = PortfolioDB(p)
    db.set_setting("auto_refresh", "0")
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)       # the "real" portfolio side
    db.add_transaction("2025-02-10", "UPPER", "BUY", 50, 200, 0)
    real = db.transactions().to_dict("records")
    rng = f"between {TODAY:%d %B %Y} and {END:%d %B %Y}"
    ids = {
        "buy": from_sentence(db, f"Buy 10 NABIL if the price falls to Rs. 400 or below {rng}.",
                             item("NABIL", "BUY", 10, "<=", 400)),
        "sell": from_sentence(db, f"Sell all my NABIL shares if the price rises to Rs. 480 or above {rng}.",
                              item("NABIL", "SELL", None, ">=", 480, "all")),
        "tms": from_sentence(db, f"Buy 50 UPPER if the price falls to Rs. 180 or below {rng}.",
                             item("UPPER", "BUY", 50, "<=", 180)),
    }
    paper.authorize(db, ids["buy"])
    paper.authorize(db, ids["sell"])                                      # "tms" stays for manual preparation only
    paper.account(db)
    paper.set_enabled(db, True)
    yield p, db, ids, real
    db.conn.close()


def test_full_workflow_with_hand_checked_money(world):
    p, db, ids, real = world
    s = Sender()
    assert {r["parsed_by"] for r in db.instructions().to_dict("records")} == {"claude"}
    assert set(db.instructions()["status"]) == {"active"}

    # before the session: heartbeat only
    assert agent_run(p, at(D1, 10, 30), s) == 0
    assert agent.read_heartbeat(db)["state"] == "outside_hours" and db.monitor_runs().empty

    # internet down at the open: yesterday's price met the condition, but it is stale -> nothing happens
    snap(db, at(TODAY, 15, 10), {"NABIL": 390, "UPPER": 170}, md=TODAY)
    r = agent.run_live(db, at(D1, 11, 5), refresh=True, sleep=lambda x: None, send=s,
                       fetch=lambda: (_ for _ in ()).throw(ConnectionError("offline")))
    assert r["download_failed"] and r["new_triggers"] == [] and paper.orders(db).empty
    st = agent.status(db, at(D1, 11, 6))
    # a completed check is not a download: the last successful download is still yesterday's
    assert st["last_success"] is not None and st["last_download"] < agent._ts(st["last_success"]["started_at"])

    # fresh prices: both buys met -> authorized paper buy fills; UPPER is offered for a MANUAL TMS preview
    snap(db, at(D1, 11, 10), {"NABIL": 398, "UPPER": 178})
    assert agent_run(p, at(D1, 11, 10), s) == 0
    assert {db.instruction(ids[k])["status"] for k in ("buy", "tms")} == {"triggered"}
    (o,) = paper.orders(db).to_dict("records")
    # 10 x 398 = 3,980.00; commission 14.33 + SEBON 0.60 + DP 25 = 39.93; cash 1,00,000 - 4,019.93
    assert (o["status"], o["units"], o["amount"], o["fees"], o["cash_after"]) == ("filled", 10, 3980.0, 39.93, 95980.07)
    assert s.sent[0] == "Paper trade: Buy NABIL" and s.sent[-1] == "NEPSE: 2 more updates"    # cap 3 + summary
    nh = agent.notifications(db).set_index("key")
    tid0 = int(db.triggers().set_index("instruction_id").loc[ids["tms"], "id"])
    assert nh.loc[f"tms:{tid0}", "kind"] == "tms_ready" and nh.loc[f"tms:{tid0}", "status"] == "suppressed"

    # manual TMS preview for UPPER (the user prepares, reviews and enters it in TMS themselves)
    tid = int(db.triggers().set_index("instruction_id").loc[ids["tms"], "id"])
    pid = tms.prepare(db, tid, at(D1, 11, 11))
    pv = tms.confirm_review(db, pid, tms.CHECKLIST, at(D1, 11, 12))
    # 50 x limit 180 = 9,000; commission 32.40 + SEBON 1.35 + DP 25 = 58.75
    assert (pv["amount"], pv["fees"]) == (9000.0, 58.75) and "NOT submitted" in tms.order_text(pv)
    tms.mark_entered(db, pid, "", at(D1, 11, 13))
    assert tms.preparation(db, pid)["status"] == "entered"

    # restart: the same task again with the same prices -> nothing new
    db.conn.close()
    db2 = PortfolioDB(p)
    before = (len(db2.triggers()), len(paper.orders(db2)), len(agent.notifications(db2)), len(s.sent))
    snap(db2, at(D1, 11, 15), {"NABIL": 398, "UPPER": 178})
    assert agent_run(p, at(D1, 11, 15), s) == 0
    assert (len(db2.triggers()), len(paper.orders(db2)), len(agent.notifications(db2)), len(s.sent)) == before

    # price rises: sell ALL virtual NABIL (10 units), CGT from FIFO
    snap(db2, at(D1, 11, 20), {"NABIL": 480})
    assert agent_run(p, at(D1, 11, 20), s) == 0
    sell = paper.orders(db2).iloc[0].to_dict()
    # 10 x 480 = 4,800; fees 17.28 + 0.72 + 25 = 43.00; proceeds 4,757.00; FIFO cost 4,019.93
    # gain 737.07; CGT 5% = 36.85; cash 95,980.07 + 4,757.00 - 36.85 = 1,00,700.22
    assert (sell["side"], sell["units"], sell["fees"], sell["est_cgt"], sell["cash_after"]) == \
        ("SELL", 10, 43.0, 36.85, 100700.22)
    sm = paper.summary(db2, today=D1)
    assert sm["realized_pl"] == pytest.approx(737.07) and sm["realized_net"] == pytest.approx(700.22)
    assert sm["total_value"] == pytest.approx(100700.22) and sm["holdings_value"] == 0

    # audit history across all phases
    ev = db2.instruction_events()
    for iid in (ids["buy"], ids["sell"], ids["tms"]):
        assert {"created", "confirmed", "triggered"} <= set(ev[ev["instruction_id"] == iid]["event"])
    assert {"order_filled"} <= set(paper.events(db2)["event"])
    assert {"prepared", "reviewed", "marked_entered"} <= set(tms.events(db2)["event"])
    assert set(db2.monitor_runs()["trigger"]) == {"scheduled"}
    assert db2.transactions().to_dict("records") == real                     # the real portfolio never changed
    db2.conn.close()
    db.conn = db2.conn = PortfolioDB(p).conn


def test_emergency_stops_end_to_end(world):
    p, db, ids, real = world
    paper.emergency_stop(db, True, "e2e")
    tms.set_halt(db, True, "e2e")
    snap(db, at(D1, 12), {"NABIL": 398, "UPPER": 178})
    s = Sender()
    assert agent_run(p, at(D1, 12), s) == 0
    assert paper.orders(db)["reason"].tolist() == ["halted"]
    tid = int(db.triggers().set_index("instruction_id").loc[ids["tms"], "id"])
    with pytest.raises(tms.TmsError) as e:
        tms.prepare(db, tid, at(D1, 12, 1))
    assert "halted" in [c["code"] for c in e.value.issues]
    assert "Paper trade rejected: NABIL" in s.sent and not any(t.startswith("Order preview") for t in s.sent)
    assert db.transactions().to_dict("records") == real


def test_expired_instruction_end_to_end(world):
    p, db, ids, real = world
    short = from_sentence(db, f"Buy 5 HDL if the price falls to Rs. 900 or below between {TODAY:%d %B %Y} and {TODAY:%d %B %Y}.",
                          {**item("HDL", "BUY", 5, "<=", 900), "expiry_date": TODAY.isoformat()})
    snap(db, at(D1, 12), {"HDL": 880})
    s = Sender()
    assert agent_run(p, at(D1, 12), s) == 0
    assert db.instruction(short)["status"] == "expired" and db.triggers().empty
    assert "Instruction expired: HDL" in s.sent


def test_simultaneous_background_processes_end_to_end(world):
    p, db, ids, real = world
    db.set_setting(monitor.NOTIFY_KEY, "0")                  # no real Windows notification from child processes
    snap(db, at(D1, 12), {"NABIL": 398, "UPPER": 178})
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("NEPSE_DB_PATH", None)
    procs = [subprocess.Popen([sys.executable, str(SCRIPT), "--live", "--no-refresh", "--now", at(D1, 12).isoformat(),
                               "--db", str(p)], cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) for _ in range(3)]
    outs = [x.communicate(timeout=180) for x in procs]
    assert all(x.returncode == 0 for x in procs), outs
    assert len(db.triggers()) == 2 and len(paper.orders(db)) == 1
    assert set(agent.notifications(db)["status"]) == {"suppressed"}
    assert db.transactions().to_dict("records") == real


def test_production_never_uses_demo_or_simulated_data(world, tmp_path):
    p, db, ids, real = world
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL"], "ltp": [390.0]}), monitor.SIM_SOURCE, D1.isoformat(),
                     (at(D1, 12) - timedelta(minutes=1)).isoformat())
    assert agent_run(p, at(D1, 12), Sender()) == 0
    assert db.triggers().empty and paper.orders(db).empty
    demo = tmp_path / "x_demo.db"
    PortfolioDB(demo).conn.close()
    assert agent_run(demo, at(D1, 12), Sender()) == 1
    assert json.loads(db.get_setting(agent.HEARTBEAT_KEY))["state"] == "ok"


def test_alerts_same_as_saved_values_unchanged_and_warning_free():
    import warnings

    from nepse import alerts
    saved = pd.DataFrame({"symbol": ["A", "B"], "ltp": [100.0, 50.0], "prev_close": [None, 49.0]})
    new = pd.DataFrame({"symbol": ["B", "A"], "ltp": [50.0, 100.0], "prev_close": [49.0, None]})
    info = {"fetched_at": at(D1, 12).isoformat(), "market_as_of": D1.isoformat()}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert alerts.same_as_saved(new, D1.isoformat(), saved, info, now_utc=at(D1, 12, 5)) is True
        changed = new.assign(ltp=[50.0, 100.5])
        assert alerts.same_as_saved(changed, D1.isoformat(), saved, info, now_utc=at(D1, 12, 5)) is False
