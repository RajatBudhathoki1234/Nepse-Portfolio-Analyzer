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

## Nov 30 - portfolio alerts (Layer 6: unattended runs)
- Asked for automatic alerts: 9 configurable rules, severities, statuses, dedupe, history filters, sidebar
  count, a standalone Task Scheduler script in Nepal time, Check alerts now, run log, no overlapping runs.
- Built `nepse/alerts.py` (pure `evaluate()` over the same `valued` frame the pages use, `run_check()` with
  an SQLite lock and run log), 4 additive tables in `db.py`, `scripts/run_alerts.py`, a Portfolio alerts page.
  No Claude calls: news alerts read saved sentiment only. No existing table or page changed.
- Hand checks: NABIL 650 → 600 = -7.69% (warning; 585 = -10.00% critical); portfolio 74,100 → 69,000 =
  -6.88%; NABIL 60,000 / 69,000 = 86.96% of the portfolio. Demo DB: risk 60/100, banks 72.39%, NABIL 41.17%.
- Bug caught by a test: 585/650 - 1 is -9.99999...% in floating point, so an exact 2x fall was not
  critical; changes are now rounded to 6 decimals before comparing.
- Decision: the Task Scheduler time is converted from Nepal time to the computer's clock, and the script
  itself re-checks Nepal time (`--scheduled`: after the close, once per session), so a wrong clock or a
  repeated trigger cannot produce a duplicate run.
