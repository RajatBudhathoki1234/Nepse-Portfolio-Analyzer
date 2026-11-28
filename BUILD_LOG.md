# Build Log

Two or three lines per session: what I asked, what went wrong, what I changed.

## Nov 25
- Picked the idea: NEPSE portfolio insights (analysis + risk flags, not buy/sell advice).
- Wrote CLAUDE.md (standing orders).
- Asked Claude for the full app spec: transactions, live prices, P/L, charts, history, AI insights, SQLite.
- Decisions: prices only from ShareSansar/MeroLagani downloads (never invented); missing price = excluded,
  not guessed; all math in Python, Claude only explains; FIFO cost; bonus shares at Rs. 0.
- Checked by hand: NABIL test case realized P/L = 71,700 - 61,448 = Rs. 10,252; UPPER sample sale = Rs. 1,110.
- TODO: run on my laptop, refresh real prices, check one holding's value against ShareSansar.

## Nov 26
- Asked for 5 AI features; low on usage, so built only the Scenario Simulator first.
- Claude only converts the sentence to shocks (JSON schema) and explains; Python does the maths. Hand check: 80,000 -> 74,000 (-7.5%).
- TODO next sessions: Advisor chat, rebalancing, PDF analyser, news (plan in chat, Nov 26).
- Built AI Portfolio Advisor (chat). Python computes rankings (hand check: best AAA +25%, worst BBB -16.67%); Claude streams replies split into From your data / Interpretation; last 20 messages sent; data JSON prompt-cached.
- Built Financial Statement Analyzer. Claude extracts figures (JSON schema, page + quote); Python verifies each number on its page with pypdf, scales units, computes ratios. Hand check ('000): margin 150/1,000 = 15%, prev 12.5%; revenue growth 25%, profit 50%; D/E 9.0. Results cached by PDF SHA-256 in SQLite.
- Built Risk & Rebalancing Advisor (`nepse/rebalance.py`, new page). Python: profile limits, transparent score, 3 rule-based hypothetical strategies on existing holdings only, whole-unit trades, fees, capital check, Markdown report. Claude only explains/compares. Hand check: sell 33 AAA = 19,800 (fees 99.25); buys 19,924.25 > 19,700.75 available -> scaled to 15 BBB + 148 CCC, cash left 278.37. My first score hand check was wrong (missed BBB 30% > 25% cap); the code was right, test fixed to 60 + 40 = 100.
- Not included: CGT on hypothetical sales (disclosed). Min lot 10 units is a note + flag; fee rates still unverified (RATES_NOTE shown).
- Built News Sentiment (`nepse/news.py`, new page, new `news_articles` table). Checked robots.txt first: ShareSansar allows all, MeroLagani has none (404 page); nepalstock.com.np is a JS app with a token-protected API, so NEPSE notices are manual input only. Polite fetch (robots check, 1 s delay, 15 new/source), dedupe by normalised-URL hash, article text escaped as untrusted data.
- Claude classifies tone in batches of 5 (JSON schema); Python validates ids/sentiment/symbols/sectors. Results cached per article + language in ai_cache, daily summary cached per day + article set - tests check the fake client is not called twice. Smoke test caught a chart crash when a sentiment had no articles; fixed.
- Bug: News "Download" crashed with `AttributeError: 'PortfolioDB' object has no attribute 'has_article'`. The method existed; the Streamlit server (started 4:13 PM) still had the old nepse.db class from before I added it (4:24 PM). The mtime-keyed `get_db` cache made a new object of the *old* class. Fix in app.py: if any nepse/*.py changed since import, drop all nepse modules before importing (one consistent fresh copy); `get_db` key now includes the class identity.
- Audit: new tests/test_integration.py checks every `db.*`, `ui.*` and nepse-module attribute app.py uses exists and its call matches the signature; old DB gets the news table without data loss; stale-module reload (AppTest); MeroLagani fetch; duplicates don't call Claude. It caught a second bug: pages without a charset were parsed as Latin-1 (garbled Nepali) - now decoded as header charset or UTF-8. News page now shows DB errors instead of crashing. Live check: 10 ShareSansar + 8 MeroLagani saved, re-download 0 new, manual notice saved.
- UI/UX redesign. Audit: flat page list, risk check buried at the bottom of the dashboard, AI answers shown as plain Markdown (looked like verified data), fixed gain/loss colours in dark mode, no zoom on time series, no reports page. Built `nepse/design.py` (tokens, one chart style, risk gauge, AI-section splitter), refined theme (deep-navy dark, AA-contrast primaries, validated chart palette), grouped navigation (Overview / Portfolio / Market intelligence / AI analytics / Reports), sidebar market-status card (schedule only, holidays not known), new dashboard (hero, intelligence panel, KPI grid, performers, recent activity, saved news - no extra API calls), AI panel used by every AI feature, gauges on risk pages, news cards + sentiment KPIs, candlestick range buttons, new Reports page (`nepse/reports.py`).
- Checked with headless Chrome screenshots (light, dark, 390 px phone). Fixed what they showed: gauge labels clipped, P/L labels over the axis, dividend rows showing "Rs. 0.00"/"None" as price, weights printed with a "+" sign (rebalance + scenario tables - an older bug), "Your limit" over the legend, moving-average green clashing with gain green, news day axis showing 00:00:00, toolbar over the legend. 103 tests pass; all 12 pages run in English and Nepali; no money-math code changed.
- Frontend pass 2 (measured). Baseline first: 12 pages = 1,982 ms script time and 115 SQL statements per rerun; CLS 0.30-0.42. Cached portfolio state/closes on a DB-version key, per-run memo for price freshness, one-query news cache lookup -> 54 SQL statements (-53%, deterministic); time 1,090-1,764 ms across runs (noisy). Market-aware auto price download (no download in the evening/weekend if prices are already final). CLS stays ~0.3-0.47: ~0.2 is Streamlit mounting the sidebar.
- Navigation in 7 groups + new Settings page (API key session-only, model/language/risk profile/auto-download saved). Dashboard KPI sparklines from saved closes only; CGT folded into Realized P/L. Scenario quick presets (work without an API key). Statement upload explains the 3 steps. `st.grid` everywhere a fixed `st.columns` squeezed charts on tablets.
- Bugs found by new tests/screenshots: cached DB connection ignored the DB path (`get_db` key now includes it); setdefault read the model setting every rerun; nav list folded after 10 pages (`expanded=True`); "None" in transaction notes; gauge row re-centring shift. Accessibility checks: h1->h3 skips on every page and low-contrast JSON viewer fixed; axe-core download was blocked by the sandbox, so only my own subset of checks ran. 127 tests pass (new: UI flows for every page, cache refresh after a write, scenario preset 69,000 -> 62,100, settings persistence).

## Nov 27
- "Final" UI/UX redesign (Streamlit kept; no money/AI/DB logic changed except one new tested KPI helper). Baseline screenshots first: hero + big gauge filled the first screen, KPIs at the fold, chart ~900 px down, 7 nav groups, Deploy toolbar, tall sidebar market card.
- Shell: new palette in config.toml + design.py tokens; 232 px sidebar (`initial_sidebar_state=232`), 6 nav groups, toolbar minimal; app bar on every page (title, market status, price freshness, Refresh, glossary, source / market date / download time). `card()`/`kpi()`/`card_head()`/`seg()` helpers give every page the same surfaces; one scoped CSS block on `.st-key-*` hooks.
- Dashboard rebuilt to the 4-row blueprint: 5 KPIs (new `portfolio.kpi_figures`: total return = total P/L / money put in; day change %). Hand check: 60,100 in, P/L 8,900 -> 14.81%; day +900 on 68,100 -> 1.32%. Performance chart falls back to P/L by holding when no daily history is saved (never estimated). Compact risk meter instead of the gauge. Fits 1440x900 above the fold.
- Other pages: holdings KPI strip, AI insights two-column (profile | what Claude receives), transactions forms on cards, risk page compact score + smaller bars, price-history axis includes avg cost, wrapping segmented controls on phones.
- Screenshot bugs fixed: truncated KPI values, 1-column risk stats, P/L labels over the axis on phones, clipped segmented controls at 390 px, white-on-sky primary buttons (2.1:1 -> dark text 8.8:1), stale "sidebar -> Refresh" text. I broke two Nepali entries with a scripted edit; tests caught it and I fixed them.
- Measured (AppTest, 5 warm reruns): SQL 61 -> 54; Risk page 293 -> 176 ms (cached strategies); Price history 13 -> 6 SQL; total 1,528 -> 1,474 ms. 129 tests pass.
- Limits: sidebar width is a start width (user can drag); no programmatic theme switch (⋮ menu); market holidays unknown; candlesticks only where MeroLagani history exists; no axe-core audit.

- Layout refinements: KPI row is a CSS grid on the keyed container (5 across down to ~1100 px, 3+2 below, 2+2+1 with a full-width last card on phones; values scale 18-24 px so nothing clips); Streamlit's top bar made transparent/click-through (buttons still clickable - hit-tested) so the app bar sits ~60 px higher, with extra clearance only while the sidebar is collapsed; sidebar 240 px; theme-matched logos (assets/logo_dark.svg / logo_light.svg) with larger text. Checked at 1440, 1280, 768, 390; 102 UI/core/integration tests pass.
- Final audit: 129 tests pass in the working copy and in a fresh copy (no data/, no key). Sample portfolio recomputed by hand (NABIL 77,340 / 483.375, UPPER +1,110, CGT 83.25, invested 211,425, return 3.82%) - app matches. Offline and bad-key runs: 0 exceptions, errors shown. Found and fixed: `Files PDF and CSV/` (real MeroShare history) was not git-ignored. Added scripts/make_demo_db.py (isolated demo DB, no own data), VERIFICATION.md, ARCHITECTURE.md, DEMO_GUIDE.md. Not done: clean pip install in a new venv, axe-core audit.


## Nov 28 - front-end pass (audit → plan → 14 small commits → re-measure)
- Brief: make every page answer "How am I doing? / What should I look at? / What can I do here?" in five
  seconds, without touching calculations, schema, data sources or AI behaviour, and without making the
  performance budget (54 SQL / ~1.47 s) worse. Full audit and ranked plan: `docs/frontend-audit.md`.
- How I looked: no Playwright/Selenium on this laptop, so I drove the installed Chrome over the DevTools
  protocol from a scratch script (`websockets`): 13 pages × 1440/768/390 px × dark/light, plus first-run,
  no-price and no-API-key states and the Nepali UI. The same script ran in-browser checks (alt text,
  unnamed controls, unlabelled fields, heading order, WCAG contrast of every text node, overflow, tap
  targets). Old and new code were served from frozen `git archive` copies so the "before" set stayed
  clean while I edited.
- Biggest findings: (1) trades without any downloaded price showed **Portfolio value Rs. 0** and
  "Unrealized Rs. 0" - unknown values shown as zero, against our own "never guess" rule; (2) the
  first-run guide sent people to Transactions where the sample data / MeroShare import hid in the 3rd tab;
  (3) empty states were bare captions; (4) with no API key most AI buttons failed only after the click;
  (5) tables printed a faint "None" for missing cells and clipped dates by one character;
  (6) light secondary text was 4.43:1 (needs 4.5:1), meter labels 2.39:1, news chips 2.14:1.
- Built (each a commit, each with tests): tested helpers in `design.py` / `insights.py`
  (onboarding steps, status sentence, Claude-error classifier, arrows, contrast ratio, advisor-reply
  splitter); get-started card with done/current/next and one primary button; "—" + *Refresh prices* banner
  instead of Rs. 0; one `empty_state()` with one next step on 10 pages; errors in plain words with
  *Try again* / *Open Settings* and raw text on request; AI pages: no-key card, disabled AI buttons,
  "Nothing is sent to Claude until you press …", content legend, advisor answers split into quoted data vs
  interpretation; tables with "—", ▲/▼ and fixed date widths, holdings largest-first; a computed header
  sentence on the dashboard; responsive KPI grid (2 per row on phones); 21 card titles → `card_head()`.
- Decisions worth noting: the advisor's "From your data" block is labelled *quoted*, not *verified* -
  Claude copied those figures, Python did not check them. Streamlit's grid ignores the Styler's `na_rep`,
  so a column with gaps is sent as display text ("—") and right-aligned; columns without gaps stay numeric
  so sorting still works. `/dashboard` "Page not found" and real glossary links were skipped (both would
  need a 14th page).
- Found only in the after-screenshots: AI insights, the advisor and Reports still showed the unknown
  portfolio value as Rs. 0 without prices - fixed with a render test (`62ec5bf`).
- Bugs I caused and caught: renaming `trades_card.dataframe` to `table()` moved the trades table out of its
  card (seen in a screenshot, fixed); escaped `\n` in shell heredocs turned into real newlines twice
  (switched to writing edit scripts as files); the capture script died when Chrome dropped the DevTools
  socket after 59 shots (added restart-and-retry, resumable report); stopping a background job left its
  bash script alive, so two capture runs fought over the same ports - found by a 'no app bar' check, all
  stray processes killed and the after-set re-taken in one clean run.
- Performance: first "after" measurement looked +17 % slower. Profiling showed app code itself nearly
  unchanged; half the gap was the test harness recompiling the longer app.py on every rerun (47.8 →
  55.7 ms), the rest ~4 ms/page of new elements. Recovered it by building download files only on click
  (`st.download_button` with a callable) and rendering the glossary popover as one block. Single runs varied
  ±20 % on this laptop, so the final comparison is 3 interleaved rounds: SQL 54 → 54; 775.8 → 763.9 ms
  with the script compiled once; 1,551.5 → 1,589.6 ms with the README harness (within noise).
- Tests: 129 → 191 (all pass, also in a fresh `git archive` copy). New: `tests/test_frontend.py` (helpers, AA contrast for every text token,
  no Markdown headings) and `tests/test_frontend_ui.py` (AppTest render tests for every new first-run,
  empty, error, no-key and no-price state, with the Claude key lookup stubbed - no network).
