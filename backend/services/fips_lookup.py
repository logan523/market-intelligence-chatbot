from __future__ import annotations
import csv
import hashlib
import logging
import os
import re
from typing import Iterable
logger = logging.getLogger(__name__)
EXPECTED_FIPS_CSV_SHA256 = 'b99e9479b4e85849f26e2a734b82b833af92b8f3e250099426584a2a9ba559ec'
_BY_NAME: dict[tuple[str, str], str] = {}
_BY_NAME_STATELESS: dict[str, list[str]] = {}
_BY_FIPS: dict[str, tuple[str, str]] = {}
_BY_SQUASHED: dict[tuple[str, str], str] = {}
_BY_SQUASHED_STATELESS: dict[str, list[str]] = {}
_re_nonalnum = re.compile('[^a-z0-9]')
_BY_NAME_CITY_OVERRIDE: dict[tuple[str, str], str] = {}
_INDEPENDENT_CITY_SUFFIX = ' city'

def carries_own_place_type(name: str) -> bool:
    return (name or '').strip().endswith(_INDEPENDENT_CITY_SUFFIX)
EXPECTED_CITY_CSV_SHA256 = '01f3862488deb371087dbff28770b6f7b536322de882bdececcabc85cca5e867'
_CITY_BY_STATE: dict[tuple[str, str], list[dict]] = {}
_CITY_STATELESS: dict[str, list[dict]] = {}
CITY_DOMINANCE_THRESHOLD = 0.9

def _csv_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    backend_dir = os.path.dirname(here)
    return os.path.join(backend_dir, 'data', 'us_counties.csv')

def _normalize_name(name: str) -> str:
    if not isinstance(name, str):
        return ''
    n = name.strip().lower()
    for suffix in (' county', ' co.', ' co', ' parish', ' city'):
        if n.endswith(suffix):
            n = n[:-len(suffix)]
            break
    n = re.sub('[.,]', '', n)
    n = re.sub('\\s+', ' ', n).strip()
    return n

def _check_csv_checksum(csv_file: str) -> None:
    expected = os.environ.get('EXPECTED_FIPS_CSV_SHA256', EXPECTED_FIPS_CSV_SHA256)
    if not expected:
        return
    try:
        with open(csv_file, 'rb') as fh:
            actual = hashlib.sha256(fh.read()).hexdigest()
        if actual != expected:
            logger.warning('FIPS CSV staleness check: us_counties.csv SHA256 mismatch. expected=%s actual=%s path=%s. If you intentionally updated the CSV, update EXPECTED_FIPS_CSV_SHA256 in services/fips_lookup.py (or set the env var).', expected[:12] + '...', actual[:12] + '...', csv_file)
    except Exception as e:
        logger.warning('FIPS CSV checksum probe failed: %s', e)

def load_counties_csv(path: str | None=None) -> int:
    global _BY_NAME, _BY_NAME_STATELESS, _BY_FIPS
    global _BY_SQUASHED, _BY_SQUASHED_STATELESS, _BY_NAME_CITY_OVERRIDE
    _BY_NAME = {}
    _BY_NAME_STATELESS = {}
    _BY_FIPS = {}
    _BY_SQUASHED = {}
    _BY_SQUASHED_STATELESS = {}
    _BY_NAME_CITY_OVERRIDE = {}
    csv_file = path or _csv_path()
    if not os.path.exists(csv_file):
        logger.warning('us_counties.csv not found at %s — FIPS lookup will return None', csv_file)
        return 0
    if path is None:
        _check_csv_checksum(csv_file)
    loaded = 0
    try:
        with open(csv_file, newline='', encoding='utf-8') as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                try:
                    fips = (row.get('fips') or '').strip()
                    county_name = (row.get('county_name') or '').strip()
                    state = (row.get('state') or '').strip().upper()
                    if not fips or not county_name or (not state):
                        continue
                    norm = _normalize_name(county_name)
                    if not norm:
                        continue
                    is_city = county_name.strip().lower().endswith(_INDEPENDENT_CITY_SUFFIX)
                    _prior = _BY_NAME.get((norm, state))
                    if _prior is None:
                        _BY_NAME[norm, state] = fips
                        if is_city:
                            _BY_NAME_CITY_OVERRIDE[norm, state] = fips
                    elif is_city:
                        _BY_NAME_CITY_OVERRIDE[norm, state] = fips
                    else:
                        _BY_NAME_CITY_OVERRIDE[norm, state] = _prior
                        _BY_NAME[norm, state] = fips
                    _BY_NAME_STATELESS.setdefault(norm, []).append(fips)
                    _BY_FIPS[fips] = (county_name, state)
                    squashed = _squash_name(norm)
                    if squashed:
                        _BY_SQUASHED.setdefault((squashed, state), fips)
                        _BY_SQUASHED_STATELESS.setdefault(squashed, []).append(fips)
                    loaded += 1
                except Exception as row_err:
                    logger.debug('Skipping bad row in us_counties.csv: %s', row_err)
        logger.info('FIPS lookup loaded %d county rows', loaded)
        _MIN_EXPECTED_ROWS = 3000
        if loaded < _MIN_EXPECTED_ROWS:
            logger.error('Phase 7O CSV completeness check: loaded %d rows, expected >=%d. us_counties.csv appears truncated. Bot will render raw `FIPS NNNNN` strings for any county not in the CSV. Refresh via scripts/build_counties_csv.py.', loaded, _MIN_EXPECTED_ROWS)
    except Exception as e:
        logger.warning('Failed reading us_counties.csv: %s', e)
    return loaded

