"""AI Portfolio Advisor: a chat about the user's own portfolio.

Python computes every figure (facts()); Claude receives them as JSON and only explains them.
Replies are split into "From your data" (figures copied from the JSON) and "Interpretation"
(Claude's reading), and always end with the disclaimer.
"""
from __future__ import annotations

import json

import pandas as pd

from nepse import ai

MAX_HISTORY = 20  # messages sent back to Claude; older turns are dropped to keep cost down

SUGGESTED = [
    "Give me an overall performance summary of my portfolio.",
    "Which are my best and worst performing stocks?",
    "What are the main strengths and weaknesses of my portfolio?",
    "How concentrated is my portfolio by stock and sector?",
    "How much have I made from realized gains and dividends?",
]

SYSTEM = f"""You are a careful portfolio advisor chatting with a retail investor on the Nepal
Stock Exchange (NEPSE) about THEIR OWN portfolio. The portfolio data is in the JSON below,
computed in Python from their transactions and the latest downloaded prices.

Hard rules:
- Use ONLY figures in the JSON. Never invent, estimate or recall prices, returns, news, company
  facts or forecasts. If the user asks for something not in the JSON (news, future prices,
  stocks they don't hold, fundamentals), say the app does not have that data.
- Do no new arithmetic beyond comparing given numbers; quote figures exactly as given.
- If prices are missing or stale (see market_data and unpriced_symbols), say so and explain
  that unpriced holdings are left out of value and P/L.
- Never tell the user to buy, sell or hold a specific stock and never give price targets.
  You may describe risks, trade-offs and questions worth considering.
- Currency is Nepali rupees (Rs.). Reply in the language the user writes in.
- Structure every answer as two short Markdown sections:
  **From your data** - bullet points of figures taken directly from the JSON.
  **Interpretation** - your plain-language reading of those figures (clearly AI opinion).
- Keep answers concise. End with exactly: "{ai.DISCLAIMER}"
"""


def rankings(valued: pd.DataFrame, n: int = 3) -> dict:
    """Best/worst priced holdings by unrealized return %, plus the biggest positions."""
    v = valued[valued["ltp"].notna() & valued["unrealized_pct"].notna()] if not valued.empty else valued
    if v.empty:
        return {"best_by_return_pct": [], "worst_by_return_pct": [], "largest_positions": []}
    cols = ["symbol", "unrealized_pct", "unrealized_pl", "market_value", "weight_pct"]
    rec = lambda df: df[cols].round(2).to_dict("records")  # noqa: E731
    by_ret = v.sort_values("unrealized_pct", ascending=False)
    return {"best_by_return_pct": rec(by_ret.head(n)),
            "worst_by_return_pct": rec(by_ret.tail(n).iloc[::-1]),
            "largest_positions": rec(v.sort_values("market_value", ascending=False).head(n))}


def facts(summary: dict, valued, realized, assessment: dict, data_info: dict, dividends=None) -> dict:
    payload = ai.build_payload(summary, valued, realized, assessment, data_info, {}, dividends)
    payload.pop("investor_profile", None)
    payload["rankings"] = rankings(valued)
    return payload


def _messages(history: list[dict]) -> list[dict]:
    msgs = [{"role": m["role"], "content": m["content"]} for m in history[-MAX_HISTORY:]]
    while msgs and msgs[0]["role"] != "user":   # the API needs a user turn first
        msgs.pop(0)
    return msgs


def stream_reply(history: list[dict], payload: dict, api_key: str | None = None,
                 model: str = ai.DEFAULT_MODEL, client=None):
    """Yield the reply text as it streams; raises ai.AIUnavailable on any failure."""
    client = client or ai.make_client(api_key)
    system = [{"type": "text", "text": SYSTEM},
              {"type": "text", "text": "Portfolio data (JSON):\n" + json.dumps(payload, default=str),
               "cache_control": {"type": "ephemeral"}}]
    text = ""
    try:
        with client.messages.stream(model=model, max_tokens=2000, system=system,
                                    messages=_messages(history)) as s:
            for chunk in s.text_stream:
                text += chunk
                yield chunk
            final = s.get_final_message()
    except Exception as e:  # noqa: BLE001 - surface any API error to the UI
        raise ai.AIUnavailable(f"Claude API call failed: {e}") from e
    if getattr(final, "stop_reason", None) == "refusal":
        raise ai.AIUnavailable("Claude declined this request. Try rephrasing it.")
    if ai.DISCLAIMER not in text:
        yield f"\n\n*{ai.DISCLAIMER}*"
