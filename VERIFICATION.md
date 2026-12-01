# Verification

Final audit, 27 Nov 2026. Every result below was produced by a command run on that date on
Windows 11, Python 3.12, Streamlit 1.67.0, pandas 2.3.3, plotly 7.2.0, anthropic 2.14.0. Nothing
here is estimated; where something was not checked it says so.

## 0a. Capital gains tax rules, 28 Nov 2026 (branch `review/manual-changes`)

Same machine and versions. Details and the commit list: `docs/manual-changes-review.md`.

| Rule | Hand check (locked in `tests/test_core.py`) |
|---|---|
| Long term = held **more than 365 days** | 2025-01-01 → 2026-01-01 = 365 days: short, 7.5% × 1,000 = **75**; 2026-01-02 = 366 days: long, 5% = **50** |
| Rate period by sale date (resident individuals; **verify**) | profit 1,000: 16 Jul 2026 **75 / 50**; 17 Jul and 21 Sep 2026 **100 / 75**; 22 Sep 2026 **50 / 37.50** (short / long) |
| A loss-making sale pays 0 | 120 NABIL @ 400 on 2026-11-27: lots −12,400.83, +3,982.92 (bonus), −1,039.08 → sale −9,457 → CGT **0** (the per-lot rule had charged 199.15) |
| Profitable 3-lot sale | 120 NABIL @ 600, proceeds 71,726.60, profit 14,474.60; at 5% / 3.75%: 13,519.38 × 3.75% + 955.22 × 5% = **554.74**, net **13,919.86** (at 7.5% / 5%: 747.61) |
| A loss in one holding period offsets the other | long +20,000, short −5,000 → 15,000 × 5% = **750** |
| Losing lots offset winners in the same period; tax shared by profit | +3,000 +1,000 −2,000 → 2,000 × 7.5% = **150**, shared 112.50 / 37.50 / 0 |
| No netting across sales | sale 1 −999.90 → 0; sale 2 +1,000 → **75** |
| Settings override | short 10% on 1,000 → **100**; the old keys `cgt_short_pct` / `cgt_long_pct` (old 7.5 / 5 default pair) are ignored |
| Tax subtracted once | report: total 18,130 before, **17,361.10** after est. CGT 768.90 |

| Check | Result |
|---|---|
| Automated tests | **216 passed** (working copy and a fresh `git archive` copy without `data/` or a key) |
| SQL statements per rerun, 13 pages (AppTest, 3 rounds interleaved with `a7a1c06`) | **54** (was 62 before the CGT override was read once per session); script time −0.2 % (noise) |
| Headless Chrome: Transactions, Holdings, Settings, Dashboard, SELL preview × dark / light × 1440 / 390 px | no exceptions, no horizontal overflow; CGT columns visible before Notes at 1440 px |

## 0. Front-end pass, 28 Nov 2026 (UI only)

Same machine and versions as below. Old code = commit `83a83d5`, new code = `5e0fdc7` (performance,
main screenshots) and `62ec5bf` (one display fix for the no-price state; render-identical otherwise).
Both were served from frozen `git archive` copies. Audit, plan and before/after images:
`docs/frontend-audit.md`, `docs/frontend-screenshots/`.

| Check | Before | After |
|---|---|---|
| Automated tests | 129 passed | **191 passed** (working copy and a fresh `git archive` copy without `data/` or secrets) |
| SQL statements per rerun, 13 pages (AppTest) | 54 | **54** |
| Script time, README harness (recompiles app.py each rerun), median of 5 warm reruns, 3 interleaved rounds | 1,551.5 ms | 1,589.6 ms (+2.5 %, within the ±20 % run-to-run spread; compile of the longer file 47.8 → 55.7 ms) |
| Script time, script compiled once (as a server) | 775.8 ms | **763.9 ms** |
| Claude calls on page load / navigation / theme change / refresh | 0 | 0 (every new AI note says nothing is sent until a button is pressed) |
| Screenshots (headless Chrome 158) | 140 | 154 (13 pages × 1440×900 / 768×1024 / 390×844 × dark / light; first-run, no-price and no-key states; Nepali) |
| Images without alt / charts without a name / unnamed controls | 0 / 0 / 0 | 0 / 0 / 0 |
| Heading-order skips | 0 rendered (4 latent `####` on Statements after an upload) | 0 (the `####` titles are h2 now; a test forbids Markdown headings) |
| Low-contrast text nodes (WCAG, computed colours) | 6 (News source chips 2.14:1) | **0** |
| Text-token contrast (Python, both modes, all surfaces) | light secondary 4.43:1, meter labels 2.39:1 / 3.96:1 | ≥ 4.73:1 for every token (locked by a test) |
| Horizontal page overflow at 1440 / 768 / 390 (also Nepali) | none | none |
| Dashboard above the fold at 1440×900 (KPIs / chart + risk card end at) | y = 190 / 672 | y = 193 / 675 (header sentence added) |
| Holdings page height on a 390 px phone | 1,711 px | 1,465 px (table starts on the first screen) |
| Unknown values shown as Rs. 0 with no downloaded price | dashboard ×3, Holdings ×2, AI insights, advisor, Reports | none ("—" + a *Refresh prices* banner) |

