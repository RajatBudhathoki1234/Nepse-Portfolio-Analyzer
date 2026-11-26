"""Free NEPSE market data.

Sources (public pages, no API key):
  1. ShareSansar "Today Share Price"  - https://www.sharesansar.com/today-share-price
  2. MeroLagani "Latest Market"       - https://merolagani.com/LatestMarket.aspx  (fallback)
  3. MeroLagani chart handler         - daily OHLCV history

Rule: prices are ONLY ever what a source returned. If every source fails, callers get an
error and fall back to the last *stored* snapshot (shown with its timestamp), never a guess.
These are unofficial public pages; their layout can change, which is why parsing is defensive
and every result carries its source and as-of time.
"""
from __future__ import annotations

import io
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

SHARESANSAR_URL = "https://www.sharesansar.com/today-share-price"
MEROLAGANI_URL = "https://merolagani.com/LatestMarket.aspx"
MEROLAGANI_HISTORY_URL = "https://merolagani.com/handlers/TechnicalChartHandler.ashx"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT = 20


class MarketDataError(RuntimeError):
    pass


@dataclass
class PriceResult:
    prices: pd.DataFrame          # columns: symbol, ltp, prev_close, change_pct, high_52w, low_52w
    source: str
    market_as_of: str | None      # what the source says (e.g. "2026-11-25"); None if not shown
    fetched_at: str               # UTC ISO time we downloaded it


# ---------------------------------------------------------------- helpers
_AS_OF_RE = re.compile(
    r"As\s*of\s*:?\s*(?:<[^>]*>\s*)*(\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?)",
    re.IGNORECASE)


def extract_as_of(html: str) -> str | None:
    m = _AS_OF_RE.search(html)
    if not m:
        return None
    return m.group(1).replace("/", "-").strip()


def _num(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series.astype(str).str.replace(",", "", regex=False)
                         .str.replace("%", "", regex=False).str.strip(), errors="coerce")


def _norm(col) -> str:
    if isinstance(col, tuple):
        col = " ".join(str(c) for c in col if "Unnamed" not in str(c))
    return re.sub(r"\s+", " ", str(col)).strip().lower()


def _find_price_table(html: str) -> pd.DataFrame:
    if "<table" not in html.lower():
        raise MarketDataError("no tables found on page (site may be down or blocking requests)")
    try:
        tables = pd.read_html(io.StringIO(html), flavor="lxml")
    except (ValueError, ImportError) as e:
        raise MarketDataError("no tables found on page") from e
    for t in tables:
        cols = [_norm(c) for c in t.columns]
        if "symbol" in cols and ("ltp" in cols or "close" in cols) and len(t) > 5:
            t.columns = cols
            return t
    raise MarketDataError("price table not found (page layout may have changed)")


def _pick(df: pd.DataFrame, *names: str) -> pd.Series | None:
    for n in names:
        if n in df.columns:
            return df[n]
    return None


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame({"symbol": df["symbol"].astype(str).str.strip().str.upper()})
    ltp = _pick(df, "ltp", "close")
    out["ltp"] = _num(ltp)
    for target, names in {
        "prev_close": ("prev. close", "pclose", "prev close"),
        "change_pct": ("diff %", "% change", "change %"),
        "high_52w": ("52 weeks high",),
        "low_52w": ("52 weeks low",),
    }.items():
        s = _pick(df, *names)
        out[target] = _num(s) if s is not None else pd.NA
    out = out[out["symbol"].str.match(r"^[A-Z0-9]+$") & out["ltp"].notna() & (out["ltp"] > 0)]
    return out.drop_duplicates("symbol").reset_index(drop=True)


# ---------------------------------------------------------------- parsers (pure, testable)
def parse_sharesansar(html: str) -> tuple[pd.DataFrame, str | None]:
    return _clean(_find_price_table(html)), extract_as_of(html)


def parse_merolagani(html: str) -> tuple[pd.DataFrame, str | None]:
    return _clean(_find_price_table(html)), extract_as_of(html)