def _squash_name(name: str) -> str:
    s = _re_nonalnum.sub('', (name or '').lower())
    for long_form, short in (('sainte', 'ste'), ('saint', 'st'), ('mount', 'mt'), ('fort', 'ft')):
        if s.startswith(long_form):
            s = short + s[len(long_form):]
            break
    return s

def string_to_fips(name: str, state_hint: str | None=None) -> str | None:
    norm = _normalize_name(name or '')
    if not norm:
        return None
    if state_hint:
        state_norm = state_hint.strip().upper()
        if (name or '').strip().lower().endswith(_INDEPENDENT_CITY_SUFFIX):
            city = _BY_NAME_CITY_OVERRIDE.get((norm, state_norm))
            if city:
                return city
            squashed_city = _squash_name(norm)
            for (_n, _s), _f in _BY_NAME_CITY_OVERRIDE.items():
                if _s == state_norm and _squash_name(_n) == squashed_city:
                    return _f
        hit = _BY_NAME.get((norm, state_norm))
        if hit:
            return hit
        return _BY_SQUASHED.get((_squash_name(norm), state_norm))
    hits = _BY_NAME_STATELESS.get(norm, [])
    if len(hits) == 1:
        return hits[0]
    if not hits:
        squashed = _BY_SQUASHED_STATELESS.get(_squash_name(norm), [])
        if len(squashed) == 1:
            return squashed[0]
    return None

def pad_fips(value: str | int | float | None) -> str | int | float | None:
    if value is None:
        return value
    try:
        return str(int(float(value))).zfill(5)
    except (ValueError, TypeError):
        return value

def fips_to_county_name(fips: str | int | float) -> str:
    if fips is None:
        return 'FIPS ?'
    fips_str: str | None = None
    if isinstance(fips, (int, float)):
        if isinstance(fips, float) and (fips != fips or fips != int(fips)):
            return f'FIPS {fips}'
        fips_str = str(int(fips))
    elif isinstance(fips, str):
        s = fips.strip()
        if not s:
            return 'FIPS ?'
        try:
            fips_str = str(int(float(s)))
        except (ValueError, TypeError):
            fips_str = s
    if fips_str is None:
        return 'FIPS ?'
    entry = _BY_FIPS.get(fips_str)
    if entry:
        name, state = entry
        return f'{name}, {state}'
    if len(fips_str) < 5:
        padded = fips_str.zfill(5)
        entry = _BY_FIPS.get(padded)
        if entry:
            name, state = entry
            return f'{name}, {state}'
    import logging
    logging.getLogger(__name__).warning('fips_to_county_name fallback for fips=%r (input type=%s)', fips, type(fips).__name__)
    return f'FIPS {fips_str}'

def fips_resolves(fips: str | int | float) -> bool:
    name = fips_to_county_name(fips)
    return not name.startswith('FIPS ')

def fips_to_county_name_strict(fips) -> str | None:
    if fips is None:
        return None
    fips_str: str | None = None
    if isinstance(fips, bool):
        return None
    if isinstance(fips, (int, float)):
        if isinstance(fips, float) and (fips != fips or fips != int(fips)):
            return None
        fips_str = str(int(fips))
    elif isinstance(fips, str):
        s = fips.strip()
        if not s:
            return None
        try:
            fips_str = str(int(float(s)))
        except (ValueError, TypeError):
            return None
    else:
        return None
    if not fips_str:
        return None
    if len(fips_str) > 5:
        return None
    if len(fips_str) < 5:
        fips_str = fips_str.zfill(5)
    if fips_str.endswith('000'):
        return None
    entry = _BY_FIPS.get(fips_str)
    if not entry:
        return None
    name, state = entry
    return f'{name}, {state}'

def disambiguate_county_with_state(name: str, state_hint: str | None=None) -> str | None:
    if not isinstance(name, str):
        return None
    norm = _normalize_name(name)
    if not norm:
        return None
    if state_hint:
        state_norm = state_hint.strip().upper()
        fips = _BY_NAME.get((norm, state_norm))
        if fips:
            entry = _BY_FIPS.get(fips)
            if entry:
                return f'{name.strip()}, {state_norm}'
    hits = _BY_NAME_STATELESS.get(norm, [])
    if len(hits) == 1:
        entry = _BY_FIPS.get(hits[0])
        if entry:
            _, state = entry
            return f'{name.strip()}, {state}'
    return None
