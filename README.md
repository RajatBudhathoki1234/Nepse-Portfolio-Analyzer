# NEPSE Portfolio Insights

A Streamlit dashboard for Nepal Stock Exchange (NEPSE) investors. Record your buy, sell and
bonus transactions, value your portfolio at the **latest downloaded market prices**, see
realized and unrealized profit/loss, check allocation and risk, explore price history, and get
plain-language insights from Claude.

**Who it's for:** retail NEPSE investors with a handful of stocks who buy on tips and never see
the whole portfolio at once.

> Educational analysis, not investment advice.

## Features

| Page | What it does |
|---|---|
| **Dashboard** | Market value, invested cost, unrealized/realized P/L, dividends received, total P/L, today's change, allocation by stock and sector, P/L by holding, rule-based risk check |
| **Transactions** | Add BUY / SELL / BONUS trades with fees, record cash dividends, delete, import/export CSV, load sample data, set sectors. Blocks sales of shares you don't hold. |
| **Holdings & P/L** | Per-holding units, average cost, LTP, value, unrealized P/L, dividends, weight; realized P/L per sale; dividends per stock |
| **Price History** | Daily candlestick chart with 20/50-day averages, volume, your own buy/sell points, return, volatility and max drawdown; whole-portfolio volatility and drawdown |
| **AI Insights** | Sends the computed numbers plus your goal, horizon and risk tolerance to Claude for a personal explanation (English or Nepali). Shows exactly what was sent. |

## Market data: free sources, never invented

| Data | Source | Notes |
|---|---|---|
| Latest prices | [ShareSansar – Today Share Price](https://www.sharesansar.com/today-share-price) | Primary |
| Latest prices (fallback) | [MeroLagani – Latest Market](https://merolagani.com/LatestMarket.aspx) | Used if ShareSansar fails |
| Daily history | MeroLagani chart data | Downloaded per symbol on request |

- Every price snapshot is saved with its **source**, the **market date the source reports**, and
  the **time it was downloaded**. All three appear in the sidebar and at the top of each page.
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

## Run it locally (Windows)

You need Python 3.11 or newer (Streamlit 1.67+ requires it). Anaconda works.

```powershell
cd $HOME\Documents\nepse-portfolio-insights
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Optional: set a Claude API key from <https://console.anthropic.com> for AI Insights. The rest of the app works without one.

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."
```

You can also paste the key into the sidebar when the app is running.

Start the app:

```powershell
streamlit run app.py
```

Your browser opens at <http://localhost:8501>. Then:
1. Click **Refresh prices** in the sidebar.
2. Go to **Transactions** → *Import / export* tab → **Load sample transactions** (made-up trades), or add your own.
3. Open **Dashboard**, **Price history** (click *Download history*) and **AI insights**.

The app has a light and a dark theme: switch in the ⋮ menu → *Settings*.

On macOS or Linux, use `source .venv/bin/activate` and `export ANTHROPIC_API_KEY=...` instead.

## Tests

```powershell
python -m pytest -q
```

The tests cover the FIFO math against a hand-calculated example (realized P/L Rs. 10,252 on
the NABIL case in `tests/test_core.py`), oversell protection, missing-price handling, parsing
of both price pages (saved HTML fixtures), the history format, the database and the risk rules.

## Project structure

```
app.py                     Streamlit UI
nepse/db.py                SQLite storage (data/portfolio.db, not committed)
nepse/market.py            ShareSansar / MeroLagani download + parsing
nepse/portfolio.py         FIFO cost basis, realized & unrealized P/L
nepse/risk.py              Rule-based risk flags and statistics
nepse/ai.py                Claude prompt and API call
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
- Dividends (cash) and capital gains tax are not modelled yet.
- Volatility and drawdown apply **today's** weights to past prices, which is an approximation.
