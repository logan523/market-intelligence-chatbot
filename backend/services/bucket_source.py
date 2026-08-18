from __future__ import annotations
import logging
from typing import Any, Optional
logger = logging.getLogger(__name__)
_RESERVED_AGG_NAMES = frozenset({'by_county', 'by_zip'})
_NON_TABLE_TOKENS = ('median', 'avg', 'average', 'sum', 'min', 'max', 'stats', 'percentile', 'cardinality', 'total')

def _is_row_set(agg_name: str, agg_body: Any) -> Optional[list]:
    if not isinstance(agg_body, dict):
        return None
    if agg_name in _RESERVED_AGG_NAMES:
        return None
    lowered = agg_name.lower()
    if any((tok in lowered for tok in _NON_TABLE_TOKENS)):
        return None
    buckets = agg_body.get('buckets')
    if isinstance(buckets, list):
        return [b for b in buckets if isinstance(b, dict)] or None
    if isinstance(buckets, dict):
        out = []
        for label, body in buckets.items():
            if isinstance(body, dict):
                out.append({**body, 'key': body.get('key', label)})
        return out or None
    return None

def resolve_table_buckets(aggregations: Any) -> tuple[Optional[str], Optional[list]]:
    if not isinstance(aggregations, dict):
        return (None, None)
    candidates: list[tuple[str, list]] = []
    for name, body in aggregations.items():
        rows = _is_row_set(str(name), body)
        if rows:
            candidates.append((str(name), rows))
    if not candidates:
        return (None, None)
    if len(candidates) == 1:
        return candidates[0]
    candidates.sort(key=lambda c: len(c[1]), reverse=True)
    if len(candidates[0][1]) > len(candidates[1][1]):
        return candidates[0]
    logger.warning('bucket_source: %d aggregations are equally table-shaped (%s) — rendering none. Picking one would show a table for part of the question with nothing marking the part that was dropped.', len(candidates), ', '.join((n for n, _ in candidates)))
    return (None, None)
