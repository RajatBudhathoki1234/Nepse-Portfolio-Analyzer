"""Conditional trading instructions - Phase 1: record, review, confirm and manage only.

    "Buy 100 NABIL shares if the price reaches Rs. 400 between November 10 and December 30, 2026."

Nothing here talks to a broker (TMS) or places an order. Phase 1 (this module) records and manages
instructions; Phase 2 (nepse/monitor.py) watches ACTIVE ones against saved market data and marks a met
condition "triggered" - a detection, never an order.

Who does what
- Claude (parse_instructions) is only a natural-language reader: it turns the sentence into fields.
  It is never asked for a price, a view or advice, and its output is treated as untrusted.
- Python (normalize / validate / find_conflicts) independently checks every field: types, ranges,
  real dates, that the numbers Claude returned literally appear in the text, that the price
  direction is stated (never guessed: "reaches" is ambiguous), holdings for sells, duplicates and
  conflicts with the user's other instructions.
- The store functions (create_draft / save_edits / confirm / pause / resume / cancel / copy_as_new /
  expire_due) are the only way an instruction changes. Each change writes an append-only audit event
  in the same database transaction. Allowed status changes are listed in TRANSITIONS; the database
  also refuses any change to a cancelled or expired instruction (see nepse/db.py triggers).

Time: trading dates and timestamps are Nepal Standard Time (UTC+05:45, no daylight saving).

Designed for later phases (not implemented): a monitor would read `active` rows, compare the
condition with a saved price, and write to its own tables keyed by (instruction id, version) -
`version` increases on every edit, so a trigger can never act on terms the user did not confirm.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from dataclasses import field as dc_field
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from nepse import ai

# ------------------------------------------------------------------ constants
NPT_OFFSET = timedelta(hours=5, minutes=45)
NPT_TZ = timezone(NPT_OFFSET, "NPT")

SIDES = ("BUY", "SELL")
OPERATORS = ("<=", ">=")
QTY_MODES = ("fixed", "all")
STATUSES = ("draft", "active", "paused", "cancelled", "expired", "triggered")
OPEN_STATUSES = ("draft", "active", "paused")       # can still change
LIVE_STATUSES = ("active", "paused")                # confirmed by the user
TERMINAL_STATUSES = ("cancelled", "expired", "triggered")   # final: copy to a new instruction instead
FIELDS = ("symbol", "side", "qty_mode", "quantity", "operator", "target_price", "start_date", "expiry_date")
EVENTS = ("created", "edited", "confirmed", "paused", "resumed", "cancelled", "expired", "triggered")

# (from, to) -> audit event. Anything not listed is refused.
TRANSITIONS = {
    ("draft", "active"): "confirmed",
    ("active", "paused"): "paused",
    ("paused", "active"): "resumed",
    ("draft", "cancelled"): "cancelled",
    ("active", "cancelled"): "cancelled",
    ("paused", "cancelled"): "cancelled",
    ("active", "expired"): "expired",
    ("paused", "expired"): "expired",
    ("active", "triggered"): "triggered",  # only nepse/monitor.py, via db.record_trigger
    ("active", "draft"): "edited",          # editing confirmed terms needs a new confirmation
    ("paused", "draft"): "edited",
}

SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9]{1,11}$")
MAX_UNITS = 10_000_000
MAX_PRICE = 1_000_000.0
LONG_WINDOW_DAYS = 366
MAX_WINDOW_YEARS = 3
FAR_FROM_PRICE = 0.5          # warn when the target is more than 50% away from the last saved price
MAX_PER_MESSAGE = 5
MAX_TEXT = 1000

# Validation messages. English templates; the UI translates them with ui.T (Nepali in i18n_ne.py).
MESSAGES = {
    # errors - block activation
    "missing_symbol": "Choose the stock symbol.",
    "bad_symbol": "\"{value}\" is not a valid NEPSE symbol (letters and digits, e.g. NABIL).",
    "missing_side": "Choose whether this is a buy or a sell.",
    "missing_quantity": "Enter how many units (whole number).",
    "bad_quantity": "The number of units must be a whole number from 1 to {max}.",
    "all_on_buy": "\"All my shares\" only works for a sell. Enter a number of units for a buy.",
    "missing_price": "Enter the target price in Rs.",
    "bad_price": "The target price must be more than Rs. 0 and at most Rs. {max}.",
    "operator_unclear": "The wording does not say whether the price must fall to or rise to Rs. {price}. Choose \"at or below\" or \"at or above\".",
    "missing_operator": "Choose when it applies: price at or below, or at or above the target.",
    "missing_start": "Choose the start date.",
    "missing_expiry": "Choose an expiry date. Instructions never run without an end date.",
    "bad_date": "\"{value}\" is not a real date.",
    "expiry_before_start": "The expiry date is before the start date.",
    "expiry_past": "The expiry date {date} has already passed (Nepal time). Choose a later date.",
    "window_too_long": "The expiry date is more than {years} years away. Choose a closer date.",
    # warnings - must be ticked before activation
    "start_past": "The start date {date} is in the past. The instruction can only apply from today.",
    "long_window": "This instruction stays open for more than a year.",
    "unknown_symbol": "{symbol} is not in your trades or the saved price list. Check the spelling.",
    "symbol_not_in_text": "Your text does not contain \"{symbol}\". Claude matched it from a company name - check it is the right stock.",
    "number_not_in_text": "The {what} {value} does not appear in your text. Check it - Claude may have misread it.",
    "year_assumed": "Your text has no year, so the year was assumed. Check the dates.",
    "bs_date": "Your text looks like it uses a Bikram Sambat date. Dates are not converted automatically - pick the dates on the calendar.",
    "no_holding": "You hold no {symbol} units right now (from your recorded trades).",
    "sell_more_than_held": "You hold {held} {symbol} units now, fewer than the {qty} in this sell.",
    "combined_sells_exceed": "Together with your other open sell instructions for {symbol}, this sells {total} units; you hold {held} now.",
    "condition_met_now": "The condition is already true at the last saved price (Rs. {ltp}, market date {date}).",
    "far_from_price": "The target is more than 50% away from the last saved price (Rs. {ltp}, market date {date}). Check it.",
    "duplicate": "This is the same as instruction {other} ({status}).",
    "same_side_overlap": "Instruction {other} ({status}) is also a {side} of {symbol} in overlapping dates. Both could apply.",
    "opposite_conflict": "Instruction {other} ({status}) is the opposite trade on {symbol} in overlapping dates, and both conditions can be true at the same price.",
}
ERROR_CODES = {"missing_symbol", "bad_symbol", "missing_side", "missing_quantity", "bad_quantity", "all_on_buy",
               "missing_price", "bad_price", "operator_unclear", "missing_operator", "missing_start", "missing_expiry",
               "bad_date", "expiry_before_start", "expiry_past", "window_too_long"}

# Plain-language summary (UI translates the templates). The price means the last traded price (LTP).
SUMMARY = {
    "fixed": "{side} {qty} units of {symbol} when its price is {op} Rs. {price}, from {start} to {expiry} (Nepal time).",
    "all": "Sell all {symbol} units you hold at that moment when its price is {op} Rs. {price}, from {start} to {expiry} (Nepal time).",
}
SUMMARY_WORDS = {"BUY": "Buy", "SELL": "Sell", "<=": "at or below", ">=": "at or above"}
STATUS_NAMES = {"draft": "Draft", "active": "Active", "paused": "Paused", "cancelled": "Cancelled", "expired": "Expired",
                "triggered": "Triggered"}
EVENT_NAMES = {"created": "Created", "edited": "Edited", "confirmed": "Confirmed", "paused": "Paused",
               "resumed": "Resumed", "cancelled": "Cancelled", "expired": "Expired", "triggered": "Triggered"}
REFUSALS = {
    "not_found": "Instruction {id} was not found.",
    "terminal": "Instruction {id} is {status} and can no longer change. Use Copy as new instruction.",
    "transition": "Instruction {id} cannot go from {status} to {to}.",
    "invalid": "Instruction {id} still has problems to fix before it can be activated.",
    "unacknowledged": "Tick every warning for instruction {id} before activating it.",
    "changed": "Instruction {id} was changed somewhere else. Reload the page and try again.",
}


# ------------------------------------------------------------------ time (Nepal Standard Time)
def now_npt() -> datetime:
    return datetime.now(timezone.utc).astimezone(NPT_TZ)


def today_npt() -> date:
    return now_npt().date()


def npt_iso(dt: datetime | None = None) -> str:
    """Timestamp in Nepal time with its offset, e.g. 2026-11-30T14:05:12+05:45."""
    return (dt or now_npt()).astimezone(NPT_TZ).replace(microsecond=0).isoformat()


# ------------------------------------------------------------------ results
@dataclass(frozen=True)
class Issue:
    code: str
    field: str = ""
    params: dict = dc_field(default_factory=dict, compare=False, hash=False)

    @property
    def level(self) -> str:
        return "error" if self.code in ERROR_CODES else "warning"

    @property
    def key(self) -> str:
        """Stable id used to acknowledge a warning (code + the other instruction / field)."""
        return f"{self.code}:{self.params.get('other') or self.field}"

    def text(self, ui=None) -> str:
        """The message in the UI language (ui = i18n.UI; None = English)."""
        return render(MESSAGES[self.code], self.params, ui)


def render(template: str, params: dict, ui=None) -> str:
    """Fill a message template. Status / side / word codes are translated; digits follow the UI language."""
    T = ui.T if ui else (lambda x: x)
    dg = ui.digits if ui else (lambda x: x)
    out = {}
    for k, v in params.items():
        if k in ("status", "to"):
            out[k] = T(STATUS_NAMES.get(v, str(v))).lower()
        elif k == "side":
            out[k] = T(SUMMARY_WORDS.get(v, str(v))).lower()
        elif k == "what":
            out[k] = T(str(v))
        elif k == "date" and v == "unknown":
            out[k] = T("unknown")
        elif k in ("id", "other", "symbol"):
            out[k] = str(v)                      # identifiers stay exactly as stored (no Devanagari digits)
        else:
            out[k] = dg(str(v))
    return T(template).format(**out)


def errors(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.level == "error"]


def warnings(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.level == "warning"]


class InstructionError(ValueError):
    """A refused change. `code` is a REFUSALS key; `issues` lists what blocked a confirmation."""

    def __init__(self, code: str, issues: list[Issue] | None = None, **params):
        self.code, self.params, self.issues = code, params, issues or []
        super().__init__(REFUSALS[code].format(**params))

    def text(self, ui=None) -> str:
        return render(REFUSALS[self.code], self.params, ui)


@dataclass
class Context:
    """Everything validation needs, read once from the database (no network, no Claude)."""
    today: date
    held: dict[str, float]                  # units held now, from recorded trades
    known_symbols: set[str]
    prices: dict[str, dict]                 # symbol -> {ltp, market_as_of, source} (saved snapshot only)
    others: list[dict]                      # open instructions (draft / active / paused)


def build_context(db, today: date | None = None) -> Context:
    from nepse import portfolio
    tx = db.transactions()
    held = {}
    if not tx.empty:
        h = portfolio.compute_positions(tx).holdings
        held = {str(r.symbol): float(r.units) for r in h.itertuples()}
    prices = db.latest_prices()
    price_map = {} if prices.empty else {
        str(r.symbol): {"ltp": float(r.ltp), "market_as_of": r.market_as_of, "source": r.source}
        for r in prices.itertuples()}
    watch = db.watchlist()
    known = set(price_map) | (set(tx["symbol"]) if not tx.empty else set()) | (
        set(watch["symbol"]) if not watch.empty else set())
    others = [dict(r) for r in db.instructions(statuses=list(OPEN_STATUSES)).to_dict("records")]
    return Context(today or today_npt(), held, known, price_map, others)


# ------------------------------------------------------------------ text checks (independent of Claude)
_DEV = str.maketrans("०१२३४५६७८९", "0123456789")
_BELOW = re.compile(r"(<=?|≤|\bbelow\b|\bunder\b|\bless than\b|\blower than\b|\bor less\b|\bor lower\b|\bat most\b"
                    r"|\bfalls?\b|\bfell\b|\bdrops?\b|\bdropped\b|\bdips?\b|\bdeclines?\b|\bgoes down\b|\bcomes down\b"
                    r"|भन्दा\s*कम|भन्दा\s*तल|तल\s*झर|घट|झर)", re.I)
_ABOVE = re.compile(r"(>=?|≥|\babove\b|\bover\b|\bmore than\b|\bhigher than\b|\bgreater than\b|\bor more\b"
                    r"|\bor higher\b|\bat least\b|\brises?\b|\brose\b|\bclimbs?\b|\bgoes up\b|\bexceeds?\b"
                    r"|\bcrosses\b|\bjumps?\b|भन्दा\s*बढी|भन्दा\s*माथि|माथि\s*पुग|बढ|उक्लि)", re.I)


def _plain(text: str) -> str:
    """ASCII digits, no digit-group commas ('१,२००' and '1,200' -> '1200')."""
    t = (text or "").translate(_DEV)
    return re.sub(r"(?<=\d),(?=\d)", "", t)


def stated_directions(text: str) -> set[str]:
    """Which price directions the user's own words state: a subset of {'<=', '>='}.
    'reaches', 'hits', 'at' state neither."""
    t = _plain(text)
    out = set()
    if _BELOW.search(t):
        out.add("<=")
    if _ABOVE.search(t):
        out.add(">=")
    return out


def numbers_in_text(text: str) -> set[float]:
    return {float(n) for n in re.findall(r"\d+(?:\.\d+)?", _plain(text))}


def reconcile_operator(claude_op, text: str):
    """Accept Claude's direction only if the text states exactly that one direction; otherwise None (ask)."""
    stated = stated_directions(text)
    return claude_op if claude_op in OPERATORS and stated == {claude_op} else None


