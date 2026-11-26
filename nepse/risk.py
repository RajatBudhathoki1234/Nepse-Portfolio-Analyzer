"""Rule-based risk assessment. Every number here is computed in Python; the AI only explains it.

Thresholds live in THRESHOLDS so they are easy to show, defend and change.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

TRADING_DAYS_PER_YEAR = 240  # NEPSE trades Sunday-Thursday, minus holidays (approx.)

THRESHOLDS = {
    "max_single_stock_pct": 25.0,   # one stock above this share of the portfolio
    "max_sector_pct": 40.0,         # one sector above this share
    "min_holdings": 5,              # fewer stocks than this = thin diversification
    "big_loss_pct": -20.0,          # a holding down more than this
    "high_volatility_pct": 30.0,    # annualized portfolio volatility above this
    "deep_drawdown_pct": -25.0,     # worst peak-to-trough fall of the portfolio
}


def concentration(valued: pd.DataFrame) -> dict:
    v = valued[valued["market_value"].notna() & (valued["market_value"] > 0)]
    if v.empty:
        return {}
    w = v["market_value"] / v["market_value"].sum()
    hhi = float((w ** 2).sum())
    sector_w = v.groupby("sector")["market_value"].sum() / v["market_value"].sum() * 100
    top = v.loc[w.idxmax()]
    return {
        "largest_position": str(top["symbol"]),
        "largest_position_pct": float(w.max() * 100),
        "top_sector": str(sector_w.idxmax()),
        "top_sector_pct": float(sector_w.max()),
        "sector_weights_pct": {k: round(float(x), 2) for k, x in sector_w.sort_values(ascending=False).items()},
        "hhi": hhi,
        "effective_holdings": 1.0 / hhi if hhi else 0.0,
    }


def portfolio_history_stats(valued: pd.DataFrame, closes: dict[str, pd.Series]) -> dict:
    """Volatility & drawdown of today's weights applied to past prices (needs >= 20 common days)."""
    v = valued[valued["market_value"].notna() & (valued["market_value"] > 0)]
    usable = {s: closes[s] for s in v["symbol"] if s in closes and len(closes[s]) >= 20}
    if not usable:
        return {}
    px = pd.DataFrame(usable).sort_index().ffill().dropna()
    if len(px) < 20:
        return {}
    weights = (v.set_index("symbol").loc[list(px.columns), "market_value"])
    weights = weights / weights.sum()
    rets = px.pct_change().dropna()
    port = rets.mul(weights, axis=1).sum(axis=1)
    curve = (1 + port).cumprod()
    dd = curve / curve.cummax() - 1
    return {
        "history_days": int(len(px)),
        "symbols_with_history": list(px.columns),
        "annual_volatility_pct": float(port.std() * math.sqrt(TRADING_DAYS_PER_YEAR) * 100),
        "max_drawdown_pct": float(dd.min() * 100),
        "period_return_pct": float((curve.iloc[-1] - 1) * 100),
    }


def stock_stats(close: pd.Series) -> dict:
    close = close.dropna()
    if len(close) < 2:
        return {}
    rets = close.pct_change().dropna()
    dd = close / close.cummax() - 1
    return {
        "start": float(close.iloc[0]), "end": float(close.iloc[-1]),
        "return_pct": float((close.iloc[-1] / close.iloc[0] - 1) * 100),
        "annual_volatility_pct": float(rets.std() * math.sqrt(TRADING_DAYS_PER_YEAR) * 100)
        if len(rets) > 1 else float("nan"),
        "max_drawdown_pct": float(dd.min() * 100),
        "high": float(close.max()), "low": float(close.min()),
    }


def _severity(points: int) -> str:
    """Display severity of one flag, fixed by the points its rule adds to the score."""
    return "high" if points >= 20 else "medium" if points > 0 else "info"


def assess(valued: pd.DataFrame, hist_stats: dict | None = None, t: dict = THRESHOLDS) -> dict:
    """Return {'score': 0-100, 'level': str, 'flags': [..], 'flag_details': [..], 'metrics': {..}}.

    `flag_details` repeats each flag as {'text', 'points', 'severity'} for the UI.
    """
    hist_stats = hist_stats or {}
    conc = concentration(valued)
    details: list[dict] = []

    def flag(text: str, points: int) -> None:
        details.append({"text": text, "points": points, "severity": _severity(points)})

    if not conc:
        return {"score": None, "level": "Unknown", "flags": ["No priced holdings yet."],
                "flag_details": [{"text": "No priced holdings yet.", "points": 0, "severity": "info"}],
                "metrics": {}}

    n = int((valued["market_value"].fillna(0) > 0).sum())
    if conc["largest_position_pct"] > t["max_single_stock_pct"]:
        flag(f"{conc['largest_position']} is {conc['largest_position_pct']:.1f}% of the "
             f"portfolio (rule: above {t['max_single_stock_pct']:.0f}% is concentrated).", 25)
    if conc["top_sector_pct"] > t["max_sector_pct"]:
        flag(f"{conc['top_sector']} sector is {conc['top_sector_pct']:.1f}% of the "
             f"portfolio (rule: above {t['max_sector_pct']:.0f}%).", 20)
    if n < t["min_holdings"]:
        flag(f"Only {n} priced holdings (rule: fewer than {t['min_holdings']} is thin "
             f"diversification).", 15)
    losers = valued[valued["unrealized_pct"] < t["big_loss_pct"]]
    for r in losers.itertuples():
        flag(f"{r.symbol} is down {r.unrealized_pct:.1f}% from your average cost "
             f"(rule: worse than {t['big_loss_pct']:.0f}%).", 5)
    vol = hist_stats.get("annual_volatility_pct")
    if vol is not None and vol > t["high_volatility_pct"]:
        flag(f"Estimated annual volatility is {vol:.1f}% (rule: above "
             f"{t['high_volatility_pct']:.0f}%).", 20)
    mdd = hist_stats.get("max_drawdown_pct")
    if mdd is not None and mdd < t["deep_drawdown_pct"]:
        flag(f"Worst fall in the period was {mdd:.1f}% (rule: worse than "
             f"{t['deep_drawdown_pct']:.0f}%).", 15)
    unassigned = valued.loc[valued["sector"] == "Unassigned", "symbol"].tolist()
    if unassigned:
        flag("Sector not set for: " + ", ".join(unassigned)
             + " - sector checks are less accurate until you set them.", 0)

    score = min(sum(d["points"] for d in details), 100)
    level = "Low" if score < 25 else "Moderate" if score < 50 else "High"
    metrics = {**conc, **hist_stats, "priced_holdings": n}
    return {"score": score, "level": level, "flags": [d["text"] for d in details],
            "flag_details": details, "metrics": _round(metrics)}


def _round(d):
    if isinstance(d, dict):
        return {k: _round(v) for k, v in d.items()}
    if isinstance(d, (float, np.floating)):
        return None if math.isnan(d) else round(float(d), 2)
    return d
