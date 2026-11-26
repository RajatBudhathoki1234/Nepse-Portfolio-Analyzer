"""What-if scenarios: "banks fall 15%, NABIL drops 25%".

Claude only turns the user's sentence into structured shocks (parse_scenario) and explains the
result (explain_scenario). Applying the shocks and every number shown is plain Python (apply).

Rule for overlapping shocks: the most specific one wins (symbol > sector > all); they never
compound. Holdings with no downloaded price are left out and listed, never guessed.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

import pandas as pd

from nepse import ai, risk

SCOPES = ("symbol", "sector", "all")
MIN_PCT, MAX_PCT = -100.0, 500.0


@dataclass(frozen=True)
class Shock:
    scope: str      # "symbol" | "sector" | "all"
    target: str     # symbol or sector name; "" for "all"
    pct: float      # price change in percent, e.g. -15


@dataclass
class ScenarioResult:
    table: pd.DataFrame      # one row per priced holding
    summary: dict
    risk_before: dict
    risk_after: dict
    excluded: list[str]      # holdings without a price


def validate(rows: list[dict], symbols: list[str], sectors: list[str]) -> tuple[list[Shock], list[str]]:
    """Turn raw rows (from Claude or the editable table) into checked Shocks plus error messages."""
    sym_set = {s.upper() for s in symbols}
    sec_map = {s.lower(): s for s in sectors}
    shocks, errors, seen = [], [], set()
    for i, r in enumerate(rows or [], 1):
        scope = str(r.get("scope") or "").strip().lower()
        target = str(r.get("target") or "").strip()
        try:
            pct = float(r.get("pct"))
        except (TypeError, ValueError):
            errors.append(f"Row {i}: change % is not a number.")
            continue
        if pd.isna(pct):
            errors.append(f"Row {i}: change % is missing.")
            continue
        if scope not in SCOPES:
            errors.append(f"Row {i}: scope must be symbol, sector or all.")
            continue
        if not MIN_PCT <= pct <= MAX_PCT:
            errors.append(f"Row {i}: {pct:g}% is outside {MIN_PCT:g}% to +{MAX_PCT:g}%.")
            continue
        if scope == "symbol":
            target = target.upper()
            if target not in sym_set:
                errors.append(f"Row {i}: {target or '(blank)'} is not one of your holdings.")
                continue
        elif scope == "sector":
            if target.lower() not in sec_map:
                errors.append(f"Row {i}: no holding is in sector '{target}'.")
                continue
            target = sec_map[target.lower()]
        else:
            target = ""
        if (scope, target) in seen:
            errors.append(f"Row {i}: duplicate shock for {target or 'all'} - first one kept.")
            continue
        seen.add((scope, target))
        shocks.append(Shock(scope, target, pct))
    return shocks, errors


def _pct_for(symbol: str, sector: str, shocks: list[Shock]) -> float:
    by = {(s.scope, s.target): s.pct for s in shocks}
    for key in (("symbol", symbol), ("sector", sector), ("all", "")):
        if key in by:
            return by[key]
    return 0.0


def apply(valued: pd.DataFrame, shocks: list[Shock]) -> ScenarioResult:
    priced = valued[valued["ltp"].notna()].copy() if not valued.empty else valued.copy()
    excluded = sorted(valued.loc[valued["ltp"].isna(), "symbol"].tolist()) if not valued.empty else []
    if priced.empty:
        return ScenarioResult(pd.DataFrame(), {}, risk.assess(valued), {}, excluded)

    priced["shock_pct"] = [_pct_for(s, sec, shocks) for s, sec in zip(priced["symbol"], priced["sector"])]
    priced["new_ltp"] = priced["ltp"] * (1 + priced["shock_pct"] / 100)
    priced["new_value"] = priced["units"] * priced["new_ltp"]
    priced["value_change"] = priced["new_value"] - priced["market_value"]
    priced["new_unrealized_pl"] = priced["new_value"] - priced["cost_basis"]
    total_new = priced["new_value"].sum()
    priced["new_weight_pct"] = priced["new_value"] / total_new * 100 if total_new else 0.0

    before, after = float(priced["market_value"].sum()), float(total_new)
    unreal_before = float(priced["unrealized_pl"].sum())
    unreal_after = float(priced["new_unrealized_pl"].sum())
    summary = {
        "value_before": before, "value_after": after, "value_change": after - before,
        "value_change_pct": (after - before) / before * 100 if before else 0.0,
        "unrealized_pl_before": unreal_before, "unrealized_pl_after": unreal_after,
        "invested_cost_priced": float(priced["cost_basis"].sum()),
    }

    shocked = priced.assign(ltp=priced["new_ltp"], market_value=priced["new_value"],
                            unrealized_pl=priced["new_unrealized_pl"], weight_pct=priced["new_weight_pct"])
    shocked["unrealized_pct"] = shocked["unrealized_pl"] / shocked["cost_basis"].where(shocked["cost_basis"] > 0) * 100
    cols = ["symbol", "sector", "units", "ltp", "shock_pct", "new_ltp", "market_value", "new_value",
            "value_change", "unrealized_pl", "new_unrealized_pl", "weight_pct", "new_weight_pct"]
    return ScenarioResult(priced[cols].reset_index(drop=True), summary,
                          risk.assess(priced), risk.assess(shocked), excluded)


# ------------------------------------------------------------ Claude: sentence -> shocks
PARSE_SYSTEM = """You convert a NEPSE investor's what-if sentence into price shocks.
Return only shocks the sentence states. Do not add your own assumptions or market views.
- scope "symbol": target must be one of the given symbols (uppercase).
- scope "sector": target must be one of the given sector names, spelled exactly.
- scope "all": target is "" (the whole portfolio).
- pct is the price change in percent: "falls 15%" -> -15, "doubles" -> 100, "halves" -> -50.
If a stock or sector the user names is not in the lists, put it in `unmatched` instead.
If the sentence has no usable shock, return an empty `shocks` list and explain in `note`."""

PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "shocks": {"type": "array", "items": {
            "type": "object",
            "properties": {"scope": {"type": "string", "enum": list(SCOPES)},
                           "target": {"type": "string"},
                           "pct": {"type": "number"}},
            "required": ["scope", "target", "pct"], "additionalProperties": False}},
        "unmatched": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string"},
    },
    "required": ["shocks", "unmatched", "note"],
    "additionalProperties": False,
}


def parse_scenario(text: str, symbols: list[str], sectors: list[str], api_key: str | None = None,
                   model: str = ai.DEFAULT_MODEL, client=None) -> dict:
    """Returns {'shocks': [...raw rows...], 'unmatched': [...], 'note': str}. Validate before use."""
    user = (f"Symbols held: {', '.join(sorted(symbols))}\nSectors held: {', '.join(sorted(sectors))}\n\n"
            f"Scenario: {text}")
    resp = ai.call_claude(PARSE_SYSTEM, user, api_key, model, max_tokens=2000, client=client,
                          output_config={"effort": "low",
                                         "format": {"type": "json_schema", "schema": PARSE_SCHEMA}})
    try:
        data = json.loads(ai.response_text(resp))
    except json.JSONDecodeError as e:
        raise ai.AIUnavailable("Claude returned something that is not valid JSON. Try again.") from e
    return {"shocks": data.get("shocks", []), "unmatched": data.get("unmatched", []),
            "note": data.get("note", "")}


# ------------------------------------------------------------ Claude: explain the result
EXPLAIN_SYSTEM = f"""You explain a hypothetical what-if result for a NEPSE investor.
- Use ONLY the numbers in the JSON. Do no new arithmetic and never invent prices or news.
- Say clearly this is a hypothetical scenario the user chose, not a forecast.
- Explain which holdings drive the change, how concentration and the rule-based risk flags
  change, and name any holdings left out for having no price.
