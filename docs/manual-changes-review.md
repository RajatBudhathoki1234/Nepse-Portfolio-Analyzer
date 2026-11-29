# Review of the manual changes (28 Nov 2026)

Branch `review/manual-changes` (from `main` at `a7a1c06`). Your hand edits are committed unchanged
as `631432b`; my fixes and tests are separate commits on top. Nothing was pushed.

## 1. What you changed

| File | Change |
|---|---|
| `nepse/tax.py` | Long term now starts on the purchase date's anniversary (`long_term_from`, `is_long_term(buy, sell)`, `holding_days`). It used to be "more than 365 days". CGT is now worked out **per purchase lot** (`lot_cgt`). Rates can come from Settings (`check_rates`, `rates_from_settings`, `SETTING_KEYS`, `MAX_RATE`). Removed: `estimate_cgt`, `LONG_TERM_AFTER_DAYS`. |
| `nepse/portfolio.py` | `compute_positions(tx, rates)` records one `sale_lots` row per lot sold (dates, days held, term, rate, taxable profit, CGT). Realized rows gain `net_proceeds`, `net_realized_pl`, `net_pct`, `tx_id`, `sell_amount`, `sell_fees`. `summarize` adds `total_pl_after_est_cgt`. |
| `nepse/breakdown.py` (new) | Itemised BUY/SELL lines and step-by-step formulas built from the FIFO results, plus `split_fees` and `for_transaction`. |
| `nepse/insights.py` | `trade_preview` takes `rates` and returns `sale_net_pl` and a `breakdown`. `position_detail` counts days to long term from the anniversary. |
| `app.py` | `_load_state` uses the Settings rates. The Dashboard P/L card shows "After est. CGT". Transactions has a preview breakdown, Est. CGT / Net columns, and a breakdown card for the selected row. Holdings has Net P/L / Net % columns. Settings has a new CGT-rates card with a reset button. |
| `nepse/reports.py` | The report adds an after-tax total and Est. CGT / Net P/L columns for each sale. |
| `nepse/ai.py` | The prompt explains the before-tax and after-tax figures. The payload adds `estimated_cgt_by_symbol`. |
| `nepse/i18n_ne.py` | 70 new Nepali strings. |
| `tests/test_core.py` | 6 new tests and 2 updated for the anniversary rule. |

## 2. What works ✅

- **Hand checks match:**
  - Demo UPPER sale: 9,000 − 55 = 8,945 − 7,835 = **+1,110**, CGT 7.5% = **83.25**, net **+1,026.75**, return **13.10%**.
  - Preview of selling 120 NABIL @ 600 on 2026-11-27. The sale takes 100 from lot 1, the 10 bonus shares, and 10 from lot 3. Cost is 52,230 + 0 + 5,022 = 57,252. Fees are 237.60 + 10.80 + 25 = 273.40, leaving 71,726.60, so profit is **14,474.60**. CGT by lot: 7,542.17 × 5% = 377.11, 5,977.22 × 5% = 298.86, 955.22 × 7.5% = 71.64. Total **747.61**, net **13,726.99**, return **23.98%**.
  - Anniversary rule: selling on 2026-01-12 a lot bought on 2025-01-12 is long term (5%). Selling on 2026-01-11 is short term (7.5%).
- Fees are counted once and CGT is subtracted only in the net figures. Headline P/L is still before tax.
- Every new string goes through `T()` and has a Nepali entry. Gains and losses carry +/−. No new Claude calls. The code uses the existing `card()`, `card_head()`, `table()`, `styled_table()` and `npr()` helpers.
- Every caller of the removed `estimate_cgt` / `LONG_TERM_AFTER_DAYS` and the changed `is_long_term` / `compute_positions` was updated. Nothing else uses them.
- **App:** The pages you changed (Dashboard, Transactions, Holdings, Settings, Reports, AI insights) open with no exception or warning in English and Nepali. I also tried a SELL, a loss sale, an oversell (blocked), typed fees, a BUY, no price, no symbol, selecting BUY/SELL/BONUS/DIVIDEND rows, and changing and resetting the rates. The server log has no errors.
- **Browser** (headless Chrome, scratch copy of the demo database): Transactions, Holdings, Settings, Dashboard and the SELL preview, in dark and light, at 1440 and 390 px (20 captures). No horizontal overflow and no exceptions.

