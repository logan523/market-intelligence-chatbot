from __future__ import annotations
'\nConservative DSL → human-readable filter summary.\n\nUsed by the formatter (FORMAT_PROMPT) so when a query returns zero hits, the\nresponse can cite the actual filters applied rather than guessing ("try\nwidening your filters"). If the summarizer can\'t understand a pattern, it\nskips it — the goal is zero false positives. Missing a filter from the\nsummary is acceptable; mis-describing one is not.\n\nHandled patterns:\n  - bool.filter / bool.must / bool.must_not clauses\n  - term / terms (multi-value OR)\n  - range (gt / gte / lt / lte)\n  - exists\n  - nested "bool" clauses (recursed one level)\n\nNot handled (skipped silently):\n  - function_score, script, match_phrase_prefix, nested-document queries,\n    span queries, and anything exotic. The formatter falls back to generic\n    language for those, which is the correct behavior.\n'
from typing import Any
_OPS = {'gt': '>', 'gte': '≥', 'lt': '<', 'lte': '≤'}
_DATE_WINDOW_FIELDS = frozenset({'mls_lastsolddate', 'mls_statuschangingdate', 'mls_listingcontractdate', 'mls_listdate'})
_INTERNAL_FIELDS = frozenset({'zip_id', 'fips', 'propertyid', 'import_version', 'state_rollup'})
_FIELD_LABELS: dict[str, str] = {'state': 'State', 'county_name': 'County', 'city': 'City', 'mls_hometype': 'Property type', 'mls_propertytype': 'Property type', 'mls_lotsizeacres': 'Acreage', 'mls_price': 'Price', 'mls_priceperacre': 'Price per acre', 'mls_dom': 'Days on market', 'vacant': 'Vacant land', 'mls_status': 'Listing status', 'status': 'Listing status', 'window': 'Time window', 'situsstate': 'State', 'buildability_total_perc': 'Buildable %', 'buildability_flat_perc': 'Flat-buildable %', 'wetlands_cover_percentage': 'Wetlands %', 'fema_cover_percentage': 'FEMA flood %', 'land_locked': 'Landlocked', 'road_frontage': 'Road frontage (ft)', 'calc_acres': 'Acreage', 'landusecode': 'Land-use code', 'county_namelsad': 'County'}
_STATE_CODE_TO_NAME: dict[str, str] = {'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas', 'CA': 'California', 'CO': 'Colorado', 'CT': 'Connecticut', 'DE': 'Delaware', 'FL': 'Florida', 'GA': 'Georgia', 'HI': 'Hawaii', 'ID': 'Idaho', 'IL': 'Illinois', 'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas', 'KY': 'Kentucky', 'LA': 'Louisiana', 'ME': 'Maine', 'MD': 'Maryland', 'MA': 'Massachusetts', 'MI': 'Michigan', 'MN': 'Minnesota', 'MS': 'Mississippi', 'MO': 'Missouri', 'MT': 'Montana', 'NE': 'Nebraska', 'NV': 'Nevada', 'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico', 'NY': 'New York', 'NC': 'North Carolina', 'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma', 'OR': 'Oregon', 'PA': 'Pennsylvania', 'RI': 'Rhode Island', 'SC': 'South Carolina', 'SD': 'South Dakota', 'TN': 'Tennessee', 'TX': 'Texas', 'UT': 'Utah', 'VT': 'Vermont', 'VA': 'Virginia', 'WA': 'Washington', 'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming', 'DC': 'Washington DC'}
_WINDOW_PHRASES: dict[str, str] = {'30d': 'last 30 days', '60d': 'last 60 days', '3m': 'last 3 months', '6m': 'last 6 months', '9m': 'last 9 months', '1y': 'last 1 year', '2y': 'last 2 years', '3y': 'last 3 years', '5y': 'last 5 years', '10y': 'last 10 years'}

