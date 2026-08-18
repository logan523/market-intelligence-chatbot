from __future__ import annotations
import asyncio
import json
import logging
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator, Optional
import anthropic
from config import get_settings
from models.session import WPUser
from services.claude import claude_service, TokenUsage, is_location_name_gate_ambiguity
from services.derived_metrics import compute_derived_metrics, extract_period_days_from_dsl, resolve_mos_window
from services.elasticsearch import ElasticsearchCircuitOpen, ElasticsearchService, ensure_price_trend_aggs, es_service
from services.history import history_service
from services.security import security_service
from services.security import user_block_message as security_user_block_message
from services.cache import cache_service
from services.dsl_cache import dsl_cache_service
from services.precision_contract import round_metric
from services.chart_builder import build_charts
from services.parcel_filter_summary import parcel_filter_summary
from services.scope_question_verdict import build_scope_verdict
from services.price_trend_summary import price_trend_summary, price_trend_prose
from services.dsl_summary import summarize_dsl_filters
from services.portal_link import build_portal_link, extract_portal_link_filters
from services.conversation_state import ConversationState, DecisionStage, _distinct_states_in_message, build_scope_directive, detect_location_change, detect_query_type_from_results, drop_prior_state_turns, extract_dsl_state, extract_updated_state, is_query_type_pivot, prior_assistant_dsl, state_from_dict, strip_chart_markers_from_history
from services.fips_lookup import fips_to_county_name, pad_fips, string_to_fips
from services.frustration_verifier import build_frustration_verdict
from services.matrix_builder import build_comparison_matrix, extract_table_entity_names
from services.slack_logger import slack_logger
from services.snapshots import record_interests as _snapshot_record_interests
logger = logging.getLogger(__name__)

def _api_error_message(e: Exception) -> str:
    if isinstance(e, anthropic.BadRequestError):
        if 'prompt is too long' in str(e):
            return 'Your query returned too many results for me to analyze at once. Try narrowing your search to a specific state or region.'
        return "I couldn't process that request. Try rephrasing your question."
    if isinstance(e, anthropic.RateLimitError):
        return "I'm experiencing high demand right now. Please try again in a moment."
    if isinstance(e, anthropic.APIConnectionError):
        return "I'm having trouble connecting right now. Please try again."
    return 'I encountered a service issue. Please try again shortly.'
from services.census_primary_guard import MARKET_METRIC_TOKENS as _MARKET_METRICS_TOKENS
_CROSS_INDEX_FIPS_CAP = 200
_REVERSE_CROSS_INDEX_FIPS_CAP = 4000
_ES_TIMEOUT_RETRY_BACKOFF_S = 0.75

def _iter_county_fips_from_census_buckets(census_results: dict):
    try:
        aggs = census_results.get('aggregations') or {}
        for agg_name in ('by_county', 'by_fips', 'counties'):
            bucket_container = aggs.get(agg_name)
            if bucket_container and isinstance(bucket_container, dict):
                buckets = bucket_container.get('buckets') or []
                seen: set[str] = set()
                for b in buckets:
                    raw = b.get('key')
                    if raw is None:
                        continue
                    fips = str(raw).zfill(5)
                    if fips.endswith('000'):
                        continue
                    if fips in seen:
                        continue
                    seen.add(fips)
                    yield fips
                return
    except Exception as e:
        logger.warning('FIPS extraction from census results failed: %s', e)

def _iter_county_fips_from_census_hits(census_results: dict):
    try:
        hits_obj = census_results.get('hits') or {}
        hits = hits_obj.get('hits') if isinstance(hits_obj, dict) else None
        if not isinstance(hits, list):
            return
        seen: set[str] = set()
        for h in hits:
            if not isinstance(h, dict):
                continue
            src = h.get('_source') or {}
            raw = src.get('fips') if isinstance(src, dict) else None
            if raw is None:
                continue
            fips = str(raw).zfill(5)
            if fips.endswith('000'):
                continue
            if fips in seen:
                continue
            seen.add(fips)
            yield fips
    except Exception as e:
        logger.warning('FIPS extraction from census hits failed: %s', e)

def _extract_fips_for_forward_display(census_results: dict, cap: int=_CROSS_INDEX_FIPS_CAP) -> list[str]:
    out: list[str] = []
    for fips in _iter_county_fips_from_census_buckets(census_results):
        out.append(fips)
        if len(out) >= cap:
            break
    if out:
        return out
    for fips in _iter_county_fips_from_census_hits(census_results):
        out.append(fips)
        if len(out) >= cap:
            break
    return out

def _extract_fips_for_reverse_filter(census_results: dict, cap: int=_REVERSE_CROSS_INDEX_FIPS_CAP) -> tuple[list[str], bool]:
    out: list[str] = []
    cap_breached = False
    for fips in _iter_county_fips_from_census_buckets(census_results):
        if len(out) >= cap:
            cap_breached = True
            logger.error('Reverse cross-index FIPS extraction hit hard ceiling (%d); additional matching counties are being dropped. User will be advised to scope by state.', cap)
            break
        out.append(fips)
    return (out, cap_breached)

def _extract_fips_from_census_results(census_results: dict, cap: int) -> list[str]:
    return _extract_fips_for_forward_display(census_results, cap=cap)
_ABSURD_LISTING_PPA_USD = 5000000

def _exclude_absurd_ppa_hits(results) -> int:
    if not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    if not isinstance(hits, list) or not hits:
        return 0
    survivors: list = []
    excluded_values: list[float] = []
    for hit in hits:
        src = hit.get('_source') if isinstance(hit, dict) else None
        ppa = src.get('mls_priceperacre') if isinstance(src, dict) else None
        try:
            ppa_val = float(ppa) if ppa is not None else None
        except (TypeError, ValueError):
            ppa_val = None
        if ppa_val is not None and ppa_val > _ABSURD_LISTING_PPA_USD:
            excluded_values.append(ppa_val)
            continue
        survivors.append(hit)
    if not excluded_values:
        return 0
    hits_block['hits'] = survivors
    results['_absurd_ppa_excluded'] = len(excluded_values)
    logger.warning('Absurd-PPA cap: excluded %d listing hit(s) with mls_priceperacre > $%s. Values: %s', len(excluded_values), f'{_ABSURD_LISTING_PPA_USD:,}', [f'${v:,.0f}' for v in excluded_values])
    return len(excluded_values)
_ZERO_RESULT_ALERT_DAILY_CAP = 5

def _dsl_is_listing_shaped(dsl, uses_pop_index: bool) -> bool:
    if not isinstance(dsl, dict) or uses_pop_index:
        return False
    if dsl.get('aggs') or dsl.get('aggregations'):
        return False
    return True

def _listing_total(results) -> int | None:
    if not isinstance(results, dict):
        return None
    hits = results.get('hits')
    if not isinstance(hits, dict):
        return None
    total = hits.get('total')
    if isinstance(total, dict):
        total = total.get('value')
    return total if isinstance(total, int) else None

async def _send_zero_result_alert(message: str, session_id: str, dsl: dict) -> None:
    import hashlib
    from services.slack_logger import _truncate_for_log, slack_logger
    norm = cache_service._normalize_query(message or '')
    qhash = cache_service._query_hash(norm)[:16]
    day = datetime.now(timezone.utc).strftime('%Y%m%d')
    dedupe_key = f'zero_alert:seen:{day}:{qhash}'
    if await cache_service._get(dedupe_key):
        logger.info('E3 zero-result alert deduped (qhash=%s)', qhash)
        return
    count_key = f'zero_alert:count:{day}'
    raw = await cache_service._get(count_key)
    count = int(raw) if raw and str(raw).isdigit() else 0
    if count >= _ZERO_RESULT_ALERT_DAILY_CAP:
        logger.warning('E3 zero-result alert suppressed by daily cap (%d/day). qhash=%s query=%r', _ZERO_RESULT_ALERT_DAILY_CAP, qhash, (message or '')[:80])
        return
    await cache_service._setex(dedupe_key, 86400, '1')
    await cache_service._setex(count_key, 86400, str(count + 1))
    dsl_filters = ''
    try:
        dsl_filters = json.dumps((dsl or {}).get('query') or {})[:300]
    except Exception:
        dsl_filters = '(unserializable)'
    text = f":mag: *Zero-result alert* — an answerable listing query returned 0 results.\n> {_truncate_for_log(message)}\nsession `{(session_id or '')[:8]}` · DSL: `{dsl_filters}`\nHuman check: real data gap, or DSL bug? ({count + 1}/{_ZERO_RESULT_ALERT_DAILY_CAP} today)"
    ok = await slack_logger.post_one_shot_message(text)
    if not ok:
        logger.warning('E3 zero-result alert: Slack post failed/disabled — alert lost (accepted risk; nightly portal-recon backstops). qhash=%s', qhash)

def maybe_fire_zero_result_alert(dsl, results, uses_pop_index: bool, classification, user_id, session_id: str, message: str) -> str:
    if isinstance(classification, dict):
        intent = classification.get('intent')
    else:
        intent = getattr(classification, 'intent', None)
    if intent != 'answerable':
        return 'skip:intent'
    if user_id in get_settings().internal_user_id_set:
        return 'skip:internal_user'
    if not _dsl_is_listing_shaped(dsl, uses_pop_index):
        return 'skip:not_listing_shaped'
    total = _listing_total(results)
    if total is None:
        return 'skip:no_total'
    if total != 0:
        return 'skip:nonzero'
    fire_and_forget(_send_zero_result_alert(message, session_id, dsl), label='zero-result-alert', log_args={'session_id': (session_id or '')[:8]})
    return 'scheduled'

def _alias_windowed_metric_keys(node: dict) -> None:
    from services.elasticsearch import _WINDOWED_AGG_RE, canonical_windowed_base
    by_base: dict = {}
    for key in list(node.keys()):
        if not isinstance(key, str):
            continue
        m = _WINDOWED_AGG_RE.match(key)
        if not m:
            continue
        base = canonical_windowed_base(m.group('base'))
        if base:
            by_base.setdefault(base, []).append(key)
    for base, keys in by_base.items():
        if base in node:
            continue
        if len(keys) == 1:
            chosen = keys[0]
        else:

            def _months(k: str) -> float:
                m = _WINDOWED_AGG_RE.match(k)
                if not m:
                    return 0.0
                n = int(m.group('n'))
                return n / 30.0 if k.rstrip().endswith(('d', 'day', 'days')) else n
            chosen = min(keys, key=lambda k: (abs(_months(k) - 12), k))
            logger.info('W2: %r has %d windows (%s); aliasing %r as the canonical (closest to the 12-month platform contract). Others kept.', base, len(keys), ', '.join(sorted(keys)), chosen)
        node[base] = node[chosen]
        logger.info('W2: aliased results agg %r -> %r', chosen, base)

def _annotate_all_fips_buckets(results) -> object:
    target = results
    if not isinstance(target, dict):
        logger.warning('FIPS annotator: unrecognized results type %s, skipping annotation — county_name will be missing from formatter payload', type(results).__name__)
        return results
    unknown_count = 0
    resolved_count = 0
    rollup_count = 0

    def _walk(obj):
        nonlocal unknown_count, resolved_count, rollup_count
        if isinstance(obj, dict):
            _alias_windowed_metric_keys(obj)
            if 'key' in obj and 'county_name' not in obj:
                raw = obj['key']
                if raw is not None:
                    fips_str = None
                    if isinstance(raw, (int, float)):
                        fips_str = str(int(raw)).zfill(5)
                    elif isinstance(raw, str) and raw.isdigit():
                        fips_str = raw.zfill(5)
                    if fips_str and len(fips_str) == 5:
                        is_rollup = fips_str.endswith('000')
                        if is_rollup:
                            obj['county_name'] = None
                            obj['state_rollup'] = True
                            rollup_count += 1
                        else:
                            name = fips_to_county_name(fips_str)
                            obj['county_name'] = name
                            obj['state_rollup'] = False
                            obj['fips_code'] = fips_str
                            if name.startswith('FIPS '):
                                unknown_count += 1
                            else:
                                resolved_count += 1
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)
    _walk(target)
    total = resolved_count + rollup_count + unknown_count
    if total > 0:
        logger.info('FIPS annotator: %d bucket(s) processed (%d resolved, %d state-rollups, %d unknown)', total, resolved_count, rollup_count, unknown_count)
    if unknown_count > 0:
        logger.debug("FIPS annotator: %d bucket(s) had unresolved FIPS codes (rendered as 'FIPS <code>' placeholder)", unknown_count)
    return results

def _agg_val(bucket: dict, key: str):
    sub = bucket.get(key)
    if isinstance(sub, dict):
        return sub.get('value')
    return None

def _precompute_census_derived(results) -> None:
    target = results
    if not isinstance(target, dict):
        return
    injected = 0

    def _walk(obj):
        nonlocal injected
        if isinstance(obj, dict):
            if 'y2024_val' in obj and '_computed' not in obj:
                computed = {}
                y2024 = _agg_val(obj, 'y2024_val')
                y2023 = _agg_val(obj, 'y2023_val')
                y2014 = _agg_val(obj, 'y2014_val')
                y2013 = _agg_val(obj, 'y2013_val')
                sqmi = _agg_val(obj, 'sqmi_val')
                if y2024 is not None:
                    computed['population_2024'] = round_metric('population', y2024)
                if sqmi and sqmi > 0 and (y2024 is not None):
                    computed['density_2024'] = round_metric('density', y2024 / sqmi)
                if y2024 is not None and y2014 and (y2014 > 0):
                    computed['growth_pct_10yr'] = round_metric('growth_10yr', (y2024 - y2014) / y2014 * 100)
                elif y2024 is not None and y2013 and (y2013 > 0):
                    computed['growth_pct_10yr'] = round_metric('growth_10yr', (y2024 - y2013) / y2013 * 100)
                if y2024 is not None and y2023 and (y2023 > 0):
                    computed['growth_pct_1yr'] = round_metric('growth_1yr', (y2024 - y2023) / y2023 * 100)
                if computed:
                    obj['_computed'] = computed
                    injected += 1
            for v in obj.values():
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)
    _walk(target)
    hits_obj = target.get('hits') if isinstance(target, dict) else None
    hits = hits_obj.get('hits') if isinstance(hits_obj, dict) else None
    if isinstance(hits, list):
        for h in hits:
            if not isinstance(h, dict):
                continue
            src = h.get('_source')
            if not isinstance(src, dict) or '_computed' in src:
                continue
            y2024 = src.get('y2024')
            y2014 = src.get('y2014')
            y2013 = src.get('y2013')
            y2023 = src.get('y2023')
            sqmi = src.get('sqmi')
            computed: dict = {}
            if isinstance(y2024, (int, float)):
                computed['population_2024'] = round_metric('population', y2024)
            if isinstance(sqmi, (int, float)) and sqmi > 0 and isinstance(y2024, (int, float)):
                computed['density_2024'] = round_metric('density', y2024 / sqmi)
            if isinstance(y2024, (int, float)) and isinstance(y2014, (int, float)) and (y2014 > 0):
                computed['growth_pct_10yr'] = round_metric('growth_10yr', (y2024 - y2014) / y2014 * 100)
            elif isinstance(y2024, (int, float)) and isinstance(y2013, (int, float)) and (y2013 > 0):
                computed['growth_pct_10yr'] = round_metric('growth_10yr', (y2024 - y2013) / y2013 * 100)
            if isinstance(y2024, (int, float)) and isinstance(y2023, (int, float)) and (y2023 > 0):
                computed['growth_pct_1yr'] = round_metric('growth_1yr', (y2024 - y2023) / y2023 * 100)
            if computed:
                src['_computed'] = computed
                injected += 1
    if injected:
        logger.info('Census precompute: injected _computed into %d bucket(s)', injected)
_VALID_OPS = {'<', '>', '<=', '>='}
_ACREAGE_TIERS: tuple[tuple[str, dict], ...] = (('0-1', {'to': 1}), ('1-2', {'from': 1, 'to': 2}), ('2-5', {'from': 2, 'to': 5}), ('5-10', {'from': 5, 'to': 10}), ('10-20', {'from': 10, 'to': 20}), ('20-50', {'from': 20, 'to': 50}), ('50-100', {'from': 50, 'to': 100}), ('100+', {'from': 100}))
_TIME_WINDOWS: tuple[tuple[str, str], ...] = (('7 Days', 'now-7d/d'), ('14 Days', 'now-14d/d'), ('30 Days', 'now-30d/d'), ('90 Days', 'now-90d/d'), ('6 Months', 'now-180d/d'), ('1 Year', 'now-365d/d'), ('2 Years', 'now-730d/d'), ('3 Years', 'now-1095d/d'), ('5 Years', 'now-1825d/d'))
_VISIBLE_ROW_CAP = 20
_REFETCH_SIZE = 500
_REFETCH_MIN_EXCLUDED = 1

def _surviving_hit_count(results) -> int:
    if not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    return len(hits) if isinstance(hits, list) else 0

def _integrity_excluded_total(results) -> int:
    if not isinstance(results, dict):
        return 0
    total = 0
    for key in ('_absurd_ppa_excluded', '_nonarms_price_floor_excluded', '_ppa_area_mismatch_excluded', '_inactive_substatus_excluded', '_lease_only_excluded', '_ppa_range_violation_excluded'):
        v = results.get(key)
        if isinstance(v, (int, float)) and v > 0:
            total += int(v)
    return total

def _wants_wider_window(results, dsl) -> bool:
    if not isinstance(dsl, dict) or not isinstance(results, dict):
        return False
    size = dsl.get('size')
    if not isinstance(size, int) or size <= 0:
        return False
    if size >= _REFETCH_SIZE:
        return False
    if _surviving_hit_count(results) >= _VISIBLE_ROW_CAP:
        return False
    if _integrity_excluded_total(results) < _REFETCH_MIN_EXCLUDED:
        return False
    hits_block = results.get('hits') or {}
    total = hits_block.get('total') or {}
    total_value = total.get('value') if isinstance(total, dict) else None
    if isinstance(total_value, (int, float)) and total_value <= size:
        return False
    return True

def _normalize_hit_addresses(results) -> int:
    if not isinstance(results, dict):
        return 0
    hits_block = results.get('hits')
    if not isinstance(hits_block, dict):
        return 0
    hits = hits_block.get('hits')
    if not isinstance(hits, list):
        return 0
    try:
        from services.render_format import street_address_label
    except Exception:
        return 0
    changed = 0
    for hit in hits:
        src = hit.get('_source') if isinstance(hit, dict) else None
        if not isinstance(src, dict) or 'address' not in src:
            continue
        raw = src.get('address')
        try:
            cleaned = street_address_label(raw)
        except Exception:
            continue
        if cleaned != raw:
            src['address'] = cleaned
            changed += 1
    return changed

def _run_listing_integrity_filters(results, dsl=None) -> None:
    from services.geo_search import exclude_inactive_substatus_listing_hits, exclude_lease_only_listing_hits, exclude_nonarms_priced_listing_hits, exclude_ppa_range_violating_listing_hits
    _exclude_absurd_ppa_hits(results)
    exclude_nonarms_priced_listing_hits(results)
    exclude_inactive_substatus_listing_hits(results)
    exclude_lease_only_listing_hits(results)
    _normalize_hit_addresses(results)
    if dsl is not None:
        exclude_ppa_range_violating_listing_hits(results, dsl)

async def _filter_listings_with_refetch(results, dsl, execute):
    _run_listing_integrity_filters(results, dsl)
    if not _wants_wider_window(results, dsl):
        return results
    import copy as _copy
    before = _surviving_hit_count(results)
    wider = _copy.deepcopy(dsl)
    wider['size'] = _REFETCH_SIZE
    try:
        wider_results = await execute(wider)
    except Exception as e:
        logger.warning('listing re-fetch failed (%s) — keeping the %d row(s) we have', e, before)
        return results
    if not isinstance(wider_results, dict):
        return results
    _run_listing_integrity_filters(wider_results, dsl)
    after = _surviving_hit_count(wider_results)
    if after <= before:
        return results
    logger.info('listing re-fetch: %d -> %d usable rows (size %s -> %d) after %d integrity exclusions ate the first window', before, after, dsl.get('size'), _REFETCH_SIZE, _integrity_excluded_total(results))
    return wider_results
_DISPLAY_CAP_MAX = 50
_SPELLED_DISPLAY_COUNT = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10, 'eleven': 11, 'twelve': 12, 'fifteen': 15, 'twenty': 20}
_RANKABLE_ENTITY = '(?:count(?:y|ies)|states?|zips?|zip\\s*codes?|listings?|parcels?|comps?|properties|markets?)'
_REQUESTED_DISPLAY_COUNT_RE = re.compile('\\btop\\s+(\\d{1,3})\\b(?!\\s*(?:%|percent|percentile))(?:\\s+\\w+){0,2}?\\s+' + _RANKABLE_ENTITY + '\\b|\\b(\\d{1,3})\\s+(?:\\w{2}\\s+)?counties\\b|\\b(' + '|'.join(_SPELLED_DISPLAY_COUNT) + ')\\s+(?:\\w{2}\\s+)?counties\\b', re.IGNORECASE)

def _extract_requested_display_count(message: Optional[str]) -> Optional[int]:
    m = _REQUESTED_DISPLAY_COUNT_RE.search(message or '')
    if not m:
        return None
    raw = next((g for g in m.groups() if g), None)
    if raw is None:
        return None
    n = int(raw) if raw.isdigit() else _SPELLED_DISPLAY_COUNT.get(raw.lower())
    if n and n >= 1:
        return min(n, 50)
    return None

def _resolve_display_cap(message: Optional[str], classification) -> Optional[int]:
    requested = _extract_requested_display_count(message)
    if requested is None:
        return None
    return min(requested, _DISPLAY_CAP_MAX)

def _derive_primary_metric_from_classification(classification) -> Optional[str]:
    if classification is None:
        return None
    if hasattr(classification, 'market_filters'):
        try:
            from services.render_context import derive_primary_metric
            return derive_primary_metric(classification)
        except Exception:
            pass
        return None
    if not isinstance(classification, dict):
        return None
    mf = classification.get('market_filters') or {}
    if isinstance(mf, dict):
        for field_name in ('str_pct', 'ar_pct', 'mos', 'dom', 'ppa'):
            threshold = mf.get(field_name)
            if not isinstance(threshold, dict):
                continue
            op = threshold.get('operator')
            val = threshold.get('value')
            min_v = threshold.get('min')
            max_v = threshold.get('max')
            if op is not None and val is not None:
                return field_name
            if min_v is not None or max_v is not None:
                return field_name
    metrics = classification.get('metrics_mentioned') or []
    pf = classification.get('population_filter') or {}
    if isinstance(pf, dict) and pf.get('field'):
        try:
            from services.render_context import _first_rankable_market_metric
            first_market = _first_rankable_market_metric(metrics)
        except Exception:
            first_market = None
        if first_market:
            return first_market
        return pf.get('field')
    if metrics:
        return metrics[0]
    return None

def _status_hint_from_dsl(dsl: Optional[dict]) -> Optional[str]:
    if not isinstance(dsl, dict):
        return None
    q = dsl.get('query')
    filters = q.get('bool', {}).get('filter', []) if isinstance(q, dict) else []
    if not isinstance(filters, list):
        return None
    for f in filters:
        if not isinstance(f, dict):
            continue
        for ck in ('term', 'terms'):
            clause = f.get(ck)
            if isinstance(clause, dict) and 'mls_status' in clause:
                v = clause['mls_status']
                vals = [str(x).lower() for x in (v if isinstance(v, list) else [v])]
                if any((x in ('sold', 'closed') for x in vals)):
                    return 'sold'
                if 'active' in vals:
                    return 'active'
    if ElasticsearchService.dsl_targets_parcel_index(dsl):
        return 'parcels'
    return None

def _parcel_threshold_from_dsl(dsl: Optional[dict]) -> Optional[int]:
    if not isinstance(dsl, dict):
        return None
    aggs = dsl.get('aggs') or dsl.get('aggregations') or {}
    if not isinstance(aggs, dict):
        return None
    for agg in aggs.values():
        if isinstance(agg, dict) and isinstance(agg.get('terms'), dict):
            mdc = agg['terms'].get('min_doc_count')
            if isinstance(mdc, int) and mdc > 1:
                return mdc
    return None

def _relabel_count_header_for_parcels(table_md: Optional[str]) -> Optional[str]:
    if not isinstance(table_md, str) or 'Listings' not in table_md:
        return table_md
    return table_md.replace('Listings', 'Parcels')
_COMP_MAP_ID_CAP = 100

def _comp_map_ids(comp_set) -> list:
    try:
        _source = comp_set.valid_comps() if comp_set is not None else []
    except Exception:
        _source = getattr(comp_set, 'comps', None) or []
    out: list[int] = []
    for c in _source or []:
        pid = getattr(c, 'mls_propertyid', None)
        if pid is None:
            pid = (getattr(c, 'source', None) or {}).get('mls_propertyid')
        if pid is None:
            continue
        try:
            out.append(int(pid))
        except (TypeError, ValueError):
            continue
        if len(out) >= _COMP_MAP_ID_CAP:
            break
    return out

def _comp_map_subject(comp_set, anchor) -> 'dict | None':
    lat = getattr(anchor, 'lat', None)
    lon = getattr(anchor, 'lon', None)
    if lat is None or lon is None:
        return None
    try:
        return {'lat': float(lat), 'lon': float(lon)}
    except (TypeError, ValueError):
        return None

def _statuses_in_results(results) -> list:
    out: set = set()
    if not isinstance(results, dict):
        return []
    hits = (results.get('hits') or {}).get('hits') if isinstance(results.get('hits'), dict) else None
    for h in hits or []:
        src = h.get('_source') if isinstance(h, dict) else None
        st = (src or {}).get('mls_status')
        if isinstance(st, str) and st.strip():
            out.add(st.strip().lower())

    def _walk(node) -> None:
        if isinstance(node, dict):
            for key, alias in (('sold_count', 'sold'), ('active_count', 'active')):
                block = node.get(key)
                if isinstance(block, dict):
                    n = block.get('doc_count')
                    if isinstance(n, int) and n > 0:
                        out.add(alias)
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)
    for key in ('aggregations', 'aggs', '_county_rollup'):
        if key in results:
            _walk(results[key])
    return sorted(out)
_ROLLUP_SAMPLE_FLOOR = 3
_ROLLUP_METRIC_COLUMN_CAP = 5

def _render_county_rollup_table(results) -> str:
    if not isinstance(results, dict):
        return ''
    rollup = results.get('_county_rollup')
    if not isinstance(rollup, dict) or not rollup:
        return ''
    node = None
    for _k, _v in rollup.items():
        if isinstance(_v, dict) and isinstance(_v.get('buckets'), list) and _v['buckets']:
            node = _v
            break
    if node is None:
        return ''
    buckets = node['buckets'][:20]
    from services.render_format import cell_entity_label
    from services.cell_formatters import markdown_str
    metric_keys: list[str] = []
    for b in buckets:
        for k, v in b.items():
            if k in ('key', 'key_as_string', 'doc_count', 'county_name'):
                continue
            if not isinstance(v, dict):
                continue
            if 'doc_count' in v:
                continue
            if ('value' in v or 'values' in v) and k not in metric_keys:
                metric_keys.append(k)

    def _metric_rank(key: str) -> int:
        k = key.lower()
        if 'ppa' in k:
            return 0
        if 'acre' in k:
            return 1
        if 'price' in k:
            return 2
        if 'dom' in k:
            return 3
        return 4
    metric_keys = sorted(metric_keys, key=_metric_rank)[:_ROLLUP_METRIC_COLUMN_CAP]

    def _scalar(b, k):
        bucket_n = b.get('doc_count')
        if isinstance(bucket_n, int) and bucket_n < _ROLLUP_SAMPLE_FLOOR:
            return '—'
        n = b.get(k)
        if not isinstance(n, dict):
            return '—'
        if isinstance(n.get('values'), dict):
            v = n['values'].get('50.0')
        else:
            v = n.get('value')
        if v is None:
            return '—'
        try:
            fv = float(v)
        except (TypeError, ValueError):
            return '—'
        return f'{fv:,.0f}' if abs(fv) >= 100 else f'{fv:,.1f}'
    _kept: list[str] = []
    _seen_cols: list[tuple] = []
    for k in metric_keys:
        col = tuple((_scalar(b, k) for b in buckets))
        if all((c == '—' for c in col)) or col in _seen_cols:
            continue
        _seen_cols.append(col)
        _kept.append(k)
    metric_keys = _kept
    headers = ['County', 'Listings'] + [k.replace('_', ' ').title() for k in metric_keys]
    lines = ['County breakdown of these listings:', '', '| ' + ' | '.join(headers) + ' |', '|' + '|'.join(['---'] * len(headers)) + '|']
    for b in buckets:
        label = b.get('county_name') or b.get('key_as_string') or b.get('key')
        try:
            label = cell_entity_label(label)
        except Exception:
            label = str(label)
        row = [markdown_str(label), f"{int(b.get('doc_count') or 0):,}"]
        row += [_scalar(b, k) for k in metric_keys]
        lines.append('| ' + ' | '.join(row) + ' |')
    total = len(node['buckets'])
    if total > len(buckets):
        lines.append('')
        _more = node.get('sum_other_doc_count') or 0
        _total = f'{total}+' if isinstance(_more, (int, float)) and _more > 0 else f'{total}'
        lines.append(f'_Showing the top {len(buckets)} of {_total} counties._')
    return '\n'.join(lines)

def _build_streaming_table_block(results, *, truth_set=None, state_hint: Optional[str]=None, dsl: Optional[dict]=None, primary_metric: Optional[str]=None, injected_metrics: Optional[list[str]]=None, derived_metrics: Optional[dict]=None, requested_metrics: Optional[list[str]]=None, display_cap: Optional[int]=None, classification: Optional[dict]=None) -> Optional[str]:
    _is_zip = _is_zip_render(dsl, results)
    if _is_zip:
        from services.matrix_builder import build_comparison_matrix
        from services.elasticsearch import extract_terms_order_direction
        matrix = build_comparison_matrix(results, max_rows=20, state_hint=state_hint, key_kind='zip', derived_metrics=derived_metrics, requested_metrics=requested_metrics, primary_metric=primary_metric, status_hint=_status_hint_from_dsl(dsl), sort_direction=extract_terms_order_direction(dsl, primary_metric))
        if matrix is None:
            return None
        md = matrix.get('markdown') or ''
        return md if md.strip() else None
    'Phase 14c.1 (5/6) — pre-render the visible table block for the\n    streaming formatter via the deterministic Python table renderer.\n\n    Reuses the same renderer Phase 14b expand + CSV use, applied to\n    the FIRST 20 rows for property listings or FIRST 20 buckets for\n    aggregates / cross-index. The resulting markdown block is passed\n    to `claude_service.stream_formatted_response(precomputed_table_block=...)`\n    and substituted in place of the `<<INSERT_TABLE>>` sentinel\n    Sonnet emits.\n\n    Returns None for educational / conversational / no-data turns —\n    those don\'t need a table; the formatter\'s prose carries the answer.\n\n    Phase 16d (5/8) — `truth_set` is the canonical RenderTruthSet built\n    by Phase 10.2 + 10.4a. When provided AND the path is county_aggregate,\n    rendered rows come from truth_set.counties only (filter-compliance\n    survivors) — NOT raw ES buckets. Closes a reviewer\'s 5/8 16:43 cascade:\n\n      Pre-16d: truth_set drops 13 violators → empty → Sonnet writes\n      "no counties matched" prose → BUT raw bucket renderer still emits\n      13 rows from aggregations.by_county.buckets → user sees prose\n      that denies what table shows.\n\n      Post-16d: truth_set empty → return None → sentinel substitution\n      emits empty token → no contradictory table.\n\n      Truth_set non-empty → render only those FIPS.\n\n    Property_listing + cross_index paths are unchanged (no truth_set\n    semantics today). Backwards compat: when truth_set is None, the\n    aggregate path falls through to existing raw-bucket rendering.\n    '
    if results is None:
        return None
    if not isinstance(results, dict):
        return None
    from services.cross_index_merge import merge_cross_index_buckets, reorder_cross_index_halves_to_rank
    from services.narrow_table_header import sort_buckets_by_metric, sort_direction_for
    from services.render_context import SortInstruction
    from services.render_emit import table_to_markdown
    from services.table_renderer import render_aggregate_rows, render_aggregate_rows_from_truth, render_property_rows
    sort_instruction = None
    if primary_metric:
        from services.elasticsearch import extract_terms_order_direction
        direction = extract_terms_order_direction(dsl, primary_metric)
        if direction is None:
            direction = sort_direction_for(primary_metric)
        if direction is not None:
            sort_instruction = SortInstruction(key=primary_metric, direction=direction)

    def _wrap_spec(spec) -> Optional[str]:
        if spec is None:
            return None
        if isinstance(results, dict):
            results.setdefault('_table_spec', spec)
        if not spec.rows:
            return None
        return table_to_markdown(spec, hide_null=True)
    if results.get('_cross_index'):
        merged = merge_cross_index_buckets(results, primary_metric=primary_metric)
        if not merged:
            return None
        if merged and all((r.get('_market_missing') for r in merged)):
            results.setdefault('_constraint_warning', 'No county in this set has recent sold-land data matching the price filter, so the figures below are population and density only — treat the land-pricing side as unmeasured, not as met.')
        reorder_cross_index_halves_to_rank(results, merged)
        if truth_set is not None:
            counties = getattr(truth_set, 'counties', None)
            if not counties:
                return None
            spec = render_aggregate_rows_from_truth(truth_set, merged, start_index=0, end_index=display_cap or _VISIBLE_ROW_CAP, state_hint=state_hint, dsl=dsl, primary_metric=primary_metric, injected_metrics=injected_metrics, sort_instruction=sort_instruction)
            return _wrap_spec(spec)
        spec = render_aggregate_rows(merged, start_index=0, end_index=display_cap or _VISIBLE_ROW_CAP, state_hint=state_hint, dsl=dsl, primary_metric=primary_metric, injected_metrics=injected_metrics, sort_instruction=sort_instruction)
        return _wrap_spec(spec)
    hits_block = results.get('hits') or {}
    hits = hits_block.get('hits') or []
    if hits:
        if dsl is not None and ElasticsearchService.dsl_targets_population_index(dsl):
            return None
        spec = render_property_rows(hits, start_index=0, end_index=20, state_hint=state_hint)
        md = _wrap_spec(spec)
        excluded = results.get('_absurd_ppa_excluded') if isinstance(results, dict) else None
        if md and excluded:
            noun = 'listing' if excluded == 1 else 'listings'
            cap_m = _ABSURD_LISTING_PPA_USD / 1000000
            md += f'\n\n_{excluded} {noun} hidden: price-per-acre above ${cap_m:g}M/acre is a data-error outlier, not a real market price._'
        nonarms = results.get('_nonarms_price_floor_excluded') if isinstance(results, dict) else None
        if md and nonarms:
            noun = 'listing' if nonarms == 1 else 'listings'
            from services.geo_search import _NONARMS_PRICE_FLOOR
            md += f'\n\n_{nonarms} {noun} hidden: priced at or below ${_NONARMS_PRICE_FLOOR:,.0f}, which indicates a family or quit-claim transfer rather than a market sale._'
        ppa_area_mismatch = results.get('_ppa_area_mismatch_excluded') if isinstance(results, dict) else None
        if md and ppa_area_mismatch:
            noun = 'listing' if ppa_area_mismatch == 1 else 'listings'
            md += f'\n\n_{ppa_area_mismatch} {noun} hidden: their stored price-per-acre disagrees with price divided by acreage — a data error, not a market price._'
        inactive_substatus = results.get('_inactive_substatus_excluded') if isinstance(results, dict) else None
        if md and inactive_substatus:
            noun = 'listing' if inactive_substatus == 1 else 'listings'
            md += f'\n\n_{inactive_substatus} {noun} hidden: tagged active but actually removed, delisted, or already sold — not really available to buy._'
        lease_only = results.get('_lease_only_excluded') if isinstance(results, dict) else None
        if md and lease_only:
            noun = 'listing' if lease_only == 1 else 'listings'
            md += f'\n\n_{lease_only} {noun} hidden: marked lease-only in the listing address — a rental rate, not a purchase price._'
        ppa_range_violations = results.get('_ppa_range_violation_excluded') if isinstance(results, dict) else None
        if md and ppa_range_violations:
            noun = 'listing' if ppa_range_violations == 1 else 'listings'
            verb = 'falls' if ppa_range_violations == 1 else 'fall'
            md += f"\n\n_{ppa_range_violations} {noun} hidden: measured against the acreage shown, {('its' if ppa_range_violations == 1 else 'their')} price per acre {verb} outside the range you asked for._"
        _rollup_md = _render_county_rollup_table(results)
        if md and _rollup_md:
            md += '\n\n' + _rollup_md
        return md
    aggregations = results.get('aggregations')
    if isinstance(aggregations, dict):
        by_county = aggregations.get('by_county')
        if isinstance(by_county, dict):
            buckets = by_county.get('buckets')
            if isinstance(buckets, list) and buckets:
                _sorted = sort_buckets_by_metric(buckets, primary_metric, sort_instruction.direction if sort_instruction else None)
                if _sorted is not buckets:
                    by_county['buckets'] = _sorted
                    buckets = _sorted
                if truth_set is not None:
                    counties = getattr(truth_set, 'counties', None)
                    if not counties:
                        return None
                    _cap = min(len(counties), display_cap or _VISIBLE_ROW_CAP)
                    spec = render_aggregate_rows_from_truth(truth_set, buckets, start_index=0, end_index=_cap, state_hint=state_hint, dsl=dsl, primary_metric=primary_metric, injected_metrics=injected_metrics, sort_instruction=sort_instruction)
                    return _wrap_spec(spec)
                spec = render_aggregate_rows(buckets, start_index=0, end_index=display_cap or _VISIBLE_ROW_CAP, state_hint=state_hint, dsl=dsl, primary_metric=primary_metric, injected_metrics=injected_metrics, sort_instruction=sort_instruction)
                return _wrap_spec(spec)
        if _wants_a_table(classification):
            from services.bucket_source import resolve_table_buckets
            agg_name, rows = resolve_table_buckets(aggregations)
            if rows:
                logger.info('table: rendering non-county aggregation %r (%d rows) — previously prose-only', agg_name, len(rows))
                spec = render_aggregate_rows(rows, start_index=0, end_index=display_cap or _VISIBLE_ROW_CAP, state_hint=state_hint, dsl=dsl, primary_metric=primary_metric, injected_metrics=injected_metrics, sort_instruction=sort_instruction)
                return _wrap_spec(spec)
    return None

def _wants_a_table(classification) -> bool:
    if not isinstance(classification, dict):
        return False
    if classification.get('intent') != 'answerable':
        return False
    return bool(classification.get('metrics_mentioned') or classification.get('comparison_intent') or classification.get('is_market_query'))

def _validator_delta(before: str, after: str) -> str:
    if after == before:
        return ''
    if not after.startswith(before):
        logger.warning('prose validator REWROTE the response post-stream; the streamed text and the persisted text now differ and cannot be reconciled on the wire')
        return ''
    return after[len(before):]

def _run_proseonly_validators(full_response: str, context: str) -> str:
    if not full_response:
        return full_response
    try:
        from services.ppa_validator import maybe_append_warning
        full_response, _ppa_findings = maybe_append_warning(full_response)
        if any((not f.qualified for f in _ppa_findings)):
            logger.warning('Phase 14c.3 PPA validator (%s): %d unqualified absurd values found', context, sum((1 for f in _ppa_findings if not f.qualified)))
    except Exception as e:
        logger.warning('Phase 14c.3 PPA validator (%s) failed (non-fatal): %s', context, e)
    try:
        from services.metric_definition_validator import maybe_append_correction
        full_response, _metric_findings = maybe_append_correction(full_response)
        if _metric_findings:
            logger.warning('metric misdefinition (%s): %s — correction appended', context, [f'{f.abbrev}<-{f.wrong}' for f in _metric_findings])
    except Exception as e:
        logger.warning('metric-definition validator (%s) failed (non-fatal): %s', context, e)
    try:
        from services.prose_precision_validator import check_prose_precision
        _drifts = check_prose_precision(full_response)
        if _drifts:
            logger.warning('Phase 14c.3 prose precision drift (%s): %d cases — %s', context, len(_drifts), [d.note for d in _drifts[:5]])
    except Exception as e:
        logger.warning('Phase 14c.3 prose precision validator (%s) failed (non-fatal): %s', context, e)
    _pre_offsite = full_response
    full_response = strip_offsite_map_suggestion(full_response)
    if full_response != _pre_offsite:
        logger.info('Off-site map suggestion stripped (%s)', context)
    return full_response

def _str_or_empty(value) -> str:
    if value is None or value == '':
        return ''
    try:
        return str(value)
    except Exception:
        return ''

def _strip_county_suffix(name: str) -> str:
    if not name:
        return ''
    s = str(name).strip()
    if ',' in s:
        s = s.split(',', 1)[0].strip()
    for suffix in (' County', ' Parish', ' Borough', ' county'):
        if s.endswith(suffix):
            s = s[:-len(suffix)].strip()
            break
    return s
_COMP_MAP_LOCATION_MODE = ''

def _build_market_comps_filters(comp_set) -> dict:
    anchor = comp_set.anchor if comp_set else None
    anchor_source = (anchor.source if anchor else None) or {}
    canonical_apn = anchor_source.get('_portal_apn') or anchor_source.get('apn') or (getattr(anchor, 'raw_apn', None) if anchor else None) or ''
    user_input_apn = canonical_apn
    user_filters = comp_set.filters or {}
    _band = getattr(comp_set, 'applied_acre_band', None)
    _band_lo = _band_hi = None
    if isinstance(_band, (tuple, list)) and len(_band) == 2:
        _band_lo, _band_hi = (_band[0], _band[1])

    def _acre(key, band_val):
        v = user_filters.get(key)
        if v in (None, '') and band_val is not None:
            import math
            fv = float(band_val)
            if math.isfinite(fv):
                return round(fv, 2)
        return v
    _timeline = getattr(comp_set, 'window_used_days', None) or comp_set.time_window_days or 365
    if getattr(comp_set, 'county_fips', None):
        _map_state = anchor_source.get('state') or anchor_source.get('situsstate') or ''
        _map_county = _strip_county_suffix(str(anchor_source.get('county_name') or anchor_source.get('county') or ''))
        _map_location = 'county'
        _map_radius = ''
        _map_apn = _str_or_empty(canonical_apn)
    else:
        _map_state = ''
        _map_county = ''
        _map_location = _COMP_MAP_LOCATION_MODE
        _map_radius = _str_or_empty(_comp_map_radius(comp_set))
        _map_apn = _str_or_empty(user_input_apn)
    return {'apn': _map_apn, 'price_min': _str_or_empty(user_filters.get('price_min')), 'price_max': _str_or_empty(user_filters.get('price_max')), 'acreage_min': _str_or_empty(_acre('acreage_min', _band_lo)), 'acreage_max': _str_or_empty(_acre('acreage_max', _band_hi)), 'timeline': _str_or_empty(_timeline), 'status': 'active' if getattr(comp_set, 'status', 'sold') == 'active' else 'sold', 'source': False, 'fips': _str_or_empty(pad_fips(anchor_source.get('fips'))), 'state': _str_or_empty(_map_state), 'county': _str_or_empty(_map_county), 'location': _map_location, 'radius': _map_radius}

def _comp_map_excluded_ids(comp_set) -> list:
    if comp_set is None:
        return []
    try:
        kept = {id(c) for c in comp_set.valid_comps()}
    except Exception:
        return []
    out: list[int] = []
    for c in getattr(comp_set, 'comps', None) or []:
        if id(c) in kept:
            continue
        pid = getattr(c, 'mls_propertyid', None)
        if pid is None:
            pid = (getattr(c, 'source', None) or {}).get('mls_propertyid')
        if pid is None:
            continue
        try:
            out.append(int(str(pid).strip()))
        except (TypeError, ValueError):
            continue
        if len(out) >= _COMP_MAP_ID_CAP:
            break
    return out
_PORTAL_APN_GEO_RADIUS = '500m'
_PORTAL_APN_ACRE_TOLERANCE = 0.25

async def _resolve_portal_apn(anchor, subject_acres: float | None=None) -> str:
    if anchor is None:
        return ''
    source = getattr(anchor, 'source', None) or {}
    if getattr(anchor, 'anchor_type', None) == 'apn':
        return _str_or_empty(source.get('apn'))
    lat, lon = (getattr(anchor, 'lat', None), getattr(anchor, 'lon', None))
    fips = source.get('fips')
    if lat is None or lon is None or (not fips):
        return ''
    try:
        from services.elasticsearch import es_service
        res = await es_service.execute_main_data_index_query({'size': 60, '_source': ['apn', 'calc_acres', 'lotsizeacres'], 'sort': [{'_geo_distance': {'location': {'lat': lat, 'lon': lon}, 'order': 'asc', 'unit': 'm'}}], 'query': {'bool': {'filter': [{'term': {'fips': pad_fips(fips)}}, {'geo_distance': {'distance': _PORTAL_APN_GEO_RADIUS, 'location': {'lat': lat, 'lon': lon}}}]}}})
        hits = ((res or {}).get('hits') or {}).get('hits') or []
        cands = []
        for h in hits:
            s = (h or {}).get('_source') or {}
            if s.get('apn'):
                cands.append((s['apn'], s.get('calc_acres') if s.get('calc_acres') is not None else s.get('lotsizeacres')))
        if not cands:
            logger.info('WS-4: no parcel within %s of the subject (fips=%s) — sending a blank APN so the map degrades to county browse, not 20,000', _PORTAL_APN_GEO_RADIUS, fips)
            return ''
        if subject_acres and subject_acres > 0:
            for apn, acres in cands:
                if not acres or acres <= 0:
                    continue
                drift = abs(acres - subject_acres) / subject_acres
                if drift <= _PORTAL_APN_ACRE_TOLERANCE:
                    logger.info('WS-8: portal APN %r (%.2f ac) is the nearest parcel matching a %.2f ac subject (%.0f%% off) — %d candidate(s) within %s', apn, acres, subject_acres, drift * 100, len(cands), _PORTAL_APN_GEO_RADIUS)
                    return _str_or_empty(apn)
            logger.info('WS-8: none of %d parcel(s) within %s is within %.0f%% of the %.2f ac subject — refusing to send a wrong APN; blank means county browse, which is bounded', len(cands), _PORTAL_APN_GEO_RADIUS, _PORTAL_APN_ACRE_TOLERANCE * 100, subject_acres)
            return ''
        if len(cands) == 1:
            logger.info('WS-8: single parcel in radius, no subject size — %r', cands[0][0])
            return _str_or_empty(cands[0][0])
        logger.info('WS-8: %d candidates and no subject acreage to disambiguate — sending a blank APN rather than guessing', len(cands))
    except Exception as e:
        logger.warning('WS-4 portal-APN lookup failed (non-fatal): %s', e)
    return ''

def _comp_map_radius(comp_set) -> 'int | float | None':
    if comp_set is None:
        return 10
    if getattr(comp_set, 'county_fips', None):
        import math
        try:
            shown = comp_set.displayed_comps_for(include_outliers=False)
        except Exception:
            shown = getattr(comp_set, 'comps', []) or []
        dists = [float(c.distance_mi) for c in shown if getattr(c, 'distance_mi', None) is not None]
        if dists:
            return max(1, int(math.ceil(max(dists))))
        return 10
    return comp_set.radius_used or 10
_SHOW_ON_MAP_OPEN_RE = re.compile('\\n?[ \\t]{0,8}\\[show on map\\][ \\t]{0,4}\\(', re.IGNORECASE)
_SHOW_ON_MAP_HOLDBACK = 64
_SHOW_ON_MAP_MAX_SWALLOW = 8192
_SHOW_ON_MAP_PROSE_RE = re.compile('\\n?[ \\t]{0,8}\\[show on map\\][ \\t]{0,4}\\([^)\\n]*\\)[ \\t]{0,8}', re.IGNORECASE)

async def _strip_show_on_map_prose(token_gen):
    buf = ''
    swallowing = False
    swallowed = 0
    async for tok in token_gen:
        buf += tok
        while True:
            if swallowing:
                cut = buf.find(')')
                nl = buf.find('\n')
                if 0 <= nl < (cut if cut >= 0 else len(buf)):
                    buf, swallowing = (buf[nl:], False)
                    continue
                if cut >= 0:
                    buf, swallowing = (buf[cut + 1:], False)
                    continue
                swallowed += len(buf)
                buf = ''
                if swallowed > _SHOW_ON_MAP_MAX_SWALLOW:
                    swallowing = False
                    continue
                break
            m = _SHOW_ON_MAP_OPEN_RE.search(buf)
            if m:
                if m.start():
                    yield buf[:m.start()]
                buf, swallowing, swallowed = (buf[m.end():], True, 0)
                continue
            if len(buf) > _SHOW_ON_MAP_HOLDBACK:
                emit, buf = (buf[:-_SHOW_ON_MAP_HOLDBACK], buf[-_SHOW_ON_MAP_HOLDBACK:])
                if emit:
                    yield emit
            break
    if buf and (not swallowing):
        yield buf
_OFFSITE_MAP_SUGGESTION_RE = re.compile('\\n{1,2}[ \\t]*[^\\n]{0,250}?\\b(?:google\\s{1,3}earth|google\\s{1,3}maps|gis\\s{1,3}(?:tool|software|application|program)s?|satellite\\s{1,3}imagery)\\b[^\\n]{0,250}[.:](?:[ \\t]*\\n[ \\t]*[-*•][^\\n]{0,160}){0,20}', re.IGNORECASE)
_OFFSITE_HOLDBACK = 4500

def strip_offsite_map_suggestion(text: str) -> str:
    if not isinstance(text, str):
        return text
    return _OFFSITE_MAP_SUGGESTION_RE.sub('', text)

async def _strip_offsite_map_stream(token_gen):
    buf = ''
    async for tok in token_gen:
        buf += tok
        if len(buf) > _OFFSITE_HOLDBACK:
            emit, buf = (buf[:-_OFFSITE_HOLDBACK], buf[-_OFFSITE_HOLDBACK:])
            for m in _OFFSITE_MAP_SUGGESTION_RE.finditer(emit + buf):
                if m.start() < len(emit) <= m.end():
                    keep = emit[m.start():]
                    emit, buf = (emit[:m.start()], keep + buf)
                    break
            if emit:
                yield strip_offsite_map_suggestion(emit)
    if buf:
        cleaned = strip_offsite_map_suggestion(buf)
        if cleaned:
            yield cleaned
_CHIPS_LEDGER_TTL_S = 60 * 60 * 24
_CHIPS_LEDGER_CAP = 100

def _chips_ledger_key(session_id: str, user_id) -> str:
    return f'chips:{user_id or 0}:{session_id}'

async def _get_chips_ledger(session_id: str, user_id) -> list[str]:
    try:
        raw = await cache_service._get(_chips_ledger_key(session_id, user_id))
        v = json.loads(raw) if raw else []
        return v if isinstance(v, list) else []
    except Exception:
        return []

async def _append_chips_ledger(session_id: str, user_id, texts) -> None:
    if not texts:
        return
    try:
        from services.followup_suggestions import normalize_chip
        cur = await _get_chips_ledger(session_id, user_id)
        merged = (cur + [normalize_chip(t) for t in texts if t])[-_CHIPS_LEDGER_CAP:]
        await cache_service._setex(_chips_ledger_key(session_id, user_id), _CHIPS_LEDGER_TTL_S, json.dumps(merged))
    except Exception as e:
        logger.debug('chips ledger append skipped: %s', e)

async def _followups_event(message, classification, dsl=None, index_ctx=None, *, metadata_event=None, market_filters=None, response_text=None, conversation_history=None, ledger=None, refine_chip_count=0, exclude_metrics=None):
    if not get_settings().followup_suggestions_enabled:
        return None
    try:
        intent = (classification or {}).get('intent') if isinstance(classification, dict) else None
        history = conversation_history or []
        prior_user_msgs = [h.get('content', '') for h in history if isinstance(h, dict) and h.get('role') == 'user']
        depth = len(prior_user_msgs) + 1
        budget = max(0, 3 - int(refine_chip_count or 0))
        if budget == 0:
            logger.info('followups suppressed: reason=rail_budget intent=%s', intent)
            return None
        from services import followup_suggestions as _fs
        fu = None
        if get_settings().llm_chips_enabled:
            fu = await _fs.suggest_followups_llm(message, response_text, classification, limit=budget, ledger=ledger, prior_user_messages=prior_user_msgs)
            if fu:
                logger.info('followups emitted (llm): intent=%s n=%d', intent, len(fu))
        if not fu:
            fu = _fs.suggest_followups(message, classification, dsl, index_ctx, limit=budget, metadata_event=metadata_event, market_filters=market_filters, response_text=response_text, exclude_metrics=exclude_metrics, ledger=ledger, prior_user_messages=prior_user_msgs)
        if fu:
            logger.info('followups emitted: intent=%s n=%d keys=%s', intent, len(fu), [_fs.normalize_chip(t)[:40] for t in fu])
            return {'type': 'followups', 'content': json.dumps(fu)}
        logger.info('followups suppressed: reason=assembly_empty intent=%s', intent)
    except Exception as e:
        logger.debug('Follow-up suggestions skipped: %s', e)
    return None
_CHIP_PREFIX_TO_INTENT = {'Comp a parcel: ': 'comp_search', 'Market snapshot for: ': 'answerable', 'Compare markets: ': 'answerable', 'find the best land realtor in ': 'realtor_search', 'County snapshot: ': 'answerable'}
_SKIPPABLE_CHIP_INTENTS = frozenset({'answerable'})

def _chip_skip_classification(raw_message: str, augmented_message: str, chip_intent: str | None) -> dict | None:
    if not chip_intent or chip_intent not in _SKIPPABLE_CHIP_INTENTS:
        return None
    if not any((raw_message.startswith(prefix) and mapped == chip_intent for prefix, mapped in _CHIP_PREFIX_TO_INTENT.items())):
        return None
    from services.claude import _extract_market_filters_fallback, _apply_parcel_inventory_floor
    from models.llm_schemas import ClassificationResult
    validated = ClassificationResult(intent='answerable').model_dump()
    validated['reason'] = 'ws3l2_chip_skip'
    validated['market_filters'] = _extract_market_filters_fallback(augmented_message, None) or None
    validated = _apply_parcel_inventory_floor(validated, augmented_message)
    return validated

def _comp_params_from_message(message: str) -> dict:
    out: dict = {}
    m = (message or '').lower()
    _rad = re.search('within\\s+(\\d+(?:\\.\\d+)?)\\s*(?:mi\\b|mile)', m)
    if _rad:
        try:
            r = float(_rad.group(1))
            if 0 < r <= 500:
                out['radius_mi'] = r
        except ValueError:
            pass
    if re.search('\\ball[\\s-]?time\\b', m):
        out['time_window_days'] = -1
    else:
        _mo = re.search('(\\d+)\\s*month', m)
        _yr = re.search('(\\d+)\\s*year', m)
        if _mo:
            out['time_window_days'] = int(_mo.group(1)) * 30
        elif _yr:
            out['time_window_days'] = int(_yr.group(1)) * 365
    if re.search('\\b(active|for[\\s-]?sale|on the market|currently listed|listings?|asking)\\b', m) and (not re.search('\\b(sold|closed)\\b', m)):
        out['comp_status_active'] = True
    _cnt = re.search('(\\d+)\\s*(?:comps?|comparables?)\\b', m)
    if _cnt:
        try:
            out['comp_count'] = int(_cnt.group(1))
        except ValueError:
            pass
    return out
_COUNTY_WORD_RE = re.compile("\\b([A-Za-z][A-Za-z.'\\-]*(?:\\s+[A-Za-z][A-Za-z.'\\-]*){0,2}?)\\s+county\\b", re.IGNORECASE)
_COUNTY_ABBR_RE = re.compile("\\b([A-Za-z][A-Za-z.'\\-]*(?:\\s+[A-Za-z][A-Za-z.'\\-]*){0,1}?)\\s+co\\b\\.?\\s*,", re.IGNORECASE)
_COUNTY_STOPWORDS = {'the', 'a', 'an', 'this', 'that', 'same', 'one', 'my', 'our', 'your', 'land', 'acre', 'acres', 'parcel', 'property', 'subject', 'whole', 'entire', 'which', 'what', 'any', 'some', 'each', 'no', 'and', 'or', 'in', 'of', 'for', 'near', 'at', 'by', 'on', 'from', 'to', 'around', 'outside', 'inside', 'within', 'here', 'there', 'it', 'its', "it's", 'actually', 'located', 'situated', 'sitting', 'really'}

def _county_from_message(message):
    if not message or not isinstance(message, str):
        return None
    for rx in (_COUNTY_WORD_RE, _COUNTY_ABBR_RE):
        m = rx.search(message)
        if not m:
            continue
        toks = re.sub('\\s+', ' ', m.group(1).strip()).split()
        while toks and toks[0].lower() in _COUNTY_STOPWORDS:
            toks.pop(0)
        while toks and toks[-1].lower() in _COUNTY_STOPWORDS:
            toks.pop()
        name = ' '.join(toks)
        if len(name) < 3:
            continue
        return name
    return None
_COUNTY_CORRECTION_RE = re.compile("\\b(actually|correction|i\\s+meant|meant\\s+to\\s+say|my\\s+mistake|wrong\\s+county|no[,\\s]+it'?s|no[,\\s]+its|should\\s+be)\\b", re.IGNORECASE)

def _county_correction_negates_carried(message, carried):
    if not message or not carried:
        return False
    parts = carried.strip().lower().split()
    head = re.sub('[^a-z]', '', parts[0]) if parts else ''
    if len(head) < 3:
        return False
    return re.search('\\bnot\\b(?:\\s+in)?(?:\\s+\\w+){0,2}?\\s+' + re.escape(head) + '\\b', message.lower()) is not None
_APN_IN_MESSAGE_RE = re.compile('\\b(?:apn|parcel|parcel\\s*id|parcel\\s*#)\\b\\s*[:#]?\\s*(\\d[\\dA-Za-z.\\-]{3,})', re.IGNORECASE)

def _state_named_in_message(message) -> bool:
    if not isinstance(message, str) or not message:
        return False
    from services.fips_lookup import _STATE_CODE_TO_NAME
    low = message.lower()
    for name in _STATE_CODE_TO_NAME.values():
        n = name.lower()
        if n.startswith('the '):
            n = n[4:]
        if re.search('\\b' + re.escape(n) + '\\b', low):
            return True
    return bool(re.search('(?:,\\s*)(' + '|'.join(_STATE_CODE_TO_NAME) + ')\\b|\\b(' + '|'.join(_STATE_CODE_TO_NAME) + ')\\s*[,.]|\\b(' + '|'.join(_STATE_CODE_TO_NAME) + ')\\s*$', message))

def _resolve_anchor_state(message, anchor_dict):
    carried = anchor_dict.get('state') if isinstance(anchor_dict, dict) else None
    if not carried:
        return carried
    if not _APN_IN_MESSAGE_RE.search(message or ''):
        return carried
    if _state_named_in_message(message):
        return carried
    logger.info('P1-B: dropping carried anchor state %r — this turn supplies a fresh APN and names no state, so the carried state belongs to a prior parcel', carried)
    return None

def _resolve_anchor_county(message, anchor_dict):
    carried = anchor_dict.get('county') if isinstance(anchor_dict, dict) else None
    msg_county = _county_from_message(message)
    if carried and _APN_IN_MESSAGE_RE.search(message or ''):
        if msg_county is None or msg_county.strip().lower() != carried.strip().lower():
            logger.info('P1-B: carried anchor county %r does not scope a fresh APN this turn; using %r', carried, msg_county)
        return msg_county
    if not msg_county:
        return carried
    if not carried:
        return msg_county
    if msg_county.strip().lower() == carried.strip().lower():
        return carried
    if _county_correction_negates_carried(message, carried) or _COUNTY_CORRECTION_RE.search(message or ''):
        return msg_county
    return carried
_CA_NUM = '(\\d+(?:\\.\\d+)?)'
_CA_BETWEEN = re.compile(f'between\\s+{_CA_NUM}\\s*(?:and|to|[-–])\\s*{_CA_NUM}\\s*acres?', re.I)
_CA_RANGE = re.compile(f'{_CA_NUM}\\s*(?:to|[-–])\\s*{_CA_NUM}\\s*acres?', re.I)
_CA_FLOOR_PREFIX = re.compile(f'(?<!no )(?:over|above|more than|greater than|at least|minimum(?:\\s+of)?|min)\\s+{_CA_NUM}\\s*acres?', re.I)
_CA_FLOOR_SUFFIX = re.compile(f'{_CA_NUM}\\s*acres?\\s*(?:\\+|or\\s+(?:more|greater|larger|bigger|up)|and\\s+(?:up|over|above|higher|larger|bigger)|minimum)', re.I)
_CA_FLOOR_PLUS = re.compile(f'{_CA_NUM}\\s*\\+\\s*acres?', re.I)
_CA_CEIL_PREFIX = re.compile(f'(?:under|below|less than|at most|no more than|up to|max(?:imum)?(?:\\s+of)?)\\s+{_CA_NUM}\\s*acres?', re.I)
_CA_CEIL_SUFFIX = re.compile(f'{_CA_NUM}\\s*acres?\\s*(?:or\\s+(?:less|fewer|smaller|under)|and\\s+(?:under|below|smaller)|maximum)', re.I)

def _comp_acre_constraint_from_message(message: str):
    if not message:
        return (None, message or '')

    def _clamp(raw):
        try:
            v = float(raw)
        except (TypeError, ValueError):
            return None
        return v if 0.05 <= v <= 100000 else None
    out: dict = {}
    spans: 'list[tuple[int, int]]' = []
    m = _CA_BETWEEN.search(message) or _CA_RANGE.search(message)
    if m:
        lo, hi = (_clamp(m.group(1)), _clamp(m.group(2)))
        if lo is not None and hi is not None and (lo <= hi):
            out['min'], out['max'] = (lo, hi)
            spans.append(m.span())
    if 'min' not in out:
        m = _CA_FLOOR_PREFIX.search(message) or _CA_FLOOR_SUFFIX.search(message) or _CA_FLOOR_PLUS.search(message)
        if m:
            v = _clamp(m.group(1))
            if v is not None:
                out['min'] = v
                spans.append(m.span())
    if 'max' not in out:
        m = _CA_CEIL_PREFIX.search(message) or _CA_CEIL_SUFFIX.search(message)
        if m:
            v = _clamp(m.group(1))
            if v is not None:
                out['max'] = v
                spans.append(m.span())
    if not out:
        return (None, message)
    chars = list(message)
    for s, e in spans:
        for i in range(s, e):
            chars[i] = ' '
    return (out, ''.join(chars))

def _state_full_name(code: str) -> str:
    try:
        from services.fips_lookup import _state_full
        return _state_full((code or '').strip().upper()) or code
    except Exception:
        return code

def ambiguous_apn_prompt(apn: str, candidates: list, *, action: str='comp the right parcel') -> str:
    states = {(c.get('state') or '').strip().upper() for c in candidates}
    states.discard('')
    shown_apn = apn or 'that APN'
    if len(candidates) < 2:
        return f"I couldn't pin down which parcel {shown_apn} refers to. Tell me the county and state and I'll {action}."
    if len(states) == 1:
        state_name = _state_full_name(next(iter(states)))
        counties = [(c.get('county') or '').strip() for c in candidates]
        counties = [c for c in counties if c]
        head = ', '.join(counties[:6])
        rest = len(counties) - 6
        if rest > 0:
            head += f', and {rest} more'
        return f"That APN ({shown_apn}) turns up in {len(candidates)} different {state_name} counties — {head}. An APN is only unique within a county, so tell me which {state_name} county and I'll {action}."

    def _fmt_loc(c):
        cty = (c.get('county') or '').strip()
        st = (c.get('state') or '').strip()
        if cty and st:
            return f'{cty} County, {st}'
        return st or cty or '(unknown location)'
    where = '; '.join((_fmt_loc(c) for c in candidates[:6]))
    if len(candidates) > 6:
        where += f'; and {len(candidates) - 6} more'
    return f"That APN ({shown_apn}) turns up in more than one place: {where}. An APN isn't unique across counties, so tell me the state or county and I'll {action}."

def _carried_stated_acres(conversation_history: list | None) -> float | None:
    if not conversation_history:
        return None
    for turn in reversed(conversation_history[-12:]):
        if not isinstance(turn, dict) or turn.get('role') != 'user':
            continue
        _, residual = _comp_acre_constraint_from_message(str(turn.get('content') or ''))
        m = re.search('(\\d+(?:\\.\\d+)?)\\s*[- ]?\\s*acres?\\b', residual or '', re.IGNORECASE)
        if not m:
            continue
        try:
            v = float(m.group(1))
        except ValueError:
            continue
        if 0.05 <= v <= 100000:
            return v
    return None

def _dedupe_comp_anchor_candidates(candidates: list | None) -> list[dict]:
    if not candidates:
        return []
    from services.geo_resolve import _dedupe_hits_by_normalized_address
    wrapped = [{'_source': c} for c in candidates if isinstance(c, dict)]
    deduped = _dedupe_hits_by_normalized_address(wrapped)
    return [w['_source'] for w in deduped]

def _resolve_anchor_from_single_candidate(candidate: dict):
    from services.geo_resolve import ResolvedAnchor, _extract_lat_lon_from_source
    if not isinstance(candidate, dict):
        return None
    coords = _extract_lat_lon_from_source(candidate)
    if coords is None:
        return None
    return ResolvedAnchor(lat=coords[0], lon=coords[1], anchor_type='address', source=candidate)

def _place_collision_ask(collision: dict) -> str:
    from services.fips_lookup import comp_place_collision_question
    return comp_place_collision_question(collision['place'], collision['state'], collision['city_county_label'])

def _town_only_anchor_from_candidates(candidates: list[dict] | None, place_fips: str | None):
    if not place_fips or not candidates:
        return None
    from services.fips_lookup import pad_fips
    from services.geo_resolve import ResolvedAnchor, _extract_lat_lon_from_source
    target = str(pad_fips(place_fips)).strip()
    if not target:
        return None
    for c in candidates:
        if not isinstance(c, dict):
            continue
        raw_fips = c.get('fips')
        if not raw_fips or str(pad_fips(raw_fips)).strip() != target:
            continue
        coords = _extract_lat_lon_from_source(c)
        if coords is None:
            continue
        source = dict(c)
        for k in ('lotsizeacres', 'calc_acres', 'mls_lotsizeacres'):
            source.pop(k, None)
        return ResolvedAnchor(lat=coords[0], lon=coords[1], anchor_type='address', source=source)
    return None

def _format_comp_anchor_ambiguous_ask(candidates: list[dict]) -> str:
    lines: list[str] = []
    for c in candidates[:5]:
        if not isinstance(c, dict):
            continue
        addr = c.get('address') or c.get('situsfullstreetaddress') or '(unnamed address)'
        bits: list[str] = []
        county = c.get('county_name') or c.get('county')
        if county:
            bits.append(f'{str(county).strip()} County')
        state = c.get('state') or c.get('situsstate')
        if state:
            bits.append(str(state).strip())
        zip_code = c.get('zip') or c.get('situszip') or c.get('zip_code')
        if zip_code:
            bits.append(f'ZIP {zip_code}')
        acres = c.get('mls_lotsizeacres') or c.get('lotsizeacres')
        try:
            acres_f = float(acres) if acres is not None else None
        except (TypeError, ValueError):
            acres_f = None
        if acres_f and acres_f > 0:
            bits.append(f'{acres_f:g} ac')
        detail = ', '.join(bits)
        lines.append(f'{addr} ({detail})' if detail else str(addr))
    n = len(candidates)
    noun = 'property' if n == 1 else 'distinct properties'
    return f'I found {n} {noun} matching that address. Which one did you mean?\n' + '\n'.join((f'- {ln}' for ln in lines))

async def _run_comp_search(message: str, classification: dict, conversation_history: list | None=None, usage_out: dict | None=None):
    from services.claude import ClaudeService, claude_service
    from services.geo_resolve import AddressNotFoundError, AmbiguousAnchorError, AmbiguousAPNError, APNNotFoundError, GeoResolveError, MalformedAnchorError, _house_number, _resolve_place_scope, detect_place_collision, resolve as resolve_anchor
    from services.geo_search import GeoDistanceQueryError, build_comp_export_payload, find_comps
    anchor_dict = classification.get('comp_anchor') or {}
    if not isinstance(anchor_dict, dict) or not anchor_dict:
        yield "I couldn't tell which property you want comps for. Share an APN, an address, or lat/lon coordinates and I'll pull the comparable sales nearby."
        return
    radius_mi = classification.get('comp_radius_mi')
    time_window_days = classification.get('comp_time_window_days')
    _comp_floor = _comp_params_from_message(message)
    if radius_mi is None and 'radius_mi' in _comp_floor:
        radius_mi = _comp_floor['radius_mi']
    if time_window_days is None and 'time_window_days' in _comp_floor:
        time_window_days = _comp_floor['time_window_days']
    window_explicit = time_window_days is not None
    if isinstance(time_window_days, (int, float)) and time_window_days < 0:
        time_window_days = None
    if window_explicit and isinstance(time_window_days, (int, float)):
        time_window_days = int(max(30, min(time_window_days, 3650)))
    comp_status = 'active' if str(classification.get('comp_status') or 'sold').lower() == 'active' else 'sold'
    if comp_status != 'active' and _comp_floor.get('comp_status_active'):
        comp_status = 'active'
    _comp_acre_constraint, _acre_residual = _comp_acre_constraint_from_message(message)
    _comp_acre_min = _comp_acre_constraint.get('min') if _comp_acre_constraint else None
    _comp_acre_max = _comp_acre_constraint.get('max') if _comp_acre_constraint else None
    _stated_acres = None
    _m_acres = re.search('(\\d+(?:\\.\\d+)?)\\s*[- ]?\\s*acres?\\b', _acre_residual or '', re.IGNORECASE)
    if _m_acres:
        try:
            _v = float(_m_acres.group(1))
            if 0.05 <= _v <= 100000:
                _stated_acres = _v
        except ValueError:
            _stated_acres = None
    comp_count = classification.get('comp_count')
    if comp_count is None and 'comp_count' in _comp_floor:
        comp_count = _comp_floor['comp_count']
    min_comps = 4
    max_comps = None
    if isinstance(comp_count, (int, float)) and comp_count > 0:
        n = max(2, min(int(comp_count), 50))
        min_comps = n
        max_comps = n
    _anchor_county = _resolve_anchor_county(message, anchor_dict)
    _anchor_state = _resolve_anchor_state(message, anchor_dict)
    if not anchor_dict.get('address') and (not anchor_dict.get('apn')) and (anchor_dict.get('lat') is None or anchor_dict.get('lon') is None):
        from services.geo_resolve import detect_place_collision
        _bare_collision = detect_place_collision(_anchor_county, _anchor_state, message=message)
        if _bare_collision is not None:
            yield _place_collision_ask(_bare_collision)
            return
    _place_only_note: str | None = None
    try:
        anchor = await resolve_anchor(lat=anchor_dict.get('lat'), lon=anchor_dict.get('lon'), apn=anchor_dict.get('apn'), address=anchor_dict.get('address'), zip_code=anchor_dict.get('zip'), state=_anchor_state, county=_anchor_county)
        try:
            from services.geo_resolve import enrich_anchor_density
            await enrich_anchor_density(anchor)
        except Exception as e:
            logger.info('D5 density enrichment skipped (non-fatal): %s', e)
    except AmbiguousAPNError as e:
        yield ambiguous_apn_prompt(anchor_dict.get('apn') or e.apn, e.candidates, action='comp the right parcel')
        return
    except AmbiguousAnchorError as e:
        _anchor_collision = detect_place_collision(_anchor_county, _anchor_state, message=message)
        if _anchor_collision is not None:
            yield _place_collision_ask(_anchor_collision)
            return
        _addr_text = anchor_dict.get('address')
        _place_fips = None
        if _addr_text and (not _house_number(_addr_text)):
            _place_fips, _ = _resolve_place_scope(_addr_text, _anchor_state)
        _town_anchor = _town_only_anchor_from_candidates(e.candidates, _place_fips) if _place_fips else None
        if _town_anchor is not None:
            anchor = _town_anchor
            _place_only_note = _addr_text
            logger.info('DECISION 1: %r resolved as a bare place (fips=%s) — running county comps instead of asking which street', _addr_text, _place_fips)
        else:
            _deduped_anchor_candidates = _dedupe_comp_anchor_candidates(e.candidates)
            if len(_deduped_anchor_candidates) == 1:
                _single_anchor = _resolve_anchor_from_single_candidate(_deduped_anchor_candidates[0])
            else:
                _single_anchor = None
            if _single_anchor is not None:
                anchor = _single_anchor
                logger.info('R2: %d raw comp-anchor candidates collapsed to 1 distinct address after dedup — proceeding without asking', len(e.candidates))
            else:
                yield _format_comp_anchor_ambiguous_ask(_deduped_anchor_candidates or e.candidates)
                return
    except APNNotFoundError as e:
        _apn = anchor_dict.get('apn')
        _cty = getattr(e, 'county', None)
        _found = getattr(e, 'found_in', None) or []

        def _pretty_county(c):
            base = re.sub('\\s+(county|co)\\.?\\s*$', '', str(c).strip(), flags=re.IGNORECASE)
            return f'{base.title()} County' if base else str(c)
        if _cty and _found:
            _where = ', '.join((_pretty_county(c) for c in _found))
            yield f"I couldn't find APN {_apn!r} in {_pretty_county(_cty)} — but that APN does resolve in {_where}. Want me to comp it there, or double-check the county?"
        elif _cty:
            yield f"I couldn't find APN {_apn!r} in {_pretty_county(_cty)}. Double-check the county, or share the property address."
        else:
            yield f"I couldn't find APN {_apn!r} in our records. Want to try the property address instead?"
        return
    except AddressNotFoundError:
        yield "I couldn't find a property at that address. Could you double-check the address or share the APN?"
        return
    except MalformedAnchorError as e:
        yield f"That anchor doesn't look right: {e}. Try sharing the APN or full address."
        return
    except GeoResolveError as e:
        logger.warning('Phase 14.4 anchor resolve failed: %s', e)
        yield 'I had trouble resolving the anchor property. Try a different format.'
        return
    except Exception as e:
        logger.warning('Phase 14.4 anchor resolve unexpected error: %s', e)
        yield 'I had trouble looking up that property right now. Please try again in a moment.'
        return
    try:
        comp_set = await find_comps(anchor, radius_mi=float(radius_mi) if radius_mi is not None else None, time_window_days=int(time_window_days) if time_window_days is not None else None if window_explicit else 365, window_explicit=window_explicit, min_comps=min_comps, max_comps=max_comps, status=comp_status, anchor_acres_stated=_stated_acres, anchor_acres_carried=_carried_stated_acres(conversation_history) if _stated_acres is None else None, comp_acre_min=_comp_acre_min, comp_acre_max=_comp_acre_max, max_results=100)
    except GeoDistanceQueryError as e:
        logger.error('Phase 14.4 find_comps geo_distance failed: %s', e)
        yield "I couldn't run the comp search — there was a problem with the location query. Try a different anchor or contact support."
        return
    if _place_only_note:
        from services.claude import _comp_scope_phrase
        yield f'{_place_only_note} is a town, not a specific address — showing comps {_comp_scope_phrase(comp_set)} instead of asking you to pick a street.\n\n'
    _portal_apn = await _resolve_portal_apn(getattr(comp_set, 'anchor', None), subject_acres=getattr(comp_set, 'anchor_acres', None))
    if _portal_apn and isinstance(getattr(comp_set, 'anchor', None), object):
        try:
            (comp_set.anchor.source or {})['_portal_apn'] = _portal_apn
        except Exception:
            pass
    _kept_ids = _comp_map_ids(comp_set)
    if _kept_ids and len(_kept_ids) <= ClaudeService._MARKET_COMPS_MAX_IDS:
        _map_ids, _map_mode = (_kept_ids, 'include')
    else:
        _map_ids, _map_mode = (_comp_map_excluded_ids(comp_set), 'exclude')
        if _kept_ids:
            logger.warning('comp map: %d kept ids exceeds the %d cap — falling back to exclude mode, so the map will show MORE comps than the answer', len(_kept_ids), ClaudeService._MARKET_COMPS_MAX_IDS)
    market_comps_url = ClaudeService._build_market_comps_url(filters=_build_market_comps_filters(comp_set), ids_list=_map_ids, selection_mode=_map_mode)
    try:
        _payload = build_comp_export_payload(comp_set)
        if _payload.get('rows'):
            _qid = uuid.uuid4().hex
            await dsl_cache_service.set(_qid, {'_comp_search': True}, _payload)
            try:
                _shown = len(comp_set.displayed_comps_for(include_outliers=False))
            except Exception:
                _shown = len(comp_set.displayed_comps)
            yield {'type': 'comp_metadata', 'content': {'query_id': _qid, 'expandable': True, 'shown': _shown, 'total': _shown, 'total_matched': comp_set.total_matched_label, 'table_kind': 'comp', 'map_url': market_comps_url, 'comp_ids': _comp_map_ids(comp_set), 'comp_subject': _comp_map_subject(comp_set, anchor), 'active_filters': _comp_active_filters(comp_set)}}
    except Exception as e:
        logger.warning('Phase 2.1: comp export stash failed: %s (non-fatal)', e)
    _comp_stream = claude_service.stream_comp_response(user_input=message, comp_set=comp_set, market_comps_url=market_comps_url, comp_status=comp_status, usage_out=usage_out)
    if market_comps_url:
        _comp_stream = _strip_show_on_map_prose(_comp_stream)
        _comp_stream = _strip_offsite_map_stream(_comp_stream)
    async for token in _comp_stream:
        yield token

async def _check_quota_gate(user_id: int, intent: str) -> str | None:
    try:
        from services.quota_service import check_quota
        result = await check_quota(user_id=user_id, intent=intent)
        if not result.allowed:
            return f"You've used your {result.limit} free {('property lookups' if intent == 'property_report' else 'comp searches')} today. Upgrade to the platform Pro for unlimited access: {result.upgrade_url}"
    except Exception as e:
        logger.warning('_check_quota_gate error (failing open): %s', e)
    return None

async def _run_property_report(message: str, classification: dict, usage_out: dict | None=None):
    from services.claude import claude_service
    from services.geo_resolve import AddressNotFoundError, AmbiguousAnchorError, AmbiguousAPNError, APNNotFoundError, GeoResolveError, MalformedAnchorError, _house_number, _resolve_place_scope, detect_place_collision
    from services.property_report import fetch_property_report
    anchor_dict = classification.get('comp_anchor') or {}
    if not isinstance(anchor_dict, dict) or not anchor_dict:
        yield "I couldn't identify which property you're asking about. Share the APN, full address, or coordinates and I'll pull the report."
        return
    try:
        report, _report_anchor = await fetch_property_report(apn=anchor_dict.get('apn'), address=anchor_dict.get('address'), lat=anchor_dict.get('lat'), lon=anchor_dict.get('lon'), zip_code=anchor_dict.get('zip'), state=_resolve_anchor_state(message, anchor_dict), county=_resolve_anchor_county(message, anchor_dict))
    except AmbiguousAPNError as e:
        yield ambiguous_apn_prompt(anchor_dict.get('apn') or e.apn, e.candidates, action='pull the right property')
        return
    except AmbiguousAnchorError as e:
        _pr_collision = detect_place_collision(_resolve_anchor_county(message, anchor_dict), _resolve_anchor_state(message, anchor_dict), message=message)
        if _pr_collision is not None:
            yield _place_collision_ask(_pr_collision)
            return
        _pr_addr_text = anchor_dict.get('address')
        _pr_state = _resolve_anchor_state(message, anchor_dict)
        _pr_place_fips = None
        if _pr_addr_text and (not _house_number(_pr_addr_text)):
            _pr_place_fips, _ = _resolve_place_scope(_pr_addr_text, _pr_state)
        if _pr_place_fips:
            from services.fips_lookup import fips_to_county_name_strict
            _pr_name = fips_to_county_name_strict(_pr_place_fips)
            if _pr_name and ',' in _pr_name:
                _pr_cty, _pr_st = _pr_name.rsplit(',', 1)
                _pr_cty_label = f'{_pr_cty.strip()} County, {_pr_st.strip()}'
            else:
                _pr_cty_label = _pr_name or f'{_pr_addr_text} County'
            yield f'{_pr_addr_text} is a town, not a single property — a property report needs one address or APN. Share a specific one, or ask for comps across {_pr_cty_label} instead.'
            return
        _deduped_pr_candidates = _dedupe_comp_anchor_candidates(e.candidates)
        _pr_single_anchor = _resolve_anchor_from_single_candidate(_deduped_pr_candidates[0]) if len(_deduped_pr_candidates) == 1 else None
        if _pr_single_anchor is not None:
            logger.info('R2: %d raw property-report anchor candidates collapsed to 1 distinct address after dedup — proceeding without asking', len(e.candidates))
            try:
                report, _report_anchor = await fetch_property_report(lat=_pr_single_anchor.lat, lon=_pr_single_anchor.lon)
            except Exception as _pr_retry_err:
                logger.warning('R2: single-candidate property-report re-fetch failed (non-fatal, falling back to the ask): %s', _pr_retry_err)
                yield _format_comp_anchor_ambiguous_ask(_deduped_pr_candidates)
                return
        else:
            yield _format_comp_anchor_ambiguous_ask(_deduped_pr_candidates or e.candidates)
            return
    except (APNNotFoundError, AddressNotFoundError):
        apn_val = anchor_dict.get('apn')
        if apn_val:
            yield f"I couldn't find APN {apn_val!r} in our records. Try the property address instead?"
        else:
            yield "I couldn't find a property at that address. Could you double-check or share the APN?"
        return
    except MalformedAnchorError as e:
        yield f"That property identifier doesn't look right: {e}. Try an APN or full address."
        return
    except GeoResolveError as e:
        logger.warning('property_report anchor resolve failed: %s', e)
        yield 'I had trouble resolving that property. Try a different format.'
        return
    except Exception as e:
        logger.warning('property_report anchor resolve unexpected error: %s', e)
        yield 'I had trouble looking up that property right now. Please try again in a moment.'
        return
    _value_block = None
    if report is not None and _report_anchor is not None and (getattr(_report_anchor, 'lat', None) is not None) and (getattr(_report_anchor, 'lon', None) is not None) and (getattr(report, 'source_index', None) != 'lat_lon_only'):
        try:
            from services.geo_search import find_comps as _find_comps_for_report
            from services.property_report import format_estimated_value_block
            _report_comp_set = await _find_comps_for_report(_report_anchor)
            _value_block = format_estimated_value_block(_report_comp_set)
        except Exception as e:
            logger.warning('property_report auto-value skipped (failure-soft): %s', e)
            _value_block = None
    async for token in claude_service.stream_property_report_response(user_input=message, report=report, value_block=_value_block, usage_out=usage_out):
        yield token

async def _run_realtor_search(message: str, classification: dict):
    from services.realtor_search import MAX_REALTORS, REALTOR_CEILING, find_top_realtors, render_realtor_table, requested_realtor_count
    anchor = classification.get('comp_anchor') or {}
    county = anchor.get('county') if isinstance(anchor, dict) else None
    state = anchor.get('state') if isinstance(anchor, dict) else None
    _requested_n = requested_realtor_count(message)
    _max_realtors = min(_requested_n, REALTOR_CEILING) if _requested_n else MAX_REALTORS
    if not county:
        yield 'Which county should I look in? Give me a county and state — e.g. "best land realtor in Macon County, GA".'
        return
    loc = f'{county}, {state}' if state else county
    try:
        fips, rows = await find_top_realtors(county, state)
    except Exception as e:
        logger.warning('realtor_search failed for %s: %s', loc, e)
        yield 'I had trouble looking up agents for that county. Try again in a moment.'
        return
    if fips is None:
        yield f'''I couldn't match "{loc}" to a county. Try a county and state, e.g. "Macon County, GA".'''
        return
    if not rows:
        yield f"I don't have land-agent data for {loc} yet. Double-check the county and state, or try a nearby county."
        return
    yield render_realtor_table(rows, county, state, max_realtors=_max_realtors)

def _build_active_filters(market_filters: dict | None, population_filter: dict | None, dsl: dict | None, drill_rows: bool=False) -> dict:
    from services.derived_metrics import extract_period_days_from_dsl
    state = county = fips = None
    window_days = None
    if isinstance(dsl, dict):
        try:
            state, county, fips = _extract_state_and_county_from_dsl(dsl)
        except Exception:
            pass
        try:
            window_days = extract_period_days_from_dsl(dsl)
        except Exception:
            pass
    af: dict = {'scope': {'state': state, 'county': county, 'fips': fips}, 'window_days': window_days}
    if drill_rows and get_settings().drill_down_enabled:
        af['drill_down'] = True
    mf = market_filters if isinstance(market_filters, dict) else {}
    for key in ('dom', 'mos', 'str_pct', 'ar_pct'):
        v = mf.get(key)
        if isinstance(v, dict) and v.get('operator') is not None and (v.get('value') is not None):
            af[key] = {'op': v['operator'], 'value': v['value']}
    for src, dst in (('ppa', 'ppa'), ('acreage', 'acres')):
        v = mf.get(src)
        if not isinstance(v, dict) or not v:
            continue
        mn, mx = (v.get('min'), v.get('max'))
        if mn is None and mx is None and (v.get('value') is not None):
            op = v.get('operator') or ''
            if op in ('<', '<='):
                mx = v['value']
            elif op in ('>', '>='):
                mn = v['value']
        if mn is not None or mx is not None:
            af[dst] = {'min': mn, 'max': mx}
    pf = population_filter if isinstance(population_filter, dict) else {}
    if pf.get('metric') == 'density' and pf.get('operator') is not None and (pf.get('value') is not None):
        af['density'] = {'op': pf['operator'], 'value': pf['value']}
    return af

def _comp_active_filters(comp_set) -> dict:
    af: dict = {}
    fips = getattr(comp_set, 'county_fips', None)
    if fips:
        from services import fips_lookup
        f = str(fips).zfill(5)
        scope: dict = {'fips': f}
        name = fips_lookup.fips_to_county_name_strict(f)
        if name:
            if ', ' in name:
                county, st = name.rsplit(', ', 1)
                scope['county'] = county
                scope['state'] = st
            else:
                scope['county'] = name
        af['scope'] = scope
    return af

def _metadata_rows_are_counties(results) -> bool:
    if not isinstance(results, dict):
        return False
    if results.get('_cross_index'):
        return True
    aggs = results.get('aggregations')
    if not isinstance(aggs, dict):
        return False
    largest_name, largest_count = (None, 0)
    for name, agg_data in aggs.items():
        if isinstance(agg_data, dict):
            b = agg_data.get('buckets')
            if isinstance(b, list) and len(b) > largest_count:
                largest_name, largest_count = (str(name), len(b))
    if not largest_name:
        return False
    n = largest_name.lower()
    return 'county' in n or 'fips' in n

def _build_query_metadata_event(query_id: str, results, uses_pop_index: bool=False, dsl: dict | None=None, market_filters: dict | None=None, population_filter: dict | None=None) -> dict | None:
    if not isinstance(results, dict):
        return None
    _af = _build_active_filters(market_filters, population_filter, dsl, drill_rows=_metadata_rows_are_counties(results))
    if results.get('_cross_index'):
        from services.cross_index_merge import count_cross_index_rows
        total = count_cross_index_rows(results)
        shown = min(_VISIBLE_ROW_CAP, total)
        return {'query_id': query_id, 'expandable': total > shown, 'shown': shown, 'total': total if total > 0 else None, 'table_kind': 'cross_index', 'active_filters': _af}
    hits_block = results.get('hits') if isinstance(results, dict) else None
    if isinstance(hits_block, dict):
        hits_list = hits_block.get('hits')
        if isinstance(hits_list, list) and len(hits_list) > 0:
            if uses_pop_index:
                return {'query_id': query_id, 'expandable': False, 'shown': 0, 'total': None, 'table_kind': 'none', 'active_filters': _af}
            total_block = hits_block.get('total')
            if isinstance(total_block, dict):
                total_value = total_block.get('value')
                relation = total_block.get('relation', 'eq')
            else:
                total_value = total_block if isinstance(total_block, int) else None
                relation = 'eq'
            total = int(total_value) if isinstance(total_value, (int, float)) else None
            shown = min(_VISIBLE_ROW_CAP, len(hits_list))
            if relation == 'gte' and total is not None:
                return {'query_id': query_id, 'expandable': True, 'shown': shown, 'total': None, 'table_kind': 'property', 'active_filters': _af}
            expandable = total is not None and total > shown
            return {'query_id': query_id, 'expandable': expandable, 'shown': shown, 'total': total, 'table_kind': 'property', 'active_filters': _af}
    if isinstance(results.get('aggregations'), dict):
        from services.result_shape import detect_table_kind
        kind = detect_table_kind(results, dsl)
        if kind not in ('aggregate', 'zip_aggregate'):
            kind = 'aggregate'
        _agg_meta = _eligibility_from_aggregate(query_id, results, kind=kind)
        _agg_meta['active_filters'] = _af
        return _agg_meta
    return {'query_id': query_id, 'expandable': False, 'shown': 0, 'total': None, 'table_kind': 'none', 'active_filters': _af}

def _eligibility_from_aggregate(query_id: str, container: dict, *, kind: str) -> dict:
    aggs = container.get('aggregations')
    if not isinstance(aggs, dict):
        return {'query_id': query_id, 'expandable': False, 'shown': 0, 'total': None, 'table_kind': kind}
    largest_count = 0
    for agg_data in aggs.values():
        if isinstance(agg_data, dict):
            buckets = agg_data.get('buckets')
            if isinstance(buckets, list) and len(buckets) > largest_count:
                largest_count = len(buckets)
    rendered_cap = _VISIBLE_ROW_CAP
    shown = min(rendered_cap, largest_count)
    expandable = largest_count > shown
    return {'query_id': query_id, 'expandable': expandable, 'shown': shown, 'total': largest_count if largest_count > 0 else None, 'table_kind': kind}
_RENDER_KIND_MARKET_TABLE = 'market_table'
_RENDER_KIND_COMP_MATRIX = 'comp_matrix'
_RENDER_KIND_SNAPSHOT = 'snapshot'
_RENDER_KIND_RANKING = 'ranking'
_RENDER_KIND_TREND = 'trend'
_RENDER_KIND_FORMATTER = 'formatter'

def _select_rendered_markdown(*, market_table: Optional[str], comp_matrix: Optional[str], comp_matrix_force_emit: bool, single_county_snapshot: Optional[str], county_ranking_block: Optional[str], build_table_block) -> tuple[str, Optional[str]]:
    if market_table is not None:
        return (_RENDER_KIND_MARKET_TABLE, market_table)
    if comp_matrix_force_emit:
        return (_RENDER_KIND_COMP_MATRIX, comp_matrix)
    if single_county_snapshot is not None:
        return (_RENDER_KIND_SNAPSHOT, single_county_snapshot)
    if county_ranking_block is not None:
        return (_RENDER_KIND_RANKING, county_ranking_block)
    markdown, is_trend = build_table_block()
    return (_RENDER_KIND_TREND if is_trend else _RENDER_KIND_FORMATTER, markdown)

def _stamp_metadata_from_render(metadata_event: Optional[dict], markdown: Optional[str], *, cache_ok: bool, universe: Optional[int]=None) -> Optional[dict]:
    if metadata_event is None:
        return None
    from services.matrix_builder import count_table_data_rows
    shown = count_table_data_rows(markdown or '')
    if shown <= 0:
        metadata_event['shown'] = 0
        metadata_event['total'] = None
        metadata_event['expandable'] = False
        metadata_event['table_kind'] = 'none'
        return metadata_event
    total = shown if universe is None else max(int(universe), shown)
    metadata_event['shown'] = shown
    metadata_event['total'] = total
    metadata_event['expandable'] = bool(cache_ok and total > shown)
    return metadata_event

def _detect_market_analysis_table_intent(message: str) -> bool:
    if not message:
        return False
    m = message.lower()
    triggers = ('create a table', 'show me everything', 'full breakdown', 'market analysis table', 'complete table', 'table showing everything', 'full report', 'breakdown table', 'all acreage', 'show me the table', 'give me the table')
    return any((t in m for t in triggers))

def _build_market_analysis_table_dsl(state: str, county_name: str, metric: str='ppa', fips: str | None=None) -> dict:
    if metric not in ('ppa', 'count', 'dom'):
        raise ValueError(f'Unsupported metric for table builder: {metric!r}')
    if metric == 'ppa':
        leaf = {'median_ppa': {'percentiles': {'field': 'mls_priceperacre', 'percents': [50]}}}
    elif metric == 'count':
        leaf = {'sold_count': {'filter': {'match_all': {}}}}
    else:
        leaf = {'median_dom': {'percentiles': {'field': 'mls_dom', 'percents': [50]}}}
    time_ranges = [{'key': label, 'from': from_expr} for label, from_expr in _TIME_WINDOWS]
    acreage_ranges = []
    for label, bounds in _ACREAGE_TIERS:
        r = {'key': label}
        if 'from' in bounds:
            r['from'] = bounds['from']
        if 'to' in bounds:
            r['to'] = bounds['to']
        acreage_ranges.append(r)
    if fips:
        from services.fips_lookup import pad_fips
        fips_for_filter = pad_fips(fips)
        geo_filter: list[dict] = [{'term': {'fips': fips_for_filter}}]
    else:
        geo_filter = [{'term': {'state': state.upper()}}, {'term': {'county_name': county_name}}]
    return {'size': 0, 'query': {'bool': {'filter': [*geo_filter, {'term': {'mls_hometype.keyword': 'Land'}}, {'terms': {'mls_status': ['sold', 'Sold', 'Closed']}}, {'range': {'mls_lastsolddate': {'gte': 'now-5y/d'}}}]}}, 'aggs': {'by_acreage': {'range': {'field': 'mls_lotsizeacres', 'ranges': acreage_ranges}, 'aggs': {'by_window': {'date_range': {'field': 'mls_lastsolddate', 'ranges': time_ranges}, 'aggs': leaf}}}}}

def _format_market_analysis_table(es_response: dict, county_name: str, state: str, metric: str='ppa') -> str:
    aggs = (es_response or {}).get('aggregations') or {}
    acreage_buckets = (aggs.get('by_acreage') or {}).get('buckets') or []
    cells: dict[tuple[str, str], float | int | None] = {}
    for ab in acreage_buckets:
        a_key = ab.get('key', '?')
        windows = (ab.get('by_window') or {}).get('buckets') or []
        for wb in windows:
            w_key = wb.get('key', '?')
            if metric == 'ppa':
                pct = (wb.get('median_ppa') or {}).get('values') or {}
                cells[a_key, w_key] = pct.get('50.0')
            elif metric == 'count':
                cells[a_key, w_key] = wb.get('doc_count', 0)
            elif metric == 'dom':
                pct = (wb.get('median_dom') or {}).get('values') or {}
                cells[a_key, w_key] = pct.get('50.0')
    metric_label = {'ppa': 'Median Price per Acre', 'count': 'Sold Count', 'dom': 'Median Days on Market'}[metric]
    header = f'**{county_name} County, {state.upper()} — {metric_label} by Acreage × Time**'
    col_headers = ['# of Acres'] + [w[0] for w in _TIME_WINDOWS]
    sep = ['---'] * len(col_headers)
    lines = [header, '', '| ' + ' | '.join(col_headers) + ' |', '| ' + ' | '.join(sep) + ' |']
    for a_label, _ in _ACREAGE_TIERS:
        row = [a_label]
        for w_label, _ in _TIME_WINDOWS:
            v = cells.get((a_label, w_label))
            if v is None or (isinstance(v, (int, float)) and v == 0 and (metric != 'count')):
                row.append('—')
            elif metric == 'ppa':
                row.append(f'${v:,.0f}')
            elif metric == 'count':
                row.append(f'{int(v):,}')
            elif metric == 'dom':
                row.append(f'{v:.0f} days')
        lines.append('| ' + ' | '.join(row) + ' |')
    return '\n'.join(lines)

def _extract_state_and_county_from_dsl(dsl: dict) -> tuple[str | None, str | None, str | None]:
    state = None
    county = None
    fips_value: str | None = None

    def _walk(node):
        nonlocal state, county, fips_value
        if isinstance(node, dict):
            term = node.get('term')
            if isinstance(term, dict):
                if 'state' in term:
                    v = term['state']
                    if isinstance(v, dict):
                        v = v.get('value')
                    if isinstance(v, str):
                        state = v
                if 'county_name' in term:
                    v = term['county_name']
                    if isinstance(v, dict):
                        v = v.get('value')
                    if isinstance(v, str):
                        county = v
                if 'fips' in term and fips_value is None:
                    v = term['fips']
                    if isinstance(v, dict):
                        v = v.get('value')
                    if isinstance(v, (str, int, float)):
                        try:
                            fips_value = str(int(float(v)))
                        except (ValueError, TypeError):
                            fips_value = str(v)
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)
    _walk(dsl)
    if (not state or not county) and fips_value is not None:
        from services.fips_lookup import fips_to_county_name_strict
        resolved = fips_to_county_name_strict(fips_value)
        if resolved:
            parts = [p.strip() for p in resolved.rsplit(', ', 1)]
            if len(parts) == 2 and parts[0] and parts[1]:
                county = county or parts[0]
                state = state or parts[1]
    return (state, county, fips_value)

def _single_county_snapshot_metric_lines(derived: dict) -> list[str]:
    from services.cell_formatters import markdown_currency, markdown_number, markdown_pct
    lines: list[str] = []
    if derived.get('ppa') is not None:
        lines.append(f"- Median $/acre: {markdown_currency(derived['ppa'])}")
    if derived.get('price') is not None:
        lines.append(f"- Median price: {markdown_currency(derived['price'])}")
    if derived.get('dom') is not None:
        lines.append(f"- Median days on market: {markdown_number(derived['dom'], decimals=0)}")
    if derived.get('mos') is not None:
        lines.append(f"- Months of supply (MoS): {markdown_number(derived['mos'], decimals=1)}")
    if derived.get('str') is not None:
        lines.append(f"- Sell-through rate: {markdown_pct(derived['str'])}")
    if derived.get('ar') is not None:
        lines.append(f"- Absorption rate: {markdown_pct(derived['ar'])}")
    inputs = derived.get('inputs') or {}
    active, sold = (inputs.get('active_count'), inputs.get('sold_count'))
    if active is not None or sold is not None:
        parts = []
        if active is not None:
            parts.append(f'Active listings: {markdown_number(active, decimals=0)}')
        if sold is not None:
            parts.append(f'Sold: {markdown_number(sold, decimals=0)}')
        lines.append('- ' + ' · '.join(parts))
    return lines

def _maybe_build_single_county_snapshot(*, classification: dict | None, dsl: dict | None, results: dict | None, derived: dict | None, price_trend: bool) -> str | None:
    if not isinstance(derived, dict) or not derived:
        return None
    if 'by_county' in derived:
        return None
    if price_trend or (isinstance(classification, dict) and classification.get('parcel_inventory')):
        return None
    if not any((derived.get(k) is not None for k in ('ppa', 'dom', 'price', 'mos', 'str', 'ar'))):
        return None
    if not isinstance(dsl, dict):
        return None
    try:
        if _is_zip_render(dsl, results):
            return None
    except Exception:
        return None
    aggs = (results or {}).get('aggregations') if isinstance(results, dict) else None
    if isinstance(aggs, dict):
        for _sub in ('by_city', 'by_zip'):
            _node = aggs.get(_sub)
            if isinstance(_node, dict) and len(_node.get('buckets') or []) >= 2:
                return None
    state, county, _fips = _extract_state_and_county_from_dsl(dsl)
    if not county:
        return None
    lines = _single_county_snapshot_metric_lines(derived)
    if not lines:
        return None
    period_days = extract_period_days_from_dsl(dsl)
    label = f'{county} County, {state}' if state else f'{county} County'
    period_str = ''
    if isinstance(period_days, int) and period_days > 0:
        period_str = f' (last {max(1, round(period_days / 30))} months)'
    return f'**Market snapshot — {label}**{period_str}\n\n' + '\n'.join(lines) + '\n'

def _table_header_cells(table_markdown: str | None) -> list[str]:
    if not table_markdown:
        return []
    header_line = next((ln for ln in table_markdown.splitlines() if ln.strip().startswith('|')), '')
    if not header_line:
        return []
    return [c.strip() for c in header_line.strip().strip('|').split('|')]
_BASE_HEADER_FOR_METRIC = {'dom': 'DOM', 'ppa': 'Median PPA', 'price': 'Median Price', 'density': 'Density', 'growth_pct_10yr': '10yr Growth'}

def _header_for_metric(metric: str | None) -> str | None:
    if not metric:
        return None
    from services.narrow_table_header import _METRIC_TO_HEADER
    return _METRIC_TO_HEADER.get(metric) or _BASE_HEADER_FOR_METRIC.get(metric)

def _metric_column_is_rendered(table_markdown: str | None, metric: str | None) -> bool:
    if not table_markdown or not metric:
        return False
    cells = _table_header_cells(table_markdown)
    if not cells:
        return False
    want = _header_for_metric(metric)
    if not want:
        return True
    want_l = want.strip().lower()
    stem = want_l.split('(')[0].strip()
    return any((c.strip().lower() == want_l or (stem and c.strip().lower().split('(')[0].strip() == stem) for c in cells))

def _market_ranking_intro(dsl: dict | None, primary_metric: str | None, period_days, table_markdown: str | None=None) -> str:
    from services.leaders_summary import _METRIC_LABEL
    from services.narrow_table_header import normalize_metric_token
    from services.region_scope import state_display_name
    state, _county, _fips = _extract_state_and_county_from_dsl(dsl if isinstance(dsl, dict) else None)
    state_name = state_display_name(state) if state else None
    scope = f'{state_name} counties' if state_name else 'Counties'
    metric = normalize_metric_token(primary_metric) if primary_metric else None
    metric_label = _METRIC_LABEL.get(metric) if metric else None
    by = f' ranked by {metric_label}' if metric_label else ''
    if by and table_markdown is not None and (not _metric_column_is_rendered(table_markdown, metric)):
        logger.warning("W5: suppressing 'ranked by %s' — no %s column in the rendered table", metric_label, metric)
        by = ''
    window = ''
    if isinstance(period_days, int) and period_days > 0:
        window = f' (last {max(1, round(period_days / 30))} months)'
    return f'{scope}{by}{window}:'

def _maybe_build_county_ranking_answer(*, classification: dict | None, dsl: dict | None, results: dict | None, derived: dict | None, price_trend: bool, primary_metric: str | None, render_truth, injected_metrics, requested_metrics, display_cap, state_hint) -> str | None:
    if not isinstance(dsl, dict) or not isinstance(results, dict):
        return None
    if price_trend or (isinstance(classification, dict) and classification.get('parcel_inventory')):
        return None
    from services.narrow_table_header import normalize_metric_token, sort_direction_for
    metric = normalize_metric_token(primary_metric) if primary_metric else None
    if not metric or sort_direction_for(metric) is None:
        return None
    try:
        if _is_zip_render(dsl, results):
            return None
    except Exception:
        return None
    aggs = results.get('aggregations') if isinstance(results, dict) else None
    if not isinstance(aggs, dict):
        return None
    by_county = aggs.get('by_county')
    if not isinstance(by_county, dict) or len(by_county.get('buckets') or []) < 2:
        return None
    for _sub in ('by_city', 'by_zip'):
        _node = aggs.get(_sub)
        if isinstance(_node, dict) and len(_node.get('buckets') or []) >= 2:
            return None
    if aggs.get('_cross_index') or results.get('_cross_index'):
        return None
    table_block = _build_streaming_table_block(results, truth_set=render_truth, state_hint=state_hint, dsl=dsl, primary_metric=primary_metric, injected_metrics=injected_metrics, derived_metrics=derived, requested_metrics=requested_metrics, display_cap=display_cap, classification=classification)
    if not table_block or '\n| ' not in table_block:
        return None
    if isinstance(results, dict):
        results['_deterministic_ranking_table_md'] = table_block
    from services.leaders_summary import leaders_prose
    period_days = extract_period_days_from_dsl(dsl)
    intro = _market_ranking_intro(dsl, primary_metric, period_days, table_markdown=table_block)
    from services.elasticsearch import extract_terms_order_direction
    leaders = leaders_prose(results, classification, table_markdown=table_block, direction=extract_terms_order_direction(dsl, primary_metric))
    parts = [intro, '', table_block.rstrip()]
    if leaders:
        parts.extend(['', leaders])
    block = '\n'.join(parts) + '\n'
    try:
        from services.filter_footer_enforcer import ensure_filters_footer
        block = ensure_filters_footer(block, dsl)
    except Exception:
        pass
    return block

def _formatter_ranking_lead_line(*, classification: dict | None, dsl: dict | None, results: dict | None, price_trend: bool, primary_metric: str | None, table_markdown: str | None) -> str | None:
    try:
        if not isinstance(dsl, dict) or not isinstance(results, dict):
            return None
        if price_trend or (isinstance(classification, dict) and classification.get('parcel_inventory')):
            return None
        if _is_zip_render(dsl, results):
            return None
        aggs = results.get('aggregations')
        if not isinstance(aggs, dict):
            return None
        by_county = aggs.get('by_county')
        if not isinstance(by_county, dict) or len(by_county.get('buckets') or []) < 2:
            return None
        for _sub in ('by_city', 'by_zip'):
            _node = aggs.get(_sub)
            if isinstance(_node, dict) and len(_node.get('buckets') or []) >= 2:
                return None
        if aggs.get('_cross_index') or results.get('_cross_index'):
            return None
        if not table_markdown:
            return None
        period_days = extract_period_days_from_dsl(dsl)
        return _market_ranking_intro(dsl, primary_metric, period_days, table_markdown=table_markdown)
    except Exception as e:
        logger.warning('Defect 4: _formatter_ranking_lead_line failed (non-fatal): %s', e)
        return None
_NUMERIC_CELL_RE = re.compile('^\\(?-?\\$?([\\d,]+(?:\\.\\d+)?)\\)?%?$')

def _parse_numeric_cell(cell: str) -> float | None:
    s = (cell or '').strip()
    if not s or s in ('-', '—', 'N/A', 'n/a'):
        return None
    m = _NUMERIC_CELL_RE.match(s)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(',', ''))
    except ValueError:
        return None
    return -val if s.startswith('(') else val

def _table_column_values(table_markdown: str, header_text: str) -> list[float] | None:
    lines = [ln for ln in (table_markdown or '').splitlines() if ln.strip().startswith('|')]
    if len(lines) < 3:
        return None
    headers = [c.strip() for c in lines[0].strip().strip('|').split('|')]
    if header_text not in headers:
        return None
    idx = headers.index(header_text)
    values: list[float] = []
    for ln in lines[2:]:
        cells = [c.strip() for c in ln.strip().strip('|').split('|')]
        if idx >= len(cells):
            return None
        v = _parse_numeric_cell(cells[idx])
        if v is None:
            return None
        values.append(v)
    return values if len(values) >= 2 else None

def _monotonic_direction(values: list[float]) -> str | None:
    if len(values) < 2:
        return None
    non_decreasing = all((b >= a for a, b in zip(values, values[1:])))
    non_increasing = all((b <= a for a, b in zip(values, values[1:])))
    varies = any((b != a for a, b in zip(values, values[1:])))
    if not varies:
        return None
    if non_decreasing:
        return 'asc'
    if non_increasing:
        return 'desc'
    return None

def _table_actual_sort_header(table_markdown: str | None) -> str | None:
    headers = _table_header_cells(table_markdown)
    for h in headers[1:]:
        values = _table_column_values(table_markdown, h)
        if values and _monotonic_direction(values):
            return h
    return None

def _all_table_numeric_values(table_markdown: str) -> set[float]:
    lines = [ln for ln in (table_markdown or '').splitlines() if ln.strip().startswith('|')]
    if len(lines) < 3:
        return set()
    out: set[float] = set()
    for ln in lines[2:]:
        for cell in ln.strip().strip('|').split('|'):
            v = _parse_numeric_cell(cell.strip())
            if v is not None:
                out.add(round(v, 2))
    return out

def _value_in_table(value: float, table_values: set[float], rel_tol: float=0.005) -> bool:
    if not table_values:
        return False
    for v in table_values:
        denom = max(abs(v), abs(value), 1.0)
        if abs(v - value) / denom <= rel_tol:
            return True
    return False
_RANKED_BY_KEYWORD_TOKENS: tuple[tuple['re.Pattern[str]', str], ...] = ((re.compile('\\bdom\\b|\\bdays?\\s+on\\s+market\\b', re.IGNORECASE), 'dom'), (re.compile('\\bstr\\b|\\bsell[\\s-]?through(?:\\s+rate)?\\b', re.IGNORECASE), 'str_pct'), (re.compile('\\bar\\b|\\babsorption(?:\\s+rate)?\\b', re.IGNORECASE), 'ar_pct'), (re.compile('\\bmos\\b|\\bmonths?\\s+of\\s+supply\\b', re.IGNORECASE), 'mos'), (re.compile('\\bppa\\b|\\bprice\\s*(?:per|/)\\s*acre\\b', re.IGNORECASE), 'ppa'), (re.compile('\\bpric(?:e|es|ing)\\b', re.IGNORECASE), 'price'), (re.compile('\\bdensit\\w*\\b', re.IGNORECASE), 'density'), (re.compile('\\bgrowth\\b', re.IGNORECASE), 'growth_pct_10yr'), (re.compile('\\blistings?\\b', re.IGNORECASE), 'listings'), (re.compile('\\bsold\\b', re.IGNORECASE), 'sold'), (re.compile('\\bactive\\b', re.IGNORECASE), 'active'), (re.compile('\\bbuildability\\b', re.IGNORECASE), 'buildability'), (re.compile('\\bacre(?:s|age)?\\b', re.IGNORECASE), 'acres'))
_METRIC_TOKEN_HEADER_STEMS: dict[str, tuple[str, ...]] = {'dom': ('dom',), 'str_pct': ('str',), 'ar_pct': ('ar',), 'mos': ('mos',), 'ppa': ('ppa', 'median ppa'), 'price': ('price', 'median price'), 'density': ('density',), 'growth_pct_10yr': ('10yr growth', 'growth'), 'listings': ('listings',), 'sold': ('sold',), 'active': ('active',), 'buildability': ('buildability', 'avg buildability', 'median buildability'), 'acres': ('acres', 'median acres', 'avg acreage', 'total buildable acres')}
_AUX_METRIC_LEADER_DIRECTION: dict[str, str] = {'buildability': 'desc', 'acres': 'desc'}

def _claim_metric_tokens(claim_text: str) -> list[str]:
    out: list[str] = []
    for rx, token in _RANKED_BY_KEYWORD_TOKENS:
        if rx.search(claim_text or '') and token not in out:
            out.append(token)
    return out

def _claim_header_stem_candidates(token: str) -> set[str]:
    out: set[str] = set(_METRIC_TOKEN_HEADER_STEMS.get(token, ()))
    header = _header_for_metric(token)
    if header:
        out.add(header.split('(')[0].strip().lower())
    return out

def _ranked_by_claim_is_true(claim_text: str, table_markdown: str) -> bool:
    headers = _table_header_cells(table_markdown)
    if len(headers) < 2:
        return False
    for token in _claim_metric_tokens(claim_text):
        stems = _claim_header_stem_candidates(token)
        if not stems:
            continue
        for h in headers[1:]:
            h_stem = h.split('(')[0].strip().lower()
            if h_stem in stems or h.strip().lower() in stems:
                values = _table_column_values(table_markdown, h)
                if values and _monotonic_direction(values):
                    return True
    return False
_RANKED_BY_RE = re.compile('(?P<lead>\\b(?:ranked|sorted)\\s+by\\s+)(?P<claim>(?:combined\\s+)?[A-Za-z0-9()%$/.\\-]{1,24}(?:(?:,\\s*(?:and\\s+)?|\\s+and\\s+)[A-Za-z0-9()%$/.\\-]{1,24}){0,2})', re.IGNORECASE)

def _ranked_by_sentence_fixer(table_markdown: str):

    def _fix(sent: str) -> tuple[str | None, str | None]:
        m = _RANKED_BY_RE.search(sent)
        if not m:
            return (sent, None)
        claim = m.group('claim').strip()
        if not _claim_metric_tokens(claim):
            return (sent, None)
        if _ranked_by_claim_is_true(claim, table_markdown):
            return (sent, None)
        actual = _table_actual_sort_header(table_markdown)
        if not actual:
            note = f'R3/R4 ranked-by muzzle: dropped unsupported claim {claim!r} (no monotonic column in the rendered table)'
            new_sent = (sent[:m.start()] + sent[m.end():]).strip()
            if not new_sent or not re.search('[a-zA-Z]', new_sent):
                return (None, note)
            return (new_sent, note)
        note = f'R3/R4 ranked-by muzzle: rewrote {claim!r} -> {actual!r}'
        new_sent = sent[:m.start()] + m.group('lead') + actual + sent[m.end():]
        return (new_sent, note)
    return _fix

def _parse_money_token(tok: str) -> float | None:
    s = (tok or '').strip().replace('$', '').replace(',', '')
    if not s:
        return None
    mult = 1.0
    if s[-1] in 'KkMm':
        mult = 1000.0 if s[-1] in 'Kk' else 1000000.0
        s = s[:-1]
    try:
        return float(s) * mult
    except ValueError:
        return None

def _format_money_like(original_token: str, value: float) -> str:
    prefix = '$' if '$' in (original_token or '') else ''
    if value == int(value):
        return f'{prefix}{int(value):,}'
    return f'{prefix}{value:,.2f}'
_RANGE_CLAIM_RE = re.compile('(?P<subject>\\b[A-Za-z][A-Za-z /]{0,24})\\s+rang(?:e|es|ed|ing)\\s+(?:from|between)\\s+(?P<lo>\\$?-?[\\d][\\d,]*(?:\\.\\d+)?[KkMm]?)\\s*(?:to|and|-|–|—)\\s*(?P<hi>\\$?-?[\\d][\\d,]*(?:\\.\\d+)?[KkMm]?)', re.IGNORECASE)
_RANGE_SUBJECT_HEADER_KEYWORDS: tuple[tuple['re.Pattern[str]', tuple[str, ...]], ...] = ((re.compile('per\\s*acre|\\bppa\\b', re.IGNORECASE), ('ppa', 'median ppa')), (re.compile('pric', re.IGNORECASE), ('price', 'median price')), (re.compile('acre', re.IGNORECASE), ('acreage', 'acres', 'median acreage', 'median acres', 'total buildable acres')), (re.compile('\\bdom\\b|\\bdays?\\b', re.IGNORECASE), ('dom',)), (re.compile('\\bstr\\b', re.IGNORECASE), ('str',)), (re.compile('\\bar\\b|absorption', re.IGNORECASE), ('ar',)), (re.compile('\\bmos\\b|supply', re.IGNORECASE), ('mos',)), (re.compile('densit', re.IGNORECASE), ('density',)), (re.compile('buildab', re.IGNORECASE), ('buildability', 'avg buildability', 'median buildability')))

def _range_claim_candidate_header(subject_text: str, table_markdown: str) -> str | None:
    headers = _table_header_cells(table_markdown)
    if len(headers) < 2:
        return None
    stems_wanted: set[str] = set()
    for rx, stems in _RANGE_SUBJECT_HEADER_KEYWORDS:
        if rx.search(subject_text or ''):
            stems_wanted.update(stems)
    if not stems_wanted:
        return None
    for h in headers[1:]:
        if h.split('(')[0].strip().lower() in stems_wanted:
            return h
    return None

def _range_claim_sentence_fixer(table_markdown: str):
    table_values = _all_table_numeric_values(table_markdown)

    def _fix(sent: str) -> tuple[str | None, str | None]:
        m = _RANGE_CLAIM_RE.search(sent)
        if not m:
            return (sent, None)
        lo = _parse_money_token(m.group('lo'))
        hi = _parse_money_token(m.group('hi'))
        if lo is None or hi is None:
            return (sent, None)
        if _value_in_table(lo, table_values) and _value_in_table(hi, table_values):
            return (sent, None)
        header = _range_claim_candidate_header(m.group('subject'), table_markdown)
        if header:
            values = _table_column_values(table_markdown, header)
            if values:
                n = len(values)
                lo_v, hi_v = (min(values), max(values))
                replacement = f"among the {n} shown, {_format_money_like(m.group('lo'), lo_v)}-{_format_money_like(m.group('hi'), hi_v)}"
                note = f'R3 range rescope: rewrote {m.group(0)!r} -> {replacement!r}'
                new_sent = sent[:m.start()] + replacement + sent[m.end():]
                return (new_sent, note)
        note = f'R3 range rescope: dropped unsupported range claim {m.group(0)!r}'
        new_sent = (sent[:m.start()] + sent[m.end():]).strip()
        if not new_sent or not re.search('[a-zA-Z]', new_sent):
            return (None, note)
        return (new_sent, note)
    return _fix
_BARE_ACRES_RE = re.compile('(?P<val>\\$?-?[\\d][\\d,]*(?:\\.\\d+)?)\\+?[\\s-]?(?:acre|acres|acreage)\\b', re.IGNORECASE)
_BARE_BUILDABILITY_RE = re.compile('(?P<val>-?[\\d][\\d,]*(?:\\.\\d+)?)\\s*%\\s*(?:average\\s+|median\\s+)?buildab(?:le|ility)\\b|buildab(?:le|ility)[^.%\\n]{0,40}?(?P<val2>-?[\\d][\\d,]*(?:\\.\\d+)?)\\s*%', re.IGNORECASE)

def _bare_quantity_sentence_fixer(table_markdown: str):
    table_values = _all_table_numeric_values(table_markdown)
    headers = _table_header_cells(table_markdown)

    def _dimension_has_column(dimension: str) -> bool:
        stems = _claim_header_stem_candidates(dimension)
        return any((h.split('(')[0].strip().lower() in stems or h.strip().lower() in stems for h in headers[1:]))

    def _fix(sent: str) -> tuple[str | None, str | None]:
        spans: list[tuple[int, int, str, str]] = []
        for rx, dimension in ((_BARE_ACRES_RE, 'acres'), (_BARE_BUILDABILITY_RE, 'buildability')):
            if _dimension_has_column(dimension):
                continue
            for m in rx.finditer(sent):
                raw_val = m.group('val') or m.groupdict().get('val2')
                val = _parse_money_token(raw_val) if raw_val else None
                if val is None or _value_in_table(val, table_values):
                    continue
                spans.append((m.start(), m.end(), m.group(0), dimension))
        if not spans:
            return (sent, None)
        if len(spans) > 1:
            note = f'R-AUX bare-quantity muzzle: dropped whole sentence — {len(spans)} ungrounded figures {[s[2] for s in spans]!r}'
            return (None, note)
        start, end, matched, dimension = spans[0]
        note = f'R-AUX bare-quantity muzzle: dropped ungrounded {dimension} claim {matched!r} (no matching column, value not in table)'
        new_sent = (sent[:start] + sent[end:]).strip()
        if not new_sent or not re.search('[a-zA-Z]', new_sent):
            return (None, note)
        return (new_sent, note)
    return _fix
_LEADER_WORD_RE = re.compile('\\b(?:leads?|led|tops?|is\\s+the\\s+leader|ranks?\\s+first)\\b', re.IGNORECASE)
_LAGGARD_WORD_RE = re.compile('\\b(?:trails?|lags?|ranks?\\s+last)\\b', re.IGNORECASE)

def _leader_bare_name(entity: str) -> str:
    name = (entity or '').strip()
    if ',' in name:
        head, _, tail = name.rpartition(',')
        tail = tail.strip()
        if 2 <= len(tail) <= 3 and tail.isalpha():
            return head.strip()
    return name

def _leader_entity_in_sentence(entity: str, sent: str) -> bool:
    bare = _leader_bare_name(entity)
    for candidate in {entity, bare} if bare != entity else {entity}:
        if candidate and re.search('\\b' + re.escape(candidate) + '\\b', sent):
            return True
    return False

def _table_column_entity_values(table_markdown: str, header_text: str) -> list[tuple[str, float]] | None:
    lines = [ln for ln in (table_markdown or '').splitlines() if ln.strip().startswith('|')]
    if len(lines) < 3:
        return None
    headers = [c.strip() for c in lines[0].strip().strip('|').split('|')]
    if header_text not in headers:
        return None
    idx = headers.index(header_text)
    if idx == 0:
        return None
    out: list[tuple[str, float]] = []
    for ln in lines[2:]:
        cells = [c.strip() for c in ln.strip().strip('|').split('|')]
        if not cells or idx >= len(cells):
            continue
        v = _parse_numeric_cell(cells[idx])
        if v is None:
            continue
        out.append((cells[0], v))
    return out if out else None

def _leader_claim_sentence_fixer(table_markdown: str):
    from services.narrow_table_header import sort_direction_for
    entities = extract_table_entity_names(table_markdown)
    headers = _table_header_cells(table_markdown)

    def _metric_named_column(sent: str) -> str | None:
        for token in _claim_metric_tokens(sent):
            stems = _claim_header_stem_candidates(token)
            if not stems:
                continue
            for h in headers[1:]:
                if h.split('(')[0].strip().lower() in stems or h.strip().lower() in stems:
                    return h
        return None

    def _fix(sent: str) -> tuple[str | None, str | None]:
        if not entities:
            return (sent, None)
        is_leader = bool(_LEADER_WORD_RE.search(sent))
        is_laggard = bool(_LAGGARD_WORD_RE.search(sent))
        if not (is_leader or is_laggard):
            return (sent, None)
        seen_bare: set[str] = set()
        named: list[str] = []
        for e in entities:
            if not e or not _leader_entity_in_sentence(e, sent):
                continue
            b = _leader_bare_name(e).casefold()
            if b not in seen_bare:
                seen_bare.add(b)
                named.append(e)
        if len(named) != 1:
            return (sent, None)
        entity = named[0]
        header = _metric_named_column(sent)
        if header is not None:
            pairs = _table_column_entity_values(table_markdown, header)
            if not pairs or len(pairs) < 2:
                return (sent, None)
            header_stem = header.split('(')[0].strip().lower()
            header_lc = header.strip().lower()
            token = next((t for t in _claim_metric_tokens(sent) if header_stem in _claim_header_stem_candidates(t) or header_lc in _claim_header_stem_candidates(t)), None)
            direction = _AUX_METRIC_LEADER_DIRECTION.get(token) or sort_direction_for(token) or 'desc'
        else:
            header = _table_actual_sort_header(table_markdown)
            if header is None:
                return (sent, None)
            pairs = _table_column_entity_values(table_markdown, header)
            if not pairs or len(pairs) < 2:
                return (sent, None)
            values_only = [v for _, v in pairs]
            direction = _monotonic_direction(values_only)
            if direction is None:
                return (sent, None)
        best_val = min((v for _, v in pairs)) if direction == 'asc' else max((v for _, v in pairs))
        worst_val = max((v for _, v in pairs)) if direction == 'asc' else min((v for _, v in pairs))
        entity_bare = _leader_bare_name(entity).casefold()
        matches_best = any((entity_bare == _leader_bare_name(e).casefold() for e, v in pairs if v == best_val))
        matches_worst = any((entity_bare == _leader_bare_name(e).casefold() for e, v in pairs if v == worst_val))
        if is_leader and matches_best:
            return (sent, None)
        if is_laggard and matches_worst:
            return (sent, None)
        verdict = 'leads' if is_leader else 'trails'
        note = f'R-AUX leader muzzle: {entity!r} does not {verdict} on {header!r} among the shown rows — dropped claim {sent[:80]!r}'
        return (None, note)
    return _fix

def _map_prose_sentences(text: str, fn) -> tuple[str, list[str]]:
    from services.dangling_connective import is_orphaned_opener, strip_leading_connective
    notes: list[str] = []
    out_lines: list[str] = []
    for line in text.split('\n'):
        stripped = line.lstrip()
        if not line.strip() or stripped.startswith('|') or stripped.startswith('#'):
            out_lines.append(line)
            continue
        kept: list[str] = []
        dangling = False
        for sent in re.split('(?<=[.!?])\\s+', line):
            new_sent, note = fn(sent)
            if note:
                notes.append(note)
            if new_sent is None or not new_sent.strip():
                dangling = True
                continue
            if dangling:
                if is_orphaned_opener(new_sent):
                    notes.append(f'R3 connective guard: dropped orphaned opener {new_sent[:60]!r}')
                    continue
                repaired = strip_leading_connective(new_sent)
                if repaired != new_sent:
                    notes.append(f'R3 connective guard: repaired dangling opener -> {repaired[:60]!r}')
                    new_sent = repaired
                dangling = False
            kept.append(new_sent)
        joined = ' '.join(kept).strip()
        if joined:
            out_lines.append(joined)
    new_text = '\n'.join(out_lines)
    return (re.sub('\\n{3,}', '\n\n', new_text), notes)

def scrub_narrator_fabrication(text: str, table_markdown: str | None) -> tuple[str, list[str]]:
    if not text or not table_markdown:
        return (text, [])
    try:
        text, notes1 = _map_prose_sentences(text, _ranked_by_sentence_fixer(table_markdown))
        text, notes2 = _map_prose_sentences(text, _range_claim_sentence_fixer(table_markdown))
        text, notes3 = _map_prose_sentences(text, _bare_quantity_sentence_fixer(table_markdown))
        text, notes4 = _map_prose_sentences(text, _leader_claim_sentence_fixer(table_markdown))
        return (text, notes1 + notes2 + notes3 + notes4)
    except Exception as e:
        logger.warning('R3 scrub_narrator_fabrication failed (non-fatal): %s', e)
        return (text, [])

async def _maybe_build_market_analysis_table(user_message: str, dsl: dict, timeout_seconds: int) -> str | None:
    if not _detect_market_analysis_table_intent(user_message):
        return None
    state, county, fips = _extract_state_and_county_from_dsl(dsl)
    if not state or not county:
        logger.info("Phase 9.9: table intent matched but couldn't resolve (state, county) from DSL — bailing. fips=%r", fips)
        return None
    try:
        msg_lower = user_message.lower()
        import re as _re
        if 'days on market' in msg_lower or 'dom table' in msg_lower:
            metric = 'dom'
        elif _re.search('\\bhow many\\b', msg_lower) or _re.search('\\bcount(?:s)?\\b', msg_lower):
            metric = 'count'
        else:
            metric = 'ppa'
        table_dsl = _build_market_analysis_table_dsl(state=state, county_name=county, metric=metric, fips=fips)
        logger.info('Phase 9.9: building market analysis table for %s, %s (fips=%s, metric=%s)', county, state, fips, metric)
        result = await es_service.execute_query(table_dsl, timeout_seconds)
        return _format_market_analysis_table(result, county_name=county, state=state, metric=metric)
    except Exception as e:
        logger.warning('Phase 9.9 market analysis table build failed (non-fatal): %s', e)
        return None

def _build_market_filter_aggs(market_filters: dict, period_days: int) -> dict:
    out: dict = {}

    def _safe_op(op: str | None) -> str | None:
        return op if op in _VALID_OPS else None

    def _safe_num(value) -> float | None:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    dom = market_filters.get('dom') if isinstance(market_filters.get('dom'), dict) else None
    if dom:
        op = _safe_op(dom.get('operator'))
        val = _safe_num(dom.get('value'))
        if op and val is not None:
            out['dom_filter'] = {'bucket_selector': {'buckets_path': {'d': 'sold_dom_median>value.50'}, 'script': f'params.d != null && params.d {op} {val}'}}
    ppa = market_filters.get('ppa') if isinstance(market_filters.get('ppa'), dict) else None
    if ppa:
        conditions: list[str] = ['params.p != null']
        ppa_min = _safe_num(ppa.get('min'))
        ppa_max = _safe_num(ppa.get('max'))
        if ppa_min is not None:
            conditions.append(f'params.p >= {ppa_min}')
        if ppa_max is not None:
            conditions.append(f'params.p <= {ppa_max}')
        op = _safe_op(ppa.get('operator'))
        val = _safe_num(ppa.get('value'))
        if op and val is not None:
            conditions.append(f'params.p {op} {val}')
        if len(conditions) > 1:
            out['ppa_filter'] = {'bucket_selector': {'buckets_path': {'p': 'sold_ppa_median>value.50'}, 'script': ' && '.join(conditions)}}
    mos = market_filters.get('mos') if isinstance(market_filters.get('mos'), dict) else None
    if mos:
        op = _safe_op(mos.get('operator'))
        val = _safe_num(mos.get('value'))
        if op and val is not None:
            out['mos_calc'] = {'bucket_script': {'buckets_path': {'a': 'active_count._count', 's': 'sold_count._count'}, 'script': f'if (params.s == null || params.s == 0) {{ return 9999; }} return params.a / (params.s * 30.0 / {period_days});'}}
            out['mos_filter'] = {'bucket_selector': {'buckets_path': {'m': 'mos_calc'}, 'script': f'params.m != null && params.m {op} {val}'}}
    str_pct = market_filters.get('str_pct') if isinstance(market_filters.get('str_pct'), dict) else None
    if str_pct:
        op = _safe_op(str_pct.get('operator'))
        val = _safe_num(str_pct.get('value'))
        if op and val is not None:
            out['str_calc'] = {'bucket_script': {'buckets_path': {'a': 'active_count._count', 's': 'sold_count._count'}, 'script': 'if (params.a == null || params.a == 0) { return 0; } return params.s / params.a * 100.0;'}}
            out['str_filter'] = {'bucket_selector': {'buckets_path': {'r': 'str_calc'}, 'script': f'params.r != null && params.r {op} {val}'}}
    ar_pct = market_filters.get('ar_pct') if isinstance(market_filters.get('ar_pct'), dict) else None
    if ar_pct:
        op = _safe_op(ar_pct.get('operator'))
        val = _safe_num(ar_pct.get('value'))
        if op and val is not None:
            out['ar_calc'] = {'bucket_script': {'buckets_path': {'a': 'active_count._count', 's': 'sold_count._count'}, 'script': 'double total = (params.s == null ? 0 : params.s) + (params.a == null ? 0 : params.a); if (total == 0) { return 0; } return params.s / total * 100.0;'}}
            out['ar_filter'] = {'bucket_selector': {'buckets_path': {'r': 'ar_calc'}, 'script': f'params.r != null && params.r {op} {val}'}}
    return out
_MARKET_FILTER_PREREQUISITES: dict[str, tuple[str, ...]] = {'dom': ('sold_dom_median',), 'ppa': ('sold_ppa_median',), 'mos': ('active_count', 'sold_count'), 'str_pct': ('active_count', 'sold_count'), 'ar_pct': ('active_count', 'sold_count')}
_MARKET_FILTER_INJECTED_NAMES: dict[str, tuple[str, ...]] = {'dom': ('dom_filter',), 'ppa': ('ppa_filter',), 'mos': ('mos_calc', 'mos_filter'), 'str_pct': ('str_calc', 'str_filter'), 'ar_pct': ('ar_calc', 'ar_filter')}

def ensure_market_filter_bucket_selectors(dsl: dict, market_filters: dict | None, *, period_days: int=365) -> dict:
    if not isinstance(dsl, dict) or not market_filters:
        return dsl
    if not isinstance(market_filters, dict):
        return dsl
    try:
        if ElasticsearchService.dsl_targets_population_index(dsl):
            return dsl
    except Exception:
        pass
    _inject_market_filter_bucket_selectors(dsl, market_filters, period_days)
    return dsl

def _strip_doc_level_ppa_range_for_aggregates(dsl: dict, market_filters: dict | None) -> dict:
    if not isinstance(dsl, dict) or not isinstance(market_filters, dict):
        return dsl
    if not isinstance(market_filters.get('ppa'), dict):
        return dsl
    aggs = dsl.get('aggs')
    if not isinstance(aggs, dict):
        aggs = dsl.get('aggregations') if isinstance(dsl.get('aggregations'), dict) else {}
    has_terms_agg = any((isinstance(a, dict) and isinstance(a.get('terms'), dict) for a in aggs.values()))
    if not has_terms_agg:
        return dsl
    if int(dsl.get('size') or 0) != 0:
        return dsl
    q = dsl.get('query')
    bool_q = q.get('bool') if isinstance(q, dict) else None
    if not isinstance(bool_q, dict):
        return dsl

    def _is_ppa_range(clause) -> bool:
        return isinstance(clause, dict) and isinstance(clause.get('range'), dict) and ('mls_priceperacre' in clause['range'])
    removed = 0
    for key in ('filter', 'must'):
        clauses = bool_q.get(key)
        if isinstance(clauses, list):
            kept = [c for c in clauses if not _is_ppa_range(c)]
            if len(kept) != len(clauses):
                bool_q[key] = kept
                removed += len(clauses) - len(kept)
    if removed:
        logger.info('Stage 3 PPA-median: stripped %d doc-level mls_priceperacre range clause(s) from an aggregate query so sold_ppa_median reflects the true county median (ppa_filter selector qualifies by it).', removed)
    return dsl

def apply_acreage_global_filter(dsl: dict, market_filters: dict | None) -> dict:
    if not isinstance(dsl, dict):
        return dsl
    if not isinstance(market_filters, dict):
        return dsl
    acreage = market_filters.get('acreage')
    if not isinstance(acreage, dict):
        return dsl
    a_min = acreage.get('min')
    a_max = acreage.get('max')
    if a_min is None and a_max is None:
        return dsl
    try:
        if ElasticsearchService.dsl_targets_population_index(dsl):
            return dsl
    except Exception:
        pass
    try:
        if ElasticsearchService.dsl_targets_parcel_index(dsl):
            return dsl
    except Exception:
        pass
    query = dsl.setdefault('query', {})
    if not isinstance(query, dict):
        return dsl
    if query and 'bool' not in query:
        return dsl
    bool_block = query.setdefault('bool', {})
    if not isinstance(bool_block, dict):
        return dsl
    filters = bool_block.setdefault('filter', [])
    if not isinstance(filters, list):
        return dsl
    for f in filters:
        if isinstance(f, dict):
            rng = f.get('range')
            if isinstance(rng, dict) and 'mls_lotsizeacres' in rng:
                return dsl
    range_clause: dict = {}
    if a_min is not None:
        range_clause['gte'] = a_min
    if a_max is not None:
        range_clause['lte'] = a_max
    filters.append({'range': {'mls_lotsizeacres': range_clause}})
    return dsl

def _inject_market_filter_bucket_selectors(obj: object, market_filters: dict, period_days: int) -> None:
    if isinstance(obj, dict):
        existing_metrics = {k for k in obj.keys() if isinstance(obj.get(k), dict)}
        for filter_key, filter_config in market_filters.items():
            if not isinstance(filter_config, dict):
                continue
            has_threshold = filter_config.get('operator') is not None or filter_config.get('min') is not None or filter_config.get('max') is not None
            if not has_threshold:
                continue
            prereqs = _MARKET_FILTER_PREREQUISITES.get(filter_key)
            if not prereqs:
                continue
            if not all((p in existing_metrics for p in prereqs)):
                continue
            injected_names = _MARKET_FILTER_INJECTED_NAMES.get(filter_key, ())
            if any((name in existing_metrics for name in injected_names)):
                continue
            single_filter = {filter_key: filter_config}
            try:
                injected = _build_market_filter_aggs(single_filter, period_days)
            except Exception as e:
                logger.warning('Phase 16c: build_market_filter_aggs failed for %s: %s', filter_key, e)
                continue
            for k, v in injected.items():
                if k not in obj:
                    obj[k] = v
                    logger.debug('Phase 16c: injected bucket_selector %s into aggs', k)
        for v in list(obj.values()):
            _inject_market_filter_bucket_selectors(v, market_filters, period_days)
    elif isinstance(obj, list):
        for item in obj:
            _inject_market_filter_bucket_selectors(item, market_filters, period_days)
import re as _re_phase16e
_CONTINUATION_PATTERNS = tuple((_re_phase16e.compile(p, _re_phase16e.IGNORECASE) for p in ('\\badd\\b', '\\balso\\s+(?:add|include|need|show|filter|between|under|above|over|below|with)\\b', '\\bsame search\\b', '\\bsame parameters\\b', '\\bsame as above\\b', '\\bsame as before\\b', '\\bsame query\\b', '\\bplus\\b', '\\bin addition\\b', '\\balongside\\b')))
_REPLACEMENT_PATTERNS = tuple((_re_phase16e.compile(p, _re_phase16e.IGNORECASE) for p in ('\\binstead\\b', '\\bnew (?:search|query|filter)\\b', '\\bdifferent (?:search|query|filter)\\b', '\\bnow (?:show|find|let)', '\\breset\\b', '\\bclear\\b.*\\b(?:filters|previous)\\b', '\\bstart over\\b', '\\bforget\\b.*\\b(?:previous|prior|that)\\b')))

def _is_continuation_intent(message: str) -> bool:
    if not isinstance(message, str) or not message:
        return False
    return any((p.search(message) for p in _CONTINUATION_PATTERNS))
_CHART_RECALL_RE = _re_phase16e.compile('what\\s+(?:was|were|did|does|is|are)\\b(?:(?!\\bthen\\b|\\band\\b)[^?.;:,\\n])*?\\b(?:chart|graph|plot|table)\\b|(?:explain|describe|recap|summari[sz]e|walk me through|tell me about|break\\s*down)\\b(?:(?!\\bthen\\b|\\band\\b)[^?.;:,\\n])*?\\b(?:chart|graph|plot|table)\\b|\\b(?:that|this|the\\s+prior|the\\s+previous|the\\s+last|your\\s+last)\\s+(?:bar\\s+|pie\\s+|polar\\s+|line\\s+|stacked\\s+|column\\s+)?(?:chart|graph|plot)\\b', _re_phase16e.IGNORECASE)

def _is_chart_recall_followup(message: str, conversation_history: list | None) -> bool:
    if not isinstance(message, str) or not message:
        return False
    if not conversation_history:
        return False
    if not _CHART_RECALL_RE.search(message):
        return False
    for turn in reversed(conversation_history[-8:]):
        if not isinstance(turn, dict):
            continue
        if turn.get('role') != 'assistant':
            continue
        content = turn.get('content') or ''
        if '[Assistant rendered' in content:
            return True
        pipe_lines = [ln for ln in content.splitlines() if ln.strip().startswith('|')]
        if len(pipe_lines) >= 2:
            return True
    return False
_VALUE_EXPLAIN_FOLLOWUP_RE = _re_phase16e.compile("(?:(?:\\bwhy\\b|\\bhow(?:'d\\b|\\s+(?:come|is|was|did|are|do\\s+you)\\b)|\\bexplain\\b|\\bbreak\\s*down\\b|\\bjustif\\w*\\b|\\bwhat\\s+(?:makes|drives|'?s\\s+(?:driving|behind))\\b)[^?.\\n]{0,60}?(?:\\bmedian\\b|\\bprice\\b|\\bpricing\\b|\\bvalue\\b|\\bvaluation\\b|\\bfmv\\b|\\bestimate\\b|\\bworth\\b|\\bnumber\\b|\\bfigure\\b|\\$\\s*/?\\s*acre|\\bper[\\s-]?acre\\b|\\bthat\\b|\\bthis\\b|\\bit\\b))|(?:\\bwhere\\s+(?:do(?:es)?|did)\\b[^?.\\n]{0,50}?\\bcome\\s+from\\b)", _re_phase16e.IGNORECASE)
_FRESH_ANCHOR_IN_MESSAGE_RE = _re_phase16e.compile('\\b\\d{1,6}\\s+[\\w.]+(?:\\s+[\\w.]+){0,4}\\s+(?:st|street|ave|avenue|rd|road|ln|lane|dr|drive|blvd|boulevard|way|ct|court|pl|place|hwy|highway|pkwy|parkway|cir|circle|ter|terrace|trl|trail|loop|run|pike|sq|square)\\b|\\b(?:apn|parcel)\\b\\s*[:#]?\\s*\\d[\\dA-Za-z.\\-]{3,}|-?\\d{1,3}\\.\\d{3,}\\s*,\\s*-?\\d{1,3}\\.\\d{3,}', _re_phase16e.IGNORECASE)

def _is_value_explanation_followup(message: str) -> bool:
    if not isinstance(message, str) or not message:
        return False
    if _FRESH_ANCHOR_IN_MESSAGE_RE.search(message):
        return False
    return bool(_VALUE_EXPLAIN_FOLLOWUP_RE.search(message))
_RANKING_PHRASE_RE = _re_phase16e.compile('\\b(?:top|best|worst|fastest|slowest|longest|shortest|highest|lowest|cheapest|priciest|most|fewest|leading|ranked?)\\b|\\bby\\s+(?:dom|days\\s+on\\s+market|ppa|price\\s+per\\s+acre|str|sell[- ]?through|absorption|ar|mos|months\\s+of\\s+supply)\\b', _re_phase16e.IGNORECASE)
_THRESHOLD_PHRASE_RE = _re_phase16e.compile('\\b(?:under|over|below|above|less\\s+than|greater\\s+than|more\\s+than|fewer\\s+than|higher\\s+than|lower\\s+than|no\\s+(?:more|less|higher|lower|fewer)\\s+than|at\\s+least|at\\s+most|up\\s+to|maximum|minimum|max|min|between)\\b|\\bor\\s+(?:less|fewer|under|below|more|higher|lower|greater|above)\\b|[<>]=?|\\b\\d+(?:\\.\\d+)?\\s*(?:days?|months?|%|percent|per\\s+acre|/\\s*acre|sq\\s*mi|sqmi|pop|people)\\b|\\$\\s*\\d', _re_phase16e.IGNORECASE)
_RANK_METRIC_TOKENS = ('dom', 'ppa', 'str', 'mos', 'ar')
_RANK_METRIC_FILTER_KEY = {'dom': 'dom', 'ppa': 'ppa', 'str': 'str_pct', 'ar': 'ar_pct', 'mos': 'mos'}
_RANK_METRIC_ES_FIELD = {'dom': 'mls_dom', 'ppa': 'mls_priceperacre'}
_SENTINEL_ABS = 99999.0
_PRICE_SUPERLATIVE_ASC_RE = _re_phase16e.compile('\\b(?:cheapest|least\\s+expensive|most\\s+affordable|lowest[- ]?(?:priced?|cost|ppa|per[- ]?acre|\\$/?\\s*ac)|low(?:est)?[- ]?ppa)\\b', _re_phase16e.IGNORECASE)
_PRICE_SUPERLATIVE_DESC_RE = _re_phase16e.compile('\\b(?:priciest|dearest|most\\s+expensive|highest[- ]?(?:priced?|ppa|per[- ]?acre|\\$/?\\s*ac)|high(?:est)?[- ]?ppa)\\b', _re_phase16e.IGNORECASE)

def _price_superlative_direction(user_input: str) -> str | None:
    if not isinstance(user_input, str) or not user_input:
        return None
    if _PRICE_SUPERLATIVE_DESC_RE.search(user_input):
        return 'desc'
    if _PRICE_SUPERLATIVE_ASC_RE.search(user_input):
        return 'asc'
    return None

def _ppa_order_key_for_terms(sub_aggs: dict, cap_buckets_path: str | None) -> str | None:
    if isinstance(cap_buckets_path, str) and ('priceperacre' in cap_buckets_path.lower() or _rank_metric_token(cap_buckets_path) == 'ppa'):
        return cap_buckets_path
    if not isinstance(sub_aggs, dict):
        return None
    for name, body in sub_aggs.items():
        if isinstance(body, dict) and isinstance(body.get('percentiles'), dict) and (body['percentiles'].get('field') == 'mls_priceperacre'):
            pcts = body['percentiles'].get('percents') or [50]
            return f'{name}.{(pcts[0] if pcts else 50)}'
    for name, body in sub_aggs.items():
        if isinstance(body, dict) and isinstance(body.get('filter'), dict) and isinstance(body.get('aggs'), dict):
            for iname, ibody in body['aggs'].items():
                if isinstance(ibody, dict) and isinstance(ibody.get('percentiles'), dict) and (ibody['percentiles'].get('field') == 'mls_priceperacre'):
                    return f'{name}>{iname}.50'
    return None

def _is_ranking_without_threshold(user_input: str) -> bool:
    if not isinstance(user_input, str) or not user_input:
        return False
    if not _RANKING_PHRASE_RE.search(user_input):
        return False
    if _THRESHOLD_PHRASE_RE.search(user_input):
        return False
    return True

def _rank_metric_token(text: str) -> str | None:
    t = (text or '').lower()
    for tok in _RANK_METRIC_TOKENS:
        if _re_phase16e.search(f'(?:^|[^a-z]){tok}(?:[^a-z]|$)', t):
            return tok
    return None

def _classifier_has_real_threshold(market_filters: dict | None, metric_tok: str, user_input: str='') -> bool:
    if not isinstance(market_filters, dict):
        return False
    key = _RANK_METRIC_FILTER_KEY.get(metric_tok)
    fc = market_filters.get(key) if key else None
    if not isinstance(fc, dict):
        return False
    if fc.get('operator') is None or fc.get('value') is None:
        return False
    try:
        v = float(fc['value'])
    except (TypeError, ValueError):
        return False
    if abs(v) >= _SENTINEL_ABS:
        return False
    msg = (user_input or '').lower().replace(',', '')
    msg = _re_phase16e.sub('\\b(?:top|best|first|bottom|worst)\\s+\\d+\\b', ' ', msg)
    cands = {f'{v:g}', repr(v)}
    if v == int(v):
        cands.add(str(int(v)))
    return any((c and c in msg for c in cands))

def _ranked_metric_from_dsl(dsl: dict) -> str | None:
    found: list[str] = []

    def _scan(node) -> None:
        if found or not isinstance(node, dict):
            return
        for body in node.values():
            if found:
                return
            if not isinstance(body, dict):
                continue
            terms = body.get('terms')
            if isinstance(terms, dict):
                order = terms.get('order')
                entries = order if isinstance(order, list) else [order] if isinstance(order, dict) else []
                for od in entries:
                    if not isinstance(od, dict):
                        continue
                    for ok in od:
                        tok = _rank_metric_token(str(ok))
                        if tok:
                            found.append(tok)
                            return
            _scan(body.get('aggs'))
    _scan(dsl.get('aggs'))
    return found[0] if found else None

def _strip_ranking_metric_threshold(dsl: dict, user_input: str, market_filters: dict | None=None) -> dict:
    if not isinstance(dsl, dict):
        return dsl
    if not _is_ranking_without_threshold(user_input):
        return dsl

    def _walk(aggs: dict) -> None:
        if not isinstance(aggs, dict):
            return
        for body in list(aggs.values()):
            if not isinstance(body, dict):
                continue
            terms = body.get('terms')
            sub = body.get('aggs')
            if isinstance(terms, dict) and isinstance(sub, dict):
                order = terms.get('order')
                order_entries = order if isinstance(order, list) else [order] if isinstance(order, dict) else []
                order_tok = None
                for od in order_entries:
                    if isinstance(od, dict):
                        for ok in od:
                            order_tok = _rank_metric_token(str(ok))
                            if order_tok:
                                break
                    if order_tok:
                        break
                if order_tok and (not _classifier_has_real_threshold(market_filters, order_tok, user_input)):
                    for sname, sbody in list(sub.items()):
                        if not isinstance(sbody, dict) or 'bucket_selector' not in sbody:
                            continue
                        sel = sbody.get('bucket_selector') or {}
                        bp = sel.get('buckets_path') or {}
                        paths = ' '.join((str(v) for v in bp.values())) if isinstance(bp, dict) else str(bp)
                        if _rank_metric_token(sname) == order_tok or _rank_metric_token(paths) == order_tok:
                            del sub[sname]
                            logger.info("Phase 2 (O01): stripped spurious ranking-threshold bucket_selector '%s' (metric=%s) — pure ranking, no threshold", sname, order_tok)
            if isinstance(sub, dict):
                _walk(sub)
    aggs = dsl.get('aggs')
    if isinstance(aggs, dict):
        _walk(aggs)
    order_metric = _ranked_metric_from_dsl(dsl)
    if order_metric and _classifier_has_real_threshold(market_filters, order_metric, user_input):
        order_metric = None
    field = _RANK_METRIC_ES_FIELD.get(order_metric or '')
    if field:
        _q = dsl.get('query')
        _bool = _q.get('bool') if isinstance(_q, dict) else None
        _filters = _bool.get('filter') if isinstance(_bool, dict) else None
        if isinstance(_filters, list):
            _kept = []
            for clause in _filters:
                if isinstance(clause, dict) and isinstance(clause.get('range'), dict) and (field in clause['range']):
                    logger.info('Phase 2 (O01) 8/1: stripped spurious ranking-threshold query filter on %s (%r) — pure ranking, no threshold stated | message=%r', field, clause['range'][field], (user_input or '')[:120])
                    continue
                _kept.append(clause)
            if len(_kept) != len(_filters):
                _bool['filter'] = _kept
    return dsl

def _convert_price_superlative_to_rank(dsl: dict, user_input: str, market_filters: dict | None=None) -> dict:
    if not isinstance(dsl, dict):
        return dsl
    direction = _price_superlative_direction(user_input)
    if direction is None:
        return dsl
    if not _is_ranking_without_threshold(user_input):
        return dsl
    if _classifier_has_real_threshold(market_filters, 'ppa', user_input):
        return dsl

    def _walk(aggs: dict) -> None:
        if not isinstance(aggs, dict):
            return
        for body in list(aggs.values()):
            if not isinstance(body, dict):
                continue
            terms = body.get('terms')
            sub = body.get('aggs')
            if isinstance(terms, dict) and isinstance(sub, dict):
                cap_path = None
                for sname, sbody in list(sub.items()):
                    if not isinstance(sbody, dict) or 'bucket_selector' not in sbody:
                        continue
                    sel = sbody.get('bucket_selector') or {}
                    bp = sel.get('buckets_path') or {}
                    paths = ' '.join((str(v) for v in bp.values())) if isinstance(bp, dict) else str(bp)
                    is_ppa_cap = _rank_metric_token(sname) == 'ppa' or _rank_metric_token(paths) == 'ppa' or 'ppa' in sname.lower() or ('priceperacre' in paths.lower())
                    if is_ppa_cap:
                        if isinstance(bp, dict) and bp:
                            cap_path = next(iter(bp.values()))
                        del sub[sname]
                        logger.info("Phase 2 (O01) 8/12: stripped phantom PPA cap '%s' on a price-superlative ranking (dir=%s) | message=%r", sname, direction, (user_input or '')[:120])
                order = terms.get('order')
                entries = order if isinstance(order, list) else [order] if isinstance(order, dict) else []
                already_ppa = any((isinstance(od, dict) and any((_rank_metric_token(str(k)) == 'ppa' for k in od)) for od in entries))
                if not already_ppa:
                    key = _ppa_order_key_for_terms(sub, cap_path)
                    if key:
                        terms['order'] = {key: direction}
                        logger.info('Phase 2 (O01) 8/12: ordered price-superlative ranking by %s %s', key, direction)
            if isinstance(sub, dict):
                _walk(sub)
    _walk(dsl.get('aggs'))
    return dsl

def _matched_continuation_pattern(message: str) -> str | None:
    if not isinstance(message, str) or not message:
        return None
    for p in _CONTINUATION_PATTERNS:
        m = p.search(message)
        if m:
            return p.pattern
    return None

def _is_replacement_intent(message: str) -> bool:
    if not isinstance(message, str) or not message:
        return False
    return any((p.search(message) for p in _REPLACEMENT_PATTERNS))
_W1_NUM_UNIT_RE = re.compile('\\$?\\d[\\d,]*(?:\\.\\d+)?[km]?%?|\\bk\\b|/\\s*acre|per\\s+acre|\\bacres?\\b|\\bac\\b|\\bmonths?\\b|\\bdays?\\b|\\byears?\\b|\\bsq\\s*mi\\b', re.IGNORECASE)
_W1_METRIC_RE = re.compile('\\bdays?\\s+on\\s+market\\b|\\bdom\\b|\\bmonths?\\s+of\\s+supply\\b|\\bmos\\b|\\bprice\\s+per\\s+acre\\b|\\bppa\\b|\\bprices?\\b|\\bsell[- ]?through(?:\\s+rates?)?\\b|\\bstr\\b|\\babsorption(?:\\s+rates?)?\\b|\\bar\\b|\\bdensity\\b|\\bacreage\\b|\\blot\\s+sizes?\\b', re.IGNORECASE)
_W1_COMPARATOR_RE = re.compile('\\bunder\\b|\\bbelow\\b|\\bover\\b|\\babove\\b|\\bbetween\\b|\\bless\\s+than\\b|\\bmore\\s+than\\b|\\bat\\s+least\\b|\\bat\\s+most\\b|\\bmax(?:imum)?\\b|\\bmin(?:imum)?\\b|\\bup\\s+to\\b|\\bwithin\\b|\\bto\\b|\\band\\b|\\bor\\b', re.IGNORECASE)
_W1_FILLER = frozenset('only just keep show me them those these ones with the a an now please i we want need filter narrow refine limit which have has what about ok okay make it'.split())
_W3_THRESHOLD_KEYS = ('dom', 'mos', 'str_pct', 'ar_pct')
_W3_RANGE_KEYS = ('ppa', 'acreage')
_W3_VALID_OPS = ('<', '<=', '>', '>=')

def _normalize_refine_filters(raw: dict | None) -> dict | None:
    if not isinstance(raw, dict):
        return None

    def _finite(v) -> bool:
        return isinstance(v, (int, float)) and (not isinstance(v, bool)) and math.isfinite(v)
    out: dict = {}
    for key in _W3_THRESHOLD_KEYS:
        v = raw.get(key)
        if isinstance(v, dict) and v.get('operator') in _W3_VALID_OPS and _finite(v.get('value')):
            out[key] = {'operator': v['operator'], 'value': float(v['value'])}
    for key in _W3_RANGE_KEYS:
        v = raw.get(key)
        if not isinstance(v, dict):
            continue
        mn, mx = (v.get('min'), v.get('max'))
        entry: dict = {}
        if _finite(mn):
            entry['min'] = float(mn)
        if _finite(mx):
            entry['max'] = float(mx)
        if entry:
            out[key] = entry
    return out or None

def _apply_refine_directive(refine: dict | None, prior_market_filters: dict | None, classification: dict | None) -> dict | None:
    if not isinstance(refine, dict):
        return None
    if 'set' in refine:
        resolved = _normalize_refine_filters(refine.get('set'))
        if resolved is None and isinstance(refine.get('set'), dict):
            resolved = {}
        mode = 'set'
    elif 'merge' in refine:
        payload = _normalize_refine_filters(refine.get('merge'))
        if payload is None:
            return None
        resolved = _merge_market_filters(prior_market_filters, payload, mode='merge')
        mode = 'merge'
    else:
        return None
    if resolved is None:
        return None
    logger.info('W3 refine directive applied: mode=%s keys=%s', mode, sorted(resolved.keys()))
    if isinstance(classification, dict):
        classification['market_filters'] = resolved
    return resolved
_W3_SUGGESTIONS = (('dom', 'DOM < 90', {'dom': {'operator': '<', 'value': 90}}), ('acreage', '5–20 acres', {'acreage': {'min': 5.0, 'max': 20.0}}), ('ppa', 'Under $5k/acre', {'ppa': {'max': 5000.0}}), ('mos', 'MoS < 6', {'mos': {'operator': '<', 'value': 6}}))

def _refinements_event(classification: dict | None, market_filters: dict | None, metadata_event: dict | None, dsl: dict | None=None) -> dict | None:
    return None
    if not isinstance(classification, dict):
        return None
    if classification.get('intent', 'answerable') != 'answerable':
        return None
    kind = (metadata_event or {}).get('table_kind')
    if kind not in ('aggregate', 'cross_index'):
        return None
    _parcel_intent = bool(classification.get('parcel_inventory'))
    if _parcel_intent:
        return None
    if isinstance(dsl, dict):
        try:
            if ElasticsearchService.dsl_targets_population_index(dsl):
                return None
            if ElasticsearchService.dsl_targets_parcel_index(dsl, _parcel_intent):
                return None
        except Exception:
            return None
    active = market_filters if isinstance(market_filters, dict) else {}
    chips = [{'label': label, 'refine': {'merge': payload}} for key, label, payload in _W3_SUGGESTIONS if not active.get(key)][:3]
    if not chips:
        return None
    return {'type': 'refinements', 'content': json.dumps(chips)}

def _is_threshold_only_refinement(message: str, current_market_filters: dict | None) -> bool:
    if not isinstance(current_market_filters, dict) or not any((v for v in current_market_filters.values())):
        return False
    text = (message or '').strip()
    if not text:
        return False
    if len(text.split()) > 12:
        return False
    if _distinct_states_in_message(text):
        return False
    residue = _W1_METRIC_RE.sub(' ', text)
    residue = _W1_NUM_UNIT_RE.sub(' ', residue)
    residue = _W1_COMPARATOR_RE.sub(' ', residue)
    words = re.findall("[a-zA-Z']+", residue)
    return all((w.lower() in _W1_FILLER for w in words))

def _resolve_turn_market_filters(*, message: str, prior_market_filters: dict | None, current_market_filters: dict | None, classification: dict | None, scope_changed: bool=False) -> dict | None:
    if not prior_market_filters:
        return current_market_filters
    is_replace = _is_replacement_intent(message)
    is_continue = _is_continuation_intent(message)
    if scope_changed and is_continue and (not is_replace):
        logger.info('Phase 16e/WS6a: continuation cue but message switches state — prior market_filters belong to the old scope; not inheriting. msg=%r', (message or '')[:120])
        if isinstance(classification, dict):
            classification['market_filters'] = current_market_filters
        return current_market_filters
    if is_replace and is_continue:
        logger.warning('Phase 16e: both replacement AND continuation cues in message; replacement wins. msg=%r', message[:120])
    if is_replace:
        logger.info('Phase 16e: replacement intent — discarding prior market_filters')
        resolved = current_market_filters
    elif is_continue:
        resolved = _merge_market_filters(prior_market_filters, current_market_filters, mode='merge')
        _matched = _matched_continuation_pattern(message)
        logger.info('Phase 16e: merged prior + current market_filters: matched_pattern=%r prior_keys=%s current_keys=%s merged_keys=%s message_excerpt=%r', _matched, sorted((prior_market_filters or {}).keys()), sorted((current_market_filters or {}).keys()), sorted((resolved or {}).keys()), (message or '')[:120])
    elif not scope_changed and _is_threshold_only_refinement(message, current_market_filters):
        resolved = _merge_market_filters(prior_market_filters, current_market_filters, mode='merge')
        logger.info('W1: bare-threshold refinement — merged prior + current: prior_keys=%s current_keys=%s merged_keys=%s msg=%r', sorted((prior_market_filters or {}).keys()), sorted((current_market_filters or {}).keys()), sorted((resolved or {}).keys()), (message or '')[:120])
    else:
        resolved = current_market_filters
    if isinstance(classification, dict) and resolved is not None:
        classification['market_filters'] = resolved
    return resolved

def _merge_market_filters(prior: dict | None, current: dict | None, mode: str='merge') -> dict | None:
    if mode == 'replace':
        if not current:
            return None
        cleaned = {k: v for k, v in current.items() if v}
        return cleaned or None
    if not prior and (not current):
        return None
    out = dict(prior or {})
    if current:
        for key, value in current.items():
            if value:
                out[key] = value
    return out or None

def _build_market_followup_dsl(fips_list: list[str], metrics_mentioned: list[str], period_days: int=365, market_filters: dict | None=None) -> dict:
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=period_days)
    cutoff_ms = int(cutoff_dt.timestamp() * 1000)
    metric_aggs: dict = {'dom_median': {'percentiles': {'field': 'mls_dom', 'percents': [50]}}, 'ppa_median': {'percentiles': {'field': 'mls_priceperacre', 'percents': [50]}}, 'price_median': {'percentiles': {'field': 'mls_price', 'percents': [50]}}, 'sold_count': {'filter': {'bool': {'filter': [{'terms': {'mls_status': ['sold', 'Sold', 'Closed']}}, {'range': {'mls_lastsolddate': {'gte': cutoff_ms}}}]}}}, 'active_count': {'filter': {'bool': {'filter': [{'term': {'mls_status': 'active'}}, {'range': {'mls_statuschangingdate': {'gte': cutoff_ms}}}]}}}}
    if market_filters and isinstance(market_filters, dict):
        threshold_aggs = _build_market_filter_aggs(market_filters, period_days)
        if threshold_aggs:
            metric_aggs.update(threshold_aggs)
            logger.info('Cross-index market followup: applying %d threshold bucket_selectors %s', len(threshold_aggs), sorted(threshold_aggs.keys()))
    return {'size': 0, 'query': {'bool': {'filter': [{'terms': {'fips': fips_list}}, {'term': {'mls_hometype.keyword': 'Land'}}]}}, 'aggs': {'by_county': {'terms': {'field': 'fips', 'size': len(fips_list)}, 'aggs': metric_aggs}}}

class CrossIndexResults(dict):
    pass

def _bucket_metric_value(bucket: dict, sub_agg_name: str) -> float | None:
    sub = bucket.get(sub_agg_name)
    if not isinstance(sub, dict):
        return None
    val = sub.get('value')
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None

def _bucket_passes_population_filter(bucket: dict, pop_filter: dict) -> bool:
    field = pop_filter.get('field')
    op = pop_filter.get('operator')
    threshold = pop_filter.get('value')
    if op not in ('<', '<=', '>', '>='):
        return True
    pop = _bucket_metric_value(bucket, 'y2024_val')
    if field == 'density':
        sqmi = _bucket_metric_value(bucket, 'sqmi_val')
        if pop is None or sqmi is None or sqmi <= 0:
            return False
        actual = pop / sqmi
    elif field == 'growth':
        prior = _bucket_metric_value(bucket, 'y2013_val')
        if pop is None or prior is None or prior <= 0:
            return False
        actual = (pop - prior) / prior * 100.0
    elif field == 'population':
        if pop is None:
            return False
        actual = pop
    else:
        return True
    try:
        threshold_f = float(threshold)
    except (TypeError, ValueError):
        return True
    if op == '<':
        return actual < threshold_f
    if op == '<=':
        return actual <= threshold_f
    if op == '>':
        return actual > threshold_f
    if op == '>=':
        return actual >= threshold_f
    return True
_METRIC_REQUIRED_CENSUS_FIELDS: dict[str, tuple[str, ...]] = {'population_density': ('y2024_val', 'sqmi_val'), 'density': ('y2024_val', 'sqmi_val'), 'population_growth': ('y2024_val', 'y2013_val'), 'growth': ('y2024_val', 'y2013_val'), 'population': ('y2024_val',), 'population_2024': ('y2024_val',)}

def _bucket_has_complete_data_for_metrics(bucket: dict, metrics_mentioned: list[str]) -> bool:
    if not metrics_mentioned or not isinstance(metrics_mentioned, list):
        return True
    required: set[str] = set()
    for m in metrics_mentioned:
        if not isinstance(m, str):
            continue
        fields = _METRIC_REQUIRED_CENSUS_FIELDS.get(m.lower())
        if fields:
            required.update(fields)
    if not required:
        return True
    for field_name in required:
        if _bucket_metric_value(bucket, field_name) is None:
            return False
    return True

def _apply_strict_completeness_to_census_buckets(primary_results: dict | object, metrics_mentioned: list[str]) -> tuple[int, int]:
    if not metrics_mentioned:
        return (0, 0)
    aggs = (primary_results.get('aggregations') if isinstance(primary_results, dict) else None) or {}
    kept = 0
    dropped = 0

    def _walk_aggs(node: dict) -> None:
        nonlocal kept, dropped
        if not isinstance(node, dict):
            return
        for agg_name, agg_block in list(node.items()):
            if not isinstance(agg_block, dict):
                continue
            buckets = agg_block.get('buckets')
            if isinstance(buckets, list) and buckets:
                first = buckets[0] if buckets else {}
                if isinstance(first, dict) and any((f in first for f in ('y2024_val', 'y2013_val', 'sqmi_val'))):
                    new_buckets = []
                    for b in buckets:
                        if _bucket_has_complete_data_for_metrics(b, metrics_mentioned):
                            new_buckets.append(b)
                            kept += 1
                        else:
                            dropped += 1
                    agg_block['buckets'] = new_buckets
            for v in agg_block.values():
                if isinstance(v, dict):
                    _walk_aggs(v)
    _walk_aggs(aggs)
    return (kept, dropped)

def _apply_population_filter_to_census_buckets(primary_results: dict | object, pop_filter: dict) -> tuple[int, int]:
    aggs = (primary_results.get('aggregations') if isinstance(primary_results, dict) else None) or {}
    kept = 0
    dropped = 0

    def _walk_aggs(node: dict) -> None:
        nonlocal kept, dropped
        if not isinstance(node, dict):
            return
        for agg_name, agg_block in list(node.items()):
            if not isinstance(agg_block, dict):
                continue
            buckets = agg_block.get('buckets')
            if isinstance(buckets, list) and buckets:
                first = buckets[0] if buckets else {}
                if isinstance(first, dict) and 'y2024_val' in first:
                    new_buckets = []
                    for b in buckets:
                        if _bucket_passes_population_filter(b, pop_filter):
                            new_buckets.append(b)
                            kept += 1
                        else:
                            dropped += 1
                    agg_block['buckets'] = new_buckets
            for v in agg_block.values():
                if isinstance(v, dict):
                    _walk_aggs(v)
    _walk_aggs(aggs)
    return (kept, dropped)

async def _maybe_cross_index_followup(primary_results: dict, uses_pop_index: bool, classification: dict, timeout_seconds: int) -> CrossIndexResults | None:
    if not uses_pop_index:
        logger.info('Cross-index: declined — DSL does not target the census index')
        return None
    metrics = classification.get('metrics_mentioned') or []
    if not isinstance(metrics, list):
        return None
    if not any((m in _MARKET_METRICS_TOKENS for m in metrics)):
        logger.info('Cross-index: declined — no market metric in metrics_mentioned=%s', metrics)
        return None
    pop_filter = classification.get('population_filter')
    if pop_filter and isinstance(pop_filter, dict) and all((k in pop_filter for k in ('field', 'operator', 'value'))):
        try:
            kept, dropped = _apply_population_filter_to_census_buckets(primary_results, pop_filter)
            logger.info('Cross-index forward filter: pop_filter=%s kept=%d dropped=%d', pop_filter, kept, dropped)
        except Exception as e:
            logger.warning('Cross-index forward filter failed (continuing unfiltered): %s', e)
    metrics_mentioned = classification.get('metrics_mentioned') or []
    if isinstance(metrics_mentioned, list) and metrics_mentioned:
        try:
            kept_c, dropped_c = _apply_strict_completeness_to_census_buckets(primary_results, metrics_mentioned)
            if dropped_c > 0:
                logger.info('Cross-index strict completeness: metrics=%s kept=%d dropped=%d (dropped buckets missing required census fields)', metrics_mentioned, kept_c, dropped_c)
        except Exception as e:
            logger.warning('Cross-index strict completeness failed (continuing unfiltered): %s', e)
    fips_list = _extract_fips_for_forward_display(primary_results)
    if not fips_list:
        logger.info('Cross-index: census returned 0 FIPS; skipping market followup')
        return None
    market_filters = classification.get('market_filters')
    if not isinstance(market_filters, dict):
        market_filters = None
    followup_dsl = _build_market_followup_dsl(fips_list, metrics, market_filters=market_filters)
    try:
        ElasticsearchService.ensure_dom_split_aggs(followup_dsl)
    except Exception as e:
        logger.warning('Phase 12.1: ensure_dom_split_aggs on followup DSL failed: %s — falling back to legacy unfiltered medians', e)
    try:
        logger.info('Cross-index: running market followup (%d FIPS, metrics=%s, market_filters=%s)', len(fips_list), sorted(set(metrics) & _MARKET_METRICS_TOKENS), list(market_filters.keys()) if market_filters else None)
        market_results = await es_service.execute_query(followup_dsl, timeout_seconds)
    except Exception as e:
        logger.warning('Cross-index market followup failed: %s', e)
        return None
    out = CrossIndexResults()
    out['_cross_index'] = True
    out['census_results'] = primary_results
    out['market_results'] = market_results
    out['fips_count'] = len(fips_list)
    out['metrics_mentioned'] = metrics
    return out

def _build_census_filter_dsl(pop_filter: dict, state_fips_range: tuple[int, int] | None, cap: int=500) -> dict:
    field = pop_filter.get('field')
    op = pop_filter.get('operator')
    value = pop_filter.get('value')
    op_map = {'<': 'lt', '<=': 'lte', '>': 'gt', '>=': 'gte'}
    if op not in op_map:
        raise ValueError(f'Unknown operator: {op!r}')
    op_sym = {'<': '<', '<=': '<=', '>': '>', '>=': '>='}[op]
    base_filter: list[dict] = [{'term': {'zip_id': 0}}]
    if state_fips_range:
        lo, hi = state_fips_range
        base_filter.append({'range': {'fips': {'gte': lo, 'lt': hi}}})
    _all_census_aggs = {'y2024_val': {'avg': {'field': 'y2024'}}, 'y2023_val': {'avg': {'field': 'y2023'}}, 'y2013_val': {'avg': {'field': 'y2013'}}, 'sqmi_val': {'avg': {'field': 'sqmi'}}}
    if field == 'density':
        return {'query': {'bool': {'filter': base_filter}}, 'size': 0, 'aggs': {'by_county': {'terms': {'field': 'fips', 'size': cap}, 'aggs': {**_all_census_aggs, 'density': {'bucket_script': {'buckets_path': {'pop': 'y2024_val', 'area': 'sqmi_val'}, 'script': 'params.pop != null && params.area != null && params.area > 0 ? params.pop / params.area : 0'}}, 'density_match': {'bucket_selector': {'buckets_path': {'d': 'density'}, 'script': f'params.d != null && params.d {op_sym} {value}'}}}}}}
    elif field == 'growth':
        return {'query': {'bool': {'filter': base_filter}}, 'size': 0, 'aggs': {'by_county': {'terms': {'field': 'fips', 'size': cap}, 'aggs': {**_all_census_aggs, 'growth_pct': {'bucket_script': {'buckets_path': {'now': 'y2024_val', 'then': 'y2013_val'}, 'script': 'params.now != null && params.then != null && params.then > 0 ? ((params.now - params.then) / params.then) * 100 : 0'}}, 'growth_match': {'bucket_selector': {'buckets_path': {'g': 'growth_pct'}, 'script': f'params.g != null && params.g {op_sym} {value}'}}}}}}
    elif field == 'population':
        return {'query': {'bool': {'filter': base_filter}}, 'size': 0, 'aggs': {'by_county': {'terms': {'field': 'fips', 'size': cap}, 'aggs': {**_all_census_aggs, 'pop_match': {'bucket_selector': {'buckets_path': {'p': 'y2024_val'}, 'script': f'params.p {op_sym} {value}'}}}}}}
    else:
        raise ValueError(f'Unknown population_filter.field: {field!r}')
_STATE_FIPS_RANGES = {'AL': (1000, 2000), 'AK': (2000, 3000), 'AZ': (4000, 5000), 'AR': (5000, 6000), 'CA': (6000, 7000), 'CO': (8000, 9000), 'CT': (9000, 10000), 'DE': (10000, 11000), 'DC': (11000, 12000), 'FL': (12000, 13000), 'GA': (13000, 14000), 'HI': (15000, 16000), 'ID': (16000, 17000), 'IL': (17000, 18000), 'IN': (18000, 19000), 'IA': (19000, 20000), 'KS': (20000, 21000), 'KY': (21000, 22000), 'LA': (22000, 23000), 'ME': (23000, 24000), 'MD': (24000, 25000), 'MA': (25000, 26000), 'MI': (26000, 27000), 'MN': (27000, 28000), 'MS': (28000, 29000), 'MO': (29000, 30000), 'MT': (30000, 31000), 'NE': (31000, 32000), 'NV': (32000, 33000), 'NH': (33000, 34000), 'NJ': (34000, 35000), 'NM': (35000, 36000), 'NY': (36000, 37000), 'NC': (37000, 38000), 'ND': (38000, 39000), 'OH': (39000, 40000), 'OK': (40000, 41000), 'OR': (41000, 42000), 'PA': (42000, 43000), 'RI': (44000, 45000), 'SC': (45000, 46000), 'SD': (46000, 47000), 'TN': (47000, 48000), 'TX': (48000, 49000), 'UT': (49000, 50000), 'VT': (50000, 51000), 'VA': (51000, 52000), 'WA': (53000, 54000), 'WV': (54000, 55000), 'WI': (55000, 56000), 'WY': (56000, 57000)}

def _derive_state_hint(dsl, classification) -> str | None:
    hint = _extract_state_from_dsl(dsl) if isinstance(dsl, dict) else None
    if hint:
        return hint
    if isinstance(classification, dict):
        st = classification.get('state')
        if isinstance(st, str) and len(st.strip()) == 2:
            return st.strip().upper()
    return None

def _extract_state_from_dsl(dsl: dict) -> str | None:
    try:
        filters = dsl.get('query', {}).get('bool', {}).get('filter') or []
        for f in filters:
            term = f.get('term', {}) if isinstance(f, dict) else {}
            for _state_field in ('state', 'situsstate'):
                if _state_field in term:
                    val = term[_state_field]
                    if isinstance(val, str) and len(val) == 2:
                        return val.upper()
        for f in filters:
            terms = f.get('terms', {}) if isinstance(f, dict) else {}
            fips_vals = terms.get('fips') if isinstance(terms, dict) else None
            if isinstance(fips_vals, list) and fips_vals:
                state_codes: set[str] = set()
                try:
                    from services.fips_lookup import _BY_FIPS
                except Exception:
                    _BY_FIPS = {}
                for raw in fips_vals:
                    fips_str = str(raw).strip()
                    entry = _BY_FIPS.get(fips_str)
                    if entry is None and fips_str.isdigit():
                        entry = _BY_FIPS.get(fips_str.zfill(5))
                    if entry is None:
                        padded = fips_str.zfill(5)
                        if padded[:2].isdigit():
                            return None
                        else:
                            return None
                    _, state = entry
                    state_codes.add(state)
                    if len(state_codes) > 1:
                        return None
                if len(state_codes) == 1:
                    return next(iter(state_codes)).upper()
    except Exception:
        pass
    return None

def _detect_active_listing_query(dsl: dict | None) -> bool:
    if not isinstance(dsl, dict):
        return False
    try:
        bool_block = (dsl.get('query') or {}).get('bool') or {}
        for filter_clause in bool_block.get('filter', []) or []:
            if not isinstance(filter_clause, dict):
                continue
            term = filter_clause.get('term') or {}
            terms = filter_clause.get('terms') or {}
            status_term = term.get('mls_status')
            status_terms = terms.get('mls_status') or []
            if isinstance(status_term, str) and status_term.lower() == 'active':
                return True
            if isinstance(status_terms, list):
                lowered = [str(s).lower() for s in status_terms]
                if 'active' in lowered and (not any((s in ('sold', 'closed') for s in lowered))):
                    return True
    except Exception:
        pass
    return False

def _extract_county_scope_from_dsl(dsl: dict | None) -> dict | None:
    if not isinstance(dsl, dict):
        return None
    fips = None
    state = None
    county_name = None
    try:
        bool_block = (dsl.get('query') or {}).get('bool') or {}
        for filter_clause in bool_block.get('filter', []) or []:
            if not isinstance(filter_clause, dict):
                continue
            term = filter_clause.get('term') or {}
            if 'fips' in term:
                fips_val = term['fips']
                if isinstance(fips_val, (str, int)):
                    fips = str(fips_val)
            if 'state' in term:
                st_val = term['state']
                if isinstance(st_val, str) and len(st_val) == 2:
                    state = st_val.upper()
            if 'county_name' in term:
                cn_val = term['county_name']
                if isinstance(cn_val, str) and cn_val:
                    county_name = cn_val
    except Exception:
        pass
    if fips or county_name:
        return {'fips': fips, 'state': state, 'county_name': county_name}
    return None

def _dsl_has_acreage_filter(dsl: dict | None) -> bool:
    if not isinstance(dsl, dict):
        return False
    try:
        filters = (dsl.get('query') or {}).get('bool', {}).get('filter') or []
        for f in filters:
            if isinstance(f, dict):
                rng = f.get('range') or {}
                if 'mls_lotsizeacres' in rng or 'lotsizeacres' in rng or 'calc_acres' in rng:
                    return True
    except Exception:
        pass
    return False

def _county_buckets_are_empty(results: dict | None) -> bool:
    if not isinstance(results, dict):
        return False
    aggs = results.get('aggregations') or {}
    by_county = aggs.get('by_county') if isinstance(aggs, dict) else None
    if isinstance(by_county, dict):
        buckets = by_county.get('buckets')
        if not isinstance(buckets, list) or len(buckets) > 0:
            return False
    else:
        return False
    hits_block = results.get('hits') or {}
    hits = hits_block.get('hits') or []
    if hits:
        return False
    return True
from services.result_shape import dsl_is_zip_level as _dsl_is_zip_level, is_zip_render as _is_zip_render

def _build_zip_fallback_dsl(dsl: dict) -> dict | None:
    if not isinstance(dsl, dict):
        return None
    import copy as _copy
    new_dsl = _copy.deepcopy(dsl)
    aggs = new_dsl.get('aggs') or {}
    by_county = aggs.get('by_county')
    if not isinstance(by_county, dict):
        return None
    terms = by_county.get('terms') or {}
    if not isinstance(terms, dict):
        return None
    terms['field'] = 'zip'
    terms['size'] = min(20, int(terms.get('size', 20)) or 20)
    if 'order' in terms:
        order = terms.get('order')
        if isinstance(order, dict):
            for k in list(order.keys()):
                if k not in ('_count', '_key'):
                    order.pop(k, None)
            if not order:
                terms.pop('order', None)
    aggs['by_county'] = by_county
    new_dsl['aggs'] = aggs
    new_dsl['size'] = 0
    return new_dsl

async def _maybe_zip_level_fallback(dsl: dict | None, es_results: dict | None, es_service, *, timeout_seconds: float=10.0) -> dict | None:
    if not _county_buckets_are_empty(es_results):
        return None
    if not _dsl_has_acreage_filter(dsl):
        return None
    scope = _extract_county_scope_from_dsl(dsl)
    if not scope or not scope.get('fips'):
        return None
    zip_dsl = _build_zip_fallback_dsl(dsl)
    if zip_dsl is None:
        return None
    try:
        result = await asyncio.wait_for(es_service.execute_query(zip_dsl, int(timeout_seconds)), timeout=timeout_seconds)
    except Exception as e:
        logger.info('[phase45d] ZIP fallback ES query failed (non-fatal): %s', e)
        return None
    result_dict = result
    if not isinstance(result_dict, dict):
        return None
    aggs = result_dict.get('aggregations') or {}
    by_county = aggs.get('by_county') if isinstance(aggs, dict) else None
    buckets = by_county.get('buckets') if isinstance(by_county, dict) else None
    if not isinstance(buckets, list) or not buckets:
        return None
    result_dict['_zip_fallback'] = True
    logger.info('[phase45d] ZIP fallback fired: county fips=%s, zip buckets=%d', scope.get('fips'), len(buckets))
    return result_dict

async def _maybe_active_listing_sold_dom_followup(classification: dict, dsl: dict | None, es_service, *, timeout_seconds: float=5.0) -> dict | None:
    intent = classification.get('intent') if isinstance(classification, dict) else None
    if intent == 'comp_search':
        return None
    if not _detect_active_listing_query(dsl):
        return None
    region = _extract_county_scope_from_dsl(dsl)
    if region is None:
        return None
    aux_filter: list[dict] = [{'term': {'mls_hometype.keyword': 'Land'}}]
    if region.get('fips'):
        aux_filter.append({'term': {'fips': region['fips']}})
    elif region.get('county_name'):
        aux_filter.append({'term': {'county_name': region['county_name']}})
        if region.get('state'):
            aux_filter.append({'term': {'state': region['state']}})
    aux_dsl: dict = {'size': 0, 'query': {'bool': {'filter': aux_filter}}, 'aggs': {'sold_dom_median': {'filter': {'bool': {'filter': [{'terms': {'mls_status': ['sold', 'Sold', 'Closed']}}, {'range': {'mls_lastsolddate': {'gte': 'now-365d/d'}}}]}}, 'aggs': {'value': {'percentiles': {'field': 'mls_dom', 'percents': [50]}}}}, 'n_sold_comps': {'filter': {'bool': {'filter': [{'terms': {'mls_status': ['sold', 'Sold', 'Closed']}}, {'range': {'mls_lastsolddate': {'gte': 'now-365d/d'}}}]}}}}}
    try:
        result = await asyncio.wait_for(es_service.execute_query(aux_dsl, timeout=int(timeout_seconds)), timeout=timeout_seconds + 2.0)
    except (asyncio.TimeoutError, Exception) as e:
        logger.warning('Phase 14.9.4b sold-DOM followup failed for region=%r (non-fatal, primary response unblocked): %s', region, e)
        return None
    result_dict = result
    aggs = result_dict.get('aggregations') if isinstance(result_dict, dict) else None
    if not isinstance(aggs, dict):
        return None
    sdm = aggs.get('sold_dom_median') or {}
    sdm_value_block = (sdm.get('value') or {}).get('values') or {}
    median_dom_raw = sdm_value_block.get('50.0')
    n_sold = (aggs.get('n_sold_comps') or {}).get('doc_count') or 0
    median_dom: int | None = None
    if isinstance(median_dom_raw, (int, float)):
        median_dom = int(round(float(median_dom_raw)))
    if median_dom is None and n_sold == 0:
        logger.info('Phase 14.9.4b sold-DOM followup found no sold comps for region=%r (county-level data sparsity)', region)
        return None
    county_name = region.get('county_name')
    if not county_name and region.get('fips'):
        try:
            from services.fips_lookup import fips_to_county_name_strict
            county_name = fips_to_county_name_strict(region['fips'])
        except Exception:
            county_name = None
    return {'value': median_dom, 'county_name': county_name or '', 'state': region.get('state') or '', 'fips': region.get('fips') or '', 'period_days': 365, 'n_sold_comps': int(n_sold)}

def _phase21b_snapshot_es(es_results) -> dict:
    import copy as _copy
    if not isinstance(es_results, dict):
        return {}
    return _copy.deepcopy(es_results)

def _filter_market_buckets_by_fips(market_results: dict, allowed_fips: set[str], state_hint: str | None=None) -> dict:
    from copy import deepcopy
    out = deepcopy(market_results if isinstance(market_results, dict) else {})
    aggs = out.get('aggregations') or {}
    for agg_name, agg_block in aggs.items():
        if not isinstance(agg_block, dict):
            continue
        buckets = agg_block.get('buckets')
        if not isinstance(buckets, list):
            continue
        kept = []
        for b in buckets:
            key = b.get('key')
            if key is None:
                continue
            fips_candidate: str | None = None
            if isinstance(key, (int, float)):
                fips_candidate = str(int(key)).zfill(5)
            elif isinstance(key, str) and key.isdigit():
                fips_candidate = key.zfill(5)
            elif isinstance(key, str):
                try:
                    resolved = string_to_fips(key, state_hint=state_hint)
                    if resolved:
                        fips_candidate = str(resolved).zfill(5)
                except Exception:
                    fips_candidate = None
            if fips_candidate and fips_candidate in allowed_fips:
                kept.append(b)
        agg_block['buckets'] = kept
    return out

def _inject_census_computed_into_market(market_payload: dict, census_results, state_hint: str | None=None) -> int:
    census = census_results if isinstance(census_results, dict) else {}
    by_fips: dict[str, dict] = {}
    for agg in (census.get('aggregations') or {}).values():
        if not isinstance(agg, dict):
            continue
        for b in agg.get('buckets') or []:
            if isinstance(b, dict) and b.get('key') is not None and isinstance(b.get('_computed'), dict):
                by_fips[str(b['key']).zfill(5)] = b['_computed']
    if not by_fips:
        return 0
    injected = 0
    out = market_payload if isinstance(market_payload, dict) else {}
    for agg in (out.get('aggregations') or {}).values():
        if not isinstance(agg, dict):
            continue
        for b in agg.get('buckets') or []:
            if not isinstance(b, dict) or '_computed' in b:
                continue
            key = b.get('key')
            fips_candidate: str | None = None
            if isinstance(key, (int, float)):
                fips_candidate = str(int(key)).zfill(5)
            elif isinstance(key, str) and key.isdigit():
                fips_candidate = key.zfill(5)
            elif isinstance(key, str):
                try:
                    resolved = string_to_fips(key, state_hint=state_hint)
                    if resolved:
                        fips_candidate = str(resolved).zfill(5)
                except Exception:
                    fips_candidate = None
            if fips_candidate:
                comp = by_fips.get(fips_candidate)
                if comp:
                    b['_computed'] = comp
                    injected += 1
    return injected

async def _maybe_reverse_cross_index_filter(primary_results: dict, uses_pop_index: bool, classification: dict, dsl: dict, timeout_seconds: int) -> dict | None:
    if uses_pop_index:
        return None
    pop_filter = classification.get('population_filter')
    if not pop_filter or not isinstance(pop_filter, dict):
        return None
    if not all((k in pop_filter for k in ('field', 'operator', 'value'))):
        return None
    state_code = _extract_state_from_dsl(dsl)
    state_range = _STATE_FIPS_RANGES.get(state_code) if state_code else None
    try:
        census_dsl = _build_census_filter_dsl(pop_filter, state_range)
    except ValueError as e:
        logger.warning('Reverse cross-index: bad population_filter (%s)', e)
        return None
    try:
        logger.info('Reverse cross-index: running census pre-filter (field=%s op=%s value=%s state=%s)', pop_filter.get('field'), pop_filter.get('operator'), pop_filter.get('value'), state_code)
        census_results = await es_service.execute_population_query(census_dsl, timeout_seconds)
    except Exception as e:
        logger.warning('Reverse cross-index: census pre-filter failed: %s', e)
        return None
    allowed_fips_list, _cap_breached = _extract_fips_for_reverse_filter(census_results)
    if not allowed_fips_list:
        logger.info('Reverse cross-index: census returned 0 FIPS matching %s %s %s; market result will be empty', pop_filter.get('field'), pop_filter.get('operator'), pop_filter.get('value'))
        from copy import deepcopy
        out = deepcopy(primary_results if isinstance(primary_results, dict) else {})
        aggs = out.get('aggregations') or {}
        for agg_name, agg_block in aggs.items():
            if isinstance(agg_block, dict) and 'buckets' in agg_block:
                agg_block['buckets'] = []
        out['_reverse_cross_index_filtered'] = True
        out['_reverse_cross_index_filter'] = pop_filter
        out['_reverse_cross_index_fips_count'] = 0
        return out
    allowed_fips = set(allowed_fips_list)
    filtered = _filter_market_buckets_by_fips(primary_results, allowed_fips, state_hint=state_code)
    filtered['_reverse_cross_index_filtered'] = True
    filtered['_reverse_cross_index_filter'] = pop_filter
    filtered['_reverse_cross_index_fips_count'] = len(allowed_fips)
    try:
        _precompute_census_derived(census_results)
        _inject_census_computed_into_market(filtered, census_results, state_hint=state_code)
    except Exception as e:
        logger.warning('Reverse cross-index _computed enrichment failed: %s', e)
    if _cap_breached:
        field = pop_filter.get('field')
        op = pop_filter.get('operator')
        val = pop_filter.get('value')
        filtered['_constraint_warning'] = f'Your {field} filter ({op} {val}) matched more than {_REVERSE_CROSS_INDEX_FIPS_CAP:,} counties, so results are limited to the first {len(allowed_fips):,} — narrow the query by state for complete coverage.'
    logger.info('Reverse cross-index: filtered market buckets to %d matching FIPS%s', len(allowed_fips), ' (CAP BREACHED — user will be warned)' if _cap_breached else '')
    return filtered
_AGG_NAME_ALIASES: dict[str, str] = {'median_dom': 'dom_median', 'median_ppa': 'ppa_median', 'median_price': 'price_median'}

def _canonicalize_metric_agg_names(es_results) -> None:
    if es_results is None or not hasattr(es_results, 'get'):
        return
    aggs = es_results.get('aggregations')
    if not isinstance(aggs, dict):
        return

    def _rewrite(node):
        if isinstance(node, dict):
            for old, new in _AGG_NAME_ALIASES.items():
                if old in node:
                    if new in node:
                        del node[old]
                    else:
                        node[new] = node.pop(old)
            for v in node.values():
                _rewrite(v)
        elif isinstance(node, list):
            for item in node:
                _rewrite(item)
    _rewrite(aggs)
import re as _re_phase910
_COMPARISON_INTENT_PATTERNS = (_re_phase910.compile('\\b(best|top|highest|lowest|rank(?:ed|ing)?|worst|cheapest|priciest|fastest|slowest|strongest|weakest|largest|biggest|smallest)\\b.{0,40}\\b(counties?|markets?|states?|parish(?:es)?|boroughs?)\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\b(most|least)\\s+(affordable|expensive|active|competitive|liquid)\\b.{0,40}\\b(counties?|markets?|states?|parish(?:es)?|boroughs?)\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\bcompare\\b.{0,40}\\b(counties?|markets?|states?|parish(?:es)?|boroughs?|across)\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\bwhich\\s+(?:counties?|parish(?:es)?|boroughs?)\\s+(have|has|are|in)\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\b(nationwide|entire country|whole country|across the (?:country|us|nation)|all (?:50 )?states|every county|anywhere in the (?:us|country))\\b', _re_phase910.IGNORECASE))
_MATRIX_MISMATCH_PATTERNS = (_re_phase910.compile('\\bfips\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\bpopulation\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\bgrowth\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\bdensity\\b', _re_phase910.IGNORECASE), _re_phase910.compile('\\bdemographics?\\b', _re_phase910.IGNORECASE))

def _should_force_comparison_matrix(message: str | None, es_results) -> bool:
    if not message:
        return False
    if not any((p.search(message) for p in _COMPARISON_INTENT_PATTERNS)):
        return False
    if any((p.search(message) for p in _MATRIX_MISMATCH_PATTERNS)):
        return False
    if es_results is None or not hasattr(es_results, 'get'):
        return False
    aggs = es_results.get('aggregations')
    if not isinstance(aggs, dict):
        return False
    for agg_value in aggs.values():
        if not isinstance(agg_value, dict):
            continue
        buckets = agg_value.get('buckets')
        if isinstance(buckets, list) and len(buckets) >= 2:
            return True
    return False

def _matrix_force_emit_lead_in(dsl: dict | None, uses_parcel_index: bool, display_cap: int | None=None) -> str:
    if uses_parcel_index:
        pfl = parcel_filter_summary(dsl)
        if pfl:
            return pfl + '\n\n'
    scope = f'top-{display_cap}' if display_cap else 'full'
    return f"Here's the {scope} county comparison — every column from the same query, no curation:\n\n"

def _matrix_force_emit_trailer(comp_matrix: str | None, uses_parcel_index: bool) -> str:
    superlative = None
    if not uses_parcel_index:
        try:
            from services.leaders_summary import multi_metric_leaders_prose
            superlative = multi_metric_leaders_prose(comp_matrix)
        except Exception as e:
            logger.warning('multi_metric_leaders_prose failed (non-fatal): %s', e)
            superlative = None
    if superlative:
        return f'\n\n{superlative} Every other figure above is pulled directly from the underlying data; nothing beyond that leader line is computed in prose. Want to drill into a specific county or narrow by acreage?'
    return '\n\nAll columns are pulled directly from the underlying data; nothing is computed in prose. Want to drill into a specific county or narrow by acreage?'

def _maybe_comparison_matrix(es_results: dict, prior_state: ConversationState, derived_metrics: dict | None=None, message: str | None=None, *, state_hint: str | None=None, primary_metric: str | None=None, key_kind: str | None=None, status_hint: str | None=None, display_cap: int | None=None, dsl: dict | None=None) -> tuple:
    existing_gate = prior_state.is_usable() and prior_state.decision_stage == DecisionStage.comparing
    forced = _should_force_comparison_matrix(message, es_results)
    if not (existing_gate or forced):
        return (None, None)
    _canonicalize_metric_agg_names(es_results)
    from services.elasticsearch import extract_terms_order_direction
    matrix = build_comparison_matrix(es_results, derived_metrics=derived_metrics, state_hint=state_hint, primary_metric=primary_metric, key_kind=key_kind, status_hint=status_hint, sort_direction=extract_terms_order_direction(dsl, primary_metric) if dsl else None, **{'max_rows': display_cap} if display_cap else {})
    if matrix is None:
        return (None, None)
    if forced and (not existing_gate):
        logger.info('Phase 9.10.1: force-fired comparison matrix on first-turn intent (decision_stage=%s, message_excerpt=%r)', getattr(prior_state, 'decision_stage', None), (message or '')[:80])
    return (matrix['markdown'], matrix.get('table_spec'))

def _chart_to_marker(chart_config: dict) -> str:
    chart_type = chart_config.get('type', 'chart')
    title = chart_config.get('title', 'Chart')
    labels = []
    try:
        data = chart_config.get('data', {})
        raw_labels = data.get('labels') or []
        if isinstance(raw_labels, list):
            labels = [str(label) for label in raw_labels[:8]]
    except Exception:
        pass
    label_preview = ', '.join(labels) if labels else ''
    if label_preview:
        return f"[Assistant rendered {chart_type} chart titled '{title}'. Categories shown: {label_preview}.]"
    return f"[Assistant rendered {chart_type} chart titled '{title}'.]"

@dataclass
class PipelineCostReport:
    classify: TokenUsage | None = None
    dsl_attempts: list[TokenUsage] = field(default_factory=list)
    formatting: TokenUsage | None = None
    total_cost_usd: float = 0.0

    def compute_total(self):
        costs = []
        if self.classify:
            costs.append(self.classify.cost_usd)
        for u in self.dsl_attempts:
            costs.append(u.cost_usd)
        if self.formatting:
            costs.append(self.formatting.cost_usd)
        self.total_cost_usd = sum(costs)
        return self.total_cost_usd

    def to_dict(self) -> dict:
        self.compute_total()
        d: dict = {}
        if self.classify:
            d['classify'] = {'input_tokens': self.classify.input_tokens, 'output_tokens': self.classify.output_tokens, 'model': self.classify.model, 'cost_usd': self.classify.cost_usd, 'cache_read_tokens': self.classify.cache_read_tokens, 'cache_write_tokens': self.classify.cache_write_tokens}
        if self.dsl_attempts:
            total_in = sum((u.input_tokens for u in self.dsl_attempts))
            total_out = sum((u.output_tokens for u in self.dsl_attempts))
            total_cost = sum((u.cost_usd for u in self.dsl_attempts))
            d['dsl_generation'] = {'input_tokens': total_in, 'output_tokens': total_out, 'model': self.dsl_attempts[0].model if self.dsl_attempts else '', 'cost_usd': total_cost, 'attempts': len(self.dsl_attempts)}
        if self.formatting:
            d['formatting'] = {'input_tokens': self.formatting.input_tokens, 'output_tokens': self.formatting.output_tokens, 'model': self.formatting.model, 'cost_usd': self.formatting.cost_usd, 'cache_read_tokens': self.formatting.cache_read_tokens, 'cache_write_tokens': self.formatting.cache_write_tokens}
        d['total_cost_usd'] = self.total_cost_usd
        return d

def fire_and_forget(coro, label: str, log_args: dict | None=None) -> None:
    try:
        task = asyncio.create_task(coro)
    except Exception as e:
        logger.warning("fire_and_forget '%s' scheduling failed: %s (args=%s)", label, e, log_args or {})
        return

    def _log_failure(t):
        if t.cancelled():
            return
        exc = t.exception()
        if exc is not None:
            logger.warning("fire_and_forget task '%s' raised: %s (args=%s)", label, exc, log_args or {})
    task.add_done_callback(_log_failure)

def _fold_branch_usage(cost_report, usage_out: dict | None) -> None:
    if usage_out and 'usage' in usage_out:
        cost_report.formatting = usage_out['usage']

async def _safe_save_turn(**kwargs) -> None:
    try:
        await history_service.save_turn(**kwargs)
    except Exception as e:
        logger.error('save_turn failed (data may be lost): session=%s intent=%s error=%s', kwargs.get('session_id', '?'), kwargs.get('intent', '?'), e, exc_info=True)

async def _record_quota_usage(user_id: int, intent: str) -> None:
    try:
        from services.quota_service import record_usage
        await record_usage(user_id=user_id, intent=intent)
    except Exception as e:
        logger.warning('_record_quota_usage failed user_id=%s intent=%s: %s', user_id, intent, e)

async def _remember_turn_in_cache(session_id: str, user_id: int | None, message: str, conversation_history: list[dict], assistant_content: str, dsl: dict | None=None) -> None:
    conversation_history.append({'role': 'user', 'content': message})
    conversation_history.append({'role': 'assistant', 'content': assistant_content, 'dsl': dsl})
    try:
        await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
    except Exception as e:
        logger.warning('Failed to update session history cache (session=%s): %s', session_id, e)

async def _safe_update_state(prior_state: ConversationState, new_exchange: list[dict], session_id: str, user_id: int | None, current_query_type: Optional[str]=None, current_market_filters: Optional[dict]=None, current_population_filter: Optional[dict]=None) -> None:
    try:
        merged = await extract_updated_state(prior_state, new_exchange, claude_service)
    except Exception as e:
        logger.warning('State extraction raised (session=%s): %s', session_id, e, exc_info=False)
        return
    if merged is None:
        logger.debug('State extractor returned None; preserving prior state')
        return
    state_updates: dict = {}
    if current_query_type is not None:
        state_updates['query_type'] = current_query_type
    if current_market_filters is not None:
        state_updates['market_filters'] = current_market_filters
    if current_population_filter is not None:
        state_updates['population_filter'] = current_population_filter
    if state_updates:
        merged = merged.model_copy(update=state_updates)
    try:
        await cache_service.set_conversation_state(session_id, merged.model_dump(mode='json'), user_id=user_id)
    except Exception as e:
        logger.warning('set_conversation_state failed (session=%s): %s', session_id, e)
_US_STATE_CODES = frozenset({'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA', 'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD', 'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ', 'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV', 'WI', 'WY', 'DC', 'PR'})

def _resolve_entities_to_fips(entities: list[str]) -> list[str]:
    if not entities:
        return []
    state_hint: str | None = None
    for e in entities:
        if isinstance(e, str) and e.strip().upper() in _US_STATE_CODES:
            state_hint = e.strip().upper()
            break
    seen: set[str] = set()
    fips_list: list[str] = []
    for e in entities:
        if not isinstance(e, str):
            continue
        if e.strip().upper() in _US_STATE_CODES:
            continue
        fips = string_to_fips(e, state_hint=state_hint)
        if fips and fips not in seen:
            seen.add(fips)
            fips_list.append(fips)
    return fips_list
_DOSSIER_DEBOUNCE_TURNS = (10, 20, 30, 50, 75, 100)

def _should_debounce_dossier(user_turn_count: int) -> bool:
    return user_turn_count in _DOSSIER_DEBOUNCE_TURNS

async def _safe_update_dossier(user_id: int, conversation_history: list[dict], session_id: str | None=None) -> None:
    try:
        from config import get_settings
        if not get_settings().dossier_enabled:
            return
        if not user_id or user_id <= 0:
            return
        from services.dossier import extraction_from_dict, load_for_user, merge_extraction_into_dossier
        prior_row = await load_for_user(user_id)
        prior_dict = {}
        if prior_row is not None:
            prior_dict = {'goals': prior_row.goals, 'sophistication': prior_row.sophistication, 'style_preference': prior_row.style_preference, 'budget_band': prior_row.budget_band, 'risk_tolerance': prior_row.risk_tolerance}
        lines: list[str] = []
        for turn in conversation_history[-12:]:
            role = turn.get('role', 'user').capitalize()
            content = (turn.get('content') or '')[:1000]
            lines.append(f'{role}: {content}')
        conversation_text = '\n'.join(lines)
        raw = await claude_service.extract_dossier_update(prior_dossier=prior_dict, conversation_text=conversation_text)
        extraction = extraction_from_dict(raw)
        if extraction is None:
            return
        await merge_extraction_into_dossier(user_id, extraction, session_id=session_id)
    except Exception as e:
        logger.warning('_safe_update_dossier failed (user=%s): %s', user_id, e)

async def _record_market_interests(user_id: int | None, entities: list[str]) -> None:
    if not user_id or not entities:
        return
    try:
        fips_list = _resolve_entities_to_fips(entities)
        if fips_list:
            await _snapshot_record_interests(user_id, fips_list)
    except Exception as e:
        logger.warning('_record_market_interests failed (user=%s): %s', user_id, e)

class PipelineService:

    @staticmethod
    def _persist_error(user: WPUser | None, session_id: str, message: str, error_type: str, error_detail: str, elapsed: float, assistant_message: str='', cost_report: dict | None=None) -> None:
        if user:
            asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=assistant_message, intent=None, latency_ms=int(elapsed * 1000), error_type=error_type, error_detail=error_detail, source='stream', cost_report=cost_report, cost_usd=(cost_report or {}).get('total_cost_usd')))

    async def _run_drill_down_branch(self, *, drill_down, message: str, session_id: str, user, user_id: int | None, conversation_history: list) -> list[dict] | None:
        from services import fips_lookup
        fips: str | None = None
        raw_fips = getattr(drill_down, 'fips', None)
        if raw_fips:
            candidate = str(raw_fips).strip().zfill(5)
            if fips_lookup.fips_to_county_name_strict(candidate):
                fips = candidate
        if fips is None:
            county = (getattr(drill_down, 'county', None) or '').strip()
            state = (getattr(drill_down, 'state', None) or '').strip() or None
            if county:
                if ', ' in county and state is None:
                    county, state = county.rsplit(', ', 1)
                fips = fips_lookup.string_to_fips(county, state)
        if not fips:
            logger.info('W5 drill-down: unresolvable target — falling through')
            return None
        county_label = fips_lookup.fips_to_county_name_strict(fips) or fips
        dsl = _build_market_followup_dsl(fips_list=[fips], metrics_mentioned=['dom', 'ppa', 'price', 'mos', 'str', 'ar'], period_days=180)
        try:
            _filters = dsl['query']['bool']['filter']
            for _i, _cl in enumerate(_filters):
                if isinstance(_cl, dict) and _cl.get('terms', {}).get('fips') == [fips]:
                    _filters[_i] = {'term': {'fips': fips}}
                    break
        except (KeyError, TypeError):
            pass
        results = await es_service.execute_query(dsl)
        _aggs = (results or {}).get('aggregations') or {}
        _bkts = (_aggs.get('by_county') or {}).get('buckets') or []
        if isinstance(_bkts, list) and len(_bkts) == 1 and isinstance(_bkts[0], dict):
            results = dict(results)
            results['aggregations'] = {k: v for k, v in _bkts[0].items() if isinstance(v, dict)}
        derived = compute_derived_metrics(dsl, results)
        snapshot = _maybe_build_single_county_snapshot(classification=None, dsl=dsl, results=results, derived=derived, price_trend=False)
        if not snapshot:
            logger.info('W5 drill-down: thin county %s — falling through', county_label)
            return None
        query_id = uuid.uuid4().hex
        try:
            await dsl_cache_service.set(query_id, dsl, results)
        except Exception as e:
            logger.warning('W5 dsl_cache.set failed (non-fatal): %s', e)
        metadata_event = _build_query_metadata_event(query_id, results, dsl=dsl)
        if metadata_event is not None:
            metadata_event.update({'expandable': False, 'shown': 0, 'total': None, 'table_kind': 'none'})
        await _remember_turn_in_cache(session_id, user_id, message, conversation_history, snapshot)
        try:
            prior_dict = await cache_service.get_conversation_state(session_id, user_id=user_id)
            state_dict = dict(prior_dict or {})
            entities = list(state_dict.get('entities_discussed') or [])
            if county_label not in entities:
                entities.append(county_label)
            state_dict['entities_discussed'] = entities[-10:]
            state_dict['query_type'] = 'county_aggregate'
            await cache_service.set_conversation_state(session_id, state_dict, user_id=user_id)
        except Exception as e:
            logger.warning('W5 state write failed (non-fatal): %s', e)
        logger.info('W5 drill-down served: %s (fips=%s)', county_label, fips)
        events: list[dict] = [{'type': 'querying', 'content': ''}]
        if metadata_event is not None:
            events.append({'type': 'metadata', 'content': json.dumps(metadata_event)})
        events.append({'type': 'message', 'content': snapshot, 'refund': True})
        events.append({'type': 'done', 'content': ''})
        return events

    async def process_message(self, message: str, session_id: str, client_ip: str | None=None, user: WPUser | None=None, context_parcel=None, chip_intent: str | None=None, refine: dict | None=None, drill_down=None) -> AsyncGenerator[dict, None]:
        settings = get_settings()
        session_check = security_service.validate_session_id(session_id)
        if session_check.blocked:
            yield {'type': 'error', 'content': 'Invalid session. Please refresh the page.'}
            return
        security_service.reset_output_buffer()
        rate_check = security_service.check_rate_limit(session_id, settings.rate_limit_per_minute, settings.rate_limit_per_hour, client_ip=client_ip)
        if rate_check.blocked:
            yield {'type': 'error', 'code': 'rate_limited', 'content': "You're sending requests too quickly. Please wait a moment."}
            return
        validation = security_service.validate_input(message, settings.max_query_length)
        if validation.blocked:
            security_service.log_blocked_attempt(session_id, message, validation.reason)
            yield {'type': 'error', 'code': 'invalid_input', 'content': security_user_block_message(validation.reason, settings.max_query_length)}
            return
        budget_check = security_service.check_cost_budget(session_id, settings.cost_budget_per_session_usd)
        if budget_check.blocked:
            spent = security_service.session_cost_24h(session_id)
            logger.warning('Cost budget exceeded: session=%s spent_24h=$%.2f cap=$%.2f', session_id, spent, settings.cost_budget_per_session_usd)
            yield {'type': 'error', 'code': 'budget_exhausted', 'content': "You've reached today's usage limit for this session. Please try again tomorrow, or reach out to Market Intelligence support if you need a higher cap."}
            return
        pipeline_start = time.time()
        cost_report = PipelineCostReport()
        logger.info('Pipeline: yielding thinking event')
        yield {'type': 'thinking', 'content': ''}
        user_id = user.id if user else None
        conversation_history = await cache_service.get_session_history(session_id, user_id=user_id)
        from services import chart_suppression as _chart_supp
        _chart_cmd_msg = await _chart_supp.handle_chart_command(history_service, user_id, message)
        if _chart_cmd_msg:
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, _chart_cmd_msg)
            yield {'type': 'message', 'content': _chart_cmd_msg}
            yield {'type': 'done', 'content': ''}
            return
        if not conversation_history and user_id and (user_id > 0):
            rehydrated = await history_service.rehydrate_session_history(session_id, user_id)
            if rehydrated:
                conversation_history = rehydrated
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
                logger.info('Phase 7P session rehydrate: session=%s user=%s — loaded %d turns from DB after cache miss', session_id, user_id, len(conversation_history))
        prior_state_dict = await cache_service.get_conversation_state(session_id, user_id=user_id)
        prior_state = state_from_dict(prior_state_dict)
        effective_user_state: dict = {}
        if user and user.id is not None and (user.id >= 0):
            try:
                effective_user_state = await history_service.get_effective_user_state(user.id)
            except Exception as e:
                logger.warning('Failed to load effective user state: %s', e)
        _has_structured_ctx = context_parcel is not None or drill_down is not None or refine is not None
        _had_prior_history = bool(conversation_history)
        if not _had_prior_history and (not effective_user_state) and (not _has_structured_ctx):
            _r5_hit = await cache_service.get_query_cache(message)
            if _r5_hit:
                _r5_meta = _r5_hit.get('metadata')
                if isinstance(_r5_meta, dict):
                    yield {'type': 'metadata', 'content': json.dumps(_r5_meta)}
                yield {'type': 'message', 'content': _r5_hit['response']}
                _r5_charts = _r5_hit.get('charts') or []
                if _r5_charts and (not await _chart_supp.charts_suppressed(history_service, user_id, message)):
                    for _c in _r5_charts:
                        if isinstance(_c, dict):
                            yield {'type': 'chart', 'content': json.dumps(_c)}
                _r5_rf = _r5_hit.get('refinements')
                if isinstance(_r5_rf, list) and _r5_rf:
                    yield {'type': 'refinements', 'content': json.dumps(_r5_rf)}
                _r5_fu = _r5_hit.get('followups')
                if isinstance(_r5_fu, list) and _r5_fu:
                    yield {'type': 'followups', 'content': json.dumps(_r5_fu)}
                    await _append_chips_ledger(session_id, user_id, _r5_fu)
                yield {'type': 'done', 'content': ''}
                await _remember_turn_in_cache(session_id, user_id, message, conversation_history, _r5_hit['response'], dsl=_r5_hit.get('dsl') if isinstance(_r5_hit.get('dsl'), dict) else None)
                _r5_mf = _r5_hit.get('market_filters')
                if isinstance(_r5_mf, dict) and _r5_mf:
                    try:
                        _r5_state = dict(await cache_service.get_conversation_state(session_id, user_id=user_id) or {})
                        _r5_state['market_filters'] = _r5_mf
                        await cache_service.set_conversation_state(session_id, _r5_state, user_id=user_id)
                    except Exception as e:
                        logger.warning('R5 HIT state write failed (non-fatal): %s', e)
                return
        if user_id is not None and await cache_service.check_and_clear_prefs_dirty(user_id):
            cleaned: list[dict] = []
            i = 0
            stripped_any = False
            while i < len(conversation_history):
                msg = conversation_history[i]
                nxt = conversation_history[i + 1] if i + 1 < len(conversation_history) else None
                is_preamble_pair = isinstance(msg, dict) and msg.get('role') == 'user' and isinstance(nxt, dict) and (nxt.get('role') == 'assistant') and (nxt.get('content') == "Understood, I'll keep your preferences in mind.")
                if is_preamble_pair:
                    stripped_any = True
                    i += 2
                else:
                    cleaned.append(msg)
                    i += 1
            conversation_history = cleaned
            if stripped_any and session_id:
                try:
                    await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
                except Exception as e:
                    logger.warning('Phase 45d: persisting cleaned history after prefs dirty failed (non-fatal): %s', e)
        if effective_user_state:
            pref_summary = self._format_effective_state(effective_user_state, purpose='dsl')
            if pref_summary and (not conversation_history or conversation_history[0].get('content') != pref_summary):
                conversation_history.insert(0, {'role': 'user', 'content': pref_summary})
                conversation_history.insert(1, {'role': 'assistant', 'content': "Understood, I'll keep your preferences in mind."})
        if context_parcel is not None and len(conversation_history) <= 2:
            parcel_parts = [p for p in [context_parcel.apn, context_parcel.address, f'{context_parcel.county} county' if context_parcel.county else None, context_parcel.state] if p]
            parcel_label = ', '.join(parcel_parts) or 'the selected parcel'
            conversation_history.append({'role': 'user', 'content': f'I have parcel {parcel_label} selected on the map.'})
            conversation_history.append({'role': 'assistant', 'content': f'I can see you have {parcel_label} selected. How can I help with this property?'})
        from services.scope_inheritance import augment_with_inherited_scope, augment_with_substate_region, build_region_directive
        from services.fips_lookup import resolve_county_city_answer, resolve_state_answer
        _st_answer = resolve_state_answer(message, conversation_history)
        if _st_answer:
            logger.info('State ask answered: %r -> %r', message, _st_answer)
            message = _st_answer
        _cc_answer = resolve_county_city_answer(message, conversation_history)
        if _cc_answer:
            logger.info('County/city ask answered: %r -> %r', message, _cc_answer)
            message = _cc_answer
        augmented_message = augment_with_inherited_scope(message, conversation_history)
        _region_directive = build_region_directive(augmented_message)
        augmented_message = augment_with_substate_region(augmented_message)
        if augmented_message != message:
            logger.info('Phase 7O+9.25 augmentation: augmented user message (%d → %d chars)', len(message), len(augmented_message))
        if drill_down is not None and settings.drill_down_enabled:
            _w5_events = None
            try:
                _w5_events = await self._run_drill_down_branch(drill_down=drill_down, message=message, session_id=session_id, user=user, user_id=user_id, conversation_history=conversation_history)
            except Exception as e:
                logger.warning('W5 drill-down branch failed — normal turn: %s', e)
                _w5_events = None
            if _w5_events is not None:
                for _ev in _w5_events:
                    yield _ev
                return
        _chip_cls = _chip_skip_classification(message, augmented_message, chip_intent)
        if _chip_cls is not None:
            classification = _chip_cls
            classify_usage = TokenUsage(0, 0, model='skip:chip_intent')
            logger.info('Pipeline: WS3-L2 chip skip — intent=answerable (no Haiku classify)')
        else:
            logger.info('Pipeline: calling classify_intent')
            classification, classify_usage = await claude_service.classify_intent(augmented_message, conversation_history=conversation_history, user_preferences=effective_user_state or None)
        cost_report.classify = classify_usage
        if classify_usage and getattr(classify_usage, 'cost_usd', None) is not None:
            security_service.record_cost(session_id, classify_usage.cost_usd)
        _ws6a_scope_changed = detect_location_change(prior_assistant_dsl(conversation_history), message) is not None
        _market_filters = _resolve_turn_market_filters(message=message, prior_market_filters=getattr(prior_state, 'market_filters', None) if prior_state else None, current_market_filters=classification.get('market_filters') if isinstance(classification, dict) else None, classification=classification, scope_changed=_ws6a_scope_changed)
        _w3_refined = _apply_refine_directive(refine, getattr(prior_state, 'market_filters', None) if prior_state else None, classification)
        if _w3_refined is not None:
            _market_filters = _w3_refined
            if classification.get('intent') != 'answerable':
                logger.info('T0.9 refine floor: intent %r -> answerable (structured refine present)', classification.get('intent'))
                classification['intent'] = 'answerable'
        logger.info('Pipeline: classification result: %s', classification)
        intent = classification.get('intent', 'answerable')
        if intent == 'guided' and conversation_history:
            prior_user_turns = sum((1 for h in conversation_history if h['role'] == 'user'))
            if prior_user_turns >= 2:
                logger.info('Pipeline: graduating guided → answerable after %d prior user turns', prior_user_turns)
                intent = 'answerable'
        if intent == 'ambiguous' and conversation_history:
            if is_location_name_gate_ambiguity(classification):
                logger.info('Pipeline: NOT graduating ambiguous → answerable — %s is a deterministic location-name gate; always ask regardless of prior turn count', (classification.get('reason') or '').split(':', 1)[0])
            else:
                prior_user_turns = sum((1 for h in conversation_history if h['role'] == 'user'))
                if prior_user_turns >= 2:
                    logger.info('Pipeline: graduating ambiguous → answerable after %d prior user turns', prior_user_turns)
                    intent = 'answerable'
        if intent == 'ambiguous' and prior_state and getattr(prior_state, 'market_filters', None) and _is_continuation_intent(message) and (not is_location_name_gate_ambiguity(classification)):
            logger.info('Phase 31: graduating ambiguous → answerable — prior_state has market_filters AND continuation cue. prior_keys=%s', sorted((prior_state.market_filters or {}).keys()))
            intent = 'answerable'
        if _is_chart_recall_followup(message, conversation_history):
            logger.info('Pipeline: chart-recall follow-up → chart_recall (no-ES recap)')
            intent = 'chart_recall'
        if intent == 'comp_search':
            comp_anchor = classification.get('comp_anchor') or {}
            has_anchor = isinstance(comp_anchor, dict) and (comp_anchor.get('lat') is not None and comp_anchor.get('lon') is not None or comp_anchor.get('apn') or comp_anchor.get('address'))
            if not has_anchor:
                from services.geo_resolve import detect_place_collision as _dpc_stream
                _anchor_collision = _dpc_stream(_resolve_anchor_county(message, comp_anchor), _resolve_anchor_state(message, comp_anchor), message=message)
                if _anchor_collision is not None:
                    logger.info('Phase 14.8.1: comp_search collision (%s vs %s) — NOT downgrading, letting _run_comp_search ask', _anchor_collision['county_fips'], _anchor_collision['city_fips'])
                else:
                    logger.info('Phase 14.8.1: downgrading comp_search → answerable (no resolvable anchor in comp_anchor=%s)', comp_anchor)
                    intent = 'answerable'
            elif _is_value_explanation_followup(message):
                logger.info('batch-4 #6: downgrading comp_search → answerable (value-explanation follow-up, no fresh anchor in message; comp_anchor=%s)', comp_anchor)
                intent = 'answerable'
        if intent == 'out_of_scope':
            logger.info('Pipeline: out_of_scope, yielding message')
            _property_lookup_signals = ('parcel', 'property card', 'deed', 'tax record', 'ownership', 'owner history', 'owner name', 'assessor', 'apn', 'property id')
            msg_lower = (message or '').lower()
            if any((sig in msg_lower for sig in _property_lookup_signals)):
                content = "For individual parcel info (ownership, deed history, tax records, boundaries), head to the **map search tab → list-building feature**. That's where Market Intelligence exposes the full **157M-parcel US dataset** and lets you export custom lists. I'm best for market-level research (counties, states, DOM, STR, PPA comparisons) — parcel-level data lives over there."
            else:
                content = 'I can only answer questions about Market Intelligence market research data — things like prices, acreage, days on market, and market activity by county or zip.'
            yield {'type': 'message', 'content': content}
            yield {'type': 'done', 'content': ''}
            return
        if intent == 'ambiguous':
            clarifying = classification.get('targeted_question') or classification.get('clarifying_question') or 'Could you be more specific?'
            logger.info('Pipeline: ambiguous, yielding clarify (source=%s): %s', 'targeted' if classification.get('targeted_question') else 'generic', clarifying)
            yield {'type': 'clarify', 'content': clarifying}
            yield {'type': 'done', 'content': ''}
            conversation_history.append({'role': 'user', 'content': message})
            conversation_history.append({'role': 'assistant', 'content': clarifying})
            await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=clarifying, intent='ambiguous', latency_ms=int((time.time() - pipeline_start) * 1000), source='stream', cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
            return
        if intent == 'guided':
            logger.info('Pipeline: guided, streaming discovery response')
            yield {'type': 'thinking', 'content': ''}
            full_response = ''
            _guided_usage: dict = {}
            try:
                async for token in claude_service.stream_guided_response(message, conversation_history, usage_out=_guided_usage):
                    if security_service.scan_output(token):
                        continue
                    yield {'type': 'token', 'content': token}
                    full_response += token
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                logger.error('API error during guided response: %s', e)
                if not full_response:
                    yield {'type': 'message', 'content': "I'm having trouble right now. Please try again in a moment.", 'refund': True}
            _pre_validators = full_response
            full_response = _run_proseonly_validators(full_response, 'guided')
            if (_vdelta := _validator_delta(_pre_validators, full_response)):
                yield {'type': 'token', 'content': _vdelta}
            yield {'type': 'done', 'content': ''}
            conversation_history.append({'role': 'user', 'content': message})
            conversation_history.append({'role': 'assistant', 'content': full_response})
            await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                elapsed = time.time() - pipeline_start
                _fold_branch_usage(cost_report, _guided_usage)
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent='guided', latency_ms=int(elapsed * 1000), source='stream', cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
            return
        if intent == 'chart_recall':
            logger.info('Pipeline: chart_recall, streaming no-ES recap from history')
            yield {'type': 'thinking', 'content': ''}
            full_response = ''
            _recall_usage: dict = {}
            try:
                async for token in claude_service.stream_chart_recall_response(message, conversation_history, usage_out=_recall_usage):
                    if security_service.scan_output(token):
                        continue
                    yield {'type': 'token', 'content': token}
                    full_response += token
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                logger.error('API error during chart-recall response: %s', e)
                if not full_response:
                    yield {'type': 'message', 'content': "I'm having trouble right now. Please try again in a moment.", 'refund': True}
            _pre_validators = full_response
            full_response = _run_proseonly_validators(full_response, 'chart_recall')
            if (_vdelta := _validator_delta(_pre_validators, full_response)):
                yield {'type': 'token', 'content': _vdelta}
            yield {'type': 'done', 'content': ''}
            if full_response:
                conversation_history.append({'role': 'user', 'content': message})
                conversation_history.append({'role': 'assistant', 'content': full_response})
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                elapsed = time.time() - pipeline_start
                _fold_branch_usage(cost_report, _recall_usage)
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent='chart_recall', latency_ms=int(elapsed * 1000), source='stream', cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
            return
        if intent == 'educational':
            logger.info('Pipeline: educational, streaming conversational response')
            yield {'type': 'thinking', 'content': ''}
            full_response = ''
            _edu_usage: dict = {}
            try:
                async for token in claude_service.stream_educational_response(message, conversation_history, usage_out=_edu_usage):
                    if security_service.scan_output(token):
                        continue
                    yield {'type': 'token', 'content': token}
                    full_response += token
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                logger.error('API error during educational response: %s', e)
                if not full_response:
                    yield {'type': 'message', 'content': "I'm having trouble right now. Please try again in a moment.", 'refund': True}
            _pre_validators = full_response
            full_response = _run_proseonly_validators(full_response, 'educational')
            if (_vdelta := _validator_delta(_pre_validators, full_response)):
                yield {'type': 'token', 'content': _vdelta}
            try:
                _edu_fu = await _followups_event(message, classification, None, None, response_text=full_response, conversation_history=conversation_history, ledger=await _get_chips_ledger(session_id, user_id))
                if _edu_fu:
                    yield _edu_fu
                    await _append_chips_ledger(session_id, user_id, json.loads(_edu_fu['content']))
            except Exception as _e:
                logger.debug('educational followups skipped: %s', _e)
            yield {'type': 'done', 'content': ''}
            conversation_history.append({'role': 'user', 'content': message})
            conversation_history.append({'role': 'assistant', 'content': full_response})
            await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                elapsed = time.time() - pipeline_start
                _fold_branch_usage(cost_report, _edu_usage)
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent='educational', latency_ms=int(elapsed * 1000), source='stream', cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
            return
        if intent == 'comp_search':
            logger.info('Pipeline: comp_search branch')
            if user and user.id > 0:
                quota_err = await _check_quota_gate(user.id, 'comp_search')
                if quota_err:
                    yield {'type': 'message', 'content': quota_err, 'refund': True}
                    yield {'type': 'done', 'content': ''}
                    return
            yield {'type': 'querying', 'content': ''}
            full_response = ''
            _comp_usage: dict = {}
            async for ev in _run_comp_search(message=message, classification=classification, conversation_history=conversation_history, usage_out=_comp_usage):
                if isinstance(ev, dict):
                    if ev.get('type') == 'comp_metadata':
                        yield {'type': 'metadata', 'content': json.dumps(ev['content'])}
                    continue
                token = ev
                if security_service.scan_output(token):
                    continue
                yield {'type': 'token', 'content': token}
                full_response += token
            _pre_validators = full_response
            full_response = _run_proseonly_validators(full_response, 'comp_search')
            if (_vdelta := _validator_delta(_pre_validators, full_response)):
                yield {'type': 'token', 'content': _vdelta}
            _fu_ev = await _followups_event(message, classification, market_filters=_market_filters, response_text=full_response, conversation_history=conversation_history, ledger=await _get_chips_ledger(session_id, user_id))
            if _fu_ev:
                yield _fu_ev
                try:
                    await _append_chips_ledger(session_id, user_id, json.loads(_fu_ev['content']))
                except Exception:
                    pass
            yield {'type': 'done', 'content': ''}
            conversation_history.append({'role': 'user', 'content': message})
            conversation_history.append({'role': 'assistant', 'content': full_response})
            await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                elapsed = time.time() - pipeline_start
                _fold_branch_usage(cost_report, _comp_usage)
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent='comp_search', latency_ms=int(elapsed * 1000), source='stream', cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
                if user.id > 0:
                    asyncio.create_task(_record_quota_usage(user.id, 'comp_search'))
            return
        if intent == 'property_report':
            logger.info('Pipeline: property_report branch')
            if user and user.id > 0:
                quota_err = await _check_quota_gate(user.id, 'property_report')
                if quota_err:
                    yield {'type': 'message', 'content': quota_err, 'refund': True}
                    yield {'type': 'done', 'content': ''}
                    return
            yield {'type': 'querying', 'content': ''}
            full_response = ''
            _report_usage: dict = {}
            async for token in _run_property_report(message=message, classification=classification, usage_out=_report_usage):
                if security_service.scan_output(token):
                    continue
                yield {'type': 'token', 'content': token}
                full_response += token
            _pre_validators = full_response
            full_response = _run_proseonly_validators(full_response, 'property_report')
            if (_vdelta := _validator_delta(_pre_validators, full_response)):
                yield {'type': 'token', 'content': _vdelta}
            _fu_ev = await _followups_event(message, classification, market_filters=_market_filters, response_text=full_response, conversation_history=conversation_history, ledger=await _get_chips_ledger(session_id, user_id))
            if _fu_ev:
                yield _fu_ev
                try:
                    await _append_chips_ledger(session_id, user_id, json.loads(_fu_ev['content']))
                except Exception:
                    pass
            yield {'type': 'done', 'content': ''}
            conversation_history.append({'role': 'user', 'content': message})
            conversation_history.append({'role': 'assistant', 'content': full_response})
            await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                elapsed = time.time() - pipeline_start
                _fold_branch_usage(cost_report, _report_usage)
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent='property_report', latency_ms=int(elapsed * 1000), source='stream', cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
                if user.id > 0:
                    asyncio.create_task(_record_quota_usage(user.id, 'property_report'))
            return
        if intent == 'realtor_search':
            logger.info('Pipeline: realtor_search branch')
            yield {'type': 'querying', 'content': ''}
            full_response = ''
            async for token in _run_realtor_search(message=message, classification=classification):
                if security_service.scan_output(token):
                    continue
                yield {'type': 'token', 'content': token}
                full_response += token
            _fu_ev = await _followups_event(message, classification, market_filters=_market_filters, response_text=full_response, conversation_history=conversation_history, ledger=await _get_chips_ledger(session_id, user_id))
            if _fu_ev:
                yield _fu_ev
                try:
                    await _append_chips_ledger(session_id, user_id, json.loads(_fu_ev['content']))
                except Exception:
                    pass
            yield {'type': 'done', 'content': ''}
            conversation_history.append({'role': 'user', 'content': message})
            conversation_history.append({'role': 'assistant', 'content': full_response})
            await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                elapsed = time.time() - pipeline_start
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent='realtor_search', latency_ms=int(elapsed * 1000), source='stream', cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
            return
        yield {'type': 'querying', 'content': ''}
        try:
            _ws6a_scope_changed = detect_location_change(prior_assistant_dsl(conversation_history), message) is not None
            _market_filters = _resolve_turn_market_filters(message=message, prior_market_filters=getattr(prior_state, 'market_filters', None) if prior_state else None, current_market_filters=classification.get('market_filters') if isinstance(classification, dict) else None, classification=classification, scope_changed=_ws6a_scope_changed)
            _w3_refined = _apply_refine_directive(refine, getattr(prior_state, 'market_filters', None) if prior_state else None, classification)
            if _w3_refined is not None:
                _market_filters = _w3_refined
            _scope_directive: str | None = _region_directive
            _switched_from_state: str | None = None
            _dsl_history = conversation_history
            if _region_directive:
                logger.info('B1 region scope: routing sub-state directive via the trusted channel (session=%s)', session_id)
            _prior_dsl_scope = prior_assistant_dsl(conversation_history)
            _new_state = detect_location_change(_prior_dsl_scope, message)
            if _new_state:
                _prior_state_code = extract_dsl_state(_prior_dsl_scope)
                _switched_from_state = _prior_state_code
                if not _scope_directive:
                    _scope_directive = build_scope_directive(_new_state)
                _dsl_history = drop_prior_state_turns(conversation_history, _prior_state_code)
                logger.info('Context-bleed fix: user switched %s -> %s; re-scoping DSL (session=%s)', _prior_state_code, _new_state, session_id)
            if augmented_message == message:
                if _new_state:
                    pass
                else:
                    from services.scope_inheritance import build_inheritance_directive
                    _scope_directive = build_inheritance_directive(_prior_dsl_scope, message)
                    if _scope_directive:
                        logger.info('V1 state inheritance: stateless county continuation; anchoring DSL to prior state (session=%s)', session_id)
            _parcel_inv = bool(classification.get('parcel_inventory')) if isinstance(classification, dict) else False
            if _parcel_inv:
                _rsn = classification.get('reason') or '' if isinstance(classification, dict) else ''
                logger.info('routing → PARCEL RECORDS (main_data_index): parcel_inventory=true [reason=%s] (session=%s)', _rsn[:160], session_id)
            _price_trend = bool(classification.get('price_trend')) if isinstance(classification, dict) else False
            _population_query = bool(classification.get('population_query')) if isinstance(classification, dict) else False
            _listing_shape = bool(classification.get('listing_shape')) if isinstance(classification, dict) else False
            dsl, error_msg, dsl_usages, dsl_fail_detail = await self._generate_with_correction(augmented_message, _dsl_history, market_filters=_market_filters, scope_directive=_scope_directive, parcel_inventory=_parcel_inv, price_trend=_price_trend, population_query=_population_query, listing_shape=_listing_shape)
            cost_report.dsl_attempts = dsl_usages
            for _u in dsl_usages or []:
                if _u and getattr(_u, 'cost_usd', None) is not None:
                    security_service.record_cost(session_id, _u.cost_usd)
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            logger.error('API error during DSL generation: %s', e)
            self._persist_error(user, session_id, message, 'api_error', str(e), time.time() - pipeline_start, cost_report=cost_report.to_dict())
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, '[pipeline error: api_error during DSL generation]')
            yield {'type': 'message', 'content': _api_error_message(e), 'refund': True}
            yield {'type': 'done', 'content': ''}
            return
        if dsl is None or error_msg:
            error_msg = error_msg or "I couldn't turn that into a valid search. Try rephrasing, or narrow it to one state and one or two conditions at a time."
            self._persist_error(user, session_id, message, 'dsl_error', dsl_fail_detail or error_msg, time.time() - pipeline_start, assistant_message=error_msg, cost_report=cost_report.to_dict())
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, f'[pipeline error: dsl_error — {error_msg[:200]}]')
            yield {'type': 'message', 'content': error_msg, 'refund': True}
            yield {'type': 'done', 'content': ''}
            return
        if dsl:
            logger.info('Generated DSL: %s', json.dumps(dsl, default=str)[:2000])
        _nonexistent_msg = ElasticsearchService.detect_nonexistent_county(dsl)
        if _nonexistent_msg:
            logger.info('F8a: declining nonexistent-county query: %s', _nonexistent_msg[:120])
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, _nonexistent_msg)
            yield {'type': 'message', 'content': _nonexistent_msg}
            yield {'type': 'done', 'content': ''}
            return
        uses_pop_index = es_service.dsl_targets_population_index(dsl)
        _parcel_intent = bool(classification.get('parcel_inventory')) if isinstance(classification, dict) else False
        uses_parcel_index = not uses_pop_index and es_service.dsl_targets_parcel_index(dsl, _parcel_intent)
        if uses_parcel_index:
            dsl = es_service.ensure_parcel_min_doc_count(dsl, message)
            dsl = es_service.rewrite_parcel_acreage_field(dsl)
        from services import region_scope as _region_scope
        if uses_parcel_index:
            dsl = _region_scope.apply_region_scope(dsl, message)
        elif uses_pop_index:
            dsl = _region_scope.apply_region_scope(dsl, message, fips_field='fips', fips_as_int=True)
        else:
            dsl = _region_scope.apply_region_scope(dsl, message, state_field='state', county_field='county_name')
        dsl = es_service.ensure_dom_excludes_zero_sentinel(dsl)

        async def _execute_routed(_dsl: dict):
            if uses_pop_index:
                logger.info('Pipeline: routing to census_population index')
                return await es_service.execute_population_query(_dsl, settings.request_timeout_seconds)
            if uses_parcel_index:
                logger.info('Pipeline: routing to main_data_index (parcel inventory, #3)')
                return await es_service.execute_main_data_index_query(_dsl, settings.request_timeout_seconds)
            _primary_dsl, _rollup_dsl = ElasticsearchService.split_listing_rollup_dsl(_dsl)
            _res = await es_service.execute_query(_primary_dsl, settings.request_timeout_seconds)
            if _rollup_dsl is not None:
                try:
                    _rollup_res = await es_service.execute_query(_rollup_dsl, settings.request_timeout_seconds)
                    if isinstance(_res, dict) and isinstance(_rollup_res, dict):
                        _res['_county_rollup'] = _rollup_res.get('aggregations') or {}
                        logger.info('A1 hybrid split: primary=%d hits, rollup aggs=%s', len((_res.get('hits') or {}).get('hits') or []), list((_res['_county_rollup'] or {}).keys()))
                except Exception as _e:
                    logger.info('A1 rollup query failed (degrading): %s', _e)
            _zip_fb = await _maybe_zip_level_fallback(_dsl, _res, es_service, timeout_seconds=settings.request_timeout_seconds)
            return _zip_fb if _zip_fb is not None else _res
        try:
            from services.census_primary_guard import CENSUS_PRIMARY_DIRECTIVE, dsl_has_census_side, needs_census_primary_retry
            _mm = classification.get('metrics_mentioned') if isinstance(classification, dict) else None
            if needs_census_primary_retry(message, _mm, dsl):
                logger.info('census-primary guard: density filter missing from DSL — regenerating')
                _cpdsl, _cperr, _cpusages, _ = await self._generate_with_correction(augmented_message, conversation_history, market_filters=_market_filters, seed_error=CENSUS_PRIMARY_DIRECTIVE, parcel_inventory=_parcel_inv, price_trend=_price_trend, listing_shape=_listing_shape)
                cost_report.dsl_attempts = (cost_report.dsl_attempts or []) + (_cpusages or [])
                for _u in _cpusages or []:
                    if _u and getattr(_u, 'cost_usd', None) is not None:
                        security_service.record_cost(session_id, _u.cost_usd)
                if _cpdsl is not None and (not _cperr) and dsl_has_census_side(_cpdsl):
                    dsl = _cpdsl
                    uses_pop_index = es_service.dsl_targets_population_index(dsl)
                    logger.info('census-primary guard: regenerated DSL carries the density filter (uses_pop_index recomputed -> %s)', uses_pop_index)
                else:
                    logger.info('census-primary guard: retry did not produce a census DSL — keeping the original')
        except Exception as _cpexc:
            logger.warning('census-primary guard failed (non-fatal): %s', _cpexc)
        try:
            results = await _execute_routed(dsl)
        except ElasticsearchCircuitOpen as e:
            logger.warning('ES circuit open, failing fast: %s', e)
            self._persist_error(user, session_id, message, 'es_circuit_open', str(e), time.time() - pipeline_start, cost_report=cost_report.to_dict())
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, '[pipeline error: es_circuit_open]')
            yield {'type': 'message', 'content': 'The property data service is temporarily unavailable. Please try again in about a minute.', 'refund': True}
            yield {'type': 'done', 'content': ''}
            return
        except Exception as e:
            if ElasticsearchService.is_aggregation_parse_error(e):
                logger.info('F1: ES parse-400 — regenerating DSL with server error as hint: %s', str(e)[:200])
                try:
                    _rdsl, _rerr, _rusages, _ = await self._generate_with_correction(augmented_message, conversation_history, market_filters=_market_filters, seed_error=str(e), parcel_inventory=_parcel_inv, price_trend=_price_trend, listing_shape=_listing_shape)
                    cost_report.dsl_attempts = (cost_report.dsl_attempts or []) + (_rusages or [])
                    for _u in _rusages or []:
                        if _u and getattr(_u, 'cost_usd', None) is not None:
                            security_service.record_cost(session_id, _u.cost_usd)
                except Exception as _rexc:
                    logger.warning('F1 regeneration raised: %s', _rexc)
                    _rdsl, _rerr = (None, str(_rexc))
                if _rdsl is not None and (not _rerr):
                    try:
                        results = await _execute_routed(_rdsl)
                        dsl = _rdsl
                        e = None
                        logger.info('F1: regenerated DSL executed cleanly after parse-400')
                    except Exception as _e2:
                        e = _e2
            if e is not None and ElasticsearchService.is_query_too_complex_error(e):
                logger.info('Fix B+: ES too-complex (search_phase_execution) — regenerating a simpler DSL: %s', str(e)[:200])
                _simplify_hint = "The previous query was too complex for the database to run in one pass (search_phase_execution_exception). Rebuild it SIMPLER while keeping the user's core intent: drop one secondary sub-aggregation or filter, reduce aggregation nesting, or narrow the geography to fewer counties."
                try:
                    _cdsl, _cerr, _cusages, _ = await self._generate_with_correction(augmented_message, conversation_history, market_filters=_market_filters, seed_error=_simplify_hint, parcel_inventory=_parcel_inv, price_trend=_price_trend, listing_shape=_listing_shape)
                    cost_report.dsl_attempts = (cost_report.dsl_attempts or []) + (_cusages or [])
                    for _u in _cusages or []:
                        if _u and getattr(_u, 'cost_usd', None) is not None:
                            security_service.record_cost(session_id, _u.cost_usd)
                except Exception as _cexc:
                    logger.warning('Fix B+ regeneration raised: %s', _cexc)
                    _cdsl, _cerr = (None, str(_cexc))
                if _cdsl is not None and (not _cerr):
                    try:
                        results = await _execute_routed(_cdsl)
                        dsl = _cdsl
                        e = None
                        logger.info('Fix B+: simpler DSL executed cleanly after too-complex')
                    except Exception as _e3:
                        e = _e3
            if e is not None and ElasticsearchService.is_transient_timeout_error(e):
                logger.info('B08: ES timeout — re-running the same DSL once: %s', str(e)[:200])
                await asyncio.sleep(_ES_TIMEOUT_RETRY_BACKOFF_S)
                try:
                    results = await _execute_routed(dsl)
                    e = None
                    logger.info('B08: same DSL succeeded on the timeout retry')
                except Exception as _e4:
                    e = _e4
            if e is not None:
                logger.error('ES query execution failed: %s', e)
                self._persist_error(user, session_id, message, 'es_error', str(e), time.time() - pipeline_start, cost_report=cost_report.to_dict())
                await _remember_turn_in_cache(session_id, user_id, message, conversation_history, f'[pipeline error: es_error — {str(e)[:200]}]')
                if ElasticsearchService.is_query_too_complex_error(e):
                    _err_content = 'That request stacked more filters than the database could run in one pass. Try removing one filter or widening a range (a broader acreage band or a longer time window usually does it), then ask again.'
                else:
                    _err_content = 'I ran into an issue querying the database. Please try again.'
                yield {'type': 'message', 'content': _err_content, 'refund': True}
                yield {'type': 'done', 'content': ''}
                return
        cross_payload = await _maybe_cross_index_followup(results, uses_pop_index, classification, settings.request_timeout_seconds)
        if cross_payload is not None:
            logger.info('Cross-index: formatter will receive merged payload (%d FIPS)', cross_payload.get('fips_count', 0))
            results = cross_payload
        else:
            reverse_filtered = await _maybe_reverse_cross_index_filter(results, uses_pop_index, classification, dsl, settings.request_timeout_seconds)
            if reverse_filtered is not None:
                results = reverse_filtered
        results = await _filter_listings_with_refetch(results, dsl, _execute_routed)
        _annotate_all_fips_buckets(results)
        _precompute_census_derived(results)
        try:
            _e3_decision = maybe_fire_zero_result_alert(dsl, results, uses_pop_index, classification, getattr(user, 'id', None), session_id, message)
            if _e3_decision == 'scheduled':
                logger.info('E3 zero-result alert scheduled (session=%s)', (session_id or '')[:8])
        except Exception as e:
            logger.warning('E3 zero-result alert gating failed (non-fatal): %s', e)
        _primary_metric_stream = _derive_primary_metric_from_classification(classification)
        from services.narrow_table_header import injectable_metrics as _injectable_metrics_fn
        _requested_metrics_stream = _injectable_metrics_fn(classification.get('metrics_mentioned') if isinstance(classification, dict) else None, _primary_metric_stream)
        _display_cap = _resolve_display_cap(message, classification)
        full_response = ''
        _index_ctx = 'census_population' if uses_pop_index else None
        if isinstance(results, CrossIndexResults):
            _index_ctx = 'cross_index'
        elif isinstance(results, dict) and results.get('_reverse_cross_index_filtered'):
            _index_ctx = 'reverse_cross_index'
        elif uses_parcel_index:
            _index_ctx = 'main_data_index'
        _derived = compute_derived_metrics(dsl, results)
        if _derived and ((results or {}).get('hits') or {}).get('hits'):
            logger.info('derived_metrics suppressed: hits are the rendered surface (hybrid DSL); %d bucket group(s) withheld from the formatter', len(_derived))
            _derived = {}
        if _derived:
            logger.info('derived_metrics computed: keys=%s inputs=%s', list(_derived.keys()), _derived.get('inputs') or {k: v.get('inputs') for k, v in _derived.get('by_county', {}).items()})
        from services.render_truth_set import build_truth_set
        try:
            _render_truth = build_truth_set(results, classification, derived_metrics=_derived, is_zip_level=_is_zip_render(dsl, results))
            logger.info('Phase 10.2 truth set: %d counties (pre-filter %d), metrics=%s, notes=%s', len(_render_truth.counties), _render_truth.pre_filter_count, _render_truth.metrics_in_scope, _render_truth.pipeline_notes)
        except Exception as e:
            logger.warning('Phase 10.2 truth set build failed (continuing without): %s', e)
            _render_truth = None
        _truth_fips: list[str] | None = None
        if _render_truth is not None and _render_truth.counties:
            _truth_fips = [str(c.fips) for c in _render_truth.counties if getattr(c, 'fips', None)]
            if _truth_fips and isinstance(results, dict):
                results['_truth_fips'] = _truth_fips
                logger.info('WS-C: froze %d truth-compliant FIPS for expand/csv (pre-filter %d)', len(_truth_fips), _render_truth.pre_filter_count)
        _PROMPT_OVERHEAD = 40000
        _RESPONSE_RESERVE = 4000
        if _render_truth is not None and (not _render_truth.is_empty()):
            _history_tokens = sum((len(str(m.get('content', ''))) // 4 for m in conversation_history or []))
            _truth_budget = max(20000, 200000 - _PROMPT_OVERHEAD - _history_tokens - len(message) // 4 - _RESPONSE_RESERVE)
            _render_truth.truncate_to_token_budget(_truth_budget)
        query_id = uuid.uuid4().hex
        cache_ok = False
        try:
            if isinstance(results, dict) and _primary_metric_stream:
                results.setdefault('_primary_metric', _primary_metric_stream)
            if isinstance(results, dict) and _requested_metrics_stream:
                results.setdefault('_requested_metrics', _requested_metrics_stream)
            await dsl_cache_service.set(query_id, dsl, results)
            cache_ok = True
        except Exception as e:
            logger.warning('Phase 14b.0: dsl_cache.set failed for query_id=%s: %s (non-fatal; expand/csv will 404 for this turn)', query_id[:8], e)
        _comp_matrix, _comp_matrix_spec = _maybe_comparison_matrix(results, prior_state, _derived, message=message, state_hint=_derive_state_hint(dsl, classification), primary_metric=_primary_metric_stream, key_kind='zip' if _is_zip_render(dsl, results) else None, status_hint=_status_hint_from_dsl(dsl) if isinstance(dsl, dict) else None, display_cap=_display_cap, dsl=dsl if isinstance(dsl, dict) else None)
        _comp_matrix_force_emit = _comp_matrix is not None and _should_force_comparison_matrix(message, results) and (prior_state.decision_stage != DecisionStage.comparing) and (not _price_trend)
        _market_table: str | None = None
        try:
            _market_table = await _maybe_build_market_analysis_table(message, dsl, settings.request_timeout_seconds)
            if _market_table is not None:
                logger.info('Phase 9.9: built deterministic market analysis table')
        except Exception as e:
            logger.warning('Phase 9.9 build failed (non-fatal): %s', e)
        _single_county_snapshot: str | None = None
        if settings.single_county_snapshot_enabled and _market_table is None:
            try:
                _single_county_snapshot = _maybe_build_single_county_snapshot(classification=classification, dsl=dsl, results=results, derived=_derived, price_trend=_price_trend)
                if _single_county_snapshot is not None:
                    logger.info('WS3-L3: built deterministic single-county snapshot')
            except Exception as e:
                logger.warning('WS3-L3 snapshot build failed (non-fatal): %s', e)
        _county_ranking_block: str | None = None
        if settings.deterministic_ranking_enabled and _market_table is None and (_single_county_snapshot is None):
            try:
                _county_ranking_block = _maybe_build_county_ranking_answer(classification=classification, dsl=dsl, results=results, derived=_derived, price_trend=_price_trend, primary_metric=_primary_metric_stream, render_truth=_render_truth, injected_metrics=_requested_metrics_stream, requested_metrics=classification.get('metrics_mentioned') if isinstance(classification, dict) else None, display_cap=_display_cap, state_hint=_derive_state_hint(dsl, classification))
                if _county_ranking_block is not None:
                    _scope_lead = build_scope_verdict(message, dsl)
                    if _scope_lead:
                        _county_ranking_block = f'{_scope_lead}\n\n{_county_ranking_block}'
                    logger.info('deterministic ranking: built county-ranking answer')
            except Exception as e:
                logger.warning('deterministic ranking build failed (non-fatal): %s', e)
        _trend_prose = None

        def _build_table_block_lazy() -> tuple[Optional[str], bool]:
            block = _build_streaming_table_block(results, truth_set=_render_truth, state_hint=_derive_state_hint(dsl, classification), dsl=dsl if isinstance(dsl, dict) else None, primary_metric=_primary_metric_stream, injected_metrics=_requested_metrics_stream, derived_metrics=_derived, requested_metrics=classification.get('metrics_mentioned') if isinstance(classification, dict) else None, classification=classification, display_cap=_display_cap)
            if uses_parcel_index:
                block = _relabel_count_header_for_parcels(block)
            if not block:
                _trend_ctx = price_trend_summary(results, dsl if isinstance(dsl, dict) else None)
                if _trend_ctx:
                    return (_trend_ctx, True)
            else:
                from services.table_renderer import append_descriptive_aux_columns
                block = append_descriptive_aux_columns(block, results)
            return (block, False)
        _render_kind, _rendered_markdown = _select_rendered_markdown(market_table=_market_table, comp_matrix=_comp_matrix, comp_matrix_force_emit=_comp_matrix_force_emit, single_county_snapshot=_single_county_snapshot, county_ranking_block=_county_ranking_block, build_table_block=_build_table_block_lazy)
        _table_block = _rendered_markdown if _render_kind in (_RENDER_KIND_TREND, _RENDER_KIND_FORMATTER) else None
        if _render_kind == _RENDER_KIND_TREND:
            _trend_prose = price_trend_prose(results, dsl if isinstance(dsl, dict) else None)
        metadata_event = _build_query_metadata_event(query_id, results, uses_pop_index=uses_pop_index, dsl=dsl, market_filters=_market_filters, population_filter=classification.get('population_filter') if isinstance(classification, dict) else None)
        _render_universe: Optional[int] = None
        if _render_kind == _RENDER_KIND_FORMATTER:
            _render_universe = len(_truth_fips) if _truth_fips else (metadata_event or {}).get('total')
        elif _render_kind in (_RENDER_KIND_COMP_MATRIX, _RENDER_KIND_RANKING):
            _render_universe = (metadata_event or {}).get('total')
        metadata_event = _stamp_metadata_from_render(metadata_event, _rendered_markdown, cache_ok=cache_ok, universe=_render_universe)
        if metadata_event is not None:
            logger.info('WS-B metadata: kind=%s shown=%s total=%s expandable=%s', _render_kind, metadata_event.get('shown'), metadata_event.get('total'), metadata_event.get('expandable'))
            yield {'type': 'metadata', 'content': json.dumps(metadata_event)}
        _dossier_row = None
        _dossier_block: str | None = None
        if effective_user_state:
            try:
                from services.dossier import compute_confidence_note, compute_length_hint, dossier_to_prompt_block, load_for_user
                if user_id and user_id > 0:
                    _dossier_row = await load_for_user(user_id)
                _session_entities = set()
                _session_entities.update(prior_state.entities_discussed or [])
                import re
                for tok in re.findall('\\b([A-Z]{2})\\b', message):
                    _session_entities.add(tok)
                _dossier_block = dossier_to_prompt_block(_dossier_row, session_entities=_session_entities)
                _length_hint = compute_length_hint(message, effective_user_state)
                _confidence_note = compute_confidence_note(results)
            except Exception as e:
                logger.warning('Phase 6 hint assembly failed: %s', e)
                _length_hint = None
                _confidence_note = None
        else:
            from services.dossier import compute_confidence_note, compute_length_hint
            _length_hint = compute_length_hint(message, None)
            _confidence_note = compute_confidence_note(results)
        _absent_fields: list[str] = []
        try:
            _payload_txt = json.dumps(results) if isinstance(results, dict) else ''
            for _fname, _keys in (('buildability', ('buildability_total_perc', 'buildability_area')), ('road_frontage', ('road_frontage',))):
                if not any((k in _payload_txt for k in _keys)):
                    _absent_fields.append(_fname)
            if _absent_fields:
                _absent_line = 'This result set carries NO ' + ' and no '.join((f.replace('_', ' ') for f in _absent_fields)) + ' data — do not assert or imply those attributes for these parcels.'
                _confidence_note = f'{_confidence_note} {_absent_line}' if _confidence_note else _absent_line
        except Exception as e:
            logger.warning('WS-B absent-field note failed (non-fatal): %s', e)
        _applied_filters = summarize_dsl_filters(dsl)
        if uses_parcel_index:
            _pt = _parcel_threshold_from_dsl(dsl)
            if _pt:
                _applied_filters = (_applied_filters + ', ' if _applied_filters else '') + f'≥{_pt:,} parcels per county'
        _portal_link = build_portal_link(extract_portal_link_filters(dsl))
        _constraint_warning = results.get('_constraint_warning') if isinstance(results, dict) else None
        if _constraint_warning:
            warn_text = f'_{_constraint_warning}_\n\n'
            yield {'type': 'token', 'content': warn_text}
            full_response += warn_text
        _current_qt = detect_query_type_from_results(results)
        fmt_usage_out: dict = {}
        _grounding_rules_params = None
        _grounding_allowed = None
        if _render_kind == _RENDER_KIND_MARKET_TABLE:
            lead_in = "Here's the full Market Analysis matrix — acreage tier rows × time-window columns, mirroring the Market Intelligence platform view:\n\n"
            for chunk in (lead_in, _market_table):
                if security_service.scan_output(chunk):
                    logger.warning('Sensitive content in Phase 9.9 output, skipping chunk')
                    continue
                yield {'type': 'token', 'content': chunk}
                full_response += chunk
        elif _render_kind == _RENDER_KIND_COMP_MATRIX:
            lead_in = _matrix_force_emit_lead_in(dsl, uses_parcel_index, display_cap=_display_cap)
            trailer = _matrix_force_emit_trailer(_comp_matrix, uses_parcel_index)
            for chunk in (lead_in, _comp_matrix, trailer):
                if security_service.scan_output(chunk):
                    logger.warning('Sensitive content in Phase 9.10.1 output, skipping chunk')
                    continue
                yield {'type': 'token', 'content': chunk}
                full_response += chunk
            logger.info('Phase 9.10.1: short-circuited formatter, emitted comparison matrix verbatim (rows=%d)', _comp_matrix.count('\n| '))
        elif _render_kind == _RENDER_KIND_SNAPSHOT:
            for chunk in (_single_county_snapshot,):
                if security_service.scan_output(chunk):
                    logger.warning('Sensitive content in WS3-L3 snapshot, skipping chunk')
                    continue
                yield {'type': 'token', 'content': chunk}
                full_response += chunk
            logger.info('WS3-L3: short-circuited formatter, emitted single-county snapshot verbatim')
        elif _render_kind == _RENDER_KIND_RANKING:
            for chunk in (_county_ranking_block,):
                if security_service.scan_output(chunk):
                    logger.warning('Sensitive content in ranking render, skipping chunk')
                    continue
                yield {'type': 'token', 'content': chunk}
                full_response += chunk
            logger.info('deterministic ranking: short-circuited formatter, emitted county ranking verbatim')
        else:
            _prior_assistant_msg: str | None = None
            _prior_assistant_dsl: dict | None = None
            if conversation_history:
                for h in reversed(conversation_history):
                    if isinstance(h, dict) and h.get('role') == 'assistant':
                        _prior_assistant_msg = h.get('content')
                        _candidate = h.get('dsl')
                        _prior_assistant_dsl = _candidate if isinstance(_candidate, dict) else None
                        break
            _frustration_verdict = build_frustration_verdict(message, _prior_assistant_msg, prior_dsl=_prior_assistant_dsl)
            if _frustration_verdict is not None:
                logger.info('Phase 9.14/9.21 frustration verdict: filters=%s any_present=%s any_missing=%s source=%s', _frustration_verdict.get('filters'), _frustration_verdict.get('any_present'), _frustration_verdict.get('any_missing'), _frustration_verdict.get('source'))
            _pivoted = is_query_type_pivot(prior_state, _current_qt)
            if _pivoted or _scope_directive:
                logger.info('Phase 14c reset: pivot=%s location_switch=%s (%s -> %s, session=%s)', _pivoted, bool(_scope_directive), prior_state.query_type, _current_qt, session_id)
                _formatter_history = strip_chart_markers_from_history(conversation_history)
                if _switched_from_state:
                    _formatter_history = drop_prior_state_turns(_formatter_history, _switched_from_state)
                    logger.info('Context-bleed fix: dropped %s turns from the FORMATTER history on switch (session=%s)', _switched_from_state, session_id)
                _formatter_state = prior_state.with_pivot_reset()
                _formatter_dossier = None
            else:
                _formatter_history = conversation_history
                _formatter_state = prior_state
                _formatter_dossier = _dossier_block
            _sold_dom_context = await _maybe_active_listing_sold_dom_followup(classification, dsl, es_service, timeout_seconds=settings.request_timeout_seconds)
            try:
                from services import prose_buffer_gate as _pbg
                _buffer_prose, _buffer_disclosure = _pbg.should_buffer_prose(message, dsl, _index_ctx)
            except Exception:
                _buffer_prose, _buffer_disclosure = (False, None)
            from services.leaders_summary import leaders_line as _leaders_line
            _leaders_stream = _leaders_line(results, classification, _index_ctx, table_markdown=_table_block)
            _formatter_lead_line_stream = _formatter_ranking_lead_line(classification=classification, dsl=dsl, results=results, price_trend=_price_trend, primary_metric=_primary_metric_stream, table_markdown=_table_block)
            _formatter_stream = claude_service.stream_formatted_response(message, results, conversation_history=_formatter_history, usage_out=fmt_usage_out, index_context=_index_ctx, state=_formatter_state.to_prompt_block(), comparison_matrix=_comp_matrix, dossier_context=_formatter_dossier, length_hint=_length_hint, confidence_note=_confidence_note, derived_metrics=_derived, applied_filters=_applied_filters, portal_link=_portal_link, frustration_verdict=_frustration_verdict, render_truth_set=_render_truth, precomputed_table_block=_table_block, total_row_count=_render_universe, display_cap=_display_cap, price_trend_context=_trend_prose, sold_dom_context=_sold_dom_context, user_preferences=effective_user_state or None, lead_line=build_scope_verdict(message, dsl) or (parcel_filter_summary(dsl) if _index_ctx == 'main_data_index' else _formatter_lead_line_stream), leaders=_leaders_stream)
            _grounding_rules_params = None
            _grounding_allowed = None
            try:
                if settings.number_grounding_gate_enabled:
                    from services.number_grounding_gate import compute_allowed_numbers
                    from services.dynamic_redaction_rules import compute_turn_redaction_params
                    _trim_for_grounding = claude_service._trim_es_results(results, display_cap=_display_cap)
                    if _derived:
                        _trim_for_grounding['derived_metrics'] = _derived
                    _extra_rows = None
                    if isinstance(results, dict) and results.get('_cross_index'):
                        from services.cross_index_merge import merge_cross_index_buckets
                        _extra_rows = merge_cross_index_buckets(results)
                    _grounding_allowed = compute_allowed_numbers(table_markdown=_table_block, trimmed_payload=_trim_for_grounding, message=message, user_filters=_render_truth.user_filters if _render_truth is not None else None, metadata_event=metadata_event, dsl=dsl if isinstance(dsl, dict) else None, extra_rows=_extra_rows)
                    _grounding_rules_params = compute_turn_redaction_params(message=message, conversation_history=conversation_history, status_hint=_status_hint_from_dsl(dsl) if isinstance(dsl, dict) else None, current_allowed_dollars=_grounding_allowed.dollars, current_allowed_percents=_grounding_allowed.percents, statuses_present=_statuses_in_results(results))
                    _gate_scoped_out = not settings.sentence_number_gate_enabled or intent == 'comp_search'
                    if _gate_scoped_out:
                        _grounding_allowed = None
                    from services.number_grounding_gate import table_line_hashes
                    yield {'type': 'grounding_rules', 'content': json.dumps({'dynamic_rules': _grounding_rules_params.to_dict(), 'allowed_numbers': _grounding_allowed.to_dict() if _grounding_allowed is not None else None, 'table_lines': table_line_hashes(_table_block, _comp_matrix if _comp_matrix_force_emit else None), 'absent_fields': _absent_fields})}
            except Exception as _gr_err:
                logger.warning('grounding_rules computation failed: %s', _gr_err)
                _grounding_rules_params = None
                _grounding_allowed = None
            try:
                if _buffer_prose:
                    _buf = ''
                    async for token in _formatter_stream:
                        if security_service.scan_output(token):
                            continue
                        _buf += token
                    _guarded = _buf
                    try:
                        from services import prose_county_guard as _pcg
                        from services import region_scope as _rs_guard
                        _lead = parcel_filter_summary(dsl) if _index_ctx == 'main_data_index' else _formatter_lead_line_stream
                        _guarded, _off = _pcg.guard_prose(_buf, extract_table_entity_names(_buf), _rs_guard.dsl_situsstate(dsl), disclosure=_buffer_disclosure, table_block=_table_block, lead_line=_lead)
                        if _off:
                            logger.warning('Phase 2: reframed unmapped-region answer (dropped Sonnet narrative; off-table %s)', sorted(_off))
                    except Exception as _guard_err:
                        logger.warning('Phase 2 prose guard failed, emitting raw prose: %s', _guard_err)
                        _guarded = _buf
                    try:
                        _guarded, _r3_notes = scrub_narrator_fabrication(_guarded, _table_block)
                        if _r3_notes:
                            logger.warning('R3 scrub (buffer/reframe path): %s', _r3_notes)
                    except Exception as _r3_err:
                        logger.warning('R3 scrub failed, emitting unscrubbed prose: %s', _r3_err)
                    for _chunk in _guarded.splitlines(keepends=True):
                        yield {'type': 'token', 'content': _chunk}
                        full_response += _chunk
                elif _leaders_stream:
                    _buf = ''
                    async for token in _formatter_stream:
                        if security_service.scan_output(token):
                            continue
                        _buf += token
                    _guarded = _buf
                    try:
                        from services import prose_county_guard as _pcg
                        _guarded, _off = _pcg.guard_prose(_buf, extract_table_entity_names(_buf), _derive_state_hint(dsl, classification))
                        if _off:
                            logger.warning('Live-QA A1: stripped off-table county claim(s) from metric-ranking prose: %s', sorted(_off))
                    except Exception as _guard_err:
                        logger.warning('Live-QA A1 prose guard failed, emitting raw prose: %s', _guard_err)
                        _guarded = _buf
                    try:
                        _guarded, _r3_notes = scrub_narrator_fabrication(_guarded, _table_block)
                        if _r3_notes:
                            logger.warning('R3 scrub (leaders-strip path): %s', _r3_notes)
                    except Exception as _r3_err:
                        logger.warning('R3 scrub failed, emitting unscrubbed prose: %s', _r3_err)
                    for _chunk in _guarded.splitlines(keepends=True):
                        yield {'type': 'token', 'content': _chunk}
                        full_response += _chunk
                else:
                    async for token in _formatter_stream:
                        if security_service.scan_output(token):
                            logger.warning('Sensitive content detected in output, skipping token')
                            continue
                        yield {'type': 'token', 'content': token}
                        full_response += token
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                logger.error('API error during response streaming: %s', e)
                self._persist_error(user, session_id, message, 'api_error', str(e), time.time() - pipeline_start, cost_report=cost_report.to_dict())
                if not full_response:
                    yield {'type': 'message', 'content': _api_error_message(e), 'refund': True}
                    _ws5a_remembered = '[pipeline error: api_error during response streaming]'
                else:
                    _ws5a_interrupt = '\n\n[Response interrupted due to a processing error. Please try again.]'
                    yield {'type': 'token', 'content': _ws5a_interrupt}
                    full_response += _ws5a_interrupt
                    _ws5a_remembered = full_response
                await _remember_turn_in_cache(session_id, user_id, message, conversation_history, _ws5a_remembered)
                yield {'type': 'done', 'content': ''}
                return
            finally:
                _fmt_u = fmt_usage_out.get('usage')
                if _fmt_u is not None and getattr(_fmt_u, 'cost_usd', None) is not None:
                    security_service.record_cost(session_id, _fmt_u.cost_usd)
        if 'usage' in fmt_usage_out:
            cost_report.formatting = fmt_usage_out['usage']
        from services.ppa_validator import maybe_append_warning
        full_response, _ppa_findings = maybe_append_warning(full_response)
        if _ppa_findings:
            unqualified = [f for f in _ppa_findings if not f.qualified]
            if unqualified:
                from services.ppa_validator import ABSURD_PPA_WARNING
                yield {'type': 'token', 'content': '\n\n' + ABSURD_PPA_WARNING}
        try:
            from services.honesty_gate import check_honesty_drift
            _honesty_report = check_honesty_drift(full_response, truth_set=_render_truth, derived_metrics=_derived)
            if _honesty_report.contradictions:
                logger.error('Phase 14c.2.A honesty drift (streaming): %d contradictions — %s', len(_honesty_report.contradictions), [(c.county_name, c.denial_phrase) for c in _honesty_report.contradictions])
                full_response = _honesty_report.corrected_response
        except Exception as e:
            logger.warning('Phase 14c.2.A honesty gate failed (non-fatal): %s', e)
        try:
            from services.prose_precision_validator import check_prose_precision
            _precision_drifts = check_prose_precision(full_response)
            if _precision_drifts:
                logger.warning('Phase 14c.2.B prose precision drift: %d cases — %s', len(_precision_drifts), [d.note for d in _precision_drifts[:5]])
        except Exception as e:
            logger.warning('Phase 14c.2.B validator failed (non-fatal): %s', e)
        _truth_set_violations: list = []
        try:
            from services.render_truth_set import verify_response_against_truth_set
            if _render_truth is not None and (not _render_truth.is_empty()):
                _truth_set_violations = verify_response_against_truth_set(full_response, _render_truth)
                if _truth_set_violations:
                    logger.warning('Phase 40 truth-set violation: %d unknown counties named in prose — %s', len(_truth_set_violations), [v.claim for v in _truth_set_violations[:5]])
        except Exception as e:
            logger.warning('Phase 40 truth-set verifier failed (non-fatal): %s', e)
        try:
            full_response, _r3_notes = scrub_narrator_fabrication(full_response, _table_block)
            if _r3_notes:
                logger.warning('R3 scrub (stored copy, streaming path): %s', _r3_notes)
        except Exception as e:
            logger.warning('R3 scrub_narrator_fabrication failed (non-fatal): %s', e)
        try:
            from services.filter_footer_enforcer import ensure_filters_footer as _ensure_filters_footer, is_footer_present as _is_footer_present
            _footer_was_present = _is_footer_present(full_response)
            _pre_footer = full_response
            full_response = _ensure_filters_footer(full_response, dsl)
            if not _footer_was_present and _is_footer_present(full_response):
                logger.info('Phase 45i filter-footer enforcer: Sonnet dropped the footer on this turn; enforcer appended canonical version.')
            if full_response != _pre_footer and full_response.startswith(_pre_footer):
                yield {'type': 'token', 'content': full_response[len(_pre_footer):]}
        except Exception as e:
            logger.warning('Phase 45i filter-footer enforcer failed (non-fatal): %s', e)
        try:
            from services.quantity_governors import append_governor_notes
            from services.unrendered_metrics import append_unrendered_note
            _pre_notes = full_response
            full_response = append_governor_notes(full_response, dsl, results, message)
            full_response = append_unrendered_note(full_response, classification.get('metrics_mentioned') if isinstance(classification, dict) else None)
            if full_response != _pre_notes:
                yield {'type': 'token', 'content': full_response[len(_pre_notes):]}
        except Exception as e:
            logger.warning('PR-W4 governor disclosure failed (non-fatal): %s', e)
        _banned_phrase_findings: list = []
        try:
            from services.banned_phrase_validator import scan as _scan_banned
            from services.banned_phrase_validator import replace as _replace_banned
            _banned_phrase_findings = _scan_banned(full_response)
            if _banned_phrase_findings:
                logger.warning('Phase 40 banned phrase: %d slipped — %s', len(_banned_phrase_findings), [f.phrase for f in _banned_phrase_findings[:5]])
                full_response = _replace_banned(full_response)
            full_response = strip_offsite_map_suggestion(full_response)
        except Exception as e:
            logger.warning('Phase 40 banned-phrase scan failed (non-fatal): %s', e)
        if _grounding_rules_params is not None or _grounding_allowed is not None:
            try:
                from services.dynamic_redaction_rules import build_dynamic_rules
                from services.number_grounding_gate import mirror_grounding_pass
                full_response = mirror_grounding_pass(full_response, build_dynamic_rules(_grounding_rules_params) if _grounding_rules_params else [], _grounding_allowed)
            except Exception as e:
                logger.warning('WS-B mirror grounding pass failed (non-fatal): %s', e)
            try:
                from services.number_grounding_gate import AbsentFieldGuard
                if _absent_fields:
                    _afg = AbsentFieldGuard(tuple(_absent_fields))
                    full_response = _afg.feed(full_response) + _afg.flush()
                    if _afg.dropped:
                        logger.warning('WS-B dropped %d absent-field claim(s): %s', _afg.dropped, _afg.dropped_samples)
            except Exception:
                pass
        chart_markers: list[str] = []
        _persisted_charts: list[dict] = []
        chart_specs: list = []
        try:
            _cls_metrics_for_chart = classification.get('metrics_mentioned') if isinstance(classification, dict) else None
            _chart_table_keys: set[str] | None = None
            if _comp_matrix is not None:
                _chart_table_keys = extract_table_entity_names(_comp_matrix)
                if not _chart_table_keys:
                    _chart_table_keys = None
            elif _county_ranking_block is not None:
                _rk_md = results.get('_deterministic_ranking_table_md') if isinstance(results, dict) else None
                _chart_table_keys = extract_table_entity_names(_rk_md) if _rk_md else None
                if not _chart_table_keys:
                    _chart_table_keys = None
            elif _table_block is not None:
                _chart_table_keys = extract_table_entity_names(_table_block)
                if not _chart_table_keys:
                    _chart_table_keys = None
            from services.render_emit import chart_to_chartjs
            if await _chart_supp.charts_suppressed(history_service, user_id, message):
                chart_specs = []
            else:
                chart_specs = build_charts(results, truth_set=_render_truth, dsl=dsl, metrics_mentioned=_cls_metrics_for_chart, table_keys=_chart_table_keys, period_days=resolve_mos_window(dsl), primary_metric=_primary_metric_stream, key_kind='zip' if _is_zip_render(dsl, results) else None)
            charts = [chart_to_chartjs(spec) for spec in chart_specs]
            for chart_config in charts:
                yield {'type': 'chart', 'content': json.dumps(chart_config)}
                chart_markers.append(_chart_to_marker(chart_config))
                _persisted_charts.append(chart_config)
            if isinstance(results, dict):
                results['_chart_specs'] = chart_specs
        except Exception as e:
            logger.warning('Chart generation failed (non-fatal): %s', e)
        try:
            from services import render_contracts as _rc
            from services.render_contracts.framework import run_all as _run_invariants
            from services.render_context import RenderContext, derive_primary_metric
            if len(_rc.registry) == 0:
                import services.render_contracts.filter_footer
                import services.render_contracts.portal_link_footer
                import services.render_contracts.no_jargon
                import services.render_contracts.no_vacant_filter
                import services.render_contracts.chart_sort_matches_table_sort
                import services.render_contracts.table_contains_filter_metric_column
                import services.render_contracts.caption_math_metric_type_aware
                import services.render_contracts.prose_numeric_claims_match_chart
                import services.render_contracts.top_n_response_has_min_analytical_paragraphs
                import services.render_contracts.default_cta_query_renders_chart
                import services.render_contracts.prose_counties_subset_of_table
            _table_spec_typed = _comp_matrix_spec or (results.get('_table_spec') if isinstance(results, dict) else None)
            _chart_specs_typed = chart_specs
            _ctx = RenderContext(classification=classification, dsl=dsl or {}, es_response=results if isinstance(results, dict) else {}, truth_set=_render_truth, table_spec=_table_spec_typed, chart_specs=list(_chart_specs_typed) if isinstance(_chart_specs_typed, list) else [], prose=full_response, prose_pre_mutation=full_response, primary_metric=_derive_primary_metric_from_classification(classification), source_attributions={})
            _results, _metrics = _run_invariants(_ctx)
            if _ctx.prose != full_response:
                logger.info('Phase 45j framework mutated prose: %d invariants ran, %d mutations applied', _metrics.invariants_run, _metrics.mutations_applied)
                if _ctx.prose.startswith(full_response):
                    _appended = _ctx.prose[len(full_response):]
                    if _appended.strip():
                        yield {'type': 'token', 'content': _appended}
                else:
                    logger.warning('framework mutation was not a pure append — the live stream keeps the pre-mutation text (persisted copy is corrected). Inspect: %r -> %r', full_response[-80:], _ctx.prose[-80:])
                full_response = _ctx.prose
            _failures = [r for r in _results if not r.passed]
            if _failures:
                _log = logger.error if _metrics.blocked else logger.warning
                _log('Phase 45j framework: %d invariant failure(s)%s: %s', len(_failures), ' [BLOCKED — a gating contract shipped anyway]' if _metrics.blocked else '', [(f.invariant_name, f.message[:80]) for f in _failures[:5]])
        except Exception as e:
            logger.warning('Phase 45j framework wire-up failed (non-fatal): %s', e, exc_info=True)
        _rf_ev = _refinements_event(classification, _market_filters, metadata_event, dsl)
        _rf_chips = []
        if _rf_ev:
            try:
                _rf_chips = json.loads(_rf_ev['content'])
            except Exception:
                _rf_chips = []
        _rf_metric_keys = {k for c in _rf_chips if isinstance(c, dict) for k in (c.get('refine') or {}).get('merge') or {}}
        _chips_ledger = await _get_chips_ledger(session_id, user_id)
        _fu_ev = await _followups_event(message, classification, dsl, _index_ctx, metadata_event=metadata_event, market_filters=_market_filters, response_text=full_response, conversation_history=conversation_history, ledger=_chips_ledger, refine_chip_count=min(len(_rf_chips), 2), exclude_metrics=_rf_metric_keys)
        _fu_chips = []
        if _fu_ev:
            try:
                _fu_chips = json.loads(_fu_ev['content'])
            except Exception:
                _fu_chips = []
        if _fu_chips and len(_rf_chips) + len(_fu_chips) > 3:
            _rf_chips = _rf_chips[:3 - len(_fu_chips)]
            _rf_ev = {'type': 'refinements', 'content': json.dumps(_rf_chips)} if _rf_chips else None
        if _rf_ev:
            yield _rf_ev
        if _fu_ev:
            yield _fu_ev
            try:
                await _append_chips_ledger(session_id, user_id, _fu_chips)
            except Exception:
                pass
        yield {'type': 'done', 'content': ''}
        _r5_cacheable = not effective_user_state and (not _had_prior_history) and (not _has_structured_ctx)
        if _r5_cacheable:
            _fu_list = None
            if _fu_ev:
                try:
                    _fu_list = json.loads(_fu_ev.get('content') or 'null')
                except (ValueError, TypeError):
                    _fu_list = None
            _rf_list = None
            if _rf_ev:
                try:
                    _rf_list = json.loads(_rf_ev.get('content') or 'null')
                except (ValueError, TypeError):
                    _rf_list = None
            await cache_service.set_query_cache(message, {'v': 2, 'response': full_response, 'metadata': metadata_event, 'charts': _persisted_charts, 'followups': _fu_list, 'refinements': _rf_list, 'market_filters': _market_filters if isinstance(_market_filters, dict) else None, 'dsl': dsl if isinstance(dsl, dict) else None}, settings.query_cache_ttl)
        history_content = full_response
        if chart_markers:
            history_content = full_response + '\n\n' + '\n'.join(chart_markers)
        conversation_history.append({'role': 'user', 'content': message})
        conversation_history.append({'role': 'assistant', 'content': history_content, 'dsl': dsl})
        await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
        if full_response:
            new_exchange = [{'role': 'user', 'content': message}, {'role': 'assistant', 'content': full_response}]
            await _safe_update_state(prior_state, new_exchange, session_id, user_id, current_query_type=_current_qt, current_market_filters=_market_filters, current_population_filter=classification.get('population_filter') if isinstance(classification, dict) else None)
        if full_response and user_id and prior_state.entities_discussed:
            asyncio.create_task(_record_market_interests(user_id, list(prior_state.entities_discussed)))
        if full_response and user_id and (user_id > 0):
            user_turn_count = sum((1 for h in conversation_history if h.get('role') == 'user'))
            if _should_debounce_dossier(user_turn_count):
                asyncio.create_task(_safe_update_dossier(user_id, conversation_history, session_id=session_id))
        elapsed = time.time() - pipeline_start
        fire_and_forget(slack_logger.log_conversation(session_id=session_id, user_query=message, response=full_response, dsl=dsl, elapsed_seconds=elapsed, intent=intent, user_name=user.name if user else None, user_id=user.id if user else None), label='slack_log_conversation', log_args={'session_id': session_id, 'user_id': user.id if user else None})
        if dsl:
            fire_and_forget(slack_logger.log_dsl(session_id, dsl), label='slack_log_dsl', log_args={'session_id': session_id})
        if user:
            _cls_metrics = classification.get('metrics_mentioned') if isinstance(classification, dict) else None
            _cls_popfilter = classification.get('population_filter') if isinstance(classification, dict) else None
            _cost_usd = cost_report.compute_total()
            if _truth_set_violations:
                _turn_error_type: str | None = 'truth_set_violation'
                _turn_error_detail: str | None = '; '.join((v.claim for v in _truth_set_violations[:5]))
            elif _banned_phrase_findings:
                _turn_error_type = 'banned_phrase'
                _turn_error_detail = '; '.join((f.phrase for f in _banned_phrase_findings[:5]))
            else:
                _turn_error_type = None
                _turn_error_detail = None
            if metadata_event is not None and isinstance(full_response, str):
                _table_rows = [ln for ln in full_response.split('\n') if ln.startswith('|') and ln.endswith('|')]
                if len(_table_rows) < 3 and metadata_event.get('shown'):
                    logger.info('Phase 45d: response rendered no table but metadata measured shown=%s — downgrading the persisted copy', metadata_event.get('shown'))
                    metadata_event['expandable'] = False
                    metadata_event['table_kind'] = 'none'
                    metadata_event['shown'] = 0
                    metadata_event['total'] = None
            asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=history_content, intent=intent, dsl=dsl, latency_ms=int(elapsed * 1000), cost_report=cost_report.to_dict(), classification_metrics=_cls_metrics, classification_pop_filter=_cls_popfilter, cost_usd=_cost_usd, source='stream', error_type=_turn_error_type, error_detail=_turn_error_detail, query_metadata=metadata_event, charts=_persisted_charts))

    async def process_message_debug(self, message: str, session_id: str, client_ip: str | None=None, user: WPUser | None=None, include_raw_es: bool=False) -> dict:
        settings = get_settings()
        pipeline_start = time.time()
        cost_report = PipelineCostReport()
        result = {'classification': None, 'dsl': None, 'full_response': '', 'cost': {}, 'latency_ms': 0, 'status': 'done', 'error': None, 'state': {}}
        validation = security_service.validate_input(message, settings.max_query_length)
        if validation.blocked:
            result['status'] = 'error'
            result['error'] = security_user_block_message(validation.reason, settings.max_query_length)
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            return result
        user_id = user.id if user else None
        conversation_history = await cache_service.get_session_history(session_id, user_id=user_id)
        from services import chart_suppression as _chart_supp
        _chart_cmd_msg = await _chart_supp.handle_chart_command(history_service, user_id, message)
        if _chart_cmd_msg:
            result['full_response'] = _chart_cmd_msg
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, _chart_cmd_msg)
            return result
        if not conversation_history and user_id and (user_id > 0):
            rehydrated = await history_service.rehydrate_session_history(session_id, user_id)
            if rehydrated:
                conversation_history = rehydrated
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
        prior_state_dict = await cache_service.get_conversation_state(session_id, user_id=user_id)
        prior_state = state_from_dict(prior_state_dict)
        result['state'] = prior_state.model_dump(mode='json')
        from services.scope_inheritance import augment_with_inherited_scope, augment_with_substate_region
        from services.fips_lookup import resolve_county_city_answer, resolve_state_answer
        _st_answer = resolve_state_answer(message, conversation_history)
        if _st_answer:
            logger.info('State ask answered: %r -> %r', message, _st_answer)
            message = _st_answer
        _cc_answer = resolve_county_city_answer(message, conversation_history)
        if _cc_answer:
            logger.info('County/city ask answered: %r -> %r', message, _cc_answer)
            message = _cc_answer
        augmented_message = augment_with_inherited_scope(message, conversation_history)
        from services.scope_inheritance import build_region_directive
        _region_directive = build_region_directive(augmented_message)
        augmented_message = augment_with_substate_region(augmented_message)
        _effective_dbg_for_classify: dict = {}
        if user and user.id is not None and (user.id >= 0):
            try:
                _effective_dbg_for_classify = await history_service.get_effective_user_state(user.id)
            except Exception as e:
                logger.warning('Phase 27.D debug-path prefs load failed (non-fatal): %s', e)
        classification, classify_usage = await claude_service.classify_intent(augmented_message, conversation_history=conversation_history, user_preferences=_effective_dbg_for_classify or None)
        cost_report.classify = classify_usage
        _ws6a_scope_changed = detect_location_change(prior_assistant_dsl(conversation_history), message) is not None
        _market_filters = _resolve_turn_market_filters(message=message, prior_market_filters=getattr(prior_state, 'market_filters', None) if prior_state else None, current_market_filters=classification.get('market_filters') if isinstance(classification, dict) else None, classification=classification, scope_changed=_ws6a_scope_changed)
        result['classification'] = classification
        intent = classification.get('intent', 'answerable')
        if intent == 'guided' and conversation_history:
            prior_user_turns = sum((1 for h in conversation_history if h['role'] == 'user'))
            if prior_user_turns >= 2:
                logger.info('Pipeline (debug): graduating guided → answerable after %d prior user turns', prior_user_turns)
                intent = 'answerable'
        if intent == 'ambiguous' and conversation_history:
            if is_location_name_gate_ambiguity(classification):
                logger.info('Pipeline (debug): NOT graduating ambiguous → answerable — %s is a deterministic location-name gate; always ask regardless of prior turn count', (classification.get('reason') or '').split(':', 1)[0])
            else:
                prior_user_turns = sum((1 for h in conversation_history if h['role'] == 'user'))
                if prior_user_turns >= 2:
                    logger.info('Pipeline (debug): graduating ambiguous → answerable after %d prior user turns', prior_user_turns)
                    intent = 'answerable'
        if intent == 'ambiguous' and prior_state and getattr(prior_state, 'market_filters', None) and _is_continuation_intent(message) and (not is_location_name_gate_ambiguity(classification)):
            logger.info('Phase 31 (debug): graduating ambiguous → answerable — prior_state has market_filters AND continuation cue. prior_keys=%s', sorted((prior_state.market_filters or {}).keys()))
            intent = 'answerable'
        if _is_chart_recall_followup(message, conversation_history):
            logger.info('Pipeline(debug): chart-recall follow-up → chart_recall (no-ES recap)')
            intent = 'chart_recall'
        if intent == 'comp_search':
            comp_anchor = classification.get('comp_anchor') or {}
            has_anchor = isinstance(comp_anchor, dict) and (comp_anchor.get('lat') is not None and comp_anchor.get('lon') is not None or comp_anchor.get('apn') or comp_anchor.get('address'))
            if not has_anchor:
                from services.geo_resolve import detect_place_collision as _dpc_debug
                _anchor_collision = _dpc_debug(_resolve_anchor_county(message, comp_anchor), _resolve_anchor_state(message, comp_anchor), message=message)
                if _anchor_collision is not None:
                    logger.info('Phase 14.8.1 (debug): comp_search collision (%s vs %s) — NOT downgrading, letting _run_comp_search ask', _anchor_collision['county_fips'], _anchor_collision['city_fips'])
                else:
                    logger.info('Phase 14.8.1 (debug): downgrading comp_search → answerable (no resolvable anchor in comp_anchor=%s)', comp_anchor)
                    intent = 'answerable'
            elif _is_value_explanation_followup(message):
                logger.info('batch-4 #6 (debug): downgrading comp_search → answerable (value-explanation follow-up, no fresh anchor in message; comp_anchor=%s)', comp_anchor)
                intent = 'answerable'
        if intent == 'out_of_scope':
            _property_lookup_signals_dbg = ('parcel', 'property card', 'deed', 'tax record', 'ownership', 'owner history', 'owner name', 'assessor', 'apn', 'property id')
            _msg_lower_dbg = (message or '').lower()
            if any((sig in _msg_lower_dbg for sig in _property_lookup_signals_dbg)):
                result['full_response'] = "For individual parcel info (ownership, deed history, tax records, boundaries), head to the **map search tab → list-building feature**. That's where Market Intelligence exposes the full **157M-parcel US dataset** and lets you export custom lists. I'm best for market-level research (counties, states, DOM, STR, PPA comparisons) — parcel-level data lives over there."
            else:
                result['full_response'] = 'I can only answer questions about Market Intelligence market research data — things like prices, acreage, days on market, and market activity by county or zip.'
            result['status'] = 'done'
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            return result
        if intent == 'ambiguous':
            clarifying = classification.get('targeted_question') or classification.get('clarifying_question') or 'Could you be more specific?'
            result['status'] = 'clarify'
            result['full_response'] = clarifying
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            conversation_history.append({'role': 'user', 'content': message})
            conversation_history.append({'role': 'assistant', 'content': clarifying})
            await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=clarifying, intent='ambiguous', latency_ms=result['latency_ms'], cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
            return result
        if intent == 'guided':
            guided_usage_out: dict = {}
            full_response = ''
            try:
                async for token in claude_service.stream_guided_response(message, conversation_history, usage_out=guided_usage_out):
                    full_response += token
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                result['error'] = str(e)
            if 'usage' in guided_usage_out:
                cost_report.formatting = guided_usage_out['usage']
            full_response = _run_proseonly_validators(full_response, 'guided (debug)')
            result['full_response'] = full_response
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            if full_response:
                conversation_history.append({'role': 'user', 'content': message})
                conversation_history.append({'role': 'assistant', 'content': full_response})
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            if user:
                asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent='guided', latency_ms=result['latency_ms'], cost_report=cost_report.to_dict(), cost_usd=cost_report.compute_total()))
            return result
        if intent == 'chart_recall':
            recall_usage_out: dict = {}
            full_response = ''
            try:
                async for token in claude_service.stream_chart_recall_response(message, conversation_history, usage_out=recall_usage_out):
                    full_response += token
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                result['error'] = str(e)
            if 'usage' in recall_usage_out:
                cost_report.formatting = recall_usage_out['usage']
            full_response = _run_proseonly_validators(full_response, 'chart_recall (debug)')
            result['full_response'] = full_response
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            if full_response:
                conversation_history.append({'role': 'user', 'content': message})
                conversation_history.append({'role': 'assistant', 'content': full_response})
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            return result
        if intent == 'educational':
            edu_usage_out: dict = {}
            full_response = ''
            try:
                async for token in claude_service.stream_educational_response(message, conversation_history, usage_out=edu_usage_out):
                    full_response += token
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                result['error'] = str(e)
            if 'usage' in edu_usage_out:
                cost_report.formatting = edu_usage_out['usage']
            full_response = _run_proseonly_validators(full_response, 'educational (debug)')
            result['full_response'] = full_response
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            if full_response:
                conversation_history.append({'role': 'user', 'content': message})
                conversation_history.append({'role': 'assistant', 'content': full_response})
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            return result
        if intent == 'comp_search':
            full_response = ''
            async for ev in _run_comp_search(message=message, classification=classification, conversation_history=conversation_history):
                if isinstance(ev, dict):
                    if ev.get('type') == 'comp_metadata':
                        result['query_id'] = ev['content']['query_id']
                        result['metadata'] = ev['content']
                    continue
                full_response += ev
            full_response = _run_proseonly_validators(full_response, 'comp_search (debug)')
            result['full_response'] = full_response
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            if full_response:
                conversation_history.append({'role': 'user', 'content': message})
                conversation_history.append({'role': 'assistant', 'content': full_response})
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            return result
        if intent == 'property_report':
            full_response = ''
            async for token in _run_property_report(message=message, classification=classification):
                full_response += token
            full_response = _run_proseonly_validators(full_response, 'property_report (debug)')
            result['full_response'] = full_response
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            if full_response:
                conversation_history.append({'role': 'user', 'content': message})
                conversation_history.append({'role': 'assistant', 'content': full_response})
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            return result
        if intent == 'realtor_search':
            full_response = ''
            async for token in _run_realtor_search(message=message, classification=classification):
                full_response += token
            result['full_response'] = full_response
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            if full_response:
                conversation_history.append({'role': 'user', 'content': message})
                conversation_history.append({'role': 'assistant', 'content': full_response})
                await cache_service.update_session_history(session_id, conversation_history, user_id=user_id)
            return result
        try:
            _ws6a_scope_changed = detect_location_change(prior_assistant_dsl(conversation_history), message) is not None
            _market_filters = _resolve_turn_market_filters(message=message, prior_market_filters=getattr(prior_state, 'market_filters', None) if prior_state else None, current_market_filters=classification.get('market_filters') if isinstance(classification, dict) else None, classification=classification, scope_changed=_ws6a_scope_changed)
            _scope_directive: str | None = _region_directive
            _switched_from_state: str | None = None
            _dsl_history = conversation_history
            if _region_directive:
                logger.info('B1 region scope: routing sub-state directive via the trusted channel (session=%s)', session_id)
            _prior_dsl_scope = prior_assistant_dsl(conversation_history)
            _new_state = detect_location_change(_prior_dsl_scope, message)
            if _new_state:
                _prior_state_code = extract_dsl_state(_prior_dsl_scope)
                _switched_from_state = _prior_state_code
                if not _scope_directive:
                    _scope_directive = build_scope_directive(_new_state)
                _dsl_history = drop_prior_state_turns(conversation_history, _prior_state_code)
                logger.info('Context-bleed fix: user switched %s -> %s; re-scoping DSL (session=%s)', _prior_state_code, _new_state, session_id)
            if augmented_message == message:
                if _new_state:
                    pass
                else:
                    from services.scope_inheritance import build_inheritance_directive
                    _scope_directive = build_inheritance_directive(_prior_dsl_scope, message)
                    if _scope_directive:
                        logger.info('V1 state inheritance: anchoring DSL to prior state (debug, session=%s)', session_id)
            _parcel_inv = bool(classification.get('parcel_inventory')) if isinstance(classification, dict) else False
            if _parcel_inv:
                _rsn = classification.get('reason') or '' if isinstance(classification, dict) else ''
                logger.info('routing → PARCEL RECORDS (main_data_index): parcel_inventory=true [reason=%s] (debug, session=%s)', _rsn[:160], session_id)
            _price_trend = bool(classification.get('price_trend')) if isinstance(classification, dict) else False
            _population_query = bool(classification.get('population_query')) if isinstance(classification, dict) else False
            _listing_shape = bool(classification.get('listing_shape')) if isinstance(classification, dict) else False
            dsl, error_msg, dsl_usages, dsl_fail_detail = await self._generate_with_correction(augmented_message, _dsl_history, market_filters=_market_filters, scope_directive=_scope_directive, parcel_inventory=_parcel_inv, price_trend=_price_trend, population_query=_population_query, listing_shape=_listing_shape)
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            result['status'] = 'error'
            result['error'] = str(e)
            cost_report.dsl_attempts = []
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, '[pipeline error: api_error during DSL generation]')
            return result
        cost_report.dsl_attempts = dsl_usages
        result['dsl'] = dsl
        if error_msg:
            result['status'] = 'error'
            result['error'] = error_msg
            result['error_detail'] = dsl_fail_detail or error_msg
            result['full_response'] = error_msg
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, f'[pipeline error: dsl_error — {error_msg[:200]}]')
            return result
        _nonexistent_msg = ElasticsearchService.detect_nonexistent_county(dsl)
        if _nonexistent_msg:
            logger.info('F8a (debug): declining nonexistent-county query: %s', _nonexistent_msg[:120])
            result['full_response'] = _nonexistent_msg
            result['cost'] = cost_report.to_dict()
            result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
            await _remember_turn_in_cache(session_id, user_id, message, conversation_history, _nonexistent_msg)
            return result
        uses_pop_index = es_service.dsl_targets_population_index(dsl)
        _parcel_intent = bool(classification.get('parcel_inventory')) if isinstance(classification, dict) else False
        uses_parcel_index = not uses_pop_index and es_service.dsl_targets_parcel_index(dsl, _parcel_intent)
        if uses_parcel_index:
            dsl = es_service.ensure_parcel_min_doc_count(dsl, message)
            dsl = es_service.rewrite_parcel_acreage_field(dsl)
        from services import region_scope as _region_scope
        if uses_parcel_index:
            dsl = _region_scope.apply_region_scope(dsl, message)
        elif uses_pop_index:
            dsl = _region_scope.apply_region_scope(dsl, message, fips_field='fips', fips_as_int=True)
        else:
            dsl = _region_scope.apply_region_scope(dsl, message, state_field='state', county_field='county_name')
        dsl = es_service.ensure_dom_excludes_zero_sentinel(dsl)

        async def _execute_routed_dbg(_dsl: dict):
            if uses_pop_index:
                logger.info('Pipeline (debug): routing to census_population index')
                return await es_service.execute_population_query(_dsl, settings.request_timeout_seconds)
            if uses_parcel_index:
                logger.info('Pipeline (debug): routing to main_data_index (parcel inventory, #3)')
                return await es_service.execute_main_data_index_query(_dsl, settings.request_timeout_seconds)
            _primary_dsl, _rollup_dsl = ElasticsearchService.split_listing_rollup_dsl(_dsl)
            _res = await es_service.execute_query(_primary_dsl, settings.request_timeout_seconds)
            if _rollup_dsl is not None:
                try:
                    _rollup_res = await es_service.execute_query(_rollup_dsl, settings.request_timeout_seconds)
                    if isinstance(_res, dict) and isinstance(_rollup_res, dict):
                        _res['_county_rollup'] = _rollup_res.get('aggregations') or {}
                except Exception as _e:
                    logger.info('A1 rollup query failed, debug (degrading): %s', _e)
            _zfb = await _maybe_zip_level_fallback(_dsl, _res, es_service, timeout_seconds=settings.request_timeout_seconds)
            return _zfb if _zfb is not None else _res
        try:
            from services.census_primary_guard import CENSUS_PRIMARY_DIRECTIVE, dsl_has_census_side, needs_census_primary_retry
            _mm_dbg = classification.get('metrics_mentioned') if isinstance(classification, dict) else None
            if needs_census_primary_retry(message, _mm_dbg, dsl):
                logger.info('census-primary guard (debug): density filter missing — regenerating')
                _cpdsl, _cperr, _cpusages, _ = await self._generate_with_correction(augmented_message, conversation_history, market_filters=_market_filters, seed_error=CENSUS_PRIMARY_DIRECTIVE, parcel_inventory=_parcel_inv, price_trend=_price_trend, listing_shape=_listing_shape)
                cost_report.dsl_attempts = (cost_report.dsl_attempts or []) + (_cpusages or [])
                if _cpdsl is not None and (not _cperr) and dsl_has_census_side(_cpdsl):
                    dsl = _cpdsl
                    uses_pop_index = es_service.dsl_targets_population_index(dsl)
                    logger.info('census-primary guard (debug): regenerated DSL carries the density filter (uses_pop_index recomputed -> %s)', uses_pop_index)
        except Exception as _cpexc:
            logger.warning('census-primary guard (debug) failed (non-fatal): %s', _cpexc)
        try:
            es_results = await _execute_routed_dbg(dsl)
        except Exception as e:
            if ElasticsearchService.is_aggregation_parse_error(e):
                logger.info('F1 (debug): ES parse-400 — regenerating DSL with server error: %s', str(e)[:200])
                try:
                    _rdsl, _rerr, _rusages, _ = await self._generate_with_correction(augmented_message, conversation_history, market_filters=_market_filters, seed_error=str(e), parcel_inventory=_parcel_inv, price_trend=_price_trend, listing_shape=_listing_shape)
                    cost_report.dsl_attempts = (cost_report.dsl_attempts or []) + (_rusages or [])
                except Exception as _rexc:
                    logger.warning('F1 (debug) regeneration raised: %s', _rexc)
                    _rdsl, _rerr = (None, str(_rexc))
                if _rdsl is not None and (not _rerr):
                    try:
                        es_results = await _execute_routed_dbg(_rdsl)
                        dsl = _rdsl
                        e = None
                        logger.info('F1 (debug): regenerated DSL executed cleanly after parse-400')
                    except Exception as _e2:
                        e = _e2
            if e is not None and ElasticsearchService.is_query_too_complex_error(e):
                logger.info('Fix B+ (debug): ES too-complex — regenerating a simpler DSL: %s', str(e)[:200])
                _simplify_hint = "The previous query was too complex for the database to run in one pass (search_phase_execution_exception). Rebuild it SIMPLER while keeping the user's core intent: drop one secondary sub-aggregation or filter, reduce aggregation nesting, or narrow the geography to fewer counties."
                try:
                    _cdsl, _cerr, _cusages, _ = await self._generate_with_correction(augmented_message, conversation_history, market_filters=_market_filters, seed_error=_simplify_hint, parcel_inventory=_parcel_inv, price_trend=_price_trend, listing_shape=_listing_shape)
                    cost_report.dsl_attempts = (cost_report.dsl_attempts or []) + (_cusages or [])
                except Exception as _cexc:
                    logger.warning('Fix B+ (debug) regeneration raised: %s', _cexc)
                    _cdsl, _cerr = (None, str(_cexc))
                if _cdsl is not None and (not _cerr):
                    try:
                        es_results = await _execute_routed_dbg(_cdsl)
                        dsl = _cdsl
                        e = None
                        logger.info('Fix B+ (debug): simpler DSL executed cleanly after too-complex')
                    except Exception as _e3:
                        e = _e3
            if e is not None and ElasticsearchService.is_transient_timeout_error(e):
                logger.info('B08 (debug): ES timeout — re-running the same DSL once: %s', str(e)[:200])
                await asyncio.sleep(_ES_TIMEOUT_RETRY_BACKOFF_S)
                try:
                    es_results = await _execute_routed_dbg(dsl)
                    e = None
                    logger.info('B08 (debug): same DSL succeeded on the timeout retry')
                except Exception as _e4:
                    e = _e4
            if e is not None:
                result['status'] = 'error'
                result['error'] = f'ES query failed: {e}'
                result['cost'] = cost_report.to_dict()
                result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
                await _remember_turn_in_cache(session_id, user_id, message, conversation_history, f'[pipeline error: es_error — {str(e)[:200]}]')
                return result
        cross_payload_dbg = await _maybe_cross_index_followup(es_results, uses_pop_index, classification, settings.request_timeout_seconds)
        if cross_payload_dbg is not None:
            logger.info('Cross-index (debug): formatter will receive merged payload (%d FIPS)', cross_payload_dbg.get('fips_count', 0))
            es_results = cross_payload_dbg
            result['cross_index'] = {'fips_count': cross_payload_dbg.get('fips_count', 0), 'metrics_mentioned': cross_payload_dbg.get('metrics_mentioned', [])}
        else:
            reverse_filtered_dbg = await _maybe_reverse_cross_index_filter(es_results, uses_pop_index, classification, dsl, settings.request_timeout_seconds)
            if reverse_filtered_dbg is not None:
                es_results = reverse_filtered_dbg
                result['reverse_cross_index'] = {'fips_count': reverse_filtered_dbg.get('_reverse_cross_index_fips_count', 0), 'filter': reverse_filtered_dbg.get('_reverse_cross_index_filter', {})}
        es_results = await _filter_listings_with_refetch(es_results, dsl, _execute_routed_dbg)
        if include_raw_es:
            try:
                result['raw_es_results_pre_annotation'] = _phase21b_snapshot_es(es_results)
            except Exception as e:
                logger.warning('Phase 21.B raw snapshot (pre-annotation) failed: %s (non-fatal — continuing pipeline)', e)
                result['raw_es_results_pre_annotation'] = {'_error': f'snapshot failed: {str(e)[:200]}'}
        _annotate_all_fips_buckets(es_results)
        _precompute_census_derived(es_results)
        _primary_metric_dbg = _derive_primary_metric_from_classification(classification)
        from services.narrow_table_header import injectable_metrics as _injectable_metrics_fn
        _requested_metrics_dbg = _injectable_metrics_fn(classification.get('metrics_mentioned') if isinstance(classification, dict) else None, _primary_metric_dbg)
        if include_raw_es:
            try:
                result['raw_es_results_post_annotation'] = _phase21b_snapshot_es(es_results)
            except Exception as e:
                logger.warning('Phase 21.B raw snapshot (post-annotation) failed: %s (non-fatal — continuing pipeline)', e)
                result['raw_es_results_post_annotation'] = {'_error': f'snapshot failed: {str(e)[:200]}'}
        query_id = uuid.uuid4().hex
        try:
            if isinstance(es_results, dict) and _primary_metric_dbg:
                es_results.setdefault('_primary_metric', _primary_metric_dbg)
            if isinstance(es_results, dict) and _requested_metrics_dbg:
                es_results.setdefault('_requested_metrics', _requested_metrics_dbg)
            await dsl_cache_service.set(query_id, dsl, es_results)
            result['query_id'] = query_id
            metadata_event = _build_query_metadata_event(query_id, es_results, uses_pop_index=uses_pop_index, dsl=dsl, market_filters=_market_filters, population_filter=classification.get('population_filter') if isinstance(classification, dict) else None)
            if metadata_event is not None:
                result['metadata'] = metadata_event
        except Exception as e:
            logger.warning('Phase 14b.0 (debug): dsl_cache.set failed for query_id=%s: %s (non-fatal)', query_id[:8], e)
        fmt_usage_out: dict = {}
        full_response = ''
        _derived_dbg = compute_derived_metrics(dsl, es_results)
        if _derived_dbg and ((es_results or {}).get('hits') or {}).get('hits'):
            logger.info('derived_metrics (debug) suppressed: hits are the rendered surface (hybrid DSL); %d bucket group(s) withheld', len(_derived_dbg))
            _derived_dbg = {}
        if _derived_dbg:
            logger.info('derived_metrics (debug) computed: keys=%s inputs=%s', list(_derived_dbg.keys()), _derived_dbg.get('inputs') or {k: v.get('inputs') for k, v in _derived_dbg.get('by_county', {}).items()})
        from services.render_truth_set import build_truth_set
        try:
            _render_truth_dbg = build_truth_set(es_results, classification, derived_metrics=_derived_dbg, is_zip_level=_is_zip_render(dsl, es_results))
            logger.info('Phase 10.2 truth set (debug): %d counties (pre-filter %d), metrics=%s', len(_render_truth_dbg.counties), _render_truth_dbg.pre_filter_count, _render_truth_dbg.metrics_in_scope)
        except Exception as e:
            logger.warning('Phase 10.2 truth set build failed (debug): %s', e)
            _render_truth_dbg = None
        _truth_fips_dbg: list[str] | None = None
        if _render_truth_dbg is not None and _render_truth_dbg.counties:
            _truth_fips_dbg = [str(c.fips) for c in _render_truth_dbg.counties if getattr(c, 'fips', None)]
            if _truth_fips_dbg and isinstance(es_results, dict):
                es_results['_truth_fips'] = _truth_fips_dbg
        _display_cap_dbg = _resolve_display_cap(message, classification)
        _comp_matrix_dbg, _comp_matrix_dbg_spec = _maybe_comparison_matrix(es_results, prior_state, _derived_dbg, message=message, state_hint=_derive_state_hint(dsl, classification), primary_metric=_primary_metric_dbg, key_kind='zip' if _is_zip_render(dsl, es_results) else None, status_hint=_status_hint_from_dsl(dsl) if isinstance(dsl, dict) else None, display_cap=_display_cap_dbg, dsl=dsl if isinstance(dsl, dict) else None)
        _comp_matrix_dbg_force_emit = _comp_matrix_dbg is not None and _should_force_comparison_matrix(message, es_results) and (prior_state.decision_stage != DecisionStage.comparing) and (not _price_trend)
        _market_table_dbg: str | None = None
        try:
            _market_table_dbg = await _maybe_build_market_analysis_table(message, dsl, settings.request_timeout_seconds)
            if _market_table_dbg is not None:
                logger.info('Phase 9.9 (debug): built deterministic market analysis table')
        except Exception as e:
            logger.warning('Phase 9.9 (debug) build failed (non-fatal): %s', e)
        _single_county_snapshot_dbg: str | None = None
        if settings.single_county_snapshot_enabled and _market_table_dbg is None:
            try:
                _single_county_snapshot_dbg = _maybe_build_single_county_snapshot(classification=classification, dsl=dsl, results=es_results, derived=_derived_dbg, price_trend=_price_trend)
            except Exception as e:
                logger.warning('WS3-L3 (debug) snapshot build failed (non-fatal): %s', e)
        _county_ranking_block_dbg: str | None = None
        if settings.deterministic_ranking_enabled and _market_table_dbg is None and (_single_county_snapshot_dbg is None):
            try:
                _county_ranking_block_dbg = _maybe_build_county_ranking_answer(classification=classification, dsl=dsl, results=es_results, derived=_derived_dbg, price_trend=_price_trend, primary_metric=_primary_metric_dbg, render_truth=_render_truth_dbg, injected_metrics=_requested_metrics_dbg, requested_metrics=classification.get('metrics_mentioned') if isinstance(classification, dict) else None, display_cap=_display_cap_dbg, state_hint=_derive_state_hint(dsl, classification))
                if _county_ranking_block_dbg is not None:
                    _scope_lead_dbg = build_scope_verdict(message, dsl)
                    if _scope_lead_dbg:
                        _county_ranking_block_dbg = f'{_scope_lead_dbg}\n\n{_county_ranking_block_dbg}'
            except Exception as e:
                logger.warning('deterministic ranking (debug) build failed (non-fatal): %s', e)

        def _build_table_block_dbg_lazy() -> tuple[Optional[str], bool]:
            block = _build_streaming_table_block(es_results, truth_set=_render_truth_dbg, state_hint=_derive_state_hint(dsl, classification), dsl=dsl if isinstance(dsl, dict) else None, primary_metric=_primary_metric_dbg, injected_metrics=_requested_metrics_dbg, derived_metrics=_derived_dbg, requested_metrics=classification.get('metrics_mentioned') if isinstance(classification, dict) else None, classification=classification, display_cap=_display_cap_dbg)
            if uses_parcel_index:
                block = _relabel_count_header_for_parcels(block)
            if not block:
                _trend_ctx_dbg = price_trend_summary(es_results, dsl if isinstance(dsl, dict) else None)
                if _trend_ctx_dbg:
                    return (_trend_ctx_dbg, True)
            else:
                from services.table_renderer import append_descriptive_aux_columns
                block = append_descriptive_aux_columns(block, es_results)
            return (block, False)
        _trend_prose_dbg = None
        _render_kind_dbg, _rendered_markdown_dbg = _select_rendered_markdown(market_table=_market_table_dbg, comp_matrix=_comp_matrix_dbg, comp_matrix_force_emit=_comp_matrix_dbg_force_emit, single_county_snapshot=_single_county_snapshot_dbg, county_ranking_block=_county_ranking_block_dbg, build_table_block=_build_table_block_dbg_lazy)
        _table_block_dbg = _rendered_markdown_dbg if _render_kind_dbg in (_RENDER_KIND_TREND, _RENDER_KIND_FORMATTER) else None
        if _render_kind_dbg == _RENDER_KIND_TREND:
            _trend_prose_dbg = price_trend_prose(es_results, dsl if isinstance(dsl, dict) else None)
        _render_universe_dbg: Optional[int] = None
        if _render_kind_dbg == _RENDER_KIND_FORMATTER:
            _render_universe_dbg = len(_truth_fips_dbg) if _truth_fips_dbg else (result.get('metadata') or {}).get('total')
        elif _render_kind_dbg in (_RENDER_KIND_COMP_MATRIX, _RENDER_KIND_RANKING):
            _render_universe_dbg = (result.get('metadata') or {}).get('total')
        if result.get('metadata') is not None:
            _stamp_metadata_from_render(result['metadata'], _rendered_markdown_dbg, cache_ok=True, universe=_render_universe_dbg)
            if _truth_fips_dbg:
                try:
                    await dsl_cache_service.set(query_id, dsl, es_results)
                except Exception as e:
                    logger.warning('WS-C (debug): truth-fips re-cache failed for query_id=%s: %s (non-fatal)', query_id[:8], e)
        _dossier_block_dbg: str | None = None
        _length_hint_dbg: str | None = None
        _confidence_note_dbg: str | None = None
        try:
            from services.dossier import compute_confidence_note, compute_length_hint, dossier_to_prompt_block, load_for_user
            _effective_dbg = {}
            if user and user.id is not None and (user.id >= 0):
                _effective_dbg = await history_service.get_effective_user_state(user.id)
                _dossier_row_dbg = await load_for_user(user.id)
                _session_entities_dbg = set()
                _session_entities_dbg.update(prior_state.entities_discussed or [])
                import re as _re_dbg
                for _tok in _re_dbg.findall('\\b([A-Z]{2})\\b', message):
                    _session_entities_dbg.add(_tok)
                _dossier_block_dbg = dossier_to_prompt_block(_dossier_row_dbg, session_entities=_session_entities_dbg)
            _length_hint_dbg = compute_length_hint(message, _effective_dbg)
            _confidence_note_dbg = compute_confidence_note(es_results)
        except Exception as e:
            logger.warning('Phase 6 debug-path hint assembly failed: %s', e)
        _applied_filters_dbg = summarize_dsl_filters(dsl)
        if uses_parcel_index:
            _pt_dbg = _parcel_threshold_from_dsl(dsl)
            if _pt_dbg:
                _applied_filters_dbg = (_applied_filters_dbg + ', ' if _applied_filters_dbg else '') + f'≥{_pt_dbg:,} parcels per county'
        _portal_link_dbg = build_portal_link(extract_portal_link_filters(dsl))
        _constraint_warning_dbg = es_results.get('_constraint_warning') if isinstance(es_results, dict) else None
        if _constraint_warning_dbg:
            full_response += f'_{_constraint_warning_dbg}_\n\n'
        _current_qt_dbg = detect_query_type_from_results(es_results)
        if _render_kind_dbg == _RENDER_KIND_MARKET_TABLE:
            lead_in = "Here's the full Market Analysis matrix — acreage tier rows × time-window columns, mirroring the Market Intelligence platform view:\n\n"
            full_response += lead_in + _market_table_dbg
        elif _render_kind_dbg == _RENDER_KIND_COMP_MATRIX:
            lead_in = _matrix_force_emit_lead_in(dsl, uses_parcel_index, display_cap=_display_cap_dbg)
            trailer = _matrix_force_emit_trailer(_comp_matrix_dbg, uses_parcel_index)
            full_response += lead_in + _comp_matrix_dbg + trailer
            logger.info('Phase 9.10.1 (debug): short-circuited formatter, emitted comparison matrix verbatim')
        elif _render_kind_dbg == _RENDER_KIND_SNAPSHOT:
            full_response += _single_county_snapshot_dbg
            logger.info('WS3-L3 (debug): emitted single-county snapshot verbatim')
        elif _render_kind_dbg == _RENDER_KIND_RANKING:
            full_response += _county_ranking_block_dbg
            logger.info('deterministic ranking (debug): emitted county ranking verbatim')
        else:
            _prior_assistant_msg_dbg: str | None = None
            _prior_assistant_dsl_dbg: dict | None = None
            if conversation_history:
                for h in reversed(conversation_history):
                    if isinstance(h, dict) and h.get('role') == 'assistant':
                        _prior_assistant_msg_dbg = h.get('content')
                        _candidate_dbg = h.get('dsl')
                        _prior_assistant_dsl_dbg = _candidate_dbg if isinstance(_candidate_dbg, dict) else None
                        break
            _frustration_verdict_dbg = build_frustration_verdict(message, _prior_assistant_msg_dbg, prior_dsl=_prior_assistant_dsl_dbg)
            if _frustration_verdict_dbg is not None:
                logger.info('Phase 9.14/9.21 frustration verdict (debug): filters=%s any_present=%s any_missing=%s source=%s', _frustration_verdict_dbg.get('filters'), _frustration_verdict_dbg.get('any_present'), _frustration_verdict_dbg.get('any_missing'), _frustration_verdict_dbg.get('source'))
            _pivoted_dbg = is_query_type_pivot(prior_state, _current_qt_dbg)
            if _pivoted_dbg or _scope_directive:
                logger.info('Phase 14c reset (debug): pivot=%s location_switch=%s (%s -> %s, session=%s)', _pivoted_dbg, bool(_scope_directive), prior_state.query_type, _current_qt_dbg, session_id)
                _formatter_history_dbg = strip_chart_markers_from_history(conversation_history)
                if _switched_from_state:
                    _formatter_history_dbg = drop_prior_state_turns(_formatter_history_dbg, _switched_from_state)
                _formatter_state_dbg = prior_state.with_pivot_reset()
                _formatter_dossier_dbg = None
            else:
                _formatter_history_dbg = conversation_history
                _formatter_state_dbg = prior_state
                _formatter_dossier_dbg = _dossier_block_dbg
            _sold_dom_context_dbg = await _maybe_active_listing_sold_dom_followup(classification, dsl, es_service, timeout_seconds=settings.request_timeout_seconds)
            _dbg_index_ctx = 'cross_index' if isinstance(es_results, CrossIndexResults) else 'census_population' if uses_pop_index else 'main_data_index' if uses_parcel_index else None
            from services.leaders_summary import leaders_line as _leaders_line
            _leaders_dbg = _leaders_line(es_results, classification, _dbg_index_ctx, table_markdown=_table_block_dbg)
            _formatter_lead_line_dbg = _formatter_ranking_lead_line(classification=classification, dsl=dsl, results=es_results, price_trend=_price_trend, primary_metric=_primary_metric_dbg, table_markdown=_table_block_dbg)
            _buf_dbg = ''
            try:
                async for token in claude_service.stream_formatted_response(message, es_results, conversation_history=_formatter_history_dbg, usage_out=fmt_usage_out, index_context='cross_index' if isinstance(es_results, CrossIndexResults) else 'census_population' if uses_pop_index else 'main_data_index' if uses_parcel_index else None, state=_formatter_state_dbg.to_prompt_block(), comparison_matrix=_comp_matrix_dbg, dossier_context=_formatter_dossier_dbg, length_hint=_length_hint_dbg, confidence_note=_confidence_note_dbg, derived_metrics=_derived_dbg, applied_filters=_applied_filters_dbg, portal_link=_portal_link_dbg, frustration_verdict=_frustration_verdict_dbg, render_truth_set=_render_truth_dbg, precomputed_table_block=_table_block_dbg, total_row_count=_render_universe_dbg, display_cap=_display_cap_dbg, price_trend_context=_trend_prose_dbg, sold_dom_context=_sold_dom_context_dbg, user_preferences=_effective_dbg or None, lead_line=build_scope_verdict(message, dsl) or (parcel_filter_summary(dsl) if uses_parcel_index else _formatter_lead_line_dbg), leaders=_leaders_dbg):
                    _buf_dbg += token
                if _leaders_dbg and _buf_dbg.strip():
                    try:
                        from services import prose_county_guard as _pcg_dbg
                        _buf_dbg, _off_dbg = _pcg_dbg.guard_prose(_buf_dbg, extract_table_entity_names(_buf_dbg), _derive_state_hint(dsl, classification))
                        if _off_dbg:
                            logger.warning('Live-QA A1 (debug): stripped off-table county claim(s) from metric-ranking prose: %s', sorted(_off_dbg))
                    except Exception as _guard_err_dbg:
                        logger.warning('Live-QA A1 (debug) prose guard failed: %s', _guard_err_dbg)
                full_response += _buf_dbg
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                logger.warning('debug formatter API error: %s', e)
                result['error'] = str(e)
                if not full_response.strip():
                    full_response = _api_error_message(e)
                result['status'] = 'done'
        if 'usage' in fmt_usage_out:
            cost_report.formatting = fmt_usage_out['usage']
        from services.ppa_validator import maybe_append_warning
        full_response, _ppa_findings_dbg = maybe_append_warning(full_response)
        result['ppa_validator_findings'] = [{'value_usd': f.value_usd, 'qualified': f.qualified} for f in _ppa_findings_dbg]
        try:
            from services.honesty_gate import check_honesty_drift
            _honesty_report_dbg = check_honesty_drift(full_response, truth_set=_render_truth_dbg, derived_metrics=_derived_dbg)
            result['honesty_drift_contradictions'] = [{'county': c.county_name, 'denial_phrase': c.denial_phrase, 'metrics_present': list(c.metrics_present)} for c in _honesty_report_dbg.contradictions]
            if _honesty_report_dbg.contradictions:
                logger.error('Phase 14c.2.A honesty drift (debug): %d contradictions — %s', len(_honesty_report_dbg.contradictions), [(c.county_name, c.denial_phrase) for c in _honesty_report_dbg.contradictions])
                full_response = _honesty_report_dbg.corrected_response
        except Exception as e:
            logger.warning('Phase 14c.2.A honesty gate failed (debug, non-fatal): %s', e)
            result['honesty_drift_contradictions'] = []
        try:
            from services.prose_precision_validator import check_prose_precision
            _precision_drifts_dbg = check_prose_precision(full_response)
            result['prose_precision_drifts'] = [{'metric_kind': d.mention.metric_kind, 'raw_value': d.mention.raw_value, 'decimals_in_prose': d.mention.decimals_in_prose, 'contract_decimals': d.contract_decimals, 'drift_type': d.drift_type, 'note': d.note} for d in _precision_drifts_dbg]
            if _precision_drifts_dbg:
                logger.warning('Phase 14c.2.B prose precision drift (debug): %d cases — %s', len(_precision_drifts_dbg), [d.note for d in _precision_drifts_dbg[:5]])
        except Exception as e:
            logger.warning('Phase 14c.2.B validator failed (debug, non-fatal): %s', e)
            result['prose_precision_drifts'] = []
        try:
            full_response, _r3_notes_dbg = scrub_narrator_fabrication(full_response, _table_block_dbg)
            if _r3_notes_dbg:
                logger.warning('R3 scrub (debug path): %s', _r3_notes_dbg)
        except Exception as e:
            logger.warning('R3 scrub_narrator_fabrication failed (debug, non-fatal): %s', e)
        try:
            from services.filter_footer_enforcer import ensure_filters_footer as _ensure_filters_footer_dbg, is_footer_present as _is_footer_present_dbg
            _footer_was_present_dbg = _is_footer_present_dbg(full_response)
            full_response = _ensure_filters_footer_dbg(full_response, dsl)
            if not _footer_was_present_dbg and _is_footer_present_dbg(full_response):
                logger.info('Phase 45i filter-footer enforcer (debug): Sonnet dropped the footer on this turn; enforcer appended canonical version.')
        except Exception as e:
            logger.warning('Phase 45i filter-footer enforcer (debug) failed (non-fatal): %s', e)
        try:
            from services.quantity_governors import append_governor_notes
            from services.unrendered_metrics import append_unrendered_note
            full_response = append_governor_notes(full_response, dsl, es_results, message)
            full_response = append_unrendered_note(full_response, classification.get('metrics_mentioned') if isinstance(classification, dict) else None)
        except Exception as e:
            logger.warning('PR-W4 governor disclosure (debug) failed (non-fatal): %s', e)
        try:
            from services.banned_phrase_validator import scan as _scan_banned_dbg, replace as _replace_banned_dbg
            _banned_dbg_findings = _scan_banned_dbg(full_response)
            if _banned_dbg_findings:
                logger.warning('Phase 40 banned phrase (debug): %d slipped — %s', len(_banned_dbg_findings), [f.phrase for f in _banned_dbg_findings[:5]])
                full_response = _replace_banned_dbg(full_response)
            full_response = strip_offsite_map_suggestion(full_response)
            if settings.number_grounding_gate_enabled:
                from services.dynamic_redaction_rules import build_dynamic_rules as _bdr_dbg, compute_turn_redaction_params as _ctrp_dbg
                from services.number_grounding_gate import compute_allowed_numbers as _can_dbg, mirror_grounding_pass as _mgp_dbg
                _trim_dbg = claude_service._trim_es_results(es_results)
                if _derived_dbg:
                    _trim_dbg['derived_metrics'] = _derived_dbg
                _extra_rows_dbg = None
                if isinstance(es_results, dict) and es_results.get('_cross_index'):
                    from services.cross_index_merge import merge_cross_index_buckets
                    _extra_rows_dbg = merge_cross_index_buckets(es_results)
                _allowed_dbg = _can_dbg(table_markdown=_table_block_dbg, trimmed_payload=_trim_dbg, message=message, user_filters=_render_truth_dbg.user_filters if _render_truth_dbg is not None else None, metadata_event=None, dsl=dsl if isinstance(dsl, dict) else None, extra_rows=_extra_rows_dbg)
                if not settings.sentence_number_gate_enabled or intent == 'comp_search':
                    _allowed_dbg = None
                _params_dbg = _ctrp_dbg(message=message, conversation_history=conversation_history, status_hint=_status_hint_from_dsl(dsl) if isinstance(dsl, dict) else None, current_allowed_dollars=_allowed_dbg.dollars, current_allowed_percents=_allowed_dbg.percents, statuses_present=_statuses_in_results(es_results))
                full_response = _mgp_dbg(full_response, _bdr_dbg(_params_dbg), _allowed_dbg)
                from services.number_grounding_gate import AbsentFieldGuard as _AFG
                _af_dbg = [n for n, keys in (('buildability', ('buildability_total_perc', 'buildability_area')), ('road_frontage', ('road_frontage',))) if not any((k in json.dumps(es_results) for k in keys))] if isinstance(es_results, dict) else []
                if _af_dbg:
                    _g = _AFG(tuple(_af_dbg))
                    full_response = _g.feed(full_response) + _g.flush()
        except Exception as e:
            logger.warning('Phase 40 banned-phrase scan (debug) failed (non-fatal): %s', e)
        _chart_specs_dbg: list = []
        try:
            _cls_metrics_dbg = classification.get('metrics_mentioned') if isinstance(classification, dict) else None
            _chart_table_keys_dbg: set[str] | None = None
            if _comp_matrix_dbg is not None:
                _chart_table_keys_dbg = extract_table_entity_names(_comp_matrix_dbg)
                if not _chart_table_keys_dbg:
                    _chart_table_keys_dbg = None
            elif _county_ranking_block_dbg is not None:
                _rk_md_dbg = es_results.get('_deterministic_ranking_table_md') if isinstance(es_results, dict) else None
                _chart_table_keys_dbg = extract_table_entity_names(_rk_md_dbg) if _rk_md_dbg else None
                if not _chart_table_keys_dbg:
                    _chart_table_keys_dbg = None
            elif _table_block_dbg is not None:
                _chart_table_keys_dbg = extract_table_entity_names(_table_block_dbg)
                if not _chart_table_keys_dbg:
                    _chart_table_keys_dbg = None
            from services.render_emit import chart_to_chartjs as _chart_to_chartjs_dbg
            if await _chart_supp.charts_suppressed(history_service, user_id, message):
                _chart_specs_dbg = []
            else:
                _chart_specs_dbg = build_charts(es_results, truth_set=_render_truth_dbg, dsl=dsl, metrics_mentioned=_cls_metrics_dbg, table_keys=_chart_table_keys_dbg, period_days=resolve_mos_window(dsl), primary_metric=_primary_metric_dbg, key_kind='zip' if _is_zip_render(dsl, es_results) else None)
            result['charts'] = [_chart_to_chartjs_dbg(spec) for spec in _chart_specs_dbg]
            if isinstance(es_results, dict):
                es_results['_chart_specs'] = _chart_specs_dbg
        except Exception as e:
            logger.warning('Phase 45i debug-path chart build failed (non-fatal): %s', e)
            result['charts'] = []
        try:
            from services import render_contracts as _rc_dbg
            from services.render_contracts.framework import run_all as _run_inv_dbg
            from services.render_context import RenderContext, derive_primary_metric
            if len(_rc_dbg.registry) == 0:
                import services.render_contracts.filter_footer
                import services.render_contracts.portal_link_footer
                import services.render_contracts.no_jargon
                import services.render_contracts.no_vacant_filter
                import services.render_contracts.chart_sort_matches_table_sort
                import services.render_contracts.table_contains_filter_metric_column
                import services.render_contracts.caption_math_metric_type_aware
                import services.render_contracts.prose_numeric_claims_match_chart
                import services.render_contracts.top_n_response_has_min_analytical_paragraphs
                import services.render_contracts.default_cta_query_renders_chart
                import services.render_contracts.prose_counties_subset_of_table
            _table_spec_dbg = _comp_matrix_dbg_spec or (es_results.get('_table_spec') if isinstance(es_results, dict) else None)
            _chart_specs_dbg_typed = _chart_specs_dbg
            _ctx_dbg = RenderContext(classification=classification, dsl=dsl or {}, es_response=es_results if isinstance(es_results, dict) else {}, truth_set=_render_truth_dbg, table_spec=_table_spec_dbg, chart_specs=list(_chart_specs_dbg_typed) if isinstance(_chart_specs_dbg_typed, list) else [], prose=full_response, prose_pre_mutation=full_response, primary_metric=_derive_primary_metric_from_classification(classification), source_attributions={})
            _results_dbg, _metrics_dbg = _run_inv_dbg(_ctx_dbg)
            if _ctx_dbg.prose != full_response:
                logger.info('Phase 45j framework (debug) mutated prose: %d invariants, %d mutations applied', _metrics_dbg.invariants_run, _metrics_dbg.mutations_applied)
                full_response = _ctx_dbg.prose
            result['invariant_results'] = [r.model_dump() for r in _results_dbg]
            result['invariant_metrics'] = {'invariants_run': _metrics_dbg.invariants_run, 'failures': _metrics_dbg.failures, 'mutations_applied': _metrics_dbg.mutations_applied, 'blocked': _metrics_dbg.blocked, 'mutator_pass_ms': round(_metrics_dbg.mutator_pass_ms, 1), 'log_pass_ms': round(_metrics_dbg.log_pass_ms, 1), 'block_pass_ms': round(_metrics_dbg.block_pass_ms, 1)}
            _failures_dbg = [r for r in _results_dbg if not r.passed]
            if _failures_dbg:
                _log_dbg = logger.error if _metrics_dbg.blocked else logger.warning
                _log_dbg('Phase 45j framework (debug): %d failure(s)%s: %s', len(_failures_dbg), ' [BLOCKED — a gating contract shipped anyway]' if _metrics_dbg.blocked else '', [(f.invariant_name, f.message[:80]) for f in _failures_dbg[:5]])
        except Exception as e:
            logger.warning('Phase 45j framework (debug) wire-up failed (non-fatal): %s', e, exc_info=True)
            result['invariant_results'] = []
            result['invariant_metrics'] = {}
        result['full_response'] = full_response
        result['cost'] = cost_report.to_dict()
        result['latency_ms'] = int((time.time() - pipeline_start) * 1000)
        await _remember_turn_in_cache(session_id, user_id, message, conversation_history, full_response if full_response else '[pipeline error: empty formatter response]', dsl=dsl)
        if full_response:
            new_exchange = [{'role': 'user', 'content': message}, {'role': 'assistant', 'content': full_response}]
            await _safe_update_state(prior_state, new_exchange, session_id, user_id, current_query_type=_current_qt_dbg, current_market_filters=_market_filters, current_population_filter=classification.get('population_filter') if isinstance(classification, dict) else None)
            if user_id and prior_state.entities_discussed:
                asyncio.create_task(_record_market_interests(user_id, list(prior_state.entities_discussed)))
            if user_id and user_id > 0:
                user_turn_count = sum((1 for h in conversation_history if h.get('role') == 'user'))
                if _should_debounce_dossier(user_turn_count):
                    asyncio.create_task(_safe_update_dossier(user_id, conversation_history))
        if user:
            _cls_metrics = classification.get('metrics_mentioned') if isinstance(classification, dict) else None
            _cls_popfilter = classification.get('population_filter') if isinstance(classification, dict) else None
            _cost_usd = cost_report.compute_total() if cost_report else None
            asyncio.create_task(_safe_save_turn(user_id=user.id, session_id=session_id, user_message=message, assistant_message=full_response, intent=intent, dsl=dsl, latency_ms=result['latency_ms'], cost_report=cost_report.to_dict(), classification_metrics=_cls_metrics, classification_pop_filter=_cls_popfilter, cost_usd=_cost_usd, source='debug', query_metadata=result.get('metadata')))
        return result

    async def _generate_with_correction(self, user_input: str, conversation_history: list[dict], max_retries: int=2, *, market_filters: dict | None=None, seed_error: str | None=None, scope_directive: str | None=None, parcel_inventory: bool=False, price_trend: bool=False, population_query: bool=False, listing_shape: bool=False) -> tuple[dict | None, str | None, list[TokenUsage], str | None]:
        settings = get_settings()
        attempt = 0
        last_error = seed_error
        all_usages: list[TokenUsage] = []
        _anchor_grace_used = False
        while attempt <= max_retries:
            dsl, usage = await claude_service.generate_dsl(user_input=user_input, valid_property_types=es_service.property_types, valid_states=es_service.state_values, conversation_history=conversation_history, previous_error=last_error, scope_directive=scope_directive, parcel_inventory=parcel_inventory, population_query=population_query, listing_shape=listing_shape)
            all_usages.append(usage)
            if dsl is None:
                last_error = 'Failed to generate a query. Please try rephrasing.'
                attempt += 1
                continue
            if ElasticsearchService.validate_no_write_ops(dsl):
                last_error = 'Generated query contained write operations, which are not allowed.'
                attempt += 1
                continue
            regex_error = ElasticsearchService.detect_invalid_regexp_in_dsl(dsl)
            if regex_error:
                last_error = regex_error
                attempt += 1
                logger.info('DSL regexp validation failed (attempt %d): %s', attempt, regex_error)
                continue
            from services.refinement import validate_refinement
            ok, refinement_directive = validate_refinement(user_input, conversation_history, dsl)
            if not ok:
                from services.refinement import anchor_census_dsl_to_entities, extract_prior_entities
                _prior_text = next((t.get('content') or '' for t in reversed(conversation_history or []) if t.get('role') == 'assistant' and any((ln.strip().startswith('|') for ln in (t.get('content') or '').split('\n')))), '')
                _anchored, _n = anchor_census_dsl_to_entities(dsl, extract_prior_entities(_prior_text))
                if _n:
                    dsl = _anchored
                    ok, refinement_directive = (True, None)
                    logger.info('refinement: census anchor applied deterministically (%d counties) — accepted by construction', _n)
            if not ok:
                last_error = refinement_directive
                attempt += 1
                if attempt > max_retries and (not _anchor_grace_used):
                    _anchor_grace_used = True
                    attempt -= 1
                    logger.info('refinement-anchor: budget exhausted on a recoverable anchor miss — granting one final attempt')
                logger.info('DSL refinement-anchoring check failed (attempt %d); retrying with explicit anchor directive', attempt)
                continue
            dsl = ElasticsearchService.enforce_size_cap(dsl, settings.max_results_size)
            dsl = ElasticsearchService.normalize_status_values(dsl)
            dsl = ElasticsearchService.strip_status_from_parent_when_both_aggs_present(dsl)
            dsl = ElasticsearchService.strip_vacant_filter(dsl)
            dsl = ElasticsearchService.normalize_field_values(dsl)
            ElasticsearchService.drop_invented_county_terms(dsl)
            ElasticsearchService.scope_to_named_county(dsl, user_input)
            dsl = ElasticsearchService.normalize_county_to_fips(dsl)
            dsl = ElasticsearchService.canonicalize_zip_agg(dsl)
            dsl = ElasticsearchService.canonicalize_windowed_metric_aggs(dsl)
            dsl = ElasticsearchService.promote_skew_prone_avgs_to_median(dsl)
            dsl = ElasticsearchService.fix_percentile_ordering(dsl)
            dsl = ElasticsearchService.fix_agg_order_paths(dsl)
            dsl = ElasticsearchService.repair_terms_order_direction(dsl, user_input)
            dsl = ElasticsearchService.wrap_bucket_scripts_null_safe(dsl)
            dsl = ElasticsearchService.ensure_dom_split_aggs(dsl)
            try:
                dsl = ensure_price_trend_aggs(dsl, price_trend)
            except Exception as _pt_exc:
                logger.warning('price-trend agg injection failed: %s', _pt_exc)
            if market_filters and isinstance(market_filters, dict):
                try:
                    dsl = ensure_market_filter_bucket_selectors(dsl, market_filters)
                except Exception as e:
                    logger.warning('Phase 16c bucket_selector injection failed: %s', e)
                try:
                    dsl = _strip_doc_level_ppa_range_for_aggregates(dsl, market_filters)
                except Exception as e:
                    logger.warning('Stage 3 PPA-range strip failed: %s', e)
                _acreage_keywords = ('acre', 'acreage', 'lot size', 'parcel size')
                _user_lower = user_input.lower()
                _user_mentioned_acreage = any((kw in _user_lower for kw in _acreage_keywords))
                if _user_mentioned_acreage:
                    try:
                        dsl = apply_acreage_global_filter(dsl, market_filters)
                    except Exception as e:
                        logger.warning('Phase 28.B.3 acreage global filter failed: %s', e)
            try:
                dsl = _strip_ranking_metric_threshold(dsl, user_input, market_filters)
            except Exception as e:
                logger.warning('Phase 2 ranking-threshold strip failed: %s', e)
            try:
                dsl = _convert_price_superlative_to_rank(dsl, user_input, market_filters)
            except Exception as e:
                logger.warning('Phase 2 price-superlative rank conversion failed: %s', e)
            dsl = ElasticsearchService.strip_orphan_pipeline_aggs(dsl)
            dsl = ElasticsearchService.ensure_csv_size_cap(dsl)
            dsl = ElasticsearchService.ensure_comparison_terms_size(dsl)
            dsl = ElasticsearchService.ensure_terms_agg_explicit_size(dsl)
            dsl = ElasticsearchService.ensure_keyword_for_text_field_aggs(dsl)
            dsl = ElasticsearchService.rewrite_multistate_county_agg(dsl)
            dsl = ElasticsearchService.ensure_comparison_min_doc_count(dsl)
            targets_pop = es_service.dsl_targets_population_index(dsl)
            if targets_pop:
                invalid_fields = ElasticsearchService.validate_population_field_names(dsl)
            elif ElasticsearchService.dsl_targets_parcel_index(dsl):
                invalid_fields = ElasticsearchService.validate_parcel_field_names(dsl)
            else:
                invalid_fields = ElasticsearchService.validate_field_names(dsl)
            if invalid_fields:
                last_error = f'Invalid field names used: {invalid_fields}. Only use fields from the valid field list.'
                attempt += 1
                logger.info('DSL field validation failed (attempt %d): %s', attempt, invalid_fields)
                continue
            agg_shape_errors = ElasticsearchService.validate_agg_shape(dsl)
            if agg_shape_errors:
                last_error = f"Aggregation shape error: {'; '.join(agg_shape_errors)}. bucket_selector/bucket_script buckets_path must reference a sibling aggregation that exists in the same agg level."
                attempt += 1
                logger.info('DSL agg shape validation failed (attempt %d): %s', attempt, agg_shape_errors)
                continue
            agg_order_errors = ElasticsearchService.detect_invalid_agg_order_paths(dsl)
            if agg_order_errors:
                last_error = f"Aggregation order error: {'; '.join(agg_order_errors)}"
                attempt += 1
                logger.info('DSL agg order validation failed (attempt %d): %s', attempt, agg_order_errors)
                continue
            if not targets_pop:
                valid, explanation = await es_service.validate_query(dsl)
                if not valid:
                    last_error = f'ES validation failed: {explanation}'
                    attempt += 1
                    logger.info('ES validation failed (attempt %d): %s', attempt, explanation)
                    continue
            logger.info('DSL generated successfully on attempt %d', attempt + 1)
            return (dsl, None, all_usages, None)
        return (None, "I wasn't able to translate that into a query I'm confident in. Could you rephrase your question?", all_usages, last_error)

    @staticmethod
    def _format_preferences(prefs: dict, purpose: str='format') -> str:

        def _clean_str(val: object, max_len: int=50) -> str | None:
            if not isinstance(val, str):
                return None
            cleaned = ''.join((c for c in val if c.isprintable() and c not in ('\n', '\r', '\t')))
            cleaned = cleaned.strip()[:max_len]
            return cleaned or None

        def _clean_int(val: object) -> int | None:
            try:
                n = int(val)
                return n if 0 <= n <= 100000000 else None
            except (TypeError, ValueError):
                return None
        is_dsl = purpose == 'dsl'
        parts: list[str] = []
        states_raw = prefs.get('focus_states')
        if isinstance(states_raw, list) and states_raw:
            states = [s.strip().upper() for s in states_raw if isinstance(s, str) and len(s.strip()) == 2 and s.strip().isalpha()]
            if states:
                parts.append(f"I typically focus on markets in {', '.join(states[:15])}")
        if not is_dsl:
            prop_type = _clean_str(prefs.get('default_property_type'), max_len=20)
            if prop_type:
                parts.append(f'I mostly look at {prop_type} properties')
            legacy_types = prefs.get('focus_property_types')
            if not _clean_str(prefs.get('default_property_type'), max_len=20) and isinstance(legacy_types, list) and legacy_types:
                types_clean = [_clean_str(t, max_len=20) for t in legacy_types]
                types_clean = [t for t in types_clean if t]
                if types_clean:
                    parts.append(f"I'm interested in {', '.join(types_clean[:5])} properties")
        budget_min = _clean_int(prefs.get('budget_min'))
        budget_max = _clean_int(prefs.get('budget_max'))
        if budget_min is not None or budget_max is not None:
            lo = f'${budget_min:,}' if budget_min is not None else 'any'
            hi = f'${budget_max:,}' if budget_max is not None else 'any'
            parts.append(f'My budget range is {lo} to {hi}')
        elif isinstance(prefs.get('budget_range'), str):
            br = _clean_str(prefs['budget_range'], max_len=40)
            if br:
                parts.append(f'My budget range is {br}')
        from services.coerce import clean_acreage
        ac_min = clean_acreage(prefs.get('acreage_min'))
        ac_max = clean_acreage(prefs.get('acreage_max'))
        if ac_min is not None or ac_max is not None:

            def _fmt(a: float) -> str:
                return f'{a:g}'
            lo = _fmt(ac_min) if ac_min is not None else 'any'
            hi = _fmt(ac_max) if ac_max is not None else 'any'
            parts.append(f'Acreage range: {lo} to {hi} acres')
        if not is_dsl:
            style = _clean_str(prefs.get('investment_style'), max_len=20)
            if style:
                parts.append(f'My investment approach is {style}')
        period = _clean_str(prefs.get('default_time_period'), max_len=20)
        if period and period != 'unspecified':
            period_readable = {'last_30d': 'the last 30 days', 'last_90d': 'the last 90 days', 'last_6m': 'the last 6 months', 'last_12m': 'the last 12 months', 'last_year': 'the last 12 months', 'last_24m': 'the last 24 months', 'last_36m': 'the last 36 months', 'last_5y': 'the last 5 years', 'all_time': 'all time'}.get(period, period)
            parts.append(f'I usually look at data from {period_readable}')
        if not parts:
            return ''
        return 'User context: ' + '. '.join(parts) + '.'

    @classmethod
    def _format_effective_state(cls, state: dict, purpose: str='format') -> str:
        if not state:
            return ''
        is_dsl = purpose == 'dsl'
        base = cls._format_preferences(state, purpose=purpose)
        if is_dsl:
            return base
        parts: list[str] = []
        goals = state.get('goals')
        if isinstance(goals, list) and goals:
            goal_str = ', '.join((str(g) for g in goals[:3]))
            parts.append(f"Based on past sessions I've been focused on {goal_str.replace('_', '-')}")
        style = state.get('style_preference')
        if isinstance(style, str) and style in ('terse', 'detailed'):
            parts.append(f'I tend to prefer {style} responses')
        sophistication = state.get('sophistication')
        if isinstance(sophistication, str) and sophistication in ('novice', 'intermediate', 'expert'):
            parts.append(f'My experience level is {sophistication}')
        session_count = state.get('session_count')
        if isinstance(session_count, int) and session_count > 1:
            parts.append(f"I've used this chatbot {session_count} times before")
        takeaway = state.get('recent_takeaway')
        if isinstance(takeaway, str) and takeaway:
            cleaned = ''.join((c for c in takeaway if c.isprintable() and c not in ('\n', '\r', '\t')))
            cleaned = cleaned.strip()[:200]
            if cleaned:
                parts.append(f'In my last session the main takeaway was: {cleaned}')
        if parts:
            dossier_line = '. '.join(parts) + '.'
            if base:
                return base + ' ' + dossier_line
            return 'User context: ' + dossier_line
        return base
pipeline_service = PipelineService()
