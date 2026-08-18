from __future__ import annotations
import csv
import io
import logging
from typing import Any, Iterable, Optional
from services.metrics import derive_market_ratios
from services.precision_contract import precision_for, smart_acres_decimals
from services.aggregate_extract import detect_band_groups_in_buckets, extract_band_value, metric_label_from_band_keys
from services.narrow_table_header import LISTINGS_COLUMN_LABEL, extract_metric_value as _narrow_extract_metric_value, injected_metric_for as _narrow_injected_metric_for, narrow_cell_for_metric as _narrow_cell_for_metric, narrow_header_for_metric as _narrow_header_for_metric, sort_buckets_by_metric as _sort_buckets_by_metric
logger = logging.getLogger(__name__)
_CSV_MAX_ROWS = 100
_PROPERTY_CSV_HEADERS = ['Address', 'County', 'Acres', 'Price', 'PPA', 'DOM', 'MC_URL']
_AGGREGATE_CSV_HEADERS = ['County', 'Density', '10yr Growth', 'DOM', 'Median PPA', 'Median Price', 'Listings']
_AGGREGATE_CSV_HEADERS_WIDE = ['County', LISTINGS_COLUMN_LABEL, 'DOM (days)', 'MoS (months)', 'STR (%)', 'AR (%)', 'PPA ($/ac)', 'Price ($)', 'Sold (n)', 'Active (n)']
_PINNED_AGGREGATE_CSV_WIDE_COLUMNS = ('County', LISTINGS_COLUMN_LABEL)
_WIDE_PERIOD_DAYS = 365
_MISSING = '—'
_SOLD_STATUSES = ('sold', 'Sold', 'Closed')
_PINNED_PROPERTY_CSV_COLUMNS = ('Address', 'County', 'MC_URL')
_PINNED_AGGREGATE_CSV_COLUMNS = ('County',)

def _hide_universally_null_csv_columns(headers: list[str], rows: list[list[str]], *, pinned: tuple[str, ...]=()) -> tuple[list[str], list[list[str]]]:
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

def sort_buckets_for_export(buckets: list, primary_metric: Optional[str], dsl: Optional[dict]=None) -> list:
    if not buckets or not primary_metric:
        return buckets
    try:
        direction = None
        if dsl:
            from services.elasticsearch import extract_terms_order_direction
            direction = extract_terms_order_direction(dsl, primary_metric)
        return _sort_buckets_by_metric(buckets, primary_metric, direction)
    except Exception as e:
        logger.warning('W3: export bucket re-sort skipped (%s): %s — rows may not match the on-screen order', type(e).__name__, e)
        return buckets

def _stamp_zip_labels(buckets: list) -> list:
    out: list = []
    for b in buckets:
        if isinstance(b, dict) and b.get('key') is not None:
            stamped = dict(b)
            stamped['county_name'] = f"ZIP {str(b.get('key')).strip()}"
            out.append(stamped)
        else:
            out.append(b)
    return out

def _rename_entity_header_cell(csv_text: str, old: str, new: str) -> str:
    parts = csv_text.split('\n', 1)
    if not parts or not parts[0]:
        return csv_text
    try:
        header = next(csv.reader(io.StringIO(parts[0])))
    except StopIteration:
        return csv_text
    if old not in header:
        return csv_text
    header[header.index(old)] = new
    buf = io.StringIO()
    csv.writer(buf, lineterminator='\n').writerow(header)
    new_header = buf.getvalue().rstrip('\n')
    return new_header + ('\n' + parts[1] if len(parts) > 1 else '\n')

