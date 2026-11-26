"""AI Financial Statement Analyzer for NEPSE company reports (PDF).

Three kinds of information, kept apart everywhere:
  1. Reported figures - extracted by Claude from the PDF, each with a page number and quote,
     then CHECKED in Python against that page's text (pypdf). Missing = None, never guessed.
  2. Calculated metrics - ratios and growth computed here in Python from (1).
  3. AI interpretation - Claude's summary / chat answers, based only on (1) and (2) or the PDF.

Results are cached by the PDF's SHA-256 + page selection, so the same file is not re-sent.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from dataclasses import dataclass

import pandas as pd

from nepse import ai

MAX_BYTES = 32 * 1024 * 1024   # Claude API request limit
MAX_PAGES = 100                # per analysis, to keep cost predictable

METRICS = {   # key -> label
    "revenue": "Revenue / total operating income",
    "net_interest_income": "Net interest income",
    "operating_profit": "Operating profit",
    "net_profit": "Net profit",
    "eps": "EPS (Rs. per share)",
    "total_assets": "Total assets",
    "total_liabilities": "Total liabilities",
    "total_equity": "Total equity",
    "operating_cash_flow": "Operating cash flow",
    "investing_cash_flow": "Investing cash flow",
    "financing_cash_flow": "Financing cash flow",
}
PER_SHARE = {"eps"}           # never scaled by the report's unit
UNITS = {"rupees": 1, "thousands": 1e3, "lakhs": 1e5, "millions": 1e6, "crores": 1e7, "billions": 1e9}


class StatementError(ValueError):
    pass


@dataclass
class PdfInfo:
    sha256: str
    n_pages: int
    page_texts: list[str]   # text layer per page ("" for scanned pages)


# ------------------------------------------------------------ PDF handling (pure Python)
def load_pdf(data: bytes) -> PdfInfo:
    if not data or not data[:1024].lstrip().startswith(b"%PDF"):
        raise StatementError("This file is not a PDF.")
    if len(data) > MAX_BYTES:
        raise StatementError("The PDF is larger than 32 MB. Upload a smaller file or only the statement pages.")
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise StatementError("The PDF is password-protected. Upload an unlocked copy.")
        texts = []
        for page in reader.pages:
            try:
                texts.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001 - one bad page should not stop the rest
                texts.append("")
    except StatementError:
        raise
    except Exception as e:  # noqa: BLE001
        raise StatementError(f"Could not read the PDF ({e}).") from e
    if not texts:
        raise StatementError("The PDF has no pages.")
    return PdfInfo(hashlib.sha256(data).hexdigest(), len(texts), texts)


def parse_pages(spec: str, n_pages: int) -> list[int]:
    """'1-5, 8' -> [1, 2, 3, 4, 5, 8] (1-based). Blank = all pages."""
    spec = (spec or "").strip()
    if not spec:
        pages = list(range(1, n_pages + 1))
    else:
        pages = set()
        for part in spec.replace(" ", "").split(","):
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
            if not m:
                raise StatementError(f"'{part}' is not a page or range like 3 or 10-25.")
            a, b = int(m.group(1)), int(m.group(2) or m.group(1))
            if a < 1 or b > n_pages or a > b:
                raise StatementError(f"Pages {part} are outside 1-{n_pages}.")
            pages.update(range(a, b + 1))
        pages = sorted(pages)
    if len(pages) > MAX_PAGES:
        raise StatementError(f"That is {len(pages)} pages; choose at most {MAX_PAGES} "
                             "(e.g. only the financial statement pages).")
    return pages


def subset_pdf(data: bytes, pages: list[int]) -> bytes:
    from pypdf import PdfReader, PdfWriter
    reader, writer = PdfReader(io.BytesIO(data)), PdfWriter()
    for p in pages:
        writer.add_page(reader.pages[p - 1])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def cache_key(info: PdfInfo, pages: list[int], kind: str) -> str:
    return f"stmt:{info.sha256}:{pages[0]}-{pages[-1]}:{len(pages)}:{kind}"


# ------------------------------------------------------------ checking a figure against its page
def _number_patterns(v: float) -> list[str]:
    v = abs(v)
    out = {f"{v:.2f}", f"{v:.1f}", f"{v:g}"}
    if float(v).is_integer():
        out.add(str(int(v)))
    return [s.rstrip("0").rstrip(".") if "." in s else s for s in out]


def check_on_page(value: float | None, page: int | None, page_texts: list[str]) -> str:
    """'verified' | 'not found on page' | 'no text on page' | 'no page given' | 'missing'."""
    if value is None:
        return "missing"
    if not page or not 1 <= page <= len(page_texts):
        return "no page given"
    text = page_texts[page - 1]
    if not text.strip():
        return "no text on page"
    flat = re.sub(r"(?<=\d),(?=\d{2,3}\b)", "", text)   # 12,34,567 / 1,234,567 -> 1234567
    for s in _number_patterns(value):
        if re.search(rf"(?<![\d.]){re.escape(s)}(?:\.0+)?(?![\d])", flat):
            return "verified"
    return "not found on page"


def build_figures(raw: dict, page_map: list[int], page_texts: list[str]) -> pd.DataFrame:
    """Claude's raw extraction -> one row per metric, in NPR, with original page numbers."""
    scale = UNITS.get(raw.get("unit"), 1)
    by_metric = {i["metric"]: i for i in raw.get("items", []) if i.get("metric") in METRICS}
    rows = []
    for key, label in METRICS.items():
        it = by_metric.get(key, {})
        sub_page = it.get("page")
        page = page_map[sub_page - 1] if isinstance(sub_page, int) and 1 <= sub_page <= len(page_map) else None
        k = 1 if key in PER_SHARE else scale
        cur, prev = it.get("current"), it.get("previous")
        rows.append({"metric": key, "label": label,
                     "reported_current": cur, "reported_previous": prev,
                     "current": cur * k if cur is not None else None,
                     "previous": prev * k if prev is not None else None,
                     "page": page, "quote": it.get("quote", ""),
                     "check": check_on_page(cur, page, page_texts)})
    return pd.DataFrame(rows)


