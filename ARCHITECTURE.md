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
               ├── nepse/weekly.py      weekly report: returns vs NEPSE, SVG charts, HTML (also scripts/run_weekly_review.py)
               ├── nepse/alerts.py      alert rules, dedupe, locked check run (also used by scripts/run_alerts.py)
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
| `settings` | language, model, risk profile, auto-download, alert rules (`alerts_config` JSON), alert schedule (`alerts_schedule_npt`) |
| `alerts` | one row per alert event: rule, severity, symbol, computed figures (JSON), status, resolved time. A partial unique index on `dedupe_key WHERE resolved_at IS NULL` makes duplicates impossible |
| `alert_targets` | your upper / lower target price per symbol |
| `alert_runs` | every alert check: trigger (manual / scheduled / script), status, new and cleared alerts, message |
| `weekly_reports` | one row per reporting week: period, status, file path, AI used, JSON snapshot of the figures (next report compares with it) |
| `report_runs` | every weekly-report run: trigger, status (ok / partial / failed / skipped), week, message |
| `job_locks` | one row per running job (the weekly report), so two runs never overlap |
| `alert_lock` | one row while a check runs (stops overlapping runs across processes) |
| `trade_instructions` | conditional trading instructions (Phase 1: records only): id `TI-XXXXXXXX`, status draft / active / paused / cancelled / expired, symbol, side, `qty_mode` fixed / all (all = quantity NULL, decided at any future execution), operator `<=` / `>=`, target price, start / expiry (Nepal dates), typed text, Claude's raw extraction, `version` (+1 per edit), the confirmed version and summary. CHECKs: non-draft rows must be complete; "all" only for sells. Triggers: cancelled / expired rows cannot change; rows are never deleted |
| `instruction_events` | append-only audit trail (UPDATE / DELETE refused by triggers): created, edited, confirmed, paused, resumed, cancelled, expired, triggered; from / to status, actor (user / system), JSON details, Nepal-time timestamp |
| `instruction_triggers` | Phase 2: one row per met condition - instruction id + confirmed version (UNIQUE: never twice), the confirmed terms, LTP, the **market date the source reports**, the source, the **download time** (kept apart), detection time (Nepal), simulated / conflict flags, notified. Never deleted. A trigger is not an order |
| `instruction_monitor` | Phase 2: latest check per instruction - state, reason, last price / market date / download time, baseline (first fresh price after confirmation, for the progress bar) |
| `monitor_runs` | Phase 2: every condition check (manual / script / scheduled / demo; ok / failed / skipped), counts, market date, source, message |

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

## Portfolio alerts and unattended runs

```
 Task Scheduler (every 5 min) ─► run_alerts.py --live (only Sun-Thu 11:00-15:45 NPT, your interval) ─┐
                     new alerts ─► Windows notification; open app re-reads the unread count each minute  │
 Portfolio alerts page: Check alerts now ───────────────────────────────────┤
                                                                            ▼
          alerts.run_check(db): lock ─► (optional) price download ─► portfolio_state()
          ─► risk.assess + saved news sentiment ─► evaluate() (pure rules) ─► add_alert() (dedupe)
          ─► resolve_alerts() for cleared conditions ─► alert_runs log ─► unlock
```

- **Events** (price move, portfolio fall, news article) carry the market date or article id in their
  dedupe key, so each is stored once. **Conditions** (concentration, risk score, target reached, stale or
  missing prices) stay one alert while they last, get `resolved_at` when a check no longer finds them, and
  may fire again later. A rule that could not be checked (e.g. no prices) never resolves its alerts.
- `evaluate()` is a pure function over the same `valued` frame the pages use, so every alert figure is
  the app's own figure. No Claude call; news alerts read only saved classifications.
- Configured vs active schedule: the time saved in Settings is *configured*; the page asks
  `schtasks /Query` (at most once a minute) to show whether the task is really *active*.

### Harness engineering: Layer 6 (unattended operation)

The earlier layers keep the agent and the app honest while someone is watching: standing orders
(CLAUDE.md), deterministic Python for every number, validated AI output, tests after every change. This
feature adds what is needed once **nobody is watching**:

