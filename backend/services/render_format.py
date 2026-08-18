from __future__ import annotations
from typing import Any, Optional
GARBAGE_KEYS: frozenset[str] = frozenset({'', '(none)', 'n/a', 'unknown', 'null', 'none', 'pending_backfill', '-', '--'})

def zip_label(key: Any) -> str:
    return f'ZIP {str(key).strip()}'

def state_from_fips_key(key: Any) -> str | None:
    if key is None:
        return None
    s = str(key).split('.')[0].strip()
    if not s.isdigit():
        return None
    from services.fips_lookup import _BY_FIPS
    entry = _BY_FIPS.get(s.zfill(5))
    return entry[1] if entry else None
_STATE_BLEND_SUFFIX = ' (multiple states)'
_STATE_BLEND_MATERIALITY_PCT = 0.02

def _state_bucket_signal(bucket: Any) -> tuple[Optional[str], bool]:
    if not isinstance(bucket, dict):
        return (None, False)
    sb = bucket.get('state_bucket')
    if not isinstance(sb, dict):
        return (None, False)
    sub_buckets = sb.get('buckets')
    if not isinstance(sub_buckets, list) or not sub_buckets:
        return (None, False)
    top = sub_buckets[0]
    if not isinstance(top, dict):
        return (None, False)
    dominant = top.get('key')
    top_count = top.get('doc_count')
    total = bucket.get('doc_count')
    if not (isinstance(dominant, str) and len(dominant) == 2 and dominant.isalpha() and isinstance(top_count, (int, float)) and isinstance(total, (int, float)) and (total > 0)):
        return (None, False)
    other_share = max(0.0, (total - top_count) / total)
    return (dominant.upper(), other_share > _STATE_BLEND_MATERIALITY_PCT)

def disambiguate(name: str, state_hint: Optional[str]=None) -> Optional[str]:
    try:
        from services.fips_lookup import disambiguate_county_with_state
        return disambiguate_county_with_state(name, state_hint=state_hint)
    except Exception:
        return None

def county_from_fips(fips: Any) -> Optional[str]:
    if fips is None:
        return None
    try:
        from services.fips_lookup import fips_to_county_name_strict
        return fips_to_county_name_strict(fips)
    except Exception:
        return None

def _enrich(name: str, key: Any, state_hint: Optional[str], bucket: Any=None) -> str:
    if not name or ',' in name:
        return name
    dominant, is_blend = _state_bucket_signal(bucket) if bucket is not None else (None, False)
    if dominant:
        return f'{name}{_STATE_BLEND_SUFFIX}' if is_blend else f'{name}, {dominant}'
    enriched = disambiguate(name, state_hint)
    if enriched:
        return enriched
    st = state_from_fips_key(key)
    if st:
        return f'{name}, {st}'
    if isinstance(state_hint, str) and len(state_hint) == 2:
        try:
            from services.fips_lookup import county_exists
            if county_exists(name, state_hint):
                return f'{name}, {state_hint.upper()}'
        except Exception:
            pass
    return name

def cell_entity_label(name_candidate: Any, key: Any, *, state_hint: Optional[str]=None, key_kind: Optional[str]=None, is_county_agg: bool=True, bucket: Any=None) -> Optional[str]:
    if key_kind == 'zip':
        if key is None or str(key).strip() == '':
            return None
        return zip_label(key)
    if not is_county_agg:
        if isinstance(name_candidate, str):
            trimmed = name_candidate.strip()
            if trimmed and (not trimmed.startswith('FIPS ')):
                return trimmed
        if key is not None:
            key_str = str(key).strip()
            if key_str and key_str.lower() not in GARBAGE_KEYS:
                return key_str
        return None
    if isinstance(name_candidate, str):
        if name_candidate.startswith('FIPS '):
            name_candidate = None
    else:
        name_candidate = None
    if name_candidate:
        return _enrich(name_candidate, key, state_hint, bucket=bucket)
    if isinstance(key, str):
        stripped = key.strip()
        if stripped and stripped.lower() not in GARBAGE_KEYS and (not stripped.isdigit()) and (not stripped.replace('.', '', 1).isdigit()):
            return _enrich(stripped, None, state_hint, bucket=bucket)
    return county_from_fips(key)

def matrix_entity_label(bucket: dict, agg_key: str, *, state_hint: Optional[str]=None, key_kind: Optional[str]=None) -> str:
    if bucket.get('state_rollup', False):
        raw_key = bucket.get('key')
        return f'State rollup (FIPS {raw_key})' if raw_key is not None else 'State rollup'
    if key_kind == 'zip':
        raw_key = bucket.get('key')
        if raw_key is None or str(raw_key).strip() == '':
            return f'<unknown-{agg_key}>'
        return zip_label(raw_key)
    county_name = bucket.get('county_name')
    if isinstance(county_name, str) and county_name and (not county_name.startswith('FIPS ')):
        return _enrich(county_name, bucket.get('key'), state_hint, bucket=bucket)
    key = bucket.get('key_as_string') or bucket.get('key')
    if key is None:
        return f'<unknown-{agg_key}>'
    key_str = str(key)
    if not key_str.isdigit() and (not key_str.replace('.', '', 1).isdigit()):
        return _enrich(key_str, None, state_hint, bucket=bucket)
    return key_str

def chart_entity_label(bucket: dict, key_kind: Optional[str]=None) -> str:
    if key_kind == 'zip':
        return zip_label(bucket.get('key', '?'))
    if bucket.get('state_rollup'):
        raw = bucket.get('key', '?')
        return f'State rollup ({raw})'
    county_name = bucket.get('county_name')
    if county_name and (not str(county_name).startswith('FIPS ')):
        return str(county_name)
    return str(bucket.get('key_as_string', bucket.get('key', '?')))

def normalize_entity_label(label: str) -> str:
    if not isinstance(label, str):
        return ''
    s = label.strip()
    if s.endswith(_STATE_BLEND_SUFFIX):
        return s[:-len(_STATE_BLEND_SUFFIX)].strip()
    head, sep, tail = s.rpartition(',')
    if sep and len(tail.strip()) == 2 and tail.strip().isalpha():
        return head.strip()
    return s

def street_address_label(addr):
    if not isinstance(addr, str):
        return addr
    stripped = addr.strip()
    parts = stripped.split()
    if len(parts) >= 2 and parts[0].isdigit() and (int(parts[0]) == 0):
        return ' '.join(parts[1:])
    if stripped.isdigit():
        return None
    return stripped or addr

def listing_ppa(price, acres, stored):
    if isinstance(price, (int, float)) and price > 0 and isinstance(acres, (int, float)) and (acres > 0):
        return price / acres
    if isinstance(stored, (int, float)) and stored > 0:
        return stored
    return None

def dom_or_none(source, sold_statuses=('sold', 'Sold', 'Closed')):
    if not isinstance(source, dict):
        return None
    if source.get('mls_status') not in sold_statuses:
        return None
    dom = source.get('mls_dom')
    if dom is None:
        return None
    try:
        if float(dom) <= 0:
            return None
    except (TypeError, ValueError):
        return None
    return dom
