from __future__ import annotations
from typing import Any, Optional
from services import region_scope
_COUNTY_GEO_FIELDS = ('county_name.keyword', 'county_name', 'fips', 'situsstate', 'state.keyword', 'state')

def _has_county_geo_agg(dsl: Any) -> bool:
    if not isinstance(dsl, dict):
        return False
    aggs = dsl.get('aggs') or dsl.get('aggregations') or {}
    if not isinstance(aggs, dict):
        return False
    for body in aggs.values():
        if isinstance(body, dict) and isinstance(body.get('terms'), dict):
            if body['terms'].get('field') in _COUNTY_GEO_FIELDS:
                return True
    return False

def _has_county_allowlist(dsl: Any) -> bool:
    if not isinstance(dsl, dict):
        return False
    b = (dsl.get('query') or {}).get('bool') or {}
    for slot in ('filter', 'must'):
        arr = b.get(slot)
        if isinstance(arr, dict):
            arr = [arr]
        for c in arr or []:
            if isinstance(c, dict) and isinstance(c.get('terms'), dict):
                if any((f in ('county_name.keyword', 'county_name') for f in c['terms'])):
                    return True
    return False

def should_buffer_prose(message: Optional[str], dsl: Any, index_ctx: Optional[str]) -> 'tuple[bool, Optional[str]]':
    if index_ctx != 'main_data_index' or not _has_county_geo_agg(dsl):
        return (False, None)
    phrase = region_scope.detect_region_phrase(message)
    if not phrase:
        return (False, None)
    state, key = phrase
    if region_scope.region_counties(state, key):
        return (False, None)
    if _has_county_allowlist(dsl):
        return (False, None)
    statename = region_scope.state_display_name(state) or state
    disclosure = f"Parcel data can't be filtered to {key} {statename} specifically — showing all of {statename}:"
    return (True, disclosure)
