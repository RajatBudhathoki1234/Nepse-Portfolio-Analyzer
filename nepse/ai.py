"""Claude-powered portfolio insights.

The model receives ONLY numbers already computed in Python (holdings, P/L, risk metrics,
flags, data timestamps) plus the investor's own stated goals. It explains them; it does not
calculate new figures, fetch prices, or tell the user to buy or sell a specific stock.
"""
from __future__ import annotations

import json
import os

from nepse.portfolio import dividends_by_symbol

DEFAULT_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
DISCLAIMER = "Educational analysis, not investment advice."

SYSTEM_PROMPT = f"""You are a careful portfolio analyst helping a retail investor on the
Nepal Stock Exchange (NEPSE) understand their own portfolio.

Hard rules:
- Use ONLY the numbers in the JSON you are given. Never invent, estimate or "recall" prices,
  returns, dividends, news or company facts. If something is missing, say it is missing.
- Dividends in the JSON are cash the investor recorded as credited to their bank (after tax).
  Do not estimate dividend yields, expected or future dividends.
- `estimated_cgt` is a rough capital gains tax estimate from built-in rates that depend on the sale
  date (worked out per sale: lots held more than 365 days are long term, gains and losses within the
  sale are netted, and a sale with an overall loss pays 0); call it an estimate and say the broker's actual deduction
  may differ. P/L figures already include trade fees. `realized_pl` and `total_pl` are before
  the tax; `realized_pl_after_est_cgt` and `total_pl_after_est_cgt` are after it. Use those
  given figures - never subtract the tax or the fees yourself.
- Do not do new arithmetic beyond simple comparisons of the given numbers.
- Never tell the user to buy, sell or hold a specific stock, and never give price targets.
  You may describe risks, trade-offs and questions worth considering (e.g. "your banking
  exposure is 52%; consider whether that matches your goal").
- Mention the market data date given in the JSON, and warn if prices are stale or missing.
- Currency is Nepali rupees (Rs.).
- End with exactly: "{DISCLAIMER}"

Format (Markdown, concise, plain language):
### Snapshot
### What is working
### Main risks
### Fit with your goals
### Questions to consider
"""


class AIUnavailable(RuntimeError):
    pass


KEY_NAME = "ANTHROPIC_API_KEY"


def _clean(key) -> str | None:
    key = str(key or "").strip().strip('"').strip("'").strip()
    return key or None


def _windows_user_env() -> str | None:
    """A key saved with `setx` / System Properties only reaches terminals opened afterwards;
    read it from the registry so an already-open terminal works too."""
    if os.name != "nt":
        return None
    try:
        import winreg
        for root, path in ((winreg.HKEY_CURRENT_USER, "Environment"),
                           (winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(root, path) as k:
                    return _clean(winreg.QueryValueEx(k, KEY_NAME)[0])
            except OSError:
                continue
    except Exception:  # noqa: BLE001
        return None
    return None


def _streamlit_secret() -> str | None:
    try:
        import streamlit as st
        return _clean(st.secrets.get(KEY_NAME))
    except Exception:  # noqa: BLE001 - no secrets.toml, or not running under Streamlit
        return None


def find_api_key(explicit: str | None = None) -> tuple[str | None, str | None]:
    """(key, where it came from). Order: sidebar, environment, Windows user/system
    environment, Streamlit secrets. The key itself is never logged or displayed."""
    for source, get in (("sidebar", lambda: _clean(explicit)),
                        ("environment variable", lambda: _clean(os.environ.get(KEY_NAME))),
                        ("Windows environment variable", _windows_user_env),
                        ("Streamlit secrets", _streamlit_secret)):
        key = get()
        if key:
            return key, source
    return None, None


def get_api_key(explicit: str | None = None) -> str | None:
    return find_api_key(explicit)[0]


def make_client(api_key: str | None = None):
    key = get_api_key(api_key)
    if not key:
        raise AIUnavailable("No Claude API key found. Set the ANTHROPIC_API_KEY environment variable, add it to "
                            ".streamlit/secrets.toml, or paste it on the Settings page.")
    try:
        import anthropic
    except ImportError as e:
        raise AIUnavailable("The 'anthropic' package is not installed (pip install -r requirements.txt).") from e
    return anthropic.Anthropic(api_key=key)


def call_claude(system: str, user_msg: str, api_key: str | None = None, model: str = DEFAULT_MODEL,
                max_tokens: int = 1500, client=None, messages: list | None = None, **kw):
    """One Messages API call with clear errors. `client` lets tests pass a fake."""
    client = client or make_client(api_key)
    try:
        resp = client.messages.create(model=model, max_tokens=max_tokens, system=system,
                                      messages=messages or [{"role": "user", "content": user_msg}], **kw)
    except Exception as e:  # noqa: BLE001 - surface any API error to the UI
        raise AIUnavailable(f"Claude API call failed: {e}") from e
    if getattr(resp, "stop_reason", None) == "refusal":
        raise AIUnavailable("Claude declined this request. Try rephrasing it.")
    return resp


def response_text(resp) -> str:
    return "".join(getattr(b, "text", "") or "" for b in resp.content).strip()


def with_disclaimer(text: str) -> str:
    return text if DISCLAIMER in text else text + f"\n\n*{DISCLAIMER}*"


def build_payload(summary: dict, valued, realized, risk: dict, data_info: dict,
                  profile: dict, dividends=None) -> dict:
    cols = ["symbol", "sector", "units", "avg_cost", "ltp", "market_value",
            "weight_pct", "unrealized_pl", "unrealized_pct", "dividends"]
    if valued is not None:
        cols = [c for c in cols if c in valued.columns]
    holdings = [] if valued is None or valued.empty else (
        valued[cols].round(2).astype(object).where(valued[cols].notna(), None).to_dict("records"))
    realized_by_symbol = {} if realized is None or realized.empty else (
        realized.groupby("symbol")["realized_pl"].sum().round(2).to_dict())
    cgt_by_symbol = {} if realized is None or realized.empty or "est_cgt" not in realized else (
        realized.groupby("symbol")["est_cgt"].sum().round(2).to_dict())
    divs_by_symbol = {k: float(v) for k, v in dividends_by_symbol(dividends).round(2).items()}
    return {
        "market_data": data_info,
        "investor_profile": profile,
        "summary": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in summary.items()},
        "holdings": holdings,
        "realized_pl_by_symbol": realized_by_symbol,          # after fees, before tax
        "estimated_cgt_by_symbol": cgt_by_symbol,             # estimate only
        "dividends_by_symbol": divs_by_symbol,  # includes stocks no longer held
        "risk_assessment": {k: v for k, v in risk.items() if k != "flag_details"},  # UI-only copy
    }


def generate_insights(payload: dict, api_key: str | None = None, model: str = DEFAULT_MODEL,
                      language: str = "English") -> str:
    user_msg = (f"Write the analysis in {language}. Here is the portfolio data as JSON:\n\n"
                f"```json\n{json.dumps(payload, indent=2, default=str)}\n```")
    resp = call_claude(SYSTEM_PROMPT, user_msg, api_key, model, max_tokens=1500)
    return with_disclaimer(response_text(resp))
