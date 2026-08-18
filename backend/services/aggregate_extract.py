from __future__ import annotations
import re
from collections import defaultdict
from typing import Optional
_LABEL_PATTERNS: list[tuple[re.Pattern, callable]] = [(re.compile('^[a-z_]+_(\\d+)_(\\d+)_acres?$', re.IGNORECASE), lambda m: (f'{m.group(1)}-{m.group(2)} ac', float(m.group(1)))), (re.compile('^[a-z_]+_(\\d+)_to_(\\d+)$', re.IGNORECASE), lambda m: (f'{m.group(1)}-{m.group(2)}', float(m.group(1)))), (re.compile('^[a-z_]+_under_(\\d+)([km]?)$', re.IGNORECASE), lambda m: (f'under {m.group(1)}{m.group(2)}', 0.0)), (re.compile('^[a-z_]+_over_(\\d+)([km]?)$', re.IGNORECASE), lambda m: (f'over {m.group(1)}{m.group(2)}', float(m.group(1)) * 10)), (re.compile('^[a-z_]+(?:_band|_tier)_(\\d+)$', re.IGNORECASE), lambda m: (f'tier {m.group(1)}', float(m.group(1)))), (re.compile('^[a-z_]+_(\\d+)_(\\d+)$', re.IGNORECASE), lambda m: (f'{m.group(1)}-{m.group(2)}', float(m.group(1))))]

def _label_from_agg_key(key: str) -> tuple[str, float, bool]:
    for pattern, builder in _LABEL_PATTERNS:
        m = pattern.match(key)
        if m:
            label, sort_key = builder(m)
            return (label, sort_key, True)
    humanized = key.replace('_', ' ').strip()
    return (humanized or key, 0.0, False)

def metric_label_from_band_keys(band_keys: list[str]) -> str:
    if not band_keys:
        return ''
    token_lists = [k.split('_') for k in band_keys]
    common_tokens: list[str] = []
    for i in range(min((len(t) for t in token_lists))):
        first = token_lists[0][i]
        if all((t[i] == first for t in token_lists)):
            common_tokens.append(first)
        else:
            break
    if not common_tokens:
        return ''
    prefix = '_'.join(common_tokens)
    upper_tokens = {'ppa', 'dom', 'mos', 'str', 'ar'}
    if prefix.lower() in upper_tokens:
        return prefix.upper()
    return prefix.replace('_', ' ').title()

def _find_percentile_50_value(agg_block: dict) -> Optional[float]:
    if not isinstance(agg_block, dict):
        return None
    values = agg_block.get('values')
    if isinstance(values, dict):
        v = values.get('50.0')
        if v is not None:
            try:
                f = float(v)
                if f != f or f in (float('inf'), float('-inf')):
                    return None
                return f
            except (TypeError, ValueError):
                pass
    for k, v in agg_block.items():
        if k in ('doc_count', 'values') or not isinstance(v, dict):
            continue
        result = _find_percentile_50_value(v)
        if result is not None:
            return result
    return None

def _is_filter_shaped(value: dict) -> bool:
    if not isinstance(value, dict):
        return False
    if 'doc_count' not in value:
        return False
    if 'values' in value:
        return False
    inner = value.get('value')
    if inner is not None and (not isinstance(inner, dict)):
        return False
    for k, v in value.items():
        if k == 'doc_count':
            continue
        if isinstance(v, dict):
            return True
    return False

def _inner_signature(filter_agg: dict) -> frozenset:
    return frozenset((k for k, v in filter_agg.items() if k != 'doc_count' and isinstance(v, dict)))

def _find_range_in_filter(filter_clause: dict) -> Optional[dict]:
    if not isinstance(filter_clause, dict):
        return None
    direct = filter_clause.get('range')
    if isinstance(direct, dict) and direct:
        return direct
    bool_clause = filter_clause.get('bool')
    if isinstance(bool_clause, dict):
        for key in ('filter', 'must'):
            siblings = bool_clause.get(key) or []
            if isinstance(siblings, list):
                for sub in siblings:
                    r = _find_range_in_filter(sub)
                    if r:
                        return r
    return None

