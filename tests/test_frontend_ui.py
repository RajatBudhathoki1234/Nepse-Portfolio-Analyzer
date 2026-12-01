"""Render tests (AppTest) for first-run, empty, error and no-API-key states.

Each test runs app.py with one page function called directly, against a temporary database in one of
three states: empty (first run), trades without any downloaded price, or trades with prices. The Claude
key lookup is stubbed so the tests behave the same on a laptop that has a key in its environment.
No network, no API calls.
"""
import os
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).parent.parent


def _wrapper(tmp_path: Path, key: str | None, extra: tuple = ()) -> Path:
    lines = ["import os, sys", f"APP = r'{(ROOT / 'app.py').as_posix()}'", "sys.path.insert(0, os.path.dirname(APP))",
             "import nepse",
             "from nepse import ai",
             # mark the freshly imported modules as current so app.py does not reload them (and drop the stub)
             "nepse._source_mtimes = {n: os.path.getmtime(m.__file__) for n, m in list(sys.modules.items())"
             " if (n == 'nepse' or n.startswith('nepse.')) and getattr(m, '__file__', None)}",
             f"ai.find_api_key = lambda explicit=None: ({key!r}, 'environment variable') if {key!r} else (None, None)",
             *extra,
             "src = open(APP, encoding='utf-8').read()",
             "src = src[:src.rfind('st.navigation(')] + os.environ['UI_PAGE'] + '()' + chr(10)",
             "exec(compile(src, APP, 'exec'), {'__file__': APP, '__name__': '__main__'})"]
    wrap = tmp_path / f"wrap_{'key' if key else 'nokey'}.py"
    wrap.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return wrap


@pytest.fixture()
def make(tmp_path, monkeypatch):
    """make(state, key=None) -> run(page, **session) ; state in {'empty', 'noprices', 'priced', 'prices_only'}.
    AppTest runs app.py inside this pytest process: the wrapper stubs nepse.ai.find_api_key and app.py may reload the
    nepse modules. Both are undone after each test, so later tests see the real modules in any order."""
    from nepse import ai as _ai
    from nepse.db import PortfolioDB, utc_now_iso
    monkeypatch.setattr(_ai, "find_api_key", _ai.find_api_key)       # restored at teardown

    def _make(state: str, key: str | None = None, extra: tuple = ()):
        dbp = tmp_path / f"{state}.db"
        db = PortfolioDB(dbp)
        db.set_setting("auto_refresh", "0")
        if state in ("noprices", "priced"):
            db.add_transaction("2025-01-10", "NABIL", "BUY", 100, 500, 0)
            db.add_transaction("2025-02-10", "UPPER", "BUY", 50, 200, 0)
            db.set_sector("NABIL", "Commercial Banks")
        if state in ("priced", "prices_only"):
            db.save_snapshot(pd.DataFrame({"symbol": ["NABIL", "UPPER"], "ltp": [600.0, 180.0],
                                           "prev_close": [590.0, 182.0]}), "test", "2026-11-26", utc_now_iso())
        monkeypatch.setenv("NEPSE_DB_PATH", str(dbp))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "")
        wrap = _wrapper(tmp_path, key, extra)

        def run(page: str, lang: str = "en", **session):
            from streamlit.testing.v1 import AppTest
            os.environ["UI_PAGE"] = page
            at = AppTest.from_file(str(wrap), default_timeout=120)
            at.session_state["auto_refreshed"] = True
            at.session_state["lang"] = lang
            for k, v in session.items():
                at.session_state[k] = v
            at.run()
            assert not at.exception, [e.value for e in at.exception]
            return at
        return run, db
    yield _make                                  # modules are restored by tests/conftest.py


def _btn(at, key):
    found = [b for b in at.button if b.key == key]
    return found[0] if found else None


def _texts(at) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption] + [h.value for h in at.header]
    parts += [str(x.value) for kind in ("error", "warning", "info") for x in getattr(at, kind)]
    return "\n".join(parts)


# ------------------------------------------------------------ get started (first run)
def test_get_started_first_run_marks_prices_as_current_step(make):
    run, _ = make("empty")
    at = run("page_dashboard")
    assert "Get started" in [h.value for h in at.header]
    assert _btn(at, "gs_refresh").proto.type == "primary"         # step 1 is the one thing to do now
    assert _btn(at, "gs_sample").proto.type == "secondary"
    text = _texts(at)
    assert "0 of 3 done" in text and "Do this now" in text
    assert not at.metric                                          # no KPI shows Rs. 0 on an empty portfolio


