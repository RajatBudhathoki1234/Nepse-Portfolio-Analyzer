"""Risk & rebalancing advisor: profile limits, a transparent risk score, rule-based HYPOTHETICAL
rebalancing strategies, whole-unit trade quantities and fee estimates.

Everything numeric is Python. Claude only explains (explain); it never sets weights or quantities.
Strategies only reweight holdings the user already owns - no new stocks are ever suggested.
No trade is ever placed. Holdings without a downloaded price are left out and listed.

Not included: capital gains tax on hypothetical sales (see CGT_NOTE).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import pandas as pd

from nepse import ai, fees, risk
from nepse.formatting import npr, pct

EPS = 1e-6
WEIGHT_TOLERANCE = 0.1          # targets must add up to 100% +/- this
UNASSIGNED = "Unassigned"       # stocks without a sector are not grouped into one fake sector

# !! VERIFY !! NEPSE secondary-market orders are normally for at least 10 units; smaller
# quantities go through the odd-lot facility. Check the current rule with your broker.
MIN_LOT_UNITS = 10
HIGH_FEE_PCT = 2.0              # flag a trade whose fees exceed this share of its amount

LOT_NOTE = (f"NEPSE normally requires orders of at least {MIN_LOT_UNITS} units (smaller quantities use the "
            "odd-lot facility). Check the current rule with your broker.")
CGT_NOTE = ("Capital gains tax on the hypothetical sales is NOT included in these estimates. "
            "Selling at a profit would also incur tax.")
HYPOTHETICAL_NOTE = "Hypothetical illustration only. No trade is placed by this app."

TOLERANCES = ("Low", "Medium", "High")
HORIZONS = ("Under 1 year", "1-3 years", "3-5 years", "5+ years")

# Medium tolerance matches risk.THRESHOLDS so the two pages agree.
_BASE_LIMITS = {
    "Low": {"max_stock_pct": 15.0, "max_sector_pct": 30.0, "min_holdings": 8},
    "Medium": {"max_stock_pct": risk.THRESHOLDS["max_single_stock_pct"],
               "max_sector_pct": risk.THRESHOLDS["max_sector_pct"],
               "min_holdings": risk.THRESHOLDS["min_holdings"]},
    "High": {"max_stock_pct": 35.0, "max_sector_pct": 50.0, "min_holdings": 4},
}
SHORT_HORIZON_TIGHTEN_PCT = 5.0  # "Under 1 year": both caps 5 points tighter (less time to recover)

FIT_POINTS = {"stock_over_cap": 10, "sector_over_cap": 10, "too_few_holdings": 10,
              "short_horizon_high_volatility": 10}
FIT_MAX = {"stock_over_cap": 30, "sector_over_cap": 20}

STRATEGIES = ("cap", "equal", "sector")
STRATEGY_NAMES = {"cap": "Cap to profile limits", "equal": "Equal weight", "sector": "Sector-balanced",
                  "custom": "My own targets"}  # custom = user-edited targets (validate_targets)


def profile_limits(tolerance: str, horizon: str) -> dict:
    if tolerance not in TOLERANCES:
        raise ValueError(f"unknown risk tolerance: {tolerance}")
    if horizon not in HORIZONS:
        raise ValueError(f"unknown horizon: {horizon}")
    lim = dict(_BASE_LIMITS[tolerance])
    if horizon == "Under 1 year":
        lim["max_stock_pct"] -= SHORT_HORIZON_TIGHTEN_PCT
        lim["max_sector_pct"] -= SHORT_HORIZON_TIGHTEN_PCT
    return lim


def priced_holdings(valued: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """(holdings with a price and value > 0, symbols left out because they have no price)."""
    if valued is None or valued.empty:
        return pd.DataFrame(columns=["symbol", "sector", "units", "ltp", "market_value"]), []
    ok = valued["ltp"].notna() & (valued["market_value"].fillna(0) > 0)
    excluded = sorted(valued.loc[valued["ltp"].isna(), "symbol"].tolist())
    return valued[ok].reset_index(drop=True), excluded


def _groups(df: pd.DataFrame) -> pd.Series:
    """Sector used for sector caps; each Unassigned stock is its own group."""
    return pd.Series([f"{UNASSIGNED}:{s}" if sec == UNASSIGNED else sec
                      for s, sec in zip(df["symbol"], df["sector"])], index=df.index)


def weights_pct(df: pd.DataFrame, value_col: str = "market_value") -> pd.Series:
    total = df[value_col].sum()
    return df[value_col] / total * 100 if total else df[value_col] * 0.0


def allocation_metrics(symbols, sectors, w_pct) -> dict:
    """Concentration metrics for any set of weights (reuses risk.concentration)."""
    frame = pd.DataFrame({"symbol": list(symbols), "sector": list(sectors), "market_value": list(w_pct)})
    c = risk.concentration(frame)
    if not c:
        return {}
    keep = ("largest_position", "largest_position_pct", "top_sector", "top_sector_pct",
            "sector_weights_pct", "hhi", "effective_holdings")
    return risk._round({k: c[k] for k in keep})


def breaches(symbols, sectors, w_pct, limits: dict) -> dict:
    """Stocks and sectors above the profile caps (Unassigned stocks are not a sector)."""
    s = pd.Series(list(w_pct), index=list(symbols), dtype=float)
    sec = pd.Series(list(sectors), index=list(symbols))
    stocks = {k: round(float(v), 2) for k, v in s.items() if v > limits["max_stock_pct"] + EPS}
    by_sec = s[sec != UNASSIGNED].groupby(sec[sec != UNASSIGNED]).sum()
    secs = {k: round(float(v), 2) for k, v in by_sec.items() if v > limits["max_sector_pct"] + EPS}
    return {"stocks_over_cap": stocks, "sectors_over_cap": secs}


# ------------------------------------------------------------ transparent risk score
def risk_score(valued: pd.DataFrame, assessment: dict, tolerance: str, horizon: str) -> dict:
    """Base score = risk.assess (fixed THRESHOLDS); plus profile-fit points, each listed.

    Returns {'base_score', 'profile_points', 'score', 'level', 'components': [...], 'limits'}.
    """
    limits = profile_limits(tolerance, horizon)
    priced, _ = priced_holdings(valued)
    base = assessment.get("score")
    if priced.empty or base is None:
        return {"base_score": None, "profile_points": 0, "score": None, "level": "Unknown",
                "components": [], "limits": limits}
    w = weights_pct(priced)
    b = breaches(priced["symbol"], priced["sector"], w, limits)
    comps = [{"rule": "Rule-based risk flags (fixed thresholds)", "value": base, "limit": None,
              "points": int(base)}]
    pts = min(FIT_POINTS["stock_over_cap"] * len(b["stocks_over_cap"]), FIT_MAX["stock_over_cap"])
    comps.append({"rule": f"Stocks above your {limits['max_stock_pct']:g}% per-stock limit",
                  "value": ", ".join(f"{k} {v:.1f}%" for k, v in b["stocks_over_cap"].items()) or "none",
                  "limit": limits["max_stock_pct"], "points": pts})
    pts = min(FIT_POINTS["sector_over_cap"] * len(b["sectors_over_cap"]), FIT_MAX["sector_over_cap"])
    comps.append({"rule": f"Sectors above your {limits['max_sector_pct']:g}% per-sector limit",
                  "value": ", ".join(f"{k} {v:.1f}%" for k, v in b["sectors_over_cap"].items()) or "none",
                  "limit": limits["max_sector_pct"], "points": pts})
    n = len(priced)
    comps.append({"rule": f"Fewer than {limits['min_holdings']} priced holdings", "value": n,
                  "limit": limits["min_holdings"],
                  "points": FIT_POINTS["too_few_holdings"] if n < limits["min_holdings"] else 0})
    vol = (assessment.get("metrics") or {}).get("annual_volatility_pct")
    short_vol = horizon == "Under 1 year" and vol is not None and vol > risk.THRESHOLDS["high_volatility_pct"]
    comps.append({"rule": f"Horizon under 1 year with volatility above "
                          f"{risk.THRESHOLDS['high_volatility_pct']:g}%",
                  "value": "not enough price history" if vol is None else f"{vol:.1f}%",
                  "limit": risk.THRESHOLDS["high_volatility_pct"],
                  "points": FIT_POINTS["short_horizon_high_volatility"] if short_vol else 0})
    profile_points = sum(c["points"] for c in comps[1:])
    score = min(int(base) + profile_points, 100)
    level = "Low" if score < 25 else "Moderate" if score < 50 else "High"
    return {"base_score": int(base), "profile_points": profile_points, "score": score, "level": level,
            "components": comps, "limits": limits}


# ------------------------------------------------------------ strategies (target weights)
def _cap_weights(w: pd.Series, groups: pd.Series, stock_cap: float, sector_cap: float,
                 max_iter: int = 500) -> tuple[pd.Series, bool]:
    """Trim stocks/sectors above the caps and hand the excess to the rest in proportion to
    their weight. Returns (weights in %, feasible)."""
    w = w.astype(float).copy()
    for _ in range(max_iter):
        excess = 0.0
        over = w > stock_cap
        excess += float((w[over] - stock_cap).sum())
        w[over] = stock_cap
        sec_tot = w.groupby(groups).sum()
        for g, tot in sec_tot.items():
            if not str(g).startswith(UNASSIGNED + ":") and tot > sector_cap + EPS:
                members = groups == g
                excess += float(tot - sector_cap)
                w[members] *= sector_cap / tot
        if excess < EPS:
            return w, True
        sec_tot = w.groupby(groups).sum()
        free = pd.Series([w[i] < stock_cap - EPS and (str(groups[i]).startswith(UNASSIGNED + ":")
                          or sec_tot[groups[i]] < sector_cap - EPS) for i in w.index], index=w.index)
        if not free.any():
            return w / w.sum() * 100, False
        base = w[free] if w[free].sum() > EPS else pd.Series(1.0, index=w[free].index)
        w[free] += excess * base / base.sum()
    return w, False


def strategy_targets(priced: pd.DataFrame, strategy: str, limits: dict) -> tuple[pd.Series, list[str]]:
    """Target weights (%) indexed by symbol, plus notes. Only existing priced holdings."""
    if priced.empty:
        return pd.Series(dtype=float), ["No priced holdings."]
    w = weights_pct(priced)
    w.index = priced["symbol"]
    groups = _groups(priced)
    groups.index = priced["symbol"]
    notes: list[str] = []
    n = len(priced)
    if strategy == "cap":
        out, feasible = _cap_weights(w, groups, limits["max_stock_pct"], limits["max_sector_pct"])
        if not feasible:
            notes.append(f"With only {n} priced holdings in these sectors, the {limits['max_stock_pct']:g}% "
                         f"stock / {limits['max_sector_pct']:g}% sector limits cannot all be met by "
                         "reweighting. Meeting them would need more holdings; this app does not pick stocks.")
    elif strategy == "equal":
        out = pd.Series(100.0 / n, index=w.index)
    elif strategy == "sector":
        n_groups = groups.nunique()
        out = pd.Series(0.0, index=w.index)
        for g in groups.unique():
            m = groups == g
            sub = w[m]
            out[m] = (100.0 / n_groups) * (sub / sub.sum() if sub.sum() > EPS else 1.0 / m.sum())
    else:
        raise ValueError(f"unknown strategy: {strategy}")
    b = breaches(out.index, priced["sector"], out.values, limits)
    if strategy != "cap" and (b["stocks_over_cap"] or b["sectors_over_cap"]):
        notes.append("This strategy still leaves some stocks or sectors above your profile limits.")
    return out, notes


def validate_targets(rows: list[dict], symbols: list[str]) -> tuple[dict[str, float], list[str]]:
    """Check user-edited targets: numbers 0-100, every priced holding once, total 100% +/- 0.1."""
    want = {s.upper() for s in symbols}
    out, errors = {}, []
    for i, r in enumerate(rows or [], 1):
        sym = str(r.get("symbol") or "").strip().upper()
        try:
            v = float(r.get("target_pct"))
        except (TypeError, ValueError):
            errors.append(f"Row {i}: target % for {sym or '(blank)'} is not a number.")
            continue
        if math.isnan(v):
            errors.append(f"Row {i}: target % for {sym or '(blank)'} is missing.")
        elif sym not in want:
            errors.append(f"Row {i}: {sym or '(blank)'} is not one of your priced holdings.")
        elif sym in out:
            errors.append(f"Row {i}: {sym} appears twice.")
        elif not 0 <= v <= 100:
            errors.append(f"Row {i}: {sym} target {v:g}% must be between 0 and 100.")
        else:
            out[sym] = v
    missing = sorted(want - set(out) - {str(r.get('symbol') or '').strip().upper() for r in rows or []})
    if missing:
        errors.append("No target for: " + ", ".join(missing) + ".")
    total = sum(out.values())
    if not errors and abs(total - 100) > WEIGHT_TOLERANCE:
        errors.append(f"Targets add up to {total:.2f}%, not 100%.")
    return out, errors


# ------------------------------------------------------------ trades and fees
@dataclass
class TradePlan:
    trades: pd.DataFrame          # one row per priced holding
    summary: dict
    warnings: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)


def _fee(amount: float) -> fees.FeeBreakdown | None:
    return fees.trade_fees(amount) if amount > 0 else None


def plan_trades(valued: pd.DataFrame, targets: dict[str, float], extra_cash: float = 0.0) -> TradePlan:
    """Whole-unit hypothetical trades to move from current to target weights.

    Sells: round down, never more than units held. Buys: round down, paid from sale proceeds after
    fees plus `extra_cash`; if that is not enough, every buy is scaled down by the same factor and
    then trimmed one unit at a time (largest buy first) until it fits. Never borrows.
    """
    try:
        extra_cash = float(extra_cash or 0)
    except (TypeError, ValueError) as e:
        raise ValueError("extra cash must be a number") from e
    if math.isnan(extra_cash) or extra_cash < 0:
        raise ValueError("extra cash cannot be negative")
    priced, excluded = priced_holdings(valued)
    if priced.empty:
        return TradePlan(pd.DataFrame(), {}, ["No priced holdings."], excluded)
    d = priced[["symbol", "sector", "units", "ltp", "market_value"]].copy()
    d["weight_pct"] = weights_pct(d)
    d["target_pct"] = d["symbol"].map(targets).fillna(0.0)
    total = float(d["market_value"].sum()) + extra_cash
    d["target_value"] = total * d["target_pct"] / 100
    diff = d["target_value"] - d["market_value"]
    raw_units = (diff.abs() / d["ltp"]).apply(lambda x: math.floor(x + EPS))
    d["side"] = ["SELL" if x < -EPS and u > 0 else "BUY" if x > EPS and u > 0 else "—"
                 for x, u in zip(diff, raw_units)]
    held = d["units"].apply(lambda x: math.floor(x + EPS))
    d["trade_units"] = [min(u, h) if s == "SELL" else u if s == "BUY" else 0
                        for s, u, h in zip(d["side"], raw_units, held)]

    def recompute():
        d["amount"] = d["trade_units"] * d["ltp"]
        fb = [_fee(a) for a in d["amount"]]
        d["commission"] = [f.commission if f else 0.0 for f in fb]
        d["sebon_fee"] = [f.sebon_fee if f else 0.0 for f in fb]
        d["dp_charge"] = [f.dp_charge if f else 0.0 for f in fb]
        d["fees"] = [f.total if f else 0.0 for f in fb]
        sells, buys = d["side"] == "SELL", d["side"] == "BUY"
        available = extra_cash + float((d.loc[sells, "amount"] - d.loc[sells, "fees"]).sum())
        needed = float((d.loc[buys, "amount"] + d.loc[buys, "fees"]).sum())
        return available, needed

    available, needed = recompute()
    warnings: list[str] = []
    if needed > available + EPS:
        warnings.append(f"Buys would cost {npr(needed, 2)} but only {npr(available, 2)} is available "
                        "(sale proceeds after fees + extra cash). Buy quantities were scaled down to fit.")
        factor = available / needed if needed else 0.0
        buys = d["side"] == "BUY"
        d.loc[buys, "trade_units"] = d.loc[buys, "trade_units"].apply(lambda u: math.floor(u * factor + EPS))
        available, needed = recompute()
        while needed > available + EPS:
            b = d[(d["side"] == "BUY") & (d["trade_units"] > 0)]
            if b.empty:
                break
            d.loc[b["amount"].idxmax(), "trade_units"] -= 1
            available, needed = recompute()
    d.loc[d["trade_units"] == 0, "side"] = "—"
    d["units_after"] = d["units"] + d["trade_units"].where(d["side"] == "BUY", 0) \
        - d["trade_units"].where(d["side"] == "SELL", 0)
    d["value_after"] = d["units_after"] * d["ltp"]
    cash_left = available - needed
    total_after = float(d["value_after"].sum()) + cash_left
    d["weight_after_pct"] = d["value_after"] / total_after * 100 if total_after else 0.0

    d["flag"] = ""
    for i, r in d.iterrows():
        f = []
        if r["side"] != "—" and r["trade_units"] < MIN_LOT_UNITS:
            f.append(f"below {MIN_LOT_UNITS}-unit minimum lot")
        if r["side"] != "—" and r["fees"] > r["amount"] * HIGH_FEE_PCT / 100:
            f.append(f"fees over {HIGH_FEE_PCT:g}% of trade")
        d.at[i, "flag"] = "; ".join(f)
    if (d["flag"].str.contains("minimum lot")).any():
        warnings.append("Some hypothetical trades are below the usual minimum lot and may not be "
                        "accepted as normal orders. " + LOT_NOTE)

    sells, buys = d["side"] == "SELL", d["side"] == "BUY"
    summary = {
        "portfolio_value_priced": round(float(d["market_value"].sum()), 2),
        "extra_cash": round(extra_cash, 2),
        "sell_amount": round(float(d.loc[sells, "amount"].sum()), 2),
        "buy_amount": round(float(d.loc[buys, "amount"].sum()), 2),
        "total_fees": round(float(d["fees"].sum()), 2),
        "cash_available_for_buys": round(available, 2),
        "cash_needed_for_buys": round(needed, 2),
        "cash_left_over": round(cash_left, 2),
        "trades_count": int((sells | buys).sum()),
        "capital_gains_tax_included": False,
    }
    cols = ["symbol", "sector", "units", "ltp", "market_value", "weight_pct", "target_pct", "side",
            "trade_units", "amount", "commission", "sebon_fee", "dp_charge", "fees", "units_after",
            "value_after", "weight_after_pct", "flag"]
    return TradePlan(d[cols].reset_index(drop=True), summary, warnings, excluded)


def compare_strategies(valued: pd.DataFrame, limits: dict, extra_cash: float = 0.0) -> dict:
    """{strategy: {'targets', 'notes', 'plan', 'metrics_after', 'breaches_after'}} for every strategy."""
    priced, _ = priced_holdings(valued)
    out = {}
    for s in STRATEGIES:
        t, notes = strategy_targets(priced, s, limits)
        plan = plan_trades(valued, t.to_dict(), extra_cash)
        tr = plan.trades
        out[s] = {"targets": t, "notes": notes, "plan": plan,
                  "metrics_after": allocation_metrics(tr["symbol"], tr["sector"], tr["value_after"])
                  if not tr.empty else {},
                  "breaches_after": breaches(tr["symbol"], tr["sector"], tr["weight_after_pct"], limits)
                  if not tr.empty else {}}
    return out


# ------------------------------------------------------------ Claude explains
EXPLAIN_SYSTEM = f"""You explain a rule-based, HYPOTHETICAL rebalancing analysis to a retail investor on
the Nepal Stock Exchange (NEPSE). Python computed every figure in the JSON: risk score, profile
limits, strategy target weights, whole-unit trade quantities and fees.

