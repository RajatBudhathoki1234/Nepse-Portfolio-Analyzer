# Demo guide (about 8 minutes)

## Before the demo (once, 2 minutes)

```powershell
pip install -r requirements.txt
python scripts/make_demo_db.py            # isolated data/demo.db - your own portfolio is not used
$env:NEPSE_DB_PATH = "data/demo.db"
streamlit run app.py
```

- The demo holds the 12 made-up SAMPLE trades and the market data you downloaded earlier.
  Auto-download is off in the demo, so it opens instantly even without internet.
- Optional: an API key (Settings → Claude API, or `ANTHROPIC_API_KEY`) for the AI steps. Without
  one, skip steps 6-7; everything else works.
- Pick dark theme: ⋮ menu → Dark. Browser at 1440×900 or larger.

## Sequence

| # | Page | Show | Say |
|---|---|---|---|
| 1 | Dashboard | app bar: source, market date, download time | "Prices only from ShareSansar/MeroLagani downloads; a missing price is '—' and left out, never guessed." |
| 2 | Dashboard | 5 KPIs, P/L by holding, risk card | "Invested Rs. 2,11,425 = all buys 2,19,260 minus the 7,835 FIFO cost of the 30 UPPER sold - checked by hand in VERIFICATION.md." |
| 3 | Holdings & P/L | click the NABIL row | lots, bonus shares at Rs. 0, avg cost 483.375, realized UPPER sale +1,110 with CGT estimate 83.25 |
| 4 | Transactions | type a SELL of 500 NABIL | the preview blocks it (only 160 held) - error prevention |
| 5 | Risk & rebalancing | change tolerance to Low; strategy *Equal weight* | score and limits are fixed rules; trades are hypothetical whole units with fees; download the report |
| 6 | Scenario simulator | quick scenario "Whole market -10%" (no key needed), then *Explain with Claude* | Python recalculates; Claude only explains; disclaimer at the end |
| 7 | AI insights | *Generate insights*, open "Exactly what is sent to Claude" | Claude sees computed numbers only; never buy/sell advice |
| 8 | News sentiment | sentiment counts, news about your holdings | saved results - no new API call; sentiment is tone, not a forecast |
| 9 | Settings → नेपाली | dashboard in Nepali with रु. १२,३४,५६७ grouping | |

## If something goes wrong

| Problem | What to do |
|---|---|
| No internet | keep going - the demo uses saved prices; Refresh shows "Refresh failed - showing last saved prices" (a good point about graceful failure) |
| AI error / no key | the page shows the error and continues; use the quick scenario presets instead |
| Want a clean start | rerun `python scripts/make_demo_db.py` (rebuilds `data/demo.db` only) |
| Back to your own portfolio | close the app, `Remove-Item Env:NEPSE_DB_PATH`, `streamlit run app.py` |
