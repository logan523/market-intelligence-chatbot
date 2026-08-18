from __future__ import annotations
import re
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'default_cta_query_renders_chart'
_CTA_PATTERNS = (re.compile('\\bcompare\\s+top\\s+(counties|markets|states)\\b', re.IGNORECASE), re.compile('\\btop\\s+counties\\s+by\\s+(price|str|dom|mos|ar)\\b', re.IGNORECASE), re.compile('\\bshow\\s+(?:me\\s+)?top\\s+(counties|markets)\\b', re.IGNORECASE), re.compile('\\bbest\\s+(counties|states|markets)\\s+for\\b', re.IGNORECASE))

def _is_cta_query(prompt: str) -> bool:
    if not prompt:
        return False
    return any((p.search(prompt) for p in _CTA_PATTERNS))

def _validate(ctx: RenderContext) -> ValidationResult:
    first_line = ctx.prose.split('\n', 1)[0] if ctx.prose else ''
    is_top_n = ctx.table_spec is not None and len(ctx.table_spec.rows) >= 5 and any(('County' in h or 'State' in h for h in ctx.table_spec.headers))
    looks_like_cta = _is_cta_query(first_line) or (is_top_n and any((metric in (ctx.primary_metric or '') for metric in ('ppa', 'str_pct', 'dom'))))
    if not looks_like_cta:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='not a CTA-shaped query — N/A')
    if not ctx.chart_specs:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message='CTA-shaped query produced no chart. Investigate chart_builder.py:163-200 gates (truth-set completeness, table_keys filter, bucket count).')
    return ValidationResult(invariant_name=_NAME, passed=True, severity='log')
register(Invariant(name=_NAME, severity='log', order=61, description="a reviewer #6a — default CTA queries ('Compare top counties by X') must render a chart. Observability for chart suppression regressions.", validate=_validate))
