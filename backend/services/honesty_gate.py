from __future__ import annotations
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional
from services.multi_turn_awareness import NO_DATA_DENIAL_PHRASES, find_no_data_denial
logger = logging.getLogger(__name__)
_PROXIMITY_WINDOW = 80

@dataclass(frozen=True)
class ContradictionRecord:
    county_name: str
    'The county name found near the denial phrase.'
    denial_phrase: str
    'The matched phrase from `NO_DATA_DENIAL_PHRASES`.'
    span_start: int
    'Character offset of the denial phrase in the response.'
    span_end: int
    'Character offset of the end of the offending sentence.'
    metrics_present: list[str] = field(default_factory=list)
    'Names of metrics found in truth set / derived for this county.'

@dataclass
class HonestyDriftReport:
    contradictions: list[ContradictionRecord]
    'One record per detected contradiction. Empty list = no drift.'
    corrected_response: str
    'The response with denial sentences neutralized. Equal to the\n    input when no drift detected.'
    appended_correction: str = ''
    'Optional bot-side correction text streamed to the user as a\n    follow-up token. Empty when no streamed correction needed.'

def _find_sentence_bounds(text: str, char_index: int) -> tuple[int, int]:
    boundaries = '.!?:\n;'
    start = 0
    for i in range(char_index - 1, -1, -1):
        if text[i] in boundaries:
            start = i + 1
            break
    end = len(text)
    for i in range(char_index, len(text)):
        if text[i] in '.!?\n':
            end = i + 1
            break
    return (start, end)

def _normalize_for_match(text: str) -> str:
    if not isinstance(text, str):
        return ''
    decomposed = unicodedata.normalize('NFD', text)
    no_marks = ''.join((c for c in decomposed if not unicodedata.combining(c)))
    return no_marks.lower()

def _normalize_county_name(name: str) -> str:
    if not isinstance(name, str):
        return ''
    decomposed = unicodedata.normalize('NFD', name)
    no_marks = ''.join((c for c in decomposed if not unicodedata.combining(c)))
    n = no_marks.lower().strip()
    n = re.sub(',\\s*[a-z]{2,}\\.?\\s*$', '', n)
    n = re.sub('\\s+county\\s*$', '', n)
    return n.strip()

def _county_name_in_window(text: str, phrase_index: int, county_names: list[str]) -> Optional[str]:
    text_lower = _normalize_for_match(text)
    n = len(text_lower)
    safe_index = min(phrase_index, n)
    forward_end = min(n, safe_index + _PROXIMITY_WINDOW)
    backward_start = max(0, safe_index - _PROXIMITY_WINDOW)
    forward_window = text_lower[safe_index:forward_end]
    backward_window = text_lower[backward_start:safe_index]

    def _candidates(cn: str) -> list[str]:
        out = []
        normalized = _normalize_county_name(cn)
        if normalized:
            out.append(normalized)
        plain = cn.lower()
        if plain and plain != normalized:
            out.append(plain)
        return out
    best_forward: tuple[int, str] | None = None
    for cn in county_names:
        for needle in _candidates(cn):
            offset = forward_window.find(needle)
            if offset < 0:
                continue
            if best_forward is None or offset < best_forward[0]:
                best_forward = (offset, cn)
            break
    if best_forward is not None:
        return best_forward[1]
    best_backward: tuple[int, str] | None = None
    for cn in county_names:
        for needle in _candidates(cn):
            offset = backward_window.rfind(needle)
            if offset < 0:
                continue
            distance = len(backward_window) - offset
            if best_backward is None or distance < best_backward[0]:
                best_backward = (distance, cn)
            break
    return best_backward[1] if best_backward else None

def _extract_truth_set_counties(truth_set) -> list[tuple[str, list[str]]]:
    if truth_set is None:
        return []
    counties_attr = getattr(truth_set, 'counties', None)
    if counties_attr is None and isinstance(truth_set, dict):
        counties_attr = truth_set.get('counties')
    if not counties_attr:
        return []
    out: list[tuple[str, list[str]]] = []
    for c in counties_attr:
        cn = getattr(c, 'county_name', None) or (c.get('county_name') if isinstance(c, dict) else None)
        metrics = getattr(c, 'metrics', None) or (c.get('metrics') if isinstance(c, dict) else None)
        if not cn or not metrics:
            continue
        metric_names = [m for m, v in metrics.items() if v is not None]
        if metric_names:
            out.append((cn, metric_names))
    return out

def _extract_derived_county_data(derived_metrics) -> list[tuple[str, list[str]]]:
    if not isinstance(derived_metrics, dict):
        return []
    out: list[tuple[str, list[str]]] = []
    for cn, metrics in derived_metrics.items():
        if not isinstance(cn, str) or not isinstance(metrics, dict):
            continue
        populated = [m for m, v in metrics.items() if v is not None]
        if populated:
            out.append((cn, populated))
    return out

def check_honesty_drift(prose: str, truth_set=None, derived_metrics: dict | None=None) -> HonestyDriftReport:
    if not isinstance(prose, str) or not prose:
        return HonestyDriftReport(contradictions=[], corrected_response=prose or '')
    counties_with_data = _extract_truth_set_counties(truth_set) + _extract_derived_county_data(derived_metrics)
    if not counties_with_data:
        return HonestyDriftReport(contradictions=[], corrected_response=prose)
    county_names_present = [cn for cn, _ in counties_with_data]
    county_metrics_lookup = {cn: metrics for cn, metrics in counties_with_data}
    contradictions: list[ContradictionRecord] = []
    lower = prose.lower()
    for phrase in NO_DATA_DENIAL_PHRASES:
        start = 0
        while True:
            idx = lower.find(phrase, start)
            if idx < 0:
                break
            nearby_county = _county_name_in_window(prose, idx, county_names_present)
            if nearby_county is not None:
                sent_start, sent_end = _find_sentence_bounds(prose, idx)
                contradictions.append(ContradictionRecord(county_name=nearby_county, denial_phrase=phrase, span_start=sent_start, span_end=sent_end, metrics_present=list(county_metrics_lookup.get(nearby_county, []))))
            start = idx + len(phrase)
    if not contradictions:
        return HonestyDriftReport(contradictions=[], corrected_response=prose)
    corrected = prose
    for rec in sorted(contradictions, key=lambda r: r.span_start, reverse=True):
        replacement = f'Here are the metrics for {rec.county_name}:'
        corrected = corrected[:rec.span_start] + replacement + corrected[rec.span_end:]
    return HonestyDriftReport(contradictions=contradictions, corrected_response=corrected, appended_correction='')
