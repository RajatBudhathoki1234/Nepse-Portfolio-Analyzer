# Verification

Final audit, 27 Nov 2026. Every result below was produced by a command run on that date on
Windows 11, Python 3.12, Streamlit 1.67.0, pandas 2.3.3, plotly 7.2.0, anthropic 2.14.0. Nothing
here is estimated; where something was not checked it says so.

## 1. Automated tests

```powershell
python -m pytest -q
```

| Run | Result |
|---|---|
| Working copy | **129 passed** (≈11 s) |
| Fresh copy (only git-tracked files + the two new logo files, no `data/` folder, no API key) | **129 passed** |

| File | Tests | Covers |
|---|---|---|
| `tests/test_core.py` | 67 functions | FIFO, fees, CGT, dividends, oversell protection, missing prices, price-page parsers (saved HTML fixtures), MeroShare import, risk rules, scenario, rebalancing, statements, news validation, API-key lookup, Nepali translations (every UI string, same placeholders) |
| `tests/test_design.py` | 10 | design tokens, risk bands, gauge/meter, AI-section splitter, trading-session schedule, report contains only computed figures |
| `tests/test_integration.py` | 6 | every `db.*` / `nepse.*` call in `app.py` exists with a matching signature; old databases upgrade without data loss; stale-module reload; duplicate news never re-sent to Claude |
| `tests/test_ui_flows.py` | 4 (16 with parameters) | every page renders without an exception (AppTest), dashboard numbers + cache refresh after a write, scenario preset, settings persistence |

Tests never reach the real Claude API (`ANTHROPIC_API_KEY` is blanked; AI tests use fake clients).

## 2. Financial calculations checked by hand

### 2a. Sample portfolio (`sample_data/sample_transactions.csv`), recomputed by hand on 27 Nov

| Item | Hand calculation | App result |
|---|---|---|
| NABIL cost | 100 × 520 + 230 = 52,230; bonus 10 × 0; 50 × 500 + 110 = 25,110 → **77,340** for 160 units | 77,340, 160 units |
| NABIL average cost | 77,340 ÷ 160 = **483.375** | 483.375 |
| UPPER sale (FIFO) | buy 60 × 260 + 70 = 15,670; cost of 30 sold = 15,670 ÷ 2 = 7,835; proceeds 30 × 300 − 55 = 8,945 → **+1,110** | +1,110 |
| CGT estimate on that sale | held 218 days (≤ 365) → 7.5% × 1,110 = **83.25** | 83.25 |
| Dividends | 1,045 + 380 = **1,425** | 1,425 |
| Cost of current holdings | all buys 219,260 − 7,835 sold = **211,425** | 211,425 |
| Money put in (for total return) | 52,230 + 32,940 + 34,650 + 15,670 + 19,285 + 21,695 + 17,680 + 25,110 = **219,260** | 219,260 |
| Unrealized at a test price NABIL 550 | 160 × 550 − 77,340 = **+10,660**; the 6 symbols without a price excluded | +10,660; 6 listed as unpriced |
| Fees on a Rs. 52,000 trade | 0.33% = 171.60; SEBON 0.015% = 7.80; DP 25 | 171.60 / 7.80 / 25.00 |
| Demo dashboard (real ShareSansar prices of 26 Nov) | total P/L 5,844 + 1,110 + 1,425 = **8,379**; return 8,379 ÷ 219,260 = **3.82%**; NABIL 559 ÷ 483.375 − 1 = **+15.65%** | +Rs. 8,379 / +3.82% / +15.65% (screenshot) |

### 2b. Hand checks locked into the test suite

