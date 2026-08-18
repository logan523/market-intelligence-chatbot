from __future__ import annotations
import math
from typing import Optional

def _safe_float(v) -> Optional[float]:
    if not isinstance(v, (int, float)):
        return None
    f = float(v)
    if math.isnan(f) or math.isinf(f):
        return None
    return f
LISTINGS_COLUMN_LABEL = 'Listings'
_BASE_NARROW_HEADERS = ('County', 'Density', '10yr Growth', 'DOM', 'Median PPA', 'Median Price', LISTINGS_COLUMN_LABEL)
_INJECT_AT = 3
_METRIC_TO_HEADER: dict[str, str] = {'str_pct': 'STR (%)', 'str': 'STR (%)', 'ar_pct': 'AR (%)', 'ar': 'AR (%)', 'mos': 'MoS (months)'}
_INJECTABLE_METRICS: frozenset = frozenset({'str_pct', 'ar_pct', 'mos'})
_MAX_INJECTED_METRICS = 3

def injectable_metrics(metrics_mentioned: Optional[list], primary_metric: Optional[str]=None) -> list[str]:
    ordered: list[str] = []
    pm = normalize_metric_token(primary_metric) if primary_metric else None
    if pm in _INJECTABLE_METRICS:
        ordered.append(pm)
    for token in metrics_mentioned or []:
        nm = normalize_metric_token(token)
        if nm in _INJECTABLE_METRICS and nm not in ordered:
            ordered.append(nm)
    return ordered[:_MAX_INJECTED_METRICS]

def narrow_header_for_metrics(injected: list[str], entity_label: Optional[str]=None) -> list[str]:
    headers = list(_BASE_NARROW_HEADERS)
    if entity_label:
        headers[0] = entity_label
    cols = [_METRIC_TO_HEADER[m] for m in injected if m in _METRIC_TO_HEADER]
    headers[_INJECT_AT:_INJECT_AT] = cols
    return headers

def narrow_header_for_metric(primary_metric: Optional[str]) -> list[str]:
    return narrow_header_for_metrics(injectable_metrics(None, primary_metric))

def narrow_cell_for_metric(primary_metric: Optional[str], row_value: Optional[float]) -> Optional[str]:
    if not primary_metric:
        return None
    injected = _METRIC_TO_HEADER.get(primary_metric.lower())
    if not injected:
        return None
    if row_value is None or not isinstance(row_value, (int, float)):
        return '—'
    metric_lc = primary_metric.lower()
    if metric_lc in ('str', 'str_pct', 'ar', 'ar_pct', 'mos'):
        return f'{row_value:.1f}'
    return f'{int(round(row_value)):,}'

def injected_metric_for(primary_metric: Optional[str]) -> Optional[str]:
    if not primary_metric:
        return None
    return _METRIC_TO_HEADER.get(primary_metric.lower())
_METRIC_SORT_DIRECTION: dict[str, str] = {'mos': 'asc', 'dom': 'asc', 'str': 'desc', 'str_pct': 'desc', 'ar': 'desc', 'ar_pct': 'desc', 'ppa': 'desc', 'price': 'desc', 'sold': 'desc', 'sold_count': 'desc', 'active': 'desc', 'active_count': 'desc', 'listings': 'desc', 'doc_count': 'desc', 'density': 'desc', 'population_density': 'desc', 'growth': 'desc', 'growth_pct_10yr': 'desc'}
_CLASSIFIER_TOKEN_TO_CANONICAL: dict[str, str] = {'absorption_rate': 'ar_pct', 'sell_through_rate': 'str_pct', 'str': 'str_pct', 'ar': 'ar_pct', 'months_of_supply': 'mos', 'days_on_market': 'dom', 'median_price': 'price', 'median_ppa': 'ppa', 'price_per_acre': 'ppa', 'listing_volume': 'listings', 'population_growth': 'growth'}

def normalize_metric_token(metric: Optional[str]) -> Optional[str]:
    if not metric:
        return metric
    low = metric.lower()
    return _CLASSIFIER_TOKEN_TO_CANONICAL.get(low, low)

def sort_direction_for(metric: Optional[str]) -> Optional[str]:
    if not metric:
        return None
    return _METRIC_SORT_DIRECTION.get(normalize_metric_token(metric))

def sort_buckets_by_metric(buckets: list[dict], primary_metric: Optional[str], direction: Optional[str]=None) -> list[dict]:
    if not primary_metric or not isinstance(buckets, list) or (not buckets):
        return buckets
    direction = direction or sort_direction_for(primary_metric)
    if direction is None:
        return buckets
    reverse = direction == 'desc'

    def _key(bucket: dict) -> float:
        if not isinstance(bucket, dict):
            return float('inf')
        val = extract_metric_value(bucket, primary_metric)
        if val is None:
            return float('inf')
        return -val if reverse else val
    return sorted(buckets, key=_key)
_WIDE_PERIOD_DAYS = 365

def extract_metric_value(row: dict, metric: str, period_days: int=_WIDE_PERIOD_DAYS) -> Optional[float]:
    if not isinstance(row, dict):
        return None
    metric = normalize_metric_token(metric) or ''
    computed = row.get('_computed')
    if isinstance(computed, dict):
        v = _safe_float(computed.get(metric))
        if v is not None:
            return v
        if metric in ('density', 'population_density'):
            v = _safe_float(computed.get('density_2024'))
            if v is not None:
                return v
        if metric in ('growth', 'growth_pct', 'growth_10yr'):
            v = _safe_float(computed.get('growth_pct_10yr'))
            if v is not None:
                return v
    sold_agg_name = {'dom': 'sold_dom_median', 'ppa': 'sold_ppa_median', 'price': 'sold_price_median'}.get(metric)
    if sold_agg_name:
        v = _safe_float(_bucket_filter_pct(row, sold_agg_name))
        if v is not None:
            return v
    if metric in ('str', 'str_pct', 'ar', 'ar_pct', 'mos'):
        sold_block = row.get('sold_count')
        active_block = row.get('active_count')
        sold_count = sold_block.get('doc_count') if isinstance(sold_block, dict) else None
        active_count = active_block.get('doc_count') if isinstance(active_block, dict) else None
        if not (isinstance(sold_count, int) and isinstance(active_count, int)):
            return None
        from services.metrics import sell_through_rate, absorption_rate, months_of_supply, _RATIO_SAMPLE_FLOOR
        if 0 < sold_count < _RATIO_SAMPLE_FLOOR:
            return None
        if metric in ('str', 'str_pct'):
            return sell_through_rate(active_count, sold_count)
        if metric in ('ar', 'ar_pct'):
            return absorption_rate(active_count, sold_count)
        if metric == 'mos':
            sold_monthly = sold_count * 30.0 / period_days
            return months_of_supply(active_count, sold_monthly)
    calc_key = f'{metric}_calc'
    calc_block = row.get(calc_key)
    if isinstance(calc_block, dict):
        v = _safe_float(calc_block.get('value'))
        if v is not None:
            return v
    return None

def _bucket_filter_pct(row: dict, agg_name: str) -> Optional[float]:
    agg = row.get(agg_name)
    if not isinstance(agg, dict):
        return None
    for k, v in agg.items():
        if k == 'doc_count':
            continue
        if isinstance(v, dict):
            values = v.get('values')
            if isinstance(values, dict):
                pct50 = values.get('50.0')
                if isinstance(pct50, (int, float)):
                    return float(pct50)
            pct50 = v.get('50.0')
            if isinstance(pct50, (int, float)):
                return float(pct50)
    return None