def export_to_csv(frozen_result: dict, *, user_id: Optional[Any], table_kind: str, max_rows: int=_CSV_MAX_ROWS, dsl: Optional[dict]=None, primary_metric: Optional[str]=None, injected_metrics: Optional[list[str]]=None, key_kind: Optional[str]=None) -> str:
    if table_kind == 'property':
        rows = _extract_property_rows(frozen_result, max_rows=max_rows)
        data_headers = list(_PROPERTY_CSV_HEADERS)
        pinned = _PINNED_PROPERTY_CSV_COLUMNS
    elif table_kind == 'aggregate':
        aggs = frozen_result.get('aggregations') or {}
        from services.chart_builder import _has_price_trend_aggs
        if _has_price_trend_aggs(aggs):
            return _export_price_trend_csv(aggs, dsl, user_id=user_id)
        agg_buckets = _largest_buckets(aggs)
        if key_kind == 'zip':
            agg_buckets = _stamp_zip_labels(agg_buckets)
        from services.table_renderer import _agg_is_non_county, stamp_nongeo_labels
        if _agg_is_non_county(dsl):
            agg_buckets = stamp_nongeo_labels(agg_buckets)
        bands_schema = detect_band_groups_in_buckets(agg_buckets, dsl=dsl)
        if bands_schema:
            csv_text = _export_multi_band_csv(agg_buckets, bands_schema, user_id=user_id, max_rows=max_rows)
        elif _is_wide_format_buckets(agg_buckets):
            csv_text = _export_wide_aggregate_csv(agg_buckets, user_id=user_id, max_rows=max_rows, primary_metric=primary_metric, dsl=dsl)
        else:
            csv_text = _export_narrow_aggregate_csv_typed(agg_buckets, user_id=user_id, max_rows=max_rows, primary_metric=primary_metric, injected_metrics=injected_metrics, dsl=dsl, key_kind=key_kind)
        if key_kind == 'zip':
            csv_text = _rename_entity_header_cell(csv_text, 'County', 'Zip')
        return csv_text
    elif table_kind == 'comp':
        return _export_comp_csv(frozen_result, user_id=user_id, max_rows=max_rows)
    else:
        raise ValueError(f"export_to_csv: unsupported table_kind={table_kind!r} (expected 'property', 'aggregate', or 'comp')")
    headers, visible_rows = _hide_universally_null_csv_columns(data_headers, rows, pinned=pinned)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(headers)
    for row in visible_rows:
        writer.writerow(row)
    return buf.getvalue()

def _export_comp_csv(payload: dict, *, user_id: Optional[Any], max_rows: int) -> str:
    summary = payload.get('fmv_summary') or {}
    headers = payload.get('headers') or []
    rows = (payload.get('rows') or [])[:max_rows]

    def _money(v: Any) -> str:
        if not isinstance(v, (int, float)):
            return _MISSING
        return str(int(round(v)))

    def _plain(v: Any) -> str:
        if v is None:
            return _MISSING
        if isinstance(v, float):
            return f'{v:g}'
        return str(v)
    import re as _re

    def _bare_url(cell: Any) -> Any:
        if not isinstance(cell, str):
            return cell
        m = _re.search('\\]\\(([^)]+)\\)', cell)
        return m.group(1) if m else cell
    _money_cell_re = _re.compile('^\\$\\s?[\\d,]+(?:\\.\\d+)?$')

    def _numeric_money(cell: Any) -> Any:
        if isinstance(cell, str) and _money_cell_re.match(cell.strip()):
            return cell.strip().lstrip('$').strip().replace(',', '')
        return cell
    unit_sfx = '/acre' if summary.get('unit') == 'per_acre' else ''
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    if summary.get('comp_scope_county'):
        _scope_rows: list[tuple[str, str]] = [('Comp scope (county FIPS)', _plain(summary.get('comp_scope_county'))), ('Sold window (months)', _plain(summary.get('window_months')))]
    else:
        _scope_rows = [('Valuation radius (mi)', _plain(summary.get('valuation_radius')))]
    _conf_val = summary.get('confidence')
    if summary.get('confidence_score') is not None:
        _conf_val = f"{_conf_val} ({summary['confidence_score']}%)"
    preamble: list[tuple[str, str]] = [(f'FMV low{unit_sfx}', _money(summary.get('low'))), (f'FMV mid{unit_sfx}', _money(summary.get('mid'))), (f'FMV high{unit_sfx}', _money(summary.get('high'))), ('Weighted $/acre', _money(summary.get('weighted_ppa'))), ('Comps valued', _plain(summary.get('n_valued'))), ('Comps excluded (outliers)', _plain(summary.get('n_excluded'))), *_scope_rows, ('Anchor acres', _plain(summary.get('anchor_acres'))), ('Confidence', _plain(_conf_val))]
    writer.writerow(['Valuation summary'])
    for label, value in preamble:
        writer.writerow([label, value])
    writer.writerow([])
    link_idx = headers.index('Link') if 'Link' in headers else None
    writer.writerow(list(headers))
    for row in rows:
        cells = [_numeric_money(c) for c in row]
        if link_idx is not None and link_idx < len(cells):
            cells[link_idx] = _bare_url(cells[link_idx])
        writer.writerow(cells)
    return buf.getvalue()

