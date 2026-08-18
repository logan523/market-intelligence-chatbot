from __future__ import annotations
import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional
from services.dangling_connective import is_orphaned_opener, strip_leading_connective
from services.region_scope import _ABBRS
_US_COUNTIES = Path(__file__).resolve().parent.parent / 'data' / 'us_counties.csv'
_COUNTY_WORD = re.compile('\\b([A-Z][a-zA-Z]+(?:\\s[A-Z][a-zA-Z]+)?)\\s+County\\b')
_COUNTY_STATE = re.compile('\\b([A-Z][a-zA-Z]+(?:\\s[A-Z][a-zA-Z]+)?),\\s*([A-Z]{2})\\b')
_COMMON_WORD_COUNTIES = frozenset({'early', 'union', 'liberty', 'clay', 'white', 'worth', 'long', 'orange', 'green', 'greene', 'coffee', 'cook', 'bacon', 'peach', 'banks', 'butts', 'hall', 'jones', 'king', 'kings', 'forest', 'lake', 'valley', 'rich', 'love', 'power', 'story', 'chase', 'grant', 'noble', 'bell', 'brown', 'smith', 'davis', 'kent', 'york', 'hancock', 'marion', 'morgan', 'harris', 'hart', 'heard', 'henry', 'jasper', 'lee', 'miller', 'mitchell', 'monroe', 'montgomery', 'newton', 'pike', 'putnam', 'randolph', 'richmond', 'stephens', 'stewart', 'talbot', 'taylor', 'terrell', 'thomas', 'turner', 'walker', 'walton', 'ware', 'warren', 'wayne', 'webster', 'wheeler', 'crawford', 'decatur', 'evans', 'floyd', 'irwin', 'calhoun', 'carroll', 'clark', 'clarke', 'maintainer', 'perry', 'scott', 'sherman', 'baker', 'gordon', 'graham', 'hamilton', 'howard', 'hughes', 'lewis', 'mason', 'macon', 'washington', 'jefferson', 'lincoln', 'adams', 'jackson', 'madison', 'franklin', 'wilson', 'marshall', 'carter', 'kennedy', 'polk', 'pierce', 'dade', 'douglas'})
_DIGIT_WINDOW = 45
_CONNECTOR = re.compile('^[\\s,]*(?:and|or|&|/|,)?[\\s,]*$', re.IGNORECASE)
_ANAPHORA = re.compile('^\\s*(it|this|these|that|its|they|those)\\b', re.IGNORECASE)

@lru_cache(maxsize=64)
def _state_counties(state: str) -> frozenset:
    out: set = set()
    try:
        with open(_US_COUNTIES, newline='', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                if (row.get('state') or '').strip().upper() == (state or '').upper():
                    nm = (row.get('county_name') or '').strip()
                    if nm:
                        out.add(nm.lower())
    except Exception:
        return frozenset()
    return frozenset(out)

@lru_cache(maxsize=64)
def _state_county_re(state: str) -> Optional['re.Pattern[str]']:
    names = sorted(_state_counties(state), key=len, reverse=True)
    if not names:
        return None
    alt = '|'.join((re.escape(n) for n in names))
    return re.compile('\\b(' + alt + ')\\b', re.IGNORECASE)

def _norm(name: str) -> str:
    n = (name or '').strip()
    if ',' in n:
        n = n.split(',')[0].strip()
    n = re.sub('\\s+County$', '', n, flags=re.IGNORECASE)
    return n.lower()

def _digit_near(prose: str, start: int, end: int) -> bool:
    lo = max(0, start - _DIGIT_WINDOW)
    hi = min(len(prose), end + _DIGIT_WINDOW)
    return bool(re.search('\\d', prose[lo:start]) or re.search('\\d', prose[end:hi]))

def _gazetteer_mentions(prose: str, state: str) -> set:
    rex = _state_county_re(state)
    if not rex:
        return set()
    hits = [(m.start(), m.end(), m.group(0).lower()) for m in rex.finditer(prose)]
    kept: set = set()
    for i, (s, e, nm) in enumerate(hits):
        if nm in _COMMON_WORD_COUNTIES:
            continue
        if _digit_near(prose, s, e):
            kept.add(nm)
            continue
        prev_run = i > 0 and _CONNECTOR.match(prose[hits[i - 1][1]:s]) is not None
        next_run = i < len(hits) - 1 and _CONNECTOR.match(prose[e:hits[i + 1][0]]) is not None
        if prev_run or next_run:
            kept.add(nm)
    return kept

def prose_counties(prose: str, state: Optional[str]) -> set:
    gaz = _state_counties(state) if state else None
    mentions: set = set()
    for m in _COUNTY_WORD.finditer(prose):
        nm = m.group(1).strip().lower()
        if gaz is None or nm in gaz:
            mentions.add(nm)
    for m in _COUNTY_STATE.finditer(prose):
        if m.group(2) in _ABBRS:
            nm = m.group(1).strip().lower()
            if gaz is None or nm in gaz:
                mentions.add(nm)
    if state:
        mentions |= _gazetteer_mentions(prose, state)
    return mentions

def find_offtable_counties(prose: str, table_counties, state: Optional[str]) -> set:
    tset = {_norm(c) for c in table_counties or []}
    return {c for c in prose_counties(prose, state) if c and c not in tset}

def _drop_offtable_sentences(prose: str, table_counties, state: Optional[str]) -> str:
    out_lines: list = []
    for line in prose.split('\n'):
        stripped = line.lstrip()
        if not line.strip() or stripped.startswith('|') or stripped.startswith('#'):
            out_lines.append(line)
            continue
        kept: list = []
        prev_dropped = False
        for sent in re.split('(?<=[.!?])\\s+', line):
            if find_offtable_counties(sent, table_counties, state):
                prev_dropped = True
                continue
            if prev_dropped:
                if _ANAPHORA.match(sent) or is_orphaned_opener(sent):
                    prev_dropped = True
                    continue
                sent = strip_leading_connective(sent)
            prev_dropped = False
            kept.append(sent)
        joined = ' '.join(kept).strip()
        if joined:
            out_lines.append(joined)
    text = '\n'.join(out_lines)
    return re.sub('\\n{3,}', '\n\n', text).strip()

def guard_prose(prose: str, table_counties, state: Optional[str], disclosure: Optional[str]=None, table_block: Optional[str]=None, lead_line: Optional[str]=None) -> 'tuple[str, set]':
    if not isinstance(prose, str) or not prose.strip():
        return (prose, set())
    off = find_offtable_counties(prose, table_counties, state)
    if table_block and str(table_block).strip():
        parts = [str(p).strip() for p in (disclosure, lead_line, table_block) if p and str(p).strip()]
        return ('\n\n'.join(parts), off)
    body = _drop_offtable_sentences(prose, table_counties, state) if off else prose
    if disclosure:
        disclosure = disclosure.strip()
        if not body.lstrip().startswith(disclosure):
            body = f'{disclosure}\n\n{body}'
    return (body, off)