- Never tell the user to buy, sell or hold a specific stock, and never give price targets.
- Currency is Nepali rupees (Rs.). Keep it short: 2-4 short paragraphs or bullets.
- End with exactly: "{ai.DISCLAIMER}" """


def explain_payload(res: ScenarioResult, shocks: list[Shock], scenario_text: str, data_info: dict) -> dict:
    strip = lambda r: {k: v for k, v in r.items() if k != "flag_details"}  # noqa: E731
    table = res.table.round(2).astype(object).where(res.table.notna(), None).to_dict("records")
    return {"scenario_text": scenario_text, "market_data": data_info,
            "shocks": [s.__dict__ for s in shocks], "summary": {k: round(v, 2) for k, v in res.summary.items()},
            "holdings": table, "excluded_no_price": res.excluded,
            "risk_before": strip(res.risk_before), "risk_after": strip(res.risk_after)}


def explain_scenario(payload: dict, api_key: str | None = None, model: str = ai.DEFAULT_MODEL,
                     language: str = "English", client=None) -> str:
    user = (f"Write in {language}. Scenario result as JSON:\n\n```json\n"
            f"{json.dumps(payload, indent=2, default=str)}\n```")
    resp = ai.call_claude(EXPLAIN_SYSTEM, user, api_key, model, max_tokens=1500, client=client)
    return ai.with_disclaimer(ai.response_text(resp))
