# NEPSE Portfolio Insights

A Streamlit dashboard for Nepal Stock Exchange (NEPSE) investors. Record your buy, sell and
bonus transactions, value your portfolio at the **latest downloaded market prices**, see
realized and unrealized profit/loss, check allocation and risk, explore price history, and get
plain-language insights from Claude.

**Who it's for:** retail NEPSE investors with a handful of stocks who buy on tips and never see
the whole portfolio at once.

> Educational analysis, not investment advice.

## Navigation

| Group | Pages |
|---|---|
| **Overview** | Dashboard |
| **Portfolio** | Holdings & P/L, Transactions, Watchlist |
| **Market research** | Price history, News sentiment |
| **AI intelligence** | AI insights, AI advisor, Financial statements |
| **Risk management** | Risk & rebalancing, Scenario simulator |
| **Reports and settings** | Reports, Settings (language, Claude API key for this browser session only, model, default risk profile, automatic price download, appearance) |

Every page starts with the same **app bar**: page title, **NEPSE market status** (open/closed from the
regular Sun–Thu 11:00–15:00 Nepal-time schedule; public holidays are not known to the app), whether
prices are up to date, **Refresh prices**, the glossary, and one line with the price source, the market
date it reports and when prices were downloaded. The 240 px sidebar holds only the navigation and a small
market / AI-key status card.

## Performance

Measured with Streamlit's AppTest on a copy of a real database (73 transactions, 8 holdings, 18 news
articles), median of five warm reruns per page, same 13 pages before and after the Nov 27 redesign:

| | Before | After |
|---|---|---|
| SQL statements per rerun (all 13 pages) | 61 | 54 |
| Risk & rebalancing script time | 293 ms | 176 ms |
| Price history SQL statements | 13 | 6 |
| Script time per rerun (all 13 pages) | 1,528 ms | 1,474 ms (the dashboard now draws more: +21 ms) |

What changed in the redesign: the three rebalancing strategies are cached on (holdings, limits, cash);
Price history finds symbols with saved history from the cached closes instead of one query per holding.
Earlier work (still in place): portfolio state and saved daily closes are cached until the database
changes (`PortfolioDB.data_version()` + connection identity as the cache key); price-freshness lookups
run once per rerun; saved news results are read in one query; the "what is sent to Claude" payload is
built only while its expander is open; the automatic price download on app start runs only when prices
could have changed. No page calls Claude on navigation, theme change or refresh - only on a button press.

## Accessibility

