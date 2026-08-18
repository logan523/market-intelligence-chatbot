from __future__ import annotations
import logging
import re
from dataclasses import dataclass
from typing import Optional
logger = logging.getLogger(__name__)

class GeoResolveError(Exception):
    pass

class MalformedAnchorError(GeoResolveError):
    pass

class APNNotFoundError(GeoResolveError):

    def __init__(self, message: str, *, county: Optional[str]=None, found_in: Optional[list]=None):
        super().__init__(message)
        self.county = county
        self.found_in = found_in or []

class AddressNotFoundError(GeoResolveError):
    pass

class AmbiguousAnchorError(GeoResolveError):

    def __init__(self, message: str, candidates: list[dict]):
        super().__init__(message)
        self.candidates = candidates

class AmbiguousAPNError(GeoResolveError):

    def __init__(self, message: str, *, apn: str, candidates: list[dict]):
        super().__init__(message)
        self.apn = apn
        self.candidates = candidates

@dataclass(frozen=True)
class ResolvedAnchor:
    lat: float
    lon: float
    anchor_type: str
    source: Optional[dict] = None
    raw_apn: Optional[str] = None

def _is_valid_lat(lat) -> bool:
    try:
        f = float(lat)
    except (TypeError, ValueError):
        return False
    return -90.0 <= f <= 90.0

def _is_valid_lon(lon) -> bool:
    try:
        f = float(lon)
    except (TypeError, ValueError):
        return False
    return -180.0 <= f <= 180.0

def resolve_lat_lon(lat, lon) -> ResolvedAnchor:
    if not _is_valid_lat(lat):
        raise MalformedAnchorError(f'Latitude {lat!r} is not a valid decimal degree in [-90, 90]')
    if not _is_valid_lon(lon):
        raise MalformedAnchorError(f'Longitude {lon!r} is not a valid decimal degree in [-180, 180]')
    return ResolvedAnchor(lat=float(lat), lon=float(lon), anchor_type='lat_lon', source=None)

def _strip_apn_punctuation(apn: str) -> str:
    return re.sub('\\s+', ' ', re.sub('[\\-\\.]+', '', apn)).strip()

def normalize_apn_candidates(apn_input: str) -> list[str]:
    if not isinstance(apn_input, str) or not apn_input.strip():
        return []
    raw = apn_input.strip()
    out = [raw]
    stripped = _strip_apn_punctuation(raw)
    if stripped and stripped != raw:
        out.append(stripped)
    return out

def _extract_lat_lon_from_source(source: dict) -> Optional[tuple[float, float]]:
    if not isinstance(source, dict):
        return None
    loc = source.get('location')
    if isinstance(loc, dict):
        lat = loc.get('lat')
        lon = loc.get('lon')
        if _is_valid_lat(lat) and _is_valid_lon(lon):
            return (float(lat), float(lon))
    lat = source.get('lat')
    lon = source.get('lon')
    if _is_valid_lat(lat) and _is_valid_lon(lon):
        return (float(lat), float(lon))
    return None

async def resolve_apn(apn: str, *, es_service=None, state: Optional[str]=None, county: Optional[str]=None) -> ResolvedAnchor:
    if not apn or not isinstance(apn, str) or (not apn.strip()):
        raise MalformedAnchorError(f'APN input is empty or invalid: {apn!r}')
    raw_apn = apn.strip()
    if es_service is None:
        from services.elasticsearch import es_service as _es
        es_service = _es
    diag: dict = {}
    try:
        anchor = await _resolve_apn_via_main_data_index(apn, es_service=es_service, state=state, county=county, diag=diag, raw_apn=raw_apn)
        if anchor is not None:
            return anchor
    except AmbiguousAPNError:
        raise
    except Exception as e:
        logger.warning('Phase 14.7a main_data_index query failed for APN %r (falling back to market_research): %s', apn, e)
    try:
        return await _resolve_apn_via_market_research(apn, es_service=es_service, state=state, county=county, diag=diag, raw_apn=raw_apn)
    except APNNotFoundError:
        others = sorted(diag.get('other_counties', set()))
        if county and others:
            pretty = ', '.join((o.title() for o in others))
            raise APNNotFoundError(f'APN {apn!r} not found in {county!r} (state={state!r}); the APN resolves in: {pretty}', county=county, found_in=others)
        raise