def test_get_started_after_prices_moves_to_step_two_and_sample_loads(make):
    run, db = make("prices_only")
    at = run("page_dashboard")
    assert _btn(at, "gs_refresh") is None                         # done: no button, a 'Done' badge instead
    assert _btn(at, "gs_sample").proto.type == "primary"
    assert "1 of 3 done" in _texts(at)
    _btn(at, "gs_sample").click().run()
    assert not at.exception
    assert len(db.transactions()) > 0
    assert "Get started" not in [h.value for h in at.header]      # guide disappears once there are trades


def test_get_started_in_nepali(make):
    run, _ = make("empty")
    at = run("page_dashboard", lang="ne")
    assert "सुरु गर्नुहोस्" in [h.value for h in at.header]
    assert "३ मध्ये ० पूरा" in _texts(at)


def test_transactions_opens_import_tab_from_get_started(make):
    run, _ = make("empty")
    at = run("page_transactions", tx_open_import=True)
    assert "tx_open_import" not in at.session_state               # one-shot flag consumed


# ------------------------------------------------------------ holdings with no downloaded price
def test_no_prices_shows_dash_not_zero_on_dashboard(make):
    run, _ = make("noprices")
    at = run("page_dashboard")
    m = {x.label: x.value for x in at.metric}
    assert m["Portfolio value"] == "—" and m["Today's change"] == "—"       # unknown, never Rs. 0
    assert m["Invested"] == "Rs. 60,000"                                      # 100 x 500 + 50 x 200
    assert _btn(at, "pm_refresh").proto.type == "primary"
    text = _texts(at)
    assert "No prices downloaded yet" in text
    assert "Check the symbol spelling" not in text                            # not a spelling problem
    assert "unrealized —" in text and "unrealized Rs. 0" not in text


def test_no_prices_shows_dash_on_holdings(make):
    run, _ = make("noprices")
    at = run("page_holdings")
    m = {x.label: x.value for x in at.metric}
    assert m["Portfolio value"] == "—" and m["Unrealized P/L"] == "—"


def test_priced_dashboard_has_no_missing_prices_banner(make):
    run, _ = make("priced")
    at = run("page_dashboard")
    assert _btn(at, "pm_refresh") is None
    assert {x.label: x.value for x in at.metric}["Portfolio value"] == "Rs. 69,000"   # 100 x 600 + 50 x 180


# ------------------------------------------------------------ empty states: one primary next step
@pytest.mark.parametrize("page,title,button", [
    ("page_holdings", "No holdings yet", "hold_empty_go"),
    ("page_history", "Nothing to chart yet", "hist_empty_go"),
    ("page_ai", "Add holdings first", "ai_empty_go"),
    ("page_advisor", "Add holdings first", "adv_empty_go"),
    ("page_scenario", "Add priced holdings first", "sc_empty_go"),
    ("page_rebalance", "Add priced holdings first", "rb_empty_go"),
    ("page_reports", "Nothing to report yet", "rep_empty_go"),
    ("page_news", "No news saved yet", "news_empty_go"),
    ("page_watchlist", "Nothing on your watchlist yet", None),       # the Add form above is the action
    ("page_transactions", "No transactions yet", None),              # the Add-trade form above is the action
])
def test_empty_states_on_first_run(make, page, title, button):
    run, _ = make("empty")
    at = run(page)
    assert title in [h.value for h in at.header]
    if button:
        assert _btn(at, button).proto.type == "primary"
    # never more than one primary button inside an empty state
    assert sum(1 for b in at.button if b.key and b.key.endswith("_go") and b.proto.type == "primary") <= 1


def test_empty_state_actions_follow_the_data(make):
    run, _ = make("noprices")
    at = run("page_scenario")                    # holdings exist but have no price -> download prices
    assert _btn(at, "sc_empty_go").label == "Refresh prices"
    run, _ = make("empty")
    at = run("page_scenario")                    # nothing at all -> the get-started guide
    assert _btn(at, "sc_empty_go").label == "Open the get-started guide"


