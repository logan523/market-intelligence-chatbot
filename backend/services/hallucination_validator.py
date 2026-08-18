from __future__ import annotations
import logging
import re
from dataclasses import dataclass
from typing import Any
logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class Violation:
    severity: str
    county: str
    metric: str
    claimed: float
    actual: float | None
    delta_pct: float | None
    note: str = ''

    def as_dict(self) -> dict[str, Any]:
        return {'severity': self.severity, 'county': self.county, 'metric': self.metric, 'claimed': self.claimed, 'actual': self.actual, 'delta_pct': self.delta_pct, 'note': self.note}

def _safe_num(v: Any) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, dict):
        if 'value' in v and isinstance(v['value'], (int, float)):
            return float(v['value'])
        if 'values' in v and isinstance(v['values'], dict):
            if '50.0' in v['values'] and isinstance(v['values']['50.0'], (int, float)):
                return float(v['values']['50.0'])
        if 'doc_count' in v and isinstance(v['doc_count'], (int, float)):
            return float(v['doc_count'])
    return None

def _bucket_label(bucket: dict) -> str | None:
    if bucket.get('state_rollup'):
        return None
    name = bucket.get('county_name')
    if isinstance(name, str) and name and (not name.startswith('FIPS ')):
        return name
    raw = bucket.get('key')
    if raw is not None:
        return str(raw)
    return None

def _walk_buckets(node: Any, out: list[dict]) -> None:
    if isinstance(node, dict):
        if 'buckets' in node and isinstance(node['buckets'], list):
            for b in node['buckets']:
                if isinstance(b, dict):
                    out.append(b)
                    _walk_buckets(b, out)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _walk_buckets(v, out)
    elif isinstance(node, list):
        for item in node:
            _walk_buckets(item, out)

def build_truth_table(es_results: dict | None, derived_metrics: dict | None=None) -> dict[str, dict[str, float]]:
    truth: dict[str, dict[str, float]] = {}
    if not isinstance(es_results, dict):
        return truth
    if es_results.get('_cross_index'):
        for key in ('census_results', 'market_results'):
            sub = es_results.get(key)
            if isinstance(sub, dict):
                _populate_truth_from_payload(sub, truth)
    else:
        _populate_truth_from_payload(es_results, truth)
    if isinstance(derived_metrics, dict):
        by_county = derived_metrics.get('by_county')
        if isinstance(by_county, dict):
            fips_to_label: dict[str, str] = {}
            for label, metrics in truth.items():
                if '_fips' in metrics:
                    fips_to_label[str(int(metrics['_fips']))] = label
                    fips_to_label[str(int(metrics['_fips'])).zfill(5)] = label
            for fips_key, vals in by_county.items():
                if not isinstance(vals, dict):
                    continue
                label = fips_to_label.get(str(fips_key)) or fips_to_label.get(str(fips_key).zfill(5))
                if label is None:
                    continue
                for metric_key in ('mos', 'str', 'ar', 'dom', 'ppa', 'price'):
                    if metric_key in vals and isinstance(vals[metric_key], (int, float)):
                        truth[label][metric_key] = float(vals[metric_key])
    for label in list(truth.keys()):
        truth[label].pop('_fips', None)
    return truth

def _populate_truth_from_payload(payload: dict, truth: dict[str, dict[str, float]]) -> None:
    aggs = payload.get('aggregations') or {}
    buckets: list[dict] = []
    _walk_buckets(aggs, buckets)
    for b in buckets:
        label = _bucket_label(b)
        if label is None:
            continue
        row = truth.setdefault(label, {})
        if 'key' in b and isinstance(b['key'], (int, float, str)):
            try:
                row['_fips'] = float(int(str(b['key'])))
            except (ValueError, TypeError):
                pass
        comp = b.get('_computed')
        if isinstance(comp, dict):
            for src_key, dst_key in (('population_2024', 'population_2024'), ('density_2024', 'density'), ('growth_pct_10yr', 'growth_10yr'), ('growth_pct_1yr', 'growth_1yr')):
                if src_key in comp and isinstance(comp[src_key], (int, float)):
                    row[dst_key] = float(comp[src_key])
        for src_key, dst_key in (('y2024_val', 'population_2024'), ('dom_median', 'dom'), ('ppa_median', 'ppa'), ('price_median', 'price'), ('sold_count', 'sold_count'), ('active_count', 'active_count')):
            if src_key in b:
                v = _safe_num(b[src_key])
                if v is not None and dst_key not in row:
                    row[dst_key] = v
