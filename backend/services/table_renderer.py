from __future__ import annotations
import logging
from datetime import datetime, timezone
from typing import Any, Optional
from services.precision_contract import precision_for, smart_acres_decimals
from services.aggregate_extract import detect_band_groups_in_buckets, extract_band_value, metric_label_from_band_keys
from services.metrics import derive_market_ratios
from services.narrow_table_header import extract_metric_value as _narrow_extract_metric_value, injectable_metrics as _injectable_metrics, injected_metric_for as _narrow_injected_metric_for, narrow_cell_for_metric as _narrow_cell_for_metric, narrow_header_for_metric as _narrow_header_for_metric, narrow_header_for_metrics as _narrow_header_for_metrics, LISTINGS_COLUMN_LABEL as _LISTINGS_COLUMN_LABEL
from services.ppa_validator import PPA_AGGREGATE_CELL_CAP_USD as _PPA_AGGREGATE_CELL_CAP_USD
from services.dimension_label import dimension_header_label, humanize_range_bucket, range_agg_field
from services.render_context import SortInstruction, TableSpec
logger = logging.getLogger(__name__)
_CATEGORICAL_TERMS_FIELD_BASES: frozenset[str] = frozenset({'mls_hometype', 'mls_propertytype', 'mls_propertysubtype', 'mls_status', 'mls_landuse', 'mls_land_use', 'land_use'})
_NONGEO_LABEL_MARK = '_nongeo_label'

def _terms_agg_field_bases(dsl: Optional[dict]) -> list[str]:
    out: list[str] = []
    if not isinstance(dsl, dict):
        return out
    aggs = dsl.get('aggs') or dsl.get('aggregations')
    if isinstance(aggs, dict):
        for body in aggs.values():
            if isinstance(body, dict) and isinstance(body.get('terms'), dict):
                field = body['terms'].get('field')
                if isinstance(field, str) and field.strip():
                    out.append(field.split('.')[0].strip().lower())
    return out

def _agg_is_non_county(dsl: Optional[dict]) -> bool:
    return any((b in _CATEGORICAL_TERMS_FIELD_BASES for b in _terms_agg_field_bases(dsl)))

def stamp_nongeo_labels(buckets: list) -> list:
    out: list = []
    for b in buckets:
        if isinstance(b, dict):
            stamped = dict(b)
            stamped[_NONGEO_LABEL_MARK] = True
            out.append(stamped)
        else:
            out.append(b)
    return out

def stamp_range_labels(buckets: list, dsl: Optional[dict]) -> list:
    field = range_agg_field(dsl)
    if not field:
        return buckets
    out: list = []
    for b in buckets:
        if isinstance(b, dict):
            stamped = dict(b)
            stamped['county_name'] = humanize_range_bucket(str(b.get('key', '')), field)
            stamped[_NONGEO_LABEL_MARK] = True
            out.append(stamped)
        else:
            out.append(b)
    return out

def _bucket_is_county_agg(bucket: dict) -> bool:
    return not (isinstance(bucket, dict) and bucket.get(_NONGEO_LABEL_MARK))
_PROPERTY_HEADERS = ['Address', 'County', 'Acres', 'Price', 'PPA', 'DOM', 'Link']
_SOLD_STATUSES = ('sold', 'Sold', 'Closed')
_MISSING = '—'
_PINNED_PROPERTY_COLUMNS = ('Address', 'County', 'Link')
_PINNED_AGGREGATE_COLUMNS = ('County',)
_PINNED_COMP_COLUMNS = ('Address', 'County', 'Distance', 'Match', 'Link')

def _hide_universally_null_columns(headers: list[str], rows: list[list[str]], *, pinned: tuple[str, ...]=()) -> tuple[list[str], list[list[str]]]:
    if not rows:
        return (headers, rows)
    pinned_set = set(pinned)
    visible_idxs: list[int] = []
    for i, header in enumerate(headers):
        if header in pinned_set:
            visible_idxs.append(i)
            continue
        all_null = all(((row[i] if i < len(row) else _MISSING) == _MISSING for row in rows))
        if not all_null:
            visible_idxs.append(i)
    new_headers = [headers[i] for i in visible_idxs]
    new_rows = [[row[i] for i in visible_idxs if i < len(row)] for row in rows]
    return (new_headers, new_rows)

def _uniform_acres_decimals(raw_rows: list[dict]) -> int:
    needed = [smart_acres_decimals(r.get('acres'), r.get('price'), r.get('ppa')) for r in raw_rows if isinstance(r, dict) and r.get('acres') is not None]
    return max(needed) if needed else precision_for('acres')

def _apply_column_acres_decimals(rows: list[list[str]], raw_rows: list[dict], *, col_index: int) -> None:
    if not rows or not raw_rows:
        return
    try:
        decimals = _uniform_acres_decimals(raw_rows)
        for row, raw in zip(rows, raw_rows):
            if not isinstance(raw, dict) or not isinstance(row, list):
                continue
            acres = raw.get('acres')
            if acres is None:
                continue
            if 0 <= col_index < len(row):
                row[col_index] = _cell_number(acres, decimals=decimals)
    except Exception as e:
        logger.warning('_apply_column_acres_decimals failed (non-fatal): %s', e)
_AGGREGATE_HEADERS = ['County', 'Density', '10yr Growth', 'DOM', 'Median PPA', 'Median Price', 'Listings']
_AGGREGATE_HEADERS_WIDE = ['County', _LISTINGS_COLUMN_LABEL, 'DOM (days)', 'MoS (months)', 'STR (%)', 'AR (%)', 'PPA ($/ac)', 'Price ($)', 'Sold (n)', 'Active (n)']
_PINNED_AGGREGATE_WIDE_COLUMNS = ('County', _LISTINGS_COLUMN_LABEL)
_WIDE_PERIOD_DAYS = 365

def _period_days_for(dsl: Optional[dict]) -> int:
    from services.derived_metrics import resolve_mos_window
    return resolve_mos_window(dsl)
_COMP_HEADERS = ['Address', 'County', 'Distance', 'Sale Date', 'Acres', 'Price', '$/Acre', 'Match', 'Link']

