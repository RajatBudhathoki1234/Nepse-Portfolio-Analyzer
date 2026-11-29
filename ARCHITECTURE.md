# Architecture

A single-user Streamlit app that runs on the investor's own computer. All money maths is Python;
Claude only explains numbers it is given.

```
 Browser ──► app.py (Streamlit UI only: pages, layout, widgets)
               │
               ├── nepse/portfolio.py   FIFO cost, realized/unrealized P/L, summary, KPI ratios
               ├── nepse/risk.py        fixed-rule risk flags (THRESHOLDS) + score
               ├── nepse/fees.py, tax.py  broker/SEBON/DP fees, CGT estimate (dated rates, netted per sale)
               ├── nepse/breakdown.py   itemised BUY/SELL figures + formulas (no new maths)
               ├── nepse/history.py     portfolio value over time from saved closes only
               ├── nepse/insights.py    rule-based sentences, trade preview, filters, watchlist
               ├── nepse/scenario.py    what-if shocks (Python maths)
               ├── nepse/rebalance.py   profile limits, strategies, whole-unit trades, fees
               ├── nepse/statements.py  PDF figures: page check + ratios in Python
               ├── nepse/news.py        news download + tone classification (validated)
               ├── nepse/ai.py, advisor.py  Claude calls, prompts, disclaimer
               ├── nepse/market.py      ShareSansar / MeroLagani download + parsers
               ├── nepse/design.py      tokens, chart style, risk meter (no Streamlit import)
               ├── nepse/i18n.py (+_ne) English / Nepali text, Nepali digit grouping
               └── nepse/db.py          SQLite (data/portfolio.db or $NEPSE_DB_PATH)
```

`app.py` holds no business logic, so every calculation module is tested without a browser.

## Data flow

1. **Prices** - `market.fetch_latest_prices()` downloads ShareSansar's today's-price page (MeroLagani
   as fallback) → `db.save_snapshot()` stores symbol, LTP, previous close, source, the market date the
   source reports, and the download time. On every page the app bar shows those three facts. If all
   sources fail, the error is shown and the last saved snapshot is used. A missing price is "—" and
   excluded from totals; prices are never estimated. Auto-download on start only when prices could
   have changed (`market.should_auto_refresh`).
2. **Transactions** - typed in, imported from CSV / MeroShare (prices filled by the user), or the
   sample file → `transactions` table. Sales of shares not held are blocked.
3. **Portfolio state** - `portfolio.compute_positions()` (FIFO lots; bonus shares at Rs. 0; fees in
   cost) → `value_holdings()` with the latest snapshot → `summarize()` / `kpi_figures()`. Cached with
   `st.cache_data` keyed on `PortfolioDB.data_version()` + connection identity, so any write refreshes it.
4. **Analysis** - risk flags, scenarios, rebalancing, history statistics: pure functions over the
   state above.
5. **Display** - figures formatted by `i18n.UI` (Rs. 12,34,567; Devanagari digits in Nepali).

## Database (`nepse/db.py`, SQLite, git-ignored)

| Table | Holds |
|---|---|
| `transactions` | BUY / SELL / BONUS / DIVIDEND rows: date, symbol, units, price, fees, amount, notes |
| `symbols` | sector chosen by the user per symbol |
| `price_snapshots` | every downloaded price list with source, market date, download time |
| `price_history` | daily OHLC + volume per symbol (MeroLagani) |
| `watchlist` | symbols, note, price when added |
| `news_articles` | downloaded or pasted articles (text capped at 4,000 characters) |
| `ai_cache` | saved Claude results: news sentiment per article+language, daily summaries, PDF extractions |
| `settings` | language, model, risk profile, auto-download |

Old databases are upgraded in place: missing tables are created on open, existing data kept (tested with the news table).

## AI integration

| Feature | Claude does | Python does |
|---|---|---|
| AI insights / advisor | explains a JSON of computed figures; chat answers split into *From your data* / *Interpretation* | every figure, ranking, risk score |
| Scenario simulator | turns a sentence into shocks (JSON schema) and explains the result | validates shocks, applies them, recomputes value/P/L/risk |
| Risk & rebalancing | explains and compares strategies | score, limits, strategies, trade units, fees, capital check |
| Financial statements | extracts figures with page + quote (JSON schema); summary and Q&A | finds each figure on its page, converts units, ratios, growth |
| News sentiment | classifies tone in batches of 5; daily summary | robots.txt check, dedupe, validates ids/sentiment/symbols/sectors, matches holdings |

- One helper (`ai.call_claude`) and one key lookup (Settings for this session → `ANTHROPIC_API_KEY`
  → Windows environment → Streamlit secrets). Any API error becomes `AIUnavailable` and a message.
- Every prompt forbids buy/sell/hold advice and price targets; every output ends with
  "Educational analysis, not investment advice." (`ai.with_disclaimer`).
- Claude is called only from an explicit button or chat message; repeated work is read from `ai_cache`.
- Each AI page shows exactly what is sent ("Exactly what is sent to Claude").

## Security boundaries

| Boundary | Rule |
|---|---|
| API key | never written to the database or logs; Settings value lives only in the browser session; `secrets.toml` and `.env` git-ignored |
| Financial data | stays in local SQLite (`data/`, `*.db` git-ignored); Claude receives computed aggregates and holdings, not the database |
| Untrusted input | article text, PDF text and AI output are data: escaped before Markdown display, labelled as data in prompts, AI JSON validated in Python |
| Network | only ShareSansar, MeroLagani (prices, history, news; robots.txt checked, ~1 s between news requests) and the Anthropic API |
| Trading | the app never places orders; rebalancing trades are labelled hypothetical |

## Testing and demo

`tests/` (216 tests, see VERIFICATION.md). `scripts/make_demo_db.py` builds an isolated
`data/demo.db` from the sample trades plus previously downloaded market data; run it with
`NEPSE_DB_PATH=data/demo.db`.
