from __future__ import annotations
import re
from typing import Iterable
from services.render_context import ChartSpec, RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'prose_numeric_claims_match_chart'
_TOLERANCE = {'percentage': 0.5, 'duration': 1.0, 'currency': 0.05, 'count': 0}
_UNIT_TO_KIND = {'%': 'percentage', '$': 'currency', 'day': 'duration', 'days': 'duration', 'd': 'duration', 'month': 'duration', 'months': 'duration'}

def _normalize_county(name: str) -> str:
    if ',' in name:
        name = name.split(',')[0]
    return name.strip().lower()

def _chart_county_to_value(chart: ChartSpec) -> dict[str, float]:
    out: dict[str, float] = {}
    for label, val in zip(chart.labels, chart.displayed_values):
        out[_normalize_county(label)] = val
    return out
_VALUE_UNIT_RE = re.compile('(?P<value>\\$?\\s*[\\d,]+(?:\\.\\d+)?)\\s*(?P<unit>%|\\$|days?|\\bd\\b|months?)')
_SEARCH_WINDOW_CHARS = 60
_COMPARATIVE_RE = re.compile('\\b(?:under|over|below|above|up\\s+to|at\\s+least|at\\s+most|less\\s+than|more\\s+than|fewer\\s+than|no\\s+more\\s+than|no\\s+fewer\\s+than|all|between|around|about|nearly|roughly|approximately|averag\\w*)\\b', re.IGNORECASE)
_COMPARATIVE_LOOKBACK_CHARS = 24

def _extract_prose_claims_for_county(prose: str, county_normalized: str) -> list[tuple[float, str, tuple[int, int]]]:
    out: list[tuple[float, str, tuple[int, int]]] = []
    county_pattern = re.compile('\\b' + re.escape(county_normalized) + '\\b', re.IGNORECASE)
    for county_match in county_pattern.finditer(prose):
        _cl_start = prose.rfind('\n', 0, county_match.start()) + 1
        if prose[_cl_start:county_match.start()].lstrip().startswith('|'):
            continue
        scan_start = county_match.end()
        scan_end = min(len(prose), scan_start + _SEARCH_WINDOW_CHARS)
        window = prose[scan_start:scan_end]
        for val_match in _VALUE_UNIT_RE.finditer(window):
            val_start_abs = scan_start + val_match.start('value')
            _ln_start = prose.rfind('\n', 0, val_start_abs) + 1
            if prose[_ln_start:val_start_abs].lstrip().startswith('|'):
                continue
            preceding = window[:val_match.start('value')]
            if _COMPARATIVE_RE.search(preceding[-_COMPARATIVE_LOOKBACK_CHARS:]):
                break
            raw_val = val_match.group('value').replace(',', '').replace('$', '').strip()
            try:
                value = float(raw_val)
            except ValueError:
                continue
            unit = val_match.group('unit').lower()
            val_end_abs = scan_start + val_match.end('value')
            out.append((value, unit, (val_start_abs, val_end_abs)))
            break
    return out

def _extract_prose_claims(prose: str, chart: ChartSpec) -> list[tuple[str, float, str, tuple[int, int]]]:
    out: list[tuple[str, float, str, tuple[int, int]]] = []
    for chart_label in chart.labels:
        county = _normalize_county(chart_label)
        for value, unit, span in _extract_prose_claims_for_county(prose, county):
            out.append((county, value, unit, span))
    return out

def _value_matches(prose_value: float, chart_value: float, metric_kind: str) -> bool:
    if metric_kind == 'currency':
        if chart_value == 0:
            return prose_value == 0
        return abs(prose_value - chart_value) / abs(chart_value) <= _TOLERANCE['currency']
    tol = _TOLERANCE.get(metric_kind, 0)
    return abs(prose_value - chart_value) <= tol

def _format_value(val: float, metric_kind: str, original_str: str) -> str:
    if '.' in original_str:
        decimals = len(original_str.split('.')[-1].rstrip('%$ '))
        return f'{val:.{decimals}f}'
    return f'{int(round(val)):,}' if val >= 1000 else f'{int(round(val))}'

def _find_mismatches(ctx: RenderContext) -> list[tuple[str, float, float, tuple[int, int], str]]:
    if not ctx.chart_specs or not ctx.prose:
        return []
    mismatches: list[tuple[str, float, float, tuple[int, int], str]] = []
    chart = ctx.chart_specs[0]
    claims = _extract_prose_claims(ctx.prose, chart)
    chart_map = _chart_county_to_value(chart)
    for county, prose_val, unit, span in claims:
        chart_val = chart_map.get(county)
        if chart_val is None:
            continue
        if _UNIT_TO_KIND.get(unit) != chart.metric_kind:
            continue
        if not _value_matches(prose_val, chart_val, chart.metric_kind):
            mismatches.append((county, prose_val, chart_val, span, chart.metric_kind))
    return mismatches

def _validate(ctx: RenderContext) -> ValidationResult:
    mismatches = _find_mismatches(ctx)
    if not mismatches:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate')
    detail = [f'{county}: prose={prose_val} chart={chart_val:.2f} ({kind})' for county, prose_val, chart_val, _, kind in mismatches[:5]]
    return ValidationResult(invariant_name=_NAME, passed=False, severity='mutate', message=f'prose-chart mismatches: {detail}')

def _mutate(ctx: RenderContext, result: ValidationResult) -> None:
    mismatches = _find_mismatches(ctx)
    if not mismatches:
        return
    new_prose = ctx.prose
    for county, prose_val, chart_val, (start, end), kind in sorted(mismatches, key=lambda x: x[3][0], reverse=True):
        original = new_prose[start:end]
        replacement = _format_value(chart_val, kind, original)
        new_prose = new_prose[:start] + replacement + new_prose[end:]
    ctx.prose = new_prose
register(Invariant(name=_NAME, severity='mutate', order=30, description="Bug D — every numeric claim about a county in the prose must match that county's bar in the chart (within metric-specific tolerance). Mutator rewrites mismatched values in place to match the chart.", validate=_validate, mutate=_mutate))
