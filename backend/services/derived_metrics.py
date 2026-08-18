from __future__ import annotations
import logging
import re
from typing import Optional
from services.precision_contract import round_metric
logger = logging.getLogger(__name__)
_NOW_MINUS_DAYS = re.compile('now-(\\d+)d')

def mos_from_counts(active: int | float, sold: int | float, period_days: int) -> float:
    if sold <= 0:
        raise ValueError(f'sold must be > 0 to compute MoS; got sold={sold}')
    if period_days <= 0:
        raise ValueError(f'period_days must be > 0 to compute MoS; got period_days={period_days}')
    return active / (sold * 30 / period_days)

def str_from_counts(active: int | float, sold: int | float) -> Optional[float]:
    if active <= 0:
        return None
    return sold / active * 100

def is_fast_turnover(active: int | float, sold: int | float) -> bool:
    return active > 0 and sold > active

def ar_from_counts(active: int | float, sold: int | float) -> Optional[float]:
    total = sold + active
    if total <= 0:
        return None
    return sold / total * 100
_RANGE_DAYS_PATTERN = re.compile('now-(\\d+)d(?:/d)?')
_PHASE_12_1_INJECTED_AGG_NAMES: frozenset[str] = frozenset({'sold_dom_median', 'active_dom_median', 'sold_ppa_median', 'sold_price_median'})

def extract_sold_window_days(dsl: dict | None) -> Optional[int]:
    if not isinstance(dsl, dict):
        return None
    found: list[int] = []

    def _walk(node, under_sold: bool) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                nested = under_sold or (isinstance(k, str) and k in ('sold_count', 'sold'))
                if k == 'range' and under_sold and isinstance(v, dict):
                    for _field, bounds in v.items():
                        if not isinstance(bounds, dict):
                            continue
                        for edge in ('gte', 'gt'):
                            m = _NOW_MINUS_DAYS.search(str(bounds.get(edge, '')))
                            if m:
                                found.append(int(m.group(1)))
                _walk(v, nested)
        elif isinstance(node, list):
            for v in node:
                _walk(v, under_sold)
    _walk(dsl, False)
    if not found:
        return None
    return min(found)

def resolve_mos_window(dsl: dict | None) -> int:
    return extract_sold_window_days(dsl) or extract_period_days_from_dsl(dsl) or 365

def extract_period_days_from_dsl(dsl: dict | None) -> Optional[int]:
    if not isinstance(dsl, dict):
        return None
    matches: list[int] = []
    _collect_period_days(dsl, matches)
    if not matches:
        return None
    if len(set(matches)) > 1:
        logger.warning('extract_period_days_from_dsl: DSL contains multiple distinct windows %s; using max=%s. Wave 3.5 spec expects a single window per query.', sorted(set(matches)), max(matches))
    return max(matches)

def _collect_period_days(node, out: list[int]) -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k in _PHASE_12_1_INJECTED_AGG_NAMES:
                continue
            _collect_period_days(v, out)
    elif isinstance(node, list):
        for v in node:
            _collect_period_days(v, out)
    elif isinstance(node, str):
        for m in _RANGE_DAYS_PATTERN.finditer(node):
            try:
                out.append(int(m.group(1)))
            except (TypeError, ValueError):
                pass

def _extract_count(agg_block: dict, key: str) -> Optional[float]:
    bucket = agg_block.get(key)
    if not isinstance(bucket, dict):
        return None
    count = bucket.get('count')
    if isinstance(count, dict) and 'value' in count:
        return count['value']
    if 'doc_count' in bucket:
        return bucket['doc_count']
    return None

def _extract_percentile_50(agg_block: dict, key: str) -> Optional[float]:
    bucket = agg_block.get(key)
    if not isinstance(bucket, dict):
        return None
    values = bucket.get('values')
    if not isinstance(values, dict):
        return None
    val = values.get('50.0')
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None

def _extract_filtered_percentile_50(agg_block: dict, filter_name: str, inner_name: str='value') -> Optional[float]:
    bucket = agg_block.get(filter_name)
    if not isinstance(bucket, dict):
        return None
    inner = bucket.get(inner_name)
    if not isinstance(inner, dict):
        return None
    values = inner.get('values')
    if not isinstance(values, dict):
        return None
    val = values.get('50.0')
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None