# ------------------------------------------------------------ calculated metrics (Python only)
def _div(a, b, k=1.0):
    return None if a is None or b is None or pd.isna(a) or pd.isna(b) or b == 0 else a / b * k


def ratios(fig: pd.DataFrame) -> pd.DataFrame:
    f = fig.set_index("metric")
    g = lambda m, col: f.at[m, col] if m in f.index and pd.notna(f.at[m, col]) else None  # noqa: E731
    rows = []
    for name, num, den, k, how in (
            ("Net profit margin %", "net_profit", "revenue", 100, "net profit ÷ revenue"),
            ("Return on equity % (for the period)", "net_profit", "total_equity", 100, "net profit ÷ equity"),
            ("Return on assets % (for the period)", "net_profit", "total_assets", 100, "net profit ÷ assets"),
            ("Debt to equity (times)", "total_liabilities", "total_equity", 1, "liabilities ÷ equity"),
            ("Equity to assets %", "total_equity", "total_assets", 100, "equity ÷ assets")):
        rows.append({"ratio": name, "formula": how,
                     "current": _div(g(num, "current"), g(den, "current"), k),
                     "previous": _div(g(num, "previous"), g(den, "previous"), k)})
    return pd.DataFrame(rows)


def growth(fig: pd.DataFrame) -> pd.DataFrame:
    f = fig.dropna(subset=["current", "previous"])
    f = f[f["previous"] != 0]
    return pd.DataFrame({"metric": f["metric"], "label": f["label"],
                         "growth_pct": (f["current"] - f["previous"]) / f["previous"].abs() * 100}
                        ).reset_index(drop=True)


# ------------------------------------------------------------ Claude: extraction
_NUM = {"anyOf": [{"type": "number"}, {"type": "null"}]}
EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "company": {"type": "string"},
        "report_type": {"type": "string", "enum": ["annual", "quarterly", "other"]},
        "period_label": {"type": "string"},
        "previous_period_label": {"type": "string"},
        "unit": {"type": "string", "enum": list(UNITS)},
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {"metric": {"type": "string", "enum": list(METRICS)},
                           "current": _NUM, "previous": _NUM,
                           "page": {"anyOf": [{"type": "integer"}, {"type": "null"}]},
                           "quote": {"type": "string"}},
            "required": ["metric", "current", "previous", "page", "quote"],
            "additionalProperties": False}},
        "notes": {"type": "string"},
    },
    "required": ["company", "report_type", "period_label", "previous_period_label", "unit", "items", "notes"],
    "additionalProperties": False,
}

EXTRACT_SYSTEM = """You extract figures from a NEPSE-listed company's financial report (PDF).
- Copy numbers exactly as printed; never calculate, estimate or fill in a missing figure.
  If a figure is not in the document, set it to null. Losses / negative values are negative.
- `unit`: the unit the statements state ("Rs. in '000" = thousands, "in lakhs", "in crore", ...).
  EPS is always in rupees per share as printed.
- `current` = the latest period in the report; `previous` = the comparison column if printed.
- Keep period labels as written, including Nepali fiscal years and BS dates
  (e.g. "Q1 FY 2082/83, Ashwin end 2082").
- `page` = the page number within THIS document (1 = first page) where the current figure is;
  `quote` = the printed line containing it (short, copied verbatim).
- For banks and financial institutions, revenue = total operating income.
- Use `notes` for anything important, e.g. "unaudited", "restated", or a scanned/unclear page."""