def render_property_rows(hits: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None) -> TableSpec:
    if not hits:
        return _empty_property_spec()
    sliced = hits[start_index:end_index]
    if not sliced:
        return _empty_property_spec()
    all_rows: list[list[str]] = []
    all_raw_rows: list[dict] = []
    for hit in hits:
        source = hit.get('_source', {}) if isinstance(hit, dict) else {}
        all_rows.append(_format_property_row(source, state_hint=state_hint))
        all_raw_rows.append(_build_property_raw_row(source, state_hint=state_hint))
    _, all_rows, all_raw_rows, _n_collapsed = _dedupe_property_hits(hits, all_rows, all_raw_rows)
    _stamp_dedup_footnote_total(all_raw_rows, _n_collapsed)
    _apply_column_acres_decimals(all_rows, all_raw_rows, col_index=_PROPERTY_HEADERS.index('Acres'))
    sliced_rows = all_rows[start_index:end_index]
    sliced_raw = all_raw_rows[start_index:end_index]
    return TableSpec.model_construct(headers=list(_PROPERTY_HEADERS), rows=sliced_rows, raw_rows=sliced_raw, format='property')

def _empty_property_spec() -> TableSpec:
    return TableSpec.model_construct(headers=list(_PROPERTY_HEADERS), rows=[], raw_rows=[], format='property')

def _resolve_listing_acres(source: dict) -> Optional[float]:
    if not isinstance(source, dict):
        return None
    for key in ('lotsizeacres', 'calc_acres', 'mls_lotsizeacres'):
        v = source.get(key)
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if f > 0:
            return f
    return None

def _property_dedup_key(raw_row: dict) -> Optional[tuple]:
    if not isinstance(raw_row, dict):
        return None
    address = raw_row.get('address')
    price = raw_row.get('price')
    acres = raw_row.get('acres')
    if not address or price is None or acres is None:
        return None
    try:
        price_key = round(float(price), 2)
        acres_key = round(float(acres), 4)
    except (TypeError, ValueError):
        return None
    norm_addr = ' '.join(str(address).strip().lower().split())
    if not norm_addr:
        return None
    return (norm_addr, price_key, acres_key)

def _dedupe_property_hits(hits: list[dict], all_rows: list[list[str]], all_raw_rows: list[dict]) -> 'tuple[list[dict], list[list[str]], list[dict], int]':
    seen: set = set()
    kept_hits: list[dict] = []
    kept_rows: list[list[str]] = []
    kept_raw: list[dict] = []
    n_collapsed = 0
    for hit, row, raw in zip(hits, all_rows, all_raw_rows):
        key = _property_dedup_key(raw)
        if key is not None:
            if key in seen:
                n_collapsed += 1
                continue
            seen.add(key)
        kept_hits.append(hit)
        kept_rows.append(row)
        kept_raw.append(raw)
    return (kept_hits, kept_rows, kept_raw, n_collapsed)

def _stamp_dedup_footnote_total(raw_rows: list[dict], n_collapsed: int) -> None:
    if not n_collapsed:
        return
    for row in raw_rows:
        if isinstance(row, dict):
            row['_dedup_collapsed_total'] = n_collapsed

def _build_property_raw_row(source: dict, *, state_hint: Optional[str]=None) -> dict:
    from services.render_format import listing_ppa, street_address_label
    address = street_address_label(source.get('address'))
    county_name = _resolve_county_name(source.get('county_name'), source.get('fips'), state_hint=state_hint)
    acres = _resolve_listing_acres(source)
    price = source.get('mls_price')
    ppa = listing_ppa(price, acres, source.get('mls_priceperacre'))
    dom = source.get('mls_dom')
    if source.get('mls_status') not in _SOLD_STATUSES:
        dom = None
    from services.claude import ClaudeService
    mc_url: Optional[str] = ClaudeService._build_mc_url(source) or None
    return {'address': address, 'county_name': county_name, 'acres': acres, 'price': price, 'ppa': ppa, 'dom': dom, 'mc_url': mc_url}

def render_property_rows_only(hits: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None) -> TableSpec:
    if not hits:
        return _empty_property_spec()
    sliced = hits[start_index:end_index]
    if not sliced:
        return _empty_property_spec()
    all_rows: list[list[str]] = []
    all_raw_rows: list[dict] = []
    for hit in hits:
        source = hit.get('_source', {}) if isinstance(hit, dict) else {}
        all_rows.append(_format_property_row(source, state_hint=state_hint))
        all_raw_rows.append(_build_property_raw_row(source, state_hint=state_hint))
    _, all_rows, all_raw_rows, _n_collapsed = _dedupe_property_hits(hits, all_rows, all_raw_rows)
    _stamp_dedup_footnote_total(all_raw_rows, _n_collapsed)
    _apply_column_acres_decimals(all_rows, all_raw_rows, col_index=_PROPERTY_HEADERS.index('Acres'))
    sliced_rows = all_rows[start_index:end_index]
    sliced_raw = all_raw_rows[start_index:end_index]
    return TableSpec.model_construct(headers=list(_PROPERTY_HEADERS), rows=sliced_rows, raw_rows=sliced_raw, format='property')

def _format_property_row(source: dict, *, state_hint: Optional[str]=None) -> list[str]:
    from services.render_format import dom_or_none, listing_ppa, street_address_label
    address = street_address_label(source.get('address'))
    county_name = _resolve_county_name(source.get('county_name'), source.get('fips'), state_hint=state_hint)
    acres = _resolve_listing_acres(source)
    price = source.get('mls_price')
    ppa = listing_ppa(price, acres, source.get('mls_priceperacre'))
    dom = dom_or_none(source, _SOLD_STATUSES)
    link = _build_link_cell(source)
    acres_decimals = smart_acres_decimals(acres, price, ppa)
    return [_cell(address), _cell(county_name), _cell_number(acres, decimals=acres_decimals), _cell_currency(price), _cell_currency(ppa), _cell_number(dom, decimals=precision_for('dom')), link]

def _build_link_cell(source: dict) -> str:
    from services.claude import ClaudeService
    url = ClaudeService._build_mc_url(source)
    if not url:
        return '—'
    return f'[View]({url})'

