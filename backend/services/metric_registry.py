from __future__ import annotations
import logging
from typing import Literal
logger = logging.getLogger(__name__)
MetricKind = Literal['count', 'percentage', 'currency', 'duration']
KIND_BY_METRIC: dict[str, MetricKind] = {'str': 'percentage', 'str_pct': 'percentage', 'ar': 'percentage', 'ar_pct': 'percentage', 'mos': 'duration', 'dom': 'duration', 'ppa': 'currency', 'price_per_acre': 'currency', 'price': 'currency', 'median_price': 'currency', 'ppa_median': 'currency', 'price_median': 'currency', 'dom_median': 'duration', 'sold_ppa_median': 'currency', 'sold_price_median': 'currency', 'sold_dom_median': 'duration', 'sold_count': 'count', 'active_count': 'count', 'doc_count': 'count', 'listings': 'count', 'count': 'count', 'density': 'count', 'density_2024': 'count', 'population_density': 'count', 'population': 'count', 'growth': 'percentage', 'growth_pct': 'percentage', 'growth_pct_10yr': 'percentage', 'growth_rate': 'percentage', 'population_growth': 'percentage'}
_DEFAULT_KIND: MetricKind = 'count'

def get_kind(metric_name: str | None) -> MetricKind:
    if metric_name is None:
        return _DEFAULT_KIND
    name = metric_name.lower().strip()
    if name in KIND_BY_METRIC:
        return KIND_BY_METRIC[name]
    logger.warning('metric_registry: unknown metric %r — defaulting to %r. Add an entry to KIND_BY_METRIC + bump test_metric_registry.py to prevent silent Bug C regression (share-of-total on %% metric).', metric_name, _DEFAULT_KIND)
    return _DEFAULT_KIND

def is_known(metric_name: str | None) -> bool:
    if metric_name is None:
        return False
    return metric_name.lower().strip() in KIND_BY_METRIC
