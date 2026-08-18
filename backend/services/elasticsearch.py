from __future__ import annotations
import asyncio
import logging
import re
import time
from typing import Any
from elasticsearch import AsyncElasticsearch, ConnectionTimeout
from config import Settings
logger = logging.getLogger(__name__)

class ElasticsearchCircuitOpen(RuntimeError):
    pass
_CB_FAILURE_THRESHOLD = 3
_CB_COOLDOWN_SECONDS = 60.0
INDEX_NAME = 'market_research_index'
POPULATION_INDEX_NAME = 'census_population'
MAIN_DATA_INDEX_NAME = 'main_data_index'
POPULATION_FIELDS = {'fips', 'sqmi', 'zip_id'} | {f'y{year}' for year in range(2013, 2025)}
_COMPARISON_AGG_KEYS = ('by_county', 'by_county_name', 'by_fips', 'by_state', 'by_zip', 'by_market')
_MIN_DOC_FLOOR = 10

def coerce_es_response_to_dict(result: Any) -> dict:
    if isinstance(result, dict):
        return result
    body = getattr(result, 'body', None)
    if isinstance(body, dict):
        return body
    raise TypeError(f'Unexpected ES response type {type(result).__name__}; expected dict or ObjectApiResponse with a dict body')

def _floor_emptied_comparison_aggs(dsl: Any, result: Any) -> list:
    if not isinstance(dsl, dict):
        return []
    body = result.body if hasattr(result, 'body') else result
    if not isinstance(body, dict):
        return []
    aggs = dsl.get('aggs') or dsl.get('aggregations') or {}
    res_aggs = body.get('aggregations') or {}
    emptied = []
    for key in _COMPARISON_AGG_KEYS:
        node = aggs.get(key)
        if not isinstance(node, dict):
            continue
        terms = node.get('terms')
        if not isinstance(terms, dict) or terms.get('min_doc_count') != _MIN_DOC_FLOOR:
            continue
        res_node = res_aggs.get(key)
        if isinstance(res_node, dict) and isinstance(res_node.get('buckets'), list) and (not res_node['buckets']):
            emptied.append(key)
    return emptied
VALID_FIELDS = {'address', 'apn', 'mls_propertyid', 'propertyid', 'city', 'county_name', 'county_namelsad', 'fips', 'location', 'state', 'zip', 'calc_acres', 'land_locked', 'lotsizeacres', 'road_frontage', 'vacant', 'wetlands_cover_percentage', 'fema_cover_percentage', 'mls_baths', 'mls_beds', 'mls_dom', 'mls_history', 'mls_lastsolddate', 'mls_lotsizeacres', 'mls_lotsizesqft', 'mls_photos', 'mls_price', 'mls_priceperacre', 'mls_hometype.keyword', 'mls_sqft', 'mls_status', 'mls_status_sub', 'mls_statuschangingdate', 'mls_listing_agent_name', 'mls_listing_broker_name', 'mls_listing_agent_number', 'mls_listing_broker_number', 'ownername1full', 'out_of_state', 'import_version', 'mls_history.eventDate', 'mls_history.eventDateString', 'mls_history.eventDescription', 'mls_history.mlsDescription', 'mls_history.price'}
PARCEL_FIELDS = {'buildability_total_perc', 'buildability_flat_perc', 'buildability_area', 'percentage_of_land_with_flat_slope_0_05', 'percentage_of_land_with_minimal_slope_05_5', 'percentage_of_land_with_moderate_slope_5_10', 'percentage_of_land_with_heavy_slope_10_15', 'wetlands_cover_percentage', 'fema_cover_percentage', 'flinsidesfha', 'flfemafloodzone', 'landusecode', 'countylandusecode', 'vacant', 'land_locked', 'calc_acres', 'road_frontage', 'lotsizeacres', 'city_limits', 'out_of_state', 'out_of_county', 'assdlandvalue', 'marketvalueland', 'markettotalvalue', 'taxamt', 'corporate_owned', 'otherpropertiesowned', 'do_not_mail', 'wf_is_near_water', 'water_feature_is', 'propertyclassid', 'schooldistrictname', 'situsstate', 'situscity', 'situszip5', 'county_name', 'county_name.keyword', 'county_namelsad', 'fips'}
PARCEL_ONLY_SIGNAL_FIELDS = {'buildability_total_perc', 'buildability_flat_perc', 'buildability_area', 'percentage_of_land_with_flat_slope_0_05', 'percentage_of_land_with_minimal_slope_05_5', 'percentage_of_land_with_moderate_slope_5_10', 'percentage_of_land_with_heavy_slope_10_15', 'flinsidesfha', 'flfemafloodzone', 'landusecode', 'countylandusecode', 'wf_is_near_water', 'water_feature_is', 'corporate_owned', 'otherpropertiesowned', 'do_not_mail', 'marketvalueland', 'situsstate', 'situscity', 'situszip5', 'city_limits', 'out_of_county'}
_PARCEL_SHARED_FEATURE_FIELDS = frozenset({'wetlands_cover_percentage', 'fema_cover_percentage', 'vacant', 'land_locked'})
BLOCKED_DSL_KEYS = {'script', 'update', 'delete', 'index', 'create', 'reindex'}
_SCRIPT_ALLOWED_PARENT_KEYS = frozenset({'bucket_script', 'bucket_selector', 'scripted_metric', 'script_metric', 'script_score', 'script_fields'})
_PIPELINE_AGG_TYPES = frozenset({'bucket_script', 'bucket_selector', 'bucket_sort', 'cumulative_sum', 'derivative', 'moving_avg', 'moving_fn', 'serial_diff', 'avg_bucket', 'sum_bucket', 'min_bucket', 'max_bucket', 'stats_bucket', 'extended_stats_bucket', 'percentiles_bucket'})
_ORDERABLE_BUCKET_TYPES = frozenset({'terms', 'histogram', 'date_histogram', 'significant_terms'})

def _rewrite_agg_path(path: Any, renames: dict) -> str:
    hops = []
    for hop in str(path).split('>'):
        head, dot, accessor = hop.partition('.')
        head = renames.get(head, head)
        hops.append(head + dot + accessor)
    return '>'.join(hops)

def _repoint_agg_references(sub_aggs: dict, renames: dict) -> None:
    for spec in sub_aggs.values():
        if not isinstance(spec, dict):
            continue
        for body in spec.values():
            if not isinstance(body, dict):
                continue
            bp = body.get('buckets_path')
            if isinstance(bp, str):
                body['buckets_path'] = _rewrite_agg_path(bp, renames)
            elif isinstance(bp, dict):
                body['buckets_path'] = {k: _rewrite_agg_path(v, renames) for k, v in bp.items()}
            sort = body.get('sort')
            if isinstance(sort, list):
                body['sort'] = [{_rewrite_agg_path(k, renames): v for k, v in entry.items()} if isinstance(entry, dict) else _rewrite_agg_path(entry, renames) if isinstance(entry, str) else entry for entry in sort]
_WINDOWED_CANONICAL_BASES = frozenset({'sold_count', 'active_count', 'sold_dom_median', 'sold_ppa_median', 'sold_price_median'})
_WINDOWED_CONTAINER_BASES = frozenset({'by_county', 'by_state', 'by_zip', 'by_fips'})
_WINDOWED_BASE_ALIASES = {'sold': 'sold_count', 'active': 'active_count', 'sold_dom': 'sold_dom_median', 'sold_ppa': 'sold_ppa_median', 'sold_price': 'sold_price_median', 'dom_median': 'sold_dom_median', 'ppa_median': 'sold_ppa_median', 'price_median': 'sold_price_median'}

def canonical_windowed_base(base: str) -> str | None:
    if base in _WINDOWED_CANONICAL_BASES:
        return base
    return _WINDOWED_BASE_ALIASES.get(base)

def canonical_windowed_container(base: str) -> str | None:
    return base if base in _WINDOWED_CONTAINER_BASES else None
_WINDOWED_AGG_RE = re.compile('^(?P<base>[a-z_]+?)_(?P<n>\\d+)\\s*(?:mos?|months?|m|d|days?)$')