def render_aggregate_rows(buckets: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None, dsl: Optional[dict]=None, primary_metric: Optional[str]=None, injected_metrics: Optional[list[str]]=None, sort_instruction: Optional[SortInstruction]=None, key_kind: Optional[str]=None) -> TableSpec:
    entity_label = dimension_header_label(dsl, key_kind=key_kind)
    if not buckets:
        return _empty_aggregate_spec(primary_metric, injected_metrics, entity_label=entity_label)
    if _agg_is_non_county(dsl):
        buckets = stamp_nongeo_labels(buckets)
    buckets = stamp_range_labels(buckets, dsl)
    sliced = buckets[start_index:end_index]
    if not sliced:
        return _empty_aggregate_spec(primary_metric, injected_metrics, entity_label=entity_label)
    bands_schema = detect_band_groups_in_buckets(buckets, dsl=dsl)
    if bands_schema:
        spec = _render_multi_band_table(buckets, bands_schema, start_index=start_index, end_index=end_index, state_hint=state_hint)
        if sort_instruction is not None:
            spec = spec.model_copy(update={'sort_key': sort_instruction.key, 'sort_dir': sort_instruction.direction})
        return spec
    if _is_wide_format_buckets(buckets):
        spec = _render_aggregate_table_wide(buckets, start_index=start_index, end_index=end_index, state_hint=state_hint, period_days=_period_days_for(dsl))
        spec = _relabel_entity_column(spec, entity_label)
        if sort_instruction is not None:
            spec = spec.model_copy(update={'sort_key': sort_instruction.key, 'sort_dir': sort_instruction.direction})
        return spec
    return _build_narrow_aggregate_spec(buckets, start_index=start_index, end_index=end_index, state_hint=state_hint, primary_metric=primary_metric, injected_metrics=injected_metrics, sort_instruction=sort_instruction, entity_label=entity_label, period_days=_period_days_for(dsl))

def _empty_aggregate_spec(primary_metric: Optional[str], injected_metrics: Optional[list[str]]=None, *, entity_label: Optional[str]=None) -> TableSpec:
    injected = injected_metrics if injected_metrics is not None else _injectable_metrics(None, primary_metric)
    return TableSpec.model_construct(headers=_narrow_header_for_metrics(injected, entity_label=entity_label), rows=[], raw_rows=[], format='narrow')

def _build_narrow_aggregate_spec(buckets: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str], primary_metric: Optional[str], sort_instruction: Optional[SortInstruction], injected_metrics: Optional[list[str]]=None, entity_label: Optional[str]=None, period_days: int=_WIDE_PERIOD_DAYS) -> TableSpec:
    injected = injected_metrics if injected_metrics is not None else _injectable_metrics(None, primary_metric)
    headers = _narrow_header_for_metrics(injected, entity_label=entity_label)
    all_rows: list[list[str]] = []
    all_raw_rows: list[dict] = []
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        all_rows.append(_format_aggregate_row(bucket, state_hint=state_hint, primary_metric=primary_metric, injected_metrics=injected, period_days=period_days))
        all_raw_rows.append(_build_narrow_raw_row(bucket, primary_metric, injected_metrics=injected, period_days=period_days))
    sliced_rows = all_rows[start_index:end_index]
    sliced_raw = all_raw_rows[start_index:end_index]
    return TableSpec.model_construct(headers=headers, rows=sliced_rows, raw_rows=sliced_raw, format='narrow', sort_key=sort_instruction.key if sort_instruction else None, sort_dir=sort_instruction.direction if sort_instruction else None)

def _build_narrow_raw_row(bucket: dict, primary_metric: Optional[str], injected_metrics: Optional[list[str]]=None, period_days: int=_WIDE_PERIOD_DAYS) -> dict:
    computed = bucket.get('_computed') if isinstance(bucket.get('_computed'), dict) else {}
    raw: dict = {'county_name': _resolve_county_name(bucket.get('county_name'), bucket.get('key'), state_hint=None, is_county_agg=_bucket_is_county_agg(bucket), bucket=bucket), 'density': computed.get('density_2024'), 'growth': computed.get('growth_pct_10yr'), 'dom': _bucket_filter_pct(bucket, 'sold_dom_median') or _bucket_pct(bucket, 'dom_median'), 'ppa': _cap_ppa_cell(_bucket_filter_pct(bucket, 'sold_ppa_median') or _bucket_pct(bucket, 'ppa_median')), 'price': _bucket_filter_pct(bucket, 'sold_price_median') or _bucket_pct(bucket, 'price_median'), 'listings': bucket.get('doc_count')}
    injected = injected_metrics if injected_metrics is not None else _injectable_metrics(None, primary_metric)
    for m in injected:
        raw[m] = _narrow_extract_metric_value(bucket, m, period_days)
    return raw

