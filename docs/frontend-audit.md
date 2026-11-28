# Front-end audit and plan - 28 Nov 2026

Scope: the Streamlit UI of NEPSE Portfolio Insights, after the Nov 27 redesign (`card()`, `kpi()`,
`card_head()`, `page_header()`, `seg()`, `nepse/design.py`). UI only: no calculation, schema or
data-source change.

## How this was checked

- **Screenshots:** headless Chrome 158 driven over the DevTools protocol (scratch script, not committed),
  every page of the app at **1440×900, 768×1024 and 390×844**, **dark and light** (the app follows the
  system theme, emulated with `prefers-color-scheme`), plus full-page captures at 1440 and 390 dark.
- **Data states:** the demo database (`scripts/make_demo_db.py`: 12 sample trades, 7 holdings, saved
  ShareSansar prices of 26 Nov, 18 news articles); an **empty** database (first run); a database with the
  sample trades but **no prices**. The last two ran with **no API key** (a test wrapper stubs the key
  lookup, because this laptop has a key in its environment).
- **Automatic checks in the browser, per page and viewport:** images without `alt`, charts without a
  name, buttons/links without a name, unlabelled form fields, heading order, WCAG contrast of every
  visible text node against its computed background, horizontal overflow, tap targets < 24 px on phones,
  exceptions on screen.
- **Design tokens:** contrast of every text token on every surface computed in Python
  (`design.contrast_ratio`, now a test).
- **AppTest** for the states that are hard to reach in a browser (no prices, failed refresh, no key).
- Baseline for the numbers below: commit `83a83d5` (HEAD before this work).

## What already works (keep)

- Dashboard at 1440×900: app bar, five KPIs, performance chart and risk card all above the fold
  (KPIs end at y=190, chart and risk card end at y=672).
- No horizontal page overflow at 1440, 768 or 390 on any page; no unnamed buttons or links; every chart
  has `alt` text; heading order h1 → h2 on every page; no exceptions.
- Every number goes through `npr()` / `pct()` (Nepali digit grouping, Devanagari digits in Nepali).
- AI answers sit in a violet-ruled panel with an *AI interpretation* badge; computed panels carry
  *Computed from your data*.

## Problems, ranked by impact

Impact = how many users hit it × how much it hurts trust or the first five seconds on a page.

| # | Problem | Where | Evidence | Impact |
|---|---|---|---|---|
| 1 | **Unknown values shown as Rs. 0.** With trades but no downloaded prices, the dashboard shows *Portfolio value Rs. 0*, *Today's change Rs. 0* and *Unrealized Rs. 0*; *Total return +1.16 %* silently counts only realized P/L and dividends. The project rule is "missing stays —". | Dashboard, Holdings | AppTest on the no-prices DB | High - trust |
| 2 | **First run is a dead end for step 2.** The welcome card's step 2 is a link to Transactions; the sample data and MeroShare import are then inside the third tab (*Import / export*) and nothing opens it. Steps are not marked done/current, and every step's button has the same weight. | Dashboard (empty DB) | empty-DB screenshots | High - first five seconds |
| 3 | **Empty states are bare captions with no next action**: *Nothing on your watchlist yet*, *No saved history yet - click Download history* (the only button is secondary and elsewhere), *Not enough saved history yet*, *No sales yet*, AI pages without holdings link only to Transactions, News with no articles. | Watchlist, Price history, Holdings, AI pages, News, Reports | screenshots | High |
| 4 | **No-API-key state is silent.** AI buttons are disabled with a tooltip only (insights), or enabled and fail after the click (statements *Extract*, scenario *Convert*, rebalance/scenario *Explain*, news *Analyse*), and the advisor chat accepts a question and then shows a raw error. | All AI features | no-key screenshots | High |
| 5 | **Raw error text.** Price refresh failure shows the exception text as the body of a red box (up to 400 characters of `MarketDataError`); Claude errors show `Claude API call failed: Error code: 401 - {...}` with no next step. | App bar, all AI pages | code + AppTest | High |
| 6 | **"Nothing is sent until you press a button" is not said anywhere.** The advisor's five suggested questions send to Claude on one click without saying so; the disclaimer is only in the sidebar on AI insights (until an answer exists); the advisor's *From your data* / *Interpretation* split is only a sentence of text, and the answer itself is plain Markdown. | AI insights, AI advisor, Scenario, Risk, News, Statements | screenshots | High |
| 7 | **Tables:** missing values show a faint **"None"** (Transactions → Dividend column); dividend and bonus rows show *Rs. 0.00* price and fees instead of "—"; date / time columns are clipped by one character (*2025-10-1*, *17:1*, *Rs. 1,045.0*: the grid measures before the web font loads); the dashboard's *Recent transactions* table clips its price column; holdings are listed alphabetically with the value and P/L columns off-screen on phones; gains/losses in tables rely on sign + colour only (no arrow). Statement tables show numbers as left-aligned text. | Dashboard, Transactions, Holdings, News, Statements | screenshots | Medium-high |
| 8 | **Contrast (measured):** light-mode secondary text `#64748B` is **4.43:1** on the page background `#F5F7FA` (needs 4.5:1); the risk meter's 0/25/50/100 labels use the *faint* token: **2.39:1** light, **3.96:1** dark. | All pages (light), risk meter | `design.contrast_ratio` | Medium - accessibility rule |
| 9 | **The dashboard header does not answer "How am I doing?"** in words - the subtitle is the static *Your whole portfolio at a glance.* A non-expert has to read five KPIs. | Dashboard | screenshot | Medium |
| 10 | **Phones:** the app bar uses ~230 px before content (title, badges, buttons, a 2-3 line description, a 2-line source line); Holdings, History, News, Reports, Scenario, Risk and Advisor stack their KPI cards one per row (Holdings: ~480 px of KPIs before the table). | 390×844 | screenshots | Medium |
| 11 | **Consistency:** 21 card titles are bold Markdown instead of `card_head()` (Watchlist 1, Advisor 1, Statements charts 1, Scenario 2, Risk 5, News 2, Reports 3, Settings 6; counted with grep); Financial statements uses four `####` (h4) section titles after an upload (heading skip h1 → h4); the risk score reads *60 / 100* on the dashboard but *60/100* on Reports; *Verified figures (calculated in Python)* on the advisor does not use the shared badge. | several | screenshots + code | Medium |
| 12 | **Small chart / copy bugs:** the sector bars on Risk & rebalancing overlap their legend; the PDF uploader says *200MB per file* while the app's limit is 32 MB; jargon tooltips (LTP, Weight, Volatility, Max drawdown, Unrealized) explain the term but never point to the glossary. | Risk, Statements, KPIs | screenshots | Low-medium |
| 13 | **`/dashboard` shows "Page not found"** - the default page lives at `/`, so a bookmarked dashboard URL opens a dialog. | Navigation | screenshot | Low |

