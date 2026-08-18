from __future__ import annotations
import logging
import re as _re
from typing import Any
from services.ppa_validator import ABSURD_PPA_THRESHOLD_USD as _PPA_MIDBAND_FLOOR_USD, PPA_AGGREGATE_CELL_CAP_USD as _PPA_AGGREGATE_CELL_CAP_USD
from services.narrow_table_header import LISTINGS_COLUMN_LABEL as _LISTINGS_COLUMN_LABEL
logger = logging.getLogger(__name__)
MAX_ROWS = 20
MIN_ENTITIES = 2
KNOWN_METRIC_AGGS: tuple[tuple[str, str, str | None], ...] = (('dom_median', 'DOM (days)', 'dom'), ('mos', 'MoS (months)', 'mos'), ('str_pct', 'STR (%)', 'str'), ('ar_pct', 'AR (%)', 'ar'), ('ppa_median', 'PPA ($/ac)', 'ppa'), ('price_median', 'Price ($)', 'price'), ('sold_count', 'Sold (n)', None), ('active_count', 'Active (n)', None))
_METRIC_TOKEN_TO_COLUMN_LABEL: dict[str, str] = {}
for _sub_key, _label, _derived in KNOWN_METRIC_AGGS:
    _METRIC_TOKEN_TO_COLUMN_LABEL[_sub_key] = _label
    if _derived:
        _METRIC_TOKEN_TO_COLUMN_LABEL[_derived] = _label

def _metric_sort_column(primary_metric: str | None, cols: list[str]) -> int | None:
    if not primary_metric:
        return None
    from services.narrow_table_header import normalize_metric_token
    canonical = normalize_metric_token(primary_metric)
    label = _METRIC_TOKEN_TO_COLUMN_LABEL.get(canonical) or _METRIC_TOKEN_TO_COLUMN_LABEL.get((primary_metric or '').lower())
    if label and label in cols:
        return cols.index(label)
    return None

def _find_terms_agg(aggregations: dict) -> tuple[str, list[dict]] | None:
    if not isinstance(aggregations, dict):
        return None
    for agg_key, agg_value in aggregations.items():
        if not isinstance(agg_value, dict):
            continue
        buckets = agg_value.get('buckets')
        if isinstance(buckets, list) and buckets:
            return (agg_key, buckets)
    return None
from services.render_format import state_from_fips_key as _state_from_fips_key

def _bucket_label(bucket: dict, agg_key: str, *, state_hint: str | None=None, key_kind: str | None=None) -> str:
    from services.render_format import matrix_entity_label
    return matrix_entity_label(bucket, agg_key, state_hint=state_hint, key_kind=key_kind)
_SOLD_SAMPLE_FLOOR = 3
_CANONICAL_TO_SOLD_ONLY: dict[str, str] = {'dom_median': 'sold_dom_median', 'ppa_median': 'sold_ppa_median', 'price_median': 'sold_price_median'}

def _thin_sold_wrapper(bucket: dict, sub_key: str, *, min_n: int=_SOLD_SAMPLE_FLOOR) -> bool:
    sold_key = _CANONICAL_TO_SOLD_ONLY.get(sub_key)
    if not sold_key or not isinstance(bucket, dict):
        return False
    wrapper = bucket.get(sold_key)
    if not isinstance(wrapper, dict):
        return False
    n = wrapper.get('doc_count')
    return isinstance(n, int) and n < min_n
_MATRIX_SOLD_SAMPLE_FLOOR_METRICS = ('dom', 'str', 'str_pct', 'ar', 'ar_pct', 'ppa')
_MATRIX_FLOOR_REASON_DEFAULT = 'days-on-market/turnover figure'
_MATRIX_FLOOR_REASON_BY_METRIC: dict[str, str] = {'ppa': 'price-per-acre figure'}
_SOLD_SAMPLE_FIELD_CANDIDATES: tuple[str, ...] = ('sold_count', 'sold_ppa_median', 'sold_price_median', 'sold_dom_median')

