from __future__ import annotations
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'table_contains_filter_metric_column'
_METRIC_TO_HEADER = {'str_pct': ('STR',), 'str': ('STR',), 'ar_pct': ('AR', 'absorption'), 'ar': ('AR', 'absorption'), 'mos': ('MoS', 'Months of supply', 'Months'), 'dom': ('DOM', 'Days on market'), 'ppa': ('PPA', 'price per acre', '$/ac'), 'active_count': ('Active', 'Listings'), 'sold_count': ('Sold',), 'density': ('Density',), 'population_density': ('Density',), 'growth': ('Growth',), 'population_growth': ('Growth',), 'growth_rate': ('Growth',), 'population': ('Population',)}

def _headers_from_prose(prose: str) -> list[str] | None:
    if not prose:
        return None
    for line in prose.splitlines():
        s = line.strip()
        if s.startswith('|') and s.endswith('|') and (s.count('|') >= 3):
            cells = [c.strip() for c in s.strip('|').split('|')]
            if all((set(c) <= set('-: ') for c in cells if c)):
                continue
            return cells
    return None

def _normalize_metric(name: str) -> str:
    name = name.lower().strip()
    for suffix in ('_pct', '_rate'):
        if name.endswith(suffix):
            return name[:-len(suffix)]
    for prefix in ('population_',):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name

def _validate(ctx: RenderContext) -> ValidationResult:
    if not ctx.primary_metric:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='no primary_metric — invariant N/A')
    if not ctx.classification.metrics_mentioned:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='no metrics mentioned — invariant N/A')
    if ctx.table_spec is not None:
        headers = list(ctx.table_spec.headers)
        source = 'table_spec'
    else:
        headers = _headers_from_prose(ctx.prose) or []
        source = 'prose'
    if not headers:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message=f'no table rendered, but the user mentioned filter metrics {ctx.classification.metrics_mentioned} — the answer cannot be checked against the constraint it claims to honour')
    headers_lower = [h.lower() for h in headers]
    missing: list[str] = []
    for metric in ctx.classification.metrics_mentioned:
        expected = _METRIC_TO_HEADER.get(metric)
        if not expected:
            normalized = _normalize_metric(metric)
            expected = _METRIC_TO_HEADER.get(normalized)
        if not expected:
            continue
        if not any((any((hint.lower() in header for hint in expected)) for header in headers_lower)):
            missing.append(metric)
    if missing:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message=f'table missing columns for filter metrics: {missing}. Table headers ({source}): {headers}. Metrics mentioned: {ctx.classification.metrics_mentioned}.')
    return ValidationResult(invariant_name=_NAME, passed=True, severity='log')
register(Invariant(name=_NAME, severity='block', order=51, description='Bug B — when the user mentions a filter metric (STR, AR, MoS, etc.), the rendered table must contain a column for that metric so the user can validate the response.', validate=_validate))