def _label_from_dsl_range(range_clause: dict) -> Optional[tuple[str, float, bool]]:
    if not isinstance(range_clause, dict) or not range_clause:
        return None
    field_name, bounds = next(iter(range_clause.items()))
    if not isinstance(bounds, dict):
        return None
    gte = bounds.get('gte')
    lte = bounds.get('lte')
    gt = bounds.get('gt')
    lt = bounds.get('lt')
    lo = gte if gte is not None else gt
    hi = lte if lte is not None else lt
    field_lower = (field_name or '').lower()
    is_acreage = 'lotsizeacre' in field_lower or 'acreage' in field_lower or field_lower.endswith('acres') or field_lower.endswith('_acre')

    def _num(v):
        try:
            f = float(v)
            return int(f) if f.is_integer() else f
        except (TypeError, ValueError):
            return v
    if lo is not None and hi is not None:
        try:
            sort_key = float(lo)
        except (TypeError, ValueError):
            return None
        label = f'{_num(lo)}-{_num(hi)}'
        if is_acreage:
            label = f'{label} ac'
        return (label, sort_key, True)
    if lo is not None and hi is None:
        try:
            sort_key = float(lo) * 10
        except (TypeError, ValueError):
            return None
        label = f'{_num(lo)}+'
        if is_acreage:
            label = f'{label} ac'
        return (label, sort_key, True)
    if hi is not None and lo is None:
        label = f'under {_num(hi)}'
        if is_acreage:
            label = f'{label} ac'
        return (label, 0.0, True)
    return None

def _dsl_subaggs_for_terms(dsl: dict) -> dict[str, dict]:
    if not isinstance(dsl, dict):
        return {}
    aggs = dsl.get('aggs') or {}
    if not isinstance(aggs, dict):
        return {}
    for _name, body in aggs.items():
        if isinstance(body, dict) and isinstance(body.get('terms'), dict):
            sub = body.get('aggs') or {}
            if isinstance(sub, dict):
                return sub
    return {}

def detect_band_groups(bucket: dict, *, dsl: Optional[dict]=None) -> Optional[list[dict]]:
    if not isinstance(bucket, dict):
        return None
    filter_aggs: dict[str, dict] = {}
    for key, value in bucket.items():
        if _is_filter_shaped(value):
            filter_aggs[key] = value
    if len(filter_aggs) < 2:
        return None
    by_signature: dict[frozenset, list[tuple[str, dict]]] = defaultdict(list)
    for key, agg in filter_aggs.items():
        sig = _inner_signature(agg)
        by_signature[sig].append((key, agg))
    bands_groups = [g for g in by_signature.values() if len(g) >= 2]
    if not bands_groups:
        return None
    best_group = max(bands_groups, key=len)
    bands: list[dict] = []
    for key, agg in best_group:
        label, sort_key, matched = _label_from_agg_key(key)
        value = _find_percentile_50_value(agg)
        bands.append({'agg_key': key, 'label': label, 'sort_key': sort_key, 'matched': matched, 'value': value})
    any_matched = any((b['matched'] for b in bands))
    distinct_sort_keys = len({b['sort_key'] for b in bands}) >= 2
    if not (any_matched or distinct_sort_keys):
        dsl_recovered = _try_dsl_based_band_recovery(bands, dsl)
        if dsl_recovered is not None:
            return dsl_recovered
        return None
    bands.sort(key=lambda b: (b['sort_key'], b['agg_key']))
    return bands

def _try_dsl_based_band_recovery(bands: list[dict], dsl: Optional[dict]) -> Optional[list[dict]]:
    if not dsl:
        return None
    sub_aggs = _dsl_subaggs_for_terms(dsl)
    if not sub_aggs:
        return None
    recovered: list[dict] = []
    for band in bands:
        sub_def = sub_aggs.get(band['agg_key'])
        if not isinstance(sub_def, dict):
            return None
        filter_clause = sub_def.get('filter')
        if not filter_clause:
            return None
        range_clause = _find_range_in_filter(filter_clause)
        if not range_clause:
            return None
        label_result = _label_from_dsl_range(range_clause)
        if not label_result:
            return None
        label, sort_key, matched = label_result
        recovered.append({**band, 'label': label, 'sort_key': sort_key, 'matched': matched})
    if len({b['sort_key'] for b in recovered}) < 2:
        return None
    recovered.sort(key=lambda b: (b['sort_key'], b['agg_key']))
    return recovered

def detect_band_groups_in_buckets(buckets: list, *, dsl: Optional[dict]=None) -> Optional[list[dict]]:
    if not isinstance(buckets, list):
        return None
    for bucket in buckets:
        bands = detect_band_groups(bucket, dsl=dsl)
        if bands:
            return bands
    return None

def extract_band_value(bucket: dict, agg_key: str) -> Optional[float]:
    if not isinstance(bucket, dict):
        return None
    sub = bucket.get(agg_key)
    if not isinstance(sub, dict):
        return None
    return _find_percentile_50_value(sub)
