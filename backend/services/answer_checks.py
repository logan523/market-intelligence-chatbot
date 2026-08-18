from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Optional
from services.matrix_builder import count_table_data_rows

@dataclass
class Finding:
    check: str
    summary: str
    evidence: str = ''
    detail: dict = field(default_factory=dict)

    def __repr__(self) -> str:
        return f'<Finding {self.check}: {self.summary}>'

def _table_lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in (text or '').split('\n'):
        line = raw.strip()
        if line.startswith('|'):
            out.append(line)
        elif out:
            break
    return out

def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip('|').split('|')]

def _is_separator(cells: list[str]) -> bool:
    return bool(cells) and all((re.fullmatch(':?-{2,}:?', c or '') for c in cells if c != ''))

def _parse_table(text: str) -> tuple[list[str], list[list[str]]]:
    lines = _table_lines(text)
    if len(lines) < 2:
        return ([], [])
    header = _cells(lines[0])
    rows = [_cells(l) for l in lines[1:] if not _is_separator(_cells(l)) and (not l.lstrip('|').strip().startswith('*'))]
    return (header, rows)
_MONEY_RE = re.compile('-?\\$?\\s*([\\d,]+(?:\\.\\d+)?)')

def _num(cell: str) -> Optional[float]:
    if not cell or cell.strip() in ('—', '-', '–', 'n/a', 'N/A', ''):
        return None
    m = _MONEY_RE.search(cell.replace(',', ''))
    if not m:
        return None
    try:
        return float(m.group(1).replace(',', ''))
    except ValueError:
        return None

def _column(header: list[str], rows: list[list[str]], *keywords: str):
    idx = None
    for i, h in enumerate(header):
        hl = h.lower()
        if any((k in hl for k in keywords)):
            idx = i
            break
    if idx is None:
        return (None, [])
    vals = []
    for r in rows:
        if idx < len(r):
            v = _num(r[idx])
            if v is not None:
                vals.append((r, v))
    return (idx, vals)
_ALL_N_RE = re.compile('\\b(?:all|every|the full(?:\\s+list of)?|complete list of)\\s+([\\d,]{1,7})\\s+(?:\\w+\\s+){0,2}?(count(?:y|ies)|states?|zips?|listings?|parcels?|comps?|properties)\\b(?!\\s+(?:sale|transaction|record|listing|deed)s?\\b)', re.IGNORECASE)
_SHOWING_CLAUSE_RE = re.compile('\\bshow(?:ing|n)?\\s+(?:the\\s+)?(?:first|top|closest|nearest|best|most relevant)\\s+[\\d,]+|\\bshowing\\s+[\\d,]+\\s+of\\s+[\\d,]+|\\bhere are the (?:first|top|closest|nearest|best) [\\d,]+', re.IGNORECASE)

def check_prose_total_vs_table(question: str, text: str, metadata=None) -> list[Finding]:
    rows = count_table_data_rows(text or '')
    if rows <= 0:
        return []
    findings = []
    for m in _ALL_N_RE.finditer(text or ''):
        try:
            claimed = int(m.group(1).replace(',', ''))
        except ValueError:
            continue
        if claimed <= rows:
            continue
        if _SHOWING_CLAUSE_RE.search(text or ''):
            continue
        findings.append(Finding(check='prose_total_vs_table', summary=f"prose claims ALL {claimed} {m.group(2)} but the table renders {rows} rows, with no 'showing the first N' clause", evidence=m.group(0), detail={'claimed': claimed, 'rendered': rows}))
    return findings
_SUPERLATIVE_RE = re.compile('\\b(highest|lowest|cheapest|priciest|most expensive|least expensive|largest|smallest)[- ]?(?:priced|cost|value)?\\b[^.\\n]{0,80}?\\$\\s?([\\d,]+(?:\\.\\d+)?)', re.IGNORECASE)
_MAX_WORDS = ('highest', 'priciest', 'most expensive', 'largest')
_PER_ACRE_SUBJECT_RE = re.compile('per[- ]acre|/\\s?ac\\b|\\bppa\\b|\\$/ac', re.IGNORECASE)
_ACREAGE_SUBJECT_RE = re.compile('\\bacres?\\b', re.IGNORECASE)
_MAGNITUDE = {'k': 1000, 'm': 1000000, 'b': 1000000000}
_TRAILING_CONTEXT = 16

def check_superlative_matches_rows(question: str, text: str, metadata=None) -> list[Finding]:
    header, rows = _parse_table(text or '')
    if not header or not rows:
        return []
    price_i, price_vals = _column(header, rows, 'price')
    ppa_i, ppa_vals = _column(header, rows, 'ppa', '$/ac', 'per acre', '/acre')
    if price_i is not None and price_i == ppa_i:
        price_i, price_vals = (None, [])
    findings = []
    for m in _SUPERLATIVE_RE.finditer(text or ''):
        word = m.group(1).lower()
        tail = (text or '')[m.end():m.end() + _TRAILING_CONTEXT]
        phrase = m.group(0) + tail
        try:
            cited = float(m.group(2).replace(',', ''))
        except ValueError:
            continue
        if tail[:1].lower() in _MAGNITUDE:
            cited *= _MAGNITUDE[tail[:1].lower()]
        if _PER_ACRE_SUBJECT_RE.search(phrase):
            vals, col = (ppa_vals, 'per-acre')
        elif _ACREAGE_SUBJECT_RE.search(phrase):
            continue
        else:
            vals, col = (price_vals, 'price')
        if len(vals) < 2:
            continue
        lo = min((v for _, v in vals))
        hi = max((v for _, v in vals))
        wants_max = any((w in word for w in _MAX_WORDS))
        actual = hi if wants_max else lo
        if abs(cited - actual) < 0.01:
            continue
        findings.append(Finding(check='superlative_matches_rows', summary=f"prose calls ${cited:,.0f} the {word} shown, but the rendered rows {('peak at' if wants_max else 'bottom out at')} ${actual:,.0f}", evidence=m.group(0), detail={'cited': cited, 'actual': actual, 'direction': 'max' if wants_max else 'min'}))
    return findings
