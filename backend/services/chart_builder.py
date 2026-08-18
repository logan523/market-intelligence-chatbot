from __future__ import annotations
'\nservices/chart_builder.py\n\nAnalyzes Elasticsearch aggregation results and generates Chart.js config\nobjects in the "Topographic" visual style (green-to-gold elevation bands,\ncontour lines, ridge plots).\n\nThe pipeline calls `build_charts(es_results)` after every answerable query.\nIf aggregations with chartable data exist, returns a list of Chart.js configs.\nIf not, returns an empty list.\n\nPhase 8: same dict-order-extraction class of bug that bit matrix_builder.py\napplied here too. Sonnet\'s freeform DSL can emit bucket_scripts (str_ratio,\nmos_calc) before canonical metric aggs (dom_median, ppa_median) — chart axes\nwould label "Str Ratio" instead of "DOM (days)". Fixed by preferring the\ncanonical KNOWN_METRIC_AGGS whitelist in _extract_metric_value() and\n_get_metric_label(); falls back to dict-order for non-canonical aggs so\nstate/date charts still work.\n\nAlso fixed: bar/line chart row labels now prefer county_name annotation\n(set by pipeline._annotate_all_fips_buckets) over raw FIPS keys. Charts\nno longer show "47155" instead of "Sevier, TN".\n'
import logging
import math
import statistics
from typing import Any
logger = logging.getLogger(__name__)
from services.chart_theme import TOPO_BG, TOPO_COLORS, TOPO_DARK_GREEN, TOPO_FADED, TOPO_GOLD, TOPO_GREEN, TOPO_GRID
from services.dimension_label import humanize_range_bucket, range_agg_field

def build_charts(es_results: dict, truth_set=None, dsl: dict | None=None, metrics_mentioned: list[str] | None=None, table_keys: set[str] | None=None, period_days: int | None=None, primary_metric: str | None=None, key_kind: str | None=None) -> 'list[ChartSpec]':
    if not isinstance(es_results, dict):
        return []
    aggs = es_results.get('aggregations', {})
    if not aggs and es_results.get('_cross_index'):
        try:
            from services.cross_index_merge import merge_cross_index_buckets
            merged = merge_cross_index_buckets(es_results)
            if merged:
                aggs = {'by_county': {'buckets': merged}}
        except Exception as e:
            import logging as _logging
            _logging.getLogger(__name__).warning('Phase 45i cross-index chart synthesis failed (non-fatal): %s', e)
    if not aggs:
        return []
    truth_keys: set[str] | None = None
    if truth_set is not None:
        counties = getattr(truth_set, 'counties', None)
        if counties is not None:
            truth_keys = set()
            for c in counties:
                fips_val = getattr(c, 'fips', None)
                if fips_val is not None:
                    truth_keys.add(str(fips_val).strip())
                name_val = getattr(c, 'county_name', None)
                if isinstance(name_val, str) and name_val.strip():
                    truth_keys.add(name_val.strip())
                    truth_keys.add(_normalize_entity_label(name_val))
    from services.render_context import ChartSpec
    charts: list[ChartSpec] = []
    _chart_preferred = _preferred_metric_from_dsl(dsl, metrics_mentioned=metrics_mentioned)
    if _has_price_trend_aggs(aggs):
        _ts = _build_timeseries_line_chart(aggs, dsl=dsl)
        if _ts is not None:
            charts.append(_ts)
        return charts[:3]
    for agg_name, agg_data in aggs.items():
        buckets = agg_data.get('buckets', [])
        if not buckets or len(buckets) < 2:
            continue
        buckets = _annotate_derived_chart_metrics(buckets, period_days=period_days, include_mos=_chart_preferred == 'mos')
        _agg_body = (dsl.get('aggs') or dsl.get('aggregations') or {}).get(agg_name) if isinstance(dsl, dict) else None
        _range_field = range_agg_field({'aggs': {agg_name: _agg_body}}) if _agg_body else None
        if _range_field:
            buckets = [{**b, 'county_name': humanize_range_bucket(str(b.get('key', '')), _range_field)} if isinstance(b, dict) else b for b in buckets]
        if truth_keys is not None and agg_name == 'by_county':
            filtered = []
            for b in buckets:
                if not isinstance(b, dict):
                    continue
                key = b.get('key')
                county_name = b.get('county_name')
                key_str = str(key).strip() if key is not None else ''
                name_str = str(county_name).strip() if isinstance(county_name, str) else ''
                if key_str in truth_keys or name_str in truth_keys:
                    filtered.append(b)
            buckets = filtered
            if not buckets or len(buckets) < 2:
                continue
        if table_keys is not None:
            _norm_to_table_key: dict[str, str] = {}
            for _k in table_keys:
                _norm_to_table_key.setdefault(_normalize_entity_label(_k), _k)
            _kept: list = []
            for b in buckets:
                if not isinstance(b, dict):
                    continue
                key_s = str(b.get('key', '')).strip()
                cname = str(b.get('county_name', '')).strip()
                label = _bucket_chart_label(b, key_kind=key_kind)
                if key_s in table_keys:
                    match = key_s
                elif cname in table_keys:
                    match = cname
                elif label in table_keys:
                    match = label
                else:
                    match = _norm_to_table_key.get(_normalize_entity_label(label)) or _norm_to_table_key.get(_normalize_entity_label(key_s))
                if match is None:
                    continue
                if match != label:
                    b = {**b, 'county_name': match}
                _kept.append(b)
            buckets = _kept
            if not buckets or len(buckets) < 2:
                continue
        chart_type = _classify_aggregation(agg_name, agg_data, buckets)
        if chart_type == 'bar':
            spec = _build_bar_chart(agg_name, buckets, dsl=dsl, metrics_mentioned=metrics_mentioned, primary_metric=primary_metric, key_kind=key_kind)
        elif chart_type == 'polar':
            spec = _build_polar_chart(agg_name, buckets, key_kind=key_kind)
        elif chart_type == 'line':
            spec = _build_line_chart(agg_name, buckets, key_kind=key_kind)
        else:
            continue
        if spec is not None:
            try:
                base_caption = _generate_caption(chart_type, None, buckets, displayed_values=list(spec.displayed_values), agg_name=agg_name, metric_label=spec.metric_label or None, key_kind=key_kind, table_total=len(table_keys) if table_keys is not None else None)
            except Exception as e:
                logger.warning('Chart caption generation failed (non-fatal): %s', e)
                base_caption = None
            outlier_note = spec.__dict__.pop('_outlier_note', None)
            if base_caption and outlier_note:
                spec.caption = f'{base_caption} {outlier_note}'
            elif outlier_note:
                spec.caption = outlier_note
            else:
                spec.caption = base_caption
            spec.__dict__.pop('_outlier_idxs', None)
            charts.append(spec)
    return charts[:3]