_C = '(?:[:=]|\\s+of|\\s+is|\\s+at|\\s+sits\\s+at|\\s+runs|\\s*[:=]?\\s*)'
_MD_CELL = '\\|\\s*\\*{0,2}\\s*'
_METRIC_PATTERNS: dict[str, re.Pattern] = {'population_2024': re.compile(f'(?:population\\s*(?:2024)?|pop\\.?)\\b{_C}\\s*\\*{{0,2}}\\s*([\\d,]+(?:\\.\\d+)?)|{_MD_CELL}(?:population\\s*(?:2024)?|pop\\.?)\\s*\\*{{0,2}}\\s*\\|\\s*\\*{{0,2}}\\s*([\\d,]+(?:\\.\\d+)?)', re.IGNORECASE), 'density': re.compile(f'(?:density)\\b{_C}\\s*\\*{{0,2}}\\s*([\\d.,]+)|([\\d.,]+)\\s*(?:people\\s*)?(?:per\\s*)?(?:sq\\s*mi|/\\s*sqmi|/\\s*sq\\s*mi|/sqmi)|{_MD_CELL}density\\s*\\*{{0,2}}\\s*\\|\\s*\\*{{0,2}}\\s*([\\d.,]+)', re.IGNORECASE), 'growth_10yr': re.compile(f'(?:10[\\s\\-]year|2013[\\s\\-]2024|over\\s+(?:the\\s+)?decade)\\s*(?:growth)?\\s*[:=]?\\s*\\*{{0,2}}\\s*(-?[\\d.]+)\\s*%|(-?[\\d.]+)\\s*%\\s*(?:10[\\s\\-]year|growth\\s+over|decade)|{_MD_CELL}(?:10[\\s\\-]year(?:\\s+growth)?|growth\\s+2013[\\s\\-]2024)\\s*\\*{{0,2}}\\s*\\|\\s*\\*{{0,2}}\\s*([+\\-]?[\\d.]+)\\s*%?', re.IGNORECASE), 'growth_1yr': re.compile('(?:1[\\s\\-]year|annual)\\s*growth\\s*[:=]?\\s*\\*{0,2}\\s*(-?[\\d.]+)\\s*%|(-?[\\d.]+)\\s*%\\s*(?:1[\\s\\-]year|annual\\s+growth)', re.IGNORECASE), 'dom': re.compile(f'(?:dom|days\\s+on\\s+market)\\b{_C}\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)\\s*(?:days?)?|(\\d+(?:\\.\\d+)?)\\s*days?\\s+(?:on\\s+market|on-market|dom)|{_MD_CELL}(?:dom|days\\s+on\\s+market)[^|]*?\\|\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)\\s*(?:days?)?', re.IGNORECASE), 'ppa': re.compile(f'\\$\\s*([\\d,]+(?:\\.\\d+)?)\\s*(?:per\\s+acre|/\\s*acre|/acre|per-acre)|(?:ppa|price\\s+per\\s+acre)\\b{_C}\\s*\\*{{0,2}}\\s*\\$\\s*([\\d,]+(?:\\.\\d+)?)|{_MD_CELL}(?:ppa|(?:median\\s+)?price\\s+per\\s+acre)[^|]*?\\|\\s*\\*{{0,2}}\\s*\\$\\s*([\\d,]+(?:\\.\\d+)?)', re.IGNORECASE), 'mos': re.compile(f'(?:mos|months\\s+of\\s+supply)\\b{_C}\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)\\s*(?:months?)?|(\\d+(?:\\.\\d+)?)\\s*months?\\s+of\\s+supply|{_MD_CELL}(?:mos|months\\s+of\\s+supply)[^|]*?\\|\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)', re.IGNORECASE), 'str': re.compile(f'(?:str|sell[- ]?through(?:\\s+rate)?)\\b{_C}\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)\\s*%|{_MD_CELL}(?:str|sell[- ]?through(?:\\s+rate)?)[^|]*?\\|\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)\\s*%?', re.IGNORECASE), 'ar': re.compile(f'(?:\\bar\\b|absorption(?:\\s+rate)?)\\b{_C}\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)\\s*%|{_MD_CELL}(?:\\bar\\b|absorption(?:\\s+rate)?)[^|]*?\\|\\s*\\*{{0,2}}\\s*(\\d+(?:\\.\\d+)?)\\s*%?', re.IGNORECASE), 'sold_count': re.compile('(\\d{1,3}(?:,\\d{3})*|\\d+)\\s+sold', re.IGNORECASE), 'active_count': re.compile('(\\d{1,3}(?:,\\d{3})*|\\d+)\\s+active', re.IGNORECASE)}

def _parse_num(raw: str) -> float | None:
    if raw is None:
        return None
    try:
        return float(raw.replace(',', '').replace('$', '').strip())
    except ValueError:
        return None

def _label_aliases(label: str) -> list[re.Pattern]:
    patterns = []
    patterns.append(re.compile(re.escape(label), re.IGNORECASE))
    m = re.match('^(.+),\\s*([A-Z]{2})$', label)
    if m:
        name, state = (m.group(1), m.group(2))
        if not re.search('\\bCount(?:y|ies)\\s*$', name, re.IGNORECASE):
            alias = f'{name} County, {state}'
            patterns.append(re.compile(re.escape(alias), re.IGNORECASE))
        patterns.append(re.compile(f'\\b{re.escape(name)}\\b(?!\\s*[a-z])', re.IGNORECASE))
    return patterns