async def _resolve_apn_via_main_data_index(apn: str, *, es_service, state: Optional[str]=None, county: Optional[str]=None, diag: Optional[dict]=None, raw_apn: Optional[str]=None) -> Optional[ResolvedAnchor]:
    should_clauses: list[dict] = [{'term': {'apn.keyword': {'value': apn, 'boost': 10}}}, {'match': {'apn.text': {'query': apn, 'boost': 5}}}, {'match_phrase_prefix': {'apn.text': {'query': apn, 'boost': 3}}}]
    bool_query: dict = {'should': should_clauses, 'minimum_should_match': 1}
    if state:
        bool_query['filter'] = [{'term': {'situsstate': state}}]
    dsl = {'size': 25, 'sort': [{'_score': {'order': 'desc'}}], 'query': {'bool': bool_query}, '_source': True}
    result = await es_service.execute_main_data_index_query(dsl, timeout=10)
    hits = (result.get('hits') or {}).get('hits') or []
    if not hits:
        return None
    hits = _pick_county_hit(hits, county, diag, state=state)
    if not hits:
        return None
    _exact = _exact_apn_hits(hits, apn)
    if _exact:
        hits = _exact
    else:
        _got = (hits[0].get('_source') or {} if hits else {}).get('apn')
        logger.warning('APN resolve fell back to a NON-EXACT match: queried=%r returned=%r (main_data_index, county=%r) — possible wrong parcel', apn, _got, county)
    _assert_apn_unambiguous(hits, apn, county, exact_only=bool(_exact))
    for hit in hits:
        source = hit.get('_source') or {}
        coords = _extract_lat_lon_from_source(source)
        if coords is None:
            continue
        normalized = _normalize_main_data_source(source)
        return ResolvedAnchor(lat=coords[0], lon=coords[1], anchor_type='apn', source=normalized, raw_apn=raw_apn)
    return None

def _normalize_main_data_source(source: dict) -> dict:
    normalized = dict(source)
    if not normalized.get('address') and source.get('situsfullstreetaddress'):
        normalized['address'] = source['situsfullstreetaddress']
    if not normalized.get('state') and source.get('situsstate'):
        normalized['state'] = source['situsstate']
    if normalized.get('mls_lotsizeacres') is None and source.get('lotsizeacres') is not None:
        normalized['mls_lotsizeacres'] = source['lotsizeacres']
    else:
        mls = normalized.get('mls_lotsizeacres')
        alt = source.get('lotsizeacres')
        try:
            if mls and alt and (float(alt) > 0) and (float(mls) / float(alt) > 4 or float(alt) / float(mls) > 4):
                normalized['mls_lotsizeacres'] = alt
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    return normalized