def _humanize_value(field: str, value: Any) -> str:
    if field in ('state', 'situsstate') and isinstance(value, str):
        return _STATE_CODE_TO_NAME.get(value.upper(), value)
    if field == 'window' and isinstance(value, str):
        return _WINDOW_PHRASES.get(value, value)
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    return _fmt_value(value)

def _county_label_from_fips(value: Any) -> str:
    code = str(value or '').strip()
    if not code.isdigit():
        return ''
    try:
        from services.fips_lookup import carries_own_place_type, fips_to_county_name_strict
        label = fips_to_county_name_strict(code.zfill(5))
    except Exception:
        return ''
    if not label:
        return ''
    name, _, st = label.partition(',')
    name = name.strip()
    st = st.strip()
    if not name:
        return ''
    if carries_own_place_type(name):
        return f'{name}, {st}' if st else name
    return f'{name} County, {st}' if st else f'{name} County'

def _fips_group_label(vals: list) -> str:
    states = set()
    for v in vals:
        lab = _county_label_from_fips(v)
        if lab and ',' in lab:
            states.add(lab.rsplit(',', 1)[-1].strip())
    n = len(vals)
    if len(states) == 1:
        st = states.pop()
        return f'{n} counties in {_STATE_CODE_TO_NAME.get(st, st)}'
    if states:
        return f'{n} counties across {len(states)} states'
    return f'{n} counties'

def _render_term(field: str, value: Any) -> str:
    field_clean = field[:-len('.keyword')] if field.endswith('.keyword') else field
    val_str = _humanize_value(field_clean, value)
    if field_clean in ('state', 'situsstate'):
        return val_str
    if field_clean in ('county_name', 'fips'):
        if field_clean == 'fips':
            resolved = _county_label_from_fips(value)
            if resolved:
                return resolved
        if isinstance(value, str) and value.strip():
            from services.fips_lookup import carries_own_place_type
            v = value.strip()
            already_typed = v.endswith('County') or v.endswith('Parish') or v.endswith('Borough') or carries_own_place_type(v)
            if not already_typed:
                return f'{value} County'
        return str(value)
    if field_clean in ('mls_hometype', 'mls_propertytype'):
        return val_str
    if field_clean == 'vacant':
        return 'Vacant land' if value in (True, 'true', 1) else 'Non-vacant land'
    if field_clean in ('mls_status', 'status'):
        if isinstance(value, str):
            return f'{value.capitalize()} listings'
        return val_str
    if field_clean == 'window':
        return val_str
    if field_clean == 'city':
        return f'City: {val_str}'
    label = _FIELD_LABELS.get(field_clean, field_clean)
    return f'{label}={val_str}'

def _is_internal_field(field: str, clause_kind: str='range') -> bool:
    f = field
    if f.endswith('.keyword'):
        f = f[:-len('.keyword')]
    if f == 'fips' and clause_kind in ('term', 'terms'):
        return False
    return f in _INTERNAL_FIELDS

def _fmt_value(v: Any) -> str:
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (int, float)):
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        if isinstance(v, int) and abs(v) >= 1000:
            return f'{v:,}'
        return str(v)
    return str(v)

def _epoch_millis_to_window(value: Any) -> str | None:
    try:
        cutoff_ms = int(value)
    except (TypeError, ValueError):
        return None
    if cutoff_ms < 946684800000:
        return None
    import time
    now_ms = int(time.time() * 1000)
    days_ago = (now_ms - cutoff_ms) / 86400000.0
    if days_ago < 0 or days_ago > 36500:
        return None
    buckets = [(30, '30d'), (60, '60d'), (90, '3m'), (180, '6m'), (270, '9m'), (365, '1y'), (730, '2y'), (1095, '3y'), (1825, '5y'), (3650, '10y')]
    for ndays, label in buckets:
        if abs(days_ago - ndays) <= 5:
            return label
    return f'~{int(round(days_ago))}d'

def _field_label(field: str) -> str:
    if field.endswith('.keyword'):
        field = field[:-len('.keyword')]
    return _FIELD_LABELS.get(field, field)

