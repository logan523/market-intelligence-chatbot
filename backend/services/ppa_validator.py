from __future__ import annotations
import logging
import re
from typing import NamedTuple
logger = logging.getLogger(__name__)
ABSURD_PPA_THRESHOLD_USD = 1000000
PPA_AGGREGATE_CELL_CAP_USD = 5000000
_PPA_PATTERN = re.compile('\\$\\s*([\\d,]+(?:\\.\\d+)?)\\s*([KMB])?\\s*(?:per\\s+acre|/\\s*acre|/acre|per-acre)', re.IGNORECASE)
_PPA_FORWARD_PATTERN = re.compile('(?:(?:median|average|mean)\\s+)?(?:price\\s+per\\s+acre|\\bppa\\b)[^:=\\n$]{0,80}?(?:[:=]|\\bof\\b|\\bis\\b|\\bat\\b)\\s*\\*{0,2}\\s*\\$\\s*([\\d,]+(?:\\.\\d+)?)\\s*([KMB])?', re.IGNORECASE)

def _parse_ppa_value(num_str: str, suffix: str | None) -> float | None:
    try:
        value = float(num_str.replace(',', ''))
    except ValueError:
        return None
    if suffix:
        scale = {'K': 1000, 'M': 1000000, 'B': 1000000000}.get(suffix.upper(), 1)
        value *= scale
    return value
_QUALIFIER_WORDS = ('outlier', 'outliers', 'skewed', 'skew', 'pulled up', 'pulled higher', 'pulled the mean', 'pulled the average', 'rolled up', 'rolled-up', 'sparse', 'few high-value', 'very large or expensive', 'rare high-value', 'high-value outlier', 'estate parcel', 'atypical', 'anomal', 'outsized', 'skews high', 'skews higher', 'median is the more reliable', 'median is more reliable', 'median is the more accurate', 'median is more accurate', 'median is the better', 'use the median', 'rely on the median', 'the median anchor', 'median anchor')
ABSURD_PPA_WARNING = '_Note: PPA values above $1M/acre often reflect rare high-value outliers in a sparse dataset; the median is typically the more reliable anchor for typical deal pricing._'

class PPAFinding(NamedTuple):
    value_usd: float
    text_snippet: str
    qualified: bool

def _is_qualified_nearby(text: str, match_start: int, match_end: int, radius: int=200) -> bool:
    window_start = max(0, match_start - radius)
    window_end = min(len(text), match_end + radius)
    window = text[window_start:window_end].lower()
    return any((qw in window for qw in _QUALIFIER_WORDS))

def find_absurd_ppa_values(response_text: str, threshold_usd: float=ABSURD_PPA_THRESHOLD_USD) -> list[PPAFinding]:
    if not response_text:
        return []
    findings: list[PPAFinding] = []
    seen_values: set[int] = set()
    for pattern in (_PPA_PATTERN, _PPA_FORWARD_PATTERN):
        for match in pattern.finditer(response_text):
            num_str = match.group(1)
            suffix = match.group(2) if match.lastindex and match.lastindex >= 2 else None
            value = _parse_ppa_value(num_str, suffix)
            if value is None or value < threshold_usd:
                continue
            value_key = int(round(value))
            if value_key in seen_values:
                continue
            seen_values.add(value_key)
            span = match.span()
            qualified = _is_qualified_nearby(response_text, span[0], span[1])
            snippet_start = max(0, span[0] - 50)
            snippet_end = min(len(response_text), span[1] + 50)
            snippet = response_text[snippet_start:snippet_end].strip()
            findings.append(PPAFinding(value_usd=value, text_snippet=snippet, qualified=qualified))
    return findings

def maybe_append_warning(response_text: str, threshold_usd: float=ABSURD_PPA_THRESHOLD_USD) -> tuple[str, list[PPAFinding]]:
    findings = find_absurd_ppa_values(response_text, threshold_usd)
    if not findings:
        return (response_text, findings)
    unqualified = [f for f in findings if not f.qualified]
    if not unqualified:
        logger.info('PPA validator: %d absurd values, all qualified by nearby text (no warning appended). Values: %s', len(findings), [f.value_usd for f in findings])
        return (response_text, findings)
    logger.warning('PPA validator: %d UNQUALIFIED absurd value(s) in response. Appending sanity warning. Values: %s', len(unqualified), [f.value_usd for f in unqualified])
    return (response_text + '\n\n' + ABSURD_PPA_WARNING, findings)