def render_aggregate_rows_from_truth(truth_set, buckets: list[dict], *, start_index: int=0, end_index: int=20, state_hint: Optional[str]=None, dsl: Optional[dict]=None, primary_metric: Optional[str]=None, injected_metrics: Optional[list[str]]=None, sort_instruction: Optional[SortInstruction]=None) -> TableSpec:
    entity_label = dimension_header_label(dsl)
    if truth_set is None or not getattr(truth_set, 'counties', None):
        return _empty_aggregate_spec(primary_metric, injected_metrics, entity_label=entity_label)
    if not buckets:
        return _empty_aggregate_spec(primary_metric, injected_metrics, entity_label=entity_label)
    bands_schema = detect_band_groups_in_buckets(buckets, dsl=dsl)
    if bands_schema:
        spec = _render_multi_band_table_from_truth(truth_set, buckets, bands_schema, start_index=start_index, end_index=end_index, state_hint=state_hint)
        if sort_instruction is not None:
            spec = spec.model_copy(update={'sort_key': sort_instruction.key, 'sort_dir': sort_instruction.direction})
        return spec
    if _is_wide_format_buckets(buckets):
        spec = _render_aggregate_table_wide_from_truth(truth_set, buckets, start_index=start_index, end_index=end_index, state_hint=state_hint, period_days=_period_days_for(dsl))
        if sort_instruction is not None:
            spec = spec.model_copy(update={'sort_key': sort_instruction.key, 'sort_dir': sort_instruction.direction})
        return spec
    truth_fips: set[str] = set()
    for ct in truth_set.counties:
        f = getattr(ct, 'fips', None)
        if f is None:
            continue
        s = str(f)
        truth_fips.add(s)
        try:
            truth_fips.add(str(int(s)))
        except (ValueError, TypeError):
            pass
        truth_fips.add(s.zfill(5))
    injected = injected_metrics if injected_metrics is not None else _injectable_metrics(None, primary_metric)
    headers = _narrow_header_for_metrics(injected, entity_label=entity_label)
    all_rows: list[list[str]] = []
    all_raw_rows: list[dict] = []
    is_in_truth: list[bool] = []
    for b in buckets:
        if not isinstance(b, dict):
            continue
        all_rows.append(_format_aggregate_row(b, state_hint=state_hint, primary_metric=primary_metric, injected_metrics=injected, period_days=_period_days_for(dsl)))
        all_raw_rows.append(_build_narrow_raw_row(b, primary_metric, injected_metrics=injected, period_days=_period_days_for(dsl)))
        key = b.get('key')
        if key is None:
            is_in_truth.append(False)
            continue
        key_str = str(key)
        is_in_truth.append(key_str in truth_fips or key_str.zfill(5) in truth_fips)
    visible_headers, visible_full_rows = _hide_universally_null_columns(headers, all_rows, pinned=_PINNED_AGGREGATE_COLUMNS)
    _kept_header_set = set(visible_headers)
    visible_full_raw: list[dict] = []
    for raw in all_raw_rows:
        kept_raw = {k: v for k, v in raw.items() if k in _RAW_FIELDS_ALWAYS_KEEP or _raw_field_visible(k, _kept_header_set)}
        visible_full_raw.append(kept_raw)
    filtered_rows = [row for row, in_truth in zip(visible_full_rows, is_in_truth) if in_truth]
    filtered_raw_rows = [raw for raw, in_truth in zip(visible_full_raw, is_in_truth) if in_truth]
    sliced_rows = filtered_rows[start_index:end_index]
    sliced_raw = filtered_raw_rows[start_index:end_index]
    return TableSpec.model_construct(headers=visible_headers, rows=sliced_rows, raw_rows=sliced_raw, format='narrow', sort_key=sort_instruction.key if sort_instruction else None, sort_dir=sort_instruction.direction if sort_instruction else None, hide_null_applied=True)
_RAW_FIELDS_ALWAYS_KEEP = frozenset({'county_name', 'listings', 'address', 'mc_url'})
_RAW_FIELD_TO_HEADER = {'density': 'Density', 'growth': '10yr Growth', 'dom': 'DOM', 'ppa': 'Median PPA', 'price': 'Median Price', 'str_pct': 'STR (%)', 'ar_pct': 'AR (%)', 'mos': 'MoS (months)', 'str': 'STR (%)', 'ar': 'AR (%)'}

def _raw_field_visible(field: str, kept_headers: set[str]) -> bool:
    hdr = _RAW_FIELD_TO_HEADER.get(field)
    if hdr is None:
        return True
    return hdr in kept_headers

def _build_multi_band_raw_row(bucket: dict, bands_schema: list[dict], state_hint: Optional[str]) -> dict:
    raw: dict = {'county_name': _resolve_county_name(bucket.get('county_name'), bucket.get('key'), state_hint=state_hint, bucket=bucket)}
    for i, band in enumerate(bands_schema):
        raw[f'band_{i}'] = extract_band_value(bucket, band['agg_key'])
    raw['listings'] = bucket.get('doc_count')
    return raw

def _render_multi_band_table(buckets: list[dict], bands_schema: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None) -> TableSpec:
    metric_label = metric_label_from_band_keys([b['agg_key'] for b in bands_schema])
    headers = ['County']
    for band in bands_schema:
        if metric_label:
            headers.append(f"{metric_label} {band['label']}")
        else:
            headers.append(band['label'])
    headers.append('Listings')
    sliced = buckets[start_index:end_index]
    if not sliced:
        return TableSpec.model_construct(headers=headers, rows=[], raw_rows=[], format='multi_band')
    rows: list[list[str]] = []
    raw_rows: list[dict] = []
    for bucket in sliced:
        if not isinstance(bucket, dict):
            continue
        county_name = _resolve_county_name(bucket.get('county_name'), bucket.get('key'), state_hint=state_hint, bucket=bucket)
        row = [_cell(county_name)]
        for band in bands_schema:
            value = extract_band_value(bucket, band['agg_key'])
            row.append(_cell_currency(value))
        row.append(_cell_number(bucket.get('doc_count'), decimals=0))
        rows.append(row)
        raw_rows.append(_build_multi_band_raw_row(bucket, bands_schema, state_hint))
    return TableSpec.model_construct(headers=headers, rows=rows, raw_rows=raw_rows, format='multi_band')

def _render_multi_band_table_from_truth(truth_set, buckets: list[dict], bands_schema: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None) -> TableSpec:
    metric_label = metric_label_from_band_keys([b['agg_key'] for b in bands_schema])
    headers = ['County']
    for band in bands_schema:
        if metric_label:
            headers.append(f"{metric_label} {band['label']}")
        else:
            headers.append(band['label'])
    headers.append('Listings')
    if truth_set is None or not getattr(truth_set, 'counties', None):
        return TableSpec.model_construct(headers=headers, rows=[], raw_rows=[], format='multi_band')
    truth_fips: set[str] = set()
    for ct in truth_set.counties:
        f = getattr(ct, 'fips', None)
        if f is None:
            continue
        s = str(f)
        truth_fips.add(s)
        try:
            truth_fips.add(str(int(s)))
        except (ValueError, TypeError):
            pass
        truth_fips.add(s.zfill(5))
    filtered: list[dict] = []
    for b in buckets:
        if not isinstance(b, dict):
            continue
        key = b.get('key')
        if key is None:
            continue
        key_str = str(key)
        if key_str in truth_fips or key_str.zfill(5) in truth_fips:
            filtered.append(b)
    if not filtered:
        return TableSpec.model_construct(headers=headers, rows=[], raw_rows=[], format='multi_band')
    return _render_multi_band_table(filtered, bands_schema, start_index=start_index, end_index=end_index, state_hint=state_hint)