def test_price_history_without_saved_history_offers_the_download(make):
    run, _ = make("priced")
    at = run("page_history")
    assert "No saved price history for NABIL" in [h.value for h in at.header]
    assert _btn(at, "hist_none_go").label == "Download NABIL history"
    assert _btn(at, "hist_all").proto.type == "primary"      # nothing to show yet, so it is the card's action


# ------------------------------------------------------------ errors in plain words
def test_failed_price_refresh_explains_and_offers_retry(make):
    run, _ = make("priced")
    at = run("page_dashboard", price_error="MarketDataError: All price sources failed -> ShareSansar: timeout")
    err = at.error[0]
    assert "Your last saved prices (market date 2026-11-26) are still shown" in err.value
    assert "MarketDataError" not in err.value                 # raw text only under 'Technical details'
    assert _btn(at, "hdr_retry").proto.type == "primary"


def test_failed_price_refresh_with_nothing_saved(make):
    run, _ = make("empty")
    at = run("page_holdings", price_error="MarketDataError: offline")
    assert "No prices are saved yet" in at.error[0].value


FAIL_401 = ("def _fail(*a, **k):",
            "    raise ai.AIUnavailable('Claude API call failed: Error code: 401 - authentication_error')",
            "ai.generate_insights = _fail")


def test_claude_error_is_explained_with_next_step(make):
    run, _ = make("priced", key="sk-test-not-used", extra=FAIL_401)    # the call is stubbed: no network
    at = run("page_ai")
    gen = [b for b in at.button if b.label == "Generate insights"][0]
    gen.click().run()
    assert not at.exception
    err = at.error[0].value
    assert "did not accept the API key" in err and "401" not in err
    assert any("Open Settings" in str(p.proto) for p in at.get("page_link"))


# ------------------------------------------------------------ AI pages: no key, what is sent, two kinds of content
@pytest.mark.parametrize("page", ["page_ai", "page_advisor", "page_statements"])
def test_ai_pages_without_key_show_one_way_forward(make, page):
    run, _ = make("priced")                     # key=None
    at = run(page)
    assert _btn(at, "aioff_go").proto.type == "primary"
    assert "AI is off - no Claude API key" in _texts(at)
    assert "Educational analysis, not investment advice." in _texts(at)


def test_ai_buttons_are_disabled_without_key(make):
    run, _ = make("priced")
    at = run("page_ai")
    assert [b for b in at.button if b.label == "Generate insights"][0].disabled
    at = run("page_advisor")
    assert at.chat_input[0].proto.disabled
    assert all(b.disabled for b in at.button if b.proto.type == "secondary" and b.key is None)
    at = run("page_scenario")
    assert [b for b in at.button if b.label == "Convert with Claude"][0].disabled
    assert "AI is off - add a Claude API key in Settings" in _texts(at)


def test_ai_page_with_key_says_nothing_is_sent_until_pressed(make):
    run, _ = make("priced", key="sk-test-not-used")      # nothing is pressed, so nothing is called
    at = run("page_ai")
    assert _btn(at, "aioff_go") is None
    text = _texts(at)
    assert "Nothing is sent to Claude until you press **Generate insights**." in text
    assert "Computed from your data" in text and "AI interpretation" in text   # the legend


def test_advisor_answer_is_split_into_data_and_interpretation(make):
    run, _ = make("priced", key="sk-test-not-used")
    answer = ("**From your data**\n- Value Rs. 69,000\n\n**Interpretation**\nNABIL is most of the portfolio.\n\n"
              "*Educational analysis, not investment advice.*")
    at = run("page_advisor", adv_msgs=[{"role": "user", "content": "Summary?"},
                                       {"role": "assistant", "content": answer}])
    text = _texts(at)
    assert "From your data" in text and "- Value Rs. 69,000" in text
    assert "NABIL is most of the portfolio." in text
    assert "**From your data**" not in [m.value for m in at.markdown]          # markers became badges


# ------------------------------------------------------------ tables
def test_tables_show_dash_for_missing_and_arrows_for_gains(make):
    run, db = make("priced")
    db.add_dividend("2025-06-01", "NABIL", 950.0, "")
    at = run("page_transactions")
    df = at.dataframe[0].value
    div = df[df["side"] == "DIVIDEND"].iloc[0]
    assert div["price"] == "—" and div["fees"] == "—" and div["amount"] == "Rs. 950.00"
    assert "None" not in df.astype(str).to_string()
    at = run("page_holdings")
    hold = at.dataframe[0].value
    assert list(hold["symbol"]) == ["NABIL", "UPPER"]                  # largest value first (60,000 > 9,000)
    assert list(hold.columns[:4]) == ["symbol", "units", "avg_cost", "cost_basis"]   # MeroShare order


