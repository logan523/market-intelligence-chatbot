from __future__ import annotations
import logging
import re
from typing import NamedTuple, Optional
logger = logging.getLogger(__name__)
_METRIC_TO_HEADER_LABELS: dict[str, list[str]] = {'dom': ['DOM (days)', 'DOM'], 'mos': ['MoS (months)', 'MoS'], 'str_pct': ['STR (%)', 'STR'], 'ar_pct': ['AR (%)', 'AR'], 'ppa': ['Median PPA', 'PPA ($/ac)', 'PPA'], 'price': ['Median Price', 'Price ($)', 'Price'], 'density': ['Density'], 'growth': ['10yr Growth'], 'listings': ['Listings', 'Parcels', 'count'], 'sold_count': ['Sold (n)', 'Sold'], 'active_count': ['Active (n)', 'Active']}
_METRIC_UNIT: dict[str, dict] = {'dom': {'suffix': ' days', 'decimals': 0}, 'mos': {'suffix': ' months', 'decimals': 1}, 'str_pct': {'suffix': '%', 'decimals': 1}, 'ar_pct': {'suffix': '%', 'decimals': 1}, 'ppa': {'prefix': '$', 'suffix': '/acre', 'decimals': 0}, 'price': {'prefix': '$', 'suffix': '', 'decimals': 0}, 'density': {'suffix': '/sq mi', 'decimals': 1}, 'growth': {'suffix': '%', 'decimals': 1}, 'listings': {'suffix': ' listings', 'decimals': 0}, 'sold_count': {'suffix': ' sold', 'decimals': 0}, 'active_count': {'suffix': ' active', 'decimals': 0}}
_METRIC_LABEL: dict[str, str] = {'dom': 'days on market (DOM)', 'mos': 'months of supply (MoS)', 'str_pct': 'sell-through rate (STR)', 'ar_pct': 'absorption rate (AR)', 'ppa': 'median price per acre', 'price': 'median price', 'density': 'population density', 'growth': '10-year population growth', 'listings': 'listing volume', 'sold_count': 'sold volume', 'active_count': 'active listings'}

def _direction_phrase(direction: str, metric: str) -> str:
    if direction == 'asc':
        if metric == 'dom':
            return 'lower is faster (fastest = lowest DOM)'
        if metric == 'mos':
            return 'lower is better (tighter supply = lower MoS)'
        return 'lower is better'
    return 'higher is better'

def _fmt_value(value: float, metric: str) -> str:
    spec = _METRIC_UNIT.get(metric, {'suffix': '', 'decimals': 1})
    decimals = spec.get('decimals', 1)
    prefix = spec.get('prefix', '')
    suffix = spec.get('suffix', '')
    if decimals == 0:
        num = f'{int(round(value)):,}'
    else:
        num = f'{value:,.{decimals}f}'
    return f'{prefix}{num}{suffix}'

def _coerce_cell_number(cell: str) -> Optional[float]:
    if cell is None:
        return None
    s = cell.strip().strip('*').strip()
    if not s or s in ('—', '-', '–', 'N/A', 'n/a'):
        return None
    m = re.search('-?\\d[\\d,]*\\.?\\d*', s)
    if not m:
        return None
    token = m.group(0).replace(',', '')
    try:
        return float(token)
    except (TypeError, ValueError):
        return None

def _split_row(line: str) -> Optional[list[str]]:
    line = line.strip()
    if not line.startswith('|'):
        return None
    parts = [c.strip() for c in line.split('|')]
    return [c for c in parts]

def _extract_from_markdown(table_markdown: str, metric: str) -> Optional[list[tuple[str, float]]]:
    if not table_markdown or not isinstance(table_markdown, str):
        return None
    header_cells: Optional[list[str]] = None
    metric_col: Optional[int] = None
    entity_col = 0
    pairs: list[tuple[str, float]] = []
    labels = _METRIC_TO_HEADER_LABELS.get(metric, [])
    if not labels:
        return None
    labels_lc = [lab.lower() for lab in labels]
    for raw in table_markdown.split('\n'):
        cells = _split_row(raw)
        if cells is None:
            continue
        inner = cells[1:-1] if len(cells) >= 2 and cells[0] == '' and (cells[-1] == '') else [c for c in cells if c != '']
        if not inner:
            continue
        first = inner[0]
        if first.startswith('--') or set(first) <= {'-', ':'}:
            continue
        if header_cells is None:
            header_cells = inner
            for idx, h in enumerate(inner):
                hl = h.strip().lower()
                if hl in labels_lc:
                    metric_col = idx
                    break
            if metric_col is None:
                return None
            continue
        if metric_col is None or metric_col >= len(inner):
            continue
        entity = inner[entity_col].strip()
        if not entity:
            continue
        val = _coerce_cell_number(inner[metric_col])
        if val is None:
            continue
        pairs.append((entity, val))
    return pairs if pairs else None

def _extract_from_matrix(results, classification, index_context, metric: str) -> Optional[list[tuple[str, float]]]:
    try:
        from services.matrix_builder import build_comparison_matrix
        from services.narrow_table_header import normalize_metric_token
    except Exception:
        return None
    try:
        matrix = build_comparison_matrix(results, primary_metric=metric)
    except Exception:
        return None
    if not matrix:
        return None
    rows = matrix.get('rows') or []
    cols = matrix.get('cols') or []
    data = matrix.get('data') or []
    if not rows or not cols or (not data):
        return None
    labels_lc = [lab.lower() for lab in _METRIC_TO_HEADER_LABELS.get(metric, [])]
    metric_col: Optional[int] = None
    for idx, c in enumerate(cols):
        if str(c).strip().lower() in labels_lc:
            metric_col = idx
            break
    if metric_col is None:
        return None
    pairs: list[tuple[str, float]] = []
    for name, row in zip(rows, data):
        if metric_col >= len(row):
            continue
        v = row[metric_col]
        if v is None or not isinstance(v, (int, float)):
            continue
        pairs.append((str(name).strip(), float(v)))
    return pairs if pairs else None