def _summarize_leaf(clause: dict, negate: bool=False) -> list[str]:
    out: list[str] = []
    prefix = 'NOT ' if negate else ''
    if 'term' in clause and isinstance(clause['term'], dict):
        for field, val in clause['term'].items():
            if _is_internal_field(field, 'term'):
                continue
            if isinstance(val, dict) and 'value' in val:
                val = val['value']
            out.append(f'{prefix}{_render_term(field, val)}')
    elif 'terms' in clause and isinstance(clause['terms'], dict):
        for field, vals in clause['terms'].items():
            if _is_internal_field(field, 'terms'):
                continue
            if isinstance(vals, list) and vals:
                if len(vals) == 1:
                    out.append(f'{prefix}{_render_term(field, vals[0])}')
                elif len(vals) <= 4:
                    rendered_raw = [_render_term(field, v) for v in vals]
                    seen: set[str] = set()
                    rendered: list[str] = []
                    for r in rendered_raw:
                        if r not in seen:
                            seen.add(r)
                            rendered.append(r)
                    out.append(f"{prefix}{', '.join(rendered)}")
                elif (field[:-len('.keyword')] if field.endswith('.keyword') else field) == 'fips':
                    out.append(f'{prefix}{_fips_group_label(vals)}')
                else:
                    out.append(f'{prefix}{_field_label(field)} ({len(vals)} values)')
    elif 'range' in clause and isinstance(clause['range'], dict):
        for field, bounds in clause['range'].items():
            if _is_internal_field(field):
                continue
            if not isinstance(bounds, dict):
                continue
            field_clean = field[:-len('.keyword')] if field.endswith('.keyword') else field
            if field_clean in _DATE_WINDOW_FIELDS and 'gte' in bounds:
                gte_val = bounds['gte']
                window: str | None = None
                if isinstance(gte_val, (int, float)):
                    window = _epoch_millis_to_window(gte_val)
                elif isinstance(gte_val, str) and gte_val.startswith('now-'):
                    import re as _re
                    m = _re.match('now-(\\d+)d', gte_val)
                    if m:
                        ndays = int(m.group(1))
                        bucket_map = [(30, '30d'), (60, '60d'), (90, '3m'), (180, '6m'), (270, '9m'), (365, '1y'), (730, '2y'), (1095, '3y'), (1825, '5y'), (3650, '10y')]
                        for bdays, label in bucket_map:
                            if abs(ndays - bdays) <= 5:
                                window = label
                                break
                        if window is None:
                            window = f'~{ndays}d'
                if window:
                    phrase = _WINDOW_PHRASES.get(window, window)
                    out.append(f'{prefix}{phrase}')
                    continue
            if field_clean == 'mls_lotsizeacres':
                lo = bounds.get('gte')
                hi = bounds.get('lte')
                if lo is not None and hi is not None:
                    out.append(f'{prefix}Acreage {_fmt_value(lo)}–{_fmt_value(hi)} acres')
                    continue
            if field_clean == 'mls_price':
                lo = bounds.get('gte')
                hi = bounds.get('lte')
                if lo is not None and hi is not None:
                    out.append(f'{prefix}Price ${_fmt_value(lo)}–${_fmt_value(hi)}')
                    continue
            if field_clean == 'mls_priceperacre':
                lo = bounds.get('gte')
                hi = bounds.get('lte')
                if lo is not None and hi is not None:
                    out.append(f'{prefix}Price per acre ${_fmt_value(lo)}–${_fmt_value(hi)}')
                    continue
            parts = []
            for k, v in bounds.items():
                if k in _OPS:
                    parts.append(f'{_OPS[k]} {_fmt_value(v)}')
            if parts:
                out.append(f"{prefix}{_field_label(field)} {' and '.join(parts)}")
    elif 'exists' in clause and isinstance(clause['exists'], dict):
        field = clause['exists'].get('field')
        if field and (not _is_internal_field(field)):
            out.append(f'{prefix}{_field_label(field)} exists')
    elif 'match' in clause and isinstance(clause['match'], dict):
        for field, val in clause['match'].items():
            if _is_internal_field(field):
                continue
            if isinstance(val, dict):
                val = val.get('query', val)
            out.append(f"{prefix}{_field_label(field)} matches '{_fmt_value(val)}'")
    elif 'match_phrase' in clause and isinstance(clause['match_phrase'], dict):
        for field, val in clause['match_phrase'].items():
            if _is_internal_field(field):
                continue
            if isinstance(val, dict):
                val = val.get('query', val)
            out.append(f"{prefix}{_field_label(field)}='{_fmt_value(val)}'")
    return out

