from __future__ import annotations
from typing import Optional
_ACRE_FIELDS = frozenset({'mls_lotsizeacres', 'lotsizeacres', 'calc_acres', 'buildability_area', 'acres'})
_DOM_FIELDS = frozenset({'mls_dom', 'dom', 'days_on_market'})

def _unit_for_field(field: Optional[str]) -> str:
    f = (field or '').lower()
    if not f:
        return ''
    if f in _ACRE_FIELDS or f.endswith('acres') or f.endswith('_acre') or ('acreage' in f):
        return 'acres'
    if f in _DOM_FIELDS or f == 'dom' or 'days_on_market' in f:
        return 'days'
    if 'price' in f or 'value' in f or f.endswith('amt') or f.startswith('assd') or f.startswith('market') or f.startswith('tlp'):
        return 'dollars'
    return ''
_FIELD_HEADER = {'county_name': 'County', 'county_name.keyword': 'County', 'county_namelsad': 'County', 'fips': 'County', 'state': 'State', 'situsstate': 'State', 'zip': 'Zip', 'zipcode': 'Zip', 'zip_code': 'Zip', 'situszip5': 'Zip', 'mls_propertytype': 'Property Type', 'mls_hometype': 'Property Type', 'property_type': 'Property Type', 'landusecode': 'Land Use', 'countylandusecode': 'Land Use', 'propertyclassid': 'Class', 'mls_status': 'Status', 'city': 'City', 'situscity': 'City', 'municipality': 'City', 'schooldistrictname': 'School District'}

def _walk_aggs(aggs: dict):
    if not isinstance(aggs, dict):
        return
    for _name, body in aggs.items():
        if not isinstance(body, dict):
            continue
        for atype in ('terms', 'range', 'histogram', 'date_histogram'):
            if isinstance(body.get(atype), dict):
                yield (atype, body[atype])
                break
        sub = body.get('aggs') or body.get('aggregations')
        if isinstance(sub, dict):
            yield from _walk_aggs(sub)

def _primary_bucket_agg(dsl) -> Optional[tuple]:
    if not isinstance(dsl, dict):
        return None
    aggs = dsl.get('aggs') or dsl.get('aggregations') or {}
    for item in _walk_aggs(aggs):
        return item
    return None

def dimension_header_label(dsl, *, key_kind: Optional[str]=None, default: str='County') -> str:
    if key_kind == 'zip':
        return 'Zip'
    prim = _primary_bucket_agg(dsl)
    if not prim:
        return default
    atype, body = prim
    field = str(body.get('field') or '').strip()
    fl = field.lower()
    if atype == 'date_histogram':
        return 'Month'
    if atype in ('range', 'histogram'):
        unit = _unit_for_field(fl)
        if unit == 'dollars':
            if 'peracre' in fl or 'per_acre' in fl or fl.endswith('_ppa') or ('ppa' in fl):
                return 'Price Per Acre'
            if any((t in fl for t in ('assd', 'value', 'market', 'tlp'))):
                return 'Value Range'
            return 'Price Range'
        if unit == 'acres':
            return 'Acreage Band'
        if unit == 'days':
            return 'DOM Band'
        return _FIELD_HEADER.get(fl, default)
    base = fl[:-8] if fl.endswith('.keyword') else fl
    return _FIELD_HEADER.get(fl) or _FIELD_HEADER.get(base) or default

def _fmt_dollars(n: float) -> str:
    n = abs(float(n))
    if n == 0:
        return '$0'
    if n >= 1000000:
        s = f'${n / 1000000:.1f}M'
        return s.replace('.0M', 'M')
    if n >= 1000:
        return f'${n / 1000:.0f}k'
    return f'${int(round(n)):,}'

def _num(n: float):
    f = float(n)
    return int(f) if f.is_integer() else round(f, 2)

def humanize_range_bucket(key: str, field: Optional[str]) -> str:
    if not isinstance(key, str) or '-' not in key:
        return key
    lo_s, _, hi_s = key.partition('-')

    def _parse(s: str):
        s = s.strip()
        if s in ('*', ''):
            return None
        try:
            return float(s)
        except ValueError:
            return 'ERR'
    lo, hi = (_parse(lo_s), _parse(hi_s))
    if lo == 'ERR' or hi == 'ERR' or (lo is None and hi is None):
        return key
    unit = _unit_for_field(field)
    if unit == 'dollars':
        if lo is None:
            return f'Under {_fmt_dollars(hi)}'
        if hi is None:
            return f'{_fmt_dollars(lo)}+'
        return f'{_fmt_dollars(lo)}–{_fmt_dollars(hi)}'
    suffix = {'acres': ' ac', 'days': ' days'}.get(unit, '')
    if lo is None:
        return f'Under {_num(hi)}{suffix}'
    if hi is None:
        return f'{_num(lo)}+{suffix}'
    return f'{_num(lo)}–{_num(hi)}{suffix}'

def range_agg_field(dsl) -> Optional[str]:
    prim = _primary_bucket_agg(dsl)
    if prim and prim[0] in ('range', 'histogram'):
        return str(prim[1].get('field') or '').strip() or None
    return None