def parse_history_json(payload: dict) -> pd.DataFrame:
    if not isinstance(payload, dict) or payload.get("s") != "ok" or not payload.get("t"):
        return pd.DataFrame(columns=["date", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame({
        # timestamps are UTC epoch seconds; convert to Nepal time (UTC+5:45) for the trading date
        "date": (pd.to_datetime(payload["t"], unit="s", utc=True)
                 .tz_convert("Asia/Kathmandu").tz_localize(None).normalize()),
        "open": payload.get("o"), "high": payload.get("h"), "low": payload.get("l"),
        "close": payload.get("c"), "volume": payload.get("v"),
    })
    df = df.dropna(subset=["close"]).drop_duplicates("date", keep="last")
    return df.sort_values("date").reset_index(drop=True)


# ---------------------------------------------------------------- network
def _get(url: str, **kw) -> requests.Response:
    r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, **kw)
    r.raise_for_status()
    return r


def fetch_latest_prices() -> PriceResult:
    """Try each free source in turn. Raises MarketDataError if all fail."""
    errors = []
    for name, url, parser in (("ShareSansar", SHARESANSAR_URL, parse_sharesansar),
                              ("MeroLagani", MEROLAGANI_URL, parse_merolagani)):
        try:
            html = _get(url).text
            prices, as_of = parser(html)
            if prices.empty:
                raise MarketDataError("table was empty")
            return PriceResult(prices, name, as_of,
                               datetime.now(timezone.utc).replace(microsecond=0).isoformat())
        except Exception as e:  # noqa: BLE001 - we report every source's failure
            errors.append(f"{name}: {e}")
    raise MarketDataError("All price sources failed -> " + " | ".join(errors))


def fetch_history(symbol: str, days: int = 365) -> pd.DataFrame:
    end = int(time.time())
    start = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    params = {"type": "get_advanced_chart", "symbol": symbol.upper(), "resolution": "1D",
              "rangeStartDate": start, "rangeEndDate": end, "from": "", "isAdjust": 1,
              "currencyCode": "NPR"}
    try:
        payload = _get(MEROLAGANI_HISTORY_URL, params=params).json()
    except Exception as e:  # noqa: BLE001
        raise MarketDataError(f"history download failed for {symbol}: {e}") from e
    return parse_history_json(payload)


# ---------------------------------------------------------------- trading session (schedule only)
# !! VERIFY !! NEPSE's regular session: Sunday-Thursday, 11:00-15:00 Nepal time. This is the fixed
# weekly schedule, not live data: public holidays and special closures are NOT known to the app.
TRADING_WEEKDAYS = (6, 0, 1, 2, 3)          # Python weekday(): Sun=6, Mon=0 ... Thu=3
SESSION_OPEN, SESSION_CLOSE = (11, 0), (15, 0)
NPT_OFFSET = timedelta(hours=5, minutes=45)


def trading_session(now_utc: datetime | None = None) -> dict:
    """{'open': bool, 'reason': 'session'|'before'|'after'|'weekend', 'npt': datetime} by the weekly schedule."""
    now_utc = now_utc or datetime.now(timezone.utc)
    npt = now_utc.astimezone(timezone(NPT_OFFSET))
    if npt.weekday() not in TRADING_WEEKDAYS:
        return {"open": False, "reason": "weekend", "npt": npt}
    hm = (npt.hour, npt.minute)
    if hm < SESSION_OPEN:
        return {"open": False, "reason": "before", "npt": npt}
    if hm >= SESSION_CLOSE:
        return {"open": False, "reason": "after", "npt": npt}
    return {"open": True, "reason": "session", "npt": npt}


SETTLE_AFTER_CLOSE = timedelta(minutes=30)   # sources post final prices a little after 15:00


def last_session_close(now_utc: datetime) -> datetime:
    """UTC time of the most recent scheduled close (15:00 NPT on a trading weekday) at or before now."""
    npt = now_utc.astimezone(timezone(NPT_OFFSET))
    day = npt.replace(hour=SESSION_CLOSE[0], minute=SESSION_CLOSE[1], second=0, microsecond=0)
    if day > npt:
        day -= timedelta(days=1)
    while day.weekday() not in TRADING_WEEKDAYS:
        day -= timedelta(days=1)
    return day.astimezone(timezone.utc)


def should_auto_refresh(fetched_at_utc: datetime | None, now_utc: datetime | None = None,
                        min_age: timedelta = timedelta(hours=1)) -> bool:
    """Download prices on app start only when they could have changed: none saved yet, or older than
    `min_age` AND (market open now, or saved before the last close had settled). Saves a network
    download on every new session in the evening, at weekends and on repeat visits."""
    if fetched_at_utc is None:
        return True
    now_utc = now_utc or datetime.now(timezone.utc)
    if now_utc - fetched_at_utc < min_age:
        return False
    if trading_session(now_utc)["open"]:
        return True
    return fetched_at_utc < last_session_close(now_utc) + SETTLE_AFTER_CLOSE
