from __future__ import annotations
from typing import Iterable
from services.render_context import TableSpec
_PPA_MIDBAND_FORMATS = frozenset({'wide', 'narrow'})

def table_to_markdown(spec: TableSpec, *, hide_null: bool=False, skip_header: bool=False) -> str:
    if not spec.rows:
        return ''
    headers = list(spec.headers)
    rows = [list(row) for row in spec.rows]
    if hide_null and (not spec.hide_null_applied):
        headers, rows = _hide_universally_null_columns(headers, rows, pinned=_pinned_columns_for(spec.format))
    if not headers:
        if skip_header:
            return '\n'.join(('| ' + ' | '.join(row) + ' |' for row in rows))
        return ''
    lines: list[str] = []
    if not skip_header:
        lines.append('| ' + ' | '.join(headers) + ' |')
        lines.append('|' + '|'.join(['---'] * len(headers)) + '|')
    for row in rows:
        if len(row) < len(headers):
            row = row + [''] * (len(headers) - len(row))
        elif len(row) > len(headers):
            row = row[:len(headers)]
        lines.append('| ' + ' | '.join(row) + ' |')
    if not skip_header:
        for footnote in (_dedup_footnote(spec), _ppa_midband_footnote(spec, headers, rows)):
            if footnote:
                lines.append('')
                lines.append(footnote)
    return '\n'.join(lines)

def _dedup_footnote(spec: TableSpec) -> 'str | None':
    for row in spec.raw_rows or []:
        if not isinstance(row, dict):
            continue
        total = row.get('_dedup_collapsed_total')
        if isinstance(total, int) and total > 0:
            noun = 'listing' if total == 1 else 'listings'
            return f'*{total} duplicate {noun} collapsed — the same address, price, and acreage were shown once.*'
    return None

def _parse_numeric_cell(cell: str) -> 'float | None':
    if not cell:
        return None
    s = cell.strip()
    if not s or s in ('—', '-', '–', 'N/A', 'n/a'):
        return None
    s = s.lstrip('$').replace(',', '')
    try:
        return float(s)
    except ValueError:
        return None

def _ppa_midband_footnote(spec: TableSpec, headers: list[str], rows: list[list[str]]) -> 'str | None':
    if spec.format not in _PPA_MIDBAND_FORMATS or not headers or (not rows):
        return None
    try:
        from services.matrix_builder import _is_ppa_column, _PPA_MIDBAND_CAVEAT
        from services.ppa_validator import ABSURD_PPA_THRESHOLD_USD
    except Exception:
        return None
    ppa_idxs = [i for i, h in enumerate(headers) if _is_ppa_column(h)]
    if not ppa_idxs:
        return None
    for row in rows:
        for i in ppa_idxs:
            if i >= len(row):
                continue
            v = _parse_numeric_cell(row[i])
            if v is not None and v > ABSURD_PPA_THRESHOLD_USD:
                return _PPA_MIDBAND_CAVEAT
    return None
_PINNED_COLUMNS_BY_FORMAT: dict[str, tuple[str, ...]] = {'narrow': ('County',), 'wide': ('County', 'count'), 'property': ('Address', 'County', 'Link'), 'comp': ('Address', 'County', 'Link'), 'multi_band': ('County',)}

def _pinned_columns_for(format_: str) -> tuple[str, ...]:
    return _PINNED_COLUMNS_BY_FORMAT.get(format_, ())
_NULL_CELL_SENTINELS = ('—', '')

def _hide_universally_null_columns(headers: list[str], rows: list[list[str]], *, pinned: Iterable[str]=()) -> tuple[list[str], list[list[str]]]:
    if not rows:
        return (headers, rows)
    pinned_set = set(pinned)
    keep_idxs: list[int] = []
    for i, header in enumerate(headers):
        if header in pinned_set:
            keep_idxs.append(i)
            continue
        col_values = [row[i] if i < len(row) else '' for row in rows]
        if any((v not in _NULL_CELL_SENTINELS for v in col_values)):
            keep_idxs.append(i)
    if len(keep_idxs) == len(headers):
        return (headers, rows)
    new_headers = [headers[i] for i in keep_idxs]
    new_rows = [[row[i] if i < len(row) else '' for i in keep_idxs] for row in rows]
    return (new_headers, new_rows)
