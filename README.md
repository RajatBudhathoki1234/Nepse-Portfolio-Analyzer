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
| **Risk management** | Portfolio alerts (unread count in the title and the sidebar), Risk & rebalancing, Scenario simulator |
| **Conditional trading** | Trading agent (instructions + condition monitoring - never an order) |
| **Reports and settings** | Weekly review, Reports, Settings (language, Claude API key for this browser session only, model, default risk profile, automatic price download, capital gains tax rates, appearance) |

Every page starts with the same **app bar**: page title, **NEPSE market status** (open/closed from the
regular Sun–Thu 11:00–15:00 Nepal-time schedule; public holidays are not known to the app), whether
prices are up to date, **Refresh prices**, the glossary, and one line with the price source, the market
date it reports and when prices were downloaded. The 240 px sidebar holds only the navigation and a small
market / AI-key status card.

## Performance

Measured with Streamlit's AppTest, median of five warm reruns per page, all 13 pages, on a copy of
`data/portfolio_backup_2026-11-27.db` (85 transactions, 8 symbols, 18 news articles; the 73-transaction
database used on Nov 27 no longer exists). Because a single run on this laptop varies by up to ±20 %,
the old code (commit `83a83d5`) and the new code were run **interleaved, three rounds each**, and each
page's median across the rounds is summed. Two harnesses: the one used for the Nov 27 figures (it
recompiles `app.py` on every rerun) and one that compiles it once, as a running Streamlit server does.

| | Before (Nov 27 redesign) | After (Nov 28 front-end pass) |
|---|---|---|
| SQL statements per rerun (all 13 pages) | 54 | **54** |
| Script time, README harness (recompiles app.py) | 1,551.5 ms | 1,589.6 ms (+2.5 %, within noise; compiling the longer app.py costs ~8 ms per page in this harness only: 47.8 → 55.7 ms) |
| Script time, script compiled once (as a server) | 775.8 ms | **763.9 ms** (−1.5 %) |
| Claude calls on load / navigation / theme change / refresh | 0 | 0 |

The same harness gave 54 SQL statements and 1,474 ms on Nov 27 on a different database and day; times
are only comparable within one measurement session. What kept the budget while adding onboarding,
empty/error states and AI notes: download files (portfolio report, risk report, CSV exports) are now
built only when their button is clicked (`st.download_button` with a callable); the app-bar glossary is
one Markdown block instead of 13 elements; the dashboard computes its KPI figures and risk check once
for the header sentence and the cards.

Earlier work (still in place): the three rebalancing strategies are cached on (holdings, limits, cash);
portfolio state and saved daily closes are cached until the database changes
(`PortfolioDB.data_version()` + connection identity as the cache key); price-freshness lookups run once
per rerun; saved news results are read in one query; the "what is sent to Claude" payload is built only
while its expander is open; the automatic price download on app start runs only when prices could have
changed. No page calls Claude on navigation, theme change or refresh - only on a button press.

## Accessibility

Checked in headless Chrome (DevTools protocol) on every page at 1440×900, 768×1024 and 390×844, dark
and light, plus first-run / no-price / no-key states and the Nepali interface (154 captures of the new code, 140 of the old): images
without `alt`, charts without a name, unnamed buttons/links, unlabelled fields, heading order, WCAG
contrast of every visible text node against its computed background, horizontal overflow, tap targets
under 24 px on phones.

- **Result after this pass:** 0 images without `alt`, 0 charts without a name, 0 unnamed buttons/links, 0 heading-order skips, **0 low-contrast text nodes (was 6)**, no horizontal page overflow at 1440, 768 or 390 px (English and Nepali), no exceptions.
- **Fixed on Nov 28 (measured):** light-mode secondary text `#64748B` was 4.43:1 on the page background →
  `#5F6E84` (≥ 4.73:1 on every light surface); risk-meter labels used the faint token (2.39:1 light,
  3.96:1 dark) → muted token; News source chips were white on sky blue in dark mode (2.14:1) → pills;
  four `####` section titles on Financial statements (h1 → h4 skip) → h2. `tests/test_frontend.py`
  now fails if any text token drops below 4.5:1 on any surface in either mode.
- **Remaining (Streamlit internals, not fixable with public hooks):** the hidden native `<input>` inside each date picker has no label (36 hits in 78 captures; the visible picker is labelled); some Streamlit controls are under 24 px on phones - tooltip ? icons (14×14), the password field's eye button (28×14), multiselect clear buttons, the tab scroll arrow (88 hits, was 96); inline text links such as *Open* in the news card are 36×17, which WCAG 2.5.8 exempts for links inside text.
- Every chart has `alt` text; tables and data editors have `alt` names. Gains and losses carry a +/− sign
  and, in tables, ▲/▼ - never colour alone; the dashboard sentence says "up" / "down" in words.
- Dark-mode primary buttons use dark text on the accent (8.8:1). Keyboard focus has a visible 2 px
  accent ring, and animations are switched off for viewers who ask for reduced motion.
- A full axe-core audit was not run (the download is blocked in this environment); the checks above are
  a custom subset.

## Design system