def _apply_sold_sample_floor_to_buckets(buckets: list[dict], min_sold: int=_SOLD_SAMPLE_FLOOR, *, reason_phrase: str=_MATRIX_FLOOR_REASON_DEFAULT) -> tuple[list[dict], str | None]:

    def _sold_sample(b: dict) -> int:
        if not isinstance(b, dict):
            return 0
        for field in _SOLD_SAMPLE_FIELD_CANDIDATES:
            sc = b.get(field)
            dc = sc.get('doc_count') if isinstance(sc, dict) else None
            if isinstance(dc, int):
                return dc
        return 0
    robust = [b for b in buckets if _sold_sample(b) >= min_sold]
    n_thin = len(buckets) - len(robust)
    if robust and n_thin > 0:
        return (robust, f'{n_thin} counties dropped from this ranking — fewer than {min_sold} sold land sales, too thin for a reliable {reason_phrase}.')
    if n_thin > 0:
        return (buckets, f'All {len(buckets)} matching counties have < {min_sold} sold sales; kept anyway (thin sample shown via the Sold column).')
    return (buckets, None)

def _extract_metric_value(sub_agg: Any) -> tuple[str, float | int] | None:
    if not isinstance(sub_agg, dict):
        return None
    if 'value' in sub_agg:
        v = sub_agg['value']
        if isinstance(v, (int, float)):
            return ('', v)
        return None
    if 'values' in sub_agg and isinstance(sub_agg['values'], dict):
        if '50.0' in sub_agg['values']:
            v = sub_agg['values']['50.0']
            if isinstance(v, (int, float)):
                return (' (median)', v)
        for k, v in sub_agg['values'].items():
            if isinstance(v, (int, float)):
                return (f' (p{k})', v)
    if 'doc_count' in sub_agg and isinstance(sub_agg['doc_count'], (int, float)):
        nested_dicts = [v for v in sub_agg.values() if isinstance(v, dict)]
        if not nested_dicts:
            return ('', sub_agg['doc_count'])
    return None

def _extract_filter_count(sub_agg: Any) -> int | None:
    if not isinstance(sub_agg, dict):
        return None
    for v in sub_agg.values():
        if isinstance(v, dict) and 'value' in v and isinstance(v['value'], (int, float)):
            return int(v['value'])
    if 'doc_count' in sub_agg and isinstance(sub_agg['doc_count'], (int, float)):
        return int(sub_agg['doc_count'])
    return None
_PPA_COLUMN_RE = _re.compile('(\\bppa\\b|price[ _/-]*per[ _/-]*acre|priceperacre|price/acre)', _re.IGNORECASE)
_PPA_MIDBAND_CAVEAT = '*A price-per-acre figure above $1M/acre is real but unusual — likely a small or high-value parcel rather than typical pricing for that row.*'

def _is_ppa_column(label: str | None) -> bool:
    return bool(label) and bool(_PPA_COLUMN_RE.search(str(label)))

def _suppress_absurd_ppa(value: float | int | None, label: str | None) -> tuple[float | int | None, bool, bool]:
    if value is None or not _is_ppa_column(label):
        return (value, False, False)
    try:
        v = float(value)
    except (TypeError, ValueError):
        return (value, False, False)
    if v > _PPA_AGGREGATE_CELL_CAP_USD:
        return (None, True, False)
    if v > _PPA_MIDBAND_FLOOR_USD:
        return (value, False, True)
    return (value, False, False)

def _format_value(value: float | int | None, label: str | None=None) -> str:
    if value is None:
        return '—'
    if isinstance(value, int):
        return f'{value:,}'
    if value >= 1000:
        return f'{value:,.0f}'
    if abs(value) < 10:
        return f'{value:.2f}'
    return f'{value:,.1f}'

def _format_row_cells(row_label: str, row_values: list[float | int | None], cols: list[str]) -> tuple[list[str], bool, bool]:
    cells = [row_label]
    suppressed = False
    flagged = False
    for i, v in enumerate(row_values):
        label = cols[i] if i < len(cols) else None
        v, hit, flag = _suppress_absurd_ppa(v, label)
        suppressed = suppressed or hit
        flagged = flagged or flag
        cells.append(_format_value(v, label))
    return (cells, suppressed, flagged)

def _bucket_fips_key(bucket: dict) -> str | None:
    if bucket.get('state_rollup'):
        return None
    raw = bucket.get('key')
    if raw is None:
        return None
    return str(raw)

