from __future__ import annotations
import logging
import re
from typing import Iterable, Optional
logger = logging.getLogger(__name__)
_REFINEMENT_PATTERNS = ['\\bremove\\s+(?:any|those|the\\s+ones|them)\\b', '\\bdrop\\s+(?:any|those|the\\s+ones|them)\\b', '\\bexclude\\s+(?:any|those|the\\s+ones|them)\\b', '\\bfrom\\s+(?:those|these|the\\s+list|the\\s+prior|that\\s+list|the\\s+above)\\b', '\\bwhich\\s+of\\s+(?:those|these|them|the(?:se)?)\\b', '\\bjust\\s+the\\s+(?:ones|counties|states|cities)\\b', '\\bof\\s+(?:those|these)\\b', '\\bonly\\s+(?:those|these|the\\s+ones|them)\\b', "\\b(?:lets?|let's)\\s+(?:remove|drop|exclude|keep)\\b", '\\bkeep\\s+only\\b', '\\b(?:in|from)\\s+th(?:is|e)\\s+list\\b']
_REFINEMENT_RE = re.compile('|'.join(_REFINEMENT_PATTERNS), flags=re.IGNORECASE)
_INJECTED_DIRECTIVE_RE = re.compile('\\n\\s*\\n\\s*\\[.{20,}\\]\\s*$', re.DOTALL)

def strip_injected_directives(text: str) -> str:
    if not isinstance(text, str) or '[' not in text:
        return text
    prev = None
    out = text
    while prev != out:
        prev = out
        out = _INJECTED_DIRECTIVE_RE.sub('', out).rstrip()
    return out or text
_MAX_LOOKBACK = 2

def detect_refinement_intent(user_input: str) -> bool:
    if not isinstance(user_input, str) or not user_input.strip():
        return False
    return bool(_REFINEMENT_RE.search(user_input))

def extract_prior_entities(prior_text: str, *, state_filter: Optional[str]=None) -> list[str]:
    if not isinstance(prior_text, str) or not prior_text.strip():
        return []
    from services.fips_lookup import string_to_fips, _BY_NAME_STATELESS, _normalize_name
    from services.matrix_builder import extract_table_entity_names
    table_names = extract_table_entity_names(prior_text)
    if table_names:
        _COUNTY_HEADERS = {'county', 'counties'}
        _table_lines: list[list[str]] = []
        for line in prior_text.split('\n'):
            line = line.strip()
            if not line.startswith('|'):
                if _table_lines:
                    break
                continue
            _table_lines.append([c.strip() for c in line.split('|') if c.strip()])
        _header: Optional[str] = None
        for i, cells in enumerate(_table_lines):
            if cells and all((set(c) <= set('-: ') for c in cells)):
                if i > 0 and _table_lines[i - 1]:
                    _header = _table_lines[i - 1][0]
                break
        if _header is not None and _header.strip().lower() not in _COUNTY_HEADERS:
            logger.debug("refinement: first table's leading column is %r, not counties — not an anchor set", _header)
            candidates = []
        else:
            ordered: list[str] = []
            for cells in _table_lines:
                if not cells or cells[0] not in table_names:
                    continue
                if all((set(c) <= set('-: ') for c in cells)):
                    continue
                name = cells[0].split(',')[0].strip()
                name = re.sub('\\s+(?:County|Parish|Borough)$', '', name, flags=re.I)
                if name and name not in ordered:
                    ordered.append(name)
            candidates = ordered
    else:
        candidates = re.findall('\\b[A-Z][a-zA-Z]+(?:[\\s-][A-Z][a-zA-Z]+){0,3}\\b', prior_text)

    def _is_known_county(span: str, state: Optional[str]) -> bool:
        if state and string_to_fips(span, state_hint=state):
            return True
        norm = _normalize_name(span)
        return norm in _BY_NAME_STATELESS
    seen: set[str] = set()
    out: list[str] = []
    for cand in candidates:
        if cand in _NON_COUNTY_TOKENS:
            continue
        for span in _candidate_spans(cand):
            if _is_known_county(span, state_filter) and span not in seen:
                seen.add(span)
                out.append(span)
                break
    return out
_NON_COUNTY_TOKENS = frozenset({'County', 'State', 'Counties', 'States', 'Days', 'Months', 'Listings', 'Active', 'Sold', 'Year', 'Years', 'Land', 'Acres', 'Density', 'Population', 'Median', 'Average', 'Total', 'Recent', 'Want', 'Here', 'MoS', 'STR', 'AR', 'PPA', 'DOM', 'Phase', 'Note', 'NOTE', 'January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday', 'Metric', 'Value', 'Spread', 'Sample', 'Small', 'Large'})

def _candidate_spans(cand: str) -> Iterable[str]:
    parts = cand.split()
    for end in range(len(parts), 0, -1):
        for start in range(0, len(parts) - end + 1):
            yield ' '.join(parts[start:start + end])

def dsl_terms_filter_for(dsl: dict, field_names: tuple[str, ...]=('county_name', 'fips')) -> Optional[list[str]]:
    if not isinstance(dsl, dict):
        return None

    def _walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == 'terms' and isinstance(v, dict):
                    for f in field_names:
                        if f in v and isinstance(v[f], list):
                            return v[f]
                result = _walk(v)
                if result is not None:
                    return result
        elif isinstance(node, list):
            for v in node:
                result = _walk(v)
                if result is not None:
                    return result
        return None
    return _walk(dsl)