_ENTITY_LABEL_BY_AGG: dict[str, str] = {'by_county': 'counties', 'by_state': 'states', 'by_city': 'cities', 'by_zip': 'ZIP codes', 'by_year': 'years', 'by_month': 'months', 'by_propertyid': 'listings', 'by_acreage': 'acreage bands', 'by_property_type': 'property types', 'by_hometype': 'property types', 'by_status': 'statuses'}
_PERCENTAGE_LABEL_MARKERS = ('(%)',)
_CURRENCY_LABEL_MARKERS = ('$', 'ppa', 'price')
_DURATION_LABEL_MARKERS = ('(days)', '(months)', 'dom', 'mos')
import re
_CENTRAL_TENDENCY_RE = re.compile('\\b(median|avg|average|mean)\\b', re.IGNORECASE)

def _is_central_tendency(metric_label: str | None) -> bool:
    return bool(_CENTRAL_TENDENCY_RE.search(str(metric_label or '')))

def _metric_kind_from_label(metric_label: str | None) -> str:
    if not metric_label:
        return 'count'
    label_lc = metric_label.lower()
    for marker in _PERCENTAGE_LABEL_MARKERS:
        if marker.lower() in label_lc:
            return 'percentage'
    for marker in _CURRENCY_LABEL_MARKERS:
        if marker.lower() in label_lc:
            return 'currency'
    for marker in _DURATION_LABEL_MARKERS:
        if marker.lower() in label_lc:
            return 'duration'
    return 'count'

def _scope_suffix(n: int, total: int | None, entity_label: str) -> str:
    if isinstance(total, int) and total > n:
        return f' (charted: top {n} of the {total} {entity_label} shown)'
    return ''

