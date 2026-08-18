from __future__ import annotations
import logging
from typing import Optional
from services.cell_formatters import markdown_str
logger = logging.getLogger(__name__)
MAX_REALTORS = 20
REALTOR_FETCH_SIZE = 200

def build_realtor_dsl(county_name: str, state: str, size: int=REALTOR_FETCH_SIZE) -> dict:
    return {'size': 0, 'query': {'bool': {'filter': [{'term': {'county_name': county_name}}, {'term': {'state': state}}, {'term': {'mls_hometype.keyword': 'Land'}}, {'exists': {'field': 'mls_listing_agent_name'}}], 'must_not': [{'term': {'mls_listing_agent_name': ''}}]}}, 'aggs': {'by_agent': {'terms': {'field': 'mls_listing_agent_name', 'size': size, 'order': {'_count': 'desc'}}, 'aggs': {'sold': {'filter': {'term': {'mls_status': 'sold'}}}, 'top_broker': {'terms': {'field': 'mls_listing_broker_name', 'size': 1}}, 'phone': {'terms': {'field': 'mls_listing_agent_number', 'size': 1}}}}}}

def parse_realtor_buckets(es_response) -> list[dict]:
    aggs = (es_response.get('aggregations') if isinstance(es_response, dict) else None) or {}
    buckets = (aggs.get('by_agent') or {}).get('buckets') or []
    rows: list[dict] = []
    for b in buckets:
        agent = b.get('key')
        if not agent:
            continue
        total = b.get('doc_count', 0) or 0
        sold = (b.get('sold') or {}).get('doc_count') or 0
        broker_b = (b.get('top_broker') or {}).get('buckets') or []
        phone_b = (b.get('phone') or {}).get('buckets') or []
        broker = (broker_b[0].get('key') if broker_b else '') or ''
        phone = (phone_b[0].get('key') if phone_b else '') or ''
        rows.append({'agent': agent, 'broker': broker, 'total': total, 'sold': sold, 'phone': phone})
    rows.sort(key=lambda r: (r['sold'], r['total']), reverse=True)
    return rows
REALTOR_CEILING = 50

def requested_realtor_count(message: str) -> Optional[int]:
    import re as _re
    if not isinstance(message, str):
        return None
    m = _re.search('\\b(?:top|best|first)\\s+(\\d{1,3})\\b|\\b(\\d{1,3})\\s+(?:agents?|realtors?|brokers?)\\b', message, _re.IGNORECASE)
    if not m:
        return None
    n = int(m.group(1) or m.group(2))
    return n if n > 0 else None

def render_realtor_table(rows: list[dict], county: str, state: Optional[str], max_realtors: int=MAX_REALTORS) -> str:
    loc = f'{county}, {state}' if state else county
    if not rows:
        return ''
    shown = min(max(1, max_realtors), REALTOR_CEILING)
    lines = [f'Top land agents in {loc}, ranked by recent land activity:', '', '| Agent | Broker | Total Listings | Sold | Contact |', '|---|---|---|---|---|']
    for r in rows[:shown]:
        lines.append(f"| {markdown_str(r['agent'])} | {markdown_str(r['broker'])} | {r['total']} | {r['sold']} | {markdown_str(r['phone'])} |")
    footer = 'Ranked by sold land closings, then total land listings, in this county. Listing counts come from current MLS records.'
    if len(rows) > shown:
        footer += f' Showing the top {min(shown, len(rows))} of {len(rows)} active agents.'
    lines += ['', footer]
    return '\n'.join(lines)

async def find_top_realtors(county: str, state: Optional[str]=None, es_service=None) -> tuple[Optional[str], Optional[list[dict]]]:
    from services.fips_lookup import string_to_fips, fips_to_county_name
    fips = string_to_fips(county, state or '')
    if not fips:
        return (None, None)
    if es_service is None:
        from services.elasticsearch import es_service as _es
        es_service = _es
    county_name, _, st = fips_to_county_name(fips).rpartition(', ')
    if not county_name or not st:
        return (fips, [])
    dsl = build_realtor_dsl(county_name, st)
    resp = await es_service.execute_query(dsl, timeout=15)
    return (fips, parse_realtor_buckets(resp))