_TX_WEST_FIPS: frozenset[str] = frozenset({'48011', '48045', '48065', '48069', '48075', '48087', '48111', '48117', '48129', '48153', '48171', '48189', '48191', '48195', '48205', '48211', '48233', '48295', '48341', '48345', '48357', '48359', '48375', '48381', '48393', '48421', '48437', '48483', '48017', '48107', '48115', '48125', '48169', '48219', '48263', '48279', '48303', '48305', '48369', '48433', '48445', '48501', '48003', '48033', '48103', '48135', '48151', '48165', '48173', '48227', '48235', '48253', '48301', '48317', '48329', '48335', '48353', '48383', '48389', '48415', '48431', '48451', '48461', '48475', '48495', '48043', '48109', '48141', '48229', '48243', '48377', '48105', '48267', '48271', '48323', '48413', '48435', '48443', '48465'})
_TX_EAST_FIPS: frozenset[str] = frozenset({'48005', '48037', '48063', '48067', '48073', '48159', '48183', '48199', '48203', '48225', '48241', '48245', '48315', '48347', '48351', '48365', '48373', '48387', '48401', '48403', '48405', '48419', '48423', '48457', '48459', '48499'})
_GA_METRO_ATLANTA_FIPS = frozenset({'13013', '13015', '13035', '13045', '13057', '13063', '13067', '13077', '13085', '13089', '13097', '13113', '13117', '13121', '13135', '13143', '13149', '13151', '13159', '13171', '13199', '13211', '13217', '13223', '13227', '13231', '13247', '13255', '13297'})
_SUBSTATE_REGION_FIPS: dict[tuple[str, str], frozenset[str]] = {('TX', 'West Texas'): _TX_WEST_FIPS, ('TX', 'East Texas'): _TX_EAST_FIPS, ('GA', 'Metro Atlanta'): _GA_METRO_ATLANTA_FIPS}
_SUBSTATE_REGION_ALIASES: dict[str, tuple[str, str]] = {'west tx': ('TX', 'West Texas'), 'west texas': ('TX', 'West Texas'), 'western tx': ('TX', 'West Texas'), 'western texas': ('TX', 'West Texas'), 'w tx': ('TX', 'West Texas'), 'wtx': ('TX', 'West Texas'), 'east tx': ('TX', 'East Texas'), 'east texas': ('TX', 'East Texas'), 'eastern tx': ('TX', 'East Texas'), 'eastern texas': ('TX', 'East Texas'), 'e tx': ('TX', 'East Texas'), 'near atlanta': ('GA', 'Metro Atlanta'), 'around atlanta': ('GA', 'Metro Atlanta'), 'outside atlanta': ('GA', 'Metro Atlanta'), 'metro atlanta': ('GA', 'Metro Atlanta'), 'atlanta metro': ('GA', 'Metro Atlanta'), 'atlanta area': ('GA', 'Metro Atlanta'), 'greater atlanta': ('GA', 'Metro Atlanta'), 'atlanta suburbs': ('GA', 'Metro Atlanta')}

def get_fips_by_region(state: str, region: str) -> list[str]:
    if not isinstance(state, str) or not isinstance(region, str):
        return []
    state_upper = state.strip().upper()
    region_lower = region.strip().lower()
    alias_target = _SUBSTATE_REGION_ALIASES.get(region_lower)
    if alias_target is not None:
        canonical_state, canonical_region = alias_target
        if canonical_state == state_upper:
            return sorted(_SUBSTATE_REGION_FIPS.get(alias_target, frozenset()))
    direct_key = (state_upper, region.strip())
    fips_set = _SUBSTATE_REGION_FIPS.get(direct_key)
    if fips_set:
        return sorted(fips_set)
    for (s, r), fset in _SUBSTATE_REGION_FIPS.items():
        if s == state_upper and r.lower() == region_lower:
            return sorted(fset)
    return []

def detect_substate_region(text: str) -> tuple[str, str] | None:
    if not isinstance(text, str) or not text.strip():
        return None
    text_lower = text.lower()
    for alias in sorted(_SUBSTATE_REGION_ALIASES.keys(), key=len, reverse=True):
        import re
        pattern = re.compile(f'(?:^|[\\s,.!?;:]){re.escape(alias)}(?:$|[\\s,.!?;:])', re.IGNORECASE)
        if pattern.search(text_lower):
            return _SUBSTATE_REGION_ALIASES[alias]
    return None

def extract_mentioned_fips(text: str, state_hint: str | None=None) -> list[str]:
    if not text:
        return []
    norm_text = text.lower()
    found_fips: list[str] = []
    seen: set[str] = set()
    candidates: Iterable[tuple[str, list[str]]]
    if state_hint:
        state_norm = state_hint.strip().upper()
        candidates = [(norm_name, [fips]) for (norm_name, state), fips in _BY_NAME.items() if state == state_norm]
    else:
        candidates = [(norm_name, fips_list) for norm_name, fips_list in _BY_NAME_STATELESS.items() if len(fips_list) == 1]
    for norm_name, fips_list in candidates:
        if len(norm_name) < 3:
            continue
        pattern = '\\b' + re.escape(norm_name) + '\\b'
        if re.search(pattern, norm_text):
            fips = fips_list[0]
            if fips not in seen:
                seen.add(fips)
                found_fips.append(fips)
    return found_fips
_STATE_NAMES_AS_COUNTIES = frozenset({'alabama', 'alaska', 'arkansas', 'california', 'colorado', 'connecticut', 'delaware', 'florida', 'hawaii', 'idaho', 'illinois', 'indiana', 'iowa', 'kansas', 'kentucky', 'louisiana', 'maine', 'maryland', 'massachusetts', 'michigan', 'minnesota', 'mississippi', 'missouri', 'montana', 'nebraska', 'nevada', 'ohio', 'oklahoma', 'oregon', 'pennsylvania', 'tennessee', 'texas', 'utah', 'vermont', 'virginia', 'washington', 'wisconsin', 'wyoming'})

