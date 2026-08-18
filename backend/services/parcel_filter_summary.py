from __future__ import annotations
_STATE_NAMES = {'AL': 'Alabama', 'AK': 'Alaska', 'AZ': 'Arizona', 'AR': 'Arkansas', 'CA': 'California', 'CO': 'Colorado', 'CT': 'Connecticut', 'DE': 'Delaware', 'FL': 'Florida', 'GA': 'Georgia', 'HI': 'Hawaii', 'ID': 'Idaho', 'IL': 'Illinois', 'IN': 'Indiana', 'IA': 'Iowa', 'KS': 'Kansas', 'KY': 'Kentucky', 'LA': 'Louisiana', 'ME': 'Maine', 'MD': 'Maryland', 'MA': 'Massachusetts', 'MI': 'Michigan', 'MN': 'Minnesota', 'MS': 'Mississippi', 'MO': 'Missouri', 'MT': 'Montana', 'NE': 'Nebraska', 'NV': 'Nevada', 'NH': 'New Hampshire', 'NJ': 'New Jersey', 'NM': 'New Mexico', 'NY': 'New York', 'NC': 'North Carolina', 'ND': 'North Dakota', 'OH': 'Ohio', 'OK': 'Oklahoma', 'OR': 'Oregon', 'PA': 'Pennsylvania', 'RI': 'Rhode Island', 'SC': 'South Carolina', 'SD': 'South Dakota', 'TN': 'Tennessee', 'TX': 'Texas', 'UT': 'Utah', 'VT': 'Vermont', 'VA': 'Virginia', 'WA': 'Washington', 'WV': 'West Virginia', 'WI': 'Wisconsin', 'WY': 'Wyoming', 'DC': 'District of Columbia'}
_ENTITY_BY_FIELD = {'county_name.keyword': 'counties', 'county_name': 'counties', 'state.keyword': 'states', 'state': 'states', 'situsstate': 'states', 'zipcode': 'ZIP codes', 'zip': 'ZIP codes', 'zip_code': 'ZIP codes', 'city.keyword': 'cities', 'city': 'cities'}
_TRUE = (True, 'true', 'True', 'T', 't', 1, '1')

def _range_phrase(label: str, r: dict) -> str:
    pct = '%' if 'perc' in label or 'percent' in label else ''
    lab = _FIELD_LABELS.get(label, label.replace('_', ' '))
    lo = r.get('gte', r.get('gt'))
    hi = r.get('lte', r.get('lt'))
    if lo is not None and hi is not None:
        return f'{lo}-{hi}{pct} {lab}'.rstrip()
    if 'gt' in r:
        return f"more than {r['gt']}{pct} {lab}".rstrip()
    if 'gte' in r:
        return f"at least {r['gte']}{pct} {lab}".rstrip()
    if 'lt' in r:
        return f"less than {r['lt']}{pct} {lab}".rstrip()
    if 'lte' in r:
        return f"at most {r['lte']}{pct} {lab}".rstrip()
    return lab
_FIELD_LABELS = {'buildability_total_perc': 'buildable', 'buildability_flat_perc': 'flat/buildable', 'calc_acres': 'acres', 'lotsizeacres': 'acres', 'mls_lotsizeacres': 'acres', 'deeded_acres': 'acres', 'buildability_area': 'buildable acres', 'percentage_of_land_with_flat_slope_0_05': 'flat (low-slope) terrain', 'percentage_of_land_with_minimal_slope_05_5': 'gently sloping terrain', 'percentage_of_land_with_moderate_slope_5_10': 'moderately sloped terrain', 'percentage_of_land_with_heavy_slope_10_15': 'steep terrain', 'otherpropertiesowned': 'other parcels held by the owner', 'assdlandvalue': 'in assessed land value ($)', 'marketvalueland': 'in market land value ($)', 'markettotalvalue': 'in market total value ($)', 'taxamt': 'in annual property tax ($)'}
_LAND_USE_CATEGORY = {'1': 'residential', '2': 'commercial', '3': 'commercial/office', '4': 'recreational', '5': 'industrial', '6': 'industrial', '7': 'agricultural', '8': 'vacant-land', '9': 'institutional/government'}