def _export_price_trend_csv(aggs: dict, dsl: Optional[dict], *, user_id: Optional[Any]) -> str:
    from services.chart_builder import _build_timeseries_line_chart
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    spec = _build_timeseries_line_chart(aggs, dsl)
    if spec is None or not spec.series:
        writer.writerow(['Month', 'Median $/acre'])
        return buf.getvalue()
    series = spec.series
    writer.writerow(['Month'] + [str(s.get('label') or f'Series {i + 1}') for i, s in enumerate(series)])
    for i, month in enumerate(spec.labels):
        row = [str(month)]
        for s in series:
            vals = s.get('values') or []
            row.append(_currency_or_dash(vals[i] if i < len(vals) else None))
        writer.writerow(row)
    return buf.getvalue()

def _resolve_csv_listing_acres(source: dict) -> Optional[float]:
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

def _property_dedup_key_from_source(source: dict) -> Optional[tuple]:
    if not isinstance(source, dict):
        return None
    from services.render_format import listing_ppa, street_address_label
    address = street_address_label(source.get('address'))
    price = source.get('mls_price')
    acres = _resolve_csv_listing_acres(source)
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

def _dedupe_property_hits_for_csv(hits: list) -> list:
    if not isinstance(hits, list):
        return []
    seen: set = set()
    out: list = []
    for hit in hits:
        if not isinstance(hit, dict):
            out.append(hit)
            continue
        key = _property_dedup_key_from_source(hit.get('_source') or {})
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        out.append(hit)
    return out

def _uniform_acres_decimals_csv(raw_rows: list[dict]) -> int:
    needed = [smart_acres_decimals(r.get('acres'), r.get('price'), r.get('ppa')) for r in raw_rows if isinstance(r, dict) and r.get('acres') is not None]
    return max(needed) if needed else precision_for('acres')

def _apply_column_acres_decimals_csv(rows: list[list[str]], raw_rows: list[dict], *, col_index: int) -> None:
    if not rows or not raw_rows:
        return
    try:
        decimals = _uniform_acres_decimals_csv(raw_rows)
        for row, raw in zip(rows, raw_rows):
            if not isinstance(raw, dict) or not isinstance(row, list):
                continue
            acres = raw.get('acres')
            if acres is None:
                continue
            if 0 <= col_index < len(row):
                row[col_index] = _num_or_dash(acres, decimals=decimals)
    except Exception as e:
        logger.warning('_apply_column_acres_decimals_csv failed (non-fatal): %s', e)

def _extract_property_rows(frozen_result: dict, *, max_rows: int) -> list[list[str]]:
    hits_block = frozen_result.get('hits') or {}
    hits = hits_block.get('hits') or []
    hits = _dedupe_property_hits_for_csv(hits)
    out: list[list[str]] = []
    from services.render_format import listing_ppa
    raw_rows: list[dict] = []
    for hit in hits[:max_rows]:
        if not isinstance(hit, dict):
            continue
        source = hit.get('_source') or {}
        out.append(_format_property_row(source))
        _acres = _resolve_csv_listing_acres(source)
        _price = source.get('mls_price')
        raw_rows.append({'acres': _acres, 'price': _price, 'ppa': listing_ppa(_price, _acres, source.get('mls_priceperacre'))})
    _apply_column_acres_decimals_csv(out, raw_rows, col_index=_PROPERTY_CSV_HEADERS.index('Acres'))
    return out

