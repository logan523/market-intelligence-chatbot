from __future__ import annotations
import logging
import re
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from dependencies import verify_wp_session
from models.session import WPUser
from services.cross_index_merge import merge_cross_index_buckets
from services.csv_exporter import _largest_buckets as _csv_largest_buckets
from services.csv_exporter import export_to_csv, filter_frozen_result_to_truth
from services.csv_exporter import sort_buckets_for_export
from services.dsl_cache import dsl_cache_service
from services.elasticsearch import es_service
from services.history import history_service
from services.table_renderer import render_aggregate_rows_only, render_property_rows_only
logger = logging.getLogger(__name__)
router = APIRouter()
_APN_FILENAME_UNSAFE_RE = re.compile('[^A-Za-z0-9._-]+')

def _comp_export_filename(anchor_apn, query_id: str, ext: str) -> str:
    apn = str(anchor_apn).strip() if anchor_apn is not None else ''
    apn = _APN_FILENAME_UNSAFE_RE.sub('-', apn).strip('-._')[:40]
    if apn:
        return f'market-{apn}-comparables-export.{ext}'
    return f'market-comps-{query_id[:8]}.{ext}'

def _export_response(csv_text: str, *, filename: str, fmt: str) -> Response:
    headers = {'Content-Disposition': f'attachment; filename="{filename}"', 'Cache-Control': 'no-store'}
    if fmt == 'csv':
        return Response(content=csv_text, media_type='text/csv; charset=utf-8', headers=headers)
    from services.xlsx_exporter import XLSX_MEDIA_TYPE, xlsx_bytes_from_csv_text
    return Response(content=xlsx_bytes_from_csv_text(csv_text), media_type=XLSX_MEDIA_TYPE, headers=headers)

async def _resolve_cached_or_rerun(query_id: str, user: WPUser) -> tuple[dict, dict] | None:
    cached = await dsl_cache_service.get(query_id)
    if cached is not None:
        return cached
    user_id = getattr(user, 'id', None)
    if user_id is None:
        return None
    persisted = await history_service.find_assistant_message_by_query_id(query_id, user_id=user_id)
    if not persisted or not persisted.get('dsl'):
        return None
    dsl = persisted['dsl']
    try:
        frozen_result = await es_service.execute_query(dsl, timeout=15)
        from services.pipeline import _exclude_absurd_ppa_hits
        _exclude_absurd_ppa_hits(frozen_result)
    except Exception as e:
        logger.warning('Phase 14.8.4: re-execute on cache miss failed for query_id=%s user=%s: %s', query_id[:8], user_id, e)
        return None
    try:
        await dsl_cache_service.set(query_id, dsl, frozen_result)
    except Exception as e:
        logger.warning('Phase 14.8.4: dsl_cache.set after re-execute failed for query_id=%s: %s', query_id[:8], e)
    logger.info('Phase 14.8.4: cache-miss re-execute succeeded for query_id=%s user=%s (historic-chat resurrection)', query_id[:8], user_id)
    return (dsl, frozen_result)

class ExpandRequest(BaseModel):
    n_more: int = Field(default=10, ge=1, le=50)
    shown: int = Field(default=20, ge=0, le=100)

class ExpandResponse(BaseModel):
    query_id: str
    new_shown: int
    total: int | None
    expandable: bool
    table_kind: str
    appended_rows_markdown: str
_MAX_VISIBLE_ROWS = 50