def _summary_caption(values: list[float], metric_kind: str, metric_label: str | None, entity_label: str, n: int, total_entities: int | None=None) -> str:
    if not values:
        return ''
    sorted_v = sorted(values)
    lo = sorted_v[0]
    hi = sorted_v[-1]
    mid = sorted_v[len(sorted_v) // 2]
    label_clean = (metric_label or 'Value').strip()
    if label_clean.lower().startswith('median '):
        label_clean = label_clean[len('median '):].strip()
    if metric_kind == 'percentage':
        bare = label_clean.replace('(%)', '').strip()
        return f'Median {bare}: {mid:.1f}% across {n} {entity_label}; range {lo:.1f}–{hi:.1f}%.' + _scope_suffix(n, total_entities, entity_label)
    if metric_kind == 'currency':
        return f'Median {label_clean}: ${mid:,.0f} across {n} {entity_label}; range ${lo:,.0f}–${hi:,.0f}.' + _scope_suffix(n, total_entities, entity_label)
    if metric_kind == 'duration':
        unit = 'days' if 'day' in label_clean.lower() else 'months'
        bare = label_clean.replace('(days)', '').replace('(months)', '').strip()
        return f'Median {bare}: {mid:.0f} {unit} across {n} {entity_label}; range {lo:.0f}–{hi:.0f} {unit}.' + _scope_suffix(n, total_entities, entity_label)
    return f'Range spans {lo:,.0f} to {hi:,.0f} across {n} {entity_label}.'

def _entity_label_for_agg(agg_name: str | None, key_kind: str | None=None) -> str:
    if key_kind == 'zip':
        return 'ZIP codes'
    if not agg_name:
        return 'entries'
    label = _ENTITY_LABEL_BY_AGG.get(agg_name)
    if label:
        return label
    lowered = agg_name.lower()
    for key, lab in _ENTITY_LABEL_BY_AGG.items():
        if key in lowered:
            return lab
    if 'range' in lowered or 'band' in lowered:
        return 'ranges'
    return 'entries'

def _generate_caption(chart_type: str, chart: dict, buckets: list[dict], displayed_values: list[float] | None=None, agg_name: str | None=None, metric_label: str | None=None, key_kind: str | None=None, table_total: int | None=None) -> str | None:
    if not buckets and (not displayed_values):
        return None
    entity_label = _entity_label_for_agg(agg_name, key_kind=key_kind)
    metric_kind = _metric_kind_from_label(metric_label)
    if chart_type in ('polar', 'bar'):
        if displayed_values:
            values = displayed_values
            n = len(values)
        else:
            n = len(buckets)
            values = [int(b.get('doc_count') or 0) for b in buckets]
            if sum(values) == 0:
                values = []
                for b in buckets:
                    metric_val = _first_metric_value(b)
                    if metric_val is None:
                        return None
                    values.append(float(metric_val))
        total = sum(values)
        if total <= 0:
            return None
        _disclosed_total = table_total if table_total is not None else len(buckets) if buckets else None
        if n >= 4 and (metric_kind in ('percentage', 'currency', 'duration') or _is_central_tendency(metric_label)):
            return _summary_caption(values, metric_kind, metric_label, entity_label, n, total_entities=_disclosed_total)
        if n >= 4:
            top_k = min(3, n)
            top_share = sum(sorted(values, reverse=True)[:top_k]) / total * 100
            return f'Top {top_k} {entity_label} account for {top_share:.0f}% of the total across {n} {entity_label}.' + _scope_suffix(n, _disclosed_total, entity_label)
        high = max(values)
        low = min(values)
        if low == 0:
            return f'Leading entry is {high:,.0f}; lowest has no recorded activity.'
        ratio = high / low
        if ratio >= 2.0:
            return f'Top entry is {ratio:.1f}x the bottom ({high:,.0f} vs {low:,.0f}).'
        return f'Range spans {low:,.0f} to {high:,.0f} across {n} {entity_label}.'
    if chart_type == 'line':
        metric_vals = [_first_metric_value(b) for b in buckets]
        metric_vals = [float(v) for v in metric_vals if v is not None]
        if len(metric_vals) < 2:
            return None
        first_val = metric_vals[0]
        last_val = metric_vals[-1]
        if first_val == 0:
            return None
        pct_change = (last_val - first_val) / first_val * 100
        direction = 'up' if pct_change > 0 else 'down'
        return f'Trend is {direction} {abs(pct_change):.1f}% from start to end of the series ({first_val:,.0f} → {last_val:,.0f}).'
    return None

def _first_metric_value(bucket: dict) -> float | int | None:
    for key, val in bucket.items():
        if key in ('key', 'key_as_string', 'doc_count', 'from', 'to', 'from_as_string', 'to_as_string'):
            continue
        if isinstance(val, dict) and 'value' in val:
            v = val['value']
            if v is None:
                continue
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None
_COMPOSITION_AGGS = {'by_property_type', 'by_propertytype', 'by_hometype', 'by_type', 'by_status', 'by_land_use', 'by_landuse', 'by_land_use_category'}

def _classify_aggregation(agg_name: str, agg_data: dict, buckets: list[dict]) -> str | None:
    first_bucket = buckets[0]
    if 'key_as_string' in first_bucket and _looks_like_date(first_bucket.get('key_as_string', '')):
        return 'line'
    if agg_name in _COMPOSITION_AGGS:
        return 'polar'
    has_metric_subagg = any((isinstance(first_bucket.get(k), dict) and ('value' in first_bucket[k] or 'values' in first_bucket[k]) for k in first_bucket if k not in ('key', 'key_as_string', 'doc_count', 'from', 'to', 'from_as_string', 'to_as_string')))
    if has_metric_subagg:
        return 'bar'
    _GEO_RANK_AGGS = {'by_county', 'by_state', 'by_city', 'by_zip', 'by_fips', 'by_market'}
    if agg_name in _GEO_RANK_AGGS:
        return 'bar'
    return 'polar'

def _looks_like_date(s: str) -> bool:
    import re
    return bool(re.match('\\d{4}-\\d{2}', s))

def _sanitize_float(value: float) -> float:
    if math.isnan(value) or math.isinf(value):
        return 0.0
    return value
_CANONICAL_METRIC_AGGS: tuple[str, ...] = ('dom_median', 'mos', 'str_pct', 'ar_pct', 'ppa_median', 'price_median', 'sold_count', 'active_count')
_BUCKET_STRUCTURAL_KEYS: frozenset[str] = frozenset({'key', 'key_as_string', 'doc_count', 'from', 'to', 'from_as_string', 'to_as_string', 'county_name', 'state_rollup', '_computed'})

def _try_extract_subagg_value(sub_agg: dict) -> float | None:
    if not isinstance(sub_agg, dict):
        return None
    if 'value' in sub_agg and sub_agg['value'] is not None:
        try:
            return _sanitize_float(float(sub_agg['value']))
        except (TypeError, ValueError):
            return None
    if 'values' in sub_agg and isinstance(sub_agg['values'], dict):
        vals = sub_agg['values']
        if '50.0' in vals and vals['50.0'] is not None:
            try:
                return _sanitize_float(float(vals['50.0']))
            except (TypeError, ValueError):
                return None
        for pct_val in vals.values():
            if pct_val is not None:
                try:
                    return _sanitize_float(float(pct_val))
                except (TypeError, ValueError):
                    continue
    return None
_CANONICAL_TO_SOLD_ONLY: dict[str, str] = {'dom_median': 'sold_dom_median', 'median_dom': 'sold_dom_median', 'ppa_median': 'sold_ppa_median', 'median_ppa': 'sold_ppa_median', 'price_median': 'sold_price_median', 'median_price': 'sold_price_median'}

def _thin_sold_median(bucket: dict, key: str, *, min_n: int=3) -> bool:
    sold_key = _CANONICAL_TO_SOLD_ONLY.get(key)
    if not sold_key or not isinstance(bucket, dict):
        return False
    wrapper = bucket.get(sold_key)
    if not isinstance(wrapper, dict):
        return False
    n = wrapper.get('doc_count')
    return isinstance(n, int) and n < min_n

def _sold_only_preferred(bucket: dict, key: str) -> float | None:
    sold_key = _CANONICAL_TO_SOLD_ONLY.get(key)
    if not sold_key or not isinstance(bucket, dict):
        return None
    wrapper = bucket.get(sold_key)
    if not isinstance(wrapper, dict):
        return None
    inner = wrapper.get('value')
    if not isinstance(inner, dict):
        return None
    return _try_extract_subagg_value(inner)

def _extract_metric_value(bucket: dict, preferred_metric: str | None=None) -> float | None:
    if preferred_metric:
        if _thin_sold_median(bucket, preferred_metric):
            return None
        value = _sold_only_preferred(bucket, preferred_metric)
        if value is not None:
            return value
        sub_agg = bucket.get(preferred_metric)
        if sub_agg is not None:
            value = _try_extract_subagg_value(sub_agg)
            if value is not None:
                return value
        for computed_key, canonical in _COMPUTED_TO_CANONICAL.items():
            if canonical == preferred_metric:
                sub_agg = bucket.get(computed_key)
                if sub_agg is not None:
                    value = _try_extract_subagg_value(sub_agg)
                    if value is not None:
                        return value
    for canonical_key in _CANONICAL_METRIC_AGGS:
        sub_agg = bucket.get(canonical_key)
        if sub_agg is not None:
            if _thin_sold_median(bucket, canonical_key):
                continue
            value = _sold_only_preferred(bucket, canonical_key)
            if value is not None:
                return value
            value = _try_extract_subagg_value(sub_agg)
            if value is not None:
                return value
    for k, v in bucket.items():
        if k in _BUCKET_STRUCTURAL_KEYS or k in _CANONICAL_METRIC_AGGS:
            continue
        if isinstance(v, dict):
            if _thin_sold_median(bucket, k):
                continue
            value = _sold_only_preferred(bucket, k)
            if value is not None:
                return value
            value = _try_extract_subagg_value(v)
            if value is not None:
                return value
    return None

def _get_metric_label(bucket: dict, preferred_metric: str | None=None) -> str:
    if preferred_metric:
        sub_agg = bucket.get(preferred_metric)
        if isinstance(sub_agg, dict) and ('value' in sub_agg or 'values' in sub_agg):
            return _humanize_field(preferred_metric)
        for computed_key, canonical in _COMPUTED_TO_CANONICAL.items():
            if canonical == preferred_metric:
                sub_agg = bucket.get(computed_key)
                if isinstance(sub_agg, dict) and ('value' in sub_agg or 'values' in sub_agg):
                    return _humanize_field(preferred_metric)
    for canonical_key in _CANONICAL_METRIC_AGGS:
        sub_agg = bucket.get(canonical_key)
        if isinstance(sub_agg, dict) and ('value' in sub_agg or 'values' in sub_agg):
            return _humanize_field(canonical_key)
    for k, v in bucket.items():
        if k in _BUCKET_STRUCTURAL_KEYS or k in _CANONICAL_METRIC_AGGS:
            continue
        if isinstance(v, dict) and ('value' in v or 'values' in v):
            return _humanize_field(k)
    return 'Value'

def _bucket_chart_label(bucket: dict, key_kind: str | None=None) -> str:
    from services.render_format import chart_entity_label
    return chart_entity_label(bucket, key_kind=key_kind)
from services.render_format import normalize_entity_label as _normalize_entity_label

def _annotate_derived_chart_metrics(buckets: list, period_days: int | None=None, include_mos: bool=False) -> list:
    from services.metrics import derive_market_ratios
    out: list = []
    for b in buckets:
        if not isinstance(b, dict):
            out.append(b)
            continue
        sold_block = b.get('sold_count')
        active_block = b.get('active_count')
        sold = sold_block.get('doc_count') if isinstance(sold_block, dict) else None
        active = active_block.get('doc_count') if isinstance(active_block, dict) else None
        if not isinstance(sold, int) or not isinstance(active, int):
            out.append(b)
            continue
        ratios = derive_market_ratios(b.get('doc_count'), sold, active, period_days=period_days or 365)
        nb = {**b}
        if ratios.str_pct is not None and 'str_pct' not in nb:
            nb['str_pct'] = {'value': ratios.str_pct}
        if ratios.ar_pct is not None and 'ar_pct' not in nb:
            nb['ar_pct'] = {'value': ratios.ar_pct}
        if include_mos and ratios.mos is not None and ('mos' not in nb):
            nb['mos'] = {'value': ratios.mos}
        out.append(nb)
    return out
_METRIC_SORT_DIRECTION: dict[str, str] = {'DOM (days)': 'asc', 'MoS (months)': 'asc', 'STR (%)': 'desc', 'AR (%)': 'desc', 'Median PPA': 'desc', 'Median Price': 'desc', 'Sold (n)': 'desc', 'Active (n)': 'desc'}
_METRIC_LABEL_TO_AGG_KEY: dict[str, str] = {'DOM (days)': 'dom_median', 'MoS (months)': 'mos', 'STR (%)': 'str_pct', 'AR (%)': 'ar_pct', 'Median PPA': 'ppa_median', 'Median Price': 'price_median', 'Sold (n)': 'sold_count', 'Active (n)': 'active_count'}

def _terms_order_direction(dsl: dict | None, metric_key: str) -> str | None:
    if not isinstance(dsl, dict):
        return None
    aggs = dsl.get('aggs') or dsl.get('aggregations') or {}
    if not isinstance(aggs, dict):
        return None
    for agg_body in aggs.values():
        if not isinstance(agg_body, dict):
            continue
        terms = agg_body.get('terms')
        if not isinstance(terms, dict):
            continue
        order = terms.get('order')
        if isinstance(order, dict):
            direction = order.get(metric_key)
            if direction in ('asc', 'desc'):
                return direction
        elif isinstance(order, list):
            for clause in order:
                if isinstance(clause, dict):
                    direction = clause.get(metric_key)
                    if direction in ('asc', 'desc'):
                        return direction
    return None
_CLASSIFIER_TOKEN_TO_METRIC: dict[str, str] = {'str': 'str_pct', 'dom': 'dom_median', 'mos': 'mos', 'ppa': 'ppa_median', 'median_price': 'price_median', 'absorption_rate': 'ar_pct', 'sold_count': 'sold_count', 'active_count': 'active_count'}
_COMPUTED_TO_CANONICAL: dict[str, str] = {'str_calc': 'str_pct', 'mos_calc': 'mos', 'ar_calc': 'ar_pct', 'sold_dom_median': 'dom_median', 'active_dom_median': 'dom_median', 'sold_ppa_median': 'ppa_median'}

def _preferred_metric_from_dsl(dsl: dict | None, metrics_mentioned: list[str] | None=None) -> str | None:
    canonical_set = set(_CANONICAL_METRIC_AGGS)
    if isinstance(metrics_mentioned, list):
        for token in metrics_mentioned:
            canonical = _CLASSIFIER_TOKEN_TO_METRIC.get(token)
            if canonical and canonical in canonical_set:
                return canonical
    if isinstance(dsl, dict):
        aggs = dsl.get('aggs') or dsl.get('aggregations') or {}
        if isinstance(aggs, dict):
            for agg_body in aggs.values():
                if not isinstance(agg_body, dict):
                    continue
                terms = agg_body.get('terms')
                if not isinstance(terms, dict):
                    continue
                order = terms.get('order')
                if isinstance(order, dict):
                    for key in order:
                        if key in canonical_set:
                            return key
                        mapped = _COMPUTED_TO_CANONICAL.get(key)
                        if mapped:
                            return mapped
                elif isinstance(order, list):
                    for clause in order:
                        if isinstance(clause, dict):
                            for key in clause:
                                if key in canonical_set:
                                    return key
                                mapped = _COMPUTED_TO_CANONICAL.get(key)
                                if mapped:
                                    return mapped
    return None

def _humanize_field(field_name: str) -> str:
    mappings = {'avg_price': 'Avg Price', 'avg_ppa': 'Avg Price/Acre', 'median_price': 'Median Price', 'median_ppa': 'Median Price/Acre', 'avg_dom': 'Avg Days on Market', 'avg_acres': 'Avg Acreage', 'total_listings': 'Total Listings', 'avg_mls_price': 'Avg Price', 'avg_mls_priceperacre': 'Avg Price/Acre', 'dom_median': 'DOM (days)', 'ppa_median': 'Median PPA', 'price_median': 'Median Price', 'sold_count': 'Sold (n)', 'active_count': 'Active (n)', 'mos': 'MoS (months)', 'str_pct': 'STR (%)', 'ar_pct': 'AR (%)'}
    return mappings.get(field_name, field_name.replace('_', ' ').title())

def _humanize_agg_name(agg_name: str, key_kind: str | None=None) -> str:
    if key_kind == 'zip':
        return 'By ZIP'
    mappings = {'by_state': 'By State', 'by_county': 'By County', 'by_county_name': 'By County', 'by_city': 'By City', 'by_type': 'By Property Type', 'by_hometype': 'By Property Type', 'by_status': 'By Status', 'price_over_time': 'Price Trend', 'listings_over_time': 'Listing Volume', 'by_date': 'Over Time'}
    return mappings.get(agg_name, agg_name.replace('_', ' ').title())

def _format_value(val: float, metric_label: str) -> str:
    from services.precision_contract import precision_for
    label_lower = metric_label.lower()
    if 'price' in label_lower or 'ppa' in label_lower:
        if val >= 1000000:
            return f'${val / 1000000:.1f}M'
        if val >= 1000:
            return f'${val / 1000:.1f}K'
        return f"${val:,.{precision_for('price')}f}"
    if 'acre' in label_lower:
        return f"{val:,.{precision_for('acres')}f} ac"
    if 'day' in label_lower:
        return f"{val:.{precision_for('dom')}f}d"
    if val >= 1000000:
        return f'{val / 1000000:.1f}M'
    if val >= 1000:
        return f'{val / 1000:.1f}K'
    return f'{val:,.0f}'

def _signed_pct(v: float, ref: float) -> str:
    if not ref:
        return ''
    d = (v - ref) / ref * 100.0
    return f'+{d:.0f}%' if d >= 0 else f'{d:.0f}%'

def _bar_subtitle(metric_label: str, metric_kind: str, count_ranking: bool, n_shown: int, n_total: int) -> 'str | None':
    ml = (metric_label or '').lower()
    parts: list[str] = []
    if count_ranking and n_total and (n_total > n_shown):
        parts.append(f'top {n_shown} of {n_total}')
    if metric_kind == 'duration' or 'dom' in ml or 'day' in ml:
        parts.append('lower = faster-moving market')
    elif _is_central_tendency(metric_label) and ('acre' in ml or 'lot' in ml):
        parts.append('larger = bigger parcels')
    elif (count_ranking or metric_kind == 'count') and (not _is_central_tendency(metric_label)):
        parts.append('more = larger inventory')
    elif 'str' in ml or metric_kind == 'percentage':
        parts.append('higher = stronger sell-through')
    elif 'ppa' in ml or 'price' in ml or 'acre' in ml or (metric_kind == 'currency'):
        parts.append('higher = pricier land')
    return ' · '.join(parts) if parts else None

def _bar_enrichment(values: list[float], metric_label: str, metric_kind: str, count_ranking: bool, n_shown: int, n_total: int) -> 'tuple[dict | None, list[str], list[str], str | None]':
    reference_line: 'dict | None' = None
    bar_deltas: list[str] = []
    rank_labels: list[str] = [f'#{i + 1}' for i in range(n_shown)] if count_ranking else []
    subtitle = _bar_subtitle(metric_label, metric_kind, count_ranking, n_shown, n_total)
    if not values or len(values) < 2:
        return (reference_line, bar_deltas, rank_labels, subtitle)
    ref_val = statistics.median(values)
    if not ref_val:
        return (reference_line, bar_deltas, rank_labels, subtitle)
    if count_ranking:
        reference_line = {'value': ref_val, 'label': f'typical county ≈ {_format_value(ref_val, metric_label)}'}
        total = sum(values) or 1.0
        rank_labels = [f'#{i + 1} · {values[i] / total * 100:.0f}% of total' for i in range(len(values))]
    else:
        reference_line = {'value': ref_val, 'label': f'median · {_format_value(ref_val, metric_label)}'}
        bar_deltas = [_signed_pct(v, ref_val) for v in values]
    return (reference_line, bar_deltas, rank_labels, subtitle)

def _topo_gradient(n: int) -> list[str]:
    if n == 1:
        return [TOPO_GREEN]
    r0, g0, b0 = (30, 51, 32)
    r1, g1, b1 = (196, 163, 90)
    colors = []
    for i in range(n):
        t = i / (n - 1)
        r = int(r0 + (r1 - r0) * t)
        g = int(g0 + (g1 - g0) * t)
        b = int(b0 + (b1 - b0) * t)
        colors.append(f'rgba({r},{g},{b},0.75)')
    return colors

def _compute_outlier_cap(values: list[float]) -> tuple[float | None, list[int]]:
    if not values or len(values) < 4:
        return (None, [])
    nonzero = sorted((v for v in values if v > 0))
    if len(nonzero) < 2:
        return (None, [])
    mid = len(nonzero) // 2
    if len(nonzero) % 2 == 0:
        median = (nonzero[mid - 1] + nonzero[mid]) / 2.0
    else:
        median = nonzero[mid]
    if median <= 0:
        return (None, [])
    max_val = max(values)
    if max_val < 3 * median:
        return (None, [])
    sorted_desc = sorted(values, reverse=True)
    second_tall = sorted_desc[1] if len(sorted_desc) > 1 else median
    cap = max(median * 3.0, second_tall * 1.1)
    outliers = [i for i, v in enumerate(values) if v > cap]
    return (cap, outliers)

def _outlier_caption_suffix(values: list[float], labels: list[str], outliers: list[int], metric_label: str) -> str | None:
    if not outliers:
        return None
    parts: list[str] = []
    for idx in outliers[:2]:
        if idx >= len(labels) or idx >= len(values):
            continue
        parts.append(f'{labels[idx]} ({_format_value(values[idx], metric_label)})')
    if not parts:
        return None
    extra = '' if len(outliers) <= 2 else f' and {len(outliers) - 2} more'
    return f"Note: {', '.join(parts)}{extra} extend beyond the chart's visible range."
_CANON_METRIC_LABEL: dict[str, str] = {'dom': 'DOM (days)', 'ppa': 'Median PPA', 'price': 'Median Price', 'str_pct': 'STR (%)', 'ar_pct': 'AR (%)', 'mos': 'MoS (months)', 'density': 'Density (pop/sqmi)', 'growth': '10yr Growth'}

def _build_bar_chart(agg_name: str, buckets: list[dict], dsl: dict | None=None, metrics_mentioned: list[str] | None=None, primary_metric: str | None=None, key_kind: str | None=None) -> 'ChartSpec | None':
    eligible = [b for b in buckets if not b.get('state_rollup')]
    if len(eligible) < 2:
        return None
    preferred = _preferred_metric_from_dsl(dsl, metrics_mentioned=metrics_mentioned)
    triples: list[tuple[str, float, str]] = []
    _metric_kind: str | None = None
    _count_ranking = False
    if primary_metric:
        from services.metric_registry import get_kind as _get_kind
        from services.derived_metrics import resolve_mos_window
        from services.narrow_table_header import extract_metric_value as _canonical_extract, normalize_metric_token as _normalize_metric, sort_buckets_by_metric as _canonical_sort
        _canon = _normalize_metric(primary_metric) or primary_metric
        _label = _CANON_METRIC_LABEL.get(_canon, _humanize_field(_canon))
        from services.elasticsearch import extract_terms_order_direction
        _dsl_direction = extract_terms_order_direction(dsl, _canon)
        for b in _canonical_sort(eligible, _canon, _dsl_direction):
            v = _canonical_extract(b, _canon, resolve_mos_window(dsl))
            if v is None:
                continue
            triples.append((_bucket_chart_label(b, key_kind=key_kind), float(v), _label))
        _metric_kind = _get_kind(_canon)
    else:
        for b in eligible:
            val = _extract_metric_value(b, preferred_metric=preferred)
            if val is None:
                continue
            triples.append((_bucket_chart_label(b, key_kind=key_kind), val, _get_metric_label(b, preferred_metric=preferred)))
    _STRUCT_KEYS = ('key', 'key_as_string', 'doc_count', 'from', 'to', 'from_as_string', 'to_as_string')
    _has_metric_subagg = any((isinstance(b.get(k), dict) and ('value' in b[k] or 'values' in b[k]) for b in eligible for k in b if k not in _STRUCT_KEYS))
    if not triples and (not _has_metric_subagg):
        from services.elasticsearch import ElasticsearchService as _ES
        _count_label = 'Parcels' if isinstance(dsl, dict) and _ES.dsl_targets_parcel_index(dsl) else 'Listings'
        _counted = sorted(((b, int(b.get('doc_count') or 0)) for b in eligible if b.get('doc_count')), key=lambda bc: bc[1], reverse=True)
        for b, cnt in _counted:
            triples.append((_bucket_chart_label(b, key_kind=key_kind), float(cnt), _count_label))
        if triples:
            _metric_kind = 'count'
            _count_ranking = True
    if len(triples) < 2:
        return None
    unique_metric_labels = {t[2] for t in triples}
    if len(unique_metric_labels) > 1:
        return None
    metric_label = triples[0][2]
    if _metric_kind is None:
        _metric_kind = _metric_kind_from_label(metric_label)
    if not primary_metric:
        metric_agg_key = _METRIC_LABEL_TO_AGG_KEY.get(metric_label)
        dsl_direction = _terms_order_direction(dsl, metric_agg_key) if metric_agg_key else None
        direction = dsl_direction or _METRIC_SORT_DIRECTION.get(metric_label)
        if direction in ('asc', 'desc'):
            triples.sort(key=lambda t: t[1], reverse=direction == 'desc')
    triples = triples[:8]
    labels = [t[0] for t in triples]
    values = [t[1] for t in triples]
    if all((v == 0 for v in values)):
        return None
    _displayed_values = list(values)
    title = f'{metric_label} {_humanize_agg_name(agg_name, key_kind=key_kind)}'
    y_cap, outlier_idxs = _compute_outlier_cap(values)
    reference_line, bar_deltas, _rank_labels, subtitle = _bar_enrichment(values, metric_label, _metric_kind, _count_ranking, n_shown=len(labels), n_total=len(eligible))
    from services.render_context import ChartSpec
    spec = ChartSpec.model_construct(chart_type='bar', title=title, metric_label=metric_label, metric_kind=_metric_kind, labels=labels, values=list(values), displayed_values=list(_displayed_values), source_attributions=[], caption=None, y_cap=y_cap, orientation='horizontal' if _count_ranking and len(labels) > 5 else 'vertical', use_value_ranked_colors=_count_ranking, rank_labels=_rank_labels, subtitle=subtitle, reference_line=reference_line, bar_deltas=bar_deltas)
    spec.__dict__['_outlier_idxs'] = outlier_idxs
    spec.__dict__['_outlier_note'] = _outlier_caption_suffix(values, labels, outlier_idxs, metric_label)
    return spec

def _build_polar_chart(agg_name: str, buckets: list[dict], key_kind: str | None=None) -> 'ChartSpec | None':
    eligible = [b for b in buckets if not b.get('state_rollup')]
    if len(eligible) < 2:
        return None
    triples: list[tuple[str, float, str]] = []
    if agg_name not in _COMPOSITION_AGGS:
        for b in eligible[:6]:
            val = _extract_metric_value(b)
            if val is not None:
                triples.append((_bucket_chart_label(b, key_kind=key_kind), val, _get_metric_label(b)))
    if triples and len({t[2] for t in triples}) == 1:
        labels = [t[0] for t in triples]
        values = [t[1] for t in triples]
        metric_label = triples[0][2]
        title = f'{metric_label} {_humanize_agg_name(agg_name, key_kind=key_kind)}'
    else:
        labels = [_bucket_chart_label(b, key_kind=key_kind) for b in eligible[:6]]
        values = [float(b.get('doc_count', 0)) for b in eligible[:6]]
        title = _humanize_agg_name(agg_name, key_kind=key_kind)
        metric_label = None
    if not values or all((v == 0 for v in values)):
        return None
    _displayed_values = list(values)
    is_share = metric_label is None
    chart_type = 'doughnut' if is_share else 'polar'
    center_total: 'str | None' = None
    _subtitle: 'str | None' = None
    _legend = False
    if is_share:
        total = sum(values)
        center_total = f'{int(round(total)):,}\nin view'
        _subtitle = 'arc = share of the total shown'
        _legend = True
    from services.render_context import ChartSpec
    spec = ChartSpec.model_construct(chart_type=chart_type, title=title, metric_label=metric_label or '', metric_kind=_metric_kind_from_label(metric_label), labels=labels, values=list(values), displayed_values=list(_displayed_values), source_attributions=[], caption=None, y_cap=None, center_total=center_total, subtitle=_subtitle, legend=_legend)
    spec.__dict__['_outlier_idxs'] = []
    spec.__dict__['_outlier_note'] = None
    return spec

def _build_line_chart(agg_name: str, buckets: list[dict], key_kind: str | None=None) -> 'ChartSpec | None':
    eligible = [b for b in buckets if not b.get('state_rollup')]
    if len(eligible) < 2:
        return None
    labels = []
    values = []
    for b in eligible[:12]:
        label = _bucket_chart_label(b, key_kind=key_kind)
        if len(label) > 7:
            label = label[:7]
        labels.append(label)
        val = _extract_metric_value(b)
        if val is None:
            val = float(b.get('doc_count', 0))
        values.append(val)
    if not values or all((v == 0 for v in values)):
        return None
    label_source = next((b for b in eligible if _get_metric_label(b) != 'Value'), eligible[0])
    metric_label = _get_metric_label(label_source)
    title = f'{metric_label} {_humanize_agg_name(agg_name, key_kind=key_kind)}'
    from services.render_context import ChartSpec
    spec = ChartSpec.model_construct(chart_type='line', title=title, metric_label=metric_label, metric_kind=_metric_kind_from_label(metric_label), labels=labels, values=list(values), displayed_values=list(values), source_attributions=[], caption=None, y_cap=None)
    spec.__dict__['_outlier_idxs'] = []
    spec.__dict__['_outlier_note'] = None
    return spec
_TREND_MIN_MONTH_DOCS = 3
_TREND_PPA_MIN = 50.0
_TREND_PPA_MAX = 500000.0
_TREND_MIN_MONTHS_FOR_ANNOTATION = 6
_MONTH_ABBR = {'01': 'Jan', '02': 'Feb', '03': 'Mar', '04': 'Apr', '05': 'May', '06': 'Jun', '07': 'Jul', '08': 'Aug', '09': 'Sep', '10': 'Oct', '11': 'Nov', '12': 'Dec'}

def _read_trend_month_buckets(by_month_agg: dict) -> 'list[tuple[str, float | None, int, str]]':
    out: 'list[tuple[str, float | None, int, str]]' = []
    for b in by_month_agg.get('buckets') or []:
        ks = str(b.get('key_as_string') or '')
        mm = ks.split('-')[1] if '-' in ks else ks[:2]
        label = _MONTH_ABBR.get(mm, ks[:3])
        n = int((b.get('n') or {}).get('value') or b.get('doc_count') or 0)
        _pm = b.get('median_ppa') or b.get('ppa_median') or {}
        pv = (_pm.get('values') or {}).get('50.0')
        val: 'float | None' = None
        if pv is not None and n >= _TREND_MIN_MONTH_DOCS:
            try:
                fv = float(pv)
                if _TREND_PPA_MIN <= fv <= _TREND_PPA_MAX:
                    val = fv
            except (TypeError, ValueError):
                val = None
        out.append((label, val, n, mm))
    return out

def _trend_county_from_dsl(dsl: 'dict | None') -> 'str | None':
    if not isinstance(dsl, dict):
        return None
    names: list[str] = []
    fips: list[str] = []

    def _walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == 'term' and isinstance(v, dict):
                    cv = v.get('county_name') or v.get('county_name.keyword')
                    if isinstance(cv, str):
                        names.append(cv)
                    elif isinstance(cv, dict) and isinstance(cv.get('value'), str):
                        names.append(cv['value'])
                    fv = v.get('fips')
                    if isinstance(fv, (str, int)):
                        fips.append(str(fv))
                    elif isinstance(fv, dict) and isinstance(fv.get('value'), (str, int)):
                        fips.append(str(fv['value']))
                elif k == 'terms' and isinstance(v, dict):
                    cv = v.get('county_name.keyword') or v.get('county_name')
                    if isinstance(cv, list) and len(cv) == 1 and isinstance(cv[0], str):
                        names.append(cv[0])
                    fv = v.get('fips')
                    if isinstance(fv, list) and len(fv) == 1 and isinstance(fv[0], (str, int)):
                        fips.append(str(fv[0]))
                else:
                    _walk(v)
        elif isinstance(o, list):
            for it in o:
                _walk(it)
    _walk(dsl.get('query') or dsl)
    if len(set(names)) == 1 and names:
        return _suffix_county_state(names[0], _trend_state_from_dsl(dsl))
    if not names and len(set(fips)) == 1 and fips:
        try:
            from services.fips_lookup import fips_to_county_name
            resolved = fips_to_county_name(fips[0])
            if isinstance(resolved, str) and resolved.strip():
                return resolved.strip()
        except Exception:
            return None
    return None

def _trend_state_from_dsl(dsl: 'dict | None') -> 'str | None':
    if not isinstance(dsl, dict):
        return None
    states: list[str] = []
    fips_vals: list[str] = []

    def _collect_fips(v):
        if isinstance(v, (str, int)):
            fips_vals.append(str(v))
        elif isinstance(v, dict) and isinstance(v.get('value'), (str, int)):
            fips_vals.append(str(v['value']))
        elif isinstance(v, list):
            fips_vals.extend((str(x) for x in v if isinstance(x, (str, int))))

    def _walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == 'term' and isinstance(v, dict):
                    sv = v.get('state')
                    if isinstance(sv, str):
                        states.append(sv)
                    elif isinstance(sv, dict) and isinstance(sv.get('value'), str):
                        states.append(sv['value'])
                    if 'fips' in v:
                        _collect_fips(v['fips'])
                elif k == 'terms' and isinstance(v, dict):
                    sv = v.get('state')
                    if isinstance(sv, list) and len(sv) == 1 and isinstance(sv[0], str):
                        states.append(sv[0])
                    if 'fips' in v:
                        _collect_fips(v['fips'])
                else:
                    _walk(v)
        elif isinstance(o, list):
            for it in o:
                _walk(it)
    _walk(dsl.get('query') or dsl)
    try:
        from services.render_format import state_from_fips_key
        for f in fips_vals:
            st = state_from_fips_key(f)
            if st:
                states.append(st)
    except Exception:
        pass
    uniq = {s.strip().upper() for s in states if isinstance(s, str) and len(s.strip()) == 2}
    return next(iter(uniq)) if len(uniq) == 1 else None

def _suffix_county_state(name: str, state: 'str | None') -> str:
    if not isinstance(name, str) or not name.strip() or ',' in name:
        return name
    try:
        from services.fips_lookup import disambiguate_county_with_state
        return disambiguate_county_with_state(name, state_hint=state) or name
    except Exception:
        return name

def _trend_series_label(bucket: dict, state: 'str | None') -> str:
    return _suffix_county_state(_bucket_chart_label(bucket), state)

def _has_price_trend_aggs(aggs: dict) -> bool:
    if not isinstance(aggs, dict):
        return False
    if 'ppa_trend_ty' in aggs or 'ppa_trend_ly' in aggs:
        return True
    bc = aggs.get('ppa_trend_by_county')
    if isinstance(bc, dict):
        b0 = (bc.get('buckets') or [None])[0]
        if isinstance(b0, dict) and isinstance(b0.get('ppa_trend'), dict):
            return True
    return False

def _build_timeseries_line_chart(aggs: dict, dsl: 'dict | None'=None) -> 'ChartSpec | None':
    from services.render_context import ChartSpec
    ty_agg = aggs.get('ppa_trend_ty')
    county_agg = aggs.get('ppa_trend_by_county')
    if isinstance(ty_agg, dict):
        ty = _read_trend_month_buckets(ty_agg.get('by_month') or {})
        if sum((1 for t in ty if t[1] is not None)) < 2:
            return None
        labels = [t[0] for t in ty]
        this_vals: list = [t[1] for t in ty]
        series: list[dict] = [{'label': 'This year', 'values': this_vals, 'style': 'solid'}]
        ly_agg = aggs.get('ppa_trend_ly')
        if isinstance(ly_agg, dict):
            ly = _read_trend_month_buckets(ly_agg.get('by_month') or {})
            ly_by_month = {t[3]: t[1] for t in ly}
            last_vals = [ly_by_month.get(t[3]) for t in ty]
            if sum((1 for v in last_vals if v is not None)) >= 2:
                series.append({'label': 'Last year', 'values': last_vals, 'style': 'dashed-faint'})
        annotations: list[dict] = []
        nn = [v for v in this_vals if v is not None]
        if len(nn) >= _TREND_MIN_MONTHS_FOR_ANNOTATION and nn[0]:
            pct = (nn[-1] - nn[0]) / nn[0] * 100
            annotations.append({'text': f"{('+' if pct >= 0 else '')}{pct:.0f}% YTD", 'anchor': 'top-left'})
        county = _trend_county_from_dsl(dsl)
        title = f'Median $/acre — {county} · 12 mo' if county else 'Median $/acre · 12 mo'
        caption = f'Median $/acre of sold land, last 12 months vs the prior year (months with <{_TREND_MIN_MONTH_DOCS} sales omitted).'
        safe_vals = [float(v) if v is not None else 0.0 for v in this_vals]
        spec = ChartSpec.model_construct(chart_type='line', title=title, metric_label='Median PPA ($/ac)', metric_kind='currency', labels=labels, values=safe_vals, displayed_values=safe_vals, source_attributions=[], caption=caption, y_cap=None, subtitle='gold = this year · faint dashed = last year', series=series, annotations=annotations, legend=True)
        spec.__dict__['_outlier_idxs'] = []
        spec.__dict__['_outlier_note'] = None
        return spec
    if isinstance(county_agg, dict):
        cbuckets = (county_agg.get('buckets') or [])[:4]
        raw_by_county = [(cb, (cb.get('ppa_trend') or {}).get('by_month') or {}) for cb in cbuckets]
        dated: list[tuple[str, str, str]] = []
        for _cb, trend in raw_by_county:
            for b in trend.get('buckets') or []:
                ks = str(b.get('key_as_string') or '')
                mm = ks.split('-')[1] if '-' in ks else ks[:2]
                dated.append((ks, mm, _MONTH_ABBR.get(mm, ks[:3])))
        axis_mm: list[str] = []
        labels: list[str] = []
        _seen_mm: set[str] = set()
        for _ks, mm, label in sorted(dated, key=lambda x: x[0]):
            if mm not in _seen_mm:
                _seen_mm.add(mm)
                axis_mm.append(mm)
                labels.append(label)
        if not axis_mm:
            return None
        series = []
        _series_state = _trend_state_from_dsl(dsl)
        for cb, trend in raw_by_county:
            name = _trend_series_label(cb, _series_state)
            months = _read_trend_month_buckets(trend)
            if sum((1 for m in months if m[1] is not None)) < 2:
                continue
            by_mm = {m[3]: m[1] for m in months}
            aligned = [by_mm.get(mm) for mm in axis_mm]
            last_val = next((v for v in reversed(aligned) if v is not None), 0.0)
            series.append({'label': name, 'values': aligned, 'style': 'county', '_last': last_val or 0.0})
        if len(series) < 2:
            return None
        series.sort(key=lambda s: s.get('_last') or 0.0, reverse=True)
        for s in series:
            s.pop('_last', None)
        first_vals = [float(v) if v is not None else 0.0 for v in series[0]['values']]
        spec = ChartSpec.model_construct(chart_type='line', title=f'$/acre trend — {len(series)} counties · 12 mo', metric_label='Median PPA ($/ac)', metric_kind='currency', labels=labels, values=first_vals, displayed_values=first_vals, source_attributions=[], caption=f'Median $/acre of sold land by county, last 12 months (months with <{_TREND_MIN_MONTH_DOCS} sales omitted).', y_cap=None, subtitle='brighter = higher price · compare trends at a glance', series=series, annotations=[], legend=True)
        spec.__dict__['_outlier_idxs'] = []
        spec.__dict__['_outlier_note'] = None
        return spec
    return None