def find_ambiguous_county_mentions(text: str, state_hint: str | None=None) -> list[str]:
    if not text:
        return []
    norm_text = text.lower()
    out: list[str] = []
    seen: set[str] = set()
    state_norm = state_hint.strip().upper() if state_hint else None
    for norm_name, fips_list in _BY_NAME_STATELESS.items():
        if len({_BY_FIPS[f][1] for f in fips_list if f in _BY_FIPS}) < 2:
            continue
        if len(norm_name) < 3:
            continue
        if norm_name in _STATE_NAMES_AS_COUNTIES:
            continue
        pattern = '\\b' + re.escape(norm_name) + '\\b'
        if not re.search(pattern, norm_text):
            continue
        if not _county_context_present(norm_name, norm_text, text):
            continue
        if state_norm and (norm_name, state_norm) in _BY_NAME:
            continue
        if norm_name in seen:
            continue
        seen.add(norm_name)
        out.append(norm_name)
    return out
from services.prose_county_guard import _COMMON_WORD_COUNTIES as _PROSE_COMMON_WORDS
from services.region_scope import _STATE_NAME_TO_ABBR as _ALL_STATE_NAMES
_ENGLISH_NOUN_COUNTIES = frozenset({'early', 'union', 'liberty', 'clay', 'white', 'worth', 'long', 'orange', 'green', 'coffee', 'cook', 'bacon', 'peach', 'banks', 'butts', 'hall', 'king', 'kings', 'forest', 'lake', 'valley', 'rich', 'love', 'power', 'story', 'chase', 'grant', 'noble', 'bell', 'brown', 'ware', 'warren', 'pike', 'park', 'summit', 'mineral', 'wells', 'bath'})
_VALUE_LANGUAGE_HOMOPHONES = frozenset(_PROSE_COMMON_WORDS) | _ENGLISH_NOUN_COUNTIES
_COUNTY_MARKER = re.compile('\\bcount(?:y|ies)\\b|\\bco\\.|\\bparish(?:es)?\\b|\\bborough(?:s)?\\b')
_STATE_NAME_AFTER = re.compile('^[\\s,]+(?:' + '|'.join(sorted((re.escape(n) for n in _ALL_STATE_NAMES), key=len, reverse=True)) + ')\\b', re.IGNORECASE)
_STATE_CODE_AFTER = re.compile('^[\\s,]+(?:' + '|'.join(sorted(_ALL_STATE_NAMES.values())) + ')\\b')

def states_for_county_name(norm_name: str, limit: int=3) -> list[str]:
    fips_list = _BY_NAME_STATELESS.get(_normalize_name(norm_name), [])
    states = sorted({_BY_FIPS[f][1] for f in fips_list if f in _BY_FIPS})
    return states[:limit]

def _county_context_present(norm_name: str, norm_text: str, raw_text: str | None=None) -> bool:
    if norm_name not in _VALUE_LANGUAGE_HOMOPHONES:
        return True
    pattern = '\\b' + re.escape(norm_name) + '\\b'
    for m in re.finditer(pattern, norm_text):
        after = norm_text[m.end():min(len(norm_text), m.end() + 30)]
        if _COUNTY_MARKER.search(after):
            return True
        before = norm_text[max(0, m.start() - 30):m.start()]
        if _COUNTY_MARKER.search(before):
            return True
        tail = min(len(norm_text), m.end() + 14)
        if _STATE_NAME_AFTER.search(norm_text[m.end():tail]):
            return True
        if raw_text and len(raw_text) == len(norm_text):
            if _STATE_CODE_AFTER.search(raw_text[m.end():tail]):
                return True
    return _is_capitalized_mention(raw_text or '', norm_name, mid_sentence_only=norm_name in _ENGLISH_NOUN_COUNTIES)

def _is_capitalized_mention(text: str, norm_name: str, *, mid_sentence_only: bool) -> bool:
    if not text:
        return False
    words = re.findall("[A-Za-z']+", text)
    if not any((w.islower() for w in words)):
        return False
    for m in re.finditer('\\b' + re.escape(norm_name) + '\\b', text, re.I):
        if not text[m.start():m.start() + 1].isupper():
            continue
        if mid_sentence_only:
            before = text[:m.start()].rstrip()
            if not before or before[-1] in '.!?':
                continue
        return True
    return False
_STATE_CODE_TO_NAME = {'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas', 'CA': 'California', 'CO': 'Colorado', 'CT': 'Connecticut', 'DE': 'Delaware', 'DC': 'the District of Columbia', 'FL': 'Florida', 'GA': 'Georgia', 'HI': 'Hawaii', 'ID': 'Idaho', 'IL': 'Illinois', 'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas', 'KY': 'Kentucky', 'LA': 'Louisiana', 'ME': 'Maine', 'MD': 'Maryland', 'MA': 'Massachusetts', 'MI': 'Michigan', 'MN': 'Minnesota', 'MS': 'Mississippi', 'MO': 'Missouri', 'MT': 'Montana', 'NE': 'Nebraska', 'NV': 'Nevada', 'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico', 'NY': 'New York', 'NC': 'North Carolina', 'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma', 'OR': 'Oregon', 'PA': 'Pennsylvania', 'RI': 'Rhode Island', 'SC': 'South Carolina', 'SD': 'South Dakota', 'TN': 'Tennessee', 'TX': 'Texas', 'UT': 'Utah', 'VT': 'Vermont', 'VA': 'Virginia', 'WA': 'Washington', 'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming'}