| Need when unattended | How the alert system meets it |
|---|---|
| Runs on its own, on a defined trigger | Task Scheduler entry generated from Nepal time; `--scheduled` guard (only after the close, once per session) |
| Cannot run twice at once | cross-process lock in SQLite, stale-lock takeover |
| Failures are visible later, not lost | every run logged with status and message in `alert_runs`; last successful check on the page |
| Degrades instead of crashing | price download failure → saved prices + note; news failure → price rules still run; any error → `failed` row, lock released, data untouched |
| Same input → same output, no repeated noise | pure rules, fixed thresholds, dedupe index |
| Bounded cost and authority | no Claude calls, no trades, read-only on transactions |
| Honest status | configured schedule shown separately from the schedule Windows really has |

## Weekly portfolio report

```
 Task Scheduler (Sat 09:00 NPT) or Generate report now
   ─► weekly.run_weekly: job lock ─► download latest prices + 120 days of daily closes (holdings + NEPSE index)
   ─► build(): FIFO state, value_history (saved closes only), cash-flow adjusted weekly return, NEPSE return on the
      SAME dates, risk.assess, saved alerts, saved news tone ─► facts
   ─► (optional) ONE Claude call on the formatted facts, cached by their hash; any number not in the facts → dropped
   ─► render_html(): inline CSS + inline SVG charts, every text escaped ─► data/reports/weekly_portfolio_<end>.html
   ─► weekly_reports (metrics snapshot) + report_runs (log) ─► unlock
```

- Weekly return: chained daily (V_t + dividends − net money put in) / V_(t−1); P/L = V_end − V_start − net money in + dividends.
- Period: the latest day for which the portfolio AND the index have a saved close, and the last such day ≥ 7 days earlier.
  The benchmark is only reported when the index has a close on both exact dates.
- Status `partial` = report saved, but something was missing (download failed, no benchmark, AI unavailable or rejected).

### Layer 6 for the weekly report: context, tools, output, verification, memory

| Part | In this workflow |
|---|---|
| Context | the facts dict - only figures Python computed from saved data, formatted as the report shows them; news text is quoted data, never instructions |
| Tools | the existing modules (portfolio, history, risk, alerts, news, market) plus MeroLagani's index history; no new package (charts are hand-built SVG) |
| Output | one self-contained, escaped HTML file per week with a fixed structure, and a rule-based summary that exists with or without AI |
| Verification | numbers in Claude's text checked against the facts (else dropped), truncated replies dropped, 20 tests with hand-checked returns, report opened in a real browser |
| Memory | `weekly_reports` keeps each week's metrics so the next report shows changes; `ai_cache` stops a repeat API call; `report_runs` records every run |

## Conditional trading instructions (Trading agent, Phase 1)

Phase 1 only **creates and manages** instructions such as "Buy 100 NABIL if the price reaches Rs. 400
between 10 Nov and 30 Dec 2026". Nothing monitors prices, nothing is scheduled, no broker / TMS is
contacted and no order exists. "Active" means "confirmed by the user", nothing more - the page says so.

```
text ──► Claude (parse_instructions: JSON schema, fields only, no advice, no prices)
            │ raw item kept for audit
            ▼
     Python normalize() ─ types, ranges, real dates, malformed output → None + error (never raises)
     Python reconcile_operator() ─ direction kept only if the user's own words state exactly it;
                                   "reaches / hits / at" → unclear → user must choose
     Python text_checks() ─ quantity / price must appear in the text; symbol in text; no year; BS date
            ▼
     create_draft()  ──► trade_instructions (draft) + instruction_events(created)
            ▼
     review form ─ validate(): errors block; warnings (holdings, saved-price checks, duplicates,
                   conflicts, long window, past start) must each be ticked; summary sentence shown
            ▼
     confirm() re-checks everything ──► active (+ confirmed summary / version, event)
     pause ⇄ resume · reopen_for_edit / save_edits → draft (version +1, re-confirm) · cancel (final)
     expire_due(): active / paused past expiry → expired (actor system) · copy_as_new: fresh draft
```

