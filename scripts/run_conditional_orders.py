"""Check conditional trading instructions without Streamlit (Task Scheduler or by hand).

    python scripts/run_conditional_orders.py                     # check now (downloads prices if they could have changed)
    python scripts/run_conditional_orders.py --no-refresh        # saved prices only, no network
    python scripts/run_conditional_orders.py --db data/demo.db   # another database (or set NEPSE_DB_PATH)
    python scripts/run_conditional_orders.py --live --db <abs>   # Phase 5 background agent (Task Scheduler, every 5 min):
                                                                 # heartbeat; works only Sun-Thu 11:00-15:45 Nepal time,
                                                                 # not when paused or on a closure date you entered;
                                                                 # downloads prices (3 attempts), checks, executes
                                                                 # AUTHORIZED paper trades, notifies. Refuses demo
                                                                 # databases and anything under Downloads.
    python scripts/run_conditional_orders.py --print-schedule    # PRINT install / status / run / disable / enable /
                                                                 # remove commands (never runs them)
    python scripts/run_conditional_orders.py --agent-demo        # isolated Phase 5 demo: data/agent_demo.db, a simulated
                                                                 # trading day through the background agent
    python scripts/run_conditional_orders.py --test-notification # show one Windows notification
    python scripts/run_conditional_orders.py --demo              # isolated demo: data/conditional_demo.db with
                                                                 # simulated prices and dates (never your database)
    python scripts/run_conditional_orders.py --paper-demo        # isolated Phase 3 paper-trading demo:
                                                                 # data/paper_demo.db (virtual money only)
    python scripts/run_conditional_orders.py --tms-demo          # isolated Phase 4 TMS-preparation demo:
                                                                 # data/tms_demo.db (previews never actionable)

Detects conditions. Triggers of instructions you AUTHORIZED for paper trading are executed in the separate
virtual (paper) account when paper trading is on - virtual money only. It never places a real order, never contacts a broker (TMS), never calls Claude.
Every check (including skips and failures) is logged in monitor_runs and shown on the Trading agent page.
This script never creates or changes a Windows scheduled task; --print-schedule only prints the command
(task name "NEPSE Conditional Orders", separate from the alerts task). Exit code: 0 ok/skipped, 1 failed.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NPT = timezone(timedelta(hours=5, minutes=45))
DEMO_DB = ROOT / "data" / "conditional_demo.db"
PAPER_DEMO_DB = ROOT / "data" / "paper_demo.db"
TMS_DEMO_DB = ROOT / "data" / "tms_demo.db"
AGENT_DEMO_DB = ROOT / "data" / "agent_demo.db"
REAL_DB = ROOT / "data" / "portfolio.db"


def _live(a, now_utc: datetime, send=None, fetch=None, sleep=None) -> int:
    """Background agent: cheap preflight (sqlite only, heartbeat), then one locked check."""
    sys.path.insert(0, str(ROOT))
    from nepse import agent                      # light module: no pandas until a check is due
    ok, state = agent.preflight(a.db, now_utc)
    if not ok:
        if state in agent.REFUSALS:
            print(agent.REFUSALS[state].format(path=Path(a.db).resolve()))
            return 1
        return 1 if state.startswith("db_error") else 0
    from nepse.db import PortfolioDB
    db = PortfolioDB(a.db)
    try:
        kw = {"sleep": sleep} if sleep else {}
        r = agent.run_live(db, now_utc, refresh=not a.no_refresh, fetch=fetch, send=send, **kw)
    finally:
        db.conn.close()
    stamp = now_utc.astimezone(NPT).strftime("%Y-%m-%d %H:%M")
    print(f"[{stamp} Nepal time] {r['status']}: {r.get('message', '')}")
    return 1 if r["status"] == "failed" else 0


def main(argv=None, now_utc: datetime | None = None, send=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=os.environ.get("NEPSE_DB_PATH", str(ROOT / "data" / "portfolio.db")))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--refresh", action="store_true", help="always download prices first")
    g.add_argument("--no-refresh", action="store_true", help="never download prices")
    m = ap.add_mutually_exclusive_group()
    m.add_argument("--live", action="store_true", help="live mode during NEPSE trading hours (see above)")
    m.add_argument("--demo", action="store_true", help="isolated demonstration with simulated prices and dates")
    m.add_argument("--paper-demo", action="store_true", help="isolated paper-trading demonstration (virtual money)")
    m.add_argument("--tms-demo", action="store_true", help="isolated TMS order-preparation demo (never actionable)")
    m.add_argument("--agent-demo", action="store_true", help="isolated background-agent demonstration")
    m.add_argument("--print-schedule", action="store_true")
    m.add_argument("--test-notification", action="store_true")
    ap.add_argument("--demo-db", default=None, help="file for --demo / --paper-demo (recreated each time)")
    ap.add_argument("--now", default=None, help="TESTING ONLY: pretend it is this UTC/ISO time (refused for the "
                                                 "project's real database)")
    a = ap.parse_args(argv)
    if a.now:
        if Path(a.db).resolve() == REAL_DB.resolve():
            sys.path.insert(0, str(ROOT))
            from nepse import agent
            print(agent.REFUSALS["clock"])
            return 1
        t = datetime.fromisoformat(a.now)
        now_utc = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    now_utc = now_utc or datetime.now(timezone.utc)
    if a.live:
        return _live(a, now_utc, send)

    sys.path.insert(0, str(ROOT))
    from nepse import alerts, i18n, market, monitor

    if a.tms_demo:
        from nepse import tms
        demo_db = a.demo_db or str(TMS_DEMO_DB)
        try:
            tms.build_demo(demo_db)
        except ValueError as e:
            print(e)
            return 1
        print(f'Open it with:\n  $env:NEPSE_DB_PATH="{Path(demo_db).resolve()}"; streamlit run app.py')
        return 0
    if a.agent_demo:
        sys.path.insert(0, str(ROOT))
        from nepse import agent
        demo_db = a.demo_db or str(AGENT_DEMO_DB)
        try:
            agent.build_demo(demo_db)
        except ValueError as e:
            print(e)
            return 1
        print(f"\nAgent demo database: {Path(demo_db).resolve()} (simulated prices and notifications; nothing was shown"
              f" in Windows).\nOpen it with:\n  $env:NEPSE_DB_PATH=\"{Path(demo_db).resolve()}\"; streamlit run app.py")
        return 0
    if a.paper_demo:
        from nepse import paper
        demo_db = a.demo_db or str(PAPER_DEMO_DB)
        try:
            steps = paper.build_demo(demo_db)
        except ValueError as e:
            print(e)
            return 1
        print(f"\nPaper demo database: {Path(demo_db).resolve()}  ({len(steps)} simulated checks, virtual money only)."
              f'\nOpen it with:\n  $env:NEPSE_DB_PATH="{Path(demo_db).resolve()}"; streamlit run app.py')
        return 0
    if a.demo:
        a.demo_db = a.demo_db or str(DEMO_DB)
        try:
            steps = monitor.build_demo(a.demo_db)
        except ValueError as e:
            print(e)
            return 1
        print(f"\nDemo database: {Path(a.demo_db).resolve()}  ({len(steps)} simulated checks; prices are labelled "
              f"'{monitor.SIM_SOURCE}'). Open it in the app with:\n"
              f'  $env:NEPSE_DB_PATH="{Path(a.demo_db).resolve()}"; streamlit run app.py')
        return 0

    from nepse.db import PortfolioDB
    db = PortfolioDB(a.db)
    ui = i18n.UI(db.get_setting("lang", "en"))
    if a.print_schedule:
        from nepse import agent
        try:
            c = agent.task_commands(sys.executable, ROOT, a.db)
        except ValueError as e:
            print(e)
            return 1
        print("# NOT run by this script. Review each command, then paste it into PowerShell yourself.")
        print(f"# Python: {c['python']}\n# Script: {c['script']}\n# Database: {c['db']}\n# Working directory: {c['project']}")
        print("# Other existing scheduled tasks are not touched by any of these commands.")
        for k in ("install", "status", "run", "disable", "enable", "remove"):
            print(f"\n# {k}\n{c[k]}")
        return 0
    if a.test_notification:
        ok = (send or alerts.toast)(ui.T(monitor.NOTIFY_TEXT["title"]).format(symbol="NEPSE"),
                                    "NEPSE Portfolio Insights")
        print("notification sent" if ok else "notifications are not available here")
        return 0

    trigger = "scheduled" if a.live else "script"
    if a.live:
        due, _ = monitor.due_for_live_run(db, now_utc)
        if not due:
            return 0                                   # interval not reached: nothing to log
    if a.live or a.refresh:
        refresh = not a.no_refresh
    elif a.no_refresh:
        refresh = False
    else:
        import pandas as pd
        info = db.last_fetch_info()
        refresh = market.should_auto_refresh(pd.Timestamp(info["fetched_at"]).to_pydatetime() if info else None, now_utc)

    r = monitor.run_check(db, trigger, refresh=refresh, now_utc=now_utc)
    stamp = now_utc.astimezone(NPT).strftime("%Y-%m-%d %H:%M")
    print(f"[{stamp} Nepal time] {r['status']}: {r['message']}")
    en = i18n.UI("en")
    from nepse import trading_agent as ta
    for t in r["new_triggers"]:
        print(f"  - {t['instruction_id']}: {ta.summary(t, en)} Price Rs. {t['market_price']:,.2f} "
              f"(market date {t['market_date']}, {t['price_source']})" + (" CONFLICT" if t["conflict"] else ""))
    from nepse import paper
    for o in (r.get("paper") or {}).get("orders", []):
        print(f"  - paper {o.get('instruction_id', '')}: {o['status']} - {paper.render_reason(o['reason'], o.get('params'))}")
    if r["new_triggers"] and db.get_setting(monitor.NOTIFY_KEY, "1") == "1":
        sent = monitor.notify_triggers(r["new_triggers"], ui, send)
        if sent:
            db.mark_triggers_notified([t["id"] for t in r["new_triggers"]])
    return 1 if r["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
