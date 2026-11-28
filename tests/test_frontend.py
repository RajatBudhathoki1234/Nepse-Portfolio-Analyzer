"""Front-end helpers (pure Python): onboarding steps, dashboard status line, Claude error hints,
trend arrows, contrast of the design tokens and the advisor-reply splitter."""
import pytest

from nepse import ai, design, i18n, insights


# ------------------------------------------------------------ onboarding
@pytest.mark.parametrize("prices,trades,states", [
    (False, False, ["current", "todo", "todo"]),        # brand-new install
    (True, False, ["done", "current", "todo"]),          # prices downloaded, no trades yet
    (False, True, ["current", "done", "todo"]),          # trades typed in before any price download
    (True, True, ["done", "done", "done"]),              # guide disappears
])
def test_onboarding_steps(prices, trades, states):
    steps = insights.onboarding_steps(prices, trades)
    assert [s["key"] for s in steps] == ["prices", "trades", "dashboard"]
    assert [s["state"] for s in steps] == states
    assert sum(s["state"] == "current" for s in steps) <= 1
    assert all(s["state"] in design.STEP_STATES for s in steps)
    assert insights.onboarding_progress(steps) == (states.count("done"), 3)


# ------------------------------------------------------------ dashboard status line
def _summary(total_pl, market_value=100_000.0, holdings=3):
    return {"total_pl": total_pl, "market_value": market_value, "holdings_count": holdings}


def test_dashboard_status_words_carry_the_direction():
    # hand check: +8,379 on 2,19,260 put in = +3.82%
    assert insights.dashboard_status(_summary(8_379.0), 3.8215, 2) == \
        "You're up Rs. 8,379 overall (+3.82%). 2 risk flag(s) to look at."
    assert insights.dashboard_status(_summary(-1_250.4), -0.57, 0) == \
        "You're down Rs. 1,250 overall (-0.57%). No rule-based risk flags."
    assert insights.dashboard_status(_summary(500.0), None, 0).startswith("You're up Rs. 500 overall.")


def test_dashboard_status_without_prices_never_shows_a_value():
    s = insights.dashboard_status(_summary(0.0, market_value=0.0), None, 1)
    assert s == "Download prices to see what your holdings are worth. 1 risk flag(s) to look at."
    assert "Rs." not in s


def test_dashboard_status_in_nepali():
    ne = i18n.UI("ne")
    s = insights.dashboard_status(_summary(8_379.0), 3.8215, 2, ui=ne)
    assert "रु. ८,३७९" in s and "+३.८२%" in s and "२" in s


# ------------------------------------------------------------ Claude errors
@pytest.mark.parametrize("msg,kind", [
    ("No Claude API key found. Set the ANTHROPIC_API_KEY environment variable ...", "no_key"),
    ("Claude API call failed: Error code: 401 - {'type': 'authentication_error'}", "auth"),
    ("Claude API call failed: Error code: 400 - Your credit balance is too low", "credit"),
    ("Claude API call failed: Error code: 429 - rate_limit_error", "rate"),
    ("Claude API call failed: Error code: 529 - overloaded_error", "overloaded"),
    ("Claude API call failed: Connection error.", "network"),
    ("Claude returned something unexpected", "other"),
    ("", "other"),
])
def test_ai_error_kind(msg, kind):
    assert insights.ai_error_kind(msg) == kind
    assert insights.AI_ERROR_HINTS[kind]


def test_every_ai_error_hint_is_translated():
    from nepse.i18n_ne import NE
    assert all(h in NE for h in insights.AI_ERROR_HINTS.values())


# ------------------------------------------------------------ arrows, contrast, tokens
@pytest.mark.parametrize("v,arrow", [(12.5, "▲"), (-0.01, "▼"), (0, ""), (None, ""), (float("nan"), "")])
def test_trend_arrow(v, arrow):
    assert design.trend_arrow(v) == arrow


def test_with_arrow_keeps_sign_and_dash():
    assert design.with_arrow("+Rs. 7,185", 7185) == "▲ +Rs. 7,185"
    assert design.with_arrow("-Rs. 5,969", -5969) == "▼ -Rs. 5,969"
    assert design.with_arrow("—", float("nan")) == "—"


def test_contrast_ratio_known_values():
    assert design.contrast_ratio("#000000", "#FFFFFF") == pytest.approx(21.0)
    assert design.contrast_ratio("#FFFFFF", "#FFFFFF") == pytest.approx(1.0)
    assert design.contrast_ratio("#0369A1", "#FFFFFF") == pytest.approx(5.93, abs=0.01)   # README figure


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_text_tokens_meet_wcag_aa_on_every_surface(mode):
    t = design.tokens(mode)
    for fg in ("text", "muted", "accent", "gain", "loss", "warning", "ai"):
        for bg in ("bg", "surface", "surface2"):
            assert design.contrast_ratio(t[fg], t[bg]) >= 4.5, (mode, fg, bg)


def test_icons_are_material_symbols():
    assert all(v.startswith(":material/") and v.endswith(":") for v in design.ICONS.values())


# ------------------------------------------------------------ advisor replies
def test_split_advisor_reply():
    text = ("Here is a summary.\n\n**From your data**\n- Value Rs. 2,17,269\n- NABIL 41.2%\n\n"
            "**Interpretation**\nThe portfolio leans on one bank.\n\n*" + ai.DISCLAIMER + "*")
    parts = design.split_advisor_reply(text)
    assert parts["lead"] == "Here is a summary."
    assert parts["data"] == "- Value Rs. 2,17,269\n- NABIL 41.2%"
    assert parts["interpretation"] == "The portfolio leans on one bank."
    assert parts["footer"] == ai.DISCLAIMER


def test_split_advisor_reply_without_markers_is_all_interpretation():
    parts = design.split_advisor_reply("Just an opinion.")
    assert parts == {"lead": "", "data": "", "interpretation": "Just an opinion.", "footer": ""}
    # blocks in the wrong order are not trusted as data either
    parts = design.split_advisor_reply("**Interpretation**\nx\n**From your data**\ny")
    assert parts["data"] == "" and "From your data" in parts["interpretation"]


def test_app_uses_card_head_not_markdown_headings():
    """Heading order h1 -> h2: section titles are st.header / card_head, never '###'/'####' Markdown."""
    from pathlib import Path
    src = (Path(__file__).parent.parent / "app.py").read_text(encoding="utf-8")
    assert 'st.markdown("####' not in src and 'st.markdown("###' not in src
    assert "max_upload_size=statements.MAX_BYTES" in src          # uploader states the real 32 MB limit