Mobile, light theme, contrast-in-browser and tap-target details: see *Measured results* below (filled in
from the same capture run).

## Plan - small independent changes, ranked by impact

Each step is one commit. "Files" lists what it touches; every step keeps the 129 existing tests green
and adds tests for new helpers / states.

| Step | Change | Files | Expected benefit |
|---|---|---|---|
| 1 | **Front-end helpers + measured contrast fix**: `design.ICONS` (one icon per idea), size tokens (date-column widths, chart heights), `trend_arrow` / `with_arrow`, `contrast_ratio`; `insights.onboarding_steps`, `dashboard_status`, `ai_error_kind` + `AI_ERROR_HINTS`; light muted text `#64748B` → `#5F6E84` (4.73:1 on every light surface) in `design.py` and `config.toml`; risk-meter labels use the muted token. | `nepse/design.py`, `nepse/insights.py`, `.streamlit/config.toml`, `nepse/i18n_ne.py`, `tests/test_frontend.py` | Foundation for the UI steps; fixes #8; tests lock AA contrast for every text token |
| 2 | **Get-started card**: three steps with done / current / to-do, one primary button on the current step (Refresh prices → *Load sample trades* with *Import from MeroShare* opening the Import tab directly → dashboard), progress *n of 3*, disappears once there are trades. | `app.py`, `nepse/i18n_ne.py`, `tests/test_frontend_ui.py` | Fixes #2 |
| 3 | **Never show unknown values as Rs. 0**: when no holding has a price, Portfolio value / Today's change / Unrealized show "—" with a *prices missing* banner whose one action is *Refresh prices*; total P/L and return say they cover realized + dividends only. Display only - no calculation changes. | `app.py`, `nepse/i18n_ne.py`, tests | Fixes #1 |
| 4 | **Shared empty state** `empty_state(title, body, icon, action)` with one primary action, used on every page (Holdings, Watchlist, Price history, AI pages, Scenario, Risk, News, Reports, Transactions). | `app.py`, `nepse/i18n_ne.py`, tests | Fixes #3 |
| 5 | **Plain-language errors**: failed price refresh → *Couldn't download new prices* + what is still shown + *Try again* (primary) + details on demand; Claude errors → hint from `ai_error_kind` + *Open Settings* when the key is the problem + details on demand. | `app.py`, `nepse/i18n_ne.py`, tests | Fixes #5 |
| 6 | **AI pages**: no-key card with *Add an API key in Settings*; every AI button disabled without a key and followed by *Nothing is sent to Claude until you press …*; a legend (*Computed from your data* vs *AI interpretation*) on AI pages; advisor answers split into a verified block and an AI block (`design.split_advisor_reply`); suggested questions labelled as sending; disclaimer visible on every AI page. | `app.py`, `nepse/design.py`, `nepse/i18n_ne.py`, tests | Fixes #4, #6 |
| 7 | **Tables**: "—" for missing values (Styler `na_rep`), "—" for price/fees of dividend and bonus rows, ▲/▼ next to every signed gain/loss, fixed widths for date columns, holdings sorted by value with value/P/L first, numbers right-aligned in statement tables, dashboard *Recent transactions* as a compact list. | `app.py`, `nepse/design.py`, tests | Fixes #7 |
| 8 | **Dashboard status line**: the header subtitle becomes one computed sentence (*You're up Rs. 8,379 overall (+3.82%). 4 risk flag(s) to look at.*). | `app.py` | Fixes #9 |
| 9 | **Phones**: KPI strips use one responsive grid (2 per row on phones, 4-5 on desktop) through a `kpi_row()` helper; the static page description is hidden below 640 px (the dashboard status line stays). CSS on `.st-key-*` hooks only. | `app.py` | Fixes #10 |
| 10 | **Consistency + small fixes**: `card_head()` for every card title, statement sections as h2, *60 / 100* everywhere, advisor uses the shared badge, sector-chart legend spacing, PDF uploader limit 32 MB, glossary pointer in jargon tooltips. | `app.py`, `nepse/i18n_ne.py` | Fixes #11, #12 |
| 11 | **Docs**: README (*Design system*, *Performance*, *Accessibility*), VERIFICATION.md with re-measured results. | docs | - |

### Skipped or limited, and why

- **#13 `/dashboard` → "Page not found":** Streamlit serves the default page only at `/` and ignores its
  `url_path`. Fixing it needs a second page object for the same function (a 14th page, which changes the
  navigation and the per-page performance budget). Not done.
- **Tooltips cannot link to the glossary.** The glossary is a popover in the app bar; it has no URL, and
  adding a glossary page would add a 14th page. Tooltips instead give the meaning and say where the full
  glossary is.
- **No new fonts, colours or CSS on Streamlit internals.** The phone layout uses the existing
  `.st-key-*` hook pattern; colours stay in `design.py` / `config.toml`.
- **Number formatting in tables stays a pandas Styler** (not `column_config` formats) because Streamlit's
  number formats have no lakh grouping or Devanagari digits; sorting still uses the real numbers.

## Measured results

Old code `83a83d5`, new code `5e0fdc7` / `62ec5bf`, each served from a frozen `git archive` copy.

### Plan status

| Step | Status | Commit |
|---|---|---|
| 1 Helpers + contrast fix | done | `b451a80` |
| 2 Get-started card | done | `3479b14` |
| 3 "—" instead of Rs. 0 | done (dashboard, Holdings); three more places found in the after-screenshots and fixed | `1a0dc4f`, `62ec5bf` |
| 4 Shared empty state | done (10 pages) | `7ffedcc` |
| 5 Plain-language errors | done (price refresh + 10 Claude call sites) | `6f5426b` |
| 6 AI pages | done | `be56fb7` |
| 7 Tables | done; also found that the grid ignores the Styler's `na_rep` (missing cells read "None") | `cd34c85` |
| 8 Dashboard status line | done | `57c43b5` |
| 9 Phones | done | `18e16a2` |
| 10 Consistency + small fixes | done; News sources became pills (chips measured 2.14:1) | `d9f699a` |
| - Performance budget | added after the first re-measurement: download files built on click, one glossary block | `5e0fdc7` |
| 11 Docs | done | this commit |

### Accessibility and layout (headless Chrome, same checks before and after)

| | Before (140 captures) | After (154 captures) |
|---|---|---|
| Images without alt / charts without a name / unnamed controls / heading skips | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 |
| Low-contrast text nodes | 6 | **0** |
| Unlabelled fields (Streamlit's hidden native date input) | 36 in 78 main captures | 36 (unchanged, internal) |
| Tap targets < 24 px on phones (all Streamlit internals or inline text links) | 96 | 88 |
| Horizontal page overflow (1440 / 768 / 390, English and Nepali) | none | none |
| Dashboard 1440×900: chart and risk card end at | y = 672 | y = 675 (above the 900 px fold) |
| Holdings height at 390 px | 1,711 px | 1,465 px |

### Performance (AppTest, median of 5 warm reruns, 13 pages, 3 interleaved rounds)

| | Before | After |
|---|---|---|
| SQL statements per rerun | 54 | 54 |
| Script time, README harness | 1,551.5 ms | 1,589.6 ms (+2.5 %, within noise; harness recompiles the longer app.py) |
| Script time, compiled once (as a server) | 775.8 ms | 763.9 ms |

### Before / after screenshots

`docs/frontend-screenshots/` (left = before, right = after):
01 first run · 02 trades without prices · 03 dashboard with data · 04 Holdings on a phone · 05
Transactions table · 06 AI insights without a key · 07 AI advisor without a key · 08 Price history
without saved history · 09 empty Watchlist · 10 first-run Holdings on a phone · 11 Risk & rebalancing ·
12 News on a phone · 13 Financial statements without a key.

### Not fixed (and why)

- `/dashboard` "Page not found" and real links from tooltips to the glossary - both need a 14th page.
- Risk-flag sentences come from `risk.py` in English only, so they stay English in the Nepali UI;
  translating them means changing the rule module's output (out of scope for a UI-only pass).
- Streamlit internals listed above (date-input hidden field, small built-in icons), and the
  multiselect chips' white-on-accent text in dark mode where a multiselect still has chips selected
  (News filters; only after the viewer picks a filter). Fixing them needs CSS on internal class names,
  which the brief rules out.
- A full axe-core audit and a test on a real phone / screen reader were not done.