def _compute_for_one_bucket(active: Optional[float], sold: Optional[float], period_days: Optional[int], ppa_median: Optional[float]=None, dom_median: Optional[float]=None, price_median: Optional[float]=None, sold_dom_median: Optional[float]=None, active_dom_median: Optional[float]=None, sold_ppa_median: Optional[float]=None, sold_price_median: Optional[float]=None) -> dict:
    has_any_median = any((v is not None for v in (ppa_median, dom_median, price_median, sold_ppa_median, sold_dom_median, sold_price_median)))
    if active is None and sold is None and (not has_any_median):
        return {}
    out: dict = {'inputs': {'active_count': int(active) if active is not None else None, 'sold_count': int(sold) if sold is not None else None, 'period_days': period_days}}
    if active is not None and active > 0 and (sold is not None) and (sold > 0) and (period_days is not None) and (period_days > 0):
        out['mos'] = round_metric('mos', mos_from_counts(active, sold, period_days))
    else:
        out['mos'] = None
    if active is not None and sold is not None:
        out['str'] = round_metric('str', str_from_counts(active, sold))
        out['fast_turnover'] = is_fast_turnover(active, sold)
    if active is not None and sold is not None:
        out['ar'] = round_metric('ar', ar_from_counts(active, sold))
    if sold_ppa_median is not None:
        out['ppa'] = round_metric('ppa', sold_ppa_median)
    elif ppa_median is not None:
        out['ppa'] = round_metric('ppa', ppa_median)
    _PPA_ABSURD_THRESHOLD = 5000000
    if out.get('ppa') is not None and out['ppa'] > _PPA_ABSURD_THRESHOLD:
        logger.warning('PPA_ABSURD_VALUE_SUPPRESSED: derived_metrics.ppa=%.0f exceeds $5M/acre threshold — dropping from derived_metrics block so Sonnet does not render it as a valid market value.', out['ppa'])
        del out['ppa']
    if sold_dom_median is not None:
        out['dom'] = round_metric('dom', sold_dom_median)
    elif dom_median is not None:
        out['dom'] = round_metric('dom', dom_median)
    if sold_price_median is not None:
        out['price'] = round_metric('price', sold_price_median)
    elif price_median is not None:
        out['price'] = round_metric('price', price_median)
    if sold_dom_median is not None:
        out['sold_dom'] = round_metric('dom', sold_dom_median)
    if active_dom_median is not None:
        out['active_dom'] = round_metric('dom', active_dom_median)
    return out

def compute_derived_metrics(dsl: dict | None, es_results: dict | None) -> dict:
    if not isinstance(es_results, dict):
        return {}
    aggs = es_results.get('aggregations')
    if not isinstance(aggs, dict):
        return {}
    period_days = extract_period_days_from_dsl(dsl)
    by_county = aggs.get('by_county')
    if isinstance(by_county, dict) and isinstance(by_county.get('buckets'), list):
        per_county: dict = {}
        for bucket in by_county['buckets']:
            if not isinstance(bucket, dict):
                continue
            key = bucket.get('key')
            if key is None:
                continue
            active = _extract_count(bucket, 'active_count')
            sold = _extract_count(bucket, 'sold_count')
            ppa_median = _extract_percentile_50(bucket, 'ppa_median')
            dom_median = _extract_percentile_50(bucket, 'dom_median')
            price_median = _extract_percentile_50(bucket, 'price_median')
            sold_dom_median = _extract_filtered_percentile_50(bucket, 'sold_dom_median')
            active_dom_median = _extract_filtered_percentile_50(bucket, 'active_dom_median')
            sold_ppa_median = _extract_filtered_percentile_50(bucket, 'sold_ppa_median')
            sold_price_median = _extract_filtered_percentile_50(bucket, 'sold_price_median')
            computed = _compute_for_one_bucket(active, sold, period_days, ppa_median=ppa_median, dom_median=dom_median, price_median=price_median, sold_dom_median=sold_dom_median, active_dom_median=active_dom_median, sold_ppa_median=sold_ppa_median, sold_price_median=sold_price_median)
            if computed:
                per_county[str(key)] = computed
        if per_county:
            return {'by_county': per_county}
        return {}
    active = _extract_count(aggs, 'active_count')
    sold = _extract_count(aggs, 'sold_count')
    ppa_median = _extract_percentile_50(aggs, 'ppa_median')
    dom_median = _extract_percentile_50(aggs, 'dom_median')
    price_median = _extract_percentile_50(aggs, 'price_median')
    sold_dom_median = _extract_filtered_percentile_50(aggs, 'sold_dom_median')
    active_dom_median = _extract_filtered_percentile_50(aggs, 'active_dom_median')
    sold_ppa_median = _extract_filtered_percentile_50(aggs, 'sold_ppa_median')
    sold_price_median = _extract_filtered_percentile_50(aggs, 'sold_price_median')
    has_any_median = any((v is not None for v in (ppa_median, dom_median, price_median, sold_ppa_median, sold_dom_median, sold_price_median)))
    if active is None and sold is None and (not has_any_median):
        return {}
    return _compute_for_one_bucket(active, sold, period_days, ppa_median=ppa_median, dom_median=dom_median, price_median=price_median, sold_dom_median=sold_dom_median, active_dom_median=active_dom_median, sold_ppa_median=sold_ppa_median, sold_price_median=sold_price_median)