- **Status rules** live in `trading_agent.TRANSITIONS`; every change is a compare-and-set UPDATE plus an
  event row in one SQLite transaction. The database refuses changes to cancelled / expired rows and
  edits / deletes of the audit trail even if code bypasses the module.
- **Conflicts**: other draft / active / paused instructions for the same stock with overlapping dates:
  exact duplicate, same side (could both apply), opposite side whose price ranges can both be true
  (`BUY <= 400` + `SELL >= 350`); a bracket (`BUY <= 400`, `SELL >= 600`) is not a conflict. Open fixed
  sells adding up to more than the current holding are flagged.
- **Time**: `NPT_TZ` = UTC+05:45 (Nepal has no daylight saving); dates are Nepal calendar dates, expiry
  inclusive, timestamps stored with `+05:45`.
- **Built for later phases, not implemented**: a monitor would read `active` rows and act on
  `(id, confirmed_version)`, so an edited instruction can never fire on terms the user did not confirm;
  "sell all" is resolved from holdings at that moment; paper trading, risk limits and an authorised
  broker connection would get their own tables keyed by instruction id. Claude would stay out of that loop.

## Condition monitoring (Trading agent, Phase 2)

Deterministic Python (`nepse/monitor.py`), no Claude call, no broker, no order. It reuses the app's price
snapshots (ShareSansar, MeroLagani backup), the alerts module's download / unchanged-download check, job
lock and Windows notification, and Phase 1's `expire_due()`.

```
run_check(db, trigger)        manual button · scripts/run_conditional_orders.py (--live: Sun-Thu 11:00-15:45 NPT)
  job lock "conditional_orders" (else: skipped, logged)
  [download prices]  -> price_snapshots (unchanged downloads not re-saved)
  expire_due(today in Nepal)  -> active / paused past expiry -> expired
  for each ACTIVE row whose version == confirmed_version:
      assess(): before start -> scheduled · stale / missing data -> waiting (reason) · met / not met
      instruction_monitor upsert (baseline = first fresh price after confirmation)
  buy and sell met for one symbol in the same check -> both flagged conflict
  db.record_trigger(): UPDATE ... WHERE status='active' AND version=confirmed_version  +  INSERT trigger
                       (UNIQUE instruction+version)  +  audit event 'triggered' (actor system) - one transaction
  monitor_runs: counts, market date, source, message (failures recorded, lock always released)
```

**Fresh price** (otherwise nothing can trigger, and the reason is shown):
- the source reports a market date (`market_as_of`); the download time is never used as a market date;
- it is the latest scheduled NEPSE session in Nepal time (Sun-Thu, opened at 11:00). Public holidays are
  unknown, so on a holiday the data counts as stale - the safe direction;
- downloaded after that session opened; during trading hours at most 20 minutes old;
- downloaded after the user confirmed the instruction; its market date inside start..expiry.

Seen on 30 Nov 2026: a download at 12:55 NPT (Monday, in session) whose source still said 27 Nov - such a
price is refused.

**Simulation and demo**: `simulate()` copies the database into memory, adds prices labelled
`Simulated (demo)` and runs the same check at a chosen Nepal date/time - the real file is untouched (tested
table by table). `build_demo()` / `--demo` writes a separate `data/conditional_demo.db` (it refuses the real
database) and replays: watching, a buy met, no second trigger, a buy+sell conflict, an expiry, stale data
blocking, a fresh trigger, and a future-year "sell all".

**Scheduling**: the script never creates or edits a Windows task. `--print-schedule` prints a command for a
separate task, "NEPSE Conditional Orders", pointing at this project folder; the alerts tasks of the
original Downloads copy are not touched.

**Upgrade**: Phase 1 databases are rebuilt in place on open (after a `.bak` copy), because SQLite cannot
change a CHECK constraint; every row and event keeps its id (tested with a Phase 1-shaped file).

**Phase 3 boundary**: a trigger is evidence, not an order. Phase 3 (below) executes only AUTHORIZED,
non-conflicting triggers, in a virtual account.