@router.post('/chat/expand/{query_id}')
async def expand_rows(query_id: str, request: ExpandRequest, user: WPUser=Depends(verify_wp_session)):
    cached = await _resolve_cached_or_rerun(query_id, user)
    if cached is None:
        logger.info("Phase 14b.3: expand cache miss + DB miss for query_id=%s (user_id=%s) — query never existed or doesn't belong to this user", query_id[:8], getattr(user, 'id', None))
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='This conversation turn is no longer available for expansion. Please re-ask the question.')
    _dsl, frozen_result = cached
    frozen_result = filter_frozen_result_to_truth(frozen_result)
    _expand_state_hint: str | None = None
    if isinstance(_dsl, dict):
        try:
            from services.pipeline import _extract_state_from_dsl
            _expand_state_hint = _extract_state_from_dsl(_dsl)
        except Exception:
            _expand_state_hint = None
    if not isinstance(frozen_result, dict):
        logger.warning('Phase 14b.3: cached frozen_result is non-dict for query_id=%s, type=%s', query_id[:8], type(frozen_result).__name__)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail='Cached result corrupted; please re-ask the question.')
    from services.result_shape import detect_table_kind
    _detected_kind = detect_table_kind(frozen_result, _dsl)
    is_cross_index = _detected_kind == 'cross_index'
    has_hits = _detected_kind == 'property'
    has_aggs = _detected_kind in ('aggregate', 'zip_aggregate')
    requested_new_shown = request.shown + request.n_more
    new_shown = min(requested_new_shown, _MAX_VISIBLE_ROWS)
    slice_start = request.shown
    slice_end = new_shown
    appended_rows_markdown = ''
    total: int | None = None
    table_kind = 'none'
    _expand_primary_metric = frozen_result.get('_primary_metric') if isinstance(frozen_result, dict) else None
    _expand_requested_metrics = frozen_result.get('_requested_metrics') if isinstance(frozen_result, dict) else None
    if is_cross_index:
        table_kind = 'cross_index'
        merged = merge_cross_index_buckets(frozen_result, primary_metric=_expand_primary_metric)
        total = len(merged)
        from services.render_emit import table_to_markdown
        appended_rows_markdown = table_to_markdown(render_aggregate_rows_only(merged, start_index=slice_start, end_index=slice_end, state_hint=_expand_state_hint, dsl=_dsl, primary_metric=_expand_primary_metric, injected_metrics=_expand_requested_metrics), hide_null=True, skip_header=True)
    elif has_hits:
        table_kind = 'property'
        hits = (frozen_result.get('hits') or {}).get('hits') or []
        total = len(hits)
        from services.render_emit import table_to_markdown
        appended_rows_markdown = table_to_markdown(render_property_rows_only(hits, start_index=slice_start, end_index=slice_end, state_hint=_expand_state_hint), hide_null=True, skip_header=True)
    elif has_aggs:
        _expand_is_zip = _detected_kind == 'zip_aggregate'
        table_kind = _detected_kind
        buckets = _largest_buckets(frozen_result['aggregations'])
        total = len(buckets) if buckets else 0
        from services.matrix_builder import render_matrix_rows_only
        from services.derived_metrics import compute_derived_metrics
        try:
            _expand_derived = compute_derived_metrics(_dsl, frozen_result)
        except Exception:
            _expand_derived = None
        matrix_rows = render_matrix_rows_only(frozen_result, derived_metrics=_expand_derived, start_index=slice_start, end_index=slice_end, state_hint=_expand_state_hint, key_kind='zip' if _expand_is_zip else None, dsl=_dsl if isinstance(_dsl, dict) else None, primary_metric=_expand_primary_metric, requested_metrics=_expand_requested_metrics)
        if matrix_rows is not None:
            appended_rows_markdown = matrix_rows
        else:
            from services.render_emit import table_to_markdown
            appended_rows_markdown = table_to_markdown(render_aggregate_rows_only(sort_buckets_for_export(buckets, _expand_primary_metric, _dsl), start_index=slice_start, end_index=slice_end, state_hint=_expand_state_hint, dsl=_dsl, primary_metric=_expand_primary_metric, injected_metrics=_expand_requested_metrics), hide_null=True, skip_header=True)
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='This response has no expandable table — buttons should not have rendered. Please report if you see this.')
    expandable_after = new_shown < (total if total is not None else 0)
    return JSONResponse(content=ExpandResponse(query_id=query_id, new_shown=new_shown, total=total, expandable=expandable_after, table_kind=table_kind, appended_rows_markdown=appended_rows_markdown).model_dump())
_largest_buckets = _csv_largest_buckets

@router.get('/chat/csv/{query_id}')
async def download_csv(query_id: str, format: str=Query('xlsx', pattern='^(xlsx|csv)$'), user: WPUser=Depends(verify_wp_session)):
    cached = await _resolve_cached_or_rerun(query_id, user)
    if cached is None:
        logger.info('Phase 14b.4: csv cache miss + DB miss for query_id=%s (user_id=%s)', query_id[:8], getattr(user, 'id', None))
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='This conversation turn is no longer available for CSV export. Please re-ask the question.')
    _dsl, frozen_result = cached
    frozen_result = filter_frozen_result_to_truth(frozen_result)
    if not isinstance(frozen_result, dict):
        logger.warning('Phase 14b.4: cached frozen_result is non-dict for query_id=%s, type=%s', query_id[:8], type(frozen_result).__name__)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail='Cached result corrupted; please re-ask the question.')
    if frozen_result.get('_comp_set'):
        csv_text = export_to_csv(frozen_result, user_id=getattr(user, 'id', None), table_kind='comp')
        filename = _comp_export_filename(frozen_result.get('anchor_apn'), query_id, ext=format)
        return _export_response(csv_text, filename=filename, fmt=format)
    from services.result_shape import detect_table_kind
    _detected_kind = detect_table_kind(frozen_result, _dsl)
    is_cross_index = _detected_kind == 'cross_index'
    has_hits = _detected_kind == 'property'
    has_aggs = _detected_kind in ('aggregate', 'zip_aggregate')
    _primary_metric = frozen_result.get('_primary_metric') if isinstance(frozen_result, dict) else None
    _requested_metrics = frozen_result.get('_requested_metrics') if isinstance(frozen_result, dict) else None
    _export_key_kind: str | None = None
    if is_cross_index:
        merged = merge_cross_index_buckets(frozen_result, primary_metric=_primary_metric)
        export_payload = {'aggregations': {'by_county': {'buckets': merged}}}
        table_kind = 'aggregate'
        filename_kind = 'cross-index'
    elif has_hits:
        export_payload = frozen_result
        table_kind = 'property'
        filename_kind = 'property'
    elif has_aggs:
        _export_is_zip = _detected_kind == 'zip_aggregate'
        export_payload = frozen_result
        table_kind = 'aggregate'
        _export_key_kind = 'zip' if _export_is_zip else None
        filename_kind = 'zip-aggregate' if _export_is_zip else 'aggregate'
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='This response has no exportable table — CSV button should not have rendered. Please report if you see this.')
    csv_text = export_to_csv(export_payload, user_id=getattr(user, 'id', None), table_kind=table_kind, dsl=_dsl, primary_metric=_primary_metric, injected_metrics=_requested_metrics, key_kind=_export_key_kind)
    filename = f'market-{filename_kind}-{query_id[:8]}.{format}'
    return _export_response(csv_text, filename=filename, fmt=format)