def render_aggregate_rows_only(buckets: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None, dsl: Optional[dict]=None, primary_metric: Optional[str]=None, injected_metrics: Optional[list[str]]=None, sort_instruction: Optional[SortInstruction]=None) -> TableSpec:
    entity_label = dimension_header_label(dsl)
    if not buckets:
        return _empty_aggregate_spec(primary_metric, injected_metrics, entity_label=entity_label)
    if _agg_is_non_county(dsl):
        buckets = stamp_nongeo_labels(buckets)
    buckets = stamp_range_labels(buckets, dsl)
    sliced = buckets[start_index:end_index]
    if not sliced:
        return _empty_aggregate_spec(primary_metric, injected_metrics, entity_label=entity_label)
    if _is_wide_format_buckets(buckets):
        return _relabel_entity_column(_render_aggregate_table_wide(buckets, start_index=start_index, end_index=end_index, state_hint=state_hint, period_days=_period_days_for(dsl)), entity_label)
    bands_schema = detect_band_groups_in_buckets(buckets, dsl=dsl)
    if bands_schema:
        return _render_multi_band_table(buckets, bands_schema, start_index=start_index, end_index=end_index, state_hint=state_hint)
    return _build_narrow_aggregate_spec(buckets, start_index=start_index, end_index=end_index, state_hint=state_hint, primary_metric=primary_metric, injected_metrics=injected_metrics, sort_instruction=sort_instruction, entity_label=entity_label, period_days=_period_days_for(dsl))

def _build_comp_raw_row(comp, state_hint: Optional[str]) -> dict:
    source = getattr(comp, 'source', None) or {}
    mc_url = source.get('mc_url') if isinstance(source, dict) else None
    return {'address': getattr(comp, 'address', None), 'county_name': _resolve_county_name(getattr(comp, 'county_name', None), getattr(comp, 'fips', None), state_hint=state_hint), 'distance_mi': getattr(comp, 'distance_mi', None), 'sale_date': getattr(comp, 'sale_date', None), 'acres': getattr(comp, 'acres', None), 'price': getattr(comp, 'price', None), 'ppa': getattr(comp, 'ppa', None), 'mc_url': mc_url}

def _empty_comp_spec() -> TableSpec:
    return TableSpec.model_construct(headers=list(_COMP_HEADERS), rows=[], raw_rows=[], format='comp', hide_null_applied=True)

def render_comp_table(comps: list, *, start_index: int=0, end_index: int=20, state_hint: Optional[str]=None) -> TableSpec:
    if not comps:
        return _empty_comp_spec()
    sliced = comps[start_index:end_index]
    if not sliced:
        return _empty_comp_spec()
    all_rows = [_format_comp_row(c, state_hint=state_hint) for c in comps]
    all_raw_rows = [_build_comp_raw_row(c, state_hint) for c in comps]
    _apply_column_acres_decimals(all_rows, all_raw_rows, col_index=_COMP_HEADERS.index('Acres'))
    visible_headers, visible_all_rows = _hide_universally_null_columns(_COMP_HEADERS, all_rows, pinned=_PINNED_COMP_COLUMNS)
    sliced_rows = visible_all_rows[start_index:end_index]
    sliced_raw = all_raw_rows[start_index:end_index]
    if not sliced_rows:
        return TableSpec.model_construct(headers=list(visible_headers), rows=[], raw_rows=[], format='comp', hide_null_applied=True)
    return TableSpec.model_construct(headers=list(visible_headers), rows=sliced_rows, raw_rows=sliced_raw, format='comp', hide_null_applied=True)

def render_comp_rows_only(comps: list, *, start_index: int, end_index: int, state_hint: Optional[str]=None) -> TableSpec:
    return render_comp_table(comps, start_index=start_index, end_index=end_index, state_hint=state_hint)

def _format_comp_row(comp, *, state_hint: Optional[str]=None) -> list[str]:
    address = getattr(comp, 'address', None)
    county_name = _resolve_county_name(getattr(comp, 'county_name', None), getattr(comp, 'fips', None), state_hint=state_hint)
    distance_mi = getattr(comp, 'distance_mi', None)
    sale_date = getattr(comp, 'sale_date', None)
    acres = getattr(comp, 'acres', None)
    price = getattr(comp, 'price', None)
    ppa = getattr(comp, 'ppa', None)
    source = getattr(comp, 'source', None) or {}
    acres_decimals = smart_acres_decimals(acres, price, ppa)
    distance_str = _cell_number(distance_mi, decimals=1) if distance_mi is not None else '—'
    if distance_str != '—':
        distance_str = f'{distance_str} mi'
    similarity = getattr(comp, 'similarity_score', None)
    match_str = f'{round(float(similarity) * 100)}%' if isinstance(similarity, (int, float)) else '—'
    return [_cell(address), _cell(county_name), distance_str, _format_sale_date(sale_date), _cell_number(acres, decimals=acres_decimals), _cell_currency(price), _cell_currency(ppa), match_str, _build_link_cell(source)]

def _format_sale_date(raw) -> str:
    if raw is None or raw == '':
        return '—'
    if isinstance(raw, (int, float)):
        try:
            ms = float(raw)
            if ms > 100000000000.0:
                ms = ms / 1000.0
            dt = datetime.fromtimestamp(ms, tz=timezone.utc)
            return dt.strftime('%Y-%m-%d')
        except (ValueError, OSError, OverflowError):
            return '—'
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return '—'
        if s.isdigit():
            try:
                ms = float(s)
                if ms > 100000000000.0:
                    ms = ms / 1000.0
                dt = datetime.fromtimestamp(ms, tz=timezone.utc)
                return dt.strftime('%Y-%m-%d')
            except (ValueError, OSError, OverflowError):
                return '—'
        if len(s) >= 10 and s[4] == '-' and (s[7] == '-'):
            return s[:10]
        return s
    return '—'

def _is_wide_format_buckets(buckets) -> bool:
    if not isinstance(buckets, list):
        return False
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        sold = bucket.get('sold_count')
        active = bucket.get('active_count')
        has_market_aggs = isinstance(sold, dict) and 'doc_count' in sold and isinstance(active, dict) and ('doc_count' in active)
        if not has_market_aggs:
            continue
        computed = bucket.get('_computed')
        if isinstance(computed, dict) and (computed.get('density_2024') is not None or computed.get('growth_pct_10yr') is not None):
            return False
        return True
    return False