class _LeaderStats(NamedTuple):
    metric: str
    metric_label: str
    direction: str
    dir_phrase: str
    best_entity: str
    best_str: str
    worst_entity: str
    worst_str: str
    n: int

def _compute_leaders(results, classification, index_context: Optional[str]=None, table_markdown: Optional[str]=None, direction: Optional[str]=None) -> Optional[_LeaderStats]:
    try:
        from services.pipeline import _derive_primary_metric_from_classification
        primary_metric = _derive_primary_metric_from_classification(classification)
        if not primary_metric:
            return None
        from services.narrow_table_header import normalize_metric_token, sort_direction_for
        metric = normalize_metric_token(primary_metric)
        if not metric:
            return None
        direction = direction or sort_direction_for(metric)
        if direction is None:
            return None
        pairs = _extract_from_markdown(table_markdown, metric)
        if not pairs:
            if table_markdown and table_markdown.strip():
                return None
            pairs = _extract_from_matrix(results, classification, index_context, metric)
        if not pairs or len(pairs) < 2:
            return None
        if direction == 'asc':
            best_entity, best_val = min(pairs, key=lambda p: p[1])
            worst_entity, worst_val = max(pairs, key=lambda p: p[1])
        else:
            best_entity, best_val = max(pairs, key=lambda p: p[1])
            worst_entity, worst_val = min(pairs, key=lambda p: p[1])
        return _LeaderStats(metric=metric, metric_label=_METRIC_LABEL.get(metric, metric), direction=direction, dir_phrase=_direction_phrase(direction, metric), best_entity=best_entity, best_str=_fmt_value(best_val, metric), worst_entity=worst_entity, worst_str=_fmt_value(worst_val, metric), n=len(pairs))
    except Exception as e:
        logger.warning('_compute_leaders failed (non-fatal): %s', e, exc_info=False)
        return None

def leaders_line(results, classification, index_context: Optional[str]=None, table_markdown: Optional[str]=None) -> Optional[str]:
    lead = _compute_leaders(results, classification, index_context, table_markdown)
    if lead is None:
        return None
    return f'LEADERS (use these EXACT names + values for any fastest/slowest/highest/lowest/best/worst/most/least claim; do NOT compute your own ranking and do NOT name any entity that is not in this line or the shown table): for {lead.metric_label}, {lead.dir_phrase}. Best = {lead.best_entity} ({lead.best_str}); worst of the {lead.n} shown = {lead.worst_entity} ({lead.worst_str}).'

def leaders_prose(results, classification, index_context: Optional[str]=None, table_markdown: Optional[str]=None, direction: Optional[str]=None) -> Optional[str]:
    lead = _compute_leaders(results, classification, index_context, table_markdown, direction)
    if lead is None:
        return None
    return f'{lead.best_entity} leads on {lead.metric_label} ({lead.best_str}); {lead.worst_entity} trails ({lead.worst_str}).'
_SUPERLATIVE_METRIC_PRIORITY: tuple[str, ...] = ('listings', 'dom', 'ppa')

def _metric_leader_clause(table_markdown: str, metric: str, n_total_rows: int) -> Optional[str]:
    from services.narrow_table_header import sort_direction_for
    direction = sort_direction_for(metric)
    if direction is None:
        return None
    pairs = _extract_from_markdown(table_markdown, metric)
    if not pairs or len(pairs) < 2:
        return None
    if direction == 'asc':
        best_val = min((v for _, v in pairs))
    else:
        best_val = max((v for _, v in pairs))
    tied = [e for e, v in pairs if v == best_val]
    label = _METRIC_LABEL.get(metric, metric)
    value_str = _fmt_value(best_val, metric)
    if len(pairs) < n_total_rows:
        value_str = f'{value_str}, {len(pairs)} of {n_total_rows} reporting'
    if len(tied) == 1:
        return f'{tied[0]} leads on {label} ({value_str})'
    if len(tied) == 2:
        return f'{tied[0]} and {tied[1]} tie on {label} ({value_str})'
    return f'{tied[0]}, {tied[1]} and {len(tied) - 2} more tie on {label} ({value_str})'

def multi_metric_leaders_prose(table_markdown: Optional[str], metrics: Optional[tuple[str, ...]]=None, max_metrics: int=2) -> Optional[str]:
    if not table_markdown or not isinstance(table_markdown, str):
        return None
    try:
        from services.matrix_builder import count_table_data_rows
        n_total = count_table_data_rows(table_markdown)
    except Exception:
        n_total = 0
    if n_total < 2:
        return None
    candidates = metrics or _SUPERLATIVE_METRIC_PRIORITY
    clauses: list[str] = []
    for metric in candidates:
        if len(clauses) >= max(1, max_metrics):
            break
        try:
            clause = _metric_leader_clause(table_markdown, metric, n_total)
        except Exception as e:
            logger.warning('multi_metric_leaders_prose: metric %s failed (non-fatal): %s', metric, e)
            clause = None
        if clause:
            clauses.append(clause)
    if not clauses:
        return None
    return 'Among the counties shown, ' + '; '.join(clauses) + '.'