# ------------------------------------------------------------------ normalise raw fields
def _to_date(v) -> tuple[str | None, bool]:
    """(ISO date or None, was_bad). Accepts date objects and YYYY-MM-DD strings only."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, False
    if isinstance(v, datetime):
        return v.date().isoformat(), False
    if isinstance(v, date):
        return v.isoformat(), False
    try:
        return date.fromisoformat(str(v).strip()[:10]).isoformat(), False
    except ValueError:
        return None, True


def normalize(raw: dict) -> tuple[dict, list[Issue]]:
    """Coerce raw values (from Claude or the form) into the stored field types. Never raises: anything
    unusable becomes None plus an error Issue, so malformed AI output cannot break the page."""
    raw = raw if isinstance(raw, dict) else {}
    out, issues = {k: None for k in FIELDS}, []
    sym = raw.get("symbol")
    if isinstance(sym, str) and sym.strip():
        s = sym.strip().upper()
        if SYMBOL_RE.match(s):
            out["symbol"] = s
        else:
            issues.append(Issue("bad_symbol", "symbol", {"value": sym.strip()[:20]}))
    side = str(raw.get("side") or "").strip().upper()
    out["side"] = side if side in SIDES else None
    mode = str(raw.get("qty_mode") or "fixed").strip().lower()
    out["qty_mode"] = mode if mode in QTY_MODES else "fixed"
    if out["qty_mode"] == "fixed":
        q = raw.get("quantity")
        if q is not None and not (isinstance(q, str) and not q.strip()):
            try:
                qf = float(q)
                if qf.is_integer() and 1 <= qf <= MAX_UNITS:
                    out["quantity"] = int(qf)
                else:
                    issues.append(Issue("bad_quantity", "quantity", {"max": f"{MAX_UNITS:,}"}))
            except (TypeError, ValueError, OverflowError):
                issues.append(Issue("bad_quantity", "quantity", {"max": f"{MAX_UNITS:,}"}))
    p = raw.get("target_price")
    if p is not None and not (isinstance(p, str) and not p.strip()):
        try:
            pf = float(p)
            if 0 < pf <= MAX_PRICE and pf == pf:
                out["target_price"] = round(pf, 2)
            else:
                issues.append(Issue("bad_price", "target_price", {"max": f"{MAX_PRICE:,.0f}"}))
        except (TypeError, ValueError, OverflowError):
            issues.append(Issue("bad_price", "target_price", {"max": f"{MAX_PRICE:,.0f}"}))
    op = raw.get("operator")
    out["operator"] = op if op in OPERATORS else None
    for k in ("start_date", "expiry_date"):
        out[k], bad = _to_date(raw.get(k))
        if bad:
            issues.append(Issue("bad_date", k, {"value": str(raw.get(k))[:20]}))
    return out, issues


# ------------------------------------------------------------------ validation
def _fmt_units(x) -> str:
    return f"{x:,.0f}" if float(x).is_integer() else f"{x:,.2f}"


def _complete(f: dict) -> bool:
    need = ["symbol", "side", "operator", "target_price", "start_date", "expiry_date"]
    return all(f.get(k) is not None for k in need) and (f.get("qty_mode") == "all" or f.get("quantity"))


def validate(f: dict, ctx: Context, self_id: str | None = None) -> list[Issue]:
    """All field checks for one (normalised) instruction. Errors block activation; warnings must be ticked."""
    out: list[Issue] = []
    sym, side = f.get("symbol"), f.get("side")
    if not sym:
        out.append(Issue("missing_symbol", "symbol"))
    if not side:
        out.append(Issue("missing_side", "side"))
    if f.get("qty_mode") == "all":
        if side == "BUY":
            out.append(Issue("all_on_buy", "quantity"))
    elif not f.get("quantity"):
        out.append(Issue("missing_quantity", "quantity"))
    if f.get("target_price") is None:
        out.append(Issue("missing_price", "target_price"))
    if f.get("operator") not in OPERATORS:
        out.append(Issue("missing_operator", "operator"))
    start = date.fromisoformat(f["start_date"]) if f.get("start_date") else None
    expiry = date.fromisoformat(f["expiry_date"]) if f.get("expiry_date") else None
    if start is None:
        out.append(Issue("missing_start", "start_date"))
    if expiry is None:
        out.append(Issue("missing_expiry", "expiry_date"))
    if start and expiry and expiry < start:
        out.append(Issue("expiry_before_start", "expiry_date"))
    if expiry and expiry < ctx.today:
        out.append(Issue("expiry_past", "expiry_date", {"date": expiry.isoformat()}))
    if expiry and expiry > ctx.today + timedelta(days=round(365.25 * MAX_WINDOW_YEARS)):
        out.append(Issue("window_too_long", "expiry_date", {"years": MAX_WINDOW_YEARS}))
    if start and start < ctx.today and not (expiry and expiry < ctx.today):
        out.append(Issue("start_past", "start_date", {"date": start.isoformat()}))
    if start and expiry and (expiry - max(start, ctx.today)).days > LONG_WINDOW_DAYS:
        out.append(Issue("long_window", "expiry_date"))

    if sym and sym not in ctx.known_symbols:
        out.append(Issue("unknown_symbol", "symbol", {"symbol": sym}))
    if sym and side == "SELL":
        held = ctx.held.get(sym, 0.0)
        if held <= 0:
            out.append(Issue("no_holding", "quantity", {"symbol": sym}))
        elif f.get("qty_mode") == "fixed" and f.get("quantity") and f["quantity"] > held:
            out.append(Issue("sell_more_than_held", "quantity",
                             {"symbol": sym, "held": _fmt_units(held), "qty": _fmt_units(f["quantity"])}))
    price, op = f.get("target_price"), f.get("operator")
    snap = ctx.prices.get(sym) if sym else None
    if snap and price and op in OPERATORS:
        ltp = snap["ltp"]
        info = {"ltp": f"{ltp:,.2f}", "date": str(snap.get("market_as_of") or "unknown")[:10]}
        if (ltp <= price) if op == "<=" else (ltp >= price):
            out.append(Issue("condition_met_now", "target_price", info))
        if ltp > 0 and abs(price / ltp - 1) > FAR_FROM_PRICE:
            out.append(Issue("far_from_price", "target_price", info))
    out += find_conflicts(f, ctx, self_id)
    return out


def _window(f: dict) -> tuple[date, date]:
    return date.fromisoformat(f["start_date"]), date.fromisoformat(f["expiry_date"])


def _ranges_meet(op_a: str, p_a: float, op_b: str, p_b: float) -> bool:
    """Can price conditions A and B be true at the same price? (<= p is (0, p]; >= p is [p, inf))."""
    lo_a, hi_a = (0.0, p_a) if op_a == "<=" else (p_a, float("inf"))
    lo_b, hi_b = (0.0, p_b) if op_b == "<=" else (p_b, float("inf"))
    return max(lo_a, lo_b) <= min(hi_a, hi_b)


def find_conflicts(f: dict, ctx: Context, self_id: str | None = None) -> list[Issue]:
    """Duplicates and conflicts with the user's other open instructions (same stock, overlapping dates)."""
    if not _complete(f):
        return []
    out = []
    s0, e0 = _window(f)
    sells_total = f["quantity"] if f["side"] == "SELL" and f["qty_mode"] == "fixed" else 0
    for o in ctx.others:
        if o.get("id") == self_id or o.get("symbol") != f["symbol"] or not _complete(o):
            continue
        s1, e1 = _window(o)
        if max(s0, s1) > min(e0, e1):
            continue                                  # date windows do not overlap
        p = {"other": o["id"], "status": o["status"], "symbol": f["symbol"], "side": f["side"]}
        if o["side"] == f["side"] and o["side"] == "SELL" and o.get("qty_mode") == "fixed":
            sells_total += int(o["quantity"])
        if all(_same(o.get(k), f.get(k)) for k in FIELDS):
            out.append(Issue("duplicate", "", p))
        elif o["side"] == f["side"]:
            out.append(Issue("same_side_overlap", "", p))
        elif _ranges_meet(f["operator"], float(f["target_price"]), o["operator"], float(o["target_price"])):
            out.append(Issue("opposite_conflict", "", p))
    held = ctx.held.get(f["symbol"], 0.0)
    if f["side"] == "SELL" and f["qty_mode"] == "fixed" and held > 0 and f["quantity"] <= held < sells_total:
        out.append(Issue("combined_sells_exceed", "quantity",
                         {"symbol": f["symbol"], "total": _fmt_units(sells_total), "held": _fmt_units(held)}))
    return out


