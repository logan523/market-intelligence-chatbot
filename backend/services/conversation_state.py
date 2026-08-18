from __future__ import annotations
import json
import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field, ValidationError, field_validator
logger = logging.getLogger(__name__)

class UserGoal(str, Enum):
    flipping = 'flipping'
    buy_and_hold = 'buy_and_hold'
    development = 'development'
    recreational = 'recreational'
    research = 'research'
    unknown = 'unknown'

class ExpertiseLevel(str, Enum):
    novice = 'novice'
    intermediate = 'intermediate'
    expert = 'expert'
    unknown = 'unknown'

class DecisionStage(str, Enum):
    exploring = 'exploring'
    comparing = 'comparing'
    deciding = 'deciding'
    transacting = 'transacting'
    unknown = 'unknown'
MAX_ENTITIES = 30
MAX_METRICS = 10
MAX_OPEN_QUESTIONS = 3

class ConversationState(BaseModel):
    user_goal: UserGoal = UserGoal.unknown
    expertise_level: ExpertiseLevel = ExpertiseLevel.unknown
    decision_stage: DecisionStage = DecisionStage.unknown
    entities_discussed: list[str] = Field(default_factory=list)
    metrics_explored: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    last_updated: str = ''
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    query_type: Optional[str] = None
    market_filters: Optional[dict] = None
    population_filter: Optional[dict] = None

    @field_validator('entities_discussed')
    @classmethod
    def _cap_entities(cls, v: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in v:
            if not isinstance(item, str):
                continue
            key = item.strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(item.strip())
        return out[-MAX_ENTITIES:]

    @field_validator('metrics_explored')
    @classmethod
    def _cap_metrics(cls, v: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in v:
            if not isinstance(item, str):
                continue
            key = item.strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(item.strip())
        return out[-MAX_METRICS:]

    @field_validator('open_questions')
    @classmethod
    def _cap_questions(cls, v: list[str]) -> list[str]:
        out = [q.strip() for q in v if isinstance(q, str) and q.strip()]
        return out[-MAX_OPEN_QUESTIONS:]

    def is_usable(self) -> bool:
        return self.confidence >= 0.5

    def with_pivot_reset(self) -> 'ConversationState':
        return self.model_copy(update={'entities_discussed': [], 'decision_stage': DecisionStage.unknown, 'confidence': 0.0})

    def to_prompt_block(self) -> str:
        if not self.is_usable():
            return '(no state yet)'
        lines = [f'- user_goal: {self.user_goal.value}', f'- expertise_level: {self.expertise_level.value}', f'- decision_stage: {self.decision_stage.value}', f'- confidence: {self.confidence:.2f}']
        if self.entities_discussed:
            lines.append(f"- entities_discussed: {', '.join(self.entities_discussed)}")
        if self.metrics_explored:
            lines.append(f"- metrics_explored: {', '.join(self.metrics_explored)}")
        if self.open_questions:
            lines.append(f"- open_questions: {'; '.join(self.open_questions)}")
        return '\n'.join(lines)

def empty_state() -> ConversationState:
    return ConversationState()

def state_from_dict(data: dict | None) -> ConversationState:
    if not data:
        return empty_state()
    try:
        return ConversationState.model_validate(data)
    except ValidationError as e:
        logger.warning('ConversationState validation failed, using empty: %s', e)
        return empty_state()

def prior_assistant_dsl(conversation_history: list[dict] | None) -> dict | None:
    if not conversation_history:
        return None
    for h in reversed(conversation_history):
        if isinstance(h, dict) and h.get('role') == 'assistant':
            d = h.get('dsl')
            return d if isinstance(d, dict) else None
    return None

def _states_from_fips_list(fips_vals: list) -> set[str]:
    try:
        from services.fips_lookup import _BY_FIPS
    except Exception:
        return set()
    states: set[str] = set()
    for raw in fips_vals:
        fips_str = str(raw).strip()
        if not fips_str:
            continue
        entry = _BY_FIPS.get(fips_str)
        if entry is None and fips_str.isdigit():
            entry = _BY_FIPS.get(fips_str.zfill(5))
        if entry is None:
            return set()
        states.add(entry[1].upper())
    return states

def _states_from_county_names(names: list) -> set[str]:
    try:
        from services.fips_lookup import _BY_NAME_STATELESS, _BY_FIPS, _normalize_name
    except Exception:
        return set()
    per_name: list[set[str]] = []
    for raw in names:
        if not isinstance(raw, str) or not raw.strip():
            continue
        name = raw.split(',')[0].strip()
        fips_list = _BY_NAME_STATELESS.get(_normalize_name(name), [])
        if not fips_list:
            return set()
        st = {_BY_FIPS[str(f)][1].upper() for f in fips_list if str(f) in _BY_FIPS}
        if st:
            per_name.append(st)
    if not per_name:
        return set()
    intersection = set.intersection(*per_name)
    return intersection

def extract_dsl_state(dsl: dict | None) -> str | None:
    if not isinstance(dsl, dict):
        return None
    found: set[str] = set()
    fips_vals: list = []
    county_names: list = []

    def _walk(node: object) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                if key in ('term', 'terms') and isinstance(val, dict):
                    for field, fval in val.items():
                        if field in ('state', 'state.keyword', 'situsstate', 'situsstate.keyword'):
                            if isinstance(fval, str):
                                found.add(fval.upper())
                            elif isinstance(fval, list):
                                for x in fval:
                                    if isinstance(x, str):
                                        found.add(x.upper())
                        elif field in ('fips', 'fips.keyword'):
                            if isinstance(fval, (str, int)):
                                fips_vals.append(fval)
                            elif isinstance(fval, list):
                                fips_vals.extend(fval)
                        elif field in ('county_name', 'county_name.keyword'):
                            if isinstance(fval, str):
                                county_names.append(fval)
                            elif isinstance(fval, list):
                                county_names.extend(fval)
                _walk(val)
        elif isinstance(node, list):
            for x in node:
                _walk(x)
    _walk(dsl)
    if found:
        return next(iter(found)) if len(found) == 1 else None
    if fips_vals:
        states = _states_from_fips_list(fips_vals)
        return next(iter(states)) if len(states) == 1 else None
    if county_names:
        states = _states_from_county_names(county_names)
        return next(iter(states)) if len(states) == 1 else None
    return None

def _distinct_states_in_message(text: str | None) -> set[str]:
    from services.scope_inheritance import _STATE_CODE_RE, _STATE_NAME_TO_CODE
    if not isinstance(text, str):
        return set()
    out: set[str] = {m.upper() for m in _STATE_CODE_RE.findall(text)}
    low = text.lower()
    for name, code in _STATE_NAME_TO_CODE.items():
        if name in low:
            out.add(code.upper())
    if not out:
        try:
            from services.scope_inheritance import infer_state_from_place_anchors
            inferred = infer_state_from_place_anchors(text)
        except Exception:
            inferred = None
        if inferred:
            out.add(str(inferred).upper())
    return out

def detect_location_change(prior_dsl: dict | None, raw_message: str | None) -> str | None:
    states = _distinct_states_in_message(raw_message)
    if len(states) != 1:
        return None
    current = next(iter(states))
    prior = extract_dsl_state(prior_dsl)
    if not prior or current == prior.upper():
        return None
    return current

def build_scope_directive(new_state: str) -> str:
    return f'SCOPE CORRECTION (the user changed focus this turn): scope this query to {new_state} only. Do NOT carry over the state or counties from earlier turns — they referred to a different location.'

def drop_prior_state_turns(conversation_history: list[dict] | None, prior_state: str) -> list[dict] | None:
    if not conversation_history or not prior_state:
        return conversation_history
    from services.scope_inheritance import extract_state
    ps = prior_state.upper()
    kept: list[dict] = []
    for turn in conversation_history:
        content = turn.get('content') if isinstance(turn, dict) else None
        st = extract_state(content or '')
        if st and st.upper() == ps:
            continue
        kept.append(turn)
    return kept
_CONFIDENCE_BOOST_CONSISTENT = 0.1
_CONFIDENCE_PENALTY_CONFLICT = 0.2
_CONFIDENCE_FLOOR = 0.0
_CONFIDENCE_CEILING = 1.0

def _adjust_confidence(prior: ConversationState, extracted: ConversationState) -> float:
    base = extracted.confidence if extracted.confidence > 0 else prior.confidence
    delta = 0.0
    fields = [(prior.user_goal, extracted.user_goal, UserGoal.unknown), (prior.expertise_level, extracted.expertise_level, ExpertiseLevel.unknown), (prior.decision_stage, extracted.decision_stage, DecisionStage.unknown)]
    for prior_v, new_v, unknown in fields:
        if prior_v == unknown or new_v == unknown:
            if prior_v == unknown and new_v != unknown:
                delta += _CONFIDENCE_BOOST_CONSISTENT / 2
            continue
        if prior_v == new_v:
            delta += _CONFIDENCE_BOOST_CONSISTENT
        else:
            delta -= _CONFIDENCE_PENALTY_CONFLICT
    return max(_CONFIDENCE_FLOOR, min(_CONFIDENCE_CEILING, base + delta))

async def extract_updated_state(prior_state: ConversationState, new_exchange: list[dict], claude_service) -> Optional[ConversationState]:
    try:
        raw = await claude_service.extract_state(prior_state=prior_state.model_dump(mode='json'), new_exchange=new_exchange)
    except Exception as e:
        logger.warning('State extractor call raised: %s', e)
        return None
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            logger.warning('State extractor returned non-JSON: %s', e)
            return None
    if not isinstance(raw, dict):
        logger.warning('State extractor returned non-dict: %s', type(raw).__name__)
        return None
    try:
        extracted = ConversationState.model_validate(raw)
    except ValidationError as e:
        logger.warning('State extractor produced invalid state: %s', e)
        return None

    def pick(prior_v, new_v, unknown):
        return new_v if new_v != unknown else prior_v
    merged = ConversationState(user_goal=pick(prior_state.user_goal, extracted.user_goal, UserGoal.unknown), expertise_level=pick(prior_state.expertise_level, extracted.expertise_level, ExpertiseLevel.unknown), decision_stage=pick(prior_state.decision_stage, extracted.decision_stage, DecisionStage.unknown), entities_discussed=prior_state.entities_discussed + extracted.entities_discussed, metrics_explored=prior_state.metrics_explored + extracted.metrics_explored, open_questions=extracted.open_questions or prior_state.open_questions, last_updated=datetime.now(timezone.utc).isoformat(timespec='seconds'), confidence=_adjust_confidence(prior_state, extracted), query_type=prior_state.query_type, market_filters=prior_state.market_filters, population_filter=prior_state.population_filter)
    return merged

def detect_query_type_from_results(results) -> Optional[str]:
    if results is None:
        return None
    if not isinstance(results, dict):
        return None
    if results.get('_cross_index'):
        return 'cross_index'
    hits_block = results.get('hits') or {}
    has_hits = isinstance(hits_block, dict) and bool(hits_block.get('hits'))
    if has_hits:
        return 'property_listing'
    if isinstance(results.get('aggregations'), dict):
        return 'county_aggregate'
    return None

def is_query_type_pivot(prior: Optional[ConversationState], current_query_type: Optional[str]) -> bool:
    if prior is None:
        return False
    if prior.query_type is None or current_query_type is None:
        return False
    return prior.query_type != current_query_type
_CHART_MARKER_PATTERN = None

def strip_chart_markers_from_history(conversation_history: list[dict]) -> list[dict]:
    import re
    global _CHART_MARKER_PATTERN
    if _CHART_MARKER_PATTERN is None:
        _CHART_MARKER_PATTERN = re.compile('\\n*\\[Assistant rendered[^\\]]*\\]\\n*', re.IGNORECASE)
    out: list[dict] = []
    for turn in conversation_history:
        if not isinstance(turn, dict):
            out.append(turn)
            continue
        if turn.get('role') != 'assistant':
            out.append(turn)
            continue
        content = turn.get('content')
        if not isinstance(content, str):
            out.append(turn)
            continue
        cleaned = _CHART_MARKER_PATTERN.sub('\n', content).strip()
        new_turn = dict(turn)
        new_turn['content'] = cleaned
        out.append(new_turn)
    return out
