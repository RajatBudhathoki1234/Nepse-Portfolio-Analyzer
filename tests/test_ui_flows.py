"""UI flows driven through Streamlit's AppTest (no browser, no network, no API calls).

Each test runs app.py with one page function called directly instead of st.navigation, against a
temporary database seeded with two trades and a price snapshot.
"""
import os
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).parent.parent
PAGES = ["page_dashboard", "page_holdings", "page_transactions", "page_watchlist", "page_history", "page_news",
         "page_ai", "page_advisor", "page_rebalance", "page_scenario", "page_statements", "page_reports",
         "page_settings"]


@pytest.fixture()
def app(tmp_path, monkeypatch):
    from nepse.db import PortfolioDB, utc_now_iso
    dbp = tmp_path / "ui.db"
    db = PortfolioDB(dbp)
    db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
    db.add_transaction("2025-02-10", "UPPER", "BUY", 50, 200, 0)
    db.set_sector("NABIL", "Commercial Banks")
    db.set_sector("UPPER", "Hydropower")
    db.save_snapshot(pd.DataFrame({"symbol": ["NABIL", "UPPER"], "ltp": [600.0, 180.0], "prev_close": [590.0, 182.0]}),
                     "test", "2026-11-26", utc_now_iso())
    monkeypatch.setenv("NEPSE_DB_PATH", str(dbp))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")          # never reach the real API from tests
    wrap = tmp_path / "wrap.py"
    app_path = (ROOT / "app.py").as_posix()
    wrap.write_text(
        "import os, sys\n"
        f"APP = r'{app_path}'\n"
        "sys.path.insert(0, os.path.dirname(APP))\n"
        "src = open(APP, encoding='utf-8').read()\n"
        "src = src[:src.rfind('st.navigation(')] + os.environ['UI_PAGE'] + '()\\n'\n"
        "exec(compile(src, APP, 'exec'), {'__file__': APP, '__name__': '__main__'})\n", encoding="utf-8")

    def run(page: str, lang: str = "en"):
        from streamlit.testing.v1 import AppTest
        os.environ["UI_PAGE"] = page
        at = AppTest.from_file(str(wrap), default_timeout=120)
        at.session_state["auto_refreshed"] = True        # no price download in tests
        at.session_state["lang"] = lang
        at.run()
        return at
    return run, db


@pytest.mark.parametrize("page", PAGES)
def test_every_page_renders_without_exceptions(app, page):
    run, _ = app
    at = run(page)
    assert not at.exception, [e.value for e in at.exception]


def test_dashboard_numbers_and_cache_refresh_after_a_write(app):
    run, db = app
    at = run("page_dashboard")
    metrics = {m.label: m.value for m in at.metric}
    # cost 100 x 500 + 50 x 200 = Rs. 60,000; unrealized (60,000 + 9,000) - 60,000 = +Rs. 9,000
    assert metrics["Invested"] == "Rs. 60,000"
    assert metrics["Total profit / loss"] == "+Rs. 9,000"          # no sales/dividends: = unrealized
    assert metrics["Total return"] == "+15.00%"                     # 9,000 / 60,000 money in
    assert metrics["Today's change"] == "+Rs. 900"                  # 100 x (600-590) + 50 x (180-182)
    db.add_transaction("2025-03-01", "NABIL", "BUY", 10, 550, 0)    # +Rs. 5,500 cost
    at.run()                                                         # cached state must notice the write
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Invested"] == "Rs. 65,500"


def test_scenario_quick_preset_fills_rows_and_computes(app):
    run, _ = app
    at = run("page_scenario")
    at.pills(key="sc_preset").set_value("mkt-10").run()
    assert not at.exception
    rows = at.session_state["sc_rows"]
    assert rows.to_dict("records") == [{"scope": "all", "target": "", "pct": -10.0}]
    m = {x.label: x.value for x in at.metric}
    # 69,000 x 0.9 = 62,100; unrealized 62,100 - cost 60,000 = +2,100
    assert m["Value now"] == "Rs. 69,000" and m["Value in this scenario"] == "Rs. 62,100"
    assert m["Unrealized P/L in this scenario"] == "+Rs. 2,100"


def test_settings_language_is_saved(app):
    run, db = app
    at = run("page_settings")
    at.segmented_control(key="set_lang").set_value("ne").run()
    assert at.session_state["lang"] == "ne" and db.get_setting("lang") == "ne"
    assert not at.exception
