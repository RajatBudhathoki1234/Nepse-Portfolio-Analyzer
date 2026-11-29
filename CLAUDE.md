# NEPSE Portfolio Insights - standing orders

## Goal
A Streamlit app that tracks a Nepali investor's NEPSE trades, values the portfolio at the
latest downloaded market prices, and explains profit/loss and risk in plain language.

## User
A retail NEPSE investor with 5-20 stocks who buys on tips and never looks at the whole
portfolio at once.

## Project layout
- `app.py` - Streamlit UI only (pages: Dashboard, Transactions, Holdings & P/L, Price History, AI Insights)
- `nepse/db.py` - SQLite storage (`data/portfolio.db`, git-ignored)
- `nepse/market.py` - free price sources: ShareSansar (primary), MeroLagani (fallback + history)
- `nepse/portfolio.py` - FIFO cost basis, realized/unrealized P/L
- `nepse/risk.py` - rule-based risk flags; thresholds in `THRESHOLDS`
- `nepse/ai.py` - Claude API call and its system prompt (`call_claude` is the shared helper)
- `nepse/advisor.py` - AI advisor chat; facts/rankings in Python, Claude explains (From your data / Interpretation)
- `nepse/statements.py` - PDF report analyzer; Claude extracts (with page + quote), Python verifies on the page and calculates ratios; results cached in `ai_cache`
- `nepse/scenario.py` - what-if simulator; Claude parses text into shocks, Python applies them
- `nepse/rebalance.py` - risk score + hypothetical rebalancing (Python strategies/trades/fees); Claude only explains
- `nepse/news.py` - news download (robots.txt checked) + Claude tone classification (validated, cached); article text is untrusted
- `nepse/design.py` - design tokens, shared chart style (`style_chart`), risk gauge, AI-answer splitter; no Streamlit import
- `nepse/reports.py` - portfolio report (Markdown) from computed figures only
- `nepse/formatting.py` - Rs. display formatting (Nepali digit grouping)
- `nepse/fees.py` - broker commission / SEBON / DP fee table (rates must be verified by the user)
- `nepse/tax.py` - capital gains tax estimate: dated rate periods for resident individuals picked by the
  sale date (rates must be verified; Settings can override them), long term = held MORE than 365 days,
  gains and losses netted within each sale (a loss-making sale pays 0; no netting across sales).
  Headline P/L figures stay after fees and before tax; the tax is subtracted once, only in figures
  labelled net / after est. CGT
- `nepse/breakdown.py` - itemised BUY/SELL breakdowns (formulas) from the FIFO results; no new maths
- `nepse/meroshare.py` - MeroShare transaction-history CSV import (no prices; user fills them)
- `nepse/insights.py` - rule-based dashboard sentences, add-trade preview, filters, stock detail, watchlist
- `nepse/history.py` - portfolio value over time from saved daily closes (days without a real price are skipped)
- `nepse/i18n.py` + `nepse/i18n_ne.py` - English/Nepali UI; wrap every visible string in T("...") and add
  its Nepali entry (a test fails otherwise)
- `scripts/make_demo_db.py` - builds the isolated demo database `data/demo.db` (sample trades + saved market data)
- `tests/` - pytest; run `python -m pytest -q` after every change

## Rules
- Never fabricate a stock price. Prices come only from a source download or the last saved
  snapshot. If a price is missing, show "—" and exclude it from totals; say so on screen.
- Always show where prices came from, the market date the source reports, and when they were downloaded.
- All numbers (P/L, percentages, allocation, risk metrics) are computed in Python.
  Claude only explains numbers it is given; it never calculates or recalls prices.
- Risk flags come from fixed rules in `risk.THRESHOLDS`, not from AI judgment.
- Claude must never tell the user to buy, sell or hold a specific stock or give price targets.
- Every AI output ends with: "Educational analysis, not investment advice."
- Currency is NPR (Rs.) with Nepali digit grouping (12,34,567).
- Keep UI code in app.py and logic in `nepse/` so the logic can be tested.
- Any change to the money math needs a test with a hand-checked number.
- Never commit API keys or the local database.
- Show me a plan before making changes.