def test_dashboard_header_says_how_you_are_doing(make):
    run, _ = make("priced")
    at = run("page_dashboard")
    # total P/L +9,000 on 60,000 put in = +15.00% (same hand check as test_ui_flows)
    assert any("You're up Rs. 9,000 overall (+15.00%)." in m.value for m in at.markdown)


@pytest.mark.parametrize("page,label", [("page_ai", None), ("page_advisor", "Market value"),
                                        ("page_reports", "Portfolio value")])
def test_no_prices_never_shows_rs_zero_value_elsewhere(make, page, label):
    run, _ = make("noprices")
    at = run(page)
    if label:
        assert {m.label: m.value for m in at.metric}[label] == "—"
    if page == "page_ai":     # 'What Claude receives' stats: value unknown -> "—" (Total P/L Rs. 0 here is real:
        md = [m.value for m in at.markdown]                                    # no sales, no dividends)
        assert "**—**" in md and md.count("**Rs. 0**") == 1


# ------------------------------------------------------------ BUY / SELL breakdowns and CGT settings
# Hand check (fees from the rate table): SELL 40 NABIL @ 650 on 2025-06-10, bought 100 @ 500 on 2025-01-10.
#   amount 26,000; commission 0.36% = 93.60, SEBON 0.015% = 3.90, DP 25.00 -> fees 122.50
#   proceeds 25,877.50; FIFO cost 40 x 500 = 20,000; profit 5,877.50
#   held 151 days (< 1 year) -> 7.5%: CGT 440.8125 -> 440.81; net P/L 5,436.69; net proceeds 25,436.69
#   return 5,436.69 / 20,000 = 27.18%
def _with_sale(make):
    run, db = make("priced")
    db.add_transaction("2025-06-10", "NABIL", "SELL", 40, 650, 122.50)
    return run, db


def _breakdowns(at) -> list:
    """The breakdown tables (item / value); the page also has the fee calculator's table."""
    return [t.value for t in at.table if list(t.value.columns) == ["item", "value"]]


def _table_rows(at) -> dict:
    return {r["item"].strip("*"): r["value"].strip("*") for r in _breakdowns(at)[0].to_dict("records")}


def test_sell_preview_shows_hand_checked_breakdown(make):
    from datetime import date
    run, _ = make("priced")
    at = run("page_transactions", t_side_0="SELL", t_symbol_0="NABIL", t_units_0=40.0, t_price_0=650.0,
             t_date_0=date(2025, 6, 10))
    rows = _table_rows(at)
    assert rows["Total fees"] == "Rs. 122.50" and rows["Broker commission (0.36%)"] == "Rs. 93.60"
    assert rows["Profit before tax"] == "+Rs. 5,877.50" and rows["Est. CGT"] == "Rs. 440.81"
    assert rows["Net realized P/L"] == "+Rs. 5,436.69" and rows["Net selling proceeds"] == "Rs. 25,436.69"
    assert rows["Return (after est. CGT)"] == "+27.18%"
    steps = "\n".join(m.value for m in at.markdown)
    assert "held 151 days → short term, rate 7.5%" in steps
    assert "Rates for a sale on 2025-06-10: Until 16 Jul 2026 - held 365 days or less 7.5%, more than 365 days 5%" in steps
    assert not at.warning


def test_selected_sale_in_table_shows_its_saved_breakdown(make):
    run, _ = _with_sale(make)
    at = run("page_transactions", tx_table={"selection": {"rows": [0], "columns": [], "cells": []}})
    rows = _table_rows(at)
    assert rows["Est. CGT"] == "Rs. 440.81" and rows["Net realized P/L"] == "+Rs. 5,436.69"
    tx = at.dataframe[0].value
    sale = tx[tx["side"] == "SELL"].iloc[0]
    assert sale["est_cgt"] == "Rs. 440.81" and sale["net_realized_pl"] == "+Rs. 5,436.69"   # text: BUY rows show "—"
    assert (tx[tx["side"] != "SELL"]["est_cgt"] == "—").all()
    cols = list(tx.columns)
    assert cols.index("est_cgt") < cols.index("notes") and cols.index("net_realized_pl") < cols.index("notes")
    # Nepali: same figures, translated labels
    at = run("page_transactions", lang="ne", tx_table={"selection": {"rows": [0], "columns": [], "cells": []}})
    assert _table_rows(at)["अनुमानित CGT"] == "रु. ४४०.८१"


