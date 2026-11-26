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
