"""English / Nepali interface text and number formatting.

UI("ne").T(english) returns the Nepali text for an English UI string (falling back to English
if a string has no translation yet). Numbers keep Nepali grouping (12,34,567) and, in Nepali,
use Devanagari digits: रु. १२,३४,५६७. Only display text changes - never the numbers themselves.

Translations live in NE (see nepse/i18n_ne.py). tests/test_core.py checks that every T("...")
string used in app.py has a Nepali entry.
"""
from __future__ import annotations

import pandas as pd

from nepse import formatting
from nepse.i18n_ne import NE, NE_GLOSSARY

LANGS = {"en": "English", "ne": "नेपाली"}
_DIGITS = str.maketrans("0123456789", "०१२३४५६७८९")


class UI:
    def __init__(self, lang: str = "en"):
        self.lang = lang if lang in LANGS else "en"

    @property
    def ne(self) -> bool:
        return self.lang == "ne"

    def T(self, s: str) -> str:
        return NE.get(s, s) if self.ne else s

    def digits(self, s: str) -> str:
        return s.translate(_DIGITS) if self.ne else s

    def npr(self, x, decimals: int = 0, sign: bool = False) -> str:
        s = formatting.npr(x, decimals, sign=sign)
        return self.digits(s.replace("Rs.", "रु.")) if self.ne else s

    def pct(self, x, sign: bool = True) -> str:
        return self.digits(formatting.pct(x, sign=sign))

    def units(self, x) -> str:
        return self.digits(formatting.fmt_units(x))

    def num(self, x, spec: str) -> str:
        return self.digits(format(x, spec))

    def date(self, d) -> str:
        if d is None or (not isinstance(d, str) and pd.isna(d)):
            return formatting.MISSING
        return self.digits(str(pd.Timestamp(d).date()))

    def gloss(self, term: str) -> str:
        """Meaning of one glossary term (English key, e.g. 'Unrealized P/L') in the UI language."""
        from nepse.insights import GLOSSARY
        if self.ne and term in NE_GLOSSARY:
            return NE_GLOSSARY[term][1]
        return GLOSSARY[term]

    @property
    def glossary(self) -> dict[str, str]:
        from nepse.insights import GLOSSARY
        if not self.ne:
            return GLOSSARY
        return {NE_GLOSSARY.get(k, (k, v))[0]: NE_GLOSSARY.get(k, (k, v))[1] for k, v in GLOSSARY.items()}