def _same(a, b) -> bool:
    if a is None or b is None or (isinstance(a, float) and pd.isna(a)) or (isinstance(b, float) and pd.isna(b)):
        return (a is None or (isinstance(a, float) and pd.isna(a))) and (b is None or (isinstance(b, float) and pd.isna(b)))
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        try:
            return abs(float(a) - float(b)) < 1e-9
        except (TypeError, ValueError):
            return False
    return str(a) == str(b)


def text_checks(f: dict, text: str) -> list[Issue]:
    """Warnings that compare Claude's fields with the user's own words (only for Claude-read drafts)."""
    out = []
    plain = _plain(text)
    nums = numbers_in_text(text)
    if f.get("symbol") and f["symbol"].lower() not in plain.lower():
        out.append(Issue("symbol_not_in_text", "symbol", {"symbol": f["symbol"]}))
    if f.get("quantity") and float(f["quantity"]) not in nums:
        out.append(Issue("number_not_in_text", "quantity", {"what": "quantity", "value": _fmt_units(f["quantity"])}))
    if f.get("target_price") and float(f["target_price"]) not in nums:
        out.append(Issue("number_not_in_text", "target_price", {"what": "price", "value": f"{f['target_price']:,.2f}"}))
    years = [int(y) for y in re.findall(r"\b(\d{4})\b", plain)]
    if any(2070 <= y <= 2099 for y in years):
        out.append(Issue("bs_date", "start_date"))
    elif (f.get("start_date") or f.get("expiry_date")) and not any(1990 <= y <= 2069 for y in years) \
            and re.search(r"[A-Za-z]{3,}\s+\d{1,2}|\d{1,2}\s+[A-Za-z]{3,}", plain):
        out.append(Issue("year_assumed", "expiry_date"))
    return out