def _state_full(code: str) -> str:
    return _STATE_CODE_TO_NAME.get((code or '').strip().upper(), code)

def county_exists(name: str, state: str) -> bool:
    return string_to_fips(name, state_hint=state) is not None

def states_for_county(name: str) -> list[str]:
    norm = _normalize_name(name or '')
    if not norm:
        return []
    states = {_BY_FIPS[f][1] for f in _BY_NAME_STATELESS.get(norm, []) if f in _BY_FIPS}
    return sorted(states)

def suggest_counties_in_state(name: str, state: str, n: int=3, cutoff: float=0.6) -> list[str]:
    import difflib
    norm = _normalize_name(name or '')
    state_norm = (state or '').strip().upper()
    if not norm or not state_norm:
        return []
    in_state = [n for n, s in _BY_NAME if s == state_norm]
    matches = difflib.get_close_matches(norm, in_state, n=n, cutoff=cutoff)
    return [m.title() for m in matches]

def _normalize_city(name: str) -> str:
    if not isinstance(name, str):
        return ''
    n = name.strip().lower()
    n = re.sub("[.,']", '', n)
    n = re.sub('\\s+', ' ', n).strip()
    return n

def _city_csv_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    backend_dir = os.path.dirname(here)
    return os.path.join(backend_dir, 'static', 'us_cities_to_county.csv')

def load_cities_csv(path: str | None=None) -> int:
    global _CITY_BY_STATE, _CITY_STATELESS
    _CITY_BY_STATE = {}
    _CITY_STATELESS = {}
    csv_file = path or _city_csv_path()
    if not os.path.exists(csv_file):
        logger.warning('us_cities_to_county.csv not found at %s — city names will not resolve', csv_file)
        return 0
    if path is None and EXPECTED_CITY_CSV_SHA256:
        try:
            with open(csv_file, 'rb') as fh:
                actual = hashlib.sha256(fh.read()).hexdigest()
            if actual != EXPECTED_CITY_CSV_SHA256:
                logger.warning('us_cities_to_county.csv checksum mismatch (expected %s, got %s) — regenerate via scripts/build_city_county_csv.py and update EXPECTED_CITY_CSV_SHA256', EXPECTED_CITY_CSV_SHA256[:12], actual[:12])
        except Exception as e:
            logger.debug('City CSV checksum check skipped: %s', e)
    loaded = 0
    try:
        with open(csv_file, newline='', encoding='utf-8') as fh:
            for row in csv.DictReader(fh):
                try:
                    city = (row.get('city') or '').strip()
                    state = (row.get('state') or '').strip().upper()
                    fips = (row.get('fips') or '').strip()
                    if not city or len(state) != 2 or (not fips):
                        continue
                    norm = _normalize_city(city)
                    if not norm:
                        continue
                    entry = {'fips': fips.zfill(5), 'state': state, 'parcels': int(row.get('parcels') or 0), 'dominance': float(row.get('dominance') or 0.0)}
                    _CITY_BY_STATE.setdefault((norm, state), []).append(entry)
                    _CITY_STATELESS.setdefault(norm, []).append(entry)
                    loaded += 1
                except Exception as row_err:
                    logger.debug('Skipping bad city row: %s', row_err)
        for bucket in (_CITY_BY_STATE, _CITY_STATELESS):
            for entries in bucket.values():
                entries.sort(key=lambda e: -e['parcels'])
        logger.info('City crosswalk loaded %d rows', loaded)
    except Exception as e:
        logger.warning('Failed reading us_cities_to_county.csv: %s', e)
    return loaded
_COUNTY_CITY_SPLIT: dict[tuple[str, str], dict] = {}

def load_county_city_split(path: str | None=None) -> int:
    global _COUNTY_CITY_SPLIT
    _COUNTY_CITY_SPLIT = {}
    here = os.path.dirname(os.path.abspath(__file__))
    csv_file = path or os.path.join(os.path.dirname(here), 'static', 'county_city_split.csv')
    if not os.path.exists(csv_file):
        logger.info('county_city_split.csv absent — county/city asks disabled')
        return 0
    loaded = 0
    try:
        with open(csv_file, newline='', encoding='utf-8') as fh:
            for row in csv.DictReader(fh):
                name = (row.get('name') or '').strip()
                state = (row.get('state') or '').strip().upper()
                if not name or len(state) != 2:
                    continue
                _COUNTY_CITY_SPLIT[name, state] = {'county_fips': (row.get('county_fips') or '').strip(), 'city_fips': (row.get('city_fips') or '').strip(), 'county_share': float(row.get('county_share') or 0.0), 'county_listings': int(row.get('county_listings') or 0), 'city_listings': int(row.get('city_listings') or 0)}
                loaded += 1
    except Exception as e:
        logger.warning('Failed reading county_city_split.csv: %s', e)
    return loaded

