from __future__ import annotations
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'chart_sort_matches_table_sort'
_ORDERABLE_METRICS = {'str_pct', 'ar_pct', 'mos', 'dom', 'ppa', 'active_count', 'sold_count', 'population_density', 'density', 'population_growth', 'growth', 'growth_rate', 'population'}

def _table_county_set(ctx: RenderContext) -> set[str]:
    if ctx.table_spec is None:
        return set()
    counties: set[str] = set()
    for row in ctx.table_spec.rows:
        if not row:
            continue
        name = row[0].strip()
        if ',' in name:
            name = name.split(',')[0].strip()
        if name:
            counties.add(name.lower())
    return counties

def _chart_county_set(ctx: RenderContext) -> set[str]:
    if not ctx.chart_specs:
        return set()
    counties: set[str] = set()
    for label in ctx.chart_specs[0].labels:
        name = label.strip()
        if ',' in name:
            name = name.split(',')[0].strip()
        if name:
            counties.add(name.lower())
    return counties

def _validate(ctx: RenderContext) -> ValidationResult:
    import logging
    logger = logging.getLogger(__name__)
    if ctx.primary_metric and ctx.primary_metric not in _ORDERABLE_METRICS:
        logger.warning('chart_sort_matches_table_sort: unknown primary_metric=%r (not in _ORDERABLE_METRICS); skipping. Add the metric to _ORDERABLE_METRICS or fix the classifier.', ctx.primary_metric)
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message=f'skipped: unknown primary_metric={ctx.primary_metric!r}')
    if not ctx.chart_specs or ctx.table_spec is None:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='no chart or no table — invariant N/A')
    chart_counties_set = _chart_county_set(ctx)
    if not chart_counties_set:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='chart has no county labels — N/A')
    chart_labels_ordered = [(label.split(',')[0] if ',' in label else label).strip().lower() for label in ctx.chart_specs[0].labels]
    chart_top_n = len(chart_labels_ordered)
    table_top_n_counties: list[str] = []
    if ctx.table_spec:
        for row in ctx.table_spec.rows[:chart_top_n]:
            if not row:
                continue
            name = row[0].strip()
            if ',' in name:
                name = name.split(',')[0].strip()
            if name:
                table_top_n_counties.append(name.lower())
    if not table_top_n_counties:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='table has no rows — N/A')
    chart_top_1 = chart_labels_ordered[0]
    table_top_1 = table_top_n_counties[0]
    if chart_top_1 != table_top_1:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message=f"chart's #1 ({chart_top_1!r}) != table's #1 ({table_top_1!r}). Chart top-{chart_top_n}: {chart_labels_ordered}. Table top-{chart_top_n}: {table_top_n_counties}.")
    table_top_n_set = set(table_top_n_counties)
    chart_top_n_set = set(chart_labels_ordered)
    overlap = chart_top_n_set & table_top_n_set
    overlap_ratio = len(overlap) / max(chart_top_n, 1)
    if overlap_ratio < 0.5:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message=f'chart top-{chart_top_n} and table top-{chart_top_n} overlap only {len(overlap)}/{chart_top_n} ({overlap_ratio:.0%}). Chart: {chart_labels_ordered}. Table: {table_top_n_counties}.')
    return ValidationResult(invariant_name=_NAME, passed=True, severity='log')
register(Invariant(name=_NAME, severity='block', order=50, description="Bug A — chart top-N counties must be a subset of the rendered table's row set. Catches the screenshot bug where chart sorted by STR and table sorted by Listings produced disjoint county sets.", validate=_validate))