def _format_aggregate_row_wide(bucket: dict, *, state_hint: Optional[str]=None, period_days: int=_WIDE_PERIOD_DAYS) -> list[str]:
    county_name = _resolve_county_name(bucket.get('county_name'), bucket.get('key'), state_hint=state_hint, is_county_agg=_bucket_is_county_agg(bucket), bucket=bucket)
    count = bucket.get('doc_count')
    sold_block = bucket.get('sold_count')
    active_block = bucket.get('active_count')
    sold_count = sold_block.get('doc_count') if isinstance(sold_block, dict) else None
    active_count = active_block.get('doc_count') if isinstance(active_block, dict) else None
    ratios = derive_market_ratios(count, sold_count, active_count, period_days=period_days)
    if ratios.fallback_applied:
        logger.warning("Phase 26.B: active_count.doc_count=0 but bucket doc_count=%d exceeds sold_count=%d (county=%r, fips_key=%r). Falling back to active=doc_count-sold_count=%d. Investigate the DSL's active_count filter agg — likely missing or wrong.", count, sold_count, county_name, bucket.get('key'), ratios.active_effective)
    elif active_count is None and isinstance(sold_count, int) and isinstance(count, int):
        logger.warning('Phase 26.B: wide-format bucket missing active_count agg (county=%r, fips_key=%r, doc_count=%d, sold_count=%d). Cell will render em-dash.', county_name, bucket.get('key'), count, sold_count)
    active_count = ratios.active_effective
    mos = ratios.mos
    str_pct = ratios.str_pct
    ar_pct = ratios.ar_pct
    dom = _bucket_filter_pct(bucket, 'sold_dom_median')
    if _thin_sold_wrapper(bucket, 'sold_dom_median'):
        dom = None
    elif dom is None:
        dom = _bucket_pct(bucket, 'median_dom') or _bucket_pct(bucket, 'dom_median')
    ppa = _bucket_filter_pct(bucket, 'sold_ppa_median')
    if _thin_sold_wrapper(bucket, 'sold_ppa_median'):
        ppa = None
    elif ppa is None:
        ppa = _bucket_pct(bucket, 'median_ppa') or _bucket_pct(bucket, 'ppa_median')
    ppa = _cap_ppa_cell(ppa)
    price = _bucket_filter_pct(bucket, 'sold_price_median')
    if _thin_sold_wrapper(bucket, 'sold_price_median'):
        price = None
    elif price is None:
        price = _bucket_pct(bucket, 'median_price') or _bucket_pct(bucket, 'price_median')
    return [_cell(county_name), _cell_number(count, decimals=0), _cell_number(dom, decimals=0), _cell_number(mos, decimals=1), _cell_number(str_pct, decimals=1), _cell_number(ar_pct, decimals=1), _cell_number(ppa, decimals=0), _cell_number(price, decimals=0), _cell_number(sold_count, decimals=0), _cell_number(active_count, decimals=0)]

def _build_wide_raw_row(bucket: dict, state_hint: Optional[str], period_days: int=_WIDE_PERIOD_DAYS) -> dict:
    county_name = _resolve_county_name(bucket.get('county_name'), bucket.get('key'), state_hint=state_hint, is_county_agg=_bucket_is_county_agg(bucket), bucket=bucket)
    count = bucket.get('doc_count')
    sold_block = bucket.get('sold_count')
    active_block = bucket.get('active_count')
    sold_count = sold_block.get('doc_count') if isinstance(sold_block, dict) else None
    active_count = active_block.get('doc_count') if isinstance(active_block, dict) else None
    ratios = derive_market_ratios(count, sold_count, active_count, period_days=period_days)
    active_count = ratios.active_effective
    mos = ratios.mos
    str_pct = ratios.str_pct
    ar_pct = ratios.ar_pct
    dom = _bucket_filter_pct(bucket, 'sold_dom_median')
    if _thin_sold_wrapper(bucket, 'sold_dom_median'):
        dom = None
    elif dom is None:
        dom = _bucket_pct(bucket, 'median_dom') or _bucket_pct(bucket, 'dom_median')
    ppa = _bucket_filter_pct(bucket, 'sold_ppa_median')
    if _thin_sold_wrapper(bucket, 'sold_ppa_median'):
        ppa = None
    elif ppa is None:
        ppa = _bucket_pct(bucket, 'median_ppa') or _bucket_pct(bucket, 'ppa_median')
    ppa = _cap_ppa_cell(ppa)
    price = _bucket_filter_pct(bucket, 'sold_price_median')
    if _thin_sold_wrapper(bucket, 'sold_price_median'):
        price = None
    elif price is None:
        price = _bucket_pct(bucket, 'median_price') or _bucket_pct(bucket, 'price_median')
    return {'county_name': county_name, 'count': count, 'dom': dom, 'mos': mos, 'str_pct': str_pct, 'ar_pct': ar_pct, 'ppa': ppa, 'price': price, 'sold': sold_count, 'active': active_count}

def _relabel_entity_column(spec: 'TableSpec', entity_label: str) -> 'TableSpec':
    if not entity_label or entity_label == 'County':
        return spec
    headers = list(spec.headers or [])
    if not headers or headers[0] != 'County':
        return spec
    headers[0] = entity_label
    return spec.model_copy(update={'headers': headers})

def _render_aggregate_table_wide(buckets: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None, period_days: int=_WIDE_PERIOD_DAYS) -> TableSpec:
    if not buckets:
        return TableSpec.model_construct(headers=list(_AGGREGATE_HEADERS_WIDE), rows=[], raw_rows=[], format='wide')
    all_rows: list[list[str]] = []
    all_raw_rows: list[dict] = []
    for bucket in buckets:
        if not isinstance(bucket, dict):
            continue
        all_rows.append(_format_aggregate_row_wide(bucket, state_hint=state_hint, period_days=period_days))
        all_raw_rows.append(_build_wide_raw_row(bucket, state_hint, period_days))
    visible_headers, visible_all_rows = _hide_universally_null_columns(_AGGREGATE_HEADERS_WIDE, all_rows, pinned=_PINNED_AGGREGATE_WIDE_COLUMNS)
    sliced_rows = visible_all_rows[start_index:end_index]
    sliced_raw = all_raw_rows[start_index:end_index]
    if not sliced_rows:
        return TableSpec.model_construct(headers=list(visible_headers), rows=[], raw_rows=[], format='wide', hide_null_applied=True)
    return TableSpec.model_construct(headers=list(visible_headers), rows=sliced_rows, raw_rows=sliced_raw, format='wide', hide_null_applied=True)

