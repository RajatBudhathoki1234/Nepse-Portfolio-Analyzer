"""Check portfolio alerts without Streamlit (for Windows Task Scheduler or by hand).

    python scripts/run_alerts.py                       # check now (downloads prices if they could have changed)
    python scripts/run_alerts.py --no-refresh          # saved prices only, no network
    python scripts/run_alerts.py --db data/demo.db     # another database (or set NEPSE_DB_PATH)
    python scripts/run_alerts.py --live                # Task Scheduler, every few minutes: works only Sun-Thu
                                                       # 11:00-15:45 Nepal time, downloads prices, notifies
    python scripts/run_alerts.py --scheduled           # once per session after the close (Nepal time)
    python scripts/run_alerts.py --print-schedule      # print the command that creates the live task
    python scripts/run_alerts.py --test-notification   # show one Windows notification

Never places a trade and never calls Claude. Every check (including skips and failures) is recorded in
the alert_runs table and shown on the Portfolio alerts page; --live runs outside trading hours exit at
once without touching the database. Exit code: 0 ok/skipped, 1 failed.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NPT = timezone(timedelta(hours=5, minutes=45))


def _outside_live_window(now: datetime) -> bool:
    """Cheap pre-check before importing pandas: the task fires every 5 minutes, all day."""
    npt = now.astimezone(NPT)
    return npt.weekday() not in (6, 0, 1, 2, 3) or not ((11, 0) <= (npt.hour, npt.minute) < (15, 45))


def main(argv=None, now_utc: datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=os.environ.get("NEPSE_DB_PATH", str(ROOT / "data" / "portfolio.db")))
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--refresh", action="store_true", help="always download prices first")
    g.add_argument("--no-refresh", action="store_true", help="never download prices")
    m = ap.add_mutually_exclusive_group()
    m.add_argument("--live", action="store_true", help="live mode during NEPSE trading hours (see above)")
    m.add_argument("--scheduled", action="store_true", help="once per session after the close")
    ap.add_argument("--print-schedule", action="store_true")
    ap.add_argument("--test-notification", action="store_true")
    a = ap.parse_args(argv)
    now_utc = now_utc or datetime.now(timezone.utc)
    if a.live and _outside_live_window(now_utc):
        return 0

    sys.path.insert(0, str(ROOT))
    from nepse import alerts, i18n, market
    from nepse.db import PortfolioDB

    db = PortfolioDB(a.db)
    ui = i18n.UI(db.get_setting("lang", "en"))
    if a.print_schedule:
        print(alerts.live_task_command(alerts.pythonw_for(sys.executable), str(Path(__file__).resolve()),
                                       str(Path(a.db).resolve())))
        return 0
    if a.test_notification:
        ok = alerts.toast(ui.T(alerts.NOTIFY_TEXT["title"]).format(severity=ui.T("Information")),
                          "NEPSE Portfolio Insights")
        print("notification sent" if ok else "notifications are not available here")
        return 0

    trigger = "scheduled" if (a.scheduled or a.live) else "script"
    if a.live:
        due, why = alerts.due_for_live_run(db, now_utc)
        if not due:
            return 0                                   # interval not reached: nothing to log
    if a.scheduled:
        due, why = alerts.due_for_scheduled_run(db, now_utc)
        if not due:
            db.start_run(trigger, "skipped", why)
            print(f"skipped: {why}")
            return 0
    if a.refresh or a.live:
        refresh = not a.no_refresh
    elif a.no_refresh:
        refresh = False
    else:
        import pandas as pd
        info = db.last_fetch_info()
        refresh = market.should_auto_refresh(pd.Timestamp(info["fetched_at"]).to_pydatetime() if info else None)

    r = alerts.run_check(db, trigger, refresh=refresh, now_utc=now_utc)
    stamp = now_utc.astimezone(NPT).strftime("%Y-%m-%d %H:%M")
    print(f"[{stamp} Nepal time] {r['status']}: {r['message']}")
    for al in r.get("new_alerts", []):
        print(f"  - [{al['severity']}] {alerts.render(al, i18n.UI('en'))}")
    if (a.live or a.scheduled) and r.get("new_alerts") and db.get_setting(alerts.NOTIFY_KEY, "1") == "1":
        alerts.notify_new(r["new_alerts"], ui)
    return 1 if r["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