## Paper trading (Trading agent, Phase 3)

Deterministic Python (`nepse/paper.py`), no Claude, no broker, virtual money only. The real `transactions`
table is never read or written by it (tested byte-for-byte; a source check forbids it).

```
monitor.run_check()  ->  new triggers of THIS run  ->  paper.process(db, triggers, now)   (never raises)
  keep only triggers whose (instruction, version) has an un-revoked paper_authorizations row
  order: sells first, then trigger id;  job lock "paper_trading" (else each is refused 'busy')
  per trigger, ONE BEGIN IMMEDIATE transaction:
     already an order for this trigger? -> 'duplicate' (UNIQUE trigger_id also enforces it)
     _decide(): enabled? emergency stop? trigger after authorization and <= 30 min old? instruction still the
       triggered confirmed version? conflict? FRESH price again (monitor.freshness) and condition still met?
       virtual holdings (sell / sell all), daily realized loss (buys only), max order value, daily traded value,
       cash (amount + fees), allocation per stock after the buy
     INSERT paper_orders (filled / rejected + reason code and params, trigger evidence)
     filled: INSERT paper_transactions, UPDATE cash (compare-and-set), upsert paper_holdings
     INSERT paper_events
  exception -> rollback, then a separate 'failed' order with the error (never retried)
```

**Money**: `fees.trade_fees()` on units x the fresh LTP (labelled a simulated fill, not a broker fill);
sells use `portfolio.compute_positions()` on the virtual ledger for FIFO cost and the per-sale CGT estimate
(sale-date rate period or the Settings override). Buy: cash -= amount + fees. Sell: cash += amount - fees -
est. CGT. Cash settles immediately (no T+2). Unrealized P/L (priced holdings) is shown apart from realized P/L.

| Table | Purpose |
|---|---|
| `paper_accounts` | one `open` account (partial UNIQUE index); capital, cash (CHECK >= 0), enabled (default 0), halted, 4 limits; closed on reset, never deleted, a closed row cannot change |
| `paper_authorizations` | explicit opt-in per (instruction, confirmed version); revocable |
| `paper_orders` | one decision per trigger (UNIQUE trigger_id), status, reason, fill and fee/CGT figures, trigger evidence; append-only |
| `paper_transactions` | virtual ledger, one row per fill; append-only |
| `paper_holdings` | units + FIFO cost per symbol, updated in the fill's transaction |
| `paper_events` | execution log + every setting change; append-only |

An existing database is backed up (`.bak`) once, before these tables are first created. `simulate()` also
shows paper outcomes on its in-memory copy; `build_demo()` / `--paper-demo` writes `data/paper_demo.db`.

## Manual TMS order preparation (Trading agent, Phase 4)

