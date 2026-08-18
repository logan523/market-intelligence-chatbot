from __future__ import annotations
'\nPydantic schemas for validated LLM outputs.\n\nThe chatbot\'s classifier (Haiku) returns JSON describing the user\'s intent,\nany metrics they mentioned, and an optional structured population filter.\nBefore Phase 7E, that JSON was parsed with ``json.loads`` and consumed via\n``.get(...)`` with defensive ``or`` fallbacks. When Haiku emitted partial JSON\n(missing keys, nulls where lists were expected, truncated output), downstream\ncode silently saw ``None`` and dropped the user\'s constraints. A user asking\n"cheapest land under 150 pop/sqmi" could get unfiltered results with full\nconfidence.\n\nThese schemas normalize the output so the pipeline always sees well-typed,\nwell-defaulted fields. Validation failures are handled explicitly by the\ncaller (retry once, then ask the user to rephrase) rather than silently\ndegrading to ``{"intent": "answerable"}``.\n'
from typing import Literal
from pydantic import BaseModel, Field, field_validator
ClassifyIntent = Literal['answerable', 'educational', 'guided', 'ambiguous', 'out_of_scope', 'comp_search', 'property_report', 'realtor_search']
MissingDimension = Literal['state', 'county', 'metric', 'time_window', 'budget', 'property_type', 'goal']
PopulationField = Literal['density', 'growth', 'population']
PopulationOperator = Literal['<', '>', '<=', '>=']

class PopulationFilter(BaseModel):
    field: PopulationField
    operator: PopulationOperator
    value: float

    @field_validator('operator', mode='before')
    @classmethod
    def _normalize_operator(cls, v):
        if isinstance(v, str):
            return v.replace('≥', '>=').replace('≤', '<=').replace('＞', '>').replace('＜', '<')
        return v

class MarketThreshold(BaseModel):
    operator: PopulationOperator
    value: float

    @field_validator('operator', mode='before')
    @classmethod
    def _normalize_operator(cls, v):
        if isinstance(v, str):
            return v.replace('≥', '>=').replace('≤', '<=').replace('＞', '>').replace('＜', '<')
        return v

class PpaRange(BaseModel):
    min: float | None = None
    max: float | None = None
    operator: PopulationOperator | None = None
    value: float | None = None

    @field_validator('operator', mode='before')
    @classmethod
    def _normalize_operator(cls, v):
        if isinstance(v, str):
            return v.replace('≥', '>=').replace('≤', '<=').replace('＞', '>').replace('＜', '<')
        return v

class AcreageRange(BaseModel):
    min: float | None = None
    max: float | None = None

class MarketFilters(BaseModel):
    dom: MarketThreshold | None = None
    mos: MarketThreshold | None = None
    ppa: PpaRange | None = None
    str_pct: MarketThreshold | None = None
    ar_pct: MarketThreshold | None = None
    acreage: AcreageRange | list[AcreageRange] | None = None

class CompAnchor(BaseModel):
    lat: float | None = None
    lon: float | None = None
    apn: str | None = None
    address: str | None = None
    zip: str | None = None
    state: str | None = None
    county: str | None = None

    @field_validator('apn', 'address', 'zip', 'state', 'county', mode='before')
    @classmethod
    def _empty_to_none(cls, v):
        if isinstance(v, str) and (not v.strip()):
            return None
        return v

    def has_resolvable_anchor(self) -> bool:
        return self.lat is not None and self.lon is not None or bool(self.apn) or bool(self.address)

class ClassificationResult(BaseModel):
    intent: ClassifyIntent
    reason: str = ''
    clarifying_question: str | None = None
    targeted_question: str | None = None
    missing_dimension: MissingDimension | None = None
    metrics_mentioned: list[str] = Field(default_factory=list)
    population_filter: PopulationFilter | None = None
    market_filters: MarketFilters | None = None
    comp_anchor: CompAnchor | None = None
    comp_radius_mi: float | None = None
    comp_time_window_days: int | None = None
    comp_count: int | None = None
    comp_status: str | None = None
    parcel_inventory: bool = False
    price_trend: bool = False
    population_query: bool = False

    @field_validator('metrics_mentioned', mode='before')
    @classmethod
    def _coerce_metrics(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v] if v else []
        if not isinstance(v, list):
            return []
        return [str(x) for x in v if x]

    @field_validator('clarifying_question', 'targeted_question', mode='before')
    @classmethod
    def _empty_to_none(cls, v):
        if isinstance(v, str) and (not v.strip()):
            return None
        return v

    @field_validator('parcel_inventory', mode='before')
    @classmethod
    def _coerce_parcel_inventory(cls, v):
        if isinstance(v, bool):
            return v
        if v is None:
            return False
        if isinstance(v, str):
            return v.strip().lower() in ('true', 'yes', '1')
        if isinstance(v, (int, float)):
            return v != 0
        return False

    @field_validator('population_query', mode='before')
    @classmethod
    def _coerce_population_query(cls, v):
        if isinstance(v, bool):
            return v
        if v is None:
            return False
        if isinstance(v, str):
            return v.strip().lower() in ('true', 'yes', '1')
        if isinstance(v, (int, float)):
            return v != 0
        return False

    @field_validator('missing_dimension', mode='before')
    @classmethod
    def _coerce_missing_dimension(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            stripped = v.strip()
            if not stripped:
                return None
            canonical = {'state', 'county', 'metric', 'time_window', 'budget', 'property_type', 'goal'}
            return stripped if stripped in canonical else None
        return None

    @field_validator('population_filter', mode='before')
    @classmethod
    def _coerce_population_filter(cls, v):
        if v is None:
            return None
        if isinstance(v, list):
            for item in v:
                if isinstance(item, dict) and {'field', 'operator', 'value'} <= set(item):
                    return item
            return None
        if isinstance(v, dict):
            if not {'field', 'operator', 'value'} <= set(v):
                return None
            return v
        return None

    @field_validator('reason', mode='before')
    @classmethod
    def _reason_none_to_empty(cls, v):
        return v if v is not None else ''

    @field_validator('market_filters', mode='before')
    @classmethod
    def _coerce_market_filters(cls, v):
        if v is None:
            return None
        if not isinstance(v, dict):
            return None
        cleaned = {k: val for k, val in v.items() if val not in (None, {}, '')}
        _threshold_keys = {'dom', 'mos', 'str_pct', 'ar_pct'}
        cleaned = {k: val for k, val in cleaned.items() if not (k in _threshold_keys and isinstance(val, dict) and (val.get('operator') is None or val.get('value') is None))}
        if not cleaned:
            return None
        return cleaned

    @field_validator('comp_anchor', mode='before')
    @classmethod
    def _coerce_comp_anchor(cls, v):
        if v is None:
            return None
        if not isinstance(v, dict):
            return None
        cleaned = {k: val for k, val in v.items() if val not in (None, '', {})}
        if not cleaned:
            return None
        return cleaned
