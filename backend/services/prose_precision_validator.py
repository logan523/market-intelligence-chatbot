from __future__ import annotations
import logging
import re
from dataclasses import dataclass
from services.hallucination_validator import _METRIC_PATTERNS, _parse_num
from services.precision_contract import PLATFORM_PRECISION
logger = logging.getLogger(__name__)

@dataclass(frozen=True)
class ProseMetricMention:
    metric_kind: str
    'Canonical metric name from `PLATFORM_PRECISION` (e.g., "mos").'
    raw_value: str
    'The raw substring that matched the regex group, e.g., "16.4".'
    parsed_value: float | None
    'The parsed numeric value, or None if parsing failed.'
    decimals_in_prose: int
    'Count of digits after the decimal point in `raw_value`. Zero\n    when no "." is present.'
    span_start: int
    'Character offset in the response where the match begins.'

@dataclass(frozen=True)
class PrecisionDrift:
    mention: ProseMetricMention
    contract_decimals: int
    drift_type: str
    note: str
_METRIC_KIND_TO_CONTRACT_KEY: dict[str, str] = {'mos': 'mos', 'str': 'str', 'ar': 'ar', 'dom': 'dom', 'ppa': 'ppa', 'density': 'density', 'growth_10yr': 'growth_10yr', 'growth_1yr': 'growth_1yr', 'population_2024': 'population', 'sold_count': 'listings', 'active_count': 'listings'}

def _count_decimals(raw: str) -> int:
    if raw is None:
        return 0
    cleaned = raw.replace(',', '').replace('$', '').strip()
    if '.' not in cleaned:
        return 0
    after = cleaned.rsplit('.', 1)[1]
    digits = re.match('^\\d+', after)
    if not digits:
        return 0
    return len(digits.group(0))

def extract_metric_mentions(prose: str) -> list[ProseMetricMention]:
    if not prose:
        return []
    out: list[ProseMetricMention] = []
    for metric_kind, pattern in _METRIC_PATTERNS.items():
        if metric_kind not in _METRIC_KIND_TO_CONTRACT_KEY:
            continue
        for m in pattern.finditer(prose):
            raw: str | None = None
            for grp in m.groups():
                if grp is not None:
                    raw = grp
                    break
            if raw is None:
                continue
            parsed = _parse_num(raw)
            decimals = _count_decimals(raw)
            out.append(ProseMetricMention(metric_kind=metric_kind, raw_value=raw, parsed_value=parsed, decimals_in_prose=decimals, span_start=m.start()))
    return out

def validate_prose_against_contract(mentions: list[ProseMetricMention]) -> list[PrecisionDrift]:
    drifts: list[PrecisionDrift] = []
    for mention in mentions:
        contract_key = _METRIC_KIND_TO_CONTRACT_KEY.get(mention.metric_kind)
        if contract_key is None:
            continue
        contract_decimals = PLATFORM_PRECISION.get(contract_key)
        if contract_decimals is None:
            continue
        actual = mention.decimals_in_prose
        if actual > contract_decimals:
            drifts.append(PrecisionDrift(mention=mention, contract_decimals=contract_decimals, drift_type='OVERSPECIFIED', note=f'{mention.metric_kind}={mention.raw_value} prose shows {actual} decimals; contract pins {contract_decimals}'))
            continue
        if actual < contract_decimals:
            if mention.parsed_value is not None and mention.parsed_value == int(mention.parsed_value):
                continue
            drifts.append(PrecisionDrift(mention=mention, contract_decimals=contract_decimals, drift_type='UNDERSPECIFIED', note=f'{mention.metric_kind}={mention.raw_value} prose shows {actual} decimals; contract pins {contract_decimals}'))
    return drifts

def check_prose_precision(prose: str) -> list[PrecisionDrift]:
    if not prose:
        return []
    mentions = extract_metric_mentions(prose)
    return validate_prose_against_contract(mentions)
