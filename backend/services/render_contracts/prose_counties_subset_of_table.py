from __future__ import annotations
import re
from services.render_context import RenderContext, ValidationResult
from services.render_contracts import Invariant, register
_NAME = 'prose_counties_subset_of_table'
_STATE_CODES = {'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'FL', 'GA', 'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD', 'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ', 'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'WA', 'WV', 'WI', 'WY', 'DC'}
_TOP_CUES = ('highest', 'leads', 'tops', 'strongest', '#1', 'number one', 'best')
_BOTTOM_CUES = ('lowest', 'weakest', 'slowest', 'cheapest', 'worst')
_COUNTY_WORD = re.compile('\\b([A-Z][a-zA-Z]+(?:\\s[A-Z][a-zA-Z]+)?)\\s+County\\b')
_COUNTY_STATE = re.compile('\\b([A-Z][a-zA-Z]+(?:\\s[A-Z][a-zA-Z]+)?),\\s*([A-Z]{2})\\b')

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

def _table_top_county(ctx: RenderContext) -> str | None:
    if ctx.table_spec is None or not ctx.table_spec.rows:
        return None
    first = ctx.table_spec.rows[0]
    if not first:
        return None
    name = first[0].strip()
    if ',' in name:
        name = name.split(',')[0].strip()
    return name.lower() or None

def _prose_counties(prose: str) -> set[str]:
    found: set[str] = set()
    for m in _COUNTY_WORD.finditer(prose):
        found.add(m.group(1).strip().lower())
    for m in _COUNTY_STATE.finditer(prose):
        if m.group(2) in _STATE_CODES:
            found.add(m.group(1).strip().lower())
    return found

def _superlative_claims(prose: str) -> list[tuple[str, str]]:
    claims: list[tuple[str, str]] = []
    for sentence in re.split('(?<=[.!?])\\s+', prose):
        low = sentence.lower()
        has_top = any((cue in low for cue in _TOP_CUES))
        has_bottom = any((cue in low for cue in _BOTTOM_CUES))
        if not (has_top or has_bottom):
            continue
        counties = _prose_counties(sentence)
        if not counties:
            continue
        position = 'top' if has_top else 'bottom'
        for c in counties:
            claims.append((c, position))
    return claims

def _validate(ctx: RenderContext) -> ValidationResult:
    if ctx.table_spec is None or not ctx.table_spec.rows:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='no table — invariant N/A')
    prose = ctx.prose or ''
    if not prose.strip():
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='no prose — invariant N/A')
    table_counties = _table_county_set(ctx)
    if not table_counties:
        return ValidationResult(invariant_name=_NAME, passed=True, severity='log', message='table has no county names — N/A')
    prose_counties = _prose_counties(prose)
    off_table = sorted(prose_counties - table_counties)
    if off_table:
        return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message=f'prose names {len(off_table)} county(ies) absent from the table: {off_table}. Prose should narrate the same county set the table shows (B.7 pipeline sort feeds Sonnet the sorted buckets; a violation here means that alignment regressed). Table counties: {sorted(table_counties)}.')
    top_county = _table_top_county(ctx)
    for county, position in _superlative_claims(prose):
        if position == 'top' and top_county and (county != top_county):
            if county in table_counties:
                return ValidationResult(invariant_name=_NAME, passed=False, severity='log', message=f"prose claims {county!r} is the top/highest, but the table's #1 row is {top_county!r}. Superlative contradicts the rendered ranking (the 'Cass is the highest' class of bug).")
    return ValidationResult(invariant_name=_NAME, passed=True, severity='log')
register(Invariant(name=_NAME, severity='log', order=31, description="Phase 45k.B.7 — prose must narrate the same county set the table shows, and superlative claims ('highest', 'leads') must match the table's #1 row. Guards the B.7 pipeline-sort alignment against regression.", validate=_validate))