def review_issues(row: dict, f: dict, ctx: Context) -> list[Issue]:
    """Everything the review form shows for a saved draft, errors first, each key once.
    For a Claude-read draft, a missing direction is reported as "unclear wording", and the text
    cross-checks apply only to fields the user has not changed from Claude's reading."""
    issues = validate(f, ctx, row.get("id"))
    if row.get("parsed_by") == "claude":
        if f.get("operator") is None:
            issues = [i for i in issues if i.code != "missing_operator"] + [Issue(
                "operator_unclear", "operator",
                {"price": f"{f['target_price']:,.2f}" if f.get("target_price") else "—"})]
        try:
            ai_fields, _ = normalize(json.loads(row.get("ai_raw") or "{}"))
        except (json.JSONDecodeError, TypeError):
            ai_fields = {}
        if ai_fields.get("start_date") is None and f.get("start_date") == (row.get("created_at") or "")[:10]:
            ai_fields["start_date"] = f["start_date"]   # start defaulted to the creation day on purpose
        unchanged = {k for k in FIELDS if _same(ai_fields.get(k), f.get(k))}
        dates_same = {"start_date", "expiry_date"} <= unchanged
        for i in text_checks(f, row.get("source_text") or ""):
            date_check = i.code in ("bs_date", "year_assumed")
            if (date_check and dates_same) or (not date_check and i.field in unchanged):
                issues.append(i)
    seen, out = set(), []
    for i in sorted(issues, key=lambda i: i.level != "error"):
        if i.key not in seen:
            seen.add(i.key)
            out.append(i)
    return out