def _render_aggregate_table_wide_from_truth(truth_set, buckets: list[dict], *, start_index: int, end_index: int, state_hint: Optional[str]=None, period_days: int=_WIDE_PERIOD_DAYS) -> TableSpec:
    if truth_set is None or not getattr(truth_set, 'counties', None):
        return TableSpec.model_construct(headers=list(_AGGREGATE_HEADERS_WIDE), rows=[], raw_rows=[], format='wide', hide_null_applied=True)
    truth_fips: set[str] = set()
    for ct in truth_set.counties:
        f = getattr(ct, 'fips', None)
        if f is None:
            continue
        s = str(f)
        truth_fips.add(s)
        try:
            truth_fips.add(str(int(s)))
        except (ValueError, TypeError):
            pass
        truth_fips.add(s.zfill(5))
    all_rows: list[list[str]] = []
    all_raw_rows: list[dict] = []
    is_in_truth: list[bool] = []
    for b in buckets:
        if not isinstance(b, dict):
            continue
        all_rows.append(_format_aggregate_row_wide(b, state_hint=state_hint, period_days=period_days))
        all_raw_rows.append(_build_wide_raw_row(b, state_hint, period_days))
        key = b.get('key')
        if key is None:
            is_in_truth.append(False)
            continue
        key_str = str(key)
        is_in_truth.append(key_str in truth_fips or key_str.zfill(5) in truth_fips)
    visible_headers, visible_full_rows = _hide_universally_null_columns(_AGGREGATE_HEADERS_WIDE, all_rows, pinned=_PINNED_AGGREGATE_WIDE_COLUMNS)
    visible_filtered_rows = [row for row, in_truth in zip(visible_full_rows, is_in_truth) if in_truth]
    filtered_raw_rows = [raw for raw, in_truth in zip(all_raw_rows, is_in_truth) if in_truth]
    sliced_rows = visible_filtered_rows[start_index:end_index]
    sliced_raw = filtered_raw_rows[start_index:end_index]
    if not sliced_rows:
        return TableSpec.model_construct(headers=list(visible_headers), rows=[], raw_rows=[], format='wide', hide_null_applied=True)
    return TableSpec.model_construct(headers=list(visible_headers), rows=sliced_rows, raw_rows=sliced_raw, format='wide', hide_null_applied=True)

def _format_aggregate_row(bucket: dict, *, state_hint: Optional[str]=None, primary_metric: Optional[str]=None, injected_metrics: Optional[list[str]]=None, period_days: int=_WIDE_PERIOD_DAYS) -> list[str]:
    county_name = _resolve_county_name(bucket.get('county_name'), bucket.get('key'), state_hint=state_hint, is_county_agg=_bucket_is_county_agg(bucket), bucket=bucket)
    computed = bucket.get('_computed') if isinstance(bucket.get('_computed'), dict) else {}
    density = computed.get('density_2024')
    growth = computed.get('growth_pct_10yr')
    dom = _bucket_filter_pct(bucket, 'sold_dom_median')
    if _thin_sold_wrapper(bucket, 'sold_dom_median'):
        dom = None
    elif dom is None:
        dom = _bucket_pct(bucket, 'dom_median')
    ppa = _bucket_filter_pct(bucket, 'sold_ppa_median')
    if _thin_sold_wrapper(bucket, 'sold_ppa_median'):
        ppa = None
    elif ppa is None:
        ppa = _bucket_pct(bucket, 'ppa_median')
    ppa = _cap_ppa_cell(ppa)
    price = _bucket_filter_pct(bucket, 'sold_price_median')
    if _thin_sold_wrapper(bucket, 'sold_price_median'):
        price = None
    elif price is None:
        price = _bucket_pct(bucket, 'price_median')
    listings = bucket.get('doc_count')
    row: list[str] = [_cell(county_name), _cell_number(density, decimals=precision_for('density')), _cell_pct(growth)]
    injected = injected_metrics if injected_metrics is not None else _injectable_metrics(None, primary_metric)
    for m in injected:
        row.append(_narrow_cell_for_metric(m, _narrow_extract_metric_value(bucket, m, period_days)) or '—')
    row.extend([_cell_number(dom, decimals=precision_for('dom')), _cell_currency(ppa), _cell_currency(price), _cell_number(listings, decimals=precision_for('listings'))])
    return row

def _cell(value: Any) -> str:
    from services.cell_formatters import markdown_str
    return markdown_str(value)

def _cell_number(value: Any, *, decimals: int) -> str:
    if value is None:
        return '—'
    try:
        f = float(value)
    except (TypeError, ValueError):
        return '—'
    if decimals == 0:
        return f'{int(round(f)):,}'
    return f'{f:,.{decimals}f}'

def _cap_ppa_cell(value: float | int | None) -> float | int | None:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return value
    if v > _PPA_AGGREGATE_CELL_CAP_USD:
        return None
    return value

def _cell_currency(value: Any) -> str:
    if value is None:
        return '—'
    try:
        f = float(value)
    except (TypeError, ValueError):
        return '—'
    return f'${int(round(f)):,}'

def _cell_pct(value: Any) -> str:
    if value is None:
        return '—'
    try:
        f = float(value)
    except (TypeError, ValueError):
        return '—'
    return f'{f:.1f}%'

def _bucket_pct(bucket: dict, key: str) -> Optional[float]:
    block = bucket.get(key)
    if not isinstance(block, dict):
        return None
    values = block.get('values')
    if not isinstance(values, dict):
        return None
    v = values.get('50.0')
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
_SOLD_SAMPLE_FLOOR = 3

def _thin_sold_wrapper(bucket: dict, key: str, *, min_n: int=_SOLD_SAMPLE_FLOOR) -> bool:
    block = bucket.get(key)
    if not isinstance(block, dict):
        return False
    n = block.get('doc_count')
    return isinstance(n, int) and n < min_n