def parcel_filter_summary(dsl: dict | None) -> str | None:
    if not isinstance(dsl, dict):
        return None
    bool_q = (dsl.get('query') or {}).get('bool') or {}
    clauses = list(bool_q.get('filter') or []) + list(bool_q.get('must') or [])
    state = None
    terms: dict = {}
    ranges: dict = {}
    county_allowlist = None
    unhandled = False
    for c in clauses:
        if not isinstance(c, dict):
            unhandled = True
            continue
        if 'term' in c and isinstance(c['term'], dict):
            (f, v), = c['term'].items()
            if f == 'situsstate':
                state = v
            else:
                terms[f] = v
        elif 'terms' in c and isinstance(c['terms'], dict):
            (f, v), = c['terms'].items()
            if f == 'situsstate' and isinstance(v, list):
                state = v
            elif f in ('county_name.keyword', 'county_name') and isinstance(v, list):
                county_allowlist = v
            else:
                terms[f] = v
        elif 'range' in c and isinstance(c['range'], dict):
            (f, r), = c['range'].items()
            ranges[f] = r
        else:
            unhandled = True
    feats: list[str] = []
    for f in ('buildability_total_perc', 'buildability_flat_perc'):
        if f in ranges:
            feats.append(_range_phrase(f, ranges[f]))
    wet0 = terms.get('wetlands_cover_percentage') == 0
    fema0 = terms.get('fema_cover_percentage') == 0
    sfha_out = terms.get('flinsidesfha') in ('F', 'false', 'False', 'f')
    used: set = set()
    if wet0 and fema0:
        parts = ['zero wetlands', 'no FEMA flood coverage']
        used |= {'wetlands_cover_percentage', 'fema_cover_percentage'}
        if sfha_out:
            parts.append('outside the SFHA flood zone')
            used.add('flinsidesfha')
        feats.append('100% dry (' + ', '.join(parts) + ')')
    else:
        if wet0:
            feats.append('zero wetlands coverage')
            used.add('wetlands_cover_percentage')
        if fema0:
            feats.append('zero FEMA flood coverage')
            used.add('fema_cover_percentage')
    if 'flinsidesfha' in terms and 'flinsidesfha' not in used:
        feats.append('outside the FEMA flood zone (SFHA)' if terms['flinsidesfha'] in ('F', 'false', 'False', 'f') else 'inside the FEMA flood zone (SFHA)')
        used.add('flinsidesfha')
    if 'flfemafloodzone' in terms:
        z = str(terms['flfemafloodzone'])
        if z.upper() == 'X':
            feats.append('in FEMA zone X (minimal flood risk)')
        elif z and z[0].upper() in ('A', 'V'):
            feats.append(f'in high-risk FEMA flood zone {z}')
        else:
            feats.append(f'in FEMA flood zone {z}')
        used.add('flfemafloodzone')
    if 'vacant' in terms:
        feats.append('vacant' if terms['vacant'] in _TRUE else 'non-vacant')
        used.add('vacant')
    if 'land_locked' in terms:
        feats.append('land-locked' if terms['land_locked'] in _TRUE else 'not land-locked')
        used.add('land_locked')
    if 'landusecode' in ranges:
        _lo = str(ranges['landusecode'].get('gte') or ranges['landusecode'].get('gt') or '')
        _cat = _LAND_USE_CATEGORY.get(_lo[:1])
        feats.append(f'{_cat} land-use' if _cat else 'a specific land-use category')
    if 'landusecode' in terms and 'landusecode' not in used:
        from services.land_use_codes import decode_land_use
        _lbl = decode_land_use(landusecode=str(terms['landusecode']))
        feats.append(_lbl.lower() if _lbl else f"land-use code {terms['landusecode']}")
        used.add('landusecode')
    if 'wf_is_near_water' in terms:
        feats.append('waterfront / near water' if terms['wf_is_near_water'] in _TRUE else 'not near water')
        used.add('wf_is_near_water')
    if 'water_feature_is' in terms and 'water_feature_is' not in used:
        feats.append('with a water feature' if terms['water_feature_is'] in _TRUE else 'no water feature')
        used.add('water_feature_is')
    if 'corporate_owned' in terms:
        feats.append('corporate-owned' if terms['corporate_owned'] in _TRUE else 'not corporate-owned')
        used.add('corporate_owned')
    if 'propertyclassid' in terms and 'propertyclassid' not in used:
        from services.land_use_codes import PROPERTY_CLASS_CODES
        _pc = PROPERTY_CLASS_CODES.get(str(terms['propertyclassid']).upper())
        feats.append(f'{_pc.lower()} class' if _pc else f"property class {terms['propertyclassid']}")
        used.add('propertyclassid')
    for f, v in terms.items():
        if f in used:
            continue
        feats.append(f"{f.replace('_', ' ')} = {v}")
    for f, r in ranges.items():
        if f in ('buildability_total_perc', 'buildability_flat_perc', 'landusecode'):
            continue
        feats.append(_range_phrase(f, r))
    agg = dsl.get('aggs') or dsl.get('aggregations') or {}
    field = None
    for _k, body in agg.items():
        if isinstance(body, dict) and isinstance(body.get('terms'), dict):
            field = body['terms'].get('field')
            break
    entity = _ENTITY_BY_FIELD.get(field, 'counties')
    if county_allowlist:
        from services.region_scope import label_for_counties
        _lbl = label_for_counties(state if isinstance(state, str) else None, county_allowlist)
        n = len(county_allowlist)
        if _lbl:
            scope = f'{_lbl} ({n} counties)'
        elif isinstance(state, str):
            scope = f'{n} {_STATE_NAMES.get(state, state)} counties'
        else:
            scope = f'{n} counties'
    elif isinstance(state, list):
        names = [_STATE_NAMES.get(s, s) for s in state]
        scope = f"{'/'.join(names)} {entity}"
    elif state:
        scope = f'{_STATE_NAMES.get(state, state)} {entity}'
    else:
        scope = f'{entity.capitalize()} nationwide'
    if not feats:
        body = 'parcels'
    elif len(feats) == 1:
        body = f'parcels that are {feats[0]}'
    else:
        body = 'parcels that are ' + ', '.join(feats[:-1]) + f', and {feats[-1]}'
    line = f'{scope} ranked by number of {body}'
    if unhandled:
        line += ' (plus additional criteria)'
    return line + ':'