def _is_fips_bucket_set(buckets: list[dict]) -> bool:
    if not buckets:
        return False
    for b in buckets:
        if b.get('state_rollup'):
            continue
        raw = b.get('key')
        if raw is None:
            return False
        s = str(raw)
        if not s.isdigit() or len(s) != 5:
            return False
    return True

def _extract_metric_columns(buckets: list[dict], derived_metrics: dict | None=None, requested_labels: set[str] | None=None) -> tuple[list[str], list[list[float | int | None]]]:
    if not buckets:
        return ([], [])
    if _is_fips_bucket_set(buckets):
        return _extract_metric_columns_fips(buckets, derived_metrics, requested_labels=requested_labels)
    by_county = (derived_metrics or {}).get('by_county') if derived_metrics else None
    if isinstance(by_county, dict) and by_county:
        bucket_keys = {str(b.get('key')) for b in buckets if b.get('key') is not None}
        if bucket_keys & set(by_county.keys()):
            return _extract_metric_columns_fips(buckets, derived_metrics, requested_labels=requested_labels)
    return _extract_metric_columns_legacy(buckets)

def _bucket_confirmed_zero_sold(bucket: dict) -> bool:
    sc = bucket.get('sold_count') if isinstance(bucket, dict) else None
    n = sc.get('doc_count') if isinstance(sc, dict) else None
    return isinstance(n, (int, float)) and n == 0

def _extract_metric_columns_fips(buckets: list[dict], derived_metrics: dict | None, requested_labels: set[str] | None=None) -> tuple[list[str], list[list[float | int | None]]]:
    by_county = (derived_metrics or {}).get('by_county') or {}
    requested_labels = requested_labels or set()
    active_specs: list[tuple[str, str, str | None]] = []
    for sub_key, label, derived_key in KNOWN_METRIC_AGGS:
        all_have = True
        for b in buckets:
            fips_key = _bucket_fips_key(b)
            derived_for_b = by_county.get(fips_key) if fips_key else None
            has_derived = derived_key is not None and isinstance(derived_for_b, dict) and (derived_for_b.get(derived_key) is not None)
            if has_derived:
                continue
            if sub_key in ('sold_count', 'active_count'):
                if _extract_filter_count(b.get(sub_key)) is None:
                    all_have = False
                    break
            elif _extract_metric_value(b.get(sub_key)) is None:
                all_have = False
                break
        if all_have or label in requested_labels:
            active_specs.append((sub_key, label, derived_key))
    cols: list[str] = ['count']
    for _, label, _ in active_specs:
        cols.append(label)
    data: list[list[float | int | None]] = []
    for b in buckets:
        row: list[float | int | None] = [b.get('doc_count', 0)]
        fips_key = _bucket_fips_key(b)
        derived_for_b = by_county.get(fips_key) if fips_key else None
        for sub_key, _label, derived_key in active_specs:
            value: float | int | None = None
            _trust_derived = derived_key is not None and isinstance(derived_for_b, dict) and (derived_for_b.get(derived_key) is not None) and (not (derived_key == 'dom' and _bucket_confirmed_zero_sold(b)))
            if _trust_derived:
                value = derived_for_b[derived_key]
            elif sub_key in ('sold_count', 'active_count'):
                value = _extract_filter_count(b.get(sub_key))
            elif _thin_sold_wrapper(b, sub_key):
                value = None
            else:
                extracted = _extract_metric_value(b.get(sub_key))
                value = extracted[1] if extracted else None
            row.append(value)
        data.append(row)
    return (cols, data)

def _extract_metric_columns_legacy(buckets: list[dict]) -> tuple[list[str], list[list[float | int | None]]]:
    first = buckets[0]
    candidate_keys = [k for k, v in first.items() if k not in {'key', 'key_as_string', 'doc_count', 'county_name', 'state_rollup'} and isinstance(v, dict)]
    metric_specs: list[tuple[str, str]] = []
    for k in candidate_keys:
        suffix = ''
        all_numeric = True
        for b in buckets:
            extracted = _extract_metric_value(b.get(k))
            if extracted is None:
                all_numeric = False
                break
            suffix = extracted[0]
        if all_numeric:
            metric_specs.append((k, suffix))
    metric_specs = _drop_redundant_averages(metric_specs)
    cols: list[str] = ['count']
    for sub_key, suffix in metric_specs:
        label = _humanize_metric_key(sub_key)
        if suffix == ' (median)' and 'median' in label.lower():
            suffix = ''
        cols.append(f'{label}{suffix}')
    data: list[list[float | int | None]] = []
    for b in buckets:
        row: list[float | int | None] = [b.get('doc_count', 0)]
        for sub_key, _ in metric_specs:
            if _thin_sold_wrapper(b, sub_key):
                row.append(None)
                continue
            extracted = _extract_metric_value(b.get(sub_key))
            row.append(extracted[1] if extracted else None)
        data.append(row)
    return (cols, data)