| Test | Hand-checked value |
|---|---|
| `test_core.py` NABIL FIFO case | realized 71,700 − 61,448 = **Rs. 10,252** |
| `test_core.py::test_kpi_figures_hand_checked` | money in 60,100; total return 8,900 ÷ 60,100 = **14.81%**; day change +900 ÷ 68,100 = **1.32%** |
| `test_ui_flows.py` dashboard | invested **60,000**; total P/L **+9,000**; return **+15.00%**; today **+Rs. 900** |
| `test_ui_flows.py` scenario preset | 69,000 × 0.9 = **62,100**; unrealized 62,100 − 60,000 = **+2,100** |
| scenario simulator | 80,000 → 74,000 (**−7.5%**) |
| advisor rankings | best AAA **+25%**, worst BBB **−16.67%** |
| statements (figures in '000) | margin 150 ÷ 1,000 = **15%** (prev 12.5%); revenue growth 25%; profit growth 50%; D/E 9.0 |
| rebalancing | sell 33 AAA = 19,800 (fees 99.25); buys scaled to 15 BBB + 148 CCC; cash left **278.37** |

Fee and CGT **rates** are the app's built-in table (`nepse/fees.py`, `nepse/tax.py`). They are not
verified against the current SEBON/IRD rules; the UI says so wherever fees or tax appear.

## 3. AI grounding, guardrails and errors

| Check | How | Result |
|---|---|---|
| Claude only sees computed figures | every AI page has an expander "Exactly what is sent to Claude"; payloads built from Python results | confirmed in code (`ai.build_payload`, `advisor.facts`, `scenario/rebalance/news ... payload`) |
| No buy/sell/hold or price targets | system prompts in `ai.py`, `advisor.py`, `scenario.py`, `rebalance.py`, `statements.py`, `news.py` | rule present in each prompt (prompting only - a model can still err) |
| Disclaimer always present | `ai.with_disclaimer` on insights, scenario, rebalance, statements summary/Q&A, news daily summary; advisor stream appends it if missing | confirmed by grep + `test_scenario_ai_errors_and_disclaimer`, `test_split_ai_sections_and_disclaimer_footer` |
| AI output validated, not trusted | news JSON: ids, sentiment, symbols, sectors checked in Python; statements: every figure searched on its cited page; scenario: shocks validated | `test_news_validate_results_rejects_bad_ai_output`, `test_scenario_validation_rejects_bad_rows` |
| Untrusted article text | escaped before display (`md_escape`), wrapped and labelled as data in prompts | code review |
| Invalid API key | real call with a fake key | `AIUnavailable: Claude API call failed: Error code: 401 ...` shown, no crash |
| Missing key | `test_missing_key_error_never_contains_a_key` | message never contains a key |
| No automatic API cost | Claude is called only from buttons / chat input; results cached (news per article, statements per PDF hash) | code review + `test_integration` duplicate-news test |

## 4. Failure handling (network blocked in-process, temp database)

| Situation | Result |
|---|---|
| All price sources unreachable | `MarketDataError: All price sources failed -> ShareSansar: ... MeroLagani: ...` |
| History download offline | `MarketDataError: history download failed for NABIL` |
| News download offline | returns an error result ("could not be checked ... use manual input"), nothing saved |
| Dashboard, AI insights, News, Price history with network down and stale prices; header Refresh clicked | **0 exceptions** on every page; red "Refresh failed - showing last saved prices" box; last saved prices still used |
| Fresh install, no `data/` folder, no key | database created automatically; 353 ShareSansar prices downloaded; welcome guide; sidebar "AI off - no API key"; no errors in the server log |

## 5. Secrets and private data

- `.streamlit/secrets.toml` (holds a real key on the developer laptop) is git-ignored, **not tracked**,
  and no `sk-ant-api…` string appears anywhere in git history (`git log --all -p`).
- No `.db` file and no `data/` folder are tracked. `sample_data/sample_transactions.csv` is made up.
- Fixed in this audit: the untracked folder `Files PDF and CSV/` (a real MeroShare transaction history
  and a company report) was not ignored, so `git add .` would have published it. It is now in `.gitignore`.
- Recommendation: the key in `secrets.toml` was displayed in a terminal during this audit's secret
  scan; rotate it in the Anthropic console before submission.

## 6. Requirements and fresh clone

`requirements.txt` lists every third-party import (`streamlit, pandas, numpy, plotly, requests, lxml,
anthropic, pypdf, pytest`); `winreg` is used only on Windows behind `os.name == "nt"`. A clean
`pip install -r requirements.txt` into a new virtual environment was **not** run (offline package
install was not attempted); the fresh-copy test used the already-installed packages.

**Before committing:** `assets/logo_dark.svg`, `assets/logo_light.svg`, `scripts/make_demo_db.py` and
the three new `.md` files are new and untracked - add them, or the app will fail to load its logo.

## 7. Visual checks (headless Chrome screenshots)

Dashboard at 1920×1080, 1440×900, 1280×800, 768×1024 and 390×844; every page at 1440×900 in dark,
several in light; no horizontal page overflow at any size. Header buttons hit-tested (clickable).

## 8. Known limitations

- Prices are scraped from ShareSansar / MeroLagani; a site change can break refresh (the error is shown).
- Market open/closed uses the regular schedule; public holidays are unknown.
- First run with an empty database: the main area is blank while the first price download runs.
- Fee and CGT rates are not verified against current regulations.
- AI guardrails are prompt rules plus Python validation; a model can still word things badly.
- Volatility/drawdown apply today's weights to past prices.
- No full axe-core accessibility audit; no load testing; single-user local app (no login).

## 9. How to repeat this verification

```powershell
python -m pytest -q                                   # 129 tests
python scripts/make_demo_db.py                        # isolated demo database
$env:NEPSE_DB_PATH = "data/demo.db"; streamlit run app.py
```
Then compare the dashboard with section 2a.

## 10. Development record (from BUILD_LOG.md - what went wrong and what changed)

| Problem found | Fix |
|---|---|
| News "Download" crashed: `'PortfolioDB' object has no attribute 'has_article'` - the running server kept the old class in memory | `app.py` reloads all `nepse` modules when any file changed; DB cache key includes the class identity |
| Pages without a charset parsed as Latin-1 (garbled Nepali) | decode by header charset, else UTF-8 (caught by the new integration test) |
| Chart crash when a sentiment had no articles | guarded; smoke test |
| Own hand check of the rebalancing risk score was wrong (missed BBB 30% > 25% cap) | the code was right; test corrected to 60 + 40 = 100 |
| Cached DB connection ignored the DB path; model setting re-read every rerun; nav folded after 10 pages | fixed, with tests |
| 115 SQL statements per rerun across pages | caching on a DB-version key → 54; redesign: 61 → 54 on the larger demo set, risk page 293 → 176 ms |
| Redesign screenshots: truncated KPI values, P/L labels over the axis on phones, clipped controls at 390 px, white text on sky buttons (2.1:1) | fixed and re-checked (dark text 8.8:1) |
| A scripted edit broke two Nepali translations | the translation test failed; fixed by hand |
| Moving the title under Streamlit's top bar hid it; the click-through fix first blocked the header buttons | top bar transparent, buttons re-enabled; hit-tested |
| `axe-core` download blocked by the sandbox | only a custom subset of accessibility checks was run (stated above) |