@pytest.mark.parametrize("row,text", [(0, "Bonus shares are added at Rs. 0 cost"),
                                      (1, "Dividends are recorded as the cash credited after tax")])
def test_selected_bonus_or_dividend_says_there_is_nothing_to_break_down(make, row, text):
    run, db = make("priced")
    db.add_transaction("2025-03-01", "NABIL", "BONUS", 10, 0, 0)
    db.add_dividend("2025-02-20", "NABIL", 500)
    at = run("page_transactions", tx_table={"selection": {"rows": [row], "columns": [], "cells": []}})
    assert text in _texts(at) and not _breakdowns(at)


def test_transactions_without_any_sale_render(make):
    run, _ = make("priced")
    at = run("page_transactions")
    tx = at.dataframe[0].value
    # numeric NaN, or the "—" text (object dtype in pandas 2, "str" dtype in pandas 3)
    assert tx["est_cgt"].isna().all() or (tx["est_cgt"].astype(object) == "—").all()


def test_holdings_realized_table_has_net_columns(make):
    run, _ = _with_sale(make)
    at = run("page_holdings")
    realized = [d.value for d in at.dataframe if "net_realized_pl" in d.value.columns][0]
    assert realized.iloc[0]["est_cgt"] == pytest.approx(440.81)
    assert realized.iloc[0]["net_realized_pl"] == pytest.approx(5_436.69)


def test_settings_cgt_rates_are_saved_used_and_reset_without_warning(make, monkeypatch):
    from streamlit.elements.lib import policies
    run, db = _with_sale(make)
    warned = []
    monkeypatch.setattr(policies._LOGGER, "warning", lambda msg, *a, **k: warned.append(str(msg)))
    at = run("page_settings")
    boxes = {n.key: n for n in at.number_input if "cgt" in n.key}
    assert {k: b.value for k, b in boxes.items()} == {"set_cgt_override_short_pct": None,
                                                       "set_cgt_override_long_pct": None}  # dated rates
    assert _btn(at, "set_cgt_reset").disabled
    periods = [t.value for t in at.table if "Sale dates" in t.value.columns][0]
    assert list(periods["365 days or less"]) == ["7.5%", "10%", "5%"]
    assert list(periods["More than 365 days"]) == ["5%", "7.5%", "3.75%"]
    boxes["set_cgt_override_short_pct"].set_value(10.0).run()
    assert db.get_setting("cgt_override_short_pct") == "10.0"
    _btn(at, "set_cgt_reset").click().run()
    assert {n.key: n.value for n in at.number_input if "cgt" in n.key} == {
        "set_cgt_override_short_pct": None, "set_cgt_override_long_pct": None}
    assert db.get_setting("cgt_override_short_pct") == "" and not at.exception
    [n for n in at.number_input if n.key == "set_cgt_override_long_pct"][0].set_value(2.5).run()   # still editable
    assert db.get_setting("cgt_override_long_pct") == "2.5"
    assert not [w for w in warned if "Session State API" in w], warned
    # an own short-term rate of 10% on the 5,877.50 profit = 587.75 (used by every page through the cached state)
    db.set_setting("cgt_override_short_pct", "10")
    at = run("page_holdings")
    realized = [d.value for d in at.dataframe if "net_realized_pl" in d.value.columns][0]
    assert realized.iloc[0]["est_cgt"] == pytest.approx(587.75)


def test_total_pl_card_says_realized_only_without_prices_even_with_cgt(make):
    run, db = make("noprices")
    db.add_transaction("2025-06-10", "NABIL", "SELL", 40, 650, 122.50)   # CGT 440.81 (hand check above)
    card = {m.label: m for m in run("page_dashboard").metric}["Total profit / loss"]
    assert card.value == "+Rs. 5,878" and card.delta == "Realized + dividends only"
    # with prices the card shows what is left after the estimated tax:
    # unrealized (60 x 600 - 30,000) + (50 x 180 - 10,000) = 5,000; +5,877.50 realized - 440.81 = +10,436.69
    run, db = make("priced")
    db.add_transaction("2025-06-10", "NABIL", "SELL", 40, 650, 122.50)
    card = {m.label: m for m in run("page_dashboard").metric}["Total profit / loss"]
    assert card.value == "+Rs. 10,878" and card.delta == "After est. CGT +Rs. 10,437"


