"""Generate the weekly portfolio report without Streamlit (Task Scheduler or by hand).

    python scripts/run_weekly_review.py                        # download, compute, AI summary, save HTML
    python scripts/run_weekly_review.py --no-ai                # rule-based summary only (no API call)
    python scripts/run_weekly_review.py --no-refresh           # saved data only (no network)
    python scripts/run_weekly_review.py --force                # rebuild this week's report
    python scripts/run_weekly_review.py --db data/demo.db --out-dir data/reports/demo
    python scripts/run_weekly_review.py --scheduled            # Task Scheduler: skip if a report was made in the last 6 days
    python scripts/run_weekly_review.py --print-schedule       # schtasks command (Saturday 09:00 Nepal time by default)

Reports are saved as data/reports/weekly_portfolio_<week end>.html (git-ignored). Every run, including
skips and failures, is logged in the report_runs table. Never places a trade or changes a transaction.
Exit code: 0 ok/partial/skipped, 1 failed.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nepse import ai, alerts, weekly  # noqa: E402
from nepse.db import PortfolioDB  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=os.environ.get("NEPSE_DB_PATH", str(ROOT / "data" / "portfolio.db")))
    ap.add_argument("--out-dir", default=None, help="folder for the HTML (default data/reports)")
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--no-refresh", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--scheduled", action="store_true")
    ap.add_argument("--print-schedule", action="store_true")
    a = ap.parse_args(argv)
    # Task Scheduler starts programs in C:\Windows\System32: resolve the user's paths first, then work from the
    # project folder so .streamlit/secrets.toml (the API key, if kept there) is found like in the app.
    a.db = str(Path(a.db).resolve())
    a.out_dir = str(Path(a.out_dir).resolve()) if a.out_dir else None
    os.chdir(ROOT)

    db = PortfolioDB(a.db)
    if a.print_schedule:
        print(weekly.schedule_command(alerts.pythonw_for(sys.executable), str(Path(__file__).resolve()),
                                      str(Path(a.db).resolve()), db.get_setting(weekly.DAY_KEY, weekly.DEFAULT_DAY),
                                      db.get_setting(weekly.TIME_KEY, weekly.DEFAULT_TIME_NPT)))
        return 0
    trigger = "scheduled" if a.scheduled else "script"
    if a.scheduled and not a.force:
        due, why = weekly.due_for_scheduled_run(db)
        if not due:
            db.start_report_run(trigger, "skipped", why)
            print(f"skipped: {why}")
            return 0
    key = None if a.no_ai else ai.find_api_key()[0]
    r = weekly.run_weekly(db, trigger, refresh=not a.no_refresh, use_ai=not a.no_ai, api_key=key,
                          model=db.get_setting("model", ai.DEFAULT_MODEL), force=a.force,
                          out_dir=Path(a.out_dir) if a.out_dir else None)
    print(f"{r['status']}: {r['message']}")
    if r.get("path"):
        print(r["path"])
    return 1 if r["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