class ElasticsearchService:

    def __init__(self):
        self.client: AsyncElasticsearch | None = None
        self.property_types: list[str] = []
        self.state_values: list[str] = []
        self._cb_consecutive_failures = 0
        self._cb_opened_at: float | None = None

    def _check_circuit(self) -> None:
        if self._cb_opened_at is None:
            return
        elapsed = time.time() - self._cb_opened_at
        if elapsed < _CB_COOLDOWN_SECONDS:
            raise ElasticsearchCircuitOpen(f'ES circuit open (cooling down, {_CB_COOLDOWN_SECONDS - elapsed:.0f}s remaining)')
        logger.info('ES circuit breaker: cooldown expired, allowing probe call')
        self._cb_opened_at = None
        self._cb_consecutive_failures = 0

    def _record_success(self) -> None:
        if self._cb_consecutive_failures or self._cb_opened_at is not None:
            logger.info('ES circuit breaker: success recorded, resetting')
        self._cb_consecutive_failures = 0
        self._cb_opened_at = None

    @staticmethod
    def _is_query_client_error(exc: Exception) -> bool:
        if isinstance(exc, ElasticsearchCircuitOpen):
            return False
        status = getattr(exc, 'status_code', None)
        if status is None:
            status = getattr(exc, 'status', None)
        if status == 400:
            return True
        low = str(exc).lower()
        return 'status_code=400' in low or '(400,' in low

    def _record_failure(self, err: Exception) -> None:
        if self._is_query_client_error(err):
            logger.warning('ES query-400 (not counted toward breaker): %s', err)
            return
        self._cb_consecutive_failures += 1
        logger.warning('ES failure %d/%d: %s', self._cb_consecutive_failures, _CB_FAILURE_THRESHOLD, err)
        if self._cb_consecutive_failures >= _CB_FAILURE_THRESHOLD:
            self._cb_opened_at = time.time()
            logger.error('ES circuit breaker OPEN — cooling down %ss. Further calls will fail fast until ES recovers.', _CB_COOLDOWN_SECONDS)

    async def initialize(self, settings: Settings):
        api_key = settings.es_api_key
        try:
            import base64
            decoded = base64.b64decode(api_key).decode()
            if ':' in decoded:
                parts = decoded.split(':', 1)
                api_key = (parts[0], parts[1])
        except Exception:
            pass
        self.client = AsyncElasticsearch(hosts=[settings.es_host], api_key=api_key, request_timeout=settings.request_timeout_seconds)
        try:
            info = await self.client.info()
            logger.info('Connected to ES version %s', info['version']['number'])
        except Exception as e:
            logger.warning('ES info() failed (likely missing cluster:monitor privilege); continuing with index-level access: %s', e)
        await self._fetch_enum_values()
        try:
            await self._audit_aggregation_fields()
        except Exception as e:
            logger.warning('Phase 7M field-completeness audit failed: %s. Service continues but the safety net for value_count-class bugs is offline.', e)
    _AUDIT_FIELDS = ['propertyid', 'mls_lastsolddate', 'mls_statuschangingdate', 'mls_status', 'county_name', 'state']
    _AUDIT_NULL_WARN_PCT = 1.0
    _AUDIT_NULL_ERROR_PCT = 5.0

    async def _audit_aggregation_fields(self) -> dict[str, float]:
        scope = {'term': {'mls_hometype.keyword': 'Land'}}
        total_body = {'query': {'bool': {'filter': [scope]}}, 'size': 0, 'track_total_hits': True}
        total_resp = await self.client.search(index=INDEX_NAME, body=total_body)
        total = total_resp.get('hits', {}).get('total', {}).get('value', 0)
        if total == 0:
            logger.warning('Phase 7M field audit: 0 Land docs in %s — skipping null-pct checks. Either the index is empty or mls_hometype is wrong.', INDEX_NAME)
            return {}
        results: dict[str, float] = {}
        for field in self._AUDIT_FIELDS:
            null_body = {'query': {'bool': {'filter': [scope], 'must_not': [{'exists': {'field': field}}]}}, 'size': 0, 'track_total_hits': True}
            try:
                null_resp = await self.client.search(index=INDEX_NAME, body=null_body)
                null_count = null_resp.get('hits', {}).get('total', {}).get('value', 0)
            except Exception as e:
                logger.warning('Phase 7M field audit: failed to query null-count for field=%s: %s. Skipping this field.', field, e)
                continue
            null_pct = null_count / total * 100.0
            results[field] = null_pct
            if null_pct >= self._AUDIT_NULL_ERROR_PCT:
                logger.error('Phase 7M field audit: field=%s has %.2f%% null on Land docs (%d / %d). >=%.1f%% triggers ERROR. This is the value_count-class bug class. If this field is used in value_count(...) anywhere, the count silently under-reports. Switch to doc_count from the filter agg, or pick a 100%%-populated field for value_count.', field, null_pct, null_count, total, self._AUDIT_NULL_ERROR_PCT)
            elif null_pct >= self._AUDIT_NULL_WARN_PCT:
                logger.warning('Phase 7M field audit: field=%s has %.2f%% null on Land docs (%d / %d). Above %.1f%% warn threshold; review any value_count(%s) usages.', field, null_pct, null_count, total, self._AUDIT_NULL_WARN_PCT, field)
            else:
                logger.info('Phase 7M field audit: field=%s null_pct=%.3f%% (clean)', field, null_pct)
        return results

    async def _fetch_enum_values(self):
        result = await self.client.search(index=INDEX_NAME, body={'size': 0, 'aggs': {'property_types': {'terms': {'field': 'mls_hometype.keyword', 'size': 100}}, 'states': {'terms': {'field': 'state', 'size': 100}}}})
        aggs = result['aggregations']
        self.property_types = [b['key'] for b in aggs['property_types']['buckets']]
        self.state_values = [b['key'] for b in aggs['states']['buckets']]
        logger.info('Fetched %d property types, %d states', len(self.property_types), len(self.state_values))

    async def validate_query(self, dsl: dict) -> tuple[bool, str]:
        query_part = dsl.get('query', {})
        if not query_part:
            return (True, '')
        try:
            result = await self.client.indices.validate_query(index=INDEX_NAME, body={'query': query_part}, explain=True)
            if result['valid']:
                return (True, '')
            explanations = result.get('explanations', [{}])
            explanation = (explanations[0].get('explanation', '') if explanations else '') or result.get('error', 'Unknown validation error')
            return (False, explanation)
        except Exception as e:
            msg = str(e)
            if '1002' in msg or 'unauthorized' in msg.lower() or 'security_exception' in msg:
                return (True, '')
            return (False, msg)

    async def execute_query(self, dsl: dict, timeout: int=30) -> dict:
        self._check_circuit()
        try:
            result = coerce_es_response_to_dict(await self.client.search(index=INDEX_NAME, body=dsl, request_timeout=timeout))
            emptied = _floor_emptied_comparison_aggs(dsl, result)
            if emptied:
                _container = dsl.get('aggs')
                if not isinstance(_container, dict):
                    _container = dsl.get('aggregations') or {}
                for key in emptied:
                    node = _container.get(key) if isinstance(_container, dict) else None
                    if isinstance(node, dict) and isinstance(node.get('terms'), dict):
                        node['terms'].pop('min_doc_count', None)
                logger.info('Phase 45k.B.19 survivorship: min_doc_count floor emptied %s — re-running without the floor.', emptied)
                result = coerce_es_response_to_dict(await self.client.search(index=INDEX_NAME, body=dsl, request_timeout=timeout))
        except ElasticsearchCircuitOpen:
            raise
        except Exception as e:
            self._record_failure(e)
            raise
        self._record_success()
        fold_sold_only_medians(result)
        return result

    @staticmethod
    def is_aggregation_parse_error(exc: Exception) -> bool:
        if isinstance(exc, ElasticsearchCircuitOpen):
            return False
        status = getattr(exc, 'status_code', None)
        if status is None:
            status = getattr(exc, 'status', None)
        body = ' '.join((str(getattr(exc, attr, '') or '') for attr in ('message', 'error', 'info')))
        low = (body + ' ' + str(exc)).lower()
        is_400 = status == 400 or 'status_code=400' in low or '(400,' in low
        if not is_400:
            return False
        markers = ('invalid aggregation order path', 'is a pipeline aggregation and cannot be used to sort', 'must be declared inside of another aggregation', 'unknown aggregation', 'parsing_exception', 'parse_exception', 'x_content_parse_exception', 'named_object_not_found_exception', 'unexpected token', 'no [query] registered for')
        return any((m in low for m in markers))

    @staticmethod
    def is_query_too_complex_error(exc: Exception) -> bool:
        if isinstance(exc, ElasticsearchCircuitOpen):
            return False
        status = getattr(exc, 'status_code', None)
        if status is None:
            status = getattr(exc, 'status', None)
        body = ' '.join((str(getattr(exc, attr, '') or '') for attr in ('message', 'error', 'info')))
        low = (body + ' ' + str(exc)).lower()
        is_400 = status == 400 or 'status_code=400' in low or '(400,' in low
        return is_400 and 'search_phase_execution' in low and ('fielddata is disabled' not in low)

    @staticmethod
    def is_transient_timeout_error(exc: Exception) -> bool:
        if isinstance(exc, ElasticsearchCircuitOpen):
            return False
        if isinstance(exc, asyncio.TimeoutError):
            return True
        status = getattr(exc, 'status_code', None)
        if status is None:
            status = getattr(exc, 'status', None)
        if status is not None:
            return False
        if isinstance(exc, ConnectionTimeout):
            return True
        low = str(exc).lower()
        return any((marker in low for marker in ('connection timeout', 'read timed out', 'timed out')))

    async def execute_population_query(self, dsl: dict, timeout: int=30) -> dict:
        self._check_circuit()
        try:
            result = coerce_es_response_to_dict(await self.client.search(index=POPULATION_INDEX_NAME, body=dsl, request_timeout=timeout))
        except ElasticsearchCircuitOpen:
            raise
        except Exception as e:
            self._record_failure(e)
            raise
        self._record_success()
        return result

    async def execute_main_data_index_query(self, dsl: dict, timeout: int=30) -> dict:
        self._check_circuit()
        try:
            result = coerce_es_response_to_dict(await self.client.search(index=MAIN_DATA_INDEX_NAME, body=dsl, request_timeout=timeout))
        except ElasticsearchCircuitOpen:
            raise
        except Exception as e:
            self._record_failure(e)
            raise
        self._record_success()
        return result

    async def close(self):
        if self.client:
            await self.client.close()

    @staticmethod
    def validate_field_names(dsl: dict) -> list[str]:
        invalid = []
        _extract_fields(dsl, invalid)
        return invalid

    @staticmethod
    def validate_population_field_names(dsl: dict) -> list[str]:
        invalid = []
        _extract_fields_against(dsl, invalid, POPULATION_FIELDS)
        return invalid

    @staticmethod
    def dsl_targets_population_index(dsl: dict) -> bool:
        all_fields = []
        _extract_fields_all(dsl, all_fields)
        if not all_fields:
            return False
        pop_only = POPULATION_FIELDS - {'fips'}
        property_only = VALID_FIELDS - {'fips'}
        uses_pop_only = any((f in pop_only for f in all_fields))
        uses_property_only = any((f in property_only for f in all_fields))
        uses_parcel_signal = any((f in PARCEL_ONLY_SIGNAL_FIELDS for f in all_fields))
        if uses_parcel_signal:
            return False
        if uses_pop_only and (not uses_property_only):
            return True
        if 'fips' in all_fields and (not uses_property_only) and (not uses_pop_only):
            return True
        return False

    @staticmethod
    def validate_parcel_field_names(dsl: dict) -> list[str]:
        invalid: list[str] = []
        _extract_fields_against(dsl, invalid, PARCEL_FIELDS)
        return invalid

    @staticmethod
    def dsl_targets_parcel_index(dsl: dict, parcel_inventory_intent: bool=False) -> bool:
        try:
            if ElasticsearchService.dsl_targets_population_index(dsl):
                return False
        except Exception:
            return False
        all_fields: list[str] = []
        _extract_fields_all(dsl, all_fields)
        if any((f.startswith('mls_') or f in ('state', 'zip') for f in all_fields)):
            return False
        if any((f in PARCEL_ONLY_SIGNAL_FIELDS for f in all_fields)):
            return True
        if any((f in _PARCEL_SHARED_FEATURE_FIELDS for f in all_fields)) and any((f in ('county_name', 'county_name.keyword', 'fips') for f in all_fields)):
            return True
        return bool(parcel_inventory_intent)

    @staticmethod
    def validate_no_write_ops(dsl: dict) -> bool:
        return _check_blocked_keys(dsl)

    @staticmethod
    def validate_agg_shape(dsl: dict) -> list[str]:
        errors: list[str] = []
        aggs = dsl.get('aggs', dsl.get('aggregations', {}))
        if isinstance(aggs, dict):
            _walk_agg_tree(aggs, errors)
        return errors

    @staticmethod
    def detect_invalid_agg_order_paths(dsl: dict) -> list[str]:
        errors: list[str] = []
        aggs = dsl.get('aggs', dsl.get('aggregations', {}))
        if isinstance(aggs, dict):
            _walk_agg_order_paths(aggs, errors)
        return errors

    @staticmethod
    def detect_invalid_regexp_in_dsl(dsl: dict) -> str | None:
        bad_patterns: list[str] = []

        def _walk(obj: Any, parent_key: str | None=None) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k.lower() == 'regexp' and isinstance(v, dict):
                        for field_name, field_clause in v.items():
                            pattern = None
                            if isinstance(field_clause, str):
                                pattern = field_clause
                            elif isinstance(field_clause, dict):
                                pattern = field_clause.get('value')
                            if isinstance(pattern, str) and ('\\b' in pattern or '\\B' in pattern):
                                bad_patterns.append(f'field={field_name!r} pattern={pattern!r}')
                    _walk(v, parent_key=k.lower())
            elif isinstance(obj, list):
                for item in obj:
                    _walk(item, parent_key=parent_key)
        _walk(dsl)
        if bad_patterns:
            return f"DSL contains regexp pattern(s) with `\\b` or `\\B` word-boundary escapes — Lucene's regex engine treats these as invalid character classes and rejects the query (HTTP 400 invalid character class \\98). Use `term` queries on analyzed text fields instead. Offending: {bad_patterns}"
        return None

    @staticmethod
    def split_listing_rollup_dsl(dsl: dict) -> 'tuple[dict, dict | None]':
        if not isinstance(dsl, dict):
            return (dsl, None)
        aggs = dsl.get('aggs') or dsl.get('aggregations')
        if not isinstance(aggs, dict) or not aggs:
            return (dsl, None)
        size = dsl.get('size')
        if not isinstance(size, int) or size <= 0:
            return (dsl, None)
        bucket_keys = [k for k, node in aggs.items() if isinstance(node, dict) and any((t in node for t in _BUCKET_PRODUCING_AGG_TYPES))]
        if not bucket_keys:
            return (dsl, None)
        import copy as _copy
        agg_field = 'aggs' if 'aggs' in dsl else 'aggregations'
        primary = _copy.deepcopy(dsl)
        p_aggs = primary.get(agg_field) or {}
        for k in bucket_keys:
            p_aggs.pop(k, None)
        if p_aggs:
            primary[agg_field] = p_aggs
        else:
            primary.pop(agg_field, None)
        rollup_aggs = {k: _copy.deepcopy(aggs[k]) for k in bucket_keys}
        for _node in rollup_aggs.values():
            _strip_filter_wrapped_metric_subaggs(_node)
            _sanitize_bucket_orders_after_strip(_node)
        rollup = {'size': 0, 'query': _copy.deepcopy(dsl.get('query') or {'match_all': {}}), agg_field: rollup_aggs}
        return (primary, rollup)

    @staticmethod
    def enforce_size_cap(dsl: dict, max_size: int=50) -> dict:
        if 'size' in dsl and isinstance(dsl['size'], int):
            dsl['size'] = min(dsl['size'], max_size)
            return dsl
        _aggs = dsl.get('aggs') or dsl.get('aggregations')
        if isinstance(_aggs, dict) and any((isinstance(node, dict) and any((t in node for t in _BUCKET_PRODUCING_AGG_TYPES)) for node in _aggs.values())):
            dsl['size'] = 0
        else:
            dsl['size'] = max_size
        return dsl
    TERMS_AGG_DEFAULT_SIZE = 100
    _TEXT_FIELDS_NEEDING_KEYWORD = frozenset({'ownername1full'})
    _FIELD_BEARING_AGG_TYPES = frozenset({'terms', 'significant_terms', 'rare_terms', 'multi_terms', 'cardinality', 'value_count', 'avg', 'sum', 'min', 'max', 'stats', 'extended_stats', 'percentiles', 'percentile_ranks', 'histogram', 'date_histogram'})

    @staticmethod
    def ensure_terms_agg_explicit_size(dsl: Any, default_size: int | None=None) -> Any:
        size = default_size if isinstance(default_size, int) and default_size > 0 else ElasticsearchService.TERMS_AGG_DEFAULT_SIZE

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                terms = node.get('terms')
                if isinstance(terms, dict) and 'field' in terms and ('size' not in terms):
                    terms['size'] = size
                for v in node.values():
                    _walk(v)
            elif isinstance(node, list):
                for item in node:
                    _walk(item)
        if isinstance(dsl, dict):
            aggs = dsl.get('aggs') or dsl.get('aggregations')
            if isinstance(aggs, dict):
                _walk(aggs)
        return dsl

    @staticmethod
    def ensure_keyword_for_text_field_aggs(dsl: Any) -> Any:
        targets = ElasticsearchService._TEXT_FIELDS_NEEDING_KEYWORD
        agg_types = ElasticsearchService._FIELD_BEARING_AGG_TYPES

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                for key, val in node.items():
                    if key in agg_types and isinstance(val, dict) and (val.get('field') in targets):
                        val['field'] = f"{val['field']}.keyword"
                    _walk(val)
            elif isinstance(node, list):
                for item in node:
                    _walk(item)
        if not isinstance(dsl, dict):
            return dsl
        aggs = dsl.get('aggs') or dsl.get('aggregations')
        if isinstance(aggs, dict):
            _walk(aggs)
        sort = dsl.get('sort')
        if isinstance(sort, list):
            dsl['sort'] = [f'{s}.keyword' if isinstance(s, str) and s in targets else {f'{k}.keyword' if k in targets else k: v for k, v in s.items()} if isinstance(s, dict) else s for s in sort]
        return dsl

    @staticmethod
    def fix_percentile_ordering(dsl: Any) -> Any:
        _fix_percentile_order(dsl)
        return dsl

    @staticmethod
    def repair_terms_order_direction(dsl: Any, message: str | None) -> Any:
        text = message or ''
        if not _BEST_END_INTENT_RE.search(text):
            return dsl
        if _WORST_END_INTENT_RE.search(text):
            return dsl
        flips: list[str] = []
        _repair_order_direction(dsl, text, flips)
        if flips:
            logger.info('D1 order-direction repair: %s | message=%r', '; '.join(flips), text[:120])
        return dsl

    @staticmethod
    def normalize_status_values(dsl: Any) -> Any:
        status_fixes = {'Active': 'active', 'ACTIVE': 'active', 'SOLD': 'sold', 'CLOSED': 'Closed'}
        _normalize_status(dsl, status_fixes)
        return dsl

    @staticmethod
    def normalize_field_values(dsl: Any) -> Any:
        _normalize_field_values(dsl)
        return dsl

    @staticmethod
    def strip_status_from_parent_when_both_aggs_present(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        if int(dsl.get('size') or 0) != 0:
            return dsl
        has_sold = False
        has_active = False

        def _walk_aggs(node: Any) -> None:
            nonlocal has_sold, has_active
            if isinstance(node, dict):
                if 'sold_count' in node:
                    has_sold = True
                if 'active_count' in node:
                    has_active = True
                for v in node.values():
                    _walk_aggs(v)
            elif isinstance(node, list):
                for item in node:
                    _walk_aggs(item)
        _walk_aggs(dsl.get('aggs', {}))
        if not (has_sold and has_active):
            return dsl
        bool_block = dsl.get('query', {}).get('bool')
        if not isinstance(bool_block, dict):
            return dsl
        filters = bool_block.get('filter')
        if not isinstance(filters, list):
            return dsl
        cleaned = []
        stripped = 0
        for clause in filters:
            if not isinstance(clause, dict):
                cleaned.append(clause)
                continue
            keep = True
            for field_key in list(clause.keys()):
                field_val = clause.get(field_key)
                if field_key in ('term', 'terms') and isinstance(field_val, dict):
                    if 'mls_status' in field_val:
                        keep = False
                        stripped += 1
                elif field_key == 'range' and isinstance(field_val, dict):
                    if 'mls_lastsolddate' in field_val:
                        keep = False
                        stripped += 1
            if keep:
                cleaned.append(clause)
        if stripped:
            bool_block['filter'] = cleaned
            import logging
            logger = logging.getLogger(__name__)
            logger.info('Phase 27.H: stripped %d top-level status/date filter(s) from DSL (sold_count + active_count both present)', stripped)
        return dsl

    @staticmethod
    def strip_vacant_filter(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        if ElasticsearchService.dsl_targets_parcel_index(dsl):
            return dsl
        stripped_total = 0

        def _strip_from_filter_list(filters: list) -> list:
            nonlocal stripped_total
            cleaned: list = []
            for clause in filters:
                if not isinstance(clause, dict):
                    cleaned.append(clause)
                    continue
                term_block = clause.get('term')
                if isinstance(term_block, dict) and any((k == 'vacant' or k.startswith('vacant.') for k in term_block.keys())):
                    stripped_total += 1
                    continue
                terms_block = clause.get('terms')
                if isinstance(terms_block, dict) and any((k == 'vacant' or k.startswith('vacant.') for k in terms_block.keys())):
                    stripped_total += 1
                    continue
                cleaned.append(clause)
            return cleaned

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                bool_block = node.get('bool')
                if isinstance(bool_block, dict):
                    filters = bool_block.get('filter')
                    if isinstance(filters, list):
                        bool_block['filter'] = _strip_from_filter_list(filters)
                    for key in ('must', 'should', 'must_not'):
                        sub = bool_block.get(key)
                        if isinstance(sub, list):
                            bool_block[key] = _strip_from_filter_list(sub)
                for v in node.values():
                    _walk(v)
            elif isinstance(node, list):
                for item in node:
                    _walk(item)
        _walk(dsl)
        if stripped_total:
            import logging
            logger = logging.getLogger(__name__)
            logger.warning('Phase 45i strip_vacant_filter: removed %d vacant clause(s) from DSL. Sonnet emitted `vacant=true` despite the FORMAT_PROMPT NEVER-vacant rule. Investigate prompt drift.', stripped_total)
        return dsl

    @staticmethod
    def normalize_county_to_fips(dsl: Any) -> Any:
        _normalize_county_to_fips(dsl)
        return dsl

    @staticmethod
    def detect_nonexistent_county(dsl: Any) -> str | None:
        pair = _collect_single_unresolved_county(dsl)
        if pair is None:
            return None
        from services.fips_lookup import nonexistent_county_message
        return nonexistent_county_message(pair[0], pair[1])

    @staticmethod
    def _county_terms_nodes(dsl: Any) -> list:
        found = []

        def walk(node, in_aggs):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in ('aggs', 'aggregations'):
                        walk(v, True)
                        continue
                    if not in_aggs and k == 'terms' and isinstance(v, dict):
                        for fld, vals in v.items():
                            if fld.split('.')[0] == 'county_name' and isinstance(vals, list) and (len(vals) > 1):
                                found.append((v, fld, vals))
                    walk(v, in_aggs)
            elif isinstance(node, list):
                for it in node:
                    walk(it, in_aggs)
        walk(dsl, False)
        return found

    @staticmethod
    def drop_invented_county_terms(dsl: Any) -> list:
        states = ElasticsearchService._dsl_state_scope(dsl)
        if len(states) != 1:
            return []
        state = next(iter(states))
        try:
            from services.fips_lookup import county_exists
        except Exception:
            return []
        dropped = []
        for terms_obj, fld, vals in ElasticsearchService._county_terms_nodes(dsl):
            keep, bad = ([], [])
            for v in vals:
                name = str(v).strip()
                try:
                    ok = bool(name) and county_exists(name, state)
                except Exception:
                    ok = True
                (keep if ok else bad).append(v)
            if bad and keep:
                terms_obj[fld] = keep
                dropped.extend(bad)
                logger.info('drop_invented_county_terms: %s not counties in %s — dropped from %s filter (kept %d)', bad, state, fld, len(keep))
        return dropped
    _MULTI_COUNTY_CUES = re.compile('\\b(?:compare|comparison|versus|vs\\.?|counties|parishes|boroughs|surrounding|neighbou?ring|nearby|adjacent|region|regional|across|each|every|rank|ranked|ranking|top|best|worst|cheapest|priciest|most|least|highest|lowest|which)\\b', re.IGNORECASE)
    _NAMED_COUNTY_RE = re.compile("\\b((?:[A-Za-z.'-]+\\s+){0,2}[A-Za-z.'-]+)\\s+(?:County|Parish|Borough)\\b", re.IGNORECASE)

    @staticmethod
    def _named_counties_in(message: str, state: str) -> set:
        from services.fips_lookup import county_exists
        out = set()
        for m in ElasticsearchService._NAMED_COUNTY_RE.finditer(message):
            words = m.group(1).split()
            for n in range(len(words), 0, -1):
                cand = ' '.join(words[-n:])
                try:
                    if county_exists(cand, state):
                        out.add(cand.lower())
                        break
                except Exception:
                    break
        return out

    @staticmethod
    def scope_to_named_county(dsl: Any, message: str) -> str | None:
        if not message:
            return None
        if ElasticsearchService._MULTI_COUNTY_CUES.search(message):
            return None
        states = ElasticsearchService._dsl_state_scope(dsl)
        if len(states) != 1:
            return None
        state = next(iter(states))
        try:
            names = ElasticsearchService._named_counties_in(message, state)
        except Exception:
            return None
        if len(names) != 1:
            return None
        named = next(iter(names))
        kept = None
        for terms_obj, fld, vals in ElasticsearchService._county_terms_nodes(dsl):
            match = [v for v in vals if str(v).strip().lower() == named]
            if not match:
                continue
            terms_obj[fld] = match
            kept = str(match[0])
            logger.info('scope_to_named_county: %r named one county — narrowed %s from %d counties to %r', message[:80], fld, len(vals), kept)
        return kept

    @staticmethod
    def wrap_bucket_scripts_null_safe(dsl: Any) -> Any:
        _wrap_bucket_scripts_null_safe(dsl)
        return dsl

    @staticmethod
    def ensure_dom_split_aggs(dsl: Any) -> Any:
        try:
            if isinstance(dsl, dict) and ElasticsearchService.dsl_targets_population_index(dsl):
                return dsl
        except Exception:
            pass
        _inject_dom_split_aggs(dsl)
        return dsl

    @staticmethod
    def ensure_csv_size_cap(dsl: Any, csv_cap: int=100) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        size = dsl.get('size')
        if isinstance(size, int) and 0 < size < csv_cap:
            dsl['size'] = csv_cap
        return dsl

    @staticmethod
    def ensure_comparison_terms_size(dsl: Any, agg_cap: int=100) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        top_size = dsl.get('size')
        if isinstance(top_size, int) and top_size > 0:
            return dsl
        aggs = dsl.get('aggs') or dsl.get('aggregations')
        if not isinstance(aggs, dict):
            return dsl
        _BUMP_FLOOR = 20
        for agg_key in ('by_county', 'by_county_name', 'by_fips', 'by_state', 'by_zip', 'by_market'):
            node = aggs.get(agg_key)
            if not isinstance(node, dict):
                continue
            terms = node.get('terms')
            if not isinstance(terms, dict):
                continue
            sz = terms.get('size')
            if isinstance(sz, int) and _BUMP_FLOOR <= sz < agg_cap:
                terms['size'] = agg_cap
        return dsl

    @staticmethod
    def promote_skew_prone_avgs_to_median(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        _SKEW_PRONE_FIELDS = {'road_frontage', 'wetlands_cover_percentage', 'fema_cover_percentage', 'mls_lotsizeacres'}
        _rewrite_path = _rewrite_agg_path
        _repoint_pipeline_paths = _repoint_agg_references

        def _promote_subaggs(sub_aggs: dict) -> dict:
            renames: dict = {}
            for key, body in list(sub_aggs.items()):
                if not isinstance(body, dict):
                    continue
                avg_spec = body.get('avg')
                if not isinstance(avg_spec, dict):
                    continue
                field = avg_spec.get('field')
                if field not in _SKEW_PRONE_FIELDS:
                    continue
                new_key = 'median_' + key[len('avg_'):] if key.startswith('avg_') else None
                if new_key and new_key in sub_aggs:
                    sib = sub_aggs[new_key]
                    if isinstance(sib, dict) and isinstance(sib.get('percentiles'), dict) and (sib['percentiles'].get('field') == field):
                        del sub_aggs[key]
                        renames[key] = new_key
                        continue
                body.pop('avg', None)
                body['percentiles'] = {'field': field, 'percents': [50]}
                if new_key and new_key not in sub_aggs:
                    sub_aggs[new_key] = sub_aggs.pop(key)
                    renames[key] = new_key
            return renames

        def _walk(node: Any) -> None:
            if isinstance(node, dict):
                sub_aggs = node.get('aggs') or node.get('aggregations')
                if isinstance(sub_aggs, dict):
                    renames = _promote_subaggs(sub_aggs)
                    if renames:
                        for bucket_key in ('terms', 'histogram', 'date_histogram'):
                            bucket = node.get(bucket_key)
                            if isinstance(bucket, dict) and isinstance(bucket.get('order'), dict):
                                order = bucket['order']
                                for old_key, new_key in renames.items():
                                    if old_key in order:
                                        order[new_key] = order.pop(old_key)
                        _repoint_pipeline_paths(sub_aggs, renames)
                for value in node.values():
                    _walk(value)
            elif isinstance(node, list):
                for item in node:
                    _walk(item)
        _walk(dsl)
        return dsl

    @staticmethod
    def _extract_parcel_threshold(message: Optional[str]) -> Optional[int]:
        if not message or not isinstance(message, str):
            return None
        t = ' ' + message.lower() + ' '
        _NUM = '(\\d{1,3}(?:,\\d{3})*|\\d+)(?![\\d,])'

        def _to_int(s: str) -> Optional[int]:
            try:
                n = int(s.replace(',', ''))
                return n if n >= 1 else None
            except (ValueError, AttributeError):
                return None
        m = re.search('(?:over|more than|at least|above|minimum(?: of)?|greater than|no fewer than|>=?)\\s+' + _NUM + '(?!\\s*%)', t)
        if m and (n := _to_int(m.group(1))):
            return n
        m = re.search('\\b' + _NUM + '\\s*\\+', t) or re.search('\\b' + _NUM + '\\s+or more\\b', t)
        if m and (n := _to_int(m.group(1))):
            return n
        for m in re.finditer('\\b' + _NUM + '(?!\\s*%)', t):
            tail = t[m.end():m.end() + 45]
            if re.match('\\s+(?:[0-9]{1,3}%\\s+[a-z-]+\\s+)?(?:parcels?|properties|properies|lots?|records?)\\b', tail):
                if (n := _to_int(m.group(1))):
                    return n
        return None

    @staticmethod
    def ensure_parcel_min_doc_count(dsl: Any, message: Optional[str]) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        n = ElasticsearchService._extract_parcel_threshold(message)
        if not n:
            return dsl
        aggs = dsl.get('aggs') or dsl.get('aggregations')
        if not isinstance(aggs, dict):
            return dsl
        for agg in aggs.values():
            if isinstance(agg, dict) and isinstance(agg.get('terms'), dict):
                agg['terms']['min_doc_count'] = n
        return dsl

    @staticmethod
    def ensure_dom_excludes_zero_sentinel(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl

        def _walk_filters(node: Any) -> None:
            if isinstance(node, dict):
                rng = node.get('range')
                if isinstance(rng, dict):
                    dom = rng.get('mls_dom')
                    if isinstance(dom, dict):
                        has_low = any((k in dom for k in ('gt', 'gte')))
                        if not has_low:
                            dom['gt'] = 0
                        elif dom.get('gte') == 0:
                            dom.pop('gte', None)
                            dom['gt'] = 0
                for v in node.values():
                    _walk_filters(v)
            elif isinstance(node, list):
                for item in node:
                    _walk_filters(item)
        _walk_filters(dsl.get('query'))
        sort = dsl.get('sort')
        sorts = sort if isinstance(sort, list) else [sort] if sort else []
        sorts_on_dom = any((isinstance(s, dict) and 'mls_dom' in s or s == 'mls_dom' for s in sorts))
        if sorts_on_dom and 'mls_dom' not in str(dsl.get('query') or {}):
            q = dsl.setdefault('query', {})
            b = q.setdefault('bool', {}) if isinstance(q, dict) else None
            if isinstance(b, dict):
                f = b.setdefault('filter', [])
                if isinstance(f, list):
                    f.append({'range': {'mls_dom': {'gt': 0}}})
        return dsl

    @staticmethod
    def rewrite_parcel_acreage_field(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl

        def _walk(node):
            if isinstance(node, dict):
                rng = node.get('range')
                if isinstance(rng, dict) and 'calc_acres' in rng:
                    rng['lotsizeacres'] = rng.pop('calc_acres')
                for v in node.values():
                    _walk(v)
            elif isinstance(node, list):
                for it in node:
                    _walk(it)
        _walk(dsl.get('query'))
        return dsl

    @staticmethod
    def _dsl_state_scope(dsl: Any) -> set:
        found: set = set()

        def _walk(node, negated: bool):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k == 'must_not':
                        _walk(v, True)
                        continue
                    if negated:
                        _walk(v, True)
                        continue
                    if k in ('term', 'terms', 'match', 'match_phrase') and isinstance(v, dict):
                        raw = v.get('state') or v.get('state.keyword')
                        if isinstance(raw, dict):
                            raw = raw.get('value')
                        for item in raw if isinstance(raw, list) else [raw]:
                            if isinstance(item, str) and len(item) == 2:
                                found.add(item.upper())
                    _walk(v, negated)
            elif isinstance(node, list):
                for it in node:
                    _walk(it, negated)
        _walk(dsl.get('query'), False)
        return found

    @staticmethod
    def rewrite_multistate_county_agg(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        try:
            if ElasticsearchService.dsl_targets_parcel_index(dsl) or ElasticsearchService.dsl_targets_population_index(dsl):
                return dsl
        except Exception:
            return dsl
        aggs = dsl.get('aggs') or dsl.get('aggregations')
        if not isinstance(aggs, dict):
            return dsl
        if len(ElasticsearchService._dsl_state_scope(dsl)) == 1:
            return dsl
        rewritten = []
        for agg_key, node in aggs.items():
            if not isinstance(node, dict):
                continue
            terms = node.get('terms')
            if not isinstance(terms, dict):
                continue
            if terms.get('field') not in ('county_name', 'county_name.keyword'):
                continue
            order = terms.get('order')
            if isinstance(order, dict) and '_key' in order:
                continue
            if isinstance(order, list) and any((isinstance(o, dict) and '_key' in o for o in order)):
                continue
            terms['field'] = 'fips'
            rewritten.append(agg_key)
        if rewritten:
            logger.info('multi-state county agg rewritten to fips: %s (states in scope: %s) — same-named counties across states would otherwise blend into one row', rewritten, sorted(ElasticsearchService._dsl_state_scope(dsl)) or 'nationwide')
        return dsl

    @staticmethod
    def ensure_comparison_min_doc_count(dsl: Any, min_count: int=10) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        try:
            if ElasticsearchService.dsl_targets_parcel_index(dsl):
                return dsl
        except Exception:
            pass
        aggs = dsl.get('aggs') or dsl.get('aggregations')
        if not isinstance(aggs, dict):
            return dsl
        _RANK_FLOOR = 20
        _CENSUS_SUBAGG_MARKERS = frozenset({'y2024_val', 'y2023_val', 'y2014_val', 'y2013_val', 'sqmi_val', 'density_calc'})
        for agg_key in ('by_county', 'by_county_name', 'by_fips', 'by_state', 'by_zip', 'by_market'):
            node = aggs.get(agg_key)
            if not isinstance(node, dict):
                continue
            terms = node.get('terms')
            if not isinstance(terms, dict):
                continue
            sub_aggs = node.get('aggs')
            if isinstance(sub_aggs, dict) and _CENSUS_SUBAGG_MARKERS & set(sub_aggs.keys()):
                continue
            if isinstance(sub_aggs, dict) and any((isinstance(v, dict) and 'bucket_selector' in v for v in sub_aggs.values())):
                continue
            sz = terms.get('size')
            if not (isinstance(sz, int) and sz >= _RANK_FLOOR):
                continue
            existing = terms.get('min_doc_count')
            if isinstance(existing, int) and existing >= 2:
                continue
            terms['min_doc_count'] = min_count
        return dsl

    @staticmethod
    def canonicalize_windowed_metric_aggs(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl

        def _canonicalize_container(aggs: dict) -> None:
            if not isinstance(aggs, dict):
                return
            by_base: dict = {}
            for key in list(aggs.keys()):
                m = _WINDOWED_AGG_RE.match(str(key))
                if not m:
                    continue
                raw_base = m.group('base')
                base = canonical_windowed_base(raw_base) or canonical_windowed_container(raw_base)
                if base is None:
                    continue
                by_base.setdefault(base, []).append(key)
            renames: dict = {}
            for base, keys in by_base.items():
                if base in aggs:
                    continue
                if len(keys) > 1:
                    logger.warning('W1: declining to canonicalize %r — %d windowed variants present (%s). Merging would drop a window the user asked to compare, before ES ever computes it.', base, len(keys), ', '.join(sorted(keys)))
                    continue
                only = keys[0]
                aggs[base] = aggs.pop(only)
                renames[only] = base
                logger.info('W1: canonicalized agg %r -> %r', only, base)
            if renames:
                _repoint_agg_references(aggs, renames)
            return renames

        def _repoint_owner_order(owner: dict, renames: dict) -> None:
            for agg_type in _ORDERABLE_BUCKET_TYPES:
                body = owner.get(agg_type)
                if not isinstance(body, dict):
                    continue
                order = body.get('order')
                if isinstance(order, dict):
                    body['order'] = {_rewrite_agg_path(k, renames): v for k, v in order.items()}
                elif isinstance(order, list):
                    body['order'] = [{_rewrite_agg_path(k, renames): v for k, v in entry.items()} if isinstance(entry, dict) else entry for entry in order]

        def _walk(node: Any) -> None:
            if not isinstance(node, dict):
                return
            for container_key in ('aggs', 'aggregations'):
                container = node.get(container_key)
                if isinstance(container, dict):
                    renames = _canonicalize_container(container)
                    if renames:
                        _repoint_owner_order(node, renames)
                    for spec in container.values():
                        _walk(spec)
        _walk(dsl)
        return dsl

    @staticmethod
    def canonicalize_zip_agg(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        aggs = dsl.get('aggs') or dsl.get('aggregations')
        if not isinstance(aggs, dict):
            return dsl
        if 'by_county' in aggs:
            return dsl
        for key in ('by_zip', 'by_fips'):
            node = aggs.get(key)
            if not isinstance(node, dict):
                continue
            terms = node.get('terms')
            if isinstance(terms, dict) and terms.get('field') == 'zip':
                aggs['by_county'] = aggs.pop(key)
                return dsl
        return dsl

    @staticmethod
    def fix_agg_order_paths(dsl: Any) -> Any:
        _fix_agg_order_paths(dsl)
        return dsl

    @staticmethod
    def strip_orphan_pipeline_aggs(dsl: Any) -> Any:
        if not isinstance(dsl, dict):
            return dsl
        aggs = dsl.get('aggs')
        if not isinstance(aggs, dict):
            return dsl
        orphan_types = _PIPELINE_AGG_TYPES
        to_drop: list[str] = []
        for agg_name, agg_body in list(aggs.items()):
            if not isinstance(agg_body, dict):
                continue
            for key in agg_body:
                if key in ('aggs', 'meta'):
                    continue
                if key in orphan_types:
                    to_drop.append(agg_name)
                break
        for name in to_drop:
            del aggs[name]
            logger.warning('Phase 20.A: stripped orphan top-level pipeline agg %r (type required parent bucket agg; would 400 ES). Likely Sonnet drift on single-bucket query (e.g. single-county STR filter). User intent preserved via sibling count aggs.', name)
        return dsl
_STRUCTURAL_KEYS = {'field', 'size', 'order', 'min_doc_count', 'missing', 'include', 'exclude', 'shard_size', 'show_term_doc_count_error', 'value', 'boost', 'format', 'time_zone', 'relation', 'gte', 'gt', 'lte', 'lt', 'analyzer', 'minimum_should_match', 'operator', 'fuzziness', 'prefix_length', 'max_expansions', 'rewrite', 'zero_terms_query', 'ranges', 'keyed', 'missing_bucket', 'gap_policy', 'percents', 'compression', 'hdr', 'number_of_significant_value_digits', 'sigma', 'calendar_interval', 'fixed_interval', 'offset', 'extended_bounds', 'hard_bounds'}

def _extract_fields(obj: Any, invalid: list[str]):
    _extract_fields_against(obj, invalid, VALID_FIELDS)

def _extract_fields_against(obj: Any, invalid: list[str], valid_set: set[str]):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ('field', 'path'):
                if isinstance(value, str) and value not in valid_set:
                    invalid.append(value)
            elif key in ('match', 'term', 'terms', 'range', 'wildcard', 'prefix', 'exists'):
                if isinstance(value, dict):
                    for field_name in value:
                        if field_name not in _STRUCTURAL_KEYS and field_name not in valid_set:
                            invalid.append(field_name)
            _extract_fields_against(value, invalid, valid_set)
    elif isinstance(obj, list):
        for item in obj:
            _extract_fields_against(item, invalid, valid_set)

def _extract_fields_all(obj: Any, out: list[str]):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ('field', 'path'):
                if isinstance(value, str):
                    out.append(value)
            elif key in ('match', 'term', 'terms', 'range', 'wildcard', 'prefix', 'exists'):
                if isinstance(value, dict):
                    for field_name in value:
                        if field_name not in _STRUCTURAL_KEYS:
                            out.append(field_name)
            _extract_fields_all(value, out)
    elif isinstance(obj, list):
        for item in obj:
            _extract_fields_all(item, out)

def _check_blocked_keys(obj: Any, parent_key: str | None=None) -> bool:
    if isinstance(obj, dict):
        for key in obj:
            key_lower = key.lower()
            if key_lower in BLOCKED_DSL_KEYS:
                if key_lower == 'script' and parent_key in _SCRIPT_ALLOWED_PARENT_KEYS:
                    pass
                else:
                    return True
            if _check_blocked_keys(obj[key], parent_key=key_lower):
                return True
    elif isinstance(obj, list):
        for item in obj:
            if _check_blocked_keys(item, parent_key=parent_key):
                return True
    return False

def _walk_agg_tree(aggs: dict, errors: list[str], path: str='') -> None:
    for agg_name, agg_body in aggs.items():
        if not isinstance(agg_body, dict):
            continue
        current_path = f'{path}.{agg_name}' if path else agg_name
        for agg_type in ('bucket_selector', 'bucket_script'):
            inner = agg_body.get(agg_type)
            if not isinstance(inner, dict):
                continue
            bp = inner.get('buckets_path', {})
            if not isinstance(bp, dict):
                continue
            for alias, ref in bp.items():
                if not isinstance(ref, str):
                    continue
                root_key = re.split('[>.]', ref)[0]
                if root_key.startswith('_'):
                    continue
                if root_key not in aggs:
                    errors.append(f"{agg_type} at '{current_path}': buckets_path '{alias}={ref}' references '{root_key}' which is not a sibling aggregation")
        sub_aggs = agg_body.get('aggs', agg_body.get('aggregations', {}))
        if isinstance(sub_aggs, dict) and sub_aggs:
            _walk_agg_tree(sub_aggs, errors, current_path)

def _agg_type_of(agg_body: dict) -> str | None:
    if not isinstance(agg_body, dict):
        return None
    for key in agg_body:
        if key not in ('aggs', 'aggregations', 'meta'):
            return key
    return None

def _iter_order_keys(order: Any):
    if isinstance(order, dict):
        for k in order:
            if isinstance(k, str):
                yield k
    elif isinstance(order, list):
        for entry in order:
            if isinstance(entry, dict):
                for k in entry:
                    if isinstance(k, str):
                        yield k

def _walk_agg_order_paths(aggs: dict, errors: list[str], path: str='') -> None:
    for agg_name, agg_body in aggs.items():
        if not isinstance(agg_body, dict):
            continue
        current_path = f'{path}.{agg_name}' if path else agg_name
        children = agg_body.get('aggs', agg_body.get('aggregations', {}))
        children = children if isinstance(children, dict) else {}
        agg_type = _agg_type_of(agg_body)
        if agg_type in _ORDERABLE_BUCKET_TYPES:
            type_dict = agg_body.get(agg_type)
            order = type_dict.get('order') if isinstance(type_dict, dict) else None
            for order_key in _iter_order_keys(order):
                stripped = order_key.strip()
                low = stripped.lower()
                root = re.split('[>.]', stripped)[0]
                if root.startswith('_'):
                    continue
                if low in ('doc_count', 'count'):
                    errors.append(f"order path '{order_key}' at agg '{current_path}': use '_count' (the ES document-count token) to order a bucket aggregation by document count, not '{order_key}'.")
                    continue
                child = children.get(root)
                child_type = _agg_type_of(child) if isinstance(child, dict) else None
                if child_type in _PIPELINE_AGG_TYPES:
                    errors.append(f"order path '{order_key}' at agg '{current_path}' sorts by '{root}', a {child_type} pipeline aggregation — ES cannot sort buckets by a pipeline aggregation. Either order by the underlying metric aggregation the {child_type} derives from, or add a sibling 'bucket_sort' pipeline aggregation to sort the buckets after they are computed.")
        if children:
            _walk_agg_order_paths(children, errors, current_path)

def _fix_percentile_order(obj: Any, sibling_aggs: dict | None=None):
    if isinstance(obj, dict):
        sub_aggs = obj.get('aggs') or obj.get('aggregations')
        for key, value in obj.items():
            if key in ('terms', 'histogram', 'date_histogram') and isinstance(value, dict):
                if 'order' in value and isinstance(value['order'], dict):
                    ref_aggs = sub_aggs or sibling_aggs or {}
                    for order_key, order_dir in list(value['order'].items()):
                        if order_key in ref_aggs:
                            agg_def = ref_aggs[order_key]
                            if isinstance(agg_def, dict) and 'percentiles' in agg_def:
                                percents = agg_def['percentiles'].get('percents', [50])
                                p = percents[0] if percents else 50
                                suffix = str(int(p)) if p == int(p) else str(p)
                                value['order'][f'{order_key}.{suffix}'] = order_dir
                                del value['order'][order_key]
            _fix_percentile_order(value, sub_aggs)
    elif isinstance(obj, list):
        for item in obj:
            _fix_percentile_order(item, sibling_aggs)
_WORST_END_INTENT_RE = re.compile('\\b(?:slowest|slowest[- ]moving|longest|longest[- ]sitting|worst|worst[- ]performing|stalest|stagnant|oversupplied|(?:highest|most|greatest|biggest|largest|longest)(?:\\s+\\w+){0,2}?\\s+(?:dom|days?[- ]on[- ]market|days|months|time\\s+on\\s+market|months?\\s+of\\s+supply|supply)|take[s]?\\s+the\\s+longest|sit[s]?\\s+the\\s+longest|taking\\s+forever|descending|high(?:est)?\\s+to\\s+low)\\b', re.IGNORECASE)
_BEST_END_INTENT_RE = re.compile('\\b(?:top|best|fastest|quickest|leading|strongest|hottest|fastest[- ]moving|move\\s+the\\s+fastest|sell\\s+the\\s+fastest)\\b', re.IGNORECASE)

def _order_root_to_metric(root: str) -> str | None:
    from services.narrow_table_header import normalize_metric_token, sort_direction_for
    s = (root or '').strip().lower()
    if not s or s in ('_count', '_key', '_term'):
        return None
    _PREFIXES = ('sold_', 'active_', 'median_', 'avg_', 'mean_')
    _SUFFIXES = ('_median', '_avg', '_mean', '_p50', '_stats', '_percentiles', '_pct_50', '_50')
    candidates = [s]
    seen = {s}
    queue = [s]
    while queue:
        cur = queue.pop(0)
        for p in _PREFIXES:
            if cur.startswith(p) and len(cur) > len(p):
                nxt = cur[len(p):]
                if nxt not in seen:
                    seen.add(nxt)
                    candidates.append(nxt)
                    queue.append(nxt)
        for suf in _SUFFIXES:
            if cur.endswith(suf) and len(cur) > len(suf):
                nxt = cur[:-len(suf)]
                if nxt not in seen:
                    seen.add(nxt)
                    candidates.append(nxt)
                    queue.append(nxt)
    for c in candidates:
        if sort_direction_for(c):
            return normalize_metric_token(c)
    if any((c in ('days', 'dom') for c in candidates)):
        return 'dom'
    return None

def extract_terms_order_direction(dsl: Any, metric: str | None) -> str | None:
    if not isinstance(dsl, dict) or not metric:
        return None
    from services.narrow_table_header import normalize_metric_token
    want = normalize_metric_token(metric)
    found: list[str] = []

    def _walk(node: Any) -> None:
        if found:
            return
        if isinstance(node, dict):
            _is_bucket_agg = False
            for agg_type in _BUCKET_PRODUCING_AGG_TYPES:
                body = node.get(agg_type)
                if not isinstance(body, dict):
                    continue
                _is_bucket_agg = True
                order = body.get('order')
                entries = order if isinstance(order, list) else [order]
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    for key, direction in entry.items():
                        if not isinstance(key, str) or not isinstance(direction, str):
                            continue
                        root = key.split('>')[0].split('.')[0]
                        resolved = _order_root_to_metric(root)
                        if resolved and normalize_metric_token(resolved) == want:
                            found.append(direction.lower())
                            return
            if _is_bucket_agg:
                return
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)
    _walk(dsl)
    if found and found[0] in ('asc', 'desc'):
        return found[0]
    return None

def _repair_order_direction(node, message: str, flips: list[str]) -> None:
    from services.narrow_table_header import sort_direction_for
    if isinstance(node, dict):
        for agg_type in _BUCKET_PRODUCING_AGG_TYPES:
            body = node.get(agg_type)
            if not isinstance(body, dict) or 'order' not in body:
                continue
            order = body['order']

            def _mend(entry: dict) -> None:
                for key in list(entry.keys()):
                    if not isinstance(key, str):
                        continue
                    metric = _order_root_to_metric(key.split('>')[0].split('.')[0])
                    if metric is None:
                        continue
                    want = sort_direction_for(metric)
                    if want != 'asc':
                        continue
                    have = entry[key]
                    if not isinstance(have, str) or have.lower() != 'desc':
                        continue
                    entry[key] = 'asc'
                    flips.append(f'{agg_type}.order[{key}] desc->asc (metric={metric})')
            if isinstance(order, dict):
                _mend(order)
            elif isinstance(order, list):
                for item in order:
                    if isinstance(item, dict):
                        _mend(item)
            return
        for v in node.values():
            _repair_order_direction(v, message, flips)
    elif isinstance(node, list):
        for item in node:
            _repair_order_direction(item, message, flips)

def _wrap_bucket_scripts_null_safe(obj: Any):
    import re as _re
    _NULL_TOKEN_RE = _re.compile('\\bnull\\b')

    def _wrap_one(agg_type: str, agg_body: dict) -> None:
        if not isinstance(agg_body, dict):
            return
        script_field = agg_body.get('script')
        is_object_form = False
        if isinstance(script_field, str):
            script_source = script_field
        elif isinstance(script_field, dict):
            if 'source' in script_field and isinstance(script_field['source'], str):
                script_source = script_field['source']
                is_object_form = True
            else:
                return
        else:
            return
        if not script_source.strip():
            return
        if _NULL_TOKEN_RE.search(script_source):
            return
        param_names = set(_re.findall('params\\.([A-Za-z_][A-Za-z0-9_]*)', script_source))
        if not param_names:
            return
        null_check = ' || '.join((f'params.{p} == null' for p in sorted(param_names)))
        if agg_type == 'bucket_selector':
            fallback = 'false'
        else:
            fallback = 'null'
        wrapped = f'({null_check}) ? {fallback} : ({script_source})'
        if is_object_form:
            script_field['source'] = wrapped
        else:
            agg_body['script'] = wrapped
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ('bucket_script', 'bucket_selector') and isinstance(value, dict):
                _wrap_one(key, value)
            _wrap_bucket_scripts_null_safe(value)
    elif isinstance(obj, list):
        for item in obj:
            _wrap_bucket_scripts_null_safe(item)

def _fix_agg_order_paths(obj: Any):
    import re as _re

    def _fix_one_order_dict(order_map: dict) -> None:
        if not isinstance(order_map, dict):
            return
        for path in list(order_map.keys()):
            if not isinstance(path, str) or '.' not in path:
                continue
            head, _, tail = path.partition('.')
            if tail.isdigit() or _re.fullmatch('\\d+(\\.\\d+)?', tail):
                continue
            if tail == 'count':
                new_path = f'{head}>_count'
            else:
                new_path = f'{head}>{tail}'
            direction = order_map.pop(path)
            order_map[new_path] = direction
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == 'order':
                if isinstance(value, dict):
                    _fix_one_order_dict(value)
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            _fix_one_order_dict(item)
            _fix_agg_order_paths(value)
    elif isinstance(obj, list):
        for item in obj:
            _fix_agg_order_paths(item)

def _normalize_status(obj: Any, fixes: dict[str, str]):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ('term', 'terms'):
                if isinstance(value, dict) and 'mls_status' in value:
                    status_val = value['mls_status']
                    if isinstance(status_val, str) and status_val in fixes:
                        value['mls_status'] = fixes[status_val]
                    elif isinstance(status_val, list):
                        value['mls_status'] = [fixes.get(v, v) if isinstance(v, str) else v for v in status_val]
            _normalize_status(value, fixes)
    elif isinstance(obj, list):
        for item in obj:
            _normalize_status(item, fixes)
_CANONICAL_HOMETYPES: set[str] = {'House', 'Land', 'Condo', 'Townhouse', 'Other', 'MultiFamily', 'Mobile', 'Co-op'}
_HOMETYPE_ALIASES: dict[str, str] = {'land': 'Land', 'lot': 'Land', 'lots': 'Land', 'vacant land': 'Land', 'house': 'House', 'residential': 'House', 'single family': 'House', 'townhouse': 'Townhouse', 'townhome': 'Townhouse', 'condo': 'Condo', 'condominium': 'Condo', 'multifamily': 'MultiFamily', 'multi-family': 'MultiFamily', 'multi family': 'MultiFamily', 'mobile': 'Mobile', 'mobile home': 'Mobile', 'manufactured': 'Mobile', 'other': 'Other', 'co-op': 'Co-op', 'coop': 'Co-op', 'cooperative': 'Co-op'}

def _resolve_hometype(val: str) -> str | None:
    if val in _CANONICAL_HOMETYPES:
        return val
    return _HOMETYPE_ALIASES.get(val.lower())

def _normalize_field_values(obj: Any):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in ('term', 'match', 'wildcard', 'prefix'):
                if isinstance(value, dict):
                    if 'city' in value:
                        city_val = value['city']
                        if isinstance(city_val, str):
                            value['city'] = city_val.upper()
                        elif isinstance(city_val, dict) and 'value' in city_val:
                            city_val['value'] = city_val['value'].upper()
                    if 'county_name' in value:
                        county_val = value['county_name']
                        if isinstance(county_val, str):
                            value['county_name'] = _strip_county_suffix(county_val)
                        elif isinstance(county_val, dict) and 'value' in county_val:
                            county_val['value'] = _strip_county_suffix(county_val['value'])
                    if 'state' in value:
                        state_val = value['state']
                        if isinstance(state_val, str):
                            value['state'] = state_val.upper()
                        elif isinstance(state_val, dict) and 'value' in state_val:
                            state_val['value'] = state_val['value'].upper()
                    if 'mls_hometype.keyword' in value:
                        pt_val = value['mls_hometype.keyword']
                        if isinstance(pt_val, str):
                            label = _resolve_hometype(pt_val)
                            if label is not None:
                                value['mls_hometype.keyword'] = label
                        elif isinstance(pt_val, dict) and 'value' in pt_val:
                            inner = pt_val['value']
                            if isinstance(inner, str):
                                label = _resolve_hometype(inner)
                                if label is not None:
                                    pt_val['value'] = label
            elif key == 'terms':
                if isinstance(value, dict):
                    if 'city' in value and isinstance(value['city'], list):
                        value['city'] = [v.upper() if isinstance(v, str) else v for v in value['city']]
                    if 'county_name' in value and isinstance(value['county_name'], list):
                        value['county_name'] = [_strip_county_suffix(v) if isinstance(v, str) else v for v in value['county_name']]
                    if 'state' in value and isinstance(value['state'], list):
                        value['state'] = [v.upper() if isinstance(v, str) else v for v in value['state']]
                    if 'mls_hometype.keyword' in value and isinstance(value['mls_hometype.keyword'], list):
                        value['mls_hometype.keyword'] = [_resolve_hometype(v) or v if isinstance(v, str) else v for v in value['mls_hometype.keyword']]
            _normalize_field_values(value)
    elif isinstance(obj, list):
        for item in obj:
            _normalize_field_values(item)

def _strip_county_suffix(val: str) -> str:
    if val.endswith(' County'):
        return val[:-len(' County')]
    if val.endswith(' county'):
        return val[:-len(' county')]
    return val

def get_valid_fields() -> set:
    return VALID_FIELDS

def _normalize_county_to_fips(obj: Any) -> None:
    from services.fips_lookup import string_to_fips, pad_fips

    def _try_rewrite_filter_array(filter_arr: list) -> None:
        if not isinstance(filter_arr, list):
            return
        state_value: str | None = None
        state_idx: int | None = None
        for i, clause in enumerate(filter_arr):
            if not isinstance(clause, dict):
                continue
            term = clause.get('term') or {}
            if isinstance(term, dict) and 'state' in term:
                v = term['state']
                if isinstance(v, dict):
                    v = v.get('value')
                if isinstance(v, str) and len(v) == 2:
                    state_value = v.upper()
                    state_idx = i
                    break
        if state_value is None or state_idx is None:
            return
        for i, clause in enumerate(filter_arr):
            if not isinstance(clause, dict) or i == state_idx:
                continue
            term = clause.get('term') or {}
            if isinstance(term, dict) and 'county_name' in term:
                v = term['county_name']
                if isinstance(v, dict):
                    v = v.get('value')
                if isinstance(v, str):
                    fips = string_to_fips(v, state_hint=state_value)
                    if not fips:
                        from services.fips_lookup import city_to_county
                        _city = city_to_county(v, state_hint=state_value)
                        if _city and _city['confident']:
                            fips = _city['fips']
                    if fips:
                        filter_arr[i] = {'term': {'fips': pad_fips(fips)}}
                        del filter_arr[state_idx]
                        return
            terms_clause = clause.get('terms') or {}
            if isinstance(terms_clause, dict) and 'county_name' in terms_clause:
                names = terms_clause['county_name']
                if isinstance(names, list) and all((isinstance(n, str) for n in names)):
                    fips_list: list[str] = []
                    all_resolved = True
                    for n in names:
                        f = string_to_fips(n, state_hint=state_value)
                        if f is None:
                            all_resolved = False
                            break
                        fips_list.append(pad_fips(f))
                    if all_resolved and fips_list:
                        filter_arr[i] = {'terms': {'fips': fips_list}}
                        del filter_arr[state_idx]
                        return

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            bool_clause = node.get('bool')
            if isinstance(bool_clause, dict):
                if isinstance(bool_clause.get('filter'), list):
                    _try_rewrite_filter_array(bool_clause['filter'])
                if isinstance(bool_clause.get('must'), list):
                    _try_rewrite_filter_array(bool_clause['must'])
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)
    _walk(obj)

def _collect_single_unresolved_county(dsl: Any) -> tuple[str, str] | None:
    counties: list[tuple[str, str]] = []
    has_multi_county = False
    has_fips_scope = False

    def _scan_filter_array(arr: list) -> None:
        nonlocal has_multi_county, has_fips_scope
        if not isinstance(arr, list):
            return
        state_value: str | None = None
        for clause in arr:
            if not isinstance(clause, dict):
                continue
            term = clause.get('term') or {}
            if isinstance(term, dict) and 'state' in term:
                v = term['state']
                if isinstance(v, dict):
                    v = v.get('value')
                if isinstance(v, str) and len(v) == 2:
                    state_value = v.upper()
            if isinstance(term, dict) and 'fips' in term:
                has_fips_scope = True
            terms_c = clause.get('terms') or {}
            if isinstance(terms_c, dict):
                if 'fips' in terms_c:
                    has_fips_scope = True
                if 'county_name' in terms_c:
                    has_multi_county = True
        if state_value is None:
            return
        for clause in arr:
            if not isinstance(clause, dict):
                continue
            term = clause.get('term') or {}
            if isinstance(term, dict) and 'county_name' in term:
                v = term['county_name']
                if isinstance(v, dict):
                    v = v.get('value')
                if isinstance(v, str) and v.strip():
                    counties.append((v, state_value))

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            bool_clause = node.get('bool')
            if isinstance(bool_clause, dict):
                for key in ('filter', 'must'):
                    if isinstance(bool_clause.get(key), list):
                        _scan_filter_array(bool_clause[key])
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)
    _walk(dsl)
    if has_multi_county or has_fips_scope:
        return None
    if len(counties) != 1:
        return None
    return counties[0]
_DOM_AGG_ALIASES: tuple[str, ...] = ('dom_median', 'median_dom', 'avg_dom', 'dom_avg')
_PPA_AGG_ALIASES: tuple[str, ...] = ('ppa_median', 'median_ppa', 'avg_ppa', 'ppa_avg')
_PRICE_AGG_ALIASES: tuple[str, ...] = ('price_median', 'median_price', 'avg_price', 'price_avg')
_BUCKET_PRODUCING_AGG_TYPES = ('terms', 'multi_terms', 'significant_terms', 'rare_terms', 'date_histogram', 'auto_date_histogram', 'histogram', 'variable_width_histogram', 'range', 'date_range', 'ip_range', 'geo_distance', 'filters', 'composite')

def _strip_filter_wrapped_metric_subaggs(node) -> None:
    if isinstance(node, dict):
        for key in list(node.keys()):
            child = node[key]
            if isinstance(child, dict) and 'filter' in child and ('aggs' in child):
                logger.debug('A1 rollup strip: removed filter-wrapped sub-agg %r', key)
                del node[key]
                continue
            _strip_filter_wrapped_metric_subaggs(child)
    elif isinstance(node, list):
        for item in node:
            _strip_filter_wrapped_metric_subaggs(item)

def _sanitize_bucket_orders_after_strip(node) -> None:
    if isinstance(node, dict):
        sub_aggs = node.get('aggs') or node.get('aggregations')
        if isinstance(sub_aggs, dict):

            def _paths(body) -> list:
                out = []
                for spec in body.values():
                    if not isinstance(spec, dict):
                        continue
                    bp = spec.get('buckets_path')
                    if isinstance(bp, str):
                        out.append(bp)
                    elif isinstance(bp, dict):
                        out.extend((str(v) for v in bp.values()))
                    for entry in spec.get('sort') or []:
                        if isinstance(entry, dict):
                            out.extend((str(k) for k in entry))
                        elif isinstance(entry, str):
                            out.append(entry)
                return out

            def _path_resolves(path: str, scope: dict) -> bool:
                hops = [h for h in str(path).split('>') if h]
                if not hops:
                    return True
                head = hops[0].split('.')[0]
                if head in ('_count', '_key'):
                    return True
                target = scope.get(head)
                if not isinstance(target, dict):
                    return False
                if len(hops) == 1:
                    return True
                inner = target.get('aggs') or target.get('aggregations')
                if not isinstance(inner, dict):
                    return len(hops) == 2 and (not hops[1].split('.')[0] in scope)
                return _path_resolves('>'.join(hops[1:]), inner)
            while True:
                doomed = [name for name, body in sub_aggs.items() if isinstance(body, dict) and any((not _path_resolves(p, {k: v for k, v in sub_aggs.items() if k != name}) for p in _paths(body)))]
                if not doomed:
                    break
                for name in doomed:
                    logger.warning('A1 rollup sanitize: dropped pipeline agg %r (buckets_path/sort references a stripped agg)', name)
                    del sub_aggs[name]
        for agg_type in _BUCKET_PRODUCING_AGG_TYPES:
            body = node.get(agg_type)
            if not isinstance(body, dict) or 'order' not in body:
                continue
            surviving = set((node.get('aggs') or node.get('aggregations') or {}).keys())

            def _ok(path: str) -> bool:
                root = str(path).split('>')[0].split('.')[0]
                return root in ('_count', '_key') or root in surviving
            order = body['order']
            if isinstance(order, dict):
                kept = {k: v for k, v in order.items() if _ok(k)}
            elif isinstance(order, list):
                kept = [o for o in order if isinstance(o, dict) and all((_ok(k) for k in o))]
            else:
                continue
            if kept != order:
                logger.warning('A1 rollup sanitize: rewrote %s.order %r -> %r (referenced a stripped agg)', agg_type, order, kept if kept else {'_count': 'desc'})
            body['order'] = kept if kept else {'_count': 'desc'}
        for v in node.values():
            _sanitize_bucket_orders_after_strip(v)
    elif isinstance(node, list):
        for item in node:
            _sanitize_bucket_orders_after_strip(item)
_SOLD_ONLY_MEDIAN_FOLD: tuple[tuple[str, tuple[str, ...]], ...] = (('sold_dom_median', ('dom_median', 'median_dom')), ('sold_ppa_median', ('ppa_median', 'median_ppa')), ('sold_price_median', ('price_median', 'median_price')))

def fold_sold_only_medians(obj) -> None:
    if isinstance(obj, dict):
        for sold_key, aliases in _SOLD_ONLY_MEDIAN_FOLD:
            wrapper = obj.get(sold_key)
            if not isinstance(wrapper, dict):
                continue
            inner = wrapper.get('value')
            if not isinstance(inner, dict):
                continue
            values = inner.get('values')
            if not isinstance(values, dict) or values.get('50.0') is None:
                continue
            sold_value = values['50.0']
            written = False
            for alias in aliases:
                target = obj.get(alias)
                if isinstance(target, dict) and isinstance(target.get('values'), dict):
                    target['values'] = {**target['values'], '50.0': sold_value}
                    written = True
            if not written:
                obj[aliases[0]] = {'values': {'50.0': sold_value}}
        for v in obj.values():
            fold_sold_only_medians(v)
    elif isinstance(obj, list):
        for item in obj:
            fold_sold_only_medians(item)
_SOLD_DOM_AGG_NAME = 'sold_dom_median'
_ACTIVE_DOM_AGG_NAME = 'active_dom_median'
_SOLD_PPA_AGG_NAME = 'sold_ppa_median'
_SOLD_PRICE_AGG_NAME = 'sold_price_median'
_SOLD_STATUS_AND_WINDOW_FILTER: dict = {'bool': {'filter': [{'terms': {'mls_status': ['sold', 'Sold', 'Closed']}}, {'range': {'mls_lastsolddate': {'gte': 'now-365d/d'}}}]}}
_ACTIVE_STATUS_AND_WINDOW_FILTER: dict = {'bool': {'filter': [{'term': {'mls_status': 'active'}}, {'range': {'mls_statuschangingdate': {'gte': 'now-365d/d'}}}]}}

def _build_filtered_percentile(filter_clause: dict, field: str) -> dict:
    return {'filter': filter_clause, 'aggs': {'value': {'percentiles': {'field': field, 'percents': [50]}}}}

def _build_filtered_dom_percentile(filter_clause: dict) -> dict:
    return _build_filtered_percentile(filter_clause, 'mls_dom')
_TREND_SOLD_STATUSES = ['sold', 'Sold', 'Closed']

def _trend_window_agg(gte: str, lt: str) -> dict:
    return {'filter': {'bool': {'filter': [{'terms': {'mls_status': _TREND_SOLD_STATUSES}}, {'range': {'mls_lastsolddate': {'gte': gte, 'lt': lt}}}]}}, 'aggs': {'by_month': {'date_histogram': {'field': 'mls_lastsolddate', 'calendar_interval': 'month', 'format': 'yyyy-MM', 'min_doc_count': 0}, 'aggs': {'median_ppa': {'percentiles': {'field': 'mls_priceperacre', 'percents': [50]}}, 'n': {'value_count': {'field': 'mls_priceperacre'}}}}}}

def _trend_counties_in_query(query: Any) -> list:
    found: list = []
    _COUNTY_KEYS = ('county_name', 'county_name.keyword', 'fips')

    def _walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == 'term' and isinstance(v, dict):
                    for fld in _COUNTY_KEYS:
                        cv = v.get(fld)
                        if isinstance(cv, (str, int)):
                            found.append(str(cv))
                        elif isinstance(cv, dict) and isinstance(cv.get('value'), (str, int)):
                            found.append(str(cv['value']))
                elif k == 'terms' and isinstance(v, dict):
                    for fld in _COUNTY_KEYS:
                        cv = v.get(fld)
                        if isinstance(cv, list):
                            found.extend([str(c) for c in cv if isinstance(c, (str, int))])
                else:
                    _walk(v)
        elif isinstance(o, list):
            for it in o:
                _walk(it)
    _walk(query)
    seen = set()
    out = []
    for c in found:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out

def _strip_query_lastsolddate_range(query: Any) -> None:
    if isinstance(query, dict):
        for k in list(query.keys()):
            v = query[k]
            if isinstance(v, list):
                query[k] = [it for it in v if not (isinstance(it, dict) and isinstance(it.get('range'), dict) and ('mls_lastsolddate' in it['range']))]
                for it in query[k]:
                    _strip_query_lastsolddate_range(it)
            elif isinstance(v, dict):
                _strip_query_lastsolddate_range(v)

def ensure_price_trend_aggs(dsl: Any, price_trend: bool) -> Any:
    if not price_trend or not isinstance(dsl, dict):
        return dsl
    try:
        if ElasticsearchService.dsl_targets_population_index(dsl):
            return dsl
    except Exception:
        pass
    query = dsl.get('query')
    counties = _trend_counties_in_query(query) if query is not None else []
    if query is not None:
        _strip_query_lastsolddate_range(query)
    aggs = dsl.get('aggs')
    if not isinstance(aggs, dict):
        aggs = {}
        dsl['aggs'] = aggs
    if len(counties) > 1:
        if 'ppa_trend_by_county' not in aggs:
            aggs['ppa_trend_by_county'] = {'terms': {'field': 'county_name', 'size': 4}, 'aggs': {'ppa_trend': _trend_window_agg('now-12M/M', 'now/M')}}
    else:
        if 'ppa_trend_ty' not in aggs:
            aggs['ppa_trend_ty'] = _trend_window_agg('now-12M/M', 'now/M')
        if 'ppa_trend_ly' not in aggs:
            aggs['ppa_trend_ly'] = _trend_window_agg('now-24M/M', 'now-12M/M')
    dsl['size'] = 0
    return dsl

def _inject_dom_split_aggs(obj: Any) -> None:
    if isinstance(obj, dict):
        has_dom_agg = any((alias in obj and isinstance(obj.get(alias), dict) for alias in _DOM_AGG_ALIASES))
        if has_dom_agg:
            if _SOLD_DOM_AGG_NAME not in obj:
                obj[_SOLD_DOM_AGG_NAME] = _build_filtered_percentile(_SOLD_STATUS_AND_WINDOW_FILTER, 'mls_dom')
            if _ACTIVE_DOM_AGG_NAME not in obj:
                obj[_ACTIVE_DOM_AGG_NAME] = _build_filtered_percentile(_ACTIVE_STATUS_AND_WINDOW_FILTER, 'mls_dom')
        has_ppa_agg = any((alias in obj and isinstance(obj.get(alias), dict) for alias in _PPA_AGG_ALIASES))
        if has_ppa_agg:
            if _SOLD_PPA_AGG_NAME not in obj:
                obj[_SOLD_PPA_AGG_NAME] = _build_filtered_percentile(_SOLD_STATUS_AND_WINDOW_FILTER, 'mls_priceperacre')
        has_price_agg = any((alias in obj and isinstance(obj.get(alias), dict) for alias in _PRICE_AGG_ALIASES))
        if has_price_agg:
            if _SOLD_PRICE_AGG_NAME not in obj:
                obj[_SOLD_PRICE_AGG_NAME] = _build_filtered_percentile(_SOLD_STATUS_AND_WINDOW_FILTER, 'mls_price')
        for v in list(obj.values()):
            _inject_dom_split_aggs(v)
    elif isinstance(obj, list):
        for item in obj:
            _inject_dom_split_aggs(item)
es_service = ElasticsearchService()
