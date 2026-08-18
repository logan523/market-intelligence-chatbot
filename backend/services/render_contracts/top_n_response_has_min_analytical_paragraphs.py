from __future__ import annotations
import re
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'top_n_response_has_min_analytical_paragraphs'
_MIN_PARAGRAPHS = 2
_MIN_SENTENCES_PER_PARA = 2
_NUMERIC_RE = re.compile('\\b\\d+(?:\\.\\d+)?[%$KM]?\\b')

def _count_table_rows(ctx: RenderContext) -> int:
    if ctx.table_spec is None:
        return 0
    return len(ctx.table_spec.rows)

def _extract_analytical_paragraphs(prose: str) -> list[str]:
    blocks = re.split('\\n\\s*\\n', prose)
    out: list[str] = []
    for block in blocks:
        block = block.strip()
        if not block:
            continue
        if block.startswith('|') or '| --- ' in block or '|---|' in block:
            continue
        if block.startswith('#'):
            continue
        if '\n' not in block and len(block) < 100:
            continue
        sentence_count = len(re.findall('[.!?](?:\\s|$)', block))
        has_numeric = bool(_NUMERIC_RE.search(block))
        if sentence_count >= _MIN_SENTENCES_PER_PARA and has_numeric:
            out.append(block)
    return out

def _validate(ctx: RenderContext) -> ValidationResult:
    row_count = _count_table_rows(ctx)
    if row_count < 3:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message=f'table has only {row_count} rows — analytical paragraph requirement N/A')
    if not ctx.prose:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message='no prose despite ≥3 table rows')
    paragraphs = _extract_analytical_paragraphs(ctx.prose)
    if len(paragraphs) < _MIN_PARAGRAPHS:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message=f'only {len(paragraphs)} analytical paragraph(s) (expected ≥{_MIN_PARAGRAPHS}) for top-N response with {row_count} table rows')
    return ValidationResult(invariant_name=_NAME, passed=True, severity='log')
register(Invariant(name=_NAME, severity='log', order=60, description="a reviewer #2 — top-N market comparison responses with ≥3 table rows must include ≥2 analytical paragraphs. Catches 'less analytical' regressions (Alabama case).", validate=_validate))