Remaining automated findings are Streamlit internals: the hidden native input inside each date picker
(no label; the visible picker is labelled) and controls under 24 px on phones (tooltip icons 14×14, the
password eye 28×14, multiselect clear buttons, tab scroll arrow). Not checked: a full axe-core audit,
screen-reader testing on a real device, a real phone.

How to repeat: the capture, accessibility and performance scripts were scratch files (Chrome over the
DevTools protocol with `websockets`; AppTest with a SQLite trace callback). They are described in
`docs/frontend-audit.md` → *Measured results*.

## 1. Automated tests

```powershell
python -m pytest -q
```

| Run | Result |
|---|---|
| Working copy | **216 passed** (≈33 s, 28 Nov after the CGT rules; 191 after the front-end pass; 129 on 27 Nov) |
| Fresh copy (`git archive` of the current commit, no `data/` folder, no API key) | **216 passed** (28 Nov) |

| File | Tests | Covers |
|---|---|---|
| `tests/test_core.py` | 81 functions (97 with parameters) | FIFO, fees, CGT (rate periods, 365-day rule, per-sale netting, override), BUY/SELL breakdowns, dividends, oversell protection, missing prices, price-page parsers (saved HTML fixtures), MeroShare import, risk rules, scenario, rebalancing, statements, news validation, API-key lookup, Nepali translations (every UI string, same placeholders) |
| `tests/test_design.py` | 10 | design tokens, risk bands, gauge/meter, AI-section splitter, trading-session schedule, report contains only computed figures |
| `tests/test_integration.py` | 6 | every `db.*` / `nepse.*` call in `app.py` exists with a matching signature; old databases upgrade without data loss; stale-module reload; duplicate news never re-sent to Claude |
| `tests/test_ui_flows.py` | 4 (16 with parameters) | every page renders without an exception (AppTest), dashboard numbers + cache refresh after a write, scenario preset, settings persistence |
| `tests/test_frontend.py` | 14 (29 with parameters) | onboarding steps, dashboard status sentence (hand-checked +3.82 %), Claude-error classifier, arrows, WCAG contrast of every text token in both modes, advisor-reply splitter, no Markdown headings |
| `tests/test_frontend_ui.py` | 27 (41 with parameters) | AppTest render tests: BUY/SELL breakdowns (preview + selected row, English and Nepali), CGT rate settings + reset, Total P/L card without prices, get-started card (states, sample load, Nepali, Import tab), "—" not Rs. 0 without prices, every empty state's one primary action, refresh-failure and Claude-error states (401 stubbed, no network), no-key AI pages, advisor split, tables ("—", largest first), header sentence (+15.00 % hand check) |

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
| CGT rules (see section 0a) | 365 / 366 days; rate periods; loss sale **0**; 3-lot sale **554.74**; offset **750**; shared **112.50 / 37.50** |
| `test_frontend_ui.py` SELL breakdown | 40 NABIL @ 650: fees **122.50**, profit **+5,877.50**, CGT 7.5% **440.81**, net **+5,436.69**, return **27.18%** |
| `test_core.py::test_kpi_figures_hand_checked` | money in 60,100; total return 8,900 ÷ 60,100 = **14.81%**; day change +900 ÷ 68,100 = **1.32%** |
| `test_ui_flows.py` dashboard | invested **60,000**; total P/L **+9,000**; return **+15.00%**; today **+Rs. 900** |
| `test_ui_flows.py` scenario preset | 69,000 × 0.9 = **62,100**; unrealized 62,100 − 60,000 = **+2,100** |
| scenario simulator | 80,000 → 74,000 (**−7.5%**) |
| advisor rankings | best AAA **+25%**, worst BBB **−16.67%** |
| statements (figures in '000) | margin 150 ÷ 1,000 = **15%** (prev 12.5%); revenue growth 25%; profit growth 50%; D/E 9.0 |
| rebalancing | sell 33 AAA = 19,800 (fees 99.25); buys scaled to 15 BBB + 148 CCC; cash left **278.37** |

Fee and CGT **rates** are the app's built-in tables (`nepse/fees.py`, `nepse/tax.py`). The CGT rate
periods were supplied by the investor from the budget and the Nepal Gazette; the app has not checked
them against the published text. The 17 Jul 2026 start of the 2083/84 period was confirmed by the
investor on 28 Nov 2026. The UI says "verify" wherever fees or tax appear.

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
python -m pytest -q                                   # 216 tests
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

## 11. Phase 6 final audit (1 Dec 2026)

**Automated tests:** 509 passed, 0 failed, 0 warnings - in normal file order, in reversed file order and in a shuffled
order (before the fix the reversed order had 9 failures). New: `tests/test_end_to_end.py` (6), `tests/conftest.py`.

**Hand-checked money (locked into tests):**

| Case | Calculation | Result |
|---|---|---|
| Paper buy 10 NABIL @ 398 | 3,980 + commission 14.33 + SEBON 0.60 + DP 25 | cash 1,00,000 - 4,019.93 = 95,980.07 |
| Paper sell-all 10 @ 480 | 4,800 - (17.28 + 0.72 + 25) = 4,757.00; FIFO cost 4,019.93; gain 737.07; CGT 5% | 36.85; cash 1,00,700.22 = start + realized after CGT 700.22 |
| Partial sell 20 of 50 @ 455 (test_paper) | FIFO cost 7,999.85; gain 1,041.03; CGT 5% | 52.05; cash 88,989.21 |
| Stop-loss sell 50 @ 300 (test_paper) | 14,918.75 - 19,999.62 | loss 5,080.87 >= 5,000 limit -> next buy refused, sell allowed |
| TMS preview 50 UPPER @ limit 180 | 9,000 + 32.40 + 1.35 + 25 | estimated charges 58.75 |
| Insufficient cash / holdings, allocation 19.9% > 15%, daily limit 30,580 > 30,000, sell-all | test_paper | refused with the stated reason |

**Unverified rates and simulation differences:** broker commission slabs, SEBON 0.015%, DP Rs. 25 and the CGT periods
are built-in values to verify against a broker bill. Paper cash settles immediately (NEPSE settles T+2); fills are at
the downloaded LTP (no order book, slippage, partial fills, circuit limits, minimum lot); cost is FIFO (brokers use
WACC for CGT); CGT is not included in TMS previews.

**Security:** `.gitignore` covers `data/`, `*.db`, `.env`, `.streamlit/secrets.toml`; git tracks no database, backup or
key (only the placeholder in `secrets.toml.example`). Demo databases are refused in production (marker + file name).
Paper trading never reads or writes `transactions` (source check + byte-for-byte tests). TMS code has no login,
typing, clicking, page reading or submission path (source check); secrets are scrubbed from logs.

**Scheduled tasks (final, 1 Dec 2026):** all three run the Desktop project and database (README *Scheduled task
migration*). Before the move: a backup of the Desktop database made with SQLite's backup API (integrity ok, row counts
identical in all 31 tables) and XML exports of the three task definitions. After the move, Alerts and Weekly Review were
started once: both LastTaskResult 0, Alerts logged run 12 in the Desktop database ("0 new" - no duplicate alerts),
Weekly Review skipped (report for the week already exists). The 57 "missed runs" on Conditional Orders on 30 Nov/1 Dec
were the computer sleeping (Windows Kernel-Power sleep/wake events 20:05-00:46 local); runs resumed after wake.

**Live market session, Tue 1 Dec 2026:** first real scheduled checks in the real database at 11:37 and 11:50 NPT -
prices downloaded from ShareSansar, 3 active instructions checked, 0 triggered. ShareSansar still reported market date
2026-11-30 at that time, so prices counted as stale for the open session and nothing could trigger (stale-price guard
confirmed on live data). **Not verified by the developer:** a check with ShareSansar reporting the same day's market
date, a real trigger, and a Windows notification seen on screen (`python scripts\run_conditional_orders.py
--test-notification`) - these need the user at the computer.
