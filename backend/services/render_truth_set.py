from __future__ import annotations
import json
import logging
from dataclasses import dataclass, field
from typing import Any
from services.precision_contract import round_metric
logger = logging.getLogger(__name__)
_METRIC_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {'population_density': ('y2024_val', 'sqmi_val'), 'density': ('y2024_val', 'sqmi_val'), 'population_growth': ('y2024_val', 'y2013_val'), 'growth': ('y2024_val', 'y2013_val'), 'population': ('y2024_val',), 'population_2024': ('y2024_val',), 'dom': ('dom_median',), 'ppa': ('ppa_median',), 'price': ('price_median',), 'str': (), 'str_pct': (), 'mos': (), 'ar': (), 'ar_pct': ()}

@dataclass
class CountyTruth:
    fips: str
    county_name: str
    metrics: dict[str, float | int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_render_dict(self) -> dict:
        out = {'fips': self.fips, 'county_name': self.county_name, **self.metrics}
        if self.notes:
            out['_notes'] = self.notes
        return out

@dataclass
class RenderTruthSet:
    counties: list[CountyTruth] = field(default_factory=list)
    metrics_in_scope: list[str] = field(default_factory=list)
    user_filters: dict[str, Any] = field(default_factory=dict)
    pipeline_notes: list[str] = field(default_factory=list)
    pre_filter_count: int = 0
    dead_end: Any = None

    def truncate_to_token_budget(self, budget_tokens: int) -> None:
        if not self.counties:
            return
        sample = json.dumps(self.counties[0].to_render_dict(), default=str)
        per_county_chars = len(sample) + 2
        total_chars = per_county_chars * len(self.counties)
        budget_chars = budget_tokens * 4
        if total_chars <= budget_chars:
            return
        keep = max(1, budget_chars // per_county_chars)
        if keep >= len(self.counties):
            return
        original = len(self.counties)
        self.counties = self.counties[:keep]
        self.pipeline_notes.append(f'Showing top {keep} of {original} counties. Narrow your search for full coverage.')
        logger.info('Truth set truncated: %d → %d counties (budget %d tokens)', original, keep, budget_tokens)

    def to_prompt_block(self) -> str:
        payload = {'counties': [c.to_render_dict() for c in self.counties], 'metrics_in_scope': list(self.metrics_in_scope), 'user_filters': self.user_filters, 'n_counties_in_set': len(self.counties), 'pipeline_notes': self.pipeline_notes}
        return json.dumps(payload, default=str)

    def is_empty(self) -> bool:
        return len(self.counties) == 0

    def fips_set(self) -> set[str]:
        return {c.fips for c in self.counties}

    def county_name_set(self) -> set[str]:
        return {c.county_name for c in self.counties}

    def get_county_truth(self, fips_or_name: str) -> CountyTruth | None:
        normalized = str(fips_or_name).strip()
        for c in self.counties:
            if c.fips == normalized or c.county_name == normalized:
                return c
        for c in self.counties:
            if c.county_name.lower().startswith(normalized.lower()):
                return c
        return None

def _safe_get_value(bucket: dict, sub_agg_name: str) -> float | None:
    sub = bucket.get(sub_agg_name)
    if not isinstance(sub, dict):
        return None
    val = sub.get('value')
    if isinstance(val, (int, float)):
        return float(val)
    values = sub.get('values')
    if isinstance(values, dict):
        for key in ('50.0', '50'):
            v = values.get(key)
            if isinstance(v, (int, float)):
                return float(v)
    return None

def _safe_get_filter_percentile(bucket: dict, filter_name: str, inner_name: str='value') -> float | None:
    sub = bucket.get(filter_name)
    if not isinstance(sub, dict):
        return None
    inner = sub.get(inner_name)
    if not isinstance(inner, dict):
        return None
    values = inner.get('values')
    if isinstance(values, dict):
        for key in ('50.0', '50'):
            v = values.get(key)
            if isinstance(v, (int, float)):
                return float(v)
    return None

def _extract_census_metrics(bucket: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    y2024 = _safe_get_value(bucket, 'y2024_val')
    sqmi = _safe_get_value(bucket, 'sqmi_val')
    y2014 = _safe_get_value(bucket, 'y2014_val')
    y2013 = _safe_get_value(bucket, 'y2013_val')
    y2023 = _safe_get_value(bucket, 'y2023_val')
    if y2024 is not None:
        out['population_2024'] = round_metric('population', y2024)
    if y2024 is not None and sqmi is not None and (sqmi > 0):
        out['density'] = round_metric('density', y2024 / sqmi)
    if y2024 is not None and y2014 is not None and (y2014 > 0):
        out['growth_10yr'] = round_metric('growth_10yr', (y2024 - y2014) / y2014 * 100.0)
    elif y2024 is not None and y2013 is not None and (y2013 > 0):
        out['growth_10yr'] = round_metric('growth_10yr', (y2024 - y2013) / y2013 * 100.0)
    if y2024 is not None and y2023 is not None and (y2023 > 0):
        out['growth_1yr'] = round_metric('growth_1yr', (y2024 - y2023) / y2023 * 100.0)
    computed = bucket.get('_computed')
    if isinstance(computed, dict):
        for src_key, dst_key in (('density_2024', 'density'), ('growth_pct_10yr', 'growth_10yr'), ('growth_pct_1yr', 'growth_1yr'), ('population_2024', 'population_2024')):
            v = computed.get(src_key)
            if isinstance(v, (int, float)):
                out[dst_key] = float(v)
    return out

def _thin_sold_wrapper_rts(bucket: dict, filter_name: str) -> bool:
    sub = bucket.get(filter_name)
    if not isinstance(sub, dict):
        return False
    n = sub.get('doc_count')
    return isinstance(n, int) and n < _PPA_MIN_SOLD

def _extract_market_metrics(bucket: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    _sold_block_for_dom = bucket.get('sold_count')
    _sold_n_for_dom = _sold_block_for_dom.get('doc_count') if isinstance(_sold_block_for_dom, dict) else None
    _zero_sold = isinstance(_sold_n_for_dom, (int, float)) and _sold_n_for_dom == 0
    sold_dom_canonical = _safe_get_filter_percentile(bucket, 'sold_dom_median')
    if sold_dom_canonical is not None:
        out['dom'] = sold_dom_canonical
    elif not _zero_sold:
        for alias in ('dom_median', 'median_dom', 'avg_dom', 'dom_avg'):
            v = _safe_get_value(bucket, alias)
            if v is not None:
                out['dom'] = v
                break
    sold_dom = _safe_get_filter_percentile(bucket, 'sold_dom_median')
    if sold_dom is not None:
        out['sold_dom'] = sold_dom
    active_dom = _safe_get_filter_percentile(bucket, 'active_dom_median')
    if active_dom is not None:
        out['active_dom'] = active_dom
    sold_ppa = _safe_get_filter_percentile(bucket, 'sold_ppa_median')
    if sold_ppa is not None:
        out['ppa'] = sold_ppa
    else:
        for alias in ('ppa_median', 'median_ppa', 'avg_ppa', 'ppa_avg'):
            v = _safe_get_value(bucket, alias)
            if v is not None:
                out['ppa'] = v
                break
    sold_price = _safe_get_filter_percentile(bucket, 'sold_price_median')
    if sold_price is not None:
        out['price'] = sold_price
    else:
        for alias in ('price_median', 'median_price', 'avg_price', 'price_avg'):
            v = _safe_get_value(bucket, alias)
            if v is not None:
                out['price'] = v
                break
    sold = bucket.get('sold_count')
    active = bucket.get('active_count')
    if isinstance(sold, dict):
        sold_count = sold.get('doc_count')
        if isinstance(sold_count, (int, float)):
            out['sold_count'] = int(sold_count)
    if isinstance(active, dict):
        active_count = active.get('doc_count')
        if isinstance(active_count, (int, float)):
            out['active_count'] = int(active_count)
    return out

def _required_fields_for_metrics(metrics: list[str]) -> set[str]:
    required: set[str] = set()
    for m in metrics:
        if not isinstance(m, str):
            continue
        fields = _METRIC_REQUIRED_FIELDS.get(m.lower(), ())
        for f in fields:
            required.add(f)
    return required
_MARKET_FIELD_ALIASES: dict[str, tuple[str, ...]] = {'dom_median': ('dom_median', 'median_dom', 'avg_dom', 'dom_avg'), 'ppa_median': ('ppa_median', 'median_ppa', 'avg_ppa', 'ppa_avg'), 'price_median': ('price_median', 'median_price', 'avg_price', 'price_avg'), 'y2013_val': ('y2014_val', 'y2013_val')}

def _bucket_satisfies_requirements(bucket: dict, required_fields: set[str]) -> bool:
    if not required_fields:
        return True
    computed = bucket.get('_computed') if isinstance(bucket, dict) else None
    computed_satisfies: dict[str, bool] = {}
    if isinstance(computed, dict):
        if isinstance(computed.get('density_2024'), (int, float)):
            computed_satisfies['y2024_val'] = True
            computed_satisfies['sqmi_val'] = True
        if isinstance(computed.get('growth_pct_10yr'), (int, float)):
            computed_satisfies['y2024_val'] = True
            computed_satisfies['y2013_val'] = True
            computed_satisfies['y2014_val'] = True
        if isinstance(computed.get('growth_pct_1yr'), (int, float)):
            computed_satisfies['y2024_val'] = True
            computed_satisfies['y2023_val'] = True
        if isinstance(computed.get('population_2024'), (int, float)):
            computed_satisfies['y2024_val'] = True
    for field_name in required_fields:
        if computed_satisfies.get(field_name):
            continue
        aliases = _MARKET_FIELD_ALIASES.get(field_name, (field_name,))
        satisfied = False
        for alias in aliases:
            sub = bucket.get(alias)
            if not isinstance(sub, dict):
                continue
            val = sub.get('value')
            values = sub.get('values')
            has_value = isinstance(val, (int, float))
            has_pct = isinstance(values, dict) and any((isinstance(values.get(k), (int, float)) for k in ('50.0', '50')))
            if has_value or has_pct:
                satisfied = True
                break
        if not satisfied:
            return False
    return True

def _synthesize_census_buckets_from_hits(census_results: dict) -> list[dict]:
    out: list[dict] = []
    try:
        hits_obj = census_results.get('hits') or {}
        hits = hits_obj.get('hits') if isinstance(hits_obj, dict) else None
        if not isinstance(hits, list):
            return out
        for h in hits:
            if not isinstance(h, dict):
                continue
            src = h.get('_source') or {}
            if not isinstance(src, dict):
                continue
            fips_raw = src.get('fips')
            if fips_raw is None:
                continue
            try:
                fips_int = int(fips_raw)
            except (TypeError, ValueError):
                continue
            if fips_int % 1000 == 0:
                continue
            bucket: dict = {'key': fips_int, 'doc_count': 1}
            for src_field, agg_name in (('y2024', 'y2024_val'), ('y2014', 'y2014_val'), ('y2013', 'y2013_val'), ('y2023', 'y2023_val'), ('sqmi', 'sqmi_val')):
                val = src.get(src_field)
                if isinstance(val, (int, float)):
                    bucket[agg_name] = {'value': float(val)}
            if 'y2024_val' in bucket:
                out.append(bucket)
    except Exception as e:
        logger.warning('Synthesizing census buckets from hits failed: %s', e)
    return out

def _walk_buckets(node: Any, out: list[dict]) -> None:
    if isinstance(node, dict):
        if 'buckets' in node and isinstance(node['buckets'], list):
            for b in node['buckets']:
                if isinstance(b, dict):
                    out.append(b)
                    _walk_buckets(b, out)
        for k, v in node.items():
            if isinstance(k, str) and k.startswith('_'):
                continue
            if isinstance(v, (dict, list)):
                _walk_buckets(v, out)
    elif isinstance(node, list):
        for item in node:
            _walk_buckets(item, out)
_FILTER_KEY_TO_METRIC_KEY: dict[str, str] = {'ppa': 'ppa', 'dom': 'dom', 'mos': 'mos', 'str_pct': 'str', 'ar_pct': 'ar', 'price': 'price', 'density': 'density', 'growth': 'growth_10yr', 'population': 'population_2024'}

def _violates(value: float, op: str, threshold: float) -> bool:
    if value is None or threshold is None:
        return False
    try:
        v = float(value)
        t = float(threshold)
    except (TypeError, ValueError):
        return False
    op = (op or '').strip()
    if op in ('<', 'max'):
        return v > t
    if op == '<=':
        return v > t
    if op in ('>', 'min'):
        return v < t
    if op == '>=':
        return v < t
    return False

def _county_violates_user_filters(ct: 'CountyTruth', user_filters: dict) -> bool:
    if not isinstance(user_filters, dict) or not user_filters:
        return False
    mf = user_filters.get('market_filters') or {}
    if isinstance(mf, dict):
        for filter_key, mf_block in mf.items():
            if not isinstance(mf_block, dict):
                continue
            metric_key = _FILTER_KEY_TO_METRIC_KEY.get(filter_key)
            if not metric_key:
                continue
            value = ct.metrics.get(metric_key)
            if value is None:
                continue
            mx = mf_block.get('max')
            mn = mf_block.get('min')
            if mx is not None and _violates(value, 'max', mx):
                return True
            if mn is not None and _violates(value, 'min', mn):
                return True
            op = mf_block.get('operator')
            v = mf_block.get('value')
            if op and v is not None and _violates(value, op, v):
                return True
    pf = user_filters.get('population_filter') or {}
    if isinstance(pf, dict):
        field_name = pf.get('field')
        op = pf.get('operator')
        threshold = pf.get('value')
        if field_name and op and (threshold is not None):
            metric_key = _FILTER_KEY_TO_METRIC_KEY.get(field_name)
            if metric_key:
                value = ct.metrics.get(metric_key)
                if value is not None and _violates(value, op, threshold):
                    return True
    return False
_PPA_MIN_SOLD = 3

def _apply_ppa_sold_sample_floor(counties, market_by_fips, min_sold: int=_PPA_MIN_SOLD):

    def _sold_sample(ct) -> int:
        mb = market_by_fips.get(getattr(ct, 'fips', None))
        spm = mb.get('sold_ppa_median') if isinstance(mb, dict) else None
        dc = spm.get('doc_count') if isinstance(spm, dict) else None
        return dc if isinstance(dc, int) else 0
    robust = [ct for ct in counties if _sold_sample(ct) >= min_sold]
    n_thin = len(counties) - len(robust)
    if robust and n_thin > 0:
        return (robust, f'{n_thin} counties dropped from this price ranking — fewer than {min_sold} sold land sales, too thin for a reliable median.')
    if n_thin > 0:
        return (counties, f'All {len(counties)} matching counties have < {min_sold} sold sales; kept anyway (thin sample shown via the Sold column).')
    return (counties, None)
_SOLD_SAMPLE_FLOOR_METRICS = ('dom', 'str', 'str_pct', 'ar', 'ar_pct')

def _apply_market_sold_sample_floor(counties, market_by_fips, min_sold: int=_PPA_MIN_SOLD):

    def _sold_sample(ct) -> int:
        mb = market_by_fips.get(getattr(ct, 'fips', None))
        sc = mb.get('sold_count') if isinstance(mb, dict) else None
        dc = sc.get('doc_count') if isinstance(sc, dict) else None
        return dc if isinstance(dc, int) else 0
    robust = [ct for ct in counties if _sold_sample(ct) >= min_sold]
    n_thin = len(counties) - len(robust)
    if robust and n_thin > 0:
        return (robust, f'{n_thin} counties dropped from this ranking — fewer than {min_sold} sold land sales, too thin for a reliable days-on-market/turnover figure.')
    if n_thin > 0:
        return (counties, f'All {len(counties)} matching counties have < {min_sold} sold sales; kept anyway (thin sample shown via the Sold column).')
    return (counties, None)
_PPA_MIDBAND_FLOOR_USD = 1000000
_PPA_MIDBAND_CEIL_USD = 5000000

def _ppa_midband_note(counties) -> str | None:
    hits = [ct.county_name for ct in counties if isinstance(ct.metrics.get('ppa'), (int, float)) and _PPA_MIDBAND_FLOOR_USD < ct.metrics['ppa'] <= _PPA_MIDBAND_CEIL_USD]
    if not hits:
        return None
    if len(hits) == 1:
        who, verb = (hits[0], 'shows')
    elif len(hits) == 2:
        who, verb = (f'{hits[0]} and {hits[1]}', 'show')
    else:
        who, verb = (f"{', '.join(hits[:-1])}, and {hits[-1]}", 'show')
    return f'{who} {verb} a price-per-acre above $1M — a real figure, likely driven by small or high-value parcels rather than typical land pricing in that county.'

def build_truth_set(es_results: dict | object, classification: dict, derived_metrics: dict | None=None, is_zip_level: bool=False) -> RenderTruthSet:
    truth = RenderTruthSet()
    metrics_mentioned = classification.get('metrics_mentioned') or []
    if isinstance(metrics_mentioned, list):
        truth.metrics_in_scope = [m for m in metrics_mentioned if isinstance(m, str)]
    pop_filter = classification.get('population_filter')
    market_filters = classification.get('market_filters') or {}
    state = classification.get('state')
    if pop_filter:
        truth.user_filters['population_filter'] = pop_filter
    if isinstance(market_filters, dict):
        non_null_market = {k: v for k, v in market_filters.items() if v is not None}
        if non_null_market:
            truth.user_filters['market_filters'] = non_null_market
    if state:
        truth.user_filters['state'] = state
    required_fields = _required_fields_for_metrics(truth.metrics_in_scope)
    es_dict = es_results if isinstance(es_results, dict) else {}
    is_cross_index = bool(es_dict.get('_cross_index'))
    census_buckets: list[dict] = []
    market_buckets: list[dict] = []
    if is_cross_index:
        census_results = es_dict.get('census_results')
        market_results = es_dict.get('market_results')
        if census_results is not None:
            _walk_buckets(census_results, census_buckets)
            if not census_buckets:
                if isinstance(census_results, dict):
                    census_buckets.extend(_synthesize_census_buckets_from_hits(census_results))
        if market_results is not None:
            _walk_buckets(market_results, market_buckets)
    else:
        _walk_buckets(es_dict, census_buckets)
        if census_buckets and (not any(('y2024_val' in b for b in census_buckets[:5]))):
            market_buckets = census_buckets
            census_buckets = []
    truth.pre_filter_count = max(len(census_buckets), len(market_buckets))

    def _index_by_fips(buckets: list[dict]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for b in buckets:
            key = b.get('key')
            if key is None:
                continue
            if isinstance(key, (int, float)):
                fips = str(int(key)).zfill(5)
                if fips.endswith('000'):
                    continue
            else:
                fips = str(key).strip()
                if not fips or fips.lower() in ('total', 'all'):
                    continue
            if b.get('state_rollup'):
                continue
            out[fips] = b
        return out
    census_by_fips = _index_by_fips(census_buckets)
    market_by_fips = _index_by_fips(market_buckets)
    all_fips = set(census_by_fips.keys()) | set(market_by_fips.keys())
    n_dropped_missing_fields = 0
    n_dropped_unresolved = 0
    n_dropped_threshold = 0
    _census_incomplete: list = []

    def _build_county(fips):
        census_b = census_by_fips.get(fips)
        market_b = market_by_fips.get(fips)
        county_name = ''
        if is_zip_level:
            from services.render_format import zip_label
            county_name = zip_label(fips)
        else:
            from services.render_format import cell_entity_label
            _truth_state_hint = truth.user_filters.get('state')
            if not isinstance(_truth_state_hint, str):
                _truth_state_hint = None
            for src in (census_b, market_b):
                if isinstance(src, dict):
                    name = src.get('county_name')
                    has_candidate = isinstance(name, str) and name and (not name.startswith('FIPS '))
                    key = src.get('key')
                    if has_candidate:
                        label = cell_entity_label(name, key, state_hint=_truth_state_hint, bucket=src)
                    else:
                        key_for_label = key if isinstance(key, str) and key and (not key.isdigit()) else None
                        label = cell_entity_label(None, key_for_label, state_hint=_truth_state_hint, bucket=src)
                    if label:
                        county_name = label
                        break
        if not county_name:
            return (None, 'unresolved')
        ct = CountyTruth(fips=fips, county_name=county_name)
        if census_b:
            ct.metrics.update(_extract_census_metrics(census_b))
        if market_b:
            ct.metrics.update(_extract_market_metrics(market_b))
        _market_sold_block = market_b.get('sold_count') if isinstance(market_b, dict) else None
        _market_sold_n = _market_sold_block.get('doc_count') if isinstance(_market_sold_block, dict) else None
        _market_zero_sold = isinstance(_market_sold_n, (int, float)) and _market_sold_n == 0
        if isinstance(derived_metrics, dict):
            by_county = derived_metrics.get('by_county')
            if isinstance(by_county, dict):
                vals = by_county.get(fips)
                if not vals and str(fips).isdigit():
                    vals = by_county.get(str(int(fips)))
                if isinstance(vals, dict):
                    for metric_key in ('mos', 'str', 'ar', 'dom', 'ppa', 'price'):
                        if metric_key == 'dom' and _market_zero_sold:
                            continue
                        v = vals.get(metric_key)
                        if isinstance(v, (int, float)):
                            ct.metrics[metric_key] = float(v)
        if _county_violates_user_filters(ct, truth.user_filters):
            return (None, 'threshold')
        return (ct, '')
    for fips in sorted(all_fips):
        census_b = census_by_fips.get(fips)
        market_b = market_by_fips.get(fips)
        census_required: set[str] = set()
        if not es_dict.get('_reverse_cross_index_filtered'):
            census_required = {f for f in required_fields if f in ('y2024_val', 'y2013_val', 'sqmi_val', 'y2023_val')}
        market_required: set[str] = set()
        if census_required and (census_b is None or not _bucket_satisfies_requirements(census_b, census_required)):
            n_dropped_missing_fields += 1
            _census_incomplete.append(fips)
            continue
        if market_required and (market_b is None or not _bucket_satisfies_requirements(market_b, market_required)):
            n_dropped_missing_fields += 1
            continue
        ct, _reason = _build_county(fips)
        if ct is None:
            if _reason == 'unresolved':
                n_dropped_unresolved += 1
            elif _reason == 'threshold':
                n_dropped_threshold += 1
            continue
        truth.counties.append(ct)
    _relaxed = False
    if not truth.counties and _census_incomplete:
        for fips in _census_incomplete:
            ct, _reason = _build_county(fips)
            if ct is not None:
                truth.counties.append(ct)
        if truth.counties:
            _relaxed = True
            truth.pipeline_notes.append('RELAXED: no county had complete data on every requested metric, so counties with PARTIAL data are shown — blank cells are metrics we do not have for that county (do NOT describe or infer them).')
    if not _relaxed:
        from services.dead_end_explainer import analyze_dead_end
        _dead_end = analyze_dead_end(pre_filter_count=truth.pre_filter_count, survived_count=len(truth.counties), n_dropped_missing_fields=n_dropped_missing_fields, n_dropped_unresolved=n_dropped_unresolved, n_dropped_threshold=n_dropped_threshold, metrics_in_scope=truth.metrics_in_scope, user_filters=truth.user_filters)
        if _dead_end is not None:
            truth.pipeline_notes.append(_dead_end.note)
            truth.dead_end = _dead_end
    _mf = truth.user_filters.get('market_filters')
    _ppa_filter = _mf.get('ppa') if isinstance(_mf, dict) else None
    if _ppa_filter and truth.counties:
        truth.counties, _sold_note = _apply_ppa_sold_sample_floor(truth.counties, market_by_fips)
        if _sold_note:
            truth.pipeline_notes.append(_sold_note)
    if truth.counties and any((isinstance(m, str) and m.lower() in _SOLD_SAMPLE_FLOOR_METRICS for m in truth.metrics_in_scope)):
        truth.counties, _thin_note = _apply_market_sold_sample_floor(truth.counties, market_by_fips)
        if _thin_note:
            truth.pipeline_notes.append(_thin_note)
    _ppa_note = _ppa_midband_note(truth.counties)
    if _ppa_note:
        truth.pipeline_notes.append(_ppa_note)
    logger.info('Phase 10.2/10.3/10.4 truth set built: %d counties (pre-filter %d, dropped %d missing-fields, %d unresolved-name, %d threshold-violation)%s, metrics=%s', len(truth.counties), truth.pre_filter_count, n_dropped_missing_fields, n_dropped_unresolved, n_dropped_threshold, ' [Item-3 RELAXED: the missing-fields counts are now shown with partial data, not dropped]' if _relaxed else '', truth.metrics_in_scope)
    return truth
import re
_COUNTY_NAME_RE = re.compile('\\b([A-Z][a-z]+(?:\\s+[A-Z][a-z]+)?)\\s+County(?:,?\\s*(?:GA|TX|CA|FL|TN|AL|AR|AZ|CO|CT|DE|IA|ID|IL|IN|KS|KY|LA|MA|MD|ME|MI|MN|MO|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|RI|SC|SD|UT|VA|VT|WA|WI|WV|WY|AK|HI))?\\b|\\b([A-Z][a-z]+(?:\\s+[A-Z][a-z]+)*),\\s*(GA|TX|CA|FL|TN|AL|AR|AZ|CO|CT|DE|IA|ID|IL|IN|KS|KY|LA|MA|MD|ME|MI|MN|MO|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|RI|SC|SD|UT|VA|VT|WA|WI|WV|WY|AK|HI)\\b')
_SAINT_PREFIX_RE = re.compile('^(?:st\\.?|ste\\.?|saint)\\s+', re.IGNORECASE)

def _county_match_variants(name: str) -> set[str]:
    n = ' '.join(name.strip().lower().split())
    out = {n}
    stripped = _SAINT_PREFIX_RE.sub('', n).strip()
    if stripped and stripped != n:
        out.update({stripped, f'st {stripped}', f'st. {stripped}', f'saint {stripped}'})
    if '-' in n:
        out.add(n.replace('-', ' '))
        out.update((p.strip() for p in n.split('-') if p.strip()))
    return out

@dataclass
class TruthViolation:
    kind: str
    claim: str
    expected: str = ''
    severity: str = 'warning'

def verify_response_against_truth_set(response: str, truth: RenderTruthSet) -> list[TruthViolation]:
    violations: list[TruthViolation] = []
    if truth.is_empty() or not response:
        return violations
    truth_names_lower = {c.county_name.lower() for c in truth.counties}
    truth_variants: set[str] = set()
    for c in truth.counties:
        bare = c.county_name.split(',')[0].strip()
        truth_variants |= _county_match_variants(bare)
    seen_claims: set[str] = set()
    for match in _COUNTY_NAME_RE.finditer(response):
        full_match = match.group(0).strip()
        county_part_raw = match.group(1) or match.group(2) or ''
        county_part = county_part_raw.strip().lower()
        if not county_part:
            continue
        if full_match.lower() in truth_names_lower:
            continue
        if _county_match_variants(county_part) & truth_variants:
            continue
        canon = ' '.join(county_part.split())
        if canon in seen_claims:
            continue
        seen_claims.add(canon)
        violations.append(TruthViolation(kind='unknown_county', claim=full_match, expected=f'truth set has {len(truth.counties)} counties: ' + ', '.join(sorted(truth_names_lower))[:200], severity='warning'))
    return violations