# ------------------------------------------------------------------ human-readable summary
def summary(f: dict, ui=None) -> str:
    """One sentence describing exactly what the user confirms. `ui` (i18n.UI) translates; None = English."""
    T = ui.T if ui else (lambda s: s)
    npr = (lambda x: ui.npr(x, 2).replace("Rs. ", "").replace("रु. ", "")) if ui else (lambda x: f"{x:,.2f}")
    units = ui.units if ui else _fmt_units
    d = ui.date if ui else (lambda x: str(x))
    dash = "—"
    mode = "all" if f.get("qty_mode") == "all" else "fixed"
    return T(SUMMARY[mode]).format(
        side=T(SUMMARY_WORDS.get(f.get("side"), dash)) if f.get("side") else dash,
        qty=units(f["quantity"]) if f.get("quantity") else dash,
        symbol=f.get("symbol") or dash,
        op=T(SUMMARY_WORDS[f["operator"]]) if f.get("operator") in OPERATORS else dash,
        price=npr(f["target_price"]) if f.get("target_price") else dash,
        start=d(f["start_date"]) if f.get("start_date") else dash,
        expiry=d(f["expiry_date"]) if f.get("expiry_date") else dash)


# ------------------------------------------------------------------ Claude: sentence -> fields
PARSE_SYSTEM = """You read a NEPSE (Nepal Stock Exchange) investor's conditional trading instruction and
copy its parts into JSON. You are only a reader: never give advice, opinions, prices or forecasts, and
never fill in a value the text does not state. The text may be English or Nepali (Devanagari digits allowed).

For each separate instruction in the text return:
- symbol: the NEPSE ticker in uppercase. If a company name is used, give its ticker only if you are sure; else null.
- side: "BUY" or "SELL"; null if unclear.
- qty_mode: "all" only when the user says all of their shares (sell all / सबै); otherwise "fixed".
- quantity: the number of units as written; null if qty_mode is "all", if missing, or if it is a share of
  holdings ("half", "20%") or a rupee amount - never calculate it.
- target_price: the price in rupees as written; null if missing or relative ("10% above today").
- operator: "<=" only if the text says the price must fall to / be at or below it; ">=" only if it says rise
  to / at or above; "unclear" for words like "reaches", "hits", "touches", "at", or when it is not stated.
- start_date, expiry_date: YYYY-MM-DD in the Gregorian calendar, using the given today's date for relative
  phrases ("anytime in 2027" -> 2027-01-01 to 2027-12-31; "until 30 Dec" -> start today). If no start is
  given, use today. If no end is given, expiry_date is null. If a date has no year, use the next such date on
  or after today and say so in assumptions. If a date is in Bikram Sambat (e.g. 2083 Poush 15), do NOT
  convert it: set it to null and say so in assumptions.
- assumptions: short notes on anything you assumed or could not read.
If the text is not a conditional buy/sell instruction (for example a question asking for advice), return
an empty instructions list and say so briefly in note. Return at most 5 instructions."""

