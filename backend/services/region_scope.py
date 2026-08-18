from __future__ import annotations
import csv
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional
_REGION_MAP_PATH = Path(__file__).resolve().parent.parent / 'data' / 'region_maps.json'
_COUNTY_CENTROIDS_PATH = Path(__file__).resolve().parent.parent / 'data' / 'county_centroids.csv'
_DIR_TO_KEY = {'northern': 'northern', 'north': 'northern', 'southern': 'southern', 'south': 'southern', 'eastern': 'eastern', 'east': 'eastern', 'western': 'western', 'west': 'western', 'central': 'central', 'middle': 'central'}
_DIR_LABEL = {'northern': 'Northern', 'southern': 'Southern', 'eastern': 'Eastern', 'western': 'Western', 'central': 'Central'}
_COUNTY_FIELDS = ('county_name.keyword', 'county_name')
_STATE_NAME_TO_ABBR = {'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR', 'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE', 'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI', 'idaho': 'ID', 'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS', 'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD', 'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS', 'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV', 'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM', 'new york': 'NY', 'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK', 'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI', 'south carolina': 'SC', 'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX', 'utah': 'UT', 'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA', 'west virginia': 'WV', 'wisconsin': 'WI', 'wyoming': 'WY', 'district of columbia': 'DC'}
_ABBR_TO_NAME = {v: k for k, v in _STATE_NAME_TO_ABBR.items()}
_ABBRS = frozenset(_STATE_NAME_TO_ABBR.values())

@lru_cache(maxsize=1)
def _load_map() -> dict:
    try:
        data = json.loads(_REGION_MAP_PATH.read_text(encoding='utf-8'))
    except Exception:
        return {}
    regions = data.get('regions') if isinstance(data, dict) else None
    return regions if isinstance(regions, dict) else {}

@lru_cache(maxsize=1)
def _load_centroids() -> dict:
    out: dict = {}
    try:
        with open(_COUNTY_CENTROIDS_PATH, newline='', encoding='utf-8') as f:
            for row in csv.DictReader(f):
                st = (row.get('state') or '').strip().upper()
                co = (row.get('county') or '').strip()
                try:
                    lat, lon = (float(row['lat']), float(row['lon']))
                except (KeyError, ValueError, TypeError):
                    continue
                if st and co:
                    out.setdefault(st, {})[co] = (lat, lon)
    except Exception:
        return {}
    return out