- Tests: 216 → 244, all pass.
- Then made it live: `--live` mode every 5 min during NEPSE hours (Nepal time decided by the script, task fires every 5 min via pythonw), Windows notifications, sidebar re-checks each minute, identical downloads not re-saved. Found: schtasks rejects /TR over 261 characters (first task creation failed) - default DB now needs no --db, long paths get a PowerShell command; a default argument bound `toast` too early (test caught it). Tests 244 → 252.
- Holdings table, MeroShare style: `portfolio.holdings_table()` adds prev-close value, today Rs./%, total return incl. dividends, selling charges + CGT if sold today (remaining FIFO lots, netted per stock) and net if sold; Grand Total is a separate one-row grid under the table (Streamlit cannot pin a row; chosen over an HTML table to keep sorting and row selection). Hand check: totals 71,200 / day +900 = 1.3216% of 68,100 / CGT 424.53 / net 70,449.39. Screenshots showed the total row 27 px off (the table's row-select box) - added a pinned spacer column. Tests 252 -> 259.

## Nov 30 - weekly portfolio report (Layer 6)
- Asked for an autonomous weekly HTML report based on a sample (matplotlib PNGs). matplotlib is not installed, so charts are hand-built inline SVG (no new dependency, sharp in print). NEPSE index comes from the same MeroLagani history endpoint as stocks.
- Weekly return is time-weighted and cash-flow adjusted. Hand checks: 10,000 → buy 5,000 → 15,500 → 15,190 = +2.9% (P/L Rs. 190, not 5,190); a half sale + Rs. 200 dividend = +4%.
- Found while testing: (1) MeroLagani bars are stamped 20:45 UTC, so the existing parser dates them a day late (pre-existing, not changed - disclosed in the report); (2) the portfolio period ended 30 Nov but the index's last close was 28 Nov - now both use the same dates or the benchmark is 'not available'; (3) KPI values tiny because the SVG and card CSS shared `.val`; (4) Claude quoted raw floats and was cut off at 900 tokens - it now gets formatted facts, 2,000 tokens, and cut-off text is dropped; (5) Task Scheduler starts in System32, so the key in .streamlit/secrets.toml was invisible - the script now works from the project folder (verified by running the scheduled command from System32).
- Creating the Windows task was blocked by the permission settings; the command is in the README and on the page.
- Tests 259 → 279.

## Nov 30 - Trading agent, Phase 1 (conditional instructions only)
- Asked for natural-language conditional buy/sell instructions with SQLite storage, review / confirm /
  edit / pause / cancel, ambiguity checks, English/Nepali - and explicitly no monitoring, scheduling,
  TMS or real trading. Plan approved with two decisions: "reaches" always asks for the direction;
  "sell all" stays dynamic (units decided at any future execution).
- Built `nepse/trading_agent.py` (Claude reader with a JSON schema, Python normalise / validate /
  conflict checks, audited store functions), 2 additive tables + 4 triggers in `db.py`, the Trading agent
  page in its own nav group, Nepali for every new string. No existing table, page or test changed.
- Python never trusts Claude: a direction is kept only if the user's own words state exactly that one;
  numbers Claude returns must appear in the text; malformed / truncated replies save nothing.
- Hand checks: BUY <= 400 with saved LTP 380 is already true; 600/380 - 1 = 57.9% (far) vs 560/380 - 1 =
  47.4% (not); open sells 60 + 50 = 110 > 100 held; BUY <= 400 and SELL >= 350 can both be true, SELL >= 600 cannot.
- Found by tests: (1) Nepali digit conversion turned instruction ids `TI-1` into `TI-१` - ids and symbols
  are now never converted; (2) the 5-item cap ran before junk items were dropped; (3) the page tests'
  Claude stub leaked into later test files (AppTest runs in-process) - an autouse fixture restores it.
- Verified in the running app (agent API, isolated scratch database): blank draft → save → activate
  "sell all", manage and history sections, audit rows with +05:45 times; no server warnings.
- Tests 279 → 338, all pass.

## Nov 30 - Trading agent, Phase 2 (condition monitoring and detection)
- Asked for autonomous monitoring of confirmed instructions with notifications, trigger history, logs,
  a standalone script and a simulated demo - no paper trading, TMS or real money; existing Windows tasks of
  the original Downloads copy must not be touched.
- Built `nepse/monitor.py` (deterministic, no Claude) reusing the price snapshots, the alerts download /
  unchanged-download check, job lock and toast, and Phase 1's expiry; `scripts/run_conditional_orders.py`;
  3 tables + a `triggered` status; the Monitoring and Triggers and logs sections, a simulator.
- Freshness was designed from real data: the saved download of Mon 30 Nov 12:55 NPT says market date
  Fri 27 Nov, so "downloaded recently" alone would have triggered on a stale price. A trigger now needs the
  source's market date to be the latest NEPSE session, a download after confirmation, <= 20 min in session.
- Duplicates/races: the status change and the trigger row are one compare-and-set transaction on
  (active, confirmed version) plus UNIQUE(instruction, version). Buy and sell met together: both flagged.
- Migration: SQLite cannot change a CHECK, so Phase 1 tables are rebuilt after a .bak copy. The user's own
  running app picked up the new db.py and migrated data/portfolio.db while I worked (backup written, the 2
  active instructions and a new draft kept).
- Hand checks: distance 400/450 - 1 = -11.11%; progress (450 - 425)/(450 - 400) = 0.5; boundaries inclusive.
- My own test expectation was wrong (Monday before 11:00 -> Sunday, a trading day, not Thursday); the code
  was right. Three Phase 1 page assertions updated for the deliberate wording change ("not monitored" is
  no longer true); demo trigger order made deterministic; record_trigger got flag defaults.
- Verified in the running app (agent API, scratch database): Monitoring cards, Check conditions now, trigger
  history and log; no server warnings. Tests 338 -> 371, all pass.

## Nov 30 - Trading agent, Phase 3 (automatic paper trading + risk limits)
- Asked for a virtual account (Rs. 1,00,000 default) that executes authorized triggers automatically, with
  risk limits, emergency stop, audit trail, UI, demo - no real money, TMS, broker or scheduled-task changes.
- Plan approved with three decisions: reuse FIFO (not a new WACC engine; the average cost shown is FIFO cost /
  units), daily loss = realized after fees + est. CGT of today's sells (Nepal date) blocking buys only, and
  immediate cash settlement (no T+2, documented).
- Built `nepse/paper.py` + 6 append-only/guarded tables (backup of an existing file before they are added), a
  Paper trading section, `--paper-demo`. Safety layers: off by default, per-VERSION authorization, trigger must
  be newer than the authorization and <= 30 min old, fresh price re-checked, UNIQUE(trigger_id), one
  BEGIN IMMEDIATE transaction per trigger + job lock, CHECK(cash >= 0).
- Hand checks: buy 10 @ 398 -> fees 14.33 + 0.60 + 25 = 39.93, cash 95,980.07; sell 20 @ 455 after buying 50
  @ 398 -> fees 59.12, FIFO cost 7,999.85, gain 1,041.03, CGT 5% = 52.05, cash 88,989.21; stop-loss sell 50 @
  300 -> loss 5,080.87 > 5,000 -> next buy refused, a sell still filled.
- A new test was flaky: the order of triggers within one run decided whether a profitable sell came before
  the loss-limit check. Fixed by a deterministic order (sells first, then trigger id) + a test.
- Phase 2 inconsistency found: the header said "Prices up to date" from download age < 4 days, while the
  monitor requires the source's market date to be the latest session. The header now uses
  `monitor.freshness()` (green / "Delayed prices" / "Stale prices" with the reason); a UI test checks both agree.
- Phase 2 demo and test notification re-run OK. Scratch-database checks (AppTest + headless server): every
  Trading agent section in both languages, no exceptions. Tests 371 -> 410, all pass.

## Nov 30 - Trading agent, Phase 4 (manual TMS order preparation)
- Asked for TMS integration and safe order preparation for my broker's TMS, with no automatic real-money orders.
- Research first (web, 30 Nov 2026): no officially authorized retail TMS trading API; SEBON (Aug 2026) directed
  NEPSE to identify and block AI/automated orders in TMS. Decision: the app never automates TMS. "Open TMS" uses
  the default browser (option A; the observe-only Playwright window was not chosen), login is self-reported.
- Built `nepse/tms.py` + 3 tables (backup first), a "TMS orders (manual)" section, `--tms-demo`. Previews come
  only from current-session, non-simulated triggers; all checks run again right before review confirmation;
  copy text via `st.code`'s copy button (no clipboard widget exists); "entered" = the user's own statement only.
- Hand check: SELL 20 @ limit 550 = 11,000; commission 39.60 + SEBON 1.65 + DP 25 = 66.25.
- Bug found by the UI test at 00:30 NPT: previews expired instantly because expiry used the calendar date, while
  the latest session was still yesterday's. Expiry is now "a newer NEPSE session has opened" (test: valid at
  23:00 and 10:59 next day, expired at 11:00).