async def _resolve_apn_via_market_research(apn: str, *, es_service, state: Optional[str]=None, county: Optional[str]=None, diag: Optional[dict]=None, raw_apn: Optional[str]=None) -> ResolvedAnchor:
    candidates = normalize_apn_candidates(apn)
    if not candidates:
        raise MalformedAnchorError(f'APN input is empty or invalid: {apn!r}')
    for candidate in candidates:
        filter_clauses: list[dict] = [{'term': {'apn': candidate}}]
        if state:
            filter_clauses.append({'term': {'state': state}})
        dsl = {'size': 25, 'query': {'bool': {'filter': filter_clauses}}, '_source': True}
        try:
            result = await es_service.execute_query(dsl, timeout=10)
        except Exception as e:
            logger.warning('Phase 14.2 resolve_apn ES query failed for %r: %s', candidate, e)
            continue
        hits = (result.get('hits') or {}).get('hits') or []
        if not hits:
            continue
        hits = _pick_county_hit(hits, county, diag, state=state)
        if not hits:
            continue
        _assert_apn_unambiguous(hits, candidate, county)
        source = hits[0].get('_source') or {}
        coords = _extract_lat_lon_from_source(source)
        if coords is None:
            logger.warning('Phase 14.2 resolve_apn: ES hit for %r has no usable lat/lon', candidate)
            continue
        return ResolvedAnchor(lat=coords[0], lon=coords[1], anchor_type='apn', source=source, raw_apn=raw_apn)
    raise APNNotFoundError(f'No ES hits for APN {apn!r} across {len(candidates)} format variants in main_data_index OR market_research_index (state={state!r})')
_ADDR_ABBREV = {'rd': 'road', 'st': 'street', 'ave': 'avenue', 'av': 'avenue', 'dr': 'drive', 'ln': 'lane', 'ct': 'court', 'blvd': 'boulevard', 'hwy': 'highway', 'pkwy': 'parkway', 'cir': 'circle', 'trl': 'trail', 'ter': 'terrace', 'pl': 'place', 'sq': 'square', 'rte': 'route', 'n': 'north', 's': 'south', 'e': 'east', 'w': 'west', 'ne': 'northeast', 'nw': 'northwest', 'se': 'southeast', 'sw': 'southwest'}

def _normalize_addr(addr: str) -> str:
    if not addr:
        return ''
    tokens = re.sub('[^a-z0-9]+', ' ', str(addr).lower()).split()
    return ' '.join((_ADDR_ABBREV.get(t, t) for t in tokens))

def _normalize_county(name: str) -> str:
    if not name:
        return ''
    n = re.sub('[^a-z0-9 ]+', ' ', str(name).lower())
    n = re.sub('\\s+(county|co)\\s*$', '', n).strip()
    return n

def _normalize_place(name: object) -> str:
    if not name:
        return ''
    n = re.sub('[^a-z0-9 ]+', ' ', str(name).lower())
    return re.sub('\\s+', ' ', n).strip()

def _narrow_hits_by_place(hits: list, place: Optional[str], state: Optional[str]=None) -> list:
    if not place or not hits:
        return []
    want_city = _normalize_place(place)
    if not want_city:
        return []
    by_city = [h for h in hits if _normalize_place((h.get('_source') or {}).get('city') or '') == want_city]
    if by_city:
        return by_city
    try:
        from services.fips_lookup import city_to_county
        resolved = city_to_county(place, state_hint=state)
    except Exception as e:
        logger.info('Defect A: city_to_county lookup failed for %r: %s', place, e)
        resolved = None
    if resolved and resolved.get('fips'):
        want_fips = str(resolved['fips']).strip()
        return [h for h in hits if str((h.get('_source') or {}).get('fips') or '').strip() == want_fips]
    return []

def _pick_county_hit(hits: list, county: Optional[str], diag: Optional[dict]=None, state: Optional[str]=None) -> list:
    if not county or not hits:
        return hits
    want = _normalize_county(county)
    if not want:
        return hits
    matched: list = []
    other_counties: list = []
    for h in hits:
        src = h.get('_source') or {}
        cty = _normalize_county(src.get('county_name') or src.get('county') or '')
        if cty == want:
            matched.append(h)
        elif cty:
            other_counties.append(cty)
    if matched:
        return matched
    _by_place = _narrow_hits_by_place(hits, county, state)
    if _by_place:
        return _by_place
    if other_counties:
        if diag is not None:
            diag.setdefault('other_counties', set()).update(other_counties)
        return []
    return hits

def _norm_apn(s: object) -> str:
    return re.sub('[^a-z0-9]', '', str(s or '').lower())