def _format_property_row(source: dict) -> list[str]:
    from services.render_format import dom_or_none, listing_ppa, street_address_label
    address = street_address_label(source.get('address'))
    county_name = _resolve_county_name(source.get('county_name'), source.get('fips'))
    acres = _resolve_csv_listing_acres(source)
    price = source.get('mls_price')
    ppa = listing_ppa(price, acres, source.get('mls_priceperacre'))
    dom = dom_or_none(source, _SOLD_STATUSES)
    mc_url = _build_mc_url(source) or _MISSING
    acres_decimals = smart_acres_decimals(acres, price, ppa)
    return [_str_or_dash(address), _str_or_dash(county_name), _num_or_dash(acres, decimals=acres_decimals), _currency_or_dash(price), _currency_or_dash(ppa), _num_or_dash(dom, decimals=precision_for('dom')), mc_url]

def _build_mc_url(source: dict) -> Optional[str]:
    from services.claude import ClaudeService
    return ClaudeService._build_mc_url(source)

def _extract_aggregate_rows(frozen_result: dict, *, max_rows: int, primary_metric: Optional[str]=None) -> list[list[str]]:
    aggs = frozen_result.get('aggregations') or {}
    buckets = _largest_buckets(aggs)
    if primary_metric:
        try:
            buckets = _sort_buckets_by_metric(buckets, primary_metric)
        except Exception as e:
            logger.warning('F4: bucket re-sort skipped (%s): %s', type(e).__name__, e)
    out: list[list[str]] = []
    for bucket in buckets[:max_rows]:
        if not isinstance(bucket, dict):
            continue
        out.append(_format_aggregate_row(bucket, primary_metric=primary_metric))
    return out
_SOLD_SAMPLE_FLOOR = 3

def _thin_sold_wrapper(bucket: dict, key: str, *, min_n: int=_SOLD_SAMPLE_FLOOR) -> bool:
    block = bucket.get(key)
    if not isinstance(block, dict):
        return False
    n = block.get('doc_count')
    return isinstance(n, int) and n < min_n

def _format_aggregate_row(bucket: dict, *, primary_metric: Optional[str]=None) -> list[str]:
    county_name = _resolve_county_name(bucket.get('county_name'), bucket.get('key'))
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
    price = _bucket_filter_pct(bucket, 'sold_price_median')
    if _thin_sold_wrapper(bucket, 'sold_price_median'):
        price = None
    elif price is None:
        price = _bucket_pct(bucket, 'price_median')
    listings = bucket.get('doc_count')
    row: list[str] = [_str_or_dash(county_name), _num_or_dash(density, decimals=precision_for('density')), _pct_or_dash(growth)]
    injected_header = _narrow_injected_metric_for(primary_metric)
    if injected_header is not None:
        metric_value = _narrow_extract_metric_value(bucket, primary_metric or '')
        row.append(_narrow_cell_for_metric(primary_metric, metric_value) or _MISSING)
    row.extend([_num_or_dash(dom, decimals=precision_for('dom')), _currency_or_dash(ppa), _currency_or_dash(price), _num_or_dash(listings, decimals=precision_for('listings'))])
    return row

def _largest_buckets(aggregations: dict) -> list:
    largest: list = []
    for agg_name, agg_data in aggregations.items():
        if not isinstance(agg_data, dict):
            continue
        buckets = agg_data.get('buckets')
        if isinstance(buckets, list) and len(buckets) > len(largest):
            largest = buckets
    return largest

def filter_frozen_result_to_truth(frozen_result: dict) -> dict:
    if not isinstance(frozen_result, dict):
        return frozen_result
    allow_keys = frozen_result.get('_truth_fips')
    if not allow_keys:
        return frozen_result
    aggs = frozen_result.get('aggregations')
    if not isinstance(aggs, dict):
        return frozen_result
    by_county = aggs.get('by_county')
    if not isinstance(by_county, dict):
        return frozen_result
    buckets = by_county.get('buckets')
    if not isinstance(buckets, list) or not buckets:
        return frozen_result
    allow = {str(k).strip().zfill(5) for k in allow_keys if k is not None}
    kept = [b for b in buckets if isinstance(b, dict) and str(b.get('key')).strip().zfill(5) in allow]
    if not kept:
        logger.info('WS-C: truth-fips allowlist (%d) matched no by_county bucket of %d — failing open', len(allow), len(buckets))
        return frozen_result
    if len(kept) == len(buckets):
        return frozen_result
    logger.info('WS-C: expand/csv scoped by_county %d -> %d truth-set survivors', len(buckets), len(kept))
    out = dict(frozen_result)
    out_aggs = dict(aggs)
    out_by_county = dict(by_county)
    out_by_county['buckets'] = kept
    out_aggs['by_county'] = out_by_county
    out['aggregations'] = out_aggs
    return out