def _doc_block(pdf: bytes, citations: bool = False) -> dict:
    b = {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                        "data": base64.standard_b64encode(pdf).decode()},
         "cache_control": {"type": "ephemeral"}}
    if citations:
        b["citations"] = {"enabled": True}
    return b


def extract(pdf: bytes, api_key: str | None = None, model: str = ai.DEFAULT_MODEL, client=None) -> dict:
    content = [_doc_block(pdf), {"type": "text", "text": "Extract the figures."}]
    resp = ai.call_claude(EXTRACT_SYSTEM, content, api_key, model, max_tokens=8000, client=client,
                          output_config={"format": {"type": "json_schema", "schema": EXTRACT_SCHEMA}})
    if getattr(resp, "stop_reason", None) == "max_tokens":
        raise ai.AIUnavailable("Claude's answer was cut off. Try fewer pages.")
    try:
        return json.loads(ai.response_text(resp))
    except json.JSONDecodeError as e:
        raise ai.AIUnavailable("Claude returned something that is not valid JSON. Try again.") from e


# ------------------------------------------------------------ Claude: interpretation
def analysis_payload(raw: dict, fig: pd.DataFrame, rat: pd.DataFrame, gro: pd.DataFrame) -> dict:
    clean = lambda df: df.astype(object).where(df.notna(), None).to_dict("records")  # noqa: E731
    return {"company": raw.get("company"), "report_type": raw.get("report_type"),
            "period": raw.get("period_label"), "previous_period": raw.get("previous_period_label"),
            "currency": "NPR (converted from the report's unit)", "report_unit": raw.get("unit"),
            "notes": raw.get("notes"),
            "reported_figures": clean(fig[["metric", "label", "current", "previous", "page", "check"]]),
            "missing_figures": fig.loc[fig["current"].isna(), "label"].tolist(),
            "calculated_ratios": clean(rat.round(2)), "growth_pct": clean(gro.round(2))}


SUMMARY_SYSTEM = f"""You explain a NEPSE company's financial report to a retail investor.
- Use ONLY the JSON. Do no new arithmetic; never invent figures, peers, industry averages or news.
- Cite the page for reported figures, e.g. "(p. 12)". Calculated ratios come from the app.
- Name missing figures and any figure whose check is not "verified" as needing a look in the PDF.
- Never tell the user to buy, sell or hold the stock, and give no price targets.
- Simple language, Markdown, concise. Sections:
### Executive summary
### Strengths
### Weaknesses
### Growth opportunities (only what the figures show)
### Risks
- End with exactly: "{ai.DISCLAIMER}" """


def summarize(payload: dict, api_key: str | None = None, model: str = ai.DEFAULT_MODEL,
              language: str = "English", client=None) -> str:
    user = f"Write in {language}. Report data:\n```json\n{json.dumps(payload, default=str, indent=1)}\n```"
    resp = ai.call_claude(SUMMARY_SYSTEM, user, api_key, model, max_tokens=3000, client=client)
    return ai.with_disclaimer(ai.response_text(resp))


CHAT_SYSTEM = f"""You answer questions about the attached financial report of a NEPSE company.
- Answer only from the document; if it does not say, reply that the report does not include it.
- Quote numbers exactly with their unit; do not compute new figures beyond simple comparisons.
- Never tell the user to buy, sell or hold the stock and give no price targets.
- Reply in the language of the question. Be concise. End with exactly: "{ai.DISCLAIMER}" """


def ask(pdf: bytes, history: list[dict], page_map: list[int], api_key: str | None = None,
        model: str = ai.DEFAULT_MODEL, client=None) -> tuple[str, list[int]]:
    """Answer the last user question in `history`. Returns (text, original page numbers cited)."""
    msgs = [{"role": m["role"], "content": m["content"]} for m in history[-12:]]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    msgs[0] = {"role": "user", "content": [_doc_block(pdf, citations=True),
                                           {"type": "text", "text": msgs[0]["content"]}]}
    resp = ai.call_claude(CHAT_SYSTEM, "", api_key, model, max_tokens=2000, client=client, messages=msgs)
    pages = set()
    for b in resp.content:
        for c in getattr(b, "citations", None) or []:
            p = getattr(c, "start_page_number", None)
            if isinstance(p, int) and 1 <= p <= len(page_map):
                pages.add(page_map[p - 1])
    return ai.with_disclaimer(ai.response_text(resp)), sorted(pages)
