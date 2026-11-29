"""Portfolio summary report (Markdown) and CSV exports, built only from computed figures.

No AI is used here and nothing is estimated: holdings without a downloaded price show "—" and
are listed as excluded, exactly as on screen.
"""
from __future__ import annotations

import pandas as pd

from nepse.ai import DISCLAIMER
from nepse.formatting import fmt_units, npr, pct


def _fmt(v, kind: str) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return "—"
    return {"rs": lambda x: npr(x), "rs2": lambda x: npr(x, 2), "signed": lambda x: npr(x, sign=True),
            "pct": lambda x: pct(x), "w": lambda x: pct(x, sign=False), "u": fmt_units}[kind](v)


def portfolio_report(summary: dict, valued: pd.DataFrame, realized: pd.DataFrame, assessment: dict,
                     data_info: dict, generated_at: str = "") -> str:
    L = ["# Portfolio report", ""]
    if generated_at:
        L.append(f"Generated: {generated_at}")
    L += ["", "## Prices used",
          f"- Source: {data_info.get('source', 'no prices downloaded')}",
          f"- Market date reported by source: {data_info.get('market_date_reported_by_source') or 'not shown'}",
          f"- Downloaded: {data_info.get('downloaded_at', '—')}"]
    if data_info.get("is_stale"):
        L.append("- **Prices are more than 4 days old.**")
    if summary.get("unpriced_symbols"):
        L.append(f"- Excluded from value and P/L (no downloaded price): {', '.join(summary['unpriced_symbols'])}")
    s = summary
    L += ["", "## Summary", "", "| Measure | Value |", "|---|---|",
          f"| Market value (priced holdings) | {_fmt(s['market_value'], 'rs')} |",
          f"| Invested in current holdings | {_fmt(s['invested_cost'], 'rs')} |",
          f"| Unrealized P/L | {_fmt(s['unrealized_pl'], 'signed')} ({_fmt(s['unrealized_pct'], 'pct')}) |",
          f"| Realized P/L | {_fmt(s['realized_pl'], 'signed')} |",
          f"| Dividends received | {_fmt(s['dividends_received'], 'rs')} |",
          f"| Total P/L (after fees, before tax) | {_fmt(s['total_pl'], 'signed')} |",
          f"| Estimated capital gains tax (estimate) | {_fmt(s['estimated_cgt'], 'rs')} |",
          f"| Total P/L after estimated tax | {_fmt(s.get('total_pl_after_est_cgt', s['total_pl'] - s['estimated_cgt']), 'signed')} |",
          f"| Change since previous close | {_fmt(s['day_change'], 'signed')} |"]
    L += ["", "## Holdings", "", "| Symbol | Sector | Units | Avg cost | LTP | Value | Unrealized P/L | Return | Weight |",
          "|---|---|---|---|---|---|---|---|---|"]
    if valued is not None and not valued.empty:
        for r in valued.sort_values("market_value", ascending=False, na_position="last").itertuples():
            L.append(f"| {r.symbol} | {r.sector} | {_fmt(r.units, 'u')} | {_fmt(r.avg_cost, 'rs2')} | {_fmt(r.ltp, 'rs2')} "
                     f"| {_fmt(r.market_value, 'rs')} | {_fmt(r.unrealized_pl, 'signed')} | {_fmt(r.unrealized_pct, 'pct')} "
                     f"| {_fmt(r.weight_pct, 'w')} |")
    if realized is not None and not realized.empty:
        L += ["", "## Realized sales", "",
              "| Date | Symbol | Units | Proceeds after fees | Cost | P/L before tax | Est. CGT | Net P/L |",
              "|---|---|---|---|---|---|---|---|"]
        for r in realized.itertuples():
            cgt = getattr(r, "est_cgt", None)
            net = getattr(r, "net_realized_pl", None)
            L.append(f"| {r.date} | {r.symbol} | {_fmt(r.units, 'u')} | {_fmt(r.proceeds, 'rs')} "
                     f"| {_fmt(r.cost_basis, 'rs')} | {_fmt(r.realized_pl, 'signed')} | {_fmt(cgt, 'rs')} "
                     f"| {_fmt(net, 'signed')} |")
    L += ["", "## Rule-based risk check",
          f"Score: **{assessment.get('score') if assessment.get('score') is not None else '—'}/100 "
          f"({assessment.get('level', 'Unknown')})**", ""]
    L += [f"- {f}" for f in assessment.get("flags", [])] or ["- No rule-based risk flags."]
    L += ["", "## Notes", "- P/L figures include trade fees (broker commission, SEBON fee, DP charge) once. "
          "Capital gains tax is estimated per sale: its lots are split by holding period (365 days or less / "
          "more than 365 days), their gains and losses are netted (a sale with an overall loss pays nothing), "
          "and the rates are those of the sale date's period (verify them). It is subtracted only in the "
          "after-tax lines; your broker's figure may differ.",
          "- Prices come only from the downloaded source; nothing is estimated.", "", f"*{DISCLAIMER}*", ""]
    return "\n".join(L)
