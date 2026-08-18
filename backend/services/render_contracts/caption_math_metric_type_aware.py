from __future__ import annotations
import re
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'caption_math_metric_type_aware'
_SHARE_OF_TOTAL_PATTERNS = (re.compile('account[s]?\\s+for\\s+\\d+%', re.IGNORECASE), re.compile('share\\s+of\\s+(the\\s+)?total', re.IGNORECASE), re.compile('%\\s+of\\s+(the\\s+)?total\\s+across', re.IGNORECASE))
_ENTITY_DEFAULT = 'items'

def _caption_has_share_of_total(caption: str) -> bool:
    return any((p.search(caption) for p in _SHARE_OF_TOTAL_PATTERNS))

def _summary_caption_for_chart(chart, entity_label: str=_ENTITY_DEFAULT) -> str | None:
    values = list(chart.displayed_values or [])
    if not values:
        return None
    sorted_v = sorted(values)
    lo = sorted_v[0]
    hi = sorted_v[-1]
    mid = sorted_v[len(sorted_v) // 2]
    n = len(values)
    label = (chart.metric_label or 'Value').strip()
    if chart.metric_kind == 'percentage':
        bare = label.replace('(%)', '').strip()
        return f'Median {bare}: {mid:.1f}% across {n} {entity_label}; range {lo:.1f}–{hi:.1f}%.'
    if chart.metric_kind == 'currency':
        return f'Median {label}: ${mid:,.0f} across {n} {entity_label}; range ${lo:,.0f}–${hi:,.0f}.'
    if chart.metric_kind == 'duration':
        unit = 'days' if 'day' in label.lower() else 'months'
        bare = label.replace('(days)', '').replace('(months)', '').strip()
        return f'Median {bare}: {mid:.0f} {unit} across {n} {entity_label}; range {lo:.0f}–{hi:.0f} {unit}.'
    return None

def _validate(ctx: RenderContext) -> ValidationResult:
    if not ctx.chart_specs:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate', message='no charts — N/A')
    offenders: list[str] = []
    for i, chart in enumerate(ctx.chart_specs):
        if not chart.caption:
            continue
        if chart.metric_kind in ('count',):
            continue
        if _caption_has_share_of_total(chart.caption):
            offenders.append(f'chart[{i}] metric={chart.metric_kind} caption={chart.caption!r}')
    if offenders:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='mutate', message=f"caption uses 'share of total' phrasing on non-count metrics: {offenders}")
    return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate')

def _mutate(ctx: RenderContext, result: ValidationResult) -> None:
    if not ctx.chart_specs:
        return
    for chart in ctx.chart_specs:
        if not chart.caption:
            continue
        if chart.metric_kind == 'count':
            continue
        if not _caption_has_share_of_total(chart.caption):
            continue
        replacement = _summary_caption_for_chart(chart)
        if replacement:
            chart.caption = replacement
register(Invariant(name=_NAME, severity='mutate', order=52, description="Bug C — chart caption math must respect metric type. 'Share of total' phrasing is only meaningful for count metrics; suppress it for percentage/currency/duration.", validate=_validate, mutate=_mutate))