def _exact_apn_hits(hits: list, apn: str) -> list:
    want = _norm_apn(apn)
    if not want:
        return []
    return [h for h in hits if _norm_apn(((h.get('_source') if isinstance(h, dict) else None) or {}).get('apn')) == want]

def _apn_location_groups(hits: list, apn: str, *, exact_only: bool=True) -> dict:

    def _county_key(name: str) -> str:
        return re.sub('\\s+', '', _normalize_county(name))
    want = _norm_apn(apn)
    if not want and exact_only:
        return {}
    groups: dict = {}
    for h in hits:
        src = (h.get('_source') if isinstance(h, dict) else None) or {}
        if exact_only and _norm_apn(src.get('apn')) != want:
            continue
        if _extract_lat_lon_from_source(src) is None:
            continue
        st = str(src.get('situsstate') or src.get('state') or '').strip().upper()
        cty = _county_key(src.get('county_name') or src.get('county') or '')
        if not st and (not cty):
            continue
        groups.setdefault((st, cty), src)
    populated_counties = {cty for st, cty in groups if st}
    for key in [k for k in groups if not k[0] and k[1] in populated_counties]:
        groups.pop(key, None)
    return groups

def _assert_apn_unambiguous(hits: list, apn: str, county: Optional[str], *, exact_only: bool=True) -> None:
    if county:
        return
    groups = _apn_location_groups(hits, apn, exact_only=exact_only)
    if len(groups) > 1:
        candidates = [{'state': st, 'county': src.get('county_name') or src.get('county') or (cty.title() if cty else ''), 'address': src.get('address') or src.get('situsfullstreetaddress') or src.get('situsaddress') or ''} for (st, cty), src in groups.items()]
        raise AmbiguousAPNError(f'APN {apn!r} matches parcels in {len(groups)} distinct state/county locations and no county was given to disambiguate.', apn=apn, candidates=candidates)

def _house_number(addr: str) -> Optional[str]:
    if not addr:
        return None
    m = re.match('\\s*(\\d{1,7})\\b', str(addr))
    return m.group(1) if m else None

def _hits_are_duplicate_address(a: dict, b: dict) -> bool:
    sa = (a.get('_source') if isinstance(a, dict) else None) or {}
    sb = (b.get('_source') if isinstance(b, dict) else None) or {}
    addr_a = _normalize_addr(str(sa.get('address') or ''))
    addr_b = _normalize_addr(str(sb.get('address') or ''))
    if not addr_a or addr_a != addr_b:
        return False
    location_pairs = ((str(sa.get('fips') or '').strip(), str(sb.get('fips') or '').strip()), (str(sa.get('state') or '').strip().upper(), str(sb.get('state') or '').strip().upper()), (_normalize_county(sa.get('county_name') or sa.get('county') or ''), _normalize_county(sb.get('county_name') or sb.get('county') or '')), (str(sa.get('zip') or '').strip(), str(sb.get('zip') or '').strip()))
    for val_a, val_b in location_pairs:
        if val_a and val_b and (val_a != val_b):
            return False
    return True

def _dedupe_hits_by_normalized_address(hits: list) -> list:
    out: list = []
    for h in hits:
        if any((_hits_are_duplicate_address(h, kept) for kept in out)):
            continue
        out.append(h)
    return out

