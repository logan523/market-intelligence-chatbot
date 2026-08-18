from __future__ import annotations
from services.elasticsearch import es_service
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'no_vacant_filter_in_mls_dsl'

def _dsl_contains_vacant_filter(dsl: dict) -> bool:
    if not dsl:
        return False
    stripped = es_service.strip_vacant_filter(dsl)
    import json
    return json.dumps(stripped, sort_keys=True) != json.dumps(dsl, sort_keys=True)

def _validate(ctx: RenderContext) -> ValidationResult:
    if not ctx.dsl:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate', message='no dsl — skipping')
    if not _dsl_contains_vacant_filter(ctx.dsl):
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate')
    return ValidationResult(invariant_name=_NAME, passed=False, severity='mutate', message='DSL contains vacant=true clause (the stakeholder + a reviewer 5/26 directive)')

def _mutate(ctx: RenderContext, result: ValidationResult) -> None:
    ctx.dsl = es_service.strip_vacant_filter(ctx.dsl)
register(Invariant(name=_NAME, severity='mutate', order=5, description="Phase 45i strip_vacant_filter re-homed as invariant. Strips {'term': {'vacant': true}} from MLS DSL queries. Per the stakeholder + a reviewer 5/26: vacant is satellite-derived, incompatible with MLS aggregations.", validate=_validate, mutate=_mutate))
