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
- `nepse/weekly.py` - weekly HTML report: cash-flow adjusted return vs NEPSE (same dates), inline SVG charts, one cached
  Claude summary whose numbers are checked against the facts; `scripts/run_weekly_review.py` runs it (Task Scheduler)
- `nepse/alerts.py` - portfolio alert rules (pure `evaluate()`), dedupe, locked `run_check()`; no Claude calls;
  `scripts/run_alerts.py` runs it without Streamlit (Task Scheduler, Nepal time)
- `nepse/trading_agent.py` - conditional trading instructions (record / review / confirm / manage; never a broker
  or an order). Claude only reads the sentence; Python validates every field, never guesses the price direction
  ("reaches" = ask), detects duplicates/conflicts; every status change goes through `TRANSITIONS` and writes an
  append-only `instruction_events` row; Nepal time throughout
- `nepse/monitor.py` - Phase 2 condition monitoring, deterministic, no Claude: `assess()` / `freshness()` (source
  market date must be the latest NEPSE session; download after confirmation; <= 20 min old in session),
  `run_check()` (job lock, optional download, expiry, one trigger per confirmed version via `db.record_trigger`,
  buy+sell conflicts flagged, `monitor_runs` log), `simulate()` (in-memory copy, saves nothing), `build_demo()`;
  `scripts/run_conditional_orders.py` runs it (never creates a scheduled task; only prints the command)
- `nepse/paper.py` - Phase 3 paper trading, VIRTUAL money only (paper_* tables; never reads or writes
  `transactions`; no broker, no real order). Off by default; each confirmed instruction VERSION needs its own
  authorization; only triggers detected after it and <= 30 min old execute (called by `monitor.run_check`).
  Re-checks fresh price + condition, virtual cash/holdings, conflicts and risk limits (max order, daily value,
  allocation, daily realized loss after fees + est. CGT blocks buys only); emergency stop blocks all. Each trigger
  = one atomic BEGIN IMMEDIATE transaction under a job lock, UNIQUE(trigger_id); failures roll back and are
  recorded. Reuses `fees.trade_fees` and `portfolio.compute_positions` (FIFO cost, CGT); cash settles at once
  (no T+2). Sells before buys within one run. `build_demo()` / `--paper-demo` = isolated demo
- `nepse/tms.py` - Phase 4 MANUAL TMS order preparation (real money, user-entered). No officially authorized retail
  TMS API was found and SEBON directed NEPSE (Aug 2026) to block AI/automated orders, so the app NEVER logs in to,
  types into, clicks on, reads or submits anything in TMS, and never stores passwords/OTP/CAPTCHA/cookies/tokens.
  Open TMS = default browser, approved HTTPS `*.nepsetms.com.np` only. Reachability (anonymous request, redirects
  only inside approved domains) is separate from login status (self-reported, resets daily). Preview from a
  current-session, non-simulated Phase 2 trigger (one per trigger, UNIQUE); `evaluate()` runs at prepare AND before
  review confirmation (stop, version, conflicts, fresh price + condition, whole quantity, RECORDED holdings).
  prepared -> reviewed -> entered ("marked by you, NOT verified"); never "submitted/executed"; no portfolio
  transaction. Expires when a newer session opens. `gateway` column + `GATEWAYS` = seam for a future authorized
  broker API. Demo DB (`tms_demo` setting, `--tms-demo`) previews are never actionable (also a DB CHECK)
- `nepse/agent.py` - Phase 5 background agent behind `run_conditional_orders.py --live` (Task Scheduler every 5 min; no
  Streamlit, no Claude, never TMS). `preflight()` is sqlite-only: refuses missing / Downloads / demo databases (marker
  `database_kind=demo` or "demo" in the file name), writes the heartbeat, stops when paused, outside the Nepal-time window
  or on a user closure date (closure dates only skip runs - never change freshness). `run_live()`: agent lock, PID-checked
  `recover_lock` (never releases a live Python owner), `mark_interrupted`, bounded download retries, DB-lock retries,
  failure streak, `collect` + `deliver` notifications (UNIQUE key; pending/sending/sent/failed/suppressed; 'sent' =
  accepted by Windows, not "delivered"; cap per run + summary; one retry; private mode). Simulated prices only in demo
  runs (`monitor.freshness(allow_simulated=False)`). `status()` is evidence only. `task_commands()` only PRINTS
  PowerShell commands (absolute paths); `--agent-demo` = isolated demo. `status()` keeps "last completed check" and
  "last successful price download" apart. `tests/conftest.py` restores the original nepse modules after every test
  (app.py can reload them under AppTest), so the suite passes in any order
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
