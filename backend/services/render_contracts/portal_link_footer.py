from __future__ import annotations
from services.portal_link import build_portal_link, extract_portal_link_filters
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'verify_on_portal_link_present'
_LINE = '[View on Portal]({url})'

def _link_for(ctx: RenderContext) -> str | None:
    if ctx.dsl is None:
        return None
    try:
        return build_portal_link(extract_portal_link_filters(ctx.dsl))
    except Exception:
        return None

def _already_present(prose: str, url: str) -> bool:
    return url in (prose or '')

def _validate(ctx: RenderContext) -> ValidationResult:
    if not ctx.prose:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate', message='no prose — skipping')
    url = _link_for(ctx)
    if not url:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate', message='no single-county portal link applies to this query')
    if _already_present(ctx.prose, url):
        return ValidationResult(invariant_name=_NAME, passed=True, severity='mutate')
    return ValidationResult(invariant_name=_NAME, passed=False, severity='mutate', message='portal link resolvable but absent from the answer')

def _normalize_existing(prose: str, url: str) -> str:
    import re
    esc = re.escape(url)
    pattern = re.compile('(?:\\*\\*)?[A-Za-z][A-Za-z ]{2,30}(?:\\*\\*)?:\\s*(?:\\[[^\\]\\n]{1,60}\\]\\(' + esc + '\\)|<?' + esc + '>?)')
    return pattern.sub(f'[View on Portal]({url})', prose)

def _mutate(ctx: RenderContext, result: ValidationResult) -> None:
    url = _link_for(ctx)
    if not url:
        return
    if _already_present(ctx.prose, url):
        ctx.prose = _normalize_existing(ctx.prose or '', url)
        return
    ctx.prose = (ctx.prose or '').rstrip() + '\n\n' + _LINE.format(url=url)
register(Invariant(name=_NAME, severity='mutate', order=11, description="Guarantees a single '[View on Portal](url)' hyperlink when the query resolves to one county: appends it when absent, normalizes label-colon-URL variants when present. Measured 0/57 before the append existed; the prompt has said MANDATORY since April and that was not enough.", validate=_validate, mutate=_mutate))
