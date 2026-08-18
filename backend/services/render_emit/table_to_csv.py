from __future__ import annotations
import logging
from typing import Any, Optional
from services.cell_formatters import csv_currency, csv_number, csv_pct, csv_str, MISSING_CELL
from services.narrow_table_header import LISTINGS_COLUMN_LABEL
from services.render_context import TableSpec
logger = logging.getLogger(__name__)
_HEADER_TO_RAW: dict[str, dict[str, tuple[str, str]]] = {'narrow': {'County': ('county_name', 'str'), 'Density': ('density', 'number_1'), '10yr Growth': ('growth', 'pct'), 'STR (%)': ('str_pct', 'pct'), 'AR (%)': ('ar_pct', 'pct'), 'MoS (months)': ('mos', 'number_1'), 'DOM': ('dom', 'number_0'), 'Median PPA': ('ppa', 'currency'), 'Median Price': ('price', 'currency'), 'Listings': ('listings', 'number_0')}, 'wide': {'County': ('county_name', 'str'), LISTINGS_COLUMN_LABEL: ('count', 'number_0'), 'DOM (days)': ('dom', 'number_0'), 'MoS (months)': ('mos', 'number_1'), 'STR (%)': ('str_pct', 'pct'), 'AR (%)': ('ar_pct', 'pct'), 'PPA ($/ac)': ('ppa', 'currency'), 'Price ($)': ('price', 'currency'), 'Sold (n)': ('sold', 'number_0'), 'Active (n)': ('active', 'number_0')}, 'property': {'Address': ('address', 'str'), 'County': ('county_name', 'str'), 'Acres': ('acres', 'number_1'), 'Price': ('price', 'currency'), 'PPA': ('ppa', 'currency'), 'DOM': ('dom', 'number_0'), 'Link': ('mc_url', 'str')}, 'comp': {'Address': ('address', 'str'), 'County': ('county_name', 'str'), 'Distance': ('distance', 'str'), 'Sale Date': ('sale_date', 'str'), 'Acres': ('acres', 'number_1'), 'Price': ('price', 'currency'), '$/Acre': ('ppa', 'currency'), 'Link': ('mc_url', 'str')}, 'multi_band': {}}

def _format_cell(value: Any, formatter_kind: str) -> str:
    if formatter_kind == 'str':
        return csv_str(value)
    if formatter_kind == 'currency':
        return csv_currency(value)
    if formatter_kind == 'pct':
        return csv_pct(value)
    if formatter_kind == 'number_0':
        return csv_number(value, decimals=0)
    if formatter_kind == 'number_1':
        return csv_number(value, decimals=1)
    return csv_str(value)
_CSV_NULL_SENTINELS = (MISSING_CELL, '')

def _csv_pinned_columns_for(format_: str) -> tuple[str, ...]:
    return {'narrow': ('County',), 'wide': ('County', LISTINGS_COLUMN_LABEL), 'property': ('Address', 'County', 'Link'), 'comp': ('Address', 'County', 'Link'), 'multi_band': ('County',)}.get(format_, ())

def _hide_universally_null_csv(headers: list[str], rows: list[list[str]], pinned: tuple[str, ...]) -> tuple[list[str], list[list[str]]]:
    if not rows:
        return (headers, rows)
    pinned_set = set(pinned)
    keep_idxs: list[int] = []
    for i, header in enumerate(headers):
        if header in pinned_set:
            keep_idxs.append(i)
            continue
        col_values = [r[i] if i < len(r) else '' for r in rows]
        if any((v not in _CSV_NULL_SENTINELS for v in col_values)):
            keep_idxs.append(i)
    if len(keep_idxs) == len(headers):
        return (headers, rows)
    new_headers = [headers[i] for i in keep_idxs]
    new_rows = [[r[i] if i < len(r) else '' for i in keep_idxs] for r in rows]
    return (new_headers, new_rows)

def table_to_csv(spec: TableSpec, *, hide_null: bool=False) -> list[list[str]]:
    headers = list(spec.headers)
    if not spec.rows:
        return [headers]
    if not spec.raw_rows or len(spec.raw_rows) != len(spec.rows):
        logger.warning('table_to_csv: spec.raw_rows is empty or length-mismatched (rows=%d, raw_rows=%d). Falling back to markdown-formatted spec.rows — CSV will contain $/%% symbols instead of plain numbers. Renderer must populate raw_rows for proper CSV (Phase 45k.B.2+ typed renderers do this; legacy shim does not).', len(spec.rows), len(spec.raw_rows) if spec.raw_rows else 0)
        return [headers] + [list(row) for row in spec.rows]
    fmt_map = _HEADER_TO_RAW.get(spec.format, {})
    out: list[list[str]] = [headers]
    for raw_row in spec.raw_rows:
        cells: list[str] = []
        for header in headers:
            field_spec = fmt_map.get(header)
            if field_spec is None:
                idx = headers.index(header)
                row_idx = spec.raw_rows.index(raw_row)
                if row_idx < len(spec.rows) and idx < len(spec.rows[row_idx]):
                    cells.append(spec.rows[row_idx][idx])
                else:
                    cells.append(MISSING_CELL)
                continue
            raw_field, formatter_kind = field_spec
            value = raw_row.get(raw_field)
            cells.append(_format_cell(value, formatter_kind))
        out.append(cells)
    if hide_null and (not getattr(spec, 'hide_null_applied', False)):
        pinned = _csv_pinned_columns_for(spec.format)
        new_headers, new_data_rows = _hide_universally_null_csv(list(out[0]), list(out[1:]), pinned)
        out = [new_headers] + new_data_rows
    return out