def _resolve_from_address_hits(hits: list, address: str, county: Optional[str]=None, diag: Optional[dict]=None, state: Optional[str]=None) -> ResolvedAnchor:
    geo_hits = [h for h in hits if _extract_lat_lon_from_source(h.get('_source') or {}) is not None]
    if not geo_hits:
        raise AddressNotFoundError(f'no geo-usable hits for address={address!r}')
    geo_hits = _dedupe_hits_by_normalized_address(geo_hits)
    if county:
        _want_county = _normalize_county(county)
        if _want_county:
            _cty = [h for h in geo_hits if _normalize_county((h.get('_source') or {}).get('county_name') or (h.get('_source') or {}).get('county') or '') == _want_county]
            if not _cty:
                _cty = _narrow_hits_by_place(geo_hits, county, state)
            if _cty:
                geo_hits = _cty
    want_house = _house_number(address)
    if want_house:
        _num = [h for h in geo_hits if _house_number(str((h.get('_source') or {}).get('address') or '')) == want_house]
        if _num:
            geo_hits = _num
        else:
            geo_hits = [h for h in geo_hits if not _house_number(str((h.get('_source') or {}).get('address') or ''))]
            if not geo_hits:
                raise AddressNotFoundError(f'no address with house number {want_house} for {address!r}')
    _want_addr = _normalize_addr(address.strip())
    if _want_addr:
        _exact = [h for h in geo_hits if _normalize_addr(str((h.get('_source') or {}).get('address') or '')) == _want_addr]
        if len(_exact) == 1:
            geo_hits = [_exact[0]]
    _fips_seen: dict[str, dict] = {}
    for h in geo_hits:
        src = h.get('_source') or {}
        fips = str(src.get('fips') or '').strip()
        if fips and fips not in _fips_seen:
            _fips_seen[fips] = src
    if len(_fips_seen) > 1:
        candidates = [{'state': src.get('state') or src.get('situsstate') or '', 'county': src.get('county_name') or src.get('county') or '', 'address': src.get('address') or src.get('situsfullstreetaddress') or src.get('situsaddress') or '', 'fips': fips} for fips, src in _fips_seen.items()]
        counties = ', '.join((f"{c['county']} County, {c['state']}".strip(', ') for c in candidates if c['county'])) or f'{len(_fips_seen)} different counties'
        raise AmbiguousAnchorError(f'{address!r} matches parcels in {len(_fips_seen)} distinct counties ({counties}) that share near-identical address text; user should disambiguate by county', candidates=candidates)
    if len(geo_hits) >= 2:
        top_score = geo_hits[0].get('_score') or 0.0
        runner_score = geo_hits[1].get('_score') or 0.0
        if top_score > 0 and (top_score - runner_score) / top_score < 0.3:
            raise AmbiguousAnchorError(f'{len(geo_hits)} addresses match {address!r}; user should disambiguate', candidates=[h.get('_source') or {} for h in geo_hits[:5]])
    source = geo_hits[0].get('_source') or {}
    coords = _extract_lat_lon_from_source(source)
    assert coords is not None
    return ResolvedAnchor(lat=coords[0], lon=coords[1], anchor_type='address', source=source)

def _resolve_place_scope(place: Optional[str], state: Optional[str]) -> 'tuple[Optional[str], Optional[str]]':
    if not place:
        return (None, None)
    p = str(place).strip()
    if not p:
        return (None, None)
    try:
        from services.fips_lookup import city_to_county, county_exists, string_to_fips
    except Exception:
        return (None, None)
    county_fips = None
    if state:
        try:
            if county_exists(p, state):
                county_fips = string_to_fips(p, state)
        except Exception:
            county_fips = None
    city_fips = None
    try:
        resolved = city_to_county(p, state_hint=state)
        if resolved and resolved.get('confident') and resolved.get('fips'):
            city_fips = str(resolved['fips']).strip()
    except Exception as e:
        logger.info('P0-B: city_to_county(%r) failed: %s', p, e)
    county_fips = str(county_fips).strip() if county_fips else None
    if county_fips and city_fips and (county_fips != city_fips):
        logger.info('P0-B: %r in %s is BOTH a county (fips %s) and a city (fips %s) — not scoping rather than guessing; needs a county-or-city ask', p, state, county_fips, city_fips)
        return (None, None)
    if county_fips:
        return (county_fips, f'{p} County, {state}')
    if city_fips:
        logger.info('P0-B: %r is a CITY, not a county — scoping the address search to fips=%s', p, city_fips)
        return (city_fips, f'{p}, {state}' if state else p)
    return (None, None)