Hard rules:
- Use ONLY figures in the JSON. Do no new arithmetic; quote numbers as given. Never invent or
  recall prices, news, company facts or forecasts.
- The strategies are mechanical rules (cap to limits, equal weight, sector-balanced) applied to
  stocks the user already owns. Describe what each rule does and its trade-offs. Do not endorse
  one, and never tell the user to buy, sell or hold any specific stock or give price targets.
- Personalise the explanation to the given risk tolerance and investment horizon.
- Mention that fees are estimates from rates that must be checked against a broker bill, that
  capital gains tax is NOT included, that trades below the minimum lot are flagged, and name
  any holdings left out for having no price.
- Currency is Nepali rupees (Rs.). Use short Markdown sections:
  **Main risks**, **How the strategies compare**, **Benefits and trade-offs of the selected strategy**,
  **Questions worth considering**.
- End with exactly: "{ai.DISCLAIMER}" """


def _records(df: pd.DataFrame, cols: list[str]) -> list[dict]:
    if df is None or df.empty:
        return []
    x = df[cols].round(2)
    return x.astype(object).where(x.notna(), None).to_dict("records")


def explain_payload(profile: dict, score: dict, assessment: dict, comparison: dict, selected: str,
                    data_info: dict, excluded: list[str]) -> dict:
    trade_cols = ["symbol", "side", "trade_units", "ltp", "amount", "fees", "weight_pct",
                  "target_pct", "weight_after_pct", "flag"]
    strategies = {}
    for s, c in comparison.items():
        strategies[STRATEGY_NAMES[s]] = {
            "notes": c["notes"], "summary": c["plan"].summary, "warnings": c["plan"].warnings,
            "allocation_after": c["metrics_after"], "limit_breaches_after": c["breaches_after"],
            **({"trades": _records(c["plan"].trades, trade_cols)} if s == selected else {})}
    return {"market_data": data_info, "investor_profile": profile,
            "profile_limits": score.get("limits"), "risk_score": {k: v for k, v in score.items() if k != "limits"},
            "rule_based_flags": assessment.get("flags", []),
            "current_allocation": {k: v for k, v in (assessment.get("metrics") or {}).items()},
            "strategies": strategies, "selected_strategy": STRATEGY_NAMES.get(selected, selected),
            "excluded_no_price": excluded,
            "notes": [HYPOTHETICAL_NOTE, CGT_NOTE, LOT_NOTE, fees.RATES_NOTE]}


def explain(payload: dict, api_key: str | None = None, model: str = ai.DEFAULT_MODEL,
            language: str = "English", client=None) -> str:
    user = (f"Write in {language}. Rebalancing analysis as JSON:\n\n```json\n"
            f"{json.dumps(payload, indent=2, default=str)}\n```")
    resp = ai.call_claude(EXPLAIN_SYSTEM, user, api_key, model, max_tokens=2500, client=client)
    return ai.with_disclaimer(ai.response_text(resp))


# ------------------------------------------------------------ downloadable report
def report_markdown(profile: dict, score: dict, assessment: dict, comparison: dict, selected: str,
                    data_info: dict, excluded: list[str], explanation: str | None = None,
                    generated_at: str = "") -> str:
    lim = score.get("limits", {})
    L = ["# Portfolio risk & rebalancing report", ""]
    if generated_at:
        L.append(f"Generated: {generated_at}")
    L += [f"**{HYPOTHETICAL_NOTE}**", "", "## Prices used",
          f"- Source: {data_info.get('source', 'none')}",
          f"- Market date reported by source: {data_info.get('market_date_reported_by_source') or 'not shown'}",
          f"- Downloaded: {data_info.get('downloaded_at', '—')}"]
    if excluded:
        L.append(f"- Left out (no downloaded price): {', '.join(excluded)}")
    L += ["", "## Your profile", f"- Risk tolerance: {profile.get('risk_tolerance')}",
          f"- Investment horizon: {profile.get('time_horizon')}",
          f"- Limits: max {lim.get('max_stock_pct', 0):g}% per stock, max {lim.get('max_sector_pct', 0):g}% "
          f"per sector, at least {lim.get('min_holdings')} holdings", "",
          "## Risk score",
          f"Score: **{score.get('score') if score.get('score') is not None else '—'}/100 "
          f"({score.get('level')})**", "", "| Rule | Value | Points |", "|---|---|---|"]
    L += [f"| {c['rule']} | {c['value']} | {c['points']} |" for c in score.get("components", [])]
    L += ["", "Rule-based flags:"] + ([f"- {f}" for f in assessment.get("flags", [])] or ["- none"])
    L += ["", "## Strategies compared", "", "| Strategy | Largest stock | Top sector | Effective holdings | "
          "Trades | Fees | Cash left |", "|---|---|---|---|---|---|---|"]
    for s, c in comparison.items():
        m, sm = c["metrics_after"], c["plan"].summary
        L.append(f"| {STRATEGY_NAMES[s]} | {m.get('largest_position', '—')} {pct(m.get('largest_position_pct'), False)} "
                 f"| {m.get('top_sector', '—')} {pct(m.get('top_sector_pct'), False)} "
                 f"| {m.get('effective_holdings', '—')} | {sm.get('trades_count', 0)} "
                 f"| {npr(sm.get('total_fees'), 2)} | {npr(sm.get('cash_left_over'), 2)} |")
    sel = comparison.get(selected)
    if sel:
        L += ["", f"## Hypothetical trades: {STRATEGY_NAMES[selected]}", ""]
        L += [f"- {n}" for n in sel["notes"] + sel["plan"].warnings]
        L += ["", "| Symbol | Now % | Target % | Action | Units | Price | Amount | Fees | After % | Flag |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        for r in sel["plan"].trades.itertuples():
            L.append(f"| {r.symbol} | {r.weight_pct:.2f} | {r.target_pct:.2f} | {r.side} | {int(r.trade_units)} "
                     f"| {npr(r.ltp, 2)} | {npr(r.amount, 2)} | {npr(r.fees, 2)} | {r.weight_after_pct:.2f} "
                     f"| {r.flag} |")
        sm = sel["plan"].summary
        L += ["", f"- Sales: {npr(sm['sell_amount'], 2)}; buys: {npr(sm['buy_amount'], 2)}; "
                  f"total fees: {npr(sm['total_fees'], 2)}; cash left over: {npr(sm['cash_left_over'], 2)}"]
    if explanation:
        L += ["", "## Explanation (Claude)", "", explanation]
    L += ["", "## Limitations", f"- {CGT_NOTE}", f"- {LOT_NOTE}", f"- {fees.RATES_NOTE}",
          "- Strategies only reweight stocks you already hold; they are rules, not recommendations.",
          "", f"*{ai.DISCLAIMER}*", ""]
    return "\n".join(L)