def extract_claims(response: str, known_county_labels: list[str], window_chars: int=400) -> list[tuple[str, str, float]]:
    out: list[tuple[str, str, float]] = []
    if not response or not known_county_labels:
        return out
    labels_sorted = sorted(known_county_labels, key=len, reverse=True)
    mentions: list[tuple[int, int, str]] = []
    matched_spans: list[tuple[int, int]] = []
    for canonical_label in labels_sorted:
        for pattern in _label_aliases(canonical_label):
            for m in pattern.finditer(response):
                if any((s <= m.start() < e for s, e in matched_spans)):
                    continue
                mentions.append((m.start(), m.end(), canonical_label))
                matched_spans.append((m.start(), m.end()))
    mentions.sort(key=lambda t: t[0])
    for i, (start, end, label) in enumerate(mentions):
        next_start = mentions[i + 1][0] if i + 1 < len(mentions) else len(response)
        prev_end = mentions[i - 1][1] if i > 0 else 0
        nl_before = response.rfind('\n', prev_end, start)
        if nl_before == -1:
            window_start = max(prev_end, start)
        else:
            window_start = nl_before + 1
        window_end = min(next_start, end + window_chars)
        window = response[window_start:window_end]
        for metric_name, metric_pattern in _METRIC_PATTERNS.items():
            pm = metric_pattern.search(window)
            if pm is None:
                continue
            raw = next((g for g in pm.groups() if g is not None), None)
            value = _parse_num(raw)
            if value is None:
                continue
            out.append((label, metric_name, value))
    return out

def _metric_aware_tolerance_pct(metric: str, actual: float, default_pct: float) -> float:
    from services.precision_contract import PLATFORM_PRECISION
    contract_key_by_metric = {'mos': 'mos', 'str': 'str', 'ar': 'ar', 'dom': 'dom', 'ppa': 'ppa', 'density': 'density', 'growth_10yr': 'growth_10yr', 'growth_1yr': 'growth_1yr', 'population_2024': 'population', 'sold_count': 'listings', 'active_count': 'listings'}
    key = contract_key_by_metric.get(metric)
    if key is None:
        return default_pct
    decimals = PLATFORM_PRECISION.get(key)
    if decimals is None:
        return default_pct
    abs_tolerance = 0.5 * 10 ** (-decimals)
    denom = max(abs(actual), 1.0)
    metric_pct = abs_tolerance / denom * 100.0
    return min(default_pct, max(metric_pct, 0.001))

def compare_claims(claims: list[tuple[str, str, float]], truth: dict[str, dict[str, float]], tolerance_pct: float=5.0) -> list[Violation]:
    violations: list[Violation] = []
    seen: set[tuple[str, str]] = set()
    for county, metric, claimed in claims:
        key = (county.lower(), metric)
        if key in seen:
            continue
        seen.add(key)
        county_truth = truth.get(county)
        if county_truth is None:
            county_truth = next((v for k, v in truth.items() if k.lower() == county.lower()), None)
        if county_truth is None:
            violations.append(Violation(severity='hallucinated', county=county, metric=metric, claimed=claimed, actual=None, delta_pct=None, note=f'county {county!r} not in payload'))
            continue
        actual = county_truth.get(metric)
        if actual is None:
            violations.append(Violation(severity='hallucinated', county=county, metric=metric, claimed=claimed, actual=None, delta_pct=None, note=f'metric {metric!r} not present in payload for {county}'))
            continue
        effective_tolerance = _metric_aware_tolerance_pct(metric, actual, tolerance_pct)
        denom = max(abs(actual), 1.0)
        delta = (claimed - actual) / denom * 100.0
        if abs(delta) <= effective_tolerance:
            continue
        cross_match = None
        for other_county, other_truth in truth.items():
            if other_county.lower() == county.lower():
                continue
            other_actual = other_truth.get(metric)
            if other_actual is None:
                continue
            other_denom = max(abs(other_actual), 1.0)
            other_other_tolerance = _metric_aware_tolerance_pct(metric, other_actual, tolerance_pct)
            other_delta = (claimed - other_actual) / other_denom * 100.0
            if abs(other_delta) <= other_other_tolerance:
                cross_match = other_county
                break
        if cross_match:
            violations.append(Violation(severity='cross_attribution', county=county, metric=metric, claimed=claimed, actual=actual, delta_pct=delta, note=f"value matches {cross_match}'s {metric}={truth[cross_match][metric]}"))
        else:
            violations.append(Violation(severity='numerical_drift', county=county, metric=metric, claimed=claimed, actual=actual, delta_pct=delta, note=''))
    return violations

def validate(response: str, es_results: dict | None, derived_metrics: dict | None=None, tolerance_pct: float=5.0) -> list[Violation]:
    if not response or not isinstance(es_results, dict):
        return []
    truth = build_truth_table(es_results, derived_metrics)
    if not truth:
        return []
    claims = extract_claims(response, list(truth.keys()))
    return compare_claims(claims, truth, tolerance_pct=tolerance_pct)