def _bucket_filter_pct(bucket: dict, key: str) -> Optional[float]:
    block = bucket.get(key)
    if not isinstance(block, dict):
        return None
    inner = block.get('value')
    if not isinstance(inner, dict):
        return None
    values = inner.get('values')
    if not isinstance(values, dict):
        return None
    v = values.get('50.0')
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None
from services.render_format import GARBAGE_KEYS as _RENDERER_GARBAGE_KEYS, county_from_fips as _county_from_fips, disambiguate as _disambiguate_county_with_state

def _resolve_county_name(name_candidate: Any, fips: Any, *, state_hint: Optional[str]=None, is_county_agg: bool=True, bucket: Any=None) -> Optional[str]:
    from services.render_format import cell_entity_label
    return cell_entity_label(name_candidate, fips, state_hint=state_hint, is_county_agg=is_county_agg, bucket=bucket)
_AUX_DESCRIPTIVE_KEY_SUBSTRINGS: tuple[str, ...] = ('buildab', 'acre')

def _aux_bucket_scalar(node: Any) -> Optional[float]:
    if not isinstance(node, dict) or 'doc_count' in node:
        return None
    if isinstance(node.get('values'), dict):
        v = node['values'].get('50.0')
    else:
        v = node.get('value')
    if not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and (v != v or v in (float('inf'), float('-inf'))):
        return None
    return float(v)

def _aux_metric_stem(key: str) -> str:
    k = key.lower()
    for prefix in ('avg_', 'average_', 'mean_', 'median_'):
        if k.startswith(prefix):
            return k[len(prefix):]
    for suffix in ('_avg', '_average', '_mean', '_median'):
        if k.endswith(suffix):
            return k[:-len(suffix)]
    return k

def _aux_drop_redundant_averages(keys: list[str]) -> list[str]:
    median_stems = {_aux_metric_stem(k) for k in keys if k.lower().startswith('median_') or k.lower().endswith('_median')}

    def _is_avg(k: str) -> bool:
        kl = k.lower()
        return kl.startswith(('avg_', 'average_', 'mean_')) or kl.endswith(('_avg', '_average', '_mean'))
    return [k for k in keys if not (_is_avg(k) and _aux_metric_stem(k) in median_stems)]

def _aux_candidate_keys(buckets: list[dict]) -> list[str]:
    if not buckets:
        return []
    first = buckets[0]
    if not isinstance(first, dict):
        return []
    candidates = [k for k in first.keys() if isinstance(k, str) and any((s in k.lower() for s in _AUX_DESCRIPTIVE_KEY_SUBSTRINGS)) and (_aux_bucket_scalar(first.get(k)) is not None)]
    return [k for k in candidates if all((_aux_bucket_scalar(b.get(k)) is not None for b in buckets if isinstance(b, dict)))]

def _aux_header_already_covers(existing_headers: list[str], key: str) -> bool:
    key_lc = key.lower()
    wanted = [s for s in _AUX_DESCRIPTIVE_KEY_SUBSTRINGS if s in key_lc]
    return any((any((s in h.lower() for s in wanted)) for h in existing_headers))

def _aux_normalize_label(label: str) -> str:
    label = (label or '').strip().strip('*').strip()
    if ',' in label:
        head, _, tail = label.rpartition(',')
        tail = tail.strip()
        if 2 <= len(tail) <= 3 and tail.isalpha():
            label = head
    return label.strip().casefold()

def _aux_bucket_row_label(bucket: dict) -> str:
    raw = bucket.get('county_name') or bucket.get('key_as_string') or bucket.get('key')
    return _aux_normalize_label(str(raw)) if raw is not None else ''

def _aux_format_cell(value: Optional[float]) -> str:
    if value is None:
        return '—'
    if abs(value) >= 100:
        return f'{value:,.0f}'
    return f'{value:,.1f}'

def _aux_humanize_key(key: str) -> str:
    return key.replace('_', ' ').title()

def append_descriptive_aux_columns(table_markdown: Optional[str], results: Any) -> Optional[str]:
    if not table_markdown or not isinstance(table_markdown, str):
        return table_markdown
    try:
        return _append_descriptive_aux_columns_impl(table_markdown, results)
    except Exception as e:
        logger.warning('append_descriptive_aux_columns failed (non-fatal): %s', e)
        return table_markdown

def _append_descriptive_aux_columns_impl(table_markdown: str, results: Any) -> str:
    buckets: Optional[list] = None
    aggs = results.get('aggregations') if hasattr(results, 'get') else None
    if isinstance(aggs, dict):
        for agg_value in aggs.values():
            if isinstance(agg_value, dict):
                candidate = agg_value.get('buckets')
                if isinstance(candidate, list) and candidate:
                    buckets = candidate
                    break
    if not buckets:
        return table_markdown
    lines = table_markdown.split('\n')
    table_line_idx = [i for i, ln in enumerate(lines) if ln.strip().startswith('|')]
    if len(table_line_idx) < 3:
        return table_markdown
    header_idx, sep_idx = (table_line_idx[0], table_line_idx[1])
    header_cells = [c.strip() for c in lines[header_idx].strip().strip('|').split('|')]
    keys = _aux_drop_redundant_averages([k for k in _aux_candidate_keys(buckets) if not _aux_header_already_covers(header_cells, k)])
    if not keys:
        return table_markdown
    by_row_label: dict[str, dict] = {}
    for b in buckets:
        if isinstance(b, dict):
            by_row_label[_aux_bucket_row_label(b)] = b
    new_headers = [_aux_humanize_key(k) for k in keys]
    n_total_cols = len(header_cells) + len(keys)
    out_lines = list(lines)
    for i in table_line_idx:
        if i == sep_idx:
            out_lines[i] = '|' + '|'.join(['---'] * n_total_cols) + '|'
            continue
        cells = [c.strip() for c in lines[i].strip().strip('|').split('|')]
        if i == header_idx:
            new_cells = new_headers
        elif not cells or not cells[0]:
            continue
        else:
            bucket = by_row_label.get(_aux_normalize_label(cells[0]))
            new_cells = ['—'] * len(keys) if bucket is None else [_aux_format_cell(_aux_bucket_scalar(bucket.get(k))) for k in keys]
        out_lines[i] = '| ' + ' | '.join(cells + new_cells) + ' |'
    return '\n'.join(out_lines)
