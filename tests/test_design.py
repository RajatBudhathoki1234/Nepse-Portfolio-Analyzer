"""Design system, trading-session schedule and portfolio report (the redesign's non-UI code)."""
from datetime import datetime, timezone

import pandas as pd
import plotly.graph_objects as go
import pytest

from nepse import ai, design, market, reports, risk


def test_tokens_and_signed_colours_per_mode():
    assert design.tokens("dark")["gain"] != design.tokens("light")["gain"]
    assert design.tokens(None) == design.tokens("light")
    assert design.signed_color(5, "light") == design.tokens("light")["gain"]
    assert design.signed_color(-1, "dark") == design.tokens("dark")["loss"]
    assert design.signed_color(0, "light") == design.signed_color(float("nan"), "light") == design.tokens("light")["neutral"]
    assert len(design.tokens("light")["categorical"]) == len(design.tokens("dark")["categorical"]) == 8


@pytest.mark.parametrize("score,level", [(0, "Low"), (24, "Low"), (25, "Moderate"), (49, "Moderate"),
                                         (50, "High"), (100, "High"), (None, "Unknown")])
def test_risk_level_bands_match_risk_assess(score, level):
    assert design.risk_level(score) == level


def test_risk_level_agrees_with_assess_on_real_portfolio():
    v = pd.DataFrame({"symbol": ["A", "B"], "sector": ["X", "Y"], "market_value": [70.0, 30.0],
                      "unrealized_pct": [0.0, 0.0], "ltp": [1.0, 1.0]})
    a = risk.assess(v)
    assert design.risk_level(a["score"]) == a["level"]


def test_risk_gauge_figure():
    fig = design.risk_gauge(60, "dark", "Risk")
    ind = fig.data[0]
    assert ind.value == 60 and list(ind.gauge.axis.range) == [0, 100]
    assert [list(s.range) for s in ind.gauge.steps] == [[0, 25], [25, 50], [50, 100]]
    assert design.risk_gauge(None, "light").data[0].value == 0      # empty gauge, number hidden


def test_style_chart_keeps_chart_specific_layout():
    fig = go.Figure(go.Bar(x=[1], y=["a"]))
    fig.update_layout(margin=dict(l=0, r=0, t=40, b=0))
    design.style_chart(fig, "light")
    assert fig.layout.margin.t == 40 and fig.layout.paper_bgcolor == "rgba(0,0,0,0)"
    plain = design.style_chart(go.Figure(), "dark")
    assert plain.layout.margin.t == 8 and plain.layout.legend.orientation == "h"


def test_split_ai_sections_and_disclaimer_footer():
    text = (f"Intro line.\n\n### Snapshot\nValue is Rs. 1,000.\n\n### Main risks\n- One stock is 60%.\n\n*{ai.DISCLAIMER}*")
    sections, footer = design.split_ai_sections(text)
    assert sections == [("", "Intro line."), ("Snapshot", "Value is Rs. 1,000."), ("Main risks", "- One stock is 60%.")]
    assert footer == ai.DISCLAIMER
    assert design.split_ai_sections("Just text.") == ([("", "Just text.")], "")


@pytest.mark.parametrize("utc,open_,reason", [
    ("2026-11-29 06:15", True, "session"),    # Sunday 12:00 NPT
    ("2026-11-29 05:14", False, "before"),    # Sunday 10:59 NPT
    ("2026-11-29 05:15", True, "session"),    # Sunday 11:00 NPT (opens)
    ("2026-11-29 09:15", False, "after"),     # Sunday 15:00 NPT (closed)
    ("2026-11-26 08:00", True, "session"),    # Thursday 13:45 NPT
    ("2026-11-27 07:00", False, "weekend"),   # Friday
    ("2026-11-28 07:00", False, "weekend"),   # Saturday
])
def test_trading_session_schedule(utc, open_, reason):
    s = market.trading_session(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc))
    assert (s["open"], s["reason"]) == (open_, reason)


def test_portfolio_report_uses_only_computed_figures():
    valued = pd.DataFrame({"symbol": ["NABIL", "XYZ"], "sector": ["Commercial Banks", "Unassigned"],
                           "units": [100.0, 10.0], "avg_cost": [500.0, 200.0], "ltp": [600.0, float("nan")],
                           "market_value": [60_000.0, float("nan")], "unrealized_pl": [10_000.0, float("nan")],
                           "unrealized_pct": [20.0, float("nan")], "weight_pct": [100.0, float("nan")]})
    summary = {"market_value": 60_000.0, "invested_cost": 52_000.0, "unrealized_pl": 10_000.0, "unrealized_pct": 20.0,
               "realized_pl": 0.0, "dividends_received": 1_500.0, "total_pl": 11_500.0, "estimated_cgt": 0.0,
               "day_change": -250.0, "unpriced_symbols": ["XYZ"], "holdings_count": 2}
    md = reports.portfolio_report(summary, valued, pd.DataFrame(), {"score": 40, "level": "Moderate", "flags": ["f1"]},
                                  {"source": "ShareSansar", "market_date_reported_by_source": "2026-11-26",
                                   "downloaded_at": "x"}, "now")
    assert "| Market value (priced holdings) | Rs. 60,000 |" in md
    assert "+Rs. 11,500" in md and "-Rs. 250" in md
    assert "Excluded from value and P/L (no downloaded price): XYZ" in md
    assert "| XYZ | Unassigned | 10 | Rs. 200.00 | — | — | — | — | — |" in md    # never guessed
    assert "40/100 (Moderate)" in md and "- f1" in md and ai.DISCLAIMER in md


def _utc(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def test_last_session_close_skips_weekend():
    # Saturday 2026-11-28 12:00 UTC -> last close Thursday 2026-11-26 15:00 NPT = 09:15 UTC
    assert market.last_session_close(_utc("2026-11-28 12:00")) == _utc("2026-11-26 09:15")
    # Sunday 2026-11-29 08:00 UTC (13:45 NPT, in session) -> Thursday's close
    assert market.last_session_close(_utc("2026-11-29 08:00")) == _utc("2026-11-26 09:15")
    # Sunday 10:00 UTC (15:45 NPT, after close) -> Sunday's close
    assert market.last_session_close(_utc("2026-11-29 10:00")) == _utc("2026-11-29 09:15")


@pytest.mark.parametrize("fetched,now,expected", [
    (None, "2026-11-28 12:00", True),                     # nothing saved yet
    ("2026-11-28 11:30", "2026-11-28 12:00", False),      # less than an hour old
    ("2026-11-26 10:00", "2026-11-28 12:00", False),      # Saturday: saved after Thursday's close settled
    ("2026-11-26 09:20", "2026-11-28 12:00", True),       # saved 5 min after close - may not be final
    ("2026-11-26 06:00", "2026-11-26 08:00", True),       # Thursday in session, 2 h old
    ("2026-11-25 10:00", "2026-11-26 03:00", False),      # Thursday 08:45 NPT, before open, after Wed close
])
def test_should_auto_refresh(fetched, now, expected):
    assert market.should_auto_refresh(_utc(fetched) if fetched else None, _utc(now)) is expected