_COUNTY_WORD = '(?:count(?:y|ies)|parish|borough)'
_NAME_RUN = re.compile("\\b([A-Z][a-zA-Z.'-]+(?:\\s+[A-Z][a-zA-Z.'-]+){0,2})\\b")

def _place_already_disambiguated(message: str, place: str, state: str, county_fips: str) -> bool:
    if not message:
        return False
    text = str(message)
    if re.search(f'\\b{re.escape(place)}\\s+{_COUNTY_WORD}\\b', text, re.I):
        return True
    from services.fips_lookup import city_to_county
    place_l = place.strip().lower()
    for run in _NAME_RUN.findall(text):
        if run.strip().lower() == place_l:
            continue
        try:
            hit = city_to_county(run, state_hint=state)
        except Exception:
            continue
        if hit and hit.get('confident') and (str(hit.get('fips') or '').strip() == county_fips):
            return True
    return False

def detect_place_collision(place: Optional[str], state: Optional[str], *, message: Optional[str]=None) -> Optional[dict]:
    if not place or not state:
        return None
    p = str(place).strip()
    if not p:
        return None
    try:
        from services.fips_lookup import city_to_county, county_exists, fips_to_county_name_strict, string_to_fips
    except Exception:
        return None
    county_fips = None
    try:
        if county_exists(p, state):
            county_fips = string_to_fips(p, state_hint=state)
    except Exception:
        county_fips = None
    city_fips = None
    try:
        resolved = city_to_county(p, state_hint=state)
        if resolved and resolved.get('confident') and resolved.get('fips'):
            city_fips = str(resolved['fips']).strip()
    except Exception as e:
        logger.info('detect_place_collision: city_to_county(%r) failed: %s', p, e)
    county_fips = str(county_fips).strip() if county_fips else None
    if not (county_fips and city_fips and (county_fips != city_fips)):
        return None
    if message and _place_already_disambiguated(message, p, state, county_fips):
        logger.info('detect_place_collision: %r/%s already disambiguated by the message - not asking', p, state)
        return None
    label = fips_to_county_name_strict(city_fips)
    city_county_label = label.split(',')[0].strip() if label else p
    return {'place': p, 'state': str(state).strip().upper(), 'county_fips': county_fips, 'city_fips': city_fips, 'city_county_label': city_county_label}

async def resolve_address(address: str, *, zip_code: Optional[str]=None, state: Optional[str]=None, county: Optional[str]=None, es_service=None) -> ResolvedAnchor:
    if not isinstance(address, str) or not address.strip():
        raise MalformedAnchorError(f'Address is empty or invalid: {address!r}')
    if es_service is None:
        from services.elasticsearch import es_service as _es
        es_service = _es
    must_clauses: list[dict] = [{'bool': {'should': [{'match_phrase': {'address': {'query': address.strip(), 'boost': 4.0}}}, {'match': {'address': address.strip()}}], 'minimum_should_match': 1}}]
    filter_clauses: list[dict] = []
    if zip_code:
        filter_clauses.append({'term': {'zip': str(zip_code).strip()}})
    if state:
        filter_clauses.append({'term': {'state': state}})
    scope_fips, place_scope = _resolve_place_scope(county, state)
    if scope_fips:
        filter_clauses.append({'term': {'fips': scope_fips}})
    dsl = {'size': 25 if place_scope else 5, 'query': {'bool': {'must': must_clauses, 'filter': filter_clauses}}, '_source': True}
    try:
        result = await es_service.execute_query(dsl, timeout=10)
    except Exception as e:
        logger.warning('Phase 14.2 resolve_address ES query failed for %r: %s', address, e)
        raise
    mr_hits = (result.get('hits') or {}).get('hits') or []
    if place_scope and (not mr_hits):
        raise AddressNotFoundError(f"I couldn't find {address.strip()!r} in {place_scope}. If the property is in a different county, tell me which one.")
    try:
        return _resolve_from_address_hits(mr_hits, address, county, state=state)
    except (AddressNotFoundError, AmbiguousAnchorError) as stage1_err:
        try:
            md_dsl = {'size': 25, 'query': {'bool': {'should': [{'match_phrase': {'situsfullstreetaddress': {'query': address.strip(), 'boost': 4.0}}}, {'match': {'situsfullstreetaddress': address.strip()}}], 'minimum_should_match': 1, 'filter': ([{'term': {'situsstate': state}}] if state else []) + ([{'term': {'fips': scope_fips}}] if scope_fips else [])}}, '_source': True}
            md_result = await es_service.execute_main_data_index_query(md_dsl, timeout=10)
            md_hits = [{'_source': _normalize_main_data_source(h.get('_source') or {}), '_score': h.get('_score')} for h in (md_result.get('hits') or {}).get('hits') or []]
            return _resolve_from_address_hits(md_hits, address, county, state=state)
        except AddressNotFoundError:
            raise stage1_err
        except AmbiguousAnchorError:
            raise
        except Exception as e:
            logger.warning('WS2 main_data address fallback failed for %r: %s', address, e)
            raise stage1_err