_NULLABLE = lambda t: {"anyOf": [{"type": t}, {"type": "null"}]}  # noqa: E731

PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "instructions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "symbol": _NULLABLE("string"),
                "side": {"anyOf": [{"type": "string", "enum": list(SIDES)}, {"type": "null"}]},
                "qty_mode": {"type": "string", "enum": list(QTY_MODES)},
                "quantity": _NULLABLE("number"),
                "target_price": _NULLABLE("number"),
                "operator": {"type": "string", "enum": [*OPERATORS, "unclear"]},
                "start_date": _NULLABLE("string"),
                "expiry_date": _NULLABLE("string"),
                "assumptions": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["symbol", "side", "qty_mode", "quantity", "target_price", "operator",
                         "start_date", "expiry_date", "assumptions"],
            "additionalProperties": False}},
        "note": {"type": "string"},
    },
    "required": ["instructions", "note"],
    "additionalProperties": False,
}


@dataclass
class ParsedDraft:
    fields: dict
    issues: list[Issue]          # from normalising Claude's values + the operator / text cross-checks
    assumptions: list[str]
    raw: dict                    # Claude's item exactly as returned (kept for the audit trail)


@dataclass
class ParseResult:
    drafts: list[ParsedDraft]
    note: str


def parse_instructions(text: str, today: date, api_key: str | None = None, model: str = ai.DEFAULT_MODEL,
                       client=None) -> ParseResult:
    """Claude reads the sentence; Python checks every field. Raises ai.AIUnavailable on any API problem or
    malformed reply (nothing is saved then)."""
    text = (text or "").strip()[:MAX_TEXT]
    user = f"Today's date (Nepal): {today.isoformat()}\n\nInstruction text:\n<<<\n{text}\n>>>"
    resp = ai.call_claude(PARSE_SYSTEM, user, api_key, model, max_tokens=4000, client=client,
                          output_config={"effort": "low",
                                         "format": {"type": "json_schema", "schema": PARSE_SCHEMA}})
    if getattr(resp, "stop_reason", None) == "max_tokens":
        raise ai.AIUnavailable("Claude's reply was cut off before it finished. Try a shorter instruction.")
    try:
        data = json.loads(ai.response_text(resp))
    except (json.JSONDecodeError, TypeError) as e:
        raise ai.AIUnavailable("Claude returned something that is not valid JSON. Try again.") from e
    if not isinstance(data, dict) or not isinstance(data.get("instructions", []), list):
        raise ai.AIUnavailable("Claude's reply did not have the expected shape. Try again.")
    drafts = []
    for item in [x for x in data.get("instructions", []) if isinstance(x, dict)][:MAX_PER_MESSAGE]:
        fields, issues = normalize(item)
        claude_op = item.get("operator")
        fields["operator"] = reconcile_operator(claude_op, text)
        if fields["operator"] is None:
            issues.append(Issue("operator_unclear", "operator",
                                {"price": f"{fields['target_price']:,.2f}" if fields.get("target_price") else "—"}))
        if fields["start_date"] is None and not any(i.code == "bad_date" and i.field == "start_date" for i in issues) \
                and not re.search(r"\b20[7-9]\d\b", _plain(text)):
            fields["start_date"] = today.isoformat()
        notes = [str(a)[:300] for a in item.get("assumptions", []) if isinstance(a, str)][:6]
        drafts.append(ParsedDraft(fields, issues, notes, item))
    note = data.get("note") if isinstance(data.get("note"), str) else ""
    return ParseResult(drafts, note[:500])