def county_city_ambiguity(name: str, state: str) -> dict | None:
    norm = _normalize_name(name or '')
    state_norm = (state or '').strip().upper()
    if not norm or len(state_norm) != 2:
        return None
    raw = (name or '').strip().lower()
    if raw.endswith(_INDEPENDENT_CITY_SUFFIX) or raw.startswith('city of '):
        return None
    if raw.endswith(' county') or raw.endswith(' parish'):
        return None
    entry = _COUNTY_CITY_SPLIT.get((norm, state_norm))
    if not entry:
        return None
    share = entry.get('county_share') or 0.0
    if share >= CITY_DOMINANCE_THRESHOLD:
        return None
    county_row = _BY_FIPS.get(entry['county_fips'])
    label = county_row[0] if county_row else name.strip().title()
    return {'name': label, 'state': state_norm, 'county_fips': entry['county_fips'], 'city_fips': entry['city_fips'], 'county_share': share, 'county_listings': entry.get('county_listings', 0), 'city_listings': entry.get('city_listings', 0), 'question': f'**{label}, {state_norm}** is both a county and an independent city, and they are different places with different listings. Which did you mean — **{label} County, {state_norm}** or **{label} city, {state_norm}**?'}
_ASK_SIGNATURE = re.compile('\\*\\*(?P<label>[^*]+?),\\s*(?P<state>[A-Z]{2})\\*\\*\\s+is both a county and an independent city')
_CITY_ANSWER = re.compile('\\bcit(?:y|ies)\\b', re.I)
_COUNTY_ANSWER = re.compile('\\bcounty\\b', re.I)
_ASK_SIGNATURE_CITY_ELSEWHERE = re.compile('\\*\\*(?P<label>[^*]+?),\\s*(?P<state>[A-Z]{2})\\*\\*\\s+is both a county and the name of a city that sits in a different county \\((?P<city_county>[^()]+?)\\s+County\\)')

def comp_place_collision_question(place: str, state: str, city_county_label: str) -> str:
    return f'**{place}, {state}** is both a county and the name of a city that sits in a different county ({city_county_label} County). Which did you mean — comps across **{place} County, {state}**, or comps near the city of {place}, across **{city_county_label} County, {state}**?'

def names_a_foreign_place(message: str, pending_names) -> bool:
    if not message:
        return False
    pend = {_normalize_name(n) for n in pending_names or [] if n}
    pend_city = {_normalize_city(n) for n in pending_names or [] if n}
    norm_text = _normalize_name(message)
    if not norm_text:
        return False
    _state_tokens = {c.lower() for c in _STATE_CODE_TO_NAME}
    _state_tokens |= {n.lower() for n in _STATE_CODE_TO_NAME.values()}
    core = [t for t in re.split("[^A-Za-z']+", message) if t and t.lower() not in _REPLY_FILLER and (t.lower() not in _state_tokens)]
    is_sentence = len(core) >= 3
    for norm_name in _BY_NAME_STATELESS:
        if len(norm_name) < 3 or norm_name in pend:
            continue
        if not re.search('\\b' + re.escape(norm_name) + '\\b', norm_text):
            continue
        if not _county_context_present(norm_name, norm_text, message):
            continue
        if _is_capitalized_mention(message, norm_name, mid_sentence_only=False) or is_sentence:
            return True
    if is_sentence and _CITY_STATELESS:
        words = re.findall("[A-Za-z][A-Za-z']*", message)
        lower = [w.lower() for w in words]
        has_case = any((w.islower() for w in words)) and any((w[:1].isupper() for w in words))
        for i in range(len(words)):
            for n in (3, 2, 1):
                cand = ' '.join(words[i:i + n])
                if not cand:
                    continue
                norm = _normalize_city(cand)
                if not norm or norm not in _CITY_STATELESS or norm in pend_city or (norm in _state_tokens) or (n == 1 and cand.lower() in _REPLY_FILLER):
                    continue
                neighbor_state = i > 0 and lower[i - 1] in _state_tokens or (i + n < len(words) and lower[i + n] in _state_tokens)
                capitalized = has_case and words[i][:1].isupper()
                if n > 1 or neighbor_state or capitalized:
                    return True
    return False

def _last_ask_and_prior_question(conversation_history: list | None):
    if not conversation_history:
        return (None, None)
    for i in range(len(conversation_history) - 1, -1, -1):
        turn = conversation_history[i]
        if not isinstance(turn, dict):
            continue
        role = turn.get('role')
        if role == 'assistant':
            ask_text = str(turn.get('content') or '')
            for j in range(i - 1, -1, -1):
                prev = conversation_history[j]
                if isinstance(prev, dict) and prev.get('role') == 'user':
                    return (ask_text, str(prev.get('content') or ''))
            return (ask_text, None)
        if role == 'user':
            return (None, None)
    return (None, None)