async def enrich_anchor_density(anchor: ResolvedAnchor, es_service=None) -> None:
    if anchor is None or not isinstance(anchor.source, dict):
        logger.info('D5 density: anchor has no source — 10mi radius default applies')
        return
    src = anchor.source
    existing = src.get('_computed')
    if isinstance(existing, dict) and existing.get('density_2024') is not None:
        return
    fips = src.get('fips')
    try:
        fips_int = int(str(fips).strip())
    except (TypeError, ValueError):
        logger.info('D5 density: anchor fips unusable (%r) — 10mi radius default applies', fips)
        return
    if es_service is None:
        from services.elasticsearch import es_service as _es
        es_service = _es
    body = {'query': {'term': {'fips': fips_int}}, 'size': 1}
    try:
        resp = await es_service.execute_population_query(body, 10)
    except Exception as e:
        logger.info('D5 density: census fetch failed for fips=%s (%s) — 10mi radius default applies', fips_int, e)
        return
    target = resp if isinstance(resp, dict) else {}
    hits = (target.get('hits') or {}).get('hits') or []
    census_src = hits[0].get('_source') if hits and isinstance(hits[0], dict) else None
    if not isinstance(census_src, dict):
        logger.info('D5 density: no census doc for fips=%s — 10mi radius default applies', fips_int)
        return
    y2024 = census_src.get('y2024')
    sqmi = census_src.get('sqmi')
    if not (isinstance(y2024, (int, float)) and isinstance(sqmi, (int, float)) and (sqmi > 0)):
        logger.info('D5 density: census doc for fips=%s lacks y2024/sqmi — 10mi radius default applies', fips_int)
        return
    from services.precision_contract import round_metric
    density = round_metric('density', y2024 / sqmi)
    computed = src.setdefault('_computed', {})
    if isinstance(computed, dict):
        computed['density_2024'] = density
        logger.info('D5 density: anchor fips=%s density=%.1f/sqmi → smart radius tiering live', fips_int, density)

async def resolve(*, lat=None, lon=None, apn: Optional[str]=None, address: Optional[str]=None, zip_code: Optional[str]=None, state: Optional[str]=None, county: Optional[str]=None, es_service=None) -> ResolvedAnchor:
    if lat is not None and lon is not None:
        return resolve_lat_lon(lat, lon)
    if apn:
        return await resolve_apn(apn, es_service=es_service, state=state, county=county)
    if address:
        return await resolve_address(address, zip_code=zip_code, state=state, county=county, es_service=es_service)
    raise MalformedAnchorError('No anchor provided — pass lat/lon, apn, or address')