def _walk_bool(bool_clause: dict, depth: int=0) -> list[str]:
    if depth > 2:
        return []
    out: list[str] = []
    for key, negate in (('filter', False), ('must', False), ('must_not', True)):
        clauses = bool_clause.get(key)
        if not clauses:
            continue
        if isinstance(clauses, dict):
            clauses = [clauses]
        if not isinstance(clauses, list):
            continue
        for c in clauses:
            if not isinstance(c, dict):
                continue
            if 'bool' in c and isinstance(c['bool'], dict):
                out.extend(_walk_bool(c['bool'], depth + 1))
            else:
                out.extend(_summarize_leaf(c, negate=negate))
    return out
_WINDOW_LABEL_DAYS = {'30d': 30, '60d': 60, '3m': 90, '6m': 180, '9m': 270, '1y': 365, '2y': 730, '3y': 1095, '5y': 1825, '10y': 3650}

def _window_days(label: str) -> int:
    import re
    if label in _WINDOW_LABEL_DAYS:
        return _WINDOW_LABEL_DAYS[label]
    m = re.match('~?(\\d+)d$', label or '')
    return int(m.group(1)) if m else 0

def _extract_aggs_window(dsl: dict) -> str | None:
    aggs = dsl.get('aggs')
    if not isinstance(aggs, dict):
        return None
    found_all: list[tuple[int, str]] = []

    def _walk(node):
        if isinstance(node, dict):
            if 'filter' in node and 'aggs' in node:
                return
            r = node.get('range')
            if isinstance(r, dict):
                for field, bounds in r.items():
                    field_clean = field[:-len('.keyword')] if field.endswith('.keyword') else field
                    if field_clean in _DATE_WINDOW_FIELDS and isinstance(bounds, dict):
                        gte = bounds.get('gte')
                        if isinstance(gte, str) and gte.startswith('now-'):
                            import re
                            m = re.match('now-(\\d+)d', gte)
                            if m:
                                ndays = int(m.group(1))
                                buckets = [(30, '30d'), (60, '60d'), (90, '3m'), (180, '6m'), (270, '9m'), (365, '1y'), (730, '2y'), (1095, '3y'), (1825, '5y'), (3650, '10y')]
                                label = next((lb for bd, lb in buckets if abs(ndays - bd) <= 5), f'~{ndays}d')
                                found_all.append((ndays, label))
                                continue
                        translated = _epoch_millis_to_window(gte)
                        if translated:
                            found_all.append((_window_days(translated), translated))
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)
    _walk(aggs)
    if not found_all:
        return None
    return max(found_all)[1]

def summarize_dsl_filters(dsl: dict | None) -> str:
    if not isinstance(dsl, dict):
        return ''
    query = dsl.get('query')
    if not isinstance(query, dict):
        return ''
    filters: list[str] = []
    if 'bool' in query and isinstance(query['bool'], dict):
        filters = _walk_bool(query['bool'])
    else:
        filters = _summarize_leaf(query)
    if not any((f.startswith('window=') for f in filters)):
        agg_window = _extract_aggs_window(dsl)
        if agg_window:
            filters.append(_WINDOW_PHRASES.get(agg_window, agg_window))
    seen: set[str] = set()
    unique: list[str] = []
    for f in filters:
        if f and f not in seen:
            seen.add(f)
            unique.append(f)
    return ', '.join(unique)