def resolve_county_city_answer(message: str, conversation_history: list | None) -> str | None:
    if not message or not conversation_history:
        return None
    ask_text, prior_user = _last_ask_and_prior_question(conversation_history)
    m = _ASK_SIGNATURE.search(ask_text or '')
    city_county = None
    if not m:
        m = _ASK_SIGNATURE_CITY_ELSEWHERE.search(ask_text or '')
        if m:
            city_county = m.group('city_county').strip()
    if not m:
        return None
    label, state = (m.group('label').strip(), m.group('state'))
    wants_city = bool(_CITY_ANSWER.search(message))
    wants_county = bool(_COUNTY_ANSWER.search(message))
    if wants_city == wants_county:
        return None
    _pending_names = [label] + ([city_county] if city_county else [])
    if names_a_foreign_place(message, _pending_names):
        logger.info('county/city reachback DECLINED: %r names a place other than %r — treating as a new question, not a reply', message[:80], label)
        return None
    if not _is_bare_county_city_reply(message, label, state):
        logger.info('county/city reachback DECLINED: %r is not a bare county/city reply (substantive words beyond the choice) — treating as a new question', message[:80])
        return None
    qualified = f'{city_county} County, {state}' if wants_city and city_county else f"{label} {('city' if wants_city else 'County')}, {state}"
    if prior_user:
        full_name = _STATE_CODE_TO_NAME.get(state, '')
        alts = [re.escape(state)] + ([re.escape(full_name)] if full_name else [])
        trailing_state = '(?:\\s*,?\\s+(?:' + '|'.join(alts) + ')\\b)?'
        pattern = _mention_pattern(_normalize_name(label)) + trailing_state
        rewritten, n = re.subn(pattern, qualified, prior_user, count=1, flags=re.I)
        if n:
            return rewritten
    return qualified
_STATE_ASK_SIGNATURE = re.compile("There's an? (?P<name>[A-Za-z][A-Za-z .'-]*?) County in multiple states")
_STATE_ASK_MULTI_SIGNATURE = re.compile('Several of those county names \\((?P<names>[^)]+)\\) exist in multiple states')
_REPLY_FILLER = frozenset({'please', 'pls', 'thanks', 'thx', 'the', 'a', 'an', 'one', 'ones', 'state', 'in', 'of', 'for', 'i', 'we', 'it', 'is', 'was', 'mean', 'meant', 'meaning', 'want', 'wanted', 'looking', 'at', 'about', 'lets', "let's", 'do', 'did'})

def _state_word_tokens() -> set[str]:
    out = {c.lower() for c in _STATE_CODE_TO_NAME}
    for full in _STATE_CODE_TO_NAME.values():
        out.add(full.lower())
        out.update(full.lower().split())
    return out
_BARE_REPLY_FILLER = _REPLY_FILLER | frozenset({'county', 'counties', 'city', 'cities', 'parish', 'parishes', 'borough', 'how', 'what', 'whats', 'which', 'whichever', 'just', 'maybe', 'actually', 'show', 'me', 'my', 'you', 'your', 'us', 'there', 'that', 'this', 'those', 'these', 'and', 'or', 'but', 'well', 'ok', 'okay', 'yes', 'yeah', 'yep', 'nope', 'sure', 'go', 'with', 'using', 'use', 'try', 'any', 'all', 'both', 'either', 'instead', 'rather', 'prefer', 'prefers', 'preferred', 'like', 'from', 'on', 'to', 's', 'sorry', 'actually', 'guess', 'think', 'said', 'asking', 'asked', 'talking', 'referring', 'meaning'})

def _name_tokens(*values) -> set[str]:
    out: set[str] = set()
    for v in values:
        for item in v if isinstance(v, (list, tuple, set, frozenset)) else [v]:
            for w in re.split("[^A-Za-z']+", str(item or '')):
                if w:
                    out.add(w.lower())
    return out

def _reply_residue(message: str, allowed: set[str]) -> list[str]:
    residue: list[str] = []
    for tok in re.split("[^A-Za-z']+", message or ''):
        if not tok:
            continue
        w = tok.lower().strip("'")
        if w.endswith("'s"):
            w = w[:-2]
        if not w or w in _BARE_REPLY_FILLER or w in allowed:
            continue
        residue.append(w)
    return residue

def _is_bare_county_city_reply(message: str, label: str, state: str) -> bool:
    allowed = _name_tokens(label, state, _STATE_CODE_TO_NAME.get(state, ''))
    return not _reply_residue(message, allowed)

def _is_bare_state_reply(message: str, pending_names) -> bool:
    if not message:
        return False
    allowed = _state_word_tokens() | _name_tokens(list(pending_names or []))
    return not _reply_residue(message, allowed)

def _state_from_clarify_reply(message: str) -> str | None:
    from services.scope_inheritance import extract_state
    direct = extract_state(message)
    if direct:
        return direct
    tokens = [t for t in re.split('[^A-Za-z]+', message or '') if t]
    core = [t for t in tokens if t.lower() not in _REPLY_FILLER]
    if len(core) != 1:
        return None
    tok = core[0]
    if len(tok) == 2 and tok.upper() in _STATE_CODE_TO_NAME:
        return tok.upper()
    return extract_state(tok.title())