Checked in headless Chrome with a small set of checks run on every page (images without alt text,
unnamed buttons/links, unlabelled fields, heading order, text contrast on computed colours).
Fixed: every page skipped from `h1` to `h3` (now `h1` -> `h2`); low-contrast text in the JSON
payload viewer (now a code block using the theme's code colours). Remaining items are Streamlit
internals: hidden native date inputs without labels, and controls inside collapsed expanders.
Charts carry `alt` text; gains and losses always have a +/- sign or arrow, never colour alone.
Measured contrast: dark accent #38BDF8 is 8.8:1 on the background and 8.0:1 on cards; secondary text
#94A3B8 is 6.7:1 on cards; the light accent #0369A1 is 5.9:1 on white. Dark-mode primary buttons use
dark text on the accent (8.8:1) instead of Streamlit's white text (2.1:1). Keyboard focus has a visible
2 px accent ring, and animations are switched off for viewers who ask for reduced motion. Segmented
controls wrap on phones instead of being clipped. A full axe-core audit was not run.

## Design system

- **Theme** (`.streamlit/config.toml`): dark appearance (background #0B1120, sidebar #0F172A, surfaces
  #111C2E / #172337, borders #263449, accent #38BDF8, gain #34D399, loss #F87171, warning #FBBF24) and
  a light one (background #F5F7FA, white surfaces, accent #0369A1, gain #047857, loss #B91C1C). Inter
  for text with tabular figures for numbers; 26 px page titles, 16 px card titles, 24 px KPI values.
  Switch with the ⋮ menu → System / Light / Dark. The Deploy toolbar is hidden (`toolbarMode = "minimal"`).
- **`nepse/design.py`** (pure Python, tested): the same tokens for code (gain/loss/status colours, card
  surfaces, categorical chart palette), one chart style applied to every Plotly chart, the compact risk
  meter (replaces the large gauge), time-range buttons and the splitter that lays out AI answers.
- **Components in `app.py`:** `card()` (one bordered surface for every panel), `kpi()` (metric on a card),
  `card_head()` (card title with actions on the right), `page_header()` (the app bar), `seg()`
  (segmented control that wraps), `risk_score_block()` (score + level + meter).
- **Gains and losses are never colour-only:** every value carries a +/− sign or an arrow.
- **Three kinds of content look different:** Python figures carry a *Computed from your data* badge; AI
  text sits in a panel with a violet rule and an *AI interpretation* badge; figures read from a PDF are
  marked ✅ / ⚠️ by the page check.
- **Responsive:** `st.grid` with minimum column widths and `st.columns` that stack on phones. Checked in
  headless Chrome at 1920×1080, 1440×900, 1280×800, 768×1024 and 390×844 (no horizontal page overflow).
- **Custom CSS** is one small block on public `.st-key-*` hooks (card surfaces, app-bar rule, AI-panel
  rule), plus the main-container side padding, focus ring, reduced motion and dark-mode button text.

## Features

| Page | What it does |
|---|---|
| **Dashboard** | Row 1: five KPI cards - portfolio value (vs cost), invested, total P/L, total return (total P/L ÷ everything paid for shares bought), today's change; sparklines only from saved daily closes. Row 2: performance chart (value vs cost over time with 1M–All ranges, or P/L by holding when no daily history is saved) beside a compact risk card (score, meter, largest stock, top sector, effective holdings, top rule-based flags). Row 3: allocation donut, sector bars, leaders and laggards. Row 4: key insights (plus a preview of your last AI insight - no new API call), saved news with saved sentiment, recent transactions. At 1440×900 the header, KPIs, chart and risk card fit without scrolling. |
| **Transactions** | Add BUY / SELL / BONUS trades with fees, record cash dividends, delete, import/export CSV, load sample data, set sectors. Blocks sales of shares you don't hold. |
| **Holdings & P/L** | Per-holding units, average cost, LTP, value, unrealized P/L, dividends, weight; realized P/L per sale; dividends per stock |
| **Price History** | Zoomable daily candlestick chart with 1M/3M/6M/1Y/All range buttons with 20/50-day averages, volume, your own buy/sell points, return, volatility and max drawdown; whole-portfolio volatility and drawdown |
| **AI Insights** | Sends the computed numbers plus your goal, horizon and risk tolerance to Claude for a personal explanation (English or Nepali). Shows exactly what was sent. |
| **AI advisor** | Chat with Claude about your own portfolio: performance summary, best/worst holdings, strengths and weaknesses, concentration. Python computes every figure (shown as verified metrics and in the JSON sent to Claude); each answer separates **From your data** from **Interpretation**. Suggested questions, chat history (this session only) and *Clear chat*. Needs an API key. |
| **Financial statements** | Upload a company's annual or quarterly report (PDF, max 32 MB; choose up to 100 pages). Claude extracts revenue, net profit, EPS, assets, liabilities, equity and cash flows with page numbers; Python checks each number against the text of its page (✅/⚠️), converts the report's unit (thousands, lakhs, millions, crores) to Rs., and calculates margins, ROE, ROA, debt-to-equity and growth vs. the previous period, with charts. Optional executive summary and a chat about the report with cited pages. Results are saved by the file's fingerprint, so the same PDF is not sent again. Missing figures stay blank. |
| **Scenario simulator** | Type a what-if ("banks fall 15%, NABIL drops 25%"). Claude turns it into price changes you can check and edit; Python recalculates value, P/L, weights and risk flags, with charts. Claude can then explain the result. Works without an API key if you type the changes yourself. |
| **Risk & rebalancing** | Pick your risk tolerance and horizon (remembered). Python gives a transparent risk score (rule flags + points for breaking your profile limits, every point listed), concentration and sector exposure, and three rule-based **hypothetical** strategies using only stocks you already hold: *cap to profile limits*, *equal weight*, *sector-balanced* — or your own targets (checked: 0–100%, total 100%). It works out whole-unit buy/sell quantities, broker commission + SEBON + DP fees, and checks that buys are covered by sale proceeds plus any extra cash you enter (buys are scaled down if not). Charts compare now / target / after. Claude explains the risks, compares the strategies and their trade-offs for your profile; it never sets weights or quantities. Download the report as Markdown. **No trade is ever placed.** |
| **Reports** | Portfolio report (Markdown: summary, every holding, realized sales, risk check, price source and date) and CSV exports of holdings, realized sales, dividends and transactions. Built only from computed figures - no AI, nothing estimated. |
| **News sentiment** | Downloads recent news from ShareSansar (English) and MeroLagani (Nepali), or you paste an article / NEPSE notice by hand. Claude classifies each article's **tone** (positive / negative / neutral, with confidence), writes a short summary and reason, and names affected symbols and sectors. Python validates that output, matches articles to your holdings (named in the article, or same sector), and draws sentiment-by-day and by-sector charts with company, sector, sentiment, source and date filters. Original link, source and publication date are kept for every article. Optional Claude daily summary. Each article is analysed once and saved, so it is never sent again. Sentiment is not a price prediction. |

## Market data: free sources, never invented

| Data | Source | Notes |
|---|---|---|
| Latest prices | [ShareSansar – Today Share Price](https://www.sharesansar.com/today-share-price) | Primary |
| Latest prices (fallback) | [MeroLagani – Latest Market](https://merolagani.com/LatestMarket.aspx) | Used if ShareSansar fails |
| Daily history | MeroLagani chart data | Downloaded per symbol on request |
| News (English) | [ShareSansar – Latest](https://www.sharesansar.com/category/latest) | Headline, date, article text |
| News (Nepali) | [MeroLagani – News](https://merolagani.com/NewsList.aspx) | Headline, date/time, article text |
| NEPSE notices | [nepalstock.com.np](https://www.nepalstock.com.np/notices) | **Not downloaded** (JavaScript app with a protected API) – paste notices with *Add news manually* |

- **News access rules:** robots.txt is checked before every request (if it can't be read the source is
  skipped); about 1 second between requests; at most 15 new articles per source per download; articles
  already saved are not downloaded again. No login, CAPTCHA or access restriction is bypassed.
- Article text is treated as **untrusted**: it is escaped and wrapped in tags, Claude is told to ignore
  instructions inside it, and Claude's JSON is checked in Python (valid sentiment, article id from the batch,
  symbols kept only if they are in your holdings or the downloaded price list, sectors from the app's list).

- Every price snapshot is saved with its **source**, the **market date the source reports**, and
  the **time it was downloaded**. All three appear in the app bar at the top of every page.
- If every source fails, the app shows the **last saved** prices and says the refresh failed.
- A holding with no downloaded price shows "—" and is **left out of market value**. The app never estimates a price.
- These are public websites, not an official API. If they change their layout, the refresh shows
  an error instead of wrong numbers.
- NEPSE trades Sunday to Thursday, so "latest" prices on a Friday or Saturday are Thursday's close.

## How the numbers are calculated

- **BUY** cost = units × price + fees (enter the total from your broker bill: commission, SEBON fee, DP charge)
- **BONUS** shares cost Rs. 0, which lowers your average cost. Record IPO and rights shares as BUY at the price you paid.
- **SELL** proceeds = units × price − fees. Cost is removed **First-In-First-Out**.
- **DIVIDEND** = the cash dividend credited to your bank **after tax**. It does not change units or cost.
  In CSV files, use units 0, price 0 and put the cash in the `amount` column.
- **Realized P/L** = proceeds − FIFO cost of the units sold. **Unrealized P/L** = units held × LTP − remaining cost.
- **Total P/L** = unrealized + realized + dividends received (dividends from stocks you have sold still count).
- **Fees (optional):** leave *Total fees* at 0 and the app works out broker commission (by trade-size
  slab, minimum Rs. 10) + SEBON fee 0.015% + DP charge Rs. 25. The rates live in `nepse/fees.py`;
  **check them against one of your broker bills**, because SEBON changes them.
- **Capital gains tax (estimate):** each sale's FIFO lots are split by holding period (more than 365 days =
  long term) and taxed at the rates in `nepse/tax.py` (7.5% short term, 5% long term for individuals;
  **verify them**). Losing parts pay nothing. It is shown next to realized P/L and never subtracted from
  any P/L figure. Your broker deducts the real CGT using MeroShare's WACC cost, so it can differ.
  Don't include CGT in the fees of a SELL.
- **MeroShare import:** *Transactions → Import / export*. Upload the CSV from MeroShare's
  *My Transaction History*; buys (ON-CR), sells (ON-DR), bonus, IPO, FPO, rights and auction credits are
  recognised, other rows are listed as skipped. MeroShare has no prices, so you type the price for each
  BUY/SELL before saving (nothing is guessed). Rows you already recorded are unticked.
- P/L is **before capital gains tax**.
- **Risk check:** fixed rules in `nepse/risk.py → THRESHOLDS`. A flag is raised for one stock above 25%,
  one sector above 40%, fewer than 5 holdings, a holding down more than 20%, annual volatility above 30%,
  or a drawdown worse than −25%. Each flag adds points to a 0–100 score (Low < 25 ≤ Moderate < 50 ≤ High).
- **Rebalancing** (`nepse/rebalance.py`): profile limits per stock / sector / number of holdings are
  15/30/8 (Low), 25/40/5 (Medium, same as the risk check) and 35/50/4 (High); an *Under 1 year* horizon
  tightens both caps by 5 points. Profile score = risk-check score + 10 per stock over the cap (max 30),
  10 per sector over the cap (max 20), 10 for too few holdings, 10 for a short horizon with volatility
  above 30% (capped at 100). Trade units are rounded **down** to whole shares, sales never exceed units
  held, and buys are paid only from sale proceeds after fees plus your extra cash. Hand check: 1,00,000
  portfolio, sell 33 AAA at 600 = 19,800 (fees 99.25) → 19,700.75 available; buys of 19,924.25 are scaled
  to 15 BBB + 148 CCC = 19,422.38, leaving 278.37.

## Run it locally (Windows)

You need Python 3.11 or newer (Streamlit 1.67+ requires it). Anaconda works.

```powershell
cd $HOME\Documents\nepse-portfolio-insights
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Optional: get a Claude API key from <https://console.anthropic.com> for the AI features (AI advisor,
AI insights, scenario simulator). The rest of the app works without one. Set it **once**; every AI
feature uses the same key. The app looks in this order:

1. **Settings → Claude API** (this browser session only)
2. **Environment variable** `ANTHROPIC_API_KEY`. To save it permanently on Windows:
   ```powershell
   setx ANTHROPIC_API_KEY "sk-ant-..."
   ```
   The app also reads the saved Windows value directly, so an already-open terminal works too.
3. **Streamlit secrets**: copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml` (git-ignored),
   or paste it into Streamlit Cloud → Settings → Secrets.

Settings says which source was used. The key is never shown, logged or committed.

Start the app:

```powershell
streamlit run app.py
```

Updating the code while the app is running is fine: on the next click the app notices that a file in
`nepse/` changed and reloads the whole package, so new pages and database methods are picked up without a
restart. (Before this fix, a running app could fail with `AttributeError: 'PortfolioDB' object has no
attribute ...`.)

Your browser opens at <http://localhost:8501>. Then:
1. Click **Refresh prices** at the top of the page.
2. Go to **Transactions** → *Import / export* tab → **Load sample transactions** (made-up trades), or add your own.
3. Open **Dashboard**, **Price history** (click *Download history*) and **AI insights**.

The app has a dark (default look) and a light theme: switch in the ⋮ menu → *System / Light / Dark*.

On macOS or Linux, use `source .venv/bin/activate` and `export ANTHROPIC_API_KEY=...` instead.

## Tests

```powershell
python -m pytest -q
```

129 tests (FIFO and fee/tax maths against hand-calculated examples, oversell protection, missing
prices, both price parsers, risk rules, AI-output validation, every page rendering, Nepali text).
Results, manual calculation checks and failure-mode checks: **[VERIFICATION.md](VERIFICATION.md)**.
How it fits together: **[ARCHITECTURE.md](ARCHITECTURE.md)**. Live demo with an isolated sample
portfolio (`python scripts/make_demo_db.py`): **[DEMO_GUIDE.md](DEMO_GUIDE.md)**.

## Project structure

```
app.py                     Streamlit UI
nepse/db.py                SQLite storage (data/portfolio.db, not committed)
nepse/market.py            ShareSansar / MeroLagani download + parsing
nepse/portfolio.py         FIFO cost basis, realized & unrealized P/L
nepse/risk.py              Rule-based risk flags and statistics
nepse/ai.py                Claude prompt and API call
nepse/advisor.py           AI advisor chat: Python-computed facts + rankings, streamed Claude replies
nepse/statements.py        PDF report analyzer: extraction, page checks, ratios (Python), summary and Q&A
nepse/rebalance.py         Profile limits, risk score, rebalancing strategies, trade quantities + fees, report
nepse/design.py            Design tokens, chart style, risk meter/gauge, AI-answer layout (no Streamlit import)
nepse/reports.py           Portfolio report (Markdown) from computed figures
nepse/news.py              News download (robots.txt-checked), Claude tone classification + validation, holdings match
nepse/scenario.py          What-if shocks: validation + Python maths; Claude only parses the sentence and explains
nepse/formatting.py        Rs. formatting with Nepali digit grouping (12,34,567)
nepse/fees.py              Trade fee table and calculator (verify the rates)
nepse/tax.py               Capital gains tax estimate (verify the rates)
nepse/meroshare.py         MeroShare transaction-history import
nepse/insights.py          Plain-language dashboard summary, trade preview, filters, stock detail, watchlist view
nepse/history.py           Portfolio value over time from saved daily closes (never estimated)
nepse/i18n.py, i18n_ne.py  English / Nepali interface text and Nepali-digit number formatting
assets/                    Logo and icon (SVG)
sample_data/               Made-up sample transactions for the demo
tests/                     pytest suite + HTML fixtures
CLAUDE.md                  Standing orders for the AI coding agent
```

## Known limitations

- Price pages are scraped, so a site redesign can break refresh until the parser is updated. The error is shown, and no numbers are guessed.
- Sectors are set by you per symbol. They are not downloaded.
- Financial statements: scanned PDFs have no text layer, so their figures show ⚠️ (can't be checked). Quarterly ROE/ROA are for the period, not annualised. Bank reports use total operating income as revenue.
- Scenario shocks don't compound: the most specific one (stock > sector > all) applies to each holding.
- Rebalancing excludes **capital gains tax** on the hypothetical sales. The minimum lot (10 units,
  `MIN_LOT_UNITS`) is a note to verify with your broker; smaller trades are flagged, not blocked.
  Strategies cannot add new stocks, so with few holdings the profile limits may be impossible to meet (shown).
- News: list-page layouts can change (the download then says so; use manual input). Sentiment is AI's
  reading of the article's tone and can be wrong; it is never a price forecast. Only the first 4,000
  characters of an article are stored and sent. NEPSE's own notices must be pasted by hand.
- Volatility and drawdown apply **today's** weights to past prices, which is an approximation.