def cardinal_region_counties(state: str, key: str) -> list:
    if key not in _DIR_LABEL:
        return []
    cents = _load_centroids().get((state or '').upper()) or {}
    if len(cents) < 3:
        return []
    axis = 1 if key in ('eastern', 'western') else 0
    vals = sorted((v[axis] for v in cents.values()))
    n = len(vals)
    if key == 'central':
        lo, hi = (vals[n // 3], vals[2 * n // 3])
        return sorted((c for c, v in cents.items() if lo <= v[0] <= hi))
    if key in ('northern', 'eastern'):
        cut = vals[2 * n // 3]
        return sorted((c for c, v in cents.items() if v[axis] >= cut))
    cut = vals[n // 3]
    return sorted((c for c, v in cents.items() if v[axis] <= cut))

def region_counties(state: str, key: str) -> list:
    entry = (_load_map().get(state) or {}).get(key) or {}
    counties = entry.get('counties')
    if isinstance(counties, list) and counties:
        return list(counties)
    return cardinal_region_counties(state, key)

def _region_label(state: str, key: str) -> Optional[str]:
    entry = (_load_map().get(state) or {}).get(key) or {}
    lbl = entry.get('label')
    return lbl if isinstance(lbl, str) and lbl else None

def parse_region(message: Optional[str]) -> Optional[tuple[str, str]]:
    named = detect_named_region(message)
    if named and region_counties(*named):
        return named
    phrase = detect_region_phrase(message)
    if phrase and region_counties(*phrase):
        return phrase
    return None

def _clause_field(c: Any, ops: tuple, target_fields) -> bool:
    if not isinstance(c, dict):
        return False
    for op in ops:
        body = c.get(op)
        if isinstance(body, dict) and any((f in target_fields for f in body)):
            return True
    return False

def _is_county_clause(c: Any) -> bool:
    return _clause_field(c, ('term', 'terms'), _COUNTY_FIELDS)

def _is_situsstate_clause(c: Any) -> bool:
    return _clause_field(c, ('term', 'terms'), ('situsstate',))

def _is_fips_clause(c: Any) -> bool:
    return _clause_field(c, ('term', 'terms'), ('fips',))

def apply_region_scope(dsl: Any, message: Optional[str], *, state_field: str='situsstate', county_field: str='county_name.keyword', fips_field: Optional[str]=None, fips_as_int: bool=False) -> Any:
    if not isinstance(dsl, dict):
        return dsl
    parsed = parse_region(message)
    if not parsed:
        return dsl
    state, key = parsed
    counties = region_counties(state, key)
    if not counties:
        return dsl
    region_fips: list = []
    if fips_field:
        from services.fips_lookup import string_to_fips
        for c in counties:
            try:
                f = string_to_fips(c, state)
            except Exception:
                f = None
            if f:
                region_fips.append(int(f) if fips_as_int else f)
        if not region_fips:
            logger.warning('region scope %s/%s: no FIPS resolved for %d county name(s); leaving DSL unscoped rather than emptying it', state, key, len(counties))
            return dsl
    q = dsl.get('query')
    if not isinstance(q, dict):
        q = {}
    if 'bool' not in q:
        inner = {k: v for k, v in q.items()}
        q = {'bool': {'must': [inner]} if inner else {}}
    dsl['query'] = q
    b = q.get('bool')
    if not isinstance(b, dict):
        b = {}
        q['bool'] = b
    _state_fields = ('state', 'situsstate', state_field) if fips_field else (state_field,)

    def _is_state_clause(c: Any) -> bool:
        return _clause_field(c, ('term', 'terms'), _state_fields)
    for slot in ('filter', 'must'):
        arr = b.get(slot)
        if isinstance(arr, dict):
            arr = [arr]
        if isinstance(arr, list):
            b[slot] = [c for c in arr if not (_is_county_clause(c) or _is_situsstate_clause(c) or _is_state_clause(c) or _is_fips_clause(c))]
    filt = b.get('filter')
    if not isinstance(filt, list):
        filt = []
    if fips_field:
        filt.append({'terms': {fips_field: region_fips}})
    else:
        filt.append({'term': {state_field: state}})
        filt.append({'terms': {county_field: list(counties)}})
    b['filter'] = filt
    return dsl

@lru_cache(maxsize=1)
def _any_region_re() -> 're.Pattern[str]':
    dirs = 'northern|north|southern|south|eastern|east|western|west|central|middle'
    toks: list[str] = []
    for name, abbr in _STATE_NAME_TO_ABBR.items():
        toks.append(re.escape(name))
        toks.append(re.escape(abbr.lower()))
    toks.sort(key=len, reverse=True)
    return re.compile('\\b(' + dirs + ')\\s+(' + '|'.join(toks) + ')\\b')

def detect_region_phrase(message: Optional[str]) -> Optional[tuple[str, str]]:
    if not message or not isinstance(message, str):
        return None
    m = _any_region_re().search(message.lower())
    if not m:
        return None
    if f'{m.group(1)} {m.group(2)}' in _STATE_NAME_TO_ABBR:
        return None
    key = _DIR_TO_KEY.get(m.group(1))
    tok = m.group(2)
    abbr = tok.upper() if tok.upper() in _ABBRS else _STATE_NAME_TO_ABBR.get(tok)
    if not abbr or not key:
        return None
    return (abbr, key)

@lru_cache(maxsize=1)
def _named_alias_index() -> list:
    idx: list = []
    for st, regions in _load_map().items():
        for key, entry in (regions or {}).items():
            if isinstance(entry, dict):
                for alias in entry.get('aliases') or []:
                    if isinstance(alias, str) and alias.strip():
                        idx.append((alias.strip().lower(), st, key))
    idx.sort(key=lambda x: -len(x[0]))
    return idx

def detect_named_region(message: Optional[str]) -> Optional[tuple[str, str]]:
    if not message or not isinstance(message, str):
        return None
    t = message.lower()
    for alias, st, key in _named_alias_index():
        if re.search('\\b' + re.escape(alias) + '\\b', t):
            return (st, key)
    return None

def state_display_name(state: Optional[str]) -> Optional[str]:
    if not state:
        return None
    name = _ABBR_TO_NAME.get(state.upper())
    return name.title() if name else state

def dsl_situsstate(dsl: Any) -> Optional[str]:
    if not isinstance(dsl, dict):
        return None
    b = (dsl.get('query') or {}).get('bool') or {}
    for slot in ('filter', 'must'):
        arr = b.get(slot)
        if isinstance(arr, dict):
            arr = [arr]
        for c in arr or []:
            if isinstance(c, dict):
                t = c.get('term')
                if isinstance(t, dict) and isinstance(t.get('situsstate'), str):
                    return t['situsstate']
    return None

def label_for_counties(state: Optional[str], counties) -> Optional[str]:
    if not counties:
        return None
    target = set(counties)
    m = _load_map()
    states = [state] if state in m else list(m.keys())
    for st in states:
        for key, entry in (m.get(st) or {}).items():
            cs = entry.get('counties')
            if isinstance(cs, list) and set(cs) == target:
                return entry.get('label') or f'{key.title()} {st}'
    if state:
        sn = state_display_name(state)
        for key, pfx in _DIR_LABEL.items():
            if set(cardinal_region_counties(state, key)) == target:
                return f'{pfx} {sn}' if sn else f'{pfx} {state.upper()}'
    return None