# ------------------------------------------------------------ portfolio alerts page
@pytest.mark.parametrize("lang", ["en", "ne"])
def test_alerts_page_renders_and_check_now_stores_alerts(make, lang):
    run, db = make("priced")
    at = run("page_alerts", lang=lang)
    assert _btn(at, "al_check") is not None
    at = _btn(at, "al_check").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert db.unread_alert_count() > 0                          # NABIL 86.96% of the portfolio, etc.
    text = _texts(at)
    if lang == "ne":
        assert "पोर्टफोलियो सूचना" in at.title[0].value and "गम्भीर" in "\n".join(m.label for m in at.metric)
    else:
        assert "NABIL is 86.96% of your priced portfolio" in text
    for view in ("history", "settings"):
        at.session_state["al_view"] = view
        at.run()
        assert not at.exception, [e.value for e in at.exception]


def test_alerts_page_without_prices_says_so(make):
    run, db = make("noprices")
    at = _btn(run("page_alerts"), "al_check").click().run()
    assert "no prices have been downloaded yet" in _texts(at)


# ------------------------------------------------------------ holdings Grand Total row
def test_holdings_grand_total_row_is_separate_and_portfolio_level(make):
    # NABIL 100 @ 500, LTP 600 / prev 590 ; UPPER 50 @ 200, LTP 180 / prev 182
    # prev value 59,000 + 9,100 = 68,100 ; value 69,000 ; day +900 = +1.32% ; unrealized +9,000 / 60,000 = +15.00%
    run, _ = make("priced")
    at = run("page_holdings")
    hold, tot = at.dataframe[0].value, at.dataframe[1].value
    assert list(hold["symbol"]) == ["NABIL", "UPPER"] and len(tot) == 1      # total is not a stock row
    t = tot.iloc[0]
    assert t["symbol"] == "Total" and t["units"] == "" and t["ltp"] == "" and t["sector"] == ""
    assert t["market_value"] == "Rs. 69,000" and t["prev_value"] == "Rs. 68,100" and t["cost_basis"] == "Rs. 60,000"
    assert t["day_change"].endswith("+Rs. 900") and t["day_pct"].endswith("+1.32%")
    assert t["unrealized_pl"].endswith("+Rs. 9,000") and t["unrealized_pct"].endswith("+15.00%")
    assert t["weight_pct"] == "100.00%"
    assert "Grand total: percentages are worked out from the totals" in _texts(at)


def test_holdings_grand_total_without_prices_and_in_nepali(make):
    run, _ = make("noprices")
    at = run("page_holdings")
    t = at.dataframe[1].value.iloc[0]
    assert t["market_value"] == "" and t["cost_basis"] == "Rs. 60,000"       # unknown, never Rs. 0
    assert "No downloaded price for NABIL, UPPER" in _texts(at)
    run, _ = make("priced")
    t = run("page_holdings", lang="ne").dataframe[1].value.iloc[0]
    assert t["symbol"] == "जम्मा"
    assert t["market_value"] == "रु. ६९,०००"


# ------------------------------------------------------------ weekly review page
def test_weekly_page_empty_then_with_a_saved_report(make, tmp_path):
    run, db = make("priced")
    at = run("page_weekly")
    assert _btn(at, "wk_go") is not None and "No weekly report yet" in _texts(at)
    path = tmp_path / "weekly_portfolio_2026-11-27.html"
    path.write_text("<!DOCTYPE html><html><body><h1>Weekly Portfolio Report</h1></body></html>", encoding="utf-8")
    db.save_weekly_report("2026-11-27", "2026-11-20", "ok", str(path), False,
                          {"week_return_pct": 1.5, "nepse_week_return_pct": 0.5})
    db.start_report_run("scheduled", "ok", "Report saved")
    at = run("page_weekly")
    assert "No weekly report yet" not in _texts(at)
    assert any(b.label == "Download HTML report" for b in at.get("download_button"))
    at = run("page_weekly", lang="ne")
    assert "साप्ताहिक समीक्षा" in at.title[0].value
