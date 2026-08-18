from __future__ import annotations
from services.banned_phrase_validator import replace as _bp_replace, scan as _bp_scan
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'no_jargon_in_prose'

def _validate(ctx: RenderContext) -> ValidationResult:
    if not ctx.prose:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate', message='no prose — skipping')
    findings = _bp_scan(ctx.prose)
    if not findings:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate')
    return ValidationResult(invariant_name=_NAME, passed=False, severity='mutate', message=f'banned phrases found: {[f.phrase for f in findings]}')

def _mutate(ctx: RenderContext, result: ValidationResult) -> None:
    ctx.prose = _bp_replace(ctx.prose)
register(Invariant(name=_NAME, severity='mutate', order=20, description="Phase 45h banned_phrase_validator re-homed as invariant. Strips internal jargon ('ES results', 'Elasticsearch', etc.) from user-facing prose so the bot doesn't leak implementation details.", validate=_validate, mutate=_mutate))