_BEST_REQUEST_RE = re.compile('\\b(?:top|best|fastest|quickest|leading|strongest)\\b', re.IGNORECASE)
_WORST_REQUEST_RE = re.compile('\\b(?:slowest|longest|worst|highest|most|greatest|biggest|descending)\\b', re.IGNORECASE)
_LOWER_IS_BETTER = {'dom': True, 'mos': True}

def check_ranking_direction(question: str, text: str, metadata=None) -> list[Finding]:
    q = question or ''
    wants_best = bool(_BEST_REQUEST_RE.search(q))
    wants_worst = bool(_WORST_REQUEST_RE.search(q))
    if wants_best == wants_worst:
        return []
    header, rows = _parse_table(text or '')
    if len(rows) < 2:
        return []
    for key, lower_better in _LOWER_IS_BETTER.items():
        idx, vals = _column(header, rows, key)
        if idx is None or len(vals) < 2:
            continue
        lo = min((v for _, v in vals))
        hi = max((v for _, v in vals))
        if abs(hi - lo) < 0.01:
            continue
        want = lo if wants_best == lower_better else hi
        other = hi if want == lo else lo
        first = vals[0][1]
        if abs(first - want) < 0.01:
            continue
        if abs(first - other) > 0.01:
            continue
        asked = 'slowest/highest' if wants_worst else 'top/best'
        return [Finding(check='ranking_direction', summary=f'question asks for the {asked} by {key.upper()} but the table leads with {first:g}, the OPPOSITE end of the {len(vals)} rows shown (expected {want:g})', evidence=' | '.join(vals[0][0])[:160], detail={'metric': key, 'first_row': first, 'expected': want, 'wants_worst': wants_worst})]
    return []
_FOLLOWUP_LEAK_RE = re.compile('^[\\s*_>#-]*(?:next step|next up|try this|suggested (?:next )?(?:step|question))\\s*[:*]', re.IGNORECASE | re.MULTILINE)
_USER_VOICE_RE = re.compile('\\bwhat if we\\b|\\bshow me the\\b.{0,60}\\?|\\bcan you show me\\b', re.IGNORECASE)

def check_followup_leak(question: str, text: str, metadata=None) -> list[Finding]:
    findings = []
    m = _FOLLOWUP_LEAK_RE.search(text or '')
    if m:
        tail = (text or '')[m.start():].lstrip('\n\r \t')
        line = tail.split('\n', 1)[0].strip()
        findings.append(Finding(check='followup_leak', summary='a suggested follow-up leaked into the answer body', evidence=line[:160], detail={'user_voice': bool(_USER_VOICE_RE.search(line))}))
    return findings

def check_ranking_direction_dsl(question: str, dsl: Optional[dict]) -> list[Finding]:
    if not isinstance(dsl, dict) or not question:
        return []
    try:
        import copy
        from services.elasticsearch import ElasticsearchService
    except Exception:
        return []
    before = copy.deepcopy(dsl)
    after = ElasticsearchService.repair_terms_order_direction(copy.deepcopy(dsl), question)
    if after == before:
        return []
    return [Finding(check='ranking_direction_dsl', summary='the ranking selected the WRONG END of a lower-is-better metric: the terms agg ordered descending on a best/top request, so Elasticsearch returned the worst N rather than the best N', evidence=str(_first_order(before))[:160], detail={'before': _first_order(before), 'after': _first_order(after)})]

def _first_order(dsl) -> Optional[dict]:
    if isinstance(dsl, dict):
        for key in ('terms', 'multi_terms', 'histogram', 'date_histogram'):
            body = dsl.get(key)
            if isinstance(body, dict) and isinstance(body.get('order'), dict):
                return body['order']
        for v in dsl.values():
            found = _first_order(v)
            if found:
                return found
    elif isinstance(dsl, list):
        for item in dsl:
            found = _first_order(item)
            if found:
                return found
    return None
_DEAD_END_RE = re.compile("\\bno\\s+\\w*\\s?counties\\s+match(?:ed)?\\b|\\bonce we required complete\\b|\\bno (?:data|results?) (?:available|found)\\b|\\bI'?d need to relax\\b|\\btry relaxing\\b", re.IGNORECASE)

def check_dead_end_with_artifact(question: str, text: str, metadata=None) -> list[Finding]:
    rows = count_table_data_rows(text or '')
    if rows <= 0:
        return []
    m = _DEAD_END_RE.search(text or '')
    if not m:
        return []
    return [Finding(check='dead_end_with_artifact', summary=f'answer reports an absence of results while rendering {rows} table rows', evidence=m.group(0), detail={'rendered': rows})]
ALL_CHECKS = (check_prose_total_vs_table, check_superlative_matches_rows, check_ranking_direction, check_followup_leak, check_dead_end_with_artifact)
ALL_DSL_CHECKS = (check_ranking_direction_dsl,)

def run_all_checks(question: str, text: str, metadata=None, dsl: Optional[dict]=None) -> list[Finding]:
    out: list[Finding] = []
    for fn in ALL_CHECKS:
        try:
            out.extend(fn(question, text, metadata) or [])
        except Exception:
            continue
    if dsl is not None:
        for dfn in ALL_DSL_CHECKS:
            try:
                out.extend(dfn(question, dsl) or [])
            except Exception:
                continue
    return out