def resolve_state_answer(message: str, conversation_history: list | None) -> str | None:
    if not message or not conversation_history:
        return None
    ask_text, prior_user = _last_ask_and_prior_question(conversation_history)
    if not ask_text:
        return None
    m = _STATE_ASK_SIGNATURE.search(ask_text)
    if m:
        names = [m.group('name').strip()]
    else:
        m = _STATE_ASK_MULTI_SIGNATURE.search(ask_text)
        if not m:
            return None
        names = [n.strip() for n in m.group('names').split(',') if n.strip()]
    if not names or not prior_user:
        return None
    state = _state_from_clarify_reply(message)
    if not state:
        return None
    if len(message.split()) > 6:
        return None
    if names_a_foreign_place(message, names):
        logger.info('state-ask reachback DECLINED: %r names a place other than %s — treating as a new question, not a reply', message[:80], names)
        return None
    if not _is_bare_state_reply(message, names):
        logger.info('state-ask reachback DECLINED: %r is not a bare state reply (substantive words beyond the state) — treating as a new question', message[:80])
        return None
    rewritten = prior_user
    substituted = 0
    full_name = _STATE_CODE_TO_NAME.get(state, '')
    alts = [re.escape(state)] + ([re.escape(full_name)] if full_name else [])
    trailing_state = '(?:\\s*,?\\s+(?:' + '|'.join(alts) + ')\\b)?'
    for name in names:
        pattern = _mention_pattern(_normalize_name(name)) + trailing_state
        rewritten, n = re.subn(pattern, f'{name}, {state}', rewritten, count=1, flags=re.I)
        substituted += n
    if not substituted:
        return None
    return rewritten
_LONG_FORMS = {'st': 'saint', 'ste': 'sainte', 'mt': 'mount', 'ft': 'fort'}

def _mention_pattern(norm_name: str) -> str:
    tokens = norm_name.split()
    if not tokens:
        return '(?!)'
    head = tokens[0]
    long_form = _LONG_FORMS.get(head)
    first = f'(?:{re.escape(head)}|{re.escape(long_form)})' if long_form else re.escape(head)
    rest = ''.join(('[^a-z0-9]+' + re.escape(t) for t in tokens[1:]))
    return '\\b' + first + rest + '\\b'

def find_county_city_mention(text: str, state_hint: str | None=None) -> dict | None:
    if not text or not _COUNTY_CITY_SPLIT:
        return None
    norm_text = text.lower()
    state_norm = state_hint.strip().upper() if state_hint else None
    for (norm_name, state), _entry in sorted(_COUNTY_CITY_SPLIT.items()):
        if state_norm and state_norm != state:
            continue
        if not state_norm:
            fips_list = _BY_NAME_STATELESS.get(norm_name) or []
            if len({_BY_FIPS[f][1] for f in fips_list if f in _BY_FIPS}) != 1:
                continue
        pattern = _mention_pattern(norm_name)
        if not re.search(pattern, norm_text):
            continue
        if re.search(pattern + '\\s+(county|city)\\b', norm_text) or re.search('\\bcity of\\s+' + pattern, norm_text):
            continue
        hit = county_city_ambiguity(norm_name, state)
        if hit:
            return hit
    return None

def city_to_county(city: str, state_hint: str | None=None) -> dict | None:
    norm = _normalize_city(city)
    if not norm:
        return None
    state = (state_hint or '').strip().upper()
    if state and len(state) == 2:
        entries = _CITY_BY_STATE.get((norm, state)) or []
    else:
        entries = _CITY_STATELESS.get(norm) or []
    if not entries:
        return None
    total = sum((e['parcels'] for e in entries)) or 1
    best = entries[0]
    share = best['parcels'] / total
    return {'fips': best['fips'], 'state': best['state'], 'dominance': round(share, 4), 'confident': share >= CITY_DOMINANCE_THRESHOLD, 'alternatives': [{'fips': e['fips'], 'state': e['state'], 'parcels': e['parcels']} for e in entries[1:3]]}

def nonexistent_county_message(name: str, state: str) -> str | None:
    if not name or not state:
        return None
    norm = _normalize_name(name)
    state_norm = state.strip().upper()
    if not norm or len(state_norm) != 2:
        return None
    if county_exists(name, state_norm):
        return None
    if norm in _STATE_NAMES_AS_COUNTIES:
        return None
    label = name.strip().title()
    state_full = _state_full(state_norm)
    _city = city_to_county(name, state_hint=state_norm)
    if _city:
        _primary = fips_to_county_name_strict(_city['fips'])
        if _primary:
            _alts = [fips_to_county_name_strict(a['fips']) for a in _city['alternatives']]
            _alts = [a for a in _alts if a]
            if _alts and (not _city['confident']):
                return f'**{label}** is a city, not a county — and it straddles more than one: {_primary}' + ''.join((f' and {a}' for a in _alts)) + ". Tell me which county you want and I'll pull it."
            return f"**{label}** is a city in **{_primary}**, not a county of its own. Ask me about {_primary} and I'll pull the market there."
    other = [s for s in states_for_county(name) if s != state_norm]
    close = suggest_counties_in_state(name, state_norm)
    if other:
        other_full = ', '.join((_state_full(s) for s in other[:3]))
        msg = f"I couldn't find a **{label} County** in {state_full}. There is a {label} County in {other_full}"
        if close:
            msg += f" — or did you mean {', '.join(close)} in {state_full}?"
        else:
            msg += '.'
        return msg
    if close:
        return f"I couldn't find a **{label} County** in {state_full}. Did you mean {', '.join(close)}?"
    return None
load_counties_csv()
load_cities_csv()
load_county_city_split()