def _str_or_dash(value: Any) -> str:
    if value is None:
        return _MISSING
    s = str(value).strip()
    return s if s else _MISSING

def _num_or_dash(value: Any, *, decimals: int) -> str:
    if value is None:
        return _MISSING
    try:
        f = float(value)
    except (TypeError, ValueError):
        return _MISSING
    if decimals == 0:
        return f'{int(round(f))}'
    return f'{f:.{decimals}f}'

def _currency_or_dash(value: Any) -> str:
    if value is None:
        return _MISSING
    try:
        f = float(value)
    except (TypeError, ValueError):
        return _MISSING
    return f'{int(round(f))}'

def _pct_or_dash(value: Any) -> str:
    if value is None:
        return _MISSING
    try:
        f = float(value)
    except (TypeError, ValueError):
        return _MISSING
    return f'{f:.1f}'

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

def _resolve_county_name(name_candidate: Any, fips: Any, *, state_hint: Optional[str]=None) -> Optional[str]:
    from services.render_format import cell_entity_label
    return cell_entity_label(name_candidate, fips, state_hint=state_hint)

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

def _export_narrow_aggregate_csv_typed(buckets: list, *, user_id: Optional[str], max_rows: int, primary_metric: Optional[str]=None, injected_metrics: Optional[list[str]]=None, dsl: Optional[dict]=None, key_kind: Optional[str]=None) -> str:
    from services.render_emit import table_to_csv
    from services.table_renderer import render_aggregate_rows
    buckets = sort_buckets_for_export(buckets, primary_metric, dsl)
    spec = render_aggregate_rows(buckets[:max_rows], start_index=0, end_index=max_rows, primary_metric=primary_metric, injected_metrics=injected_metrics, dsl=dsl, key_kind=key_kind)
    csv_rows = table_to_csv(spec, hide_null=True)
    if not csv_rows:
        return ''
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(csv_rows[0])
    for row in csv_rows[1:]:
        writer.writerow(row)
    return buf.getvalue()

def _export_wide_aggregate_csv(buckets: list, *, user_id: Optional[str], max_rows: int, primary_metric: Optional[str]=None, dsl: Optional[dict]=None) -> str:
    from services.render_emit import table_to_csv
    from services.table_renderer import render_aggregate_rows
    buckets = sort_buckets_for_export(buckets, primary_metric, dsl)
    spec = render_aggregate_rows(buckets[:max_rows], start_index=0, end_index=max_rows, dsl=dsl)
    csv_rows = table_to_csv(spec, hide_null=True)
    if not csv_rows:
        return ''
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(csv_rows[0])
    for row in csv_rows[1:]:
        writer.writerow(row)
    return buf.getvalue()

def _export_multi_band_csv(buckets: list, bands_schema: list[dict], *, user_id: Optional[str], max_rows: int) -> str:
    metric_label = metric_label_from_band_keys([b['agg_key'] for b in bands_schema])
    headers = ['County']
    for band in bands_schema:
        if metric_label:
            headers.append(f"{metric_label} {band['label']}")
        else:
            headers.append(band['label'])
    headers.append('Listings')
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(headers)
    for bucket in buckets[:max_rows]:
        if not isinstance(bucket, dict):
            continue
        county_name = _resolve_county_name(bucket.get('county_name'), bucket.get('key'))
        row: list[str] = [_str_or_dash(county_name)]
        for band in bands_schema:
            value = extract_band_value(bucket, band['agg_key'])
            row.append(_currency_or_dash(value))
        row.append(_num_or_dash(bucket.get('doc_count'), decimals=0))
        writer.writerow(row)
    return buf.getvalue()