# ------------------------------------------------------------------ store (every change audited)
def _issue_codes(issues: list[Issue]) -> list[str]:
    return [i.key for i in issues]


def create_draft(db, fields: dict, source_text: str = "", parsed_by: str = "manual", ai_raw: dict | None = None,
                 assumptions: list[str] | None = None, issues: list[Issue] | None = None,
                 copied_from: str | None = None) -> str:
    """Save a new draft (never active). Returns its unique instruction id, e.g. TI-7F3A21BC."""
    f, _ = normalize(fields)
    details = {"parsed_by": parsed_by, "text": source_text[:MAX_TEXT], "fields": f,
               "issues": _issue_codes(issues or []), "assumptions": assumptions or []}
    if ai_raw is not None:
        details["ai_output"] = ai_raw
    if copied_from:
        details["copied_from"] = copied_from
    return db.insert_instruction(f, source_text=source_text[:MAX_TEXT], parsed_by=parsed_by,
                                 ai_raw=json.dumps(ai_raw, default=str) if ai_raw is not None else None,
                                 now=npt_iso(), details=details)


def get(db, instruction_id: str) -> dict:
    row = db.instruction(instruction_id)
    if row is None:
        raise InstructionError("not_found", id=instruction_id)
    return row


def fields_of(row: dict) -> dict:
    return {k: row.get(k) for k in FIELDS}


def save_edits(db, instruction_id: str, fields: dict) -> str:
    """Save changed terms. A draft stays a draft; an active or paused instruction goes back to draft and
    must be confirmed again. Cancelled / expired instructions cannot be edited. Returns the new status."""
    row = get(db, instruction_id)
    if row["status"] in TERMINAL_STATUSES:
        raise InstructionError("terminal", id=instruction_id, status=row["status"])
    new, _ = normalize(fields)
    old = fields_of(row)
    changes = {k: [old[k], new[k]] for k in FIELDS if not _same(old[k], new[k])}
    if not changes:
        return row["status"]
    to = "draft"
    ok = db.update_instruction(instruction_id, expected_status=row["status"], new_status=to,
                               changes={**new, "version": int(row["version"]) + 1, "confirmed_at": None,
                                        "confirmed_summary": None, "confirmed_version": None},
                               event="edited", now=npt_iso(),
                               details={"changes": changes, "from_status": row["status"],
                                        "version": int(row["version"]) + 1})
    if not ok:
        raise InstructionError("changed", id=instruction_id)
    return to


