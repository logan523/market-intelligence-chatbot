from __future__ import annotations
from services.filter_footer_enforcer import ensure_filters_footer
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'filters_applied_footer_matches_dsl'

def _validate(ctx: RenderContext) -> ValidationResult:
    if not ctx.prose or ctx.dsl is None:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate', message='no prose or dsl — skipping')
    expected = ensure_filters_footer(ctx.prose, ctx.dsl)
    if expected == ctx.prose:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate')
    return ValidationResult(invariant_name=_NAME, passed=False, severity='mutate', message='filter footer missing or stale')

def _mutate(ctx: RenderContext, result: ValidationResult) -> None:
    ctx.prose = ensure_filters_footer(ctx.prose, ctx.dsl)
register(Invariant(name=_NAME, severity='mutate', order=10, description="Phase 45i filter_footer_enforcer re-homed as invariant. Appends the canonical 'Filters applied: ...' footer if missing, so users can validate which filters fired.", validate=_validate, mutate=_mutate))