- Tests 410 -> 458, all pass; TMS tests repeated 3x. Scratch databases (demo + a full prepare/review flow):
  both languages, no exceptions; demo shows no copy block; headless server health OK.

## Nov 30 - Trading agent, Phase 5 (background agent, scheduling, notifications)
- Asked for autonomous background monitoring + authorized paper execution via Task Scheduler, notifications, an
  Automation section, recovery - no real orders, no TMS, no task changes without approval.
- Inspected first (read-only): this PC is on Eastern time (US daylight saving); "NEPSE Portfolio Alerts" and "NEPSE
  Weekly Review" both run the Downloads copy; the weekly one is local-time based (1 h shift in Nepal time after DST).
- Built `nepse/agent.py` (preflight + heartbeat, run_live, PID-checked lock recovery, interrupted runs, retries,
  notifications with pending/sent/failed/suppressed, evidence-only status, task commands) and extended `--live`,
  `--print-schedule`, `--agent-demo`, `--now` (tests only; refused for the real database). Simulated prices now count
  only in demo runs. Download errors are scrubbed before logging. All demo builders mark `database_kind=demo`.
- Verified in memory (nothing registered) that `-Once -RepetitionInterval` without a duration repeats indefinitely.
- Bugs found while building: an interrupted check blocked the next one (interval); an old failure notice was sent
  after recovery and before a paper fill (priority + closing unsent notices on recovery); a future-dated heartbeat
  showed "Active" on the Automation page (seen on a scratch database; now not evidence).
- One Phase 4 test changed its setup only: a simulated trigger can no longer come from a manual check, so it now comes
  from a demo check (new assertion added for the stronger rule). Found that an AppTest UI test file sorting before
  test_core.py breaks one monkeypatch-based test (app.py reloads nepse modules); named the new UI test file to sort after.
- Tests 458 -> 503, all pass; Phase 5 tests repeated 3x. Scratch databases: the agent ran as a separate process with
  Streamlit closed (trigger + paper fill), Automation renders in both languages, headless server OK.

## Dec 1 - Phase 6 (final audit, no new features)
- Read-only audit: the installed "NEPSE Conditional Orders" task matches the generated command (Desktop pythonw, script,
  working directory, absolute --db, 5-minute no-end trigger, IgnoreNew, 10 min limit; LastTaskResult 0, 0 missed runs;
  heartbeat "outside hours"). Alerts / Weekly Review still run the Downloads copy; both databases hold the same 13
  transactions (Downloads has only extra snapshots), so migration needs no data merge.
- Fixed: pandas FutureWarning in alerts.same_as_saved (numbers before filling blanks; identical values, test added).
- Test-order dependency, real causes: (1) the UI wrapper stubbed `ai.find_api_key` in the pytest process and nothing
  restored it; (2) tests that let app.py reload the nepse modules left reloaded copies behind, so later monkeypatches
  hit a different copy (reversed order: 9 failures). Fixed in tests only: the shared fixture restores the stub and a new
  `tests/conftest.py` restores the original modules and package attributes after every test.
- Automation status: "Last completed check" vs new "Last successful price download" (a check on saved prices after a
  failed download is not a download).
- Added tests/test_end_to_end.py (6 tests, whole workflow; hand checks: buy 10 @ 398 -> cash 95,980.07; sell-all 10 @ 480
  -> fees 43.00, gain 737.07, CGT 36.85, cash 1,00,700.22; TMS preview 50 x 180 -> charges 58.75). Two of my own first
  assertions were wrong (last download is yesterday's, not none; the TMS notice was capped into the summary) - the code
  was right.
- Prepared (not executed) the task migration, Weekly Review fixed at Saturday 03:15 UTC (= 09:00 NPT) via a UTC one-time
  start repeating every 7 days (checked in memory: stored ...T03:15:00Z, P7D).
- Tests 503 -> 509; pass in normal, reversed and shuffled file order.

## Finalization (1 Dec 2026)
- Backed up the Desktop database (SQLite backup API, verified) and exported the three task definitions to XML.
- Moved "NEPSE Portfolio Alerts" and "NEPSE Weekly Review" to the Desktop project and database; nothing was lost (both
  databases held the same transactions, alerts, alert settings and weekly record). As registered, the weekly trigger is
  stored with its UTC offset (`...T22:15:00-05:00`) rather than `Z` - the same absolute instant as 03:15 UTC.
  Alerts starts 2.5 minutes off the agent's cycle so both rarely write at once.
- Live session: the agent's first real checks downloaded prices but the source still reported the previous market date,
  so nothing triggered (as designed).
- Removed Python / pytest caches. No code changes; tests not rerun.