def _metric_stem(key: str) -> str:
    k = key.lower()
    for prefix in ('avg_', 'average_', 'mean_', 'median_'):
        if k.startswith(prefix):
            return k[len(prefix):]
    for suffix in ('_avg', '_average', '_mean', '_median'):
        if k.endswith(suffix):
            return k[:-len(suffix)]
    return k

def _is_average_key(key: str) -> bool:
    k = key.lower()
    return k.startswith(('avg_', 'average_', 'mean_')) or k.endswith(('_avg', '_average', '_mean'))

def _is_median_key(key: str) -> bool:
    k = key.lower()
    return k.startswith('median_') or k.endswith('_median')

def _drop_redundant_averages(metric_specs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    median_stems = {_metric_stem(k) for k, _ in metric_specs if _is_median_key(k)}
    return [(k, s) for k, s in metric_specs if not (_is_average_key(k) and _metric_stem(k) in median_stems)]

def _humanize_metric_key(key: str) -> str:
    try:
        from services.chart_builder import _humanize_field
        return _humanize_field(key)
    except Exception:
        return key

def _render_markdown(entity_label: str, rows: list[str], cols: list[str], data: list[list[float | int | None]], truncated_from: int | None=None, more_beyond: bool=False) -> str:
    header_cells = [entity_label] + cols
    sep_cells = ['---'] * len(header_cells)
    lines = ['| ' + ' | '.join(header_cells) + ' |', '| ' + ' | '.join(sep_cells) + ' |']
    any_suppressed = False
    any_flagged = False
    for row_label, row_values in zip(rows, data):
        cells, suppressed, flagged = _format_row_cells(row_label, row_values, cols)
        any_suppressed = any_suppressed or suppressed
        any_flagged = any_flagged or flagged
        lines.append('| ' + ' | '.join(cells) + ' |')
    if any_suppressed:
        lines.append('')
        lines.append('*A blank price-per-acre cell means the source records for that row carry an acreage too small to price against — the figure would have been misleading rather than merely imprecise.*')
    if any_flagged:
        lines.append('')
        lines.append(_PPA_MIDBAND_CAVEAT)
    if truncated_from is not None:
        lines.append('')
        _total = f'{truncated_from}+' if more_beyond else f'{truncated_from}'
        lines.append(f'*Showing top {len(rows)} of {_total} — narrow the query for more detail, or use the Export button to download more rows.*')
    return '\n'.join(lines)

def render_matrix_rows_only(es_results: dict, derived_metrics: dict | None=None, *, start_index: int=0, end_index: int=10000, state_hint: str | None=None, key_kind: str | None=None, dsl: dict | None=None, primary_metric: str | None=None, requested_metrics: list[str] | None=None, status_hint: str | None=None) -> str | None:
    if primary_metric is None and isinstance(es_results, dict):
        primary_metric = es_results.get('_primary_metric')
    if requested_metrics is None and isinstance(es_results, dict):
        requested_metrics = es_results.get('_requested_metrics')
    sort_direction = None
    if dsl and primary_metric:
        from services.elasticsearch import extract_terms_order_direction
        sort_direction = extract_terms_order_direction(dsl, primary_metric)
    matrix = build_comparison_matrix(es_results, derived_metrics=derived_metrics, max_rows=10000, state_hint=state_hint, key_kind=key_kind, primary_metric=primary_metric, requested_metrics=requested_metrics, status_hint=status_hint, sort_direction=sort_direction)
    if matrix is None:
        return None
    rows = matrix.get('rows') or []
    data = matrix.get('data') or []
    sliced_rows = rows[start_index:end_index]
    sliced_data = data[start_index:end_index]
    if not sliced_rows:
        return ''
    cols = matrix.get('cols') or []
    lines: list[str] = []
    for row_label, row_values in zip(sliced_rows, sliced_data):
        cells, _, _ = _format_row_cells(row_label, row_values, cols)
        lines.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join(lines)

def _dedupe_count_vs_sold(cols: list[str], data: list[list[float | int | None]]) -> tuple[list[str], list[list[float | int | None]]]:
    if 'count' not in cols or 'Sold (n)' not in cols:
        return (cols, data)
    ci = cols.index('count')
    si = cols.index('Sold (n)')
    for row in data:
        if ci >= len(row) or si >= len(row):
            return (cols, data)
        cv, sv = (row[ci], row[si])
        if cv is None or sv is None or cv != sv:
            return (cols, data)
    new_cols = [c for i, c in enumerate(cols) if i != ci]
    new_data = [[v for i, v in enumerate(row) if i != ci] for row in data]
    return (new_cols, new_data)

def build_comparison_matrix(es_results: dict, derived_metrics: dict | None=None, max_rows: int=MAX_ROWS, *, state_hint: str | None=None, key_kind: str | None=None, primary_metric: str | None=None, requested_metrics: list[str] | None=None, status_hint: str | None=None, sort_direction: str | None=None) -> dict | None:
    try:
        if es_results is None or not hasattr(es_results, 'get'):
            return None
        aggregations = es_results.get('aggregations')
        if not isinstance(aggregations, dict):
            return None
        found = _find_terms_agg(aggregations)
        if found is None:
            return None
        agg_key, buckets = found
        _agg_node = aggregations.get(agg_key) if hasattr(aggregations, 'get') else None
        _more_beyond = bool(isinstance(_agg_node, dict) and (_agg_node.get('sum_other_doc_count') or 0) > 0)
        if key_kind is None:
            from services.result_shape import is_zip_render
            if is_zip_render(None, es_results):
                key_kind = 'zip'
        buckets = [b for b in buckets if not b.get('state_rollup')]
        _sample_floor_note: str | None = None
        _floor_metric: str | None = None
        if isinstance(primary_metric, str):
            from services.narrow_table_header import normalize_metric_token
            _floor_metric = normalize_metric_token(primary_metric) or primary_metric.lower()
        if _floor_metric in _MATRIX_SOLD_SAMPLE_FLOOR_METRICS:
            buckets, _sample_floor_note = _apply_sold_sample_floor_to_buckets(buckets, reason_phrase=_MATRIX_FLOOR_REASON_BY_METRIC.get(_floor_metric, _MATRIX_FLOOR_REASON_DEFAULT))
        if len(buckets) < MIN_ENTITIES:
            return None
        _requested_labels: set[str] = set()
        if requested_metrics:
            from services.narrow_table_header import normalize_metric_token
            for _tok in requested_metrics:
                _lab = _METRIC_TOKEN_TO_COLUMN_LABEL.get(normalize_metric_token(_tok)) or _METRIC_TOKEN_TO_COLUMN_LABEL.get((_tok or '').lower())
                if _lab:
                    _requested_labels.add(_lab)
        cols, data = _extract_metric_columns(buckets, derived_metrics=derived_metrics, requested_labels=_requested_labels)
        if not cols:
            return None
        rows = [_bucket_label(b, agg_key, state_hint=state_hint, key_kind=key_kind) for b in buckets]
        original_count = len(rows)
        truncated_from = None
        _sort_col = _metric_sort_column(primary_metric, cols)
        if _sort_col is not None:
            from services.narrow_table_header import sort_direction_for
            _dir = sort_direction or sort_direction_for(primary_metric)
            _reverse = _dir != 'asc'
            indexed = list(zip(rows, data))
            indexed.sort(key=lambda pair: (pair[1][_sort_col] is None, -(pair[1][_sort_col] or 0) if _reverse else pair[1][_sort_col] or 0))
            if original_count > max_rows:
                indexed = indexed[:max_rows]
                truncated_from = original_count
            rows = [r for r, _ in indexed]
            data = [d for _, d in indexed]
        elif original_count > max_rows:
            indexed = list(zip(rows, data))
            indexed.sort(key=lambda pair: pair[1][0] or 0, reverse=True)
            indexed = indexed[:max_rows]
            rows = [r for r, _ in indexed]
            data = [d for _, d in indexed]
            truncated_from = original_count
        cols, data = _dedupe_count_vs_sold(cols, data)
        if 'count' in cols:
            _ci = cols.index('count')
            _target = 'Sold (n)' if status_hint == 'sold' else 'Active (n)' if status_hint == 'active' else 'Parcels' if status_hint == 'parcels' else _LISTINGS_COLUMN_LABEL
            if _target != 'count' and _target in cols:
                cols = [c for i, c in enumerate(cols) if i != _ci]
                data = [[v for i, v in enumerate(row) if i != _ci] for row in data]
            else:
                cols = [_target if i == _ci else c for i, c in enumerate(cols)]
        _ENTITY_LABEL_DISPLAY = {'by_county': 'County', 'by_state': 'State', 'by_market': 'Market', 'by_zip': 'Zip', 'by_fips': 'FIPS'}
        entity_label = _ENTITY_LABEL_DISPLAY.get(agg_key, agg_key)
        if key_kind == 'zip':
            entity_label = 'Zip'
        markdown = _render_markdown(entity_label, rows, cols, data, truncated_from, more_beyond=_more_beyond)
        if _sample_floor_note:
            markdown = markdown + '\n\n*' + _sample_floor_note + '*'
        table_spec = None
        try:
            from services.render_context import TableSpec as _TableSpec
            _spec_rows = [_format_row_cells(row_label, row_values, cols)[0] for row_label, row_values in zip(rows, data)]
            _raw_rows = [{'entity': row_label, **{cols[j]: row_values[j] for j in range(len(cols))}} for row_label, row_values in zip(rows, data)]
            _sort_col_meta = _metric_sort_column(primary_metric, cols)
            if _sort_col_meta is not None:
                from services.narrow_table_header import sort_direction_for as _sdir
                _sort_key: str | None = cols[_sort_col_meta]
                _sort_dir: str | None = _sdir(primary_metric) or 'desc'
            elif truncated_from is not None:
                _sort_key = 'count' if 'count' in cols else cols[0] if cols else None
                _sort_dir = 'desc'
            else:
                _sort_key, _sort_dir = (None, None)
            table_spec = _TableSpec.model_construct(headers=[entity_label] + list(cols), rows=_spec_rows, raw_rows=_raw_rows, sort_key=_sort_key, sort_dir=_sort_dir, format='wide', hide_null_applied=True)
        except Exception as e:
            logger.warning('matrix_builder TableSpec build failed (non-fatal): %s', e, exc_info=False)
            table_spec = None
        return {'rows': rows, 'cols': cols, 'data': data, 'markdown': markdown, 'entity_label': entity_label, 'truncated_from': truncated_from, 'table_spec': table_spec}
    except Exception as e:
        logger.warning('matrix_builder failed: %s', e, exc_info=False)
        return None
_HEADER_LABELS = frozenset({'COUNTY', 'County', 'ENTITY', 'Entity', 'STATE', 'State', 'CITY', 'City', 'ZIP', 'Zip', 'FIPS', 'Fips', 'Market', 'MARKET'})

def extract_table_entity_names(markdown: str) -> set[str]:
    names: set[str] = set()
    for line in markdown.split('\n'):
        line = line.strip()
        if not line.startswith('|'):
            continue
        cells = [c.strip() for c in line.split('|')]
        cells = [c for c in cells if c]
        if not cells:
            continue
        first = cells[0]
        if first == '---' or first.startswith('--'):
            continue
        names.add(first)
    names -= _HEADER_LABELS
    return names
_SEPARATOR_CELL_RE = _re.compile('^:?-{2,}:?$')

def _first_table_lines(markdown: str) -> list[str]:
    lines: list[str] = []
    for raw in markdown.split('\n'):
        line = raw.strip()
        if line.startswith('|'):
            lines.append(line)
        elif lines:
            break
    return lines

def count_table_data_rows(markdown: str) -> int:
    if not markdown:
        return 0
    lines = _first_table_lines(markdown)
    for idx, line in enumerate(lines):
        cells = [c.strip() for c in line.strip('|').split('|')]
        if cells and all((_SEPARATOR_CELL_RE.match(c) for c in cells)):
            return len(lines) - (idx + 1)
    return len(lines)