def dsl_anchors_to_entities(dsl: dict, prior_entities: list[str], *, min_overlap: int=1) -> bool:
    if not prior_entities:
        return True
    filter_values = dsl_terms_filter_for(dsl)
    if filter_values is None:
        return False
    prior_lower = {e.strip().lower() for e in prior_entities}
    filter_lower = {str(v).strip().lower() for v in filter_values}
    return len(prior_lower & filter_lower) >= min_overlap

def anchor_census_dsl_to_entities(dsl: dict, prior_entities: list[str]) -> tuple[dict, int]:
    if not isinstance(dsl, dict) or not prior_entities:
        return (dsl, 0)
    from services.fips_lookup import _BY_NAME_STATELESS, _normalize_name
    q = dsl.get('query')
    if not isinstance(q, dict):
        return (dsl, 0)
    bool_node = q.get('bool')
    if not isinstance(bool_node, dict):
        return (dsl, 0)
    filters = bool_node.get('filter')
    if not isinstance(filters, list):
        return (dsl, 0)
    lo = hi = None
    range_idx = None
    for i, clause in enumerate(filters):
        if not isinstance(clause, dict):
            continue
        rng = clause.get('range')
        if isinstance(rng, dict) and 'fips' in rng and isinstance(rng['fips'], dict):
            bounds = rng['fips']
            lo = bounds.get('gte', bounds.get('gt'))
            hi = bounds.get('lt', bounds.get('lte'))
            range_idx = i
            break
    if range_idx is None or lo is None or hi is None:
        return (dsl, 0)
    try:
        lo_i, hi_i = (int(lo), int(hi))
    except (TypeError, ValueError):
        return (dsl, 0)
    if hi_i - lo_i > 1000:
        logger.info('refinement: census range %d-%d spans more than one state — refusing to anchor a bare county name across states', lo_i, hi_i)
        return (dsl, 0)
    emit_str = isinstance(lo, str) or isinstance(hi, str)
    resolved: list = []
    seen: set[int] = set()
    for name in prior_entities:
        for code in _BY_NAME_STATELESS.get(_normalize_name(name), ()):
            try:
                code_i = int(code)
            except (TypeError, ValueError):
                continue
            if lo_i <= code_i < hi_i and code_i not in seen:
                seen.add(code_i)
                resolved.append(f'{code_i:05d}' if emit_str else code_i)
    if not resolved:
        return (dsl, 0)
    import copy
    out = copy.deepcopy(dsl)
    out['query']['bool']['filter'][range_idx] = {'terms': {'fips': resolved}}
    aggs = out.get('aggs')
    if isinstance(aggs, dict):
        for agg in aggs.values():
            if isinstance(agg, dict) and isinstance(agg.get('terms'), dict):
                t = agg['terms']
                if t.get('field') == 'fips':
                    t['size'] = max(int(t.get('size') or 0), len(resolved))
    logger.info('refinement: census DSL deterministically anchored to %d of %d prior counties (state fips range %d-%d)', len(resolved), len(prior_entities), lo_i, hi_i)
    return (out, len(resolved))

def prior_turn_is_a_listings_table(prior_text: str) -> bool:
    if not isinstance(prior_text, str) or not prior_text:
        return False
    from services.table_renderer import _PROPERTY_HEADERS
    for line in prior_text.split('\n'):
        line = line.strip()
        if not line.startswith('|'):
            continue
        cells = [c.strip() for c in line.split('|') if c.strip()]
        if not cells:
            continue
        return cells[0] == _PROPERTY_HEADERS[0]
    return False

def validate_refinement(user_input: str, conversation_history: list[dict], new_dsl: dict) -> tuple[bool, Optional[str]]:
    if not detect_refinement_intent(strip_injected_directives(user_input)):
        return (True, None)
    prior_assistant_text = None
    _most_recent_assistant = None
    _seen_assistant = 0
    for turn in reversed(conversation_history):
        if turn.get('role') != 'assistant':
            continue
        content = turn.get('content') or ''
        if _most_recent_assistant is None:
            _most_recent_assistant = content
        _seen_assistant += 1
        if any((ln.strip().startswith('|') for ln in content.split('\n'))):
            prior_assistant_text = content
            break
        if _seen_assistant >= _MAX_LOOKBACK:
            break
    if prior_assistant_text is None:
        prior_assistant_text = _most_recent_assistant
    if not prior_assistant_text:
        return (True, None)
    if prior_turn_is_a_listings_table(prior_assistant_text):
        logger.debug('refinement check: prior turn was a listings table — its County column is incidental, not an anchor set; skipping')
        return (True, None)
    prior_entities = extract_prior_entities(prior_assistant_text)
    if len(prior_entities) < 2:
        logger.debug('refinement check: only %d prior entities found; skipping', len(prior_entities))
        return (True, None)
    if dsl_anchors_to_entities(new_dsl, prior_entities):
        return (True, None)
    entity_list_str = ', '.join((f'"{e}"' for e in prior_entities[:20]))
    directive = f"ENTITY-ANCHORING RULE VIOLATED. The user's message is a refinement of the prior assistant turn, which listed these entities: {entity_list_str}. You generated a DSL that does NOT include these entities as a `terms` filter, so it would query a fresh result set instead of refining the prior list. Re-generate with a `terms` filter on `county_name` (or `fips`) containing the prior entities: {entity_list_str}. See the MANDATORY ENTITY-ANCHORING RULE section of the system prompt — that rule was violated and is now being enforced deterministically."
    return (False, directive)
