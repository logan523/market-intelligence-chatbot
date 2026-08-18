from __future__ import annotations
import re
from typing import Final, Iterable, Optional
_UNRENDERABLE_WITH_MARKET_RANKING: Final[dict[str, tuple[str, str, tuple[str, ...]]]] = {'out_of_state_owner': ('out-of-state ownership', "it comes from the parcel ownership records, which can't be ranked in the same table as market metrics like DOM and absorption rate", ('out[\\s\\-]of[\\s\\-]state', 'absentee')), 'vacancy_rate': ('vacancy rate', "it comes from the parcel records, which can't be ranked in the same table as market metrics", ('\\bvacan(?:t|cy)\\b',)), 'hold_period': ('hold period', "it comes from the parcel ownership records, which can't be ranked in the same table as market metrics", ('hold\\s+period', 'hold\\s+duration'))}

def unrendered_metrics(metrics_mentioned: Optional[Iterable[str]], rendered: Optional[str]) -> list[str]:
    if not metrics_mentioned or not rendered:
        return []
    text = rendered.lower()
    missing: list[str] = []
    for key in metrics_mentioned:
        entry = _UNRENDERABLE_WITH_MARKET_RANKING.get(str(key).strip().lower())
        if entry is None:
            continue
        _name, _why, present_patterns = entry
        if any((re.search(p, text, re.IGNORECASE) for p in present_patterns)):
            continue
        missing.append(str(key).strip().lower())
    return missing

def build_unrendered_note(missing: Iterable[str]) -> Optional[str]:
    entries = [_UNRENDERABLE_WITH_MARKET_RANKING[k] for k in missing if k in _UNRENDERABLE_WITH_MARKET_RANKING]
    if not entries:
        return None
    if len(entries) == 1:
        name, why, _ = entries[0]
        return f"**{name.capitalize()} isn't in the table above** — {why}."
    names = ', '.join((e[0] for e in entries[:-1])) + f' and {entries[-1][0]}'
    return f"**{names.capitalize()} aren't in the table above** — they come from the parcel records, which can't be ranked alongside market metrics."

def append_unrendered_note(response: str, metrics_mentioned: Optional[Iterable[str]]) -> str:
    if not response:
        return response
    missing = unrendered_metrics(metrics_mentioned, response)
    note = build_unrendered_note(missing)
    if not note or note in response:
        return response
    out = response if response.endswith('\n') else response + '\n'
    return out + '\n' + note