def confirm(db, instruction_id: str, acknowledged: set[str] | list[str], ctx: Context | None = None) -> str:
    """Activate a draft: Python re-checks everything now; no errors allowed and every warning ticked.
    Activation only records the user's confirmation - nothing is monitored or ordered in Phase 1."""
    row = get(db, instruction_id)
    if row["status"] != "draft":
        raise _transition_error(row, "active")
    ctx = ctx or build_context(db)
    issues = validate(fields_of(row), ctx, instruction_id)
    if errors(issues):
        raise InstructionError("invalid", errors(issues), id=instruction_id)
    missing = [w for w in warnings(issues) if w.key not in set(acknowledged)]
    if missing:
        raise InstructionError("unacknowledged", missing, id=instruction_id)
    text = summary(fields_of(row))
    ok = db.update_instruction(instruction_id, expected_status="draft", new_status="active",
                               changes={"confirmed_at": npt_iso(), "confirmed_summary": text,
                                        "confirmed_version": int(row["version"])},
                               event="confirmed", now=npt_iso(),
                               details={"summary": text, "version": int(row["version"]),
                                        "acknowledged_warnings": sorted(w.key for w in warnings(issues))})
    if not ok:
        raise InstructionError("changed", id=instruction_id)
    return text


def _transition_error(row: dict, to: str) -> InstructionError:
    if row["status"] in TERMINAL_STATUSES:
        return InstructionError("terminal", id=row["id"], status=row["status"])
    return InstructionError("transition", id=row["id"], status=row["status"], to=to)


def _move(db, instruction_id: str, to: str, reason: str = "", actor: str = "user") -> None:
    row = get(db, instruction_id)
    event = TRANSITIONS.get((row["status"], to))
    if event is None or event in ("confirmed", "edited", "triggered"):
        raise _transition_error(row, to)
    ok = db.update_instruction(instruction_id, expected_status=row["status"], new_status=to, changes={},
                               event=event, now=npt_iso(), actor=actor,
                               details={"reason": reason[:300]} if reason else {})
    if not ok:
        raise InstructionError("changed", id=instruction_id)


def reopen_for_edit(db, instruction_id: str) -> None:
    """Active / paused -> draft so the terms can be changed. It stays inactive until confirmed again."""
    row = get(db, instruction_id)
    if (row["status"], "draft") not in TRANSITIONS:
        raise _transition_error(row, "draft")
    ok = db.update_instruction(instruction_id, expected_status=row["status"], new_status="draft",
                               changes={"confirmed_at": None, "confirmed_summary": None, "confirmed_version": None},
                               event="edited", now=npt_iso(),
                               details={"reason": "reopened for editing", "from_status": row["status"]})
    if not ok:
        raise InstructionError("changed", id=instruction_id)


def pause(db, instruction_id: str) -> None:
    _move(db, instruction_id, "paused")


def resume(db, instruction_id: str, today: date | None = None) -> None:
    """Paused -> active. Refused (and marked expired) once the expiry date has passed."""
    row = get(db, instruction_id)
    today = today or today_npt()
    if row["status"] == "paused" and row.get("expiry_date") and date.fromisoformat(row["expiry_date"]) < today:
        _move(db, instruction_id, "expired", "expiry date passed", actor="system")
        raise InstructionError("terminal", id=instruction_id, status="expired")
    _move(db, instruction_id, "active")


def cancel(db, instruction_id: str, reason: str = "") -> None:
    _move(db, instruction_id, "cancelled", reason)


def copy_as_new(db, instruction_id: str) -> str:
    """Start a fresh draft from any instruction (the only way back from cancelled / expired)."""
    row = get(db, instruction_id)
    return create_draft(db, fields_of(row), source_text=row.get("source_text") or "", parsed_by="copy",
                        copied_from=instruction_id)


def expire_due(db, today: date | None = None) -> int:
    """Mark active / paused instructions whose expiry date (Nepal time) has passed as expired. Drafts stay
    editable (they cannot be activated with a past expiry anyway)."""
    today = today or today_npt()
    n = 0
    for r in db.instructions(statuses=list(LIVE_STATUSES)).itertuples():
        if r.expiry_date and date.fromisoformat(r.expiry_date) < today:
            if db.update_instruction(r.id, expected_status=r.status, new_status="expired", changes={},
                                     event="expired", now=npt_iso(), actor="system",
                                     details={"reason": f"expiry date {r.expiry_date} passed"}):
                n += 1
    return n