## 3. Bugs found and fixed 🔧

| Commit | File | What was wrong | Change |
|---|---|---|---|
| `ab499f5` | `app.py` `_reset_cgt_rates` | **Use built-in rates** wrote into `st.session_state` while the number inputs also pass `value=`, so every reset logged *"The widget with key … was created with a default value but also had its value set via the Session State API"*. | The callback now drops the widget state, so the inputs are rebuilt from the saved defaults. The test fails on the old code. |
| `64fd0fa` | `app.py` Dashboard | With no downloaded prices and any sale with CGT, the Total P/L card showed "After est. CGT +Rs. 5,437" instead of "Realized + dividends only". That broke the rule "say so on screen when a price is missing". | Added `and not unknown` to the condition. The after-tax figure stays in the help text. |

Tests added: `5bf9d43` (render tests for the breakdowns), `ab499f5`, `64fd0fa`, and a report/payload hand check (`test_report_and_ai_payload_carry_cgt_once_hand_checked`).

## 4. Problems found but not fixed ⚠️

1. **A losing sale can now pay CGT.** Example: sell 120 NABIL @ 400. Profit before tax is **−9,457**, but est. CGT is **199.15**, because the bonus lot (cost Rs. 0) is taxed on its own and the losses on the other lots don't offset it. The old code netted the gains within each holding period and gave **0**. Your docstring says lots are not offset, so I left the maths alone. But it goes against your own Settings text ("never on a loss") and against how brokers work (WACC cost for the whole sale). See question 1.
2. **SQL statements per rerun went from 54 to 62** (AppTest, all 13 pages, three rounds interleaved with the old code). Holdings went from 3 to 7, Transactions from 5 to 7, Settings from 6 to 8. Each `cgt_rates()` call reads two settings, and Holdings calls it twice. Script time 647 → 703 ms (+8.6 %), inside this laptop's ±20 % noise. To fix it, read the rates once per rerun, or return them from the cached `_load_state`. I didn't change it because it's a performance choice, not a bug.
3. **The docs are now out of date.** README ("more than 365 days = long term", "never subtracted from any P/L figure", "P/L is before capital gains tax", 191 tests), VERIFICATION 2a ("≤ 365 days"), ARCHITECTURE, and the CLAUDE.md line for `tax.py` ("never subtracted from P/L"). I didn't edit them because the right wording depends on your answers below.
4. **Small layout points** (not bugs):
   - The new Est. CGT / Net realized P/L columns come after the wide Notes column, so at 1440 px you have to scroll sideways to see them.
   - The breakdown table's numbers are left-aligned, while other tables right-align numbers.
   - The preview metrics round to whole rupees (+Rs. 13,727) and the table below shows paisa (+Rs. 13,726.99).
   - `rate_text()` in `app.py` duplicates `breakdown._rate()`.
   - `show_breakdown` has no formatter for the `units` / `days` line kinds that `Line` documents. That would raise a KeyError if one were ever used.

## 5. Questions ❓

1. **Per-lot CGT without offsetting.** Is it meant that a sale with an overall loss can still show CGT (point 4.1)? Or should gains and losses be netted, either within the sale or within each holding period as before?
2. **Long-term boundary.** You changed it from "more than 365 days" to "on or after the anniversary". So a lot held exactly 365 days (not across a leap day) is now long term. Did you check this against the current Income Tax Act / your broker bills?
3. **"Never subtracted from P/L".** CLAUDE.md and the README say the tax is never subtracted. The new Net P/L, net proceeds and "after est. CGT" figures do subtract it (labelled, and the headline P/L stays before tax). Should I update CLAUDE.md and the README to match?

## 6. Test results

| When | Result |
|---|---|
| Before my fixes (your working copy) | **197 passed**, 0 failed |
| After my fixes | **206 passed**, 0 failed (9 new tests) |

## 7. Please check by hand in the app

- Record a real sale from one of your broker bills and compare the fees, the CGT and the net figure with the bill. The CGT will differ wherever the broker uses WACC.
- Settings → change a CGT rate, then look at Holdings and the Transactions breakdown. Then press **Use built-in rates**.
- Dashboard with **Refresh prices** failing or no prices: the Total P/L card should say "Realized + dividends only".
- The Nepali wording of the new breakdown lines (I checked that they render, not how natural they read).