- **Theme** (`.streamlit/config.toml`): dark appearance (background #0B1120, sidebar #0F172A, surfaces
  #111C2E / #172337, borders #263449, accent #38BDF8, gain #34D399, loss #F87171, warning #FBBF24) and
  a light one (background #F5F7FA, white surfaces, accent #0369A1, gain #047857, loss #B91C1C, secondary
  text #5F6E84). Inter for text with tabular figures for numbers; 26 px page titles, 16 px card titles,
  24 px KPI values. Switch with the ⋮ menu → System / Light / Dark. The Deploy toolbar is hidden.
- **`nepse/design.py`** (pure Python, tested): colour tokens per mode, `ICONS` (one Material icon per
  idea: refresh, download, AI, computed, key, lock, error, …), size tokens (`DATE_COL_PX`,
  `TEXT_NUMBER_COL_PX`, `KPI_MIN_PX`, chart heights), `trend_arrow` / `with_arrow`, `contrast_ratio`,
  one chart style for every Plotly chart, the compact risk meter, time-range buttons, the AI-answer
  splitter and `split_advisor_reply`.
- **`nepse/insights.py`** (pure Python, tested) for UI wording that depends on data:
  `onboarding_steps` (done / current / next), `dashboard_status` (the header sentence),
  `ai_error_kind` + `AI_ERROR_HINTS` (Claude errors in plain words).
- **Components in `app.py`:** `card()`, `kpi()`, `kpi_row()` (responsive KPI grid), `card_head()`
  (every card title, h2), `page_header()` (the app bar; on the Dashboard it shows the status sentence),
  `seg()`, `risk_score_block()`, `empty_state()` (icon, title, why, **one** primary next step),
  `get_started()`, `prices_missing()`, `ai_off_notice()`, `ai_send_note()` ("nothing is sent to Claude
  until you press …"), `content_legend()`, `ai_error()`, `disclaimer()`, `styled_table()` + `table()`
  (Nepali digit grouping, "—" for missing values, ▲/▼, right-aligned numbers).
- **Button hierarchy:** one primary button per section - the current onboarding step, the empty state's
  next step, the AI action, the download; everything else secondary or tertiary.
- **Never a guessed number:** a holding without a downloaded price shows "—"; with no price at all the
  dashboard says so and offers *Refresh prices* instead of showing Rs. 0.
- **Three kinds of content look different:** Python figures carry *Computed from your data*; AI text sits
  in a violet-ruled panel with *AI interpretation*; in the advisor, figures Claude quotes are labelled
  *From your data* (quoted, not verified) and its reading *AI interpretation*; PDF figures are marked
  ✅ / ⚠️ by the page check.
- **Responsive:** KPI strips are one CSS grid (5 across at 1440, 3 + 2 at 768, 2 per row on phones);
  the static page description is hidden below 640 px. Checked at 1440×900, 768×1024 and 390×844: no
  horizontal page overflow.
- **Custom CSS** is one small block on public `.st-key-*` hooks (card surfaces, app-bar rule, AI-panel
  rule, current onboarding step, KPI grids, phone description), plus side padding, focus ring, reduced
  motion and dark-mode button text. Colours and sizes come from `design.py` / `config.toml`.

## Features

| Page | What it does |
|---|---|
| **Dashboard** | Header: one computed sentence ("You're up Rs. 8,379 overall (+3.82%). 5 risk flag(s) to look at."). First run: a three-step get-started card. Without any downloaded price, values show "—" with a *Refresh prices* banner - never Rs. 0. Row 1: five KPI cards - portfolio value (vs cost), invested, total P/L, total return (total P/L ÷ everything paid for shares bought), today's change; sparklines only from saved daily closes. Row 2: performance chart (value vs cost over time with 1M–All ranges, or P/L by holding when no daily history is saved) beside a compact risk card (score, meter, largest stock, top sector, effective holdings, top rule-based flags). Row 3: allocation donut, sector bars, leaders and laggards. Row 4: key insights (plus a preview of your last AI insight - no new API call), saved news with saved sentiment, recent transactions. At 1440×900 the header, KPIs, chart and risk card fit without scrolling. |
| **Transactions** | Add BUY / SELL / BONUS trades with fees, record cash dividends, delete, import/export CSV, load sample data, set sectors. Blocks sales of shares you don't hold. The trade preview and any selected row show an itemised breakdown with every formula: purchase amount, commission / SEBON / DP fees, cost per share; for a sale, FIFO cost, proceeds, the CGT of each purchase lot (days held, term, rate period), net proceeds and net P/L. The table shows Est. CGT and Net realized P/L per sale. |
| **Holdings & P/L** | MeroShare-style holdings table: units, average cost, total cost, previous close and value at it, LTP, value, today's change (Rs. and %), unrealized P/L, dividends, total return incl. dividends, weight, estimated selling charges and CGT if sold today at LTP (remaining FIFO lots, own holding periods, netted per stock), estimated net if sold, sector; a highlighted **Grand Total** row fixed under the table (percentages from the totals, never summed). Stocks without a price show "—" and are left out of price-based totals; realized P/L per sale with Est. CGT, Net P/L and Net %; dividends per stock |
| **Price History** | Zoomable daily candlestick chart with 1M/3M/6M/1Y/All range buttons with 20/50-day averages, volume, your own buy/sell points, return, volatility and max drawdown; whole-portfolio volatility and drawdown |
| **AI Insights** | Sends the computed numbers plus your goal, horizon and risk tolerance to Claude for a personal explanation (English or Nepali). Shows exactly what was sent. |
| **AI advisor** | Chat with Claude about your own portfolio: performance summary, best/worst holdings, strengths and weaknesses, concentration. Python computes every figure (shown as verified metrics and in the JSON sent to Claude); each answer separates **From your data** from **Interpretation**. Suggested questions, chat history (this session only) and *Clear chat*. Needs an API key. |
| **Financial statements** | Upload a company's annual or quarterly report (PDF, max 32 MB; choose up to 100 pages). Claude extracts revenue, net profit, EPS, assets, liabilities, equity and cash flows with page numbers; Python checks each number against the text of its page (✅/⚠️), converts the report's unit (thousands, lakhs, millions, crores) to Rs., and calculates margins, ROE, ROA, debt-to-equity and growth vs. the previous period, with charts. Optional executive summary and a chat about the report with cited pages. Results are saved by the file's fingerprint, so the same PDF is not sent again. Missing figures stay blank. |
| **Scenario simulator** | Type a what-if ("banks fall 15%, NABIL drops 25%"). Claude turns it into price changes you can check and edit; Python recalculates value, P/L, weights and risk flags, with charts. Claude can then explain the result. Works without an API key if you type the changes yourself. |
| **Risk & rebalancing** | Pick your risk tolerance and horizon (remembered). Python gives a transparent risk score (rule flags + points for breaking your profile limits, every point listed), concentration and sector exposure, and three rule-based **hypothetical** strategies using only stocks you already hold: *cap to profile limits*, *equal weight*, *sector-balanced* — or your own targets (checked: 0–100%, total 100%). It works out whole-unit buy/sell quantities, broker commission + SEBON + DP fees, and checks that buys are covered by sale proceeds plus any extra cash you enter (buys are scaled down if not). Charts compare now / target / after. Claude explains the risks, compares the strategies and their trade-offs for your profile; it never sets weights or quantities. Download the report as Markdown. **No trade is ever placed.** |
| **Portfolio alerts** | Fixed, configurable rules checked in Python against saved data: stock fall (default 5%), stock rise (10%), daily portfolio fall (3%), single stock above 35%, sector above 50% (stocks without a sector are not grouped), rule-based risk score 60/100 or more, your own upper/lower target prices, negative-tone news about a holding (saved News sentiment results only - no new Claude call), and missing or stale prices. Each rule can be switched off and its threshold changed. Alerts are critical / warning / information, unread / read / acknowledged, stored in SQLite and never duplicated (one row per event; an ongoing condition stays one alert until it clears). Filter history by stock, severity, status and date. **Check alerts now** button, last successful check, and automation status that separates the *configured* schedule (saved in the app) from the *active* one (really present in Windows Task Scheduler). Alerts never place a trade or say buy/sell. |
| **Weekly review** | A self-contained HTML weekly report (opens offline, prints / saves as PDF): executive summary, KPI cards, portfolio vs NEPSE index (base 100), weekly return vs previous week, value trend, per-stock weekly returns, stock and sector donuts, concentration and diversification, holdings table with totals, risk score and flags (change vs the previous report), alerts of the period, news about holdings with saved tone, an optional Claude explanation, and data sources and limitations. **Generate report now**, preview, download, history, run log and automation status (configured vs active schedule). |
| **Trading agent** | **No real orders - nothing is sent to a broker (TMS) and no real money moves; "Triggered" only means the condition was seen in market data.** **TMS orders (Phase 4, real money, entered by you):** no officially authorized retail TMS API exists (checked 30 Nov 2026) and SEBON has directed NEPSE to block AI/automated orders, so the app never logs in to, fills in or submits anything on TMS. **Open TMS** opens your broker's approved HTTPS address (`*.nepsetms.com.np`) in your default browser; **Check website** tests reachability only - your login status is what you report. For a met condition of the current session you can **prepare an order preview** (symbol, buy/sell, quantity, limit = your target, latest price with source and market date, transaction value, estimated commission/SEBON/DP with the unverified-rates note, instruction id and version, validation results). Before you confirm the review, every check runs again (fresh price, condition, quantity, recorded holdings, conflicts, emergency stop); then **Copy order details** and enter the order yourself. "Marked by you as entered" is your statement only - never treated as submission or execution, and no portfolio transaction is created. One preview per trigger; previews expire when a newer session opens; emergency stop; append-only audit trail. **Paper trading (Phase 3, virtual money):** a separate virtual account (Rs. 1,00,000 by default, reset with typed confirmation) executes triggers automatically only when paper trading is switched on (off by default) and you authorized that instruction's confirmed version. Fills are simulated at the fresh LTP (not broker fills), with the app's broker commission, SEBON fee, DP charge and estimated CGT; FIFO cost basis (the average holding cost shown is FIFO cost / units); cash settles immediately (no T+2). Risk limits: maximum order value, daily trading limit, maximum allocation per stock, maximum daily realized loss (blocks buys, not sells); emergency stop blocks everything. Shows cash, holdings value, total value, return, realized and unrealized P/L separately, virtual holdings, orders with the reason for every refusal, fees and tax, risk settings and an execution log. Your real holdings, cash and transactions are never changed. **Monitoring (Phase 2):** every active instruction shows the latest saved price (source, market date the source reports, download time), the target, the distance to it, a progress bar from the first fresh price after confirmation, its state (scheduled / monitoring / waiting for fresh prices / condition met) and when it was last checked; **Check conditions now**; **Triggers and logs** (every met condition and every check); a simulator that runs the real check with prices and a Nepal date/time you choose on a temporary copy (nothing saved); Windows notifications from the background script. A condition counts only on a fresh price (the source's market date is the latest NEPSE session, downloaded after you confirmed, at most 20 min old during trading hours), at most once per confirmed version; a buy and a sell met together are flagged as a conflict. **Instructions (Phase 1):** Type a conditional instruction in English or Nepali ("Buy 100 NABIL shares if the price reaches Rs. 400 between November 10 and December 30, 2026", "Sell all my NABIL shares if the price reaches Rs. 600 anytime in 2027"). Claude only reads it into fields; Python checks every field and saves a **draft** with a unique id (`TI-XXXXXXXX`). Wording like "reaches" never decides the direction - you choose *at or below* / *at or above*. Review form with errors (block activation) and warnings to tick (sell more than you hold, condition already true at the last saved price, target far from it, duplicates and conflicting instructions, past start, long window, numbers Claude returned that are not in your text, Bikram Sambat dates). A one-sentence summary is shown before **Activate**. Then pause / resume, edit (back to draft, confirm again), cancel (final), copy as new, automatic expiry, and a full audit trail (CSV). "Sell all" stays dynamic: the units are decided from your holdings at the moment of any future execution. Works without an API key via *Start a blank instruction*. |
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
- **Capital gains tax (estimate):** each sale's FIFO lots are split by holding period: held **more than
  365 days** = long term, 365 days or less = short term (a sale exactly 365 days after the purchase is
  short term). The gains and losses of all lots in the **same sale** are added up first: a sale with an
  overall loss or break-even pays **Rs. 0**; a loss in one holding period is set against the other
  period's profit and only the rest is taxed. Losses are **not** carried to other sales (netting across
  sales has only been proposed). The rate depends on the **sale date** (dated periods in `nepse/tax.py`,
  resident individuals - **verify them**):

  | Sale date | Held 365 days or less | Held more than 365 days |
  |---|---|---|
  | until 16 Jul 2026 | 7.5% | 5% |
  | 17 Jul – 21 Sep 2026 (2083/84 budget) | 10% | 7.5% |
  | from 22 Sep 2026 (Nepal Gazette) | 5% | 3.75% |

  The 2083/84 budget rates apply from 17 Jul 2026 (start of fiscal year 2083/84, date confirmed).
  *Settings → Capital gains tax* shows this table and lets you enter your own rates, which then
  replace the built-in ones for **every** sale (leave empty to use the dated rates). Each sale's
  breakdown on *Transactions* (select its row) names the rate period used. Your broker deducts the real
  CGT using MeroShare's WACC cost, so it can differ. Don't include CGT in the fees of a SELL.
- **Which figures subtract the tax:** realized P/L, unrealized P/L, total P/L and their % returns are
  **after fees and before CGT**. The tax is subtracted once, and only in figures labelled *net* or
  *after est. CGT*: per sale *Net realized P/L*, *Net %* and net selling proceeds; *realized P/L after
  est. CGT*; *total P/L after est. CGT* (Dashboard card note, portfolio report, data sent to Claude).
- **MeroShare import:** *Transactions → Import / export*. Upload the CSV from MeroShare's
  *My Transaction History*; buys (ON-CR), sells (ON-DR), bonus, IPO, FPO, rights and auction credits are
  recognised, other rows are listed as skipped. MeroShare has no prices, so you type the price for each
  BUY/SELL before saving (nothing is guessed). Rows you already recorded are unticked.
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
1. On an empty portfolio the Dashboard shows a three-step **Get started** card: click **Refresh prices**
   (step 1), then **Load sample trades** (made-up trades) or **Import from MeroShare** (opens the
   *Import / export* tab), or type a trade. The card disappears once you have trades.
2. Open **Dashboard**, **Price history** (click *Download history*) and **AI insights**.

The app has a dark (default look) and a light theme: switch in the ⋮ menu → *System / Light / Dark*.

On macOS or Linux, use `source .venv/bin/activate` and `export ANTHROPIC_API_KEY=...` instead.

## Automatic alerts (Windows Task Scheduler)

`scripts/run_alerts.py` runs the same check without Streamlit. It never calls Claude or places a trade.

```powershell
python scripts/run_alerts.py --no-refresh                 # check now on saved prices
python scripts/run_alerts.py                              # downloads prices first if they could have changed
python scripts/run_alerts.py --db data/demo.db --no-refresh
python scripts/run_alerts.py --print-schedule             # prints the schtasks command for THIS computer
```

**Live mode (default):** checks every **5 minutes during NEPSE hours, Sun–Thu 11:00–15:45 Nepal time**
(the extra 45 minutes catch the final closing prices). Each check downloads prices, so an alert appears
within minutes of a move, and every new alert pops up as a **Windows notification** (switch off on the
page). The open app also re-reads the unread count every minute and shows a toast for new alerts.
The interval (5 / 10 / 15 / 30 min) is set on Portfolio alerts → *Set up automatic checks*.

The task fires every 5 minutes all day through `pythonw.exe` (no console window); the script itself
keeps to Nepal trading hours and your interval, so your computer's time zone and daylight saving do
not matter. Outside those hours it exits at once without opening the database. A download identical to
the last saved snapshot is not stored again. `--print-schedule` (and the popover) prints:

```powershell
schtasks /Create /TN "NEPSE Portfolio Alerts" /SC DAILY /ST 00:00 /RI 5 /DU 24:00 /TR "\"C:\...\pythonw.exe\" \"C:\...\scripts\run_alerts.py\" --live" /F
schtasks /Query /TN "NEPSE Portfolio Alerts"              # check it exists
schtasks /Run /TN "NEPSE Portfolio Alerts"                # try it now
schtasks /Delete /TN "NEPSE Portfolio Alerts" /F          # remove it
```

If schtasks' 261-character `/TR` limit is exceeded (a database in a long folder path), the command is
printed as PowerShell `Register-ScheduledTask` instead. `--scheduled` is still available for a single
check per session after the close. Every run - success, failure or skip - is logged in `alert_runs` and shown on the page. A
database lock stops two checks (button + task) from overlapping; a lock left by a crashed run expires
after 15 minutes. If the price download fails, the check continues on the saved prices and says so.

## Conditional-order monitoring (background script)

```powershell
python scripts/run_conditional_orders.py                 # one check now (downloads prices if they could have changed)
python scripts/run_conditional_orders.py --no-refresh    # saved prices only
python scripts/run_conditional_orders.py --demo          # isolated demo: data/conditional_demo.db, simulated prices and dates
python scripts/run_conditional_orders.py --paper-demo    # isolated paper-trading demo: data/paper_demo.db (virtual money)
python scripts/run_conditional_orders.py --tms-demo      # isolated TMS-preparation demo: data/tms_demo.db (never actionable)
python scripts/run_conditional_orders.py --print-schedule  # PRINTS the Task Scheduler command (never creates it)
python scripts/run_conditional_orders.py --test-notification
```

`--live` is meant for a task that fires every 5 minutes: it works only Sun-Thu 11:00-15:45 Nepal time (the
script decides, not the computer's clock), downloads prices, checks, and shows a Windows notification for
each new trigger (switch: Trading agent → Monitoring). The task name is **NEPSE Conditional Orders**,
separate from the alerts task; the app and the script never create or change scheduled tasks - review the
printed command and run it yourself. To see the demo in the app:
`$env:NEPSE_DB_PATH="data\conditional_demo.db"; streamlit run app.py`.

Each check also passes its new triggers to paper trading (`nepse/paper.py`): only authorized ones, only when
paper trading is on and the emergency stop is off, and only in the virtual account. The paper demo replays a
buy, a refusal by the maximum order value, an unauthorized trigger, a buy/sell conflict, a partial sell, a stale
price, a sell-all and the emergency stop; open it with `$env:NEPSE_DB_PATH="data\paper_demo.db"; streamlit run app.py`
→ Trading agent → Paper trading.

## Background agent (Phase 5)

`scripts/run_conditional_orders.py --live --db <absolute path>` is the background agent. Windows Task Scheduler starts
it every 5 minutes; it runs without Streamlit, Claude Code or the Claude API, never opens or uses TMS and never places
a real order. Each run writes a heartbeat, then does nothing outside Sun-Thu 11:00-15:45 **Nepal time** (computed from
UTC: the computer's time zone and US daylight saving do not matter), while paused, or on a NEPSE closure date you
entered. Otherwise it downloads prices (3 attempts, 10 s and 30 s apart), checks every active instruction, executes
**authorized** paper trades only, and sends Windows notifications (condition met, paper fill / rejection with reason,
manual TMS preview available, instruction expired, 3 failed checks in a row and recovery). It refuses databases under
Downloads, demonstration databases and a missing file. Missed opportunities are never replayed after sleep or shutdown.

**Install (only after you review the commands):**

```powershell
# install (one task; never replaces an existing one - no -Force)
$a = New-ScheduledTaskAction -Execute '<python dir>\pythonw.exe' -Argument '"<project>\scripts\run_conditional_orders.py" --live --db "<project>\data\portfolio.db"' -WorkingDirectory '<project>'
$t = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 5)
$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'NEPSE Conditional Orders' -Action $a -Trigger $t -Settings $s -Description '...'
# status
Get-ScheduledTask -TaskName 'NEPSE Conditional Orders' | Format-List TaskName,State
Get-ScheduledTaskInfo -TaskName 'NEPSE Conditional Orders' | Format-List LastRunTime,LastTaskResult,NextRunTime,NumberOfMissedRuns
(Get-ScheduledTask -TaskName 'NEPSE Conditional Orders').Actions | Format-List Execute,Arguments,WorkingDirectory
# run now / disable / enable / remove
Start-ScheduledTask -TaskName 'NEPSE Conditional Orders'
Disable-ScheduledTask -TaskName 'NEPSE Conditional Orders'
Enable-ScheduledTask -TaskName 'NEPSE Conditional Orders'
Unregister-ScheduledTask -TaskName 'NEPSE Conditional Orders' -Confirm:$false
```
`python scripts/run_conditional_orders.py --print-schedule` prints these with the exact absolute paths of THIS
Desktop project, its `pythonw.exe` and `data\portfolio.db` (the Trading agent → Automation section shows the same).
The app and the script never run them.

**Manual testing:** `python scripts/run_conditional_orders.py --agent-demo` (isolated `data\agent_demo.db`, a simulated
trading day: outside hours, interval, internet failure with retries, failure notice, crash recovery, paper fill, TMS
opportunity, expiry, restart without duplicates, pause; notifications are printed, not shown). Open it with
`$env:NEPSE_DB_PATH="data\agent_demo.db"; streamlit run app.py` → Trading agent → **Automation**. After installing the
task, Automation shows separately: task installed / enabled / points to this project, recent heartbeat, and whether a
check is running right now.

**Troubleshooting:** "No recent heartbeat" → the task is not firing (check *status*, `LastTaskResult`, that the
computer was awake). "Points to this project and database: No" → the task runs another script or database (for example
the Downloads copy). Repeated "Price download failed" → internet or the price site; nothing triggers on old prices.
"Interrupted" checks → the process was killed (sleep, shutdown); the next run marks them and continues; nothing is redone.
A lock is only released when its owner process is gone.

**Moving to an always-on service later:** the agent is one stateless command plus the SQLite file; on a small always-on
machine or cloud VM it would run from cron / a systemd timer with the same `--live` command (Nepal time is already
computed from UTC). SQLite would then move to a server database if more than one machine writes, and notifications to
e-mail / push instead of Windows toasts.

## Weekly portfolio report (Task Scheduler)

```powershell
python scripts/run_weekly_review.py                    # download prices + daily history + NEPSE index, compute, one AI summary, save
python scripts/run_weekly_review.py --no-ai            # rule-based summary only (no API call)
python scripts/run_weekly_review.py --no-refresh       # saved data only (no network)
python scripts/run_weekly_review.py --force            # rebuild this week's report
python scripts/run_weekly_review.py --db data/demo.db --out-dir data/reports/demo   # demo data
python scripts/run_weekly_review.py --print-schedule   # the schtasks command for THIS computer
```

Reports are saved as `data/reports/weekly_portfolio_<week end>.html` (git-ignored, like the database). One report per week: running again for the same week is skipped unless `--force`. Every run (ok / partial / failed / skipped) is logged in `report_runs` and shown on the Weekly review page.

Default schedule: **Saturday 09:00 Nepal time**, changeable on the page. `--print-schedule` converts it to your computer's clock (on Eastern time: Friday 22:15). Run the printed command once in **Command Prompt** (or from PowerShell as `cmd /c "<command>"`, because PowerShell 5.1 mangles the embedded quotes):

```
schtasks /Create /TN "NEPSE Weekly Review" /SC WEEKLY /D FRI /ST 22:15 /TR "\"C:\...\pythonw.exe\" \"C:\...\scripts\run_weekly_review.py\" --scheduled" /F
schtasks /Query /TN "NEPSE Weekly Review"              # status (the page shows it too)
schtasks /Change /TN "NEPSE Weekly Review" /DISABLE    # pause
schtasks /Change /TN "NEPSE Weekly Review" /ENABLE     # resume
schtasks /Run /TN "NEPSE Weekly Review"                # run now
schtasks /Delete /TN "NEPSE Weekly Review" /F          # remove
```

`--scheduled` skips the run when a report was made in the last 6 days. The script works from the project folder, so an API key in `.streamlit/secrets.toml` is found even though Task Scheduler starts it in `C:\Windows\System32`.

## Tests

```powershell
python -m pytest -q
```

509 tests (6 end-to-end workflow tests: sentence -> Claude reading (faked) -> confirmation -> the real `--live` entry point -> trigger -> authorized paper buy and sell-all with hand-checked fees, FIFO cost and CGT -> manual TMS preview -> notification -> audit, plus internet failure with stale prices, restart, 3 simultaneous processes, both emergency stops, expiry and simulated/demo data refused; 45 for the background agent: Nepal-time window and US daylight-saving days, next expected check, preflight refusals (missing / Downloads / demo), closure dates never making old prices fresh, bounded retries, failure streak and recovery, database-lock retry, lock recovery only for dead or reused PIDs, interrupted runs, real concurrent OS processes, the agent as its own process without Streamlit or Claude, restart without duplicates, no replay after sleep, simulated prices refused, separate emergency stops, TMS never touched, notification cap / retry / interrupted send / off / private mode / single claim, secret scrubbing, task commands with absolute paths never run, task status parsing, evidence-only status, the demo, the backup, Nepali text, the Automation page; 48 for manual TMS order preparation, with mocked network and browser: approved HTTPS domains only, credentials in URLs refused, reachability states and redirects outside the domains, reachability never meaning logged in, self-reported login resetting daily, hand-checked charges, stale prices, old triggers, conditions no longer met, conflicts and open opposite previews, duplicate preparation including concurrent attempts, emergency stop, invalid and fractional quantities, recorded-holding limits, simulated triggers refused, checklist and re-check before review, sell-all quantity change, "entered" never being evidence, session-based expiry, append-only audit, no submission or automation code path, no secrets stored, separation from paper trading and real transactions, the never-actionable demo, the backup, Nepali text, the page; 39 for paper trading: hand-checked buy, partial sell and sell-all with fees, FIFO cost and CGT, insufficient cash and holdings, stale price and condition no longer met at execution, conflicts, every risk limit, daily loss blocking buys but not sells, historical triggers, authorization per version, emergency stop, duplicates, rollback, concurrency, job lock, persistence, append-only tables, reset, real-portfolio separation, the demo, the page in both languages and the header price badge agreeing with the monitor; 33 for condition monitoring: Nepal-time session dates, every freshness rule including the real 27 Nov / 30 Nov case, hand-checked distance and progress, inclusive boundaries, one trigger per confirmed version, conflicts, paused / edited / expired / future-year instructions, logging, lock, failures, refresh fallback, notifications, a simulation that changes nothing, the isolated demo, the script, the Phase 1 database upgrade, the page; 59 for the trading agent: the direction is never guessed, Claude's fields cross-checked against the text, malformed AI replies and API failures, hand-checked conflict / holding / saved-price checks, every status change and refusal, cancelled and expired can never come back, append-only audit trail, Nepal time, persistence across restarts, the page in both languages; 20 for the weekly report: hand-checked cash-flow adjusted returns, benchmark date alignment, missing data, HTML escaping and self-containment, AI number check, duplicates, locking, failures, Nepal-time scheduling; 7 for the holdings table and Grand Total, 36 for portfolio alerts: hand-checked thresholds, duplicate prevention, storage and
statuses, locking, failure handling, Nepal-time scheduling, the standalone script and the page in both
languages), and before that 216 (FIFO and fee/tax maths against hand-calculated examples, oversell protection, missing
prices, both price parsers, risk rules, AI-output validation, every page rendering, Nepali text, and -
since Nov 28 - the front-end helpers, AA contrast of every text token, and render tests for every
first-run, empty, error, no-price and no-API-key state). Front-end audit, plan and before/after
screenshots: **[docs/frontend-audit.md](docs/frontend-audit.md)**.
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
nepse/tax.py               Capital gains tax estimate: dated rate periods, per-sale netting (verify the rates)
nepse/breakdown.py         Itemised BUY / SELL breakdowns with the formula behind every figure
nepse/meroshare.py         MeroShare transaction-history import
nepse/insights.py          Plain-language dashboard summary, trade preview, filters, stock detail, watchlist view
nepse/history.py           Portfolio value over time from saved daily closes (never estimated)
nepse/weekly.py            Weekly report: returns vs NEPSE, SVG charts, HTML, one checked AI summary, run log
scripts/run_weekly_review.py  Standalone weekly report (Task Scheduler / by hand)
nepse/alerts.py            Portfolio alert rules, dedupe, one locked check run, Task Scheduler helpers
scripts/run_alerts.py      Standalone alert check (Task Scheduler / by hand)
nepse/trading_agent.py     Conditional trading instructions (Phase 1): Claude reading, Python validation, audited status changes
nepse/monitor.py           Condition monitoring (Phase 2): freshness rules, triggers, conflicts, run log, simulation, demo
nepse/paper.py             Paper trading (Phase 3): virtual account, authorization, risk limits, atomic simulated fills, demo
nepse/tms.py               Manual TMS order preparation (Phase 4): approved address, reachability, previews, re-checks, audit
nepse/agent.py             Background agent (Phase 5): preflight, heartbeat, retries, lock recovery, notifications, status, task commands
scripts/run_conditional_orders.py  Standalone condition check / live mode / isolated demo (never creates a task)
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
- Trading agent: no broker / TMS connection and no real order of any kind. Monitoring uses the
  app's downloaded prices (LTP), not a live feed: a condition is seen only when a download happens (every 5 min
  with the background script, or when you check). Public holidays are not known, so on a holiday prices count as
  stale and nothing triggers. A price met between two downloads and reversed is not seen. Instructions confirmed
  after the day's last download wait for a newer download. Bikram Sambat dates are not converted (pick dates on the calendar).
  The direction-word check is a fixed English / Nepali word list, so unusual wording makes the app ask
  rather than guess. Holdings checks use your recorded trades, not MeroShare. Expiry is applied when the
  page is opened (nothing runs in the background yet). Instructions are never deleted, only cancelled.
- Paper trading: fills are simulated at the downloaded LTP - no order book, slippage, partial fills, circuit
  limits or minimum lot. Cash settles immediately (real NEPSE trades settle T+2). Fees and CGT use the built-in
  rates (verify them). Cost is FIFO (MeroShare/brokers use WACC for CGT, so real tax can differ). Execution
  happens only when a check runs (button, script or the simulator) - nothing runs while the app and script are
  stopped. Holdings without a saved price are left out of value and return (return then shows "—").
- TMS orders (Phase 4): **no officially authorized retail trading API for NEPSE TMS was found** (web research,
  30 Nov 2026), and SEBON directed NEPSE in Aug 2026 to identify and block orders placed by AI / automated tools
  ([Arthasarokar](https://english.arthasarokar.com/2026/08/securities-board-of-nepal-sebon-directs-nepse-to-improve-system-stop-ai-transactions-2.html),
  [ABC News Nepal](https://abcnepal.tv/posts/326679), [Clickmandu, Oct 2026](https://english.clickmandu.com/2026/10/11984/)).
  Your broker's TMS terms were not checked - read them. The app therefore cannot see your login, buying power,
  collateral, broker holdings, order book or fills: sell limits use YOUR recorded trades, which can differ from
  the broker. Previews use the downloaded LTP (not a live quote) and the target as the limit price; charges use
  the unverified built-in rates and exclude CGT; the minimum lot (10) is a warning to verify. "Marked as entered"
  and a typed order number are not evidence; record the real trade from the contract note. Rules may change -
  re-check SEBON / NEPSE notices.
- Background agent (Phase 5): it runs only while the computer is on, awake, logged in and online. Task Scheduler
  cannot wake a sleeping laptop for it, and missed checks are not caught up (by design - old prices are never traded
  on). NEPSE holidays are not downloaded: enter closure dates yourself; on an unlisted holiday prices are simply stale and
  nothing triggers. "Sent" notifications only mean Windows accepted them (Focus Assist / Do Not Disturb can hide them).
  A heartbeat proves the task fired, not that prices were fresh. Since 1 Dec 2026 all three tasks run this Desktop copy
  and its database (see *Scheduled task migration* below); **NEPSE Weekly Review** starts at a fixed UTC instant (Saturday
  03:15 UTC = 09:00 Nepal time) repeating every 7 days, so US daylight saving no longer shifts it.

## Trading agent: automatic, manual and future (capability boundaries)

| Capability | Status | Who acts | Money |
|---|---|---|---|
| Read a sentence into fields (Phase 1) | Implemented | Claude reads; Python validates every field; **you confirm** | none |
| Watch confirmed instructions, detect conditions (Phase 2) | Implemented, automatic | Python only (fresh prices only) | none |
| **Automatic paper trading** (Phase 3) | Implemented, automatic | Python, only for instruction versions **you authorized**, only when paper trading is on and its emergency stop is off | **virtual** |
| **Manual TMS order preparation** (Phase 4) | Implemented, manual | Python prepares and re-checks a preview; **you** enter and submit the order in TMS yourself | real, entered by you |
| Background agent every 5 minutes (Phase 5) | Implemented, automatic | Windows Task Scheduler + Python; no Claude, never TMS | virtual only |
| **Authorized real-money trading via a broker API** | **Not implemented (future)** | would need an officially authorized broker API (none exists for retail NEPSE TMS, checked 30 Nov 2026) - the `gateway` seam in `nepse/tms.py` is where it would plug in | - |

## Scheduled task migration (applied 1 Dec 2026)

"NEPSE Portfolio Alerts" and "NEPSE Weekly Review" used to run the **Downloads** copy against its own database. Both
databases held the same 13 transactions, the same 2 alerts, the same alert settings and the same weekly report record
(checked read-only); the Downloads one only had extra price snapshots and alert-run log rows, so **no database was
copied or merged** - the Downloads copy is no longer used and stays untouched as an archive. A verified backup of the
Desktop database and XML exports of all three task definitions were made first. These are the commands that were run
(kept as the record and for a rebuild); the rollback restores the exported definition:

```powershell
# 0. Back up the three task definitions (changes nothing)
$P = 'C:\Users\user\Desktop\30 Nov to add feature of automatic buying and selling\nepse-portfolio-insights\nepse-portfolio-insights'
New-Item -ItemType Directory -Force "$P\data\task_backups" | Out-Null
'NEPSE Portfolio Alerts','NEPSE Weekly Review','NEPSE Conditional Orders' | ForEach-Object { Export-ScheduledTask -TaskName $_ | Out-File -Encoding utf8 "$P\data\task_backups\$_.xml" }

# 1. Alerts -> Desktop project (same 5-minute behaviour; one-time start + no end = no local-midnight / DST reset;
#    starts 2.5 minutes off the Conditional Orders cycle so the two rarely write to the database at the same moment)
$a = New-ScheduledTaskAction -Execute 'C:\Users\user\AppData\Local\Programs\Python\Python312\pythonw.exe' -Argument "`"$P\scripts\run_alerts.py`" --live --db `"$P\data\portfolio.db`"" -WorkingDirectory $P
$t = New-ScheduledTaskTrigger -Once -At ((Get-Date).Date.AddSeconds(150)) -RepetitionInterval (New-TimeSpan -Minutes 5)
$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Set-ScheduledTask -TaskName 'NEPSE Portfolio Alerts' -Action $a -Trigger $t -Settings $s

# 2. Weekly Review -> Desktop project, Saturday 09:00 Nepal time = Saturday 03:15 UTC, DST-proof:
#    a one-time start at an absolute UTC instant repeating every 7 days of elapsed time (stored as ...T03:15:00Z, P7D)
$a = New-ScheduledTaskAction -Execute 'C:\Users\user\AppData\Local\Programs\Python\Python312\pythonw.exe' -Argument "`"$P\scripts\run_weekly_review.py`" --scheduled --db `"$P\data\portfolio.db`"" -WorkingDirectory $P
$t = New-ScheduledTaskTrigger -Once -At ([datetime]::SpecifyKind([datetime]'2026-12-05T03:15:00','Utc').ToLocalTime()) -RepetitionInterval (New-TimeSpan -Days 7)
$s = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 1) -StartWhenAvailable -AllowStartIfOnBatteries
Set-ScheduledTask -TaskName 'NEPSE Weekly Review' -Action $a -Trigger $t -Settings $s

# 3. Verify (expect the Desktop path, --db, LastTaskResult 0; Weekly NextRunTime = Fri 22:15 EST / Fri 23:15 EDT local)
'NEPSE Portfolio Alerts','NEPSE Weekly Review','NEPSE Conditional Orders' | ForEach-Object { Get-ScheduledTask -TaskName $_ | Select-Object TaskName,State,@{n='Args';e={$_.Actions[0].Arguments}}; Get-ScheduledTaskInfo -TaskName $_ | Select-Object LastTaskResult,NextRunTime }

# Rollback (restores the exact previous definition)
# Register-ScheduledTask -TaskName 'NEPSE Weekly Review' -Xml (Get-Content "$P\data\task_backups\NEPSE Weekly Review.xml" -Raw) -Force
```
The weekly script's own guard (no second report within 6 days) still prevents duplicates if Windows starts it late
after sleep (`-StartWhenAvailable`). As registered, the Weekly Review trigger is stored as `2026-12-04T22:15:00-05:00`
(= `2026-12-05T03:15:00Z`, an absolute instant because it carries its UTC offset) with interval `P7D`; both moved tasks
were started once on 1 Dec 2026 and finished with result 0 against the Desktop database (Alerts: "0 new"; Weekly
Review: skipped, this week's report already existed).
