from __future__ import annotations
import logging
import uuid
from services.chart_builder import build_charts
from services.csv_exporter import _largest_buckets
from services.dsl_cache import dsl_cache_service
from services.elasticsearch import es_service
from services.render_emit import chart_to_chartjs, table_to_markdown
from services.result_shape import detect_table_kind
logger = logging.getLogger(__name__)

def _render_table_markdown(results: dict, dsl: dict, kind: str) -> str:
    try:
        from services.table_renderer import render_aggregate_rows_only, render_property_rows_only
        if kind == 'cross_index':
            from services.cross_index_merge import merge_cross_index_buckets
            merged = merge_cross_index_buckets(results)
            spec = render_aggregate_rows_only(merged, start_index=0, end_index=len(merged), dsl=dsl)
            return table_to_markdown(spec, hide_null=True, skip_header=False)
        aggs = results.get('aggregations')
        if isinstance(aggs, dict):
            buckets = _largest_buckets(aggs)
            spec = render_aggregate_rows_only(buckets, start_index=0, end_index=len(buckets), dsl=dsl)
            return table_to_markdown(spec, hide_null=True, skip_header=False)
        hits = (results.get('hits') or {}).get('hits') or []
        if hits:
            spec = render_property_rows_only(hits, start_index=0, end_index=len(hits))
            return table_to_markdown(spec, hide_null=True, skip_header=False)
    except Exception as e:
        logger.warning('saved-artifact table render failed: %s', e)
    return ''

async def render_saved_artifact(dsl: dict, label: str | None=None) -> dict:
    results = await es_service.execute_query(dsl, 15)
    kind = detect_table_kind(results, dsl)
    markdown = _render_table_markdown(results, dsl, kind)
    charts: list[dict] = []
    try:
        specs = build_charts(results, dsl=dsl) or []
        charts = [chart_to_chartjs(s) for s in specs]
    except Exception as e:
        logger.warning('saved-artifact chart render failed: %s', e)
    query_id = uuid.uuid4().hex
    try:
        await dsl_cache_service.set(query_id, dsl, results)
    except Exception:
        pass
    from services.pipeline import _build_query_metadata_event
    metadata = _build_query_metadata_event(query_id, results, dsl=dsl) or {'query_id': query_id, 'expandable': False, 'shown': 0, 'total': None, 'table_kind': kind}
    header = f'**{label}**\n\n' if label else ''
    body = markdown or '_(No rows for this saved view right now.)_'
    if not charts and (not markdown):
        body = '_This saved view returned no data on refresh._'
    return {'response': f'{header}{body}', 'charts': charts, 'metadata': metadata, 'query_id': query_id}
