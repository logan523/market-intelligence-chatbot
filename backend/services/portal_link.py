from __future__ import annotations
import logging
from typing import Optional
from urllib.parse import urlencode
from config import get_settings
from services.fips_lookup import string_to_fips
logger = logging.getLogger(__name__)

def build_portal_link(filters: dict | None) -> Optional[str]:
    if not filters or not isinstance(filters, dict):
        return None
    county = filters.get('county')
    state = filters.get('state')
    fips = str(filters.get('fips') or '').strip() or None
    if fips and (not fips.isdigit()):
        fips = None
    if not fips:
        if not county:
            return None
        fips = string_to_fips(county, state_hint=state)
    if not fips:
        logger.debug('Portal link skipped: FIPS lookup failed for county=%r state=%r', county, state)
        return None
    fips_padded = fips.zfill(5)
    settings = get_settings()
    base = settings.wp_site_url.rstrip('/')
    params: dict[str, str] = {'template': 'search', 'fips': fips_padded, 'map': filters.get('map') or 'heat'}
    status = filters.get('status')
    if status:
        params['status'] = str(status).lower()
    return f'{base}/market-research?{urlencode(params)}'

def extract_portal_link_filters(dsl: dict | None) -> dict:
    out: dict = {}
    if not isinstance(dsl, dict):
        return out
    query = dsl.get('query')
    if not isinstance(query, dict):
        return out

    def _walk(clause: dict, depth: int=0) -> None:
        if depth > 2:
            return
        for key in ('term', 'terms', 'match', 'match_phrase'):
            block = clause.get(key)
            if isinstance(block, dict):
                _absorb(block)
        bool_block = clause.get('bool')
        if isinstance(bool_block, dict):
            for k in ('filter', 'must', 'should'):
                sub = bool_block.get(k)
                if isinstance(sub, list):
                    for c in sub:
                        if isinstance(c, dict):
                            _walk(c, depth + 1)
                elif isinstance(sub, dict):
                    _walk(sub, depth + 1)

    def _absorb(block: dict) -> None:
        for field, val in block.items():
            f = field[:-len('.keyword')] if field.endswith('.keyword') else field
            if isinstance(val, dict) and 'value' in val:
                val = val['value']
            _multi = isinstance(val, list) and len(val) > 1
            if isinstance(val, list):
                val = val[0] if val else None
            if val is None:
                continue
            v = str(val)
            if f == 'fips' and 'fips' not in out and (not _multi):
                out['fips'] = v
            elif f in ('county_name', 'county') and 'county' not in out:
                out['county'] = v
            elif f in ('state', 'state_code') and 'state' not in out:
                out['state'] = v.upper() if isinstance(v, str) else v
            elif f == 'mls_status' and 'status' not in out:
                out['status'] = v.lower() if isinstance(v, str) else v
    _walk(query)
    return out
