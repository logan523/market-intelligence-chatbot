from __future__ import annotations
import logging
import re
from typing import Any, Final, Optional
logger = logging.getLogger(__name__)
_INTERROGATIVE: Final[re.Pattern] = re.compile('^\\s*(is|are|was|were|does|do|did|will|can)\\b', re.IGNORECASE)
_BACKREF: Final[re.Pattern] = re.compile('\\b(this|that|these|those|it|above|shown|prior|previous|last)\\b', re.IGNORECASE)
_LAND_WORD: Final[re.Pattern] = re.compile('\\bland\\b', re.IGNORECASE)
_SCOPE_MARKER: Final[re.Pattern] = re.compile('\\b(?:only|just|specifically|exclusively|filtered|restricted|not\\s+mixed|nothing\\s+else|alone)\\b', re.IGNORECASE)
_SCOPE_WINDOW: Final[int] = 30

def _asks_about_land_scope(message: str) -> bool:
    for m in _LAND_WORD.finditer(message):
        lo = max(0, m.start() - _SCOPE_WINDOW)
        hi = min(len(message), m.end() + _SCOPE_WINDOW)
        if _SCOPE_MARKER.search(message[lo:hi]):
            return True
    return bool(re.search('\\bland[\\s\\-]only\\b', message, re.IGNORECASE))
_HOMETYPE_FIELDS: Final[tuple[str, ...]] = ('mls_hometype.keyword', 'mls_hometype', 'hometype.keyword', 'hometype')

def is_scope_question(message: Optional[str]) -> bool:
    if not message:
        return False
    text = message.strip()
    if len(text) > 200:
        return False
    if not (_INTERROGATIVE.match(text) or text.endswith('?')):
        return False
    return bool(_BACKREF.search(text))

def _walk(node: Any):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)

def dsl_is_land_only(dsl: Optional[dict]) -> Optional[bool]:
    if not isinstance(dsl, dict):
        return None
    for node in _walk(dsl):
        for clause_key in ('term', 'terms', 'match', 'match_phrase'):
            clause = node.get(clause_key)
            if not isinstance(clause, dict):
                continue
            for field, value in clause.items():
                if field not in _HOMETYPE_FIELDS:
                    continue
                if isinstance(value, dict):
                    value = value.get('value')
                if isinstance(value, str):
                    return value.strip().casefold() == 'land'
                if isinstance(value, list):
                    vals = {str(v).strip().casefold() for v in value}
                    return vals == {'land'}
    return None

def build_scope_verdict(message: Optional[str], dsl: Optional[dict]=None) -> Optional[str]:
    if not is_scope_question(message):
        return None
    if _asks_about_land_scope(message or ''):
        verdict = dsl_is_land_only(dsl)
        if verdict is True:
            return '**Yes — land only.** Every figure below is filtered to land listings.'
        if verdict is False:
            return '**No — this is not land-only.** The query below covers other property types as well.'
        return None
    return _filter_verdict(message, dsl)

def _filter_verdict(message: str, dsl: Optional[dict]) -> Optional[str]:
    try:
        from services.frustration_verifier import extract_applied_filters_from_dsl, extract_complained_filter_names
    except Exception:
        return None
    asked = extract_complained_filter_names(message) or []
    if not asked:
        return None
    applied = extract_applied_filters_from_dsl(dsl) or set()
    if not applied:
        return None
    present = [f for f in asked if f in applied]
    missing = [f for f in asked if f not in applied]
    if present and (not missing):
        names = ', '.join(present)
        return f'**Yes — the {names} filter is applied** to everything below.'
    if missing and (not present):
        return None
    return None
