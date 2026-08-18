from __future__ import annotations
import logging
from typing import Any, Optional
from services.fips_lookup import pad_fips
from services.narrow_table_header import extract_metric_value as _extract_metric_value
logger = logging.getLogger(__name__)

def merge_cross_index_buckets(cross_payload: dict, primary_metric: Optional[str]=None) -> list[dict]:
    if not isinstance(cross_payload, dict):
        return []
    census_buckets = _largest_list_buckets(cross_payload.get('census_results'))
    market_buckets = _largest_list_buckets(cross_payload.get('market_results'))
    census_by_fips: dict[str, dict] = {}
    for b in census_buckets:
        if not isinstance(b, dict):
            continue
        k = b.get('key')
        if k is None:
            continue
        census_by_fips[str(pad_fips(k))] = b
    merged: list[dict] = []
    _missing_census_fips: list[str] = []
    for mb in market_buckets:
        if not isinstance(mb, dict):
            continue
        out = dict(mb)
        _mb_key = str(pad_fips(mb.get('key')))
        cb = census_by_fips.get(_mb_key)
        if cb is None:
            _missing_census_fips.append(_mb_key)
            cb = {}
        if '_computed' not in out and isinstance(cb.get('_computed'), dict):
            out['_computed'] = cb['_computed']
        if not out.get('county_name') and cb.get('county_name'):
            out['county_name'] = cb['county_name']
        merged.append(out)
    if _missing_census_fips:
        logger.warning('cross_index_merge: %d market FIPS had no census match %s — density/growth blank for these rows. Check FIPS key-shape parity between census_results and market_results.', len(_missing_census_fips), _missing_census_fips[:10])
    if not market_buckets:
        for fips_key, cb in census_by_fips.items():
            row = dict(cb)
            row.setdefault('key', fips_key)
            row.pop('doc_count', None)
            row['_market_missing'] = True
            merged.append(row)
    if primary_metric:
        merged = _sort_merged_by_metric(merged, primary_metric)
    return merged

def reorder_cross_index_halves_to_rank(cross_payload: dict, merged: list[dict]) -> None:
    if not isinstance(cross_payload, dict) or not merged:
        return
    ranked = [str(m.get('key')) for m in merged if isinstance(m, dict) and m.get('key') is not None]
    if not ranked:
        return
    rank = {fips: i for i, fips in enumerate(ranked)}
    sentinel = len(rank)
    for side_key in ('census_results', 'market_results'):
        buckets = _largest_list_buckets(cross_payload.get(side_key))
        if not buckets:
            continue
        buckets.sort(key=lambda b: rank.get(str(b.get('key')), sentinel) if isinstance(b, dict) else sentinel)

def count_cross_index_rows(cross_payload: dict) -> int:
    if not isinstance(cross_payload, dict):
        return 0
    return len(merge_cross_index_buckets(cross_payload))
_METRIC_SORT_ASC = frozenset({'mos', 'dom'})

def _sort_merged_by_metric(merged: list[dict], primary_metric: str) -> list[dict]:
    if not merged:
        return merged
    reverse = primary_metric not in _METRIC_SORT_ASC
    indexed: list[tuple[int, dict, Optional[float]]] = []
    for i, row in enumerate(merged):
        v = _extract_metric_value(row, primary_metric)
        indexed.append((i, row, v))
    with_metric = [(i, r, v) for i, r, v in indexed if v is not None]
    without_metric = [(i, r, v) for i, r, v in indexed if v is None]
    if not with_metric:
        return merged
    with_metric.sort(key=lambda t: t[2], reverse=reverse)
    return [r for _, r, _ in with_metric] + [r for _, r, _ in without_metric]

def _largest_list_buckets(side: Optional[Any]) -> list:
    if not isinstance(side, dict):
        return []
    aggs = side.get('aggregations')
    if not isinstance(aggs, dict):
        return []
    largest: list = []
    for agg_data in aggs.values():
        if isinstance(agg_data, dict):
            buckets = agg_data.get('buckets')
            if isinstance(buckets, list) and len(buckets) > len(largest):
                largest = buckets
    return largest