**Regulatory basis (researched 30 Nov 2026):** no officially authorized retail trading API for NEPSE TMS was
found; in Aug 2026 SEBON directed NEPSE to identify and block orders placed through AI / automated tools in TMS
([Arthasarokar](https://english.arthasarokar.com/2026/08/securities-board-of-nepal-sebon-directs-nepse-to-improve-system-stop-ai-transactions-2.html),
[ABC News Nepal](https://abcnepal.tv/posts/326679)); API work is only planned for intraday trading (Oct 2026,
[Clickmandu](https://english.clickmandu.com/2026/10/11984/)). So `nepse/tms.py` never automates TMS: no login,
typing, clicking, page reading or submission, and no password / OTP / CAPTCHA / cookie / token is ever handled.

```
Open TMS          webbrowser.open(approved URL)  - https, host == / under nepsetms.com.np, port 443, no user:pass
Check website     one anonymous GET (no cookies), redirects followed only inside the approved domains
                  -> tms_connection_checks: reachable / http_error / timeout / unreachable / tls_error / blocked
Login status      SELF-REPORTED by the user (settings), counts as unknown on a new Nepal day
Prepare (button)  Phase 2 trigger of the CURRENT session, not simulated, no preview yet (UNIQUE trigger_id)
                  evaluate(): emergency stop, confirmed version, conflict flag, open opposite preview, fresh price
                  (monitor.freshness) of the trigger's session, condition still met, whole quantity, sells <= RECORDED
                  holding; fees.trade_fees(qty x limit) -> tms_preparations 'prepared' + tms_events (one transaction)
Confirm review    every checklist item ticked + evaluate() AGAIN now (+ quantity unchanged) -> 'reviewed'
Copy details      plain text (st.code copy button) for a reviewed, non-demo preview
Mark entered      the USER's statement, optional order number = a note; 'entered' is final, never "submitted"
Expiry            when a newer NEPSE session has opened than the preview's price
```

| Table | Purpose |
|---|---|
| `tms_preparations` | one preview per trigger (UNIQUE), instruction id + version, gateway (`manual`), demo flag, figures, checks JSON, status; never deleted; final statuses cannot change; CHECK: a demo preview can never be `entered` |
| `tms_events` | append-only audit trail (preparation, refusals with reasons, re-check failures, stop, address, opens, login reports) |
| `tms_connection_checks` | reachability results only (state, HTTP code, host) |

**Separation:** the module never reads or writes `transactions` or any `paper_*` table; a paper fill never
creates a preview; simulated prices are refused outside the demo database (`tms_demo` setting, `--tms-demo`).

**Future authorized broker API:** `GATEWAYS` holds `ManualGateway` (`can_submit = False`). An official API would
add a gateway (submit, fetch status with broker evidence), a `gateway` CHECK value and a broker-confirmed status
fed only by that evidence. Triggers, validation, previews, review and audit stay unchanged.

## Background agent (Phase 5)

```
Task Scheduler (every 5 min, one-time start + indefinite repetition: no local-midnight / DST reset; IgnoreNew; 10 min limit)
  pythonw.exe <project>\scripts\run_conditional_orders.py --live --db <project>\data\portfolio.db
    agent.preflight()  sqlite only       missing / Downloads / demo -> refuse (exit 1)
                                          heartbeat -> settings.agent_heartbeat (state, Nepal time, pid)
                                          paused / outside Sun-Thu 11:00-15:45 NPT / closure date -> exit 0
    agent.run_live()                      job lock 'agent_live' (recover_lock: owner PID dead or not Python, > 60 s)
                                          recover 'conditional_orders' + 'paper_trading' locks the same way
                                          mark_interrupted: 'running' checks whose lock is free -> 'interrupted'
                                          monitor.due_for_live_run (interval; interrupted/skipped runs ignored)
                                          download: 3 attempts (10 s, 30 s); then saved prices (stale -> no trigger)
                                          monitor.run_check('scheduled', allow_simulated=False)  (+2 retries if locked)
                                            -> expiry, freshness, triggers, paper.process (authorized, same run only)
                                          failure streak (3) -> one notice; recovery closes an unsent notice
                                          collect(): trigger / paper / TMS-ready / expired since the first run (24 h)
                                          deliver(): priority order, <= 3 per run + summary, retry once after 10 min
```

| Table / setting | Purpose |
|---|---|
| `agent_notifications` | one row per event key (UNIQUE): kind, status pending / sending / sent / failed / suppressed, attempts, the exact title and body, detail; never deleted |
| `agent_events` | append-only: lock recoveries, interrupted runs, pause, closure-date changes, agent errors |
| settings `agent_heartbeat`, `agent_paused`, `agent_closed_dates`, `agent_notify_details`, `agent_failures`, `agent_notify_since`, `database_kind` | heartbeat, master pause, closure dates, private notifications, failure streak, first-run watermark, demo marker |

**Evidence, never assumed:** Automation shows the scheduled task (read-only `schtasks /Query`: installed, enabled, whether
its command runs this project's script AND database), the heartbeat (recent = 0-12 min old; a future-dated heartbeat is
not evidence), the last attempted / successful checks, the expected next check, whether the agent lock's owner process
is alive right now, the market status *from the schedule* separately from *confirmed by data* (today's market date
received from a non-simulated source), and the paper and TMS emergency stops separately.

**Data safety:** simulated prices only count in demo runs; closure dates only skip runs; after sleep or shutdown nothing
is caught up; secrets are scrubbed (`agent.scrub`) from every log line, including download errors.

**Final task configuration (1 Dec 2026):** all three tasks run this Desktop project's `pythonw.exe` scripts with the
project as working directory and an absolute `--db` to `data\portfolio.db`. "NEPSE Conditional Orders" and "NEPSE
Portfolio Alerts" repeat every 5 minutes from a one-time start with no end (Alerts offset by 2.5 minutes); "NEPSE Weekly
Review" starts at an absolute instant (Saturday 03:15 UTC = 09:00 Nepal time) repeating every 7 days, so the computer's
US daylight saving no longer shifts it. The Downloads copy is no longer used by any task.

**Always-on future:** the same `--live` command from cron / a systemd timer on an always-on host; server database if
several writers; push / e-mail notifications.

## Testing and demo

`tests/` (509 tests; `tests/test_end_to_end.py` = the whole workflow; `tests/conftest.py` keeps the suite order-independent; see VERIFICATION.md; `tests/test_alerts.py` covers alerts, `tests/test_weekly.py` the weekly report,
`tests/test_trading_agent.py` + `tests/test_trading_agent_ui.py` the trading instructions,
`tests/test_monitor.py` + `tests/test_monitor_ui.py` condition monitoring, `tests/test_paper.py` +
`tests/test_paper_ui.py` paper trading and the header freshness badge, `tests/test_tms.py` + `tests/test_tms_ui.py`
manual TMS order preparation with mocked network and browser, `tests/test_agent.py` +
`tests/test_trading_agent_automation_ui.py` the background agent). `scripts/make_demo_db.py` builds an isolated
`data/demo.db` from the sample trades plus previously downloaded market data; run it with
`NEPSE_DB_PATH=data/demo.db`.

## Six phases at a glance (what Claude does vs. what Python does)

| Phase | Module | Claude | Deterministic Python | Automatic? |
|---|---|---|---|---|
| 1 Instructions | `trading_agent.py` | reads the sentence into fields (untrusted) | validates every field, never guesses the direction, duplicates/conflicts, audited status changes | no - you confirm |
| 2 Monitoring | `monitor.py` | none | freshness (source market date = latest session), triggers once per confirmed version, conflicts | yes |
| 3 Paper trading | `paper.py` | none | authorization per version, risk limits, fees/FIFO/CGT reused, atomic fills, emergency stop | yes, virtual money |
| 4 TMS preparation | `tms.py` | none | approved address, reachability vs self-reported login, previews re-checked before review | no - you enter orders in TMS |
| 5 Background agent | `agent.py` | none | Nepal-time window, retries, PID-checked recovery, notifications, evidence-only status | yes (Task Scheduler) |
| 6 Audit | tests + docs | none | end-to-end tests, order-independent suite, FutureWarning fix, check vs download status | - |

Claude never sees prices to act on, never calculates money and is never called by the background agent.
Future (not implemented): authorized broker API execution through a new `tms.GATEWAYS` entry.

## Trading agent: automatic, manual and future (capability boundaries)

| Capability | Status | Who acts | Money |
|---|---|---|---|
| Read a sentence into fields (Phase 1) | Implemented | Claude reads; Python validates every field; **you confirm** | none |
| Watch confirmed instructions, detect conditions (Phase 2) | Implemented, automatic | Python only (fresh prices only) | none |
| **Automatic paper trading** (Phase 3) | Implemented, automatic | Python, only for instruction versions **you authorized**, only when paper trading is on and its emergency stop is off | **virtual** |
| **Manual TMS order preparation** (Phase 4) | Implemented, manual | Python prepares and re-checks a preview; **you** enter and submit the order in TMS yourself | real, entered by you |
| Background agent every 5 minutes (Phase 5) | Implemented, automatic | Windows Task Scheduler + Python; no Claude, never TMS | virtual only |
| **Authorized real-money trading via a broker API** | **Not implemented (future)** | would need an officially authorized broker API (none exists for retail NEPSE TMS, checked 30 Nov 2026) - the `gateway` seam in `nepse/tms.py` is where it would plug in | - |
