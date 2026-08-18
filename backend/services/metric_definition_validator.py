from __future__ import annotations
import logging
import re
from dataclasses import dataclass
from typing import Final
logger = logging.getLogger(__name__)
_WINDOW: Final[int] = 200

@dataclass(frozen=True)
class Misdefinition:
    abbrev: str
    wrong: str
    correct: str
    at: int
from services.formula_inliner import FORMULAS as _CANON_FORMULAS
_METRICS: Final[tuple[tuple[str, str, tuple[str, ...]], ...]] = (('STR', f"Sell-Through Rate ({_CANON_FORMULAS['str']})", ('short-term rental', 'short term rental')), ('AR', f"Absorption Rate ({_CANON_FORMULAS['ar']})", ('augmented reality', 'accounts receivable', 'annual return')), ('MoS', f"Months of Supply ({_CANON_FORMULAS['mos']})", ('margin of safety', 'measure of success')), ('DOM', 'Days on Market (median sold date − list date)', ('document object model',)), ('PPA', 'Price Per Acre (price ÷ acres)', ('power purchase agreement', 'purchase price allocation')))
_CANONICAL_NAME: Final[dict[str, tuple[str, ...]]] = {'STR': ('sell-through', 'sell through'), 'AR': ('absorption rate',), 'MoS': ('months of supply',), 'DOM': ('days on market',), 'PPA': ('price per acre', '$/acre', 'per acre')}

def find_misdefinitions(text: str) -> list[Misdefinition]:
    if not text:
        return []
    low = text.lower()
    found: list[Misdefinition] = []
    for abbrev, correct, wrongs in _METRICS:
        abbrev_re = re.compile(f'\\b{re.escape(abbrev)}\\b', re.IGNORECASE)
        for wrong in wrongs:
            start = 0
            while True:
                at = low.find(wrong, start)
                if at == -1:
                    break
                start = at + len(wrong)
                window = text[max(0, at - _WINDOW):at]
                if not abbrev_re.search(window):
                    continue
                near = low[max(0, at - _WINDOW):min(len(low), at + _WINDOW)]
                if any((name in near for name in _CANONICAL_NAME.get(abbrev, ()))):
                    continue
                found.append(Misdefinition(abbrev, wrong, correct, at))
    return sorted(found, key=lambda m: m.at)

def maybe_append_correction(text: str) -> tuple[str, list[Misdefinition]]:
    findings = find_misdefinitions(text)
    if not findings:
        return (text, findings)
    seen: set[str] = set()
    lines: list[str] = []
    for f in findings:
        if f.abbrev in seen:
            continue
        seen.add(f.abbrev)
        lines.append(f'**{f.abbrev}** here means **{f.correct}** — not {f.wrong}.')
    correction = '\n\n> **Correction to the above:** ' + ' '.join(lines) + ' The figures shown are unaffected.'
    return (text + correction, findings)
