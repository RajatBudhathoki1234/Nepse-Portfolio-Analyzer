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
- `estimated_cgt` is a rough capital gains tax estimate from built-in rates; call it an
  estimate and say the broker's actual deduction may differ. All P/L figures are before it.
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


def get_api_key(explicit: str | None = None) -> str | None:
    return explicit or os.environ.get("ANTHROPIC_API_KEY")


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
    divs_by_symbol = {k: float(v) for k, v in dividends_by_symbol(dividends).round(2).items()}
    return {
        "market_data": data_info,
        "investor_profile": profile,
        "summary": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in summary.items()},
        "holdings": holdings,
        "realized_pl_by_symbol": realized_by_symbol,
        "dividends_by_symbol": divs_by_symbol,  # includes stocks no longer held
        "risk_assessment": {k: v for k, v in risk.items() if k != "flag_details"},  # UI-only copy
    }


def generate_insights(payload: dict, api_key: str | None = None, model: str = DEFAULT_MODEL,
                      language: str = "English") -> str:
    key = get_api_key(api_key)
    if not key:
        raise AIUnavailable("No Claude API key. Set ANTHROPIC_API_KEY or paste a key in the sidebar.")
    try:
        import anthropic
    except ImportError as e:
        raise AIUnavailable("The 'anthropic' package is not installed (pip install -r requirements.txt).") from e

    client = anthropic.Anthropic(api_key=key)
    user_msg = (f"Write the analysis in {language}. Here is the portfolio data as JSON:\n\n"
                f"```json\n{json.dumps(payload, indent=2, default=str)}\n```")
    try:
        resp = client.messages.create(model=model, max_tokens=1500, system=SYSTEM_PROMPT,
                                      messages=[{"role": "user", "content": user_msg}])
    except Exception as e:  # noqa: BLE001 - surface any API error to the UI
        raise AIUnavailable(f"Claude API call failed: {e}") from e
    text = "".join(getattr(b, "text", "") for b in resp.content).strip()
    if DISCLAIMER not in text:
        text += f"\n\n*{DISCLAIMER}*"
    return text
