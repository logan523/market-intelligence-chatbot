from __future__ import annotations
import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import select
from models.database import UserDossier
from services.database import get_session
logger = logging.getLogger(__name__)

class Sophistication(str, Enum):
    novice = 'novice'
    intermediate = 'intermediate'
    expert = 'expert'
    unknown = 'unknown'

class StylePreference(str, Enum):
    terse = 'terse'
    detailed = 'detailed'
    unknown = 'unknown'

class RiskTolerance(str, Enum):
    cautious = 'cautious'
    balanced = 'balanced'
    aggressive = 'aggressive'
    unknown = 'unknown'

class BudgetBand(str, Enum):
    under_25k = 'under_25k'
    k25_250k = '25k_250k'
    over_250k = 'over_250k'
    unknown = 'unknown'
VALID_GOALS: set[str] = {'flipping', 'buy_and_hold', 'development', 'recreational', 'research'}
CONFIDENCE_INJECT_THRESHOLD = 0.6
EXPERT_CONFIDENCE_THRESHOLD = 0.75
_CONFIDENCE_BOOST_MATCH = 0.1
_CONFIDENCE_PENALTY_CONFLICT = 0.2
_CONFIDENCE_FLOOR = 0.0
_CONFIDENCE_CEILING = 1.0
MAX_MARKETS_EXPLORED = 50
MARKETS_TTL_DAYS = 90
MAX_METRICS_EXPLORED = 10
DEBOUNCED_UPDATE_EVERY_N_TURNS = 10
_DOSSIER_LOCKS: dict[tuple[int, str | None], asyncio.Lock] = {}

def _lock_for(user_id: int, session_id: str | None=None) -> asyncio.Lock:
    key = (user_id, session_id)
    lock = _DOSSIER_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _DOSSIER_LOCKS[key] = lock
    return lock

class DossierExtraction(BaseModel):
    goals: list[str] | None = None
    goals_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    sophistication: Sophistication | None = None
    sophistication_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    style_preference: StylePreference | None = None
    style_preference_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    budget_band: BudgetBand | None = None
    budget_band_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    risk_tolerance: RiskTolerance | None = None
    risk_tolerance_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    markets_explored: list[str] = Field(default_factory=list)
    metrics_explored: list[str] = Field(default_factory=list)
    recent_takeaway: str | None = Field(default=None, max_length=200)

    @field_validator('goals')
    @classmethod
    def _validate_goals(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned = [g for g in v if isinstance(g, str) and g.strip() in VALID_GOALS]
        return cleaned or None

def extraction_from_dict(data: Any) -> DossierExtraction | None:
    if data is None or not isinstance(data, dict):
        return None
    try:
        return DossierExtraction.model_validate(data)
    except ValidationError as e:
        logger.warning('DossierExtraction validation failed: %s', e)
        return None

def _adjust_field_confidence(prior_value: Any, prior_confidence: float, new_value: Any, new_confidence: float | None, unknown_sentinel: Any=None) -> tuple[Any, float]:
    if new_value is None or new_value == unknown_sentinel:
        return (prior_value, prior_confidence)
    if prior_value is None or prior_value == unknown_sentinel:
        seed = new_confidence if new_confidence is not None else _CONFIDENCE_BOOST_MATCH
        return (new_value, max(_CONFIDENCE_FLOOR, min(_CONFIDENCE_CEILING, seed)))
    if prior_value == new_value:
        boosted = prior_confidence + _CONFIDENCE_BOOST_MATCH
        return (prior_value, max(_CONFIDENCE_FLOOR, min(_CONFIDENCE_CEILING, boosted)))
    new_conf_effective = new_confidence if new_confidence is not None else 0.5
    if new_conf_effective > prior_confidence:
        penalized = new_conf_effective - _CONFIDENCE_PENALTY_CONFLICT
        return (new_value, max(_CONFIDENCE_FLOOR, min(_CONFIDENCE_CEILING, penalized)))
    penalized = prior_confidence - _CONFIDENCE_PENALTY_CONFLICT
    return (prior_value, max(_CONFIDENCE_FLOOR, min(_CONFIDENCE_CEILING, penalized)))

def _merge_fips_with_ttl(prior_list: list[str] | None, prior_ttl: dict[str, str] | None, new_fips: list[str] | None, now: datetime) -> tuple[list[str], dict[str, str]]:
    merged: dict[str, str] = dict(prior_ttl) if prior_ttl else {}
    if new_fips:
        ts = now.isoformat(timespec='seconds')
        for fips in new_fips:
            if isinstance(fips, str) and fips.strip():
                merged[fips.strip()] = ts
    cutoff = now - timedelta(days=MARKETS_TTL_DAYS)

    def _within_ttl(iso_str: str) -> bool:
        try:
            return datetime.fromisoformat(iso_str) >= cutoff
        except Exception:
            return False
    merged = {fips: ts for fips, ts in merged.items() if _within_ttl(ts)}
    if len(merged) > MAX_MARKETS_EXPLORED:
        sorted_items = sorted(merged.items(), key=lambda kv: kv[1], reverse=True)
        merged = dict(sorted_items[:MAX_MARKETS_EXPLORED])
    return (list(merged.keys()), merged)

def _merge_metrics(prior: list[str] | None, new: list[str] | None) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for source in (prior or [], new or []):
        for item in source:
            if not isinstance(item, str):
                continue
            key = item.strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            result.append(item.strip())
    return result[-MAX_METRICS_EXPLORED:]

async def load_for_user(user_id: int) -> UserDossier | None:
    if not user_id or user_id <= 0:
        return None
    from config import get_settings
    if not get_settings().dossier_enabled:
        return None
    try:
        async with get_session() as session:
            return await session.get(UserDossier, user_id)
    except Exception as e:
        logger.warning('dossier.load_for_user failed (user=%s): %s', user_id, e)
        return None

async def merge_extraction_into_dossier(user_id: int, extraction: DossierExtraction, increment_session_count: bool=False, session_id: str | None=None) -> UserDossier | None:
    if not user_id or user_id <= 0:
        return None
    now = datetime.now(timezone.utc)
    async with _lock_for(user_id, session_id):
        try:
            async with get_session() as session:
                row = await session.get(UserDossier, user_id)
                if row is None:
                    row = UserDossier(user_id=user_id, first_seen_at=now, last_updated_at=now)
                    session.add(row)
                if extraction.goals:
                    prior_goals = row.goals or []
                    merged_goals: list[str] = []
                    seen: set[str] = set()
                    for g in list(prior_goals) + list(extraction.goals):
                        if g not in seen:
                            seen.add(g)
                            merged_goals.append(g)
                    row.goals = merged_goals[:3]
                    if extraction.goals_confidence is not None:
                        overlap = bool(set(prior_goals) & set(extraction.goals))
                        if overlap:
                            row.goals_confidence = min(_CONFIDENCE_CEILING, (row.goals_confidence or 0.0) + _CONFIDENCE_BOOST_MATCH)
                        else:
                            row.goals_confidence = max(extraction.goals_confidence, row.goals_confidence or 0.0)
                _categoricals = [('sophistication', 'sophistication_confidence', Sophistication.unknown.value), ('style_preference', 'style_preference_confidence', StylePreference.unknown.value), ('budget_band', 'budget_band_confidence', BudgetBand.unknown.value), ('risk_tolerance', 'risk_tolerance_confidence', RiskTolerance.unknown.value)]
                for field, conf_field, unknown in _categoricals:
                    new_val_enum = getattr(extraction, field)
                    new_val = new_val_enum.value if new_val_enum is not None else None
                    new_conf = getattr(extraction, conf_field)
                    merged_val, merged_conf = _adjust_field_confidence(prior_value=getattr(row, field), prior_confidence=getattr(row, conf_field) or 0.0, new_value=new_val, new_confidence=new_conf, unknown_sentinel=unknown)
                    setattr(row, field, merged_val)
                    setattr(row, conf_field, merged_conf)
                merged_markets, merged_ttl = _merge_fips_with_ttl(prior_list=row.markets_explored, prior_ttl=row.markets_last_seen_at, new_fips=extraction.markets_explored, now=now)
                row.markets_explored = merged_markets
                row.markets_last_seen_at = merged_ttl
                row.metrics_explored = _merge_metrics(row.metrics_explored, extraction.metrics_explored)
                if extraction.recent_takeaway:
                    row.recent_takeaway = extraction.recent_takeaway
                if increment_session_count:
                    row.session_count = (row.session_count or 0) + 1
                row.last_updated_at = now
                await session.commit()
                return await session.get(UserDossier, user_id)
        except Exception as e:
            logger.warning('dossier.merge_extraction_into_dossier failed (user=%s): %s', user_id, e)
            return None

def _summary_to_extraction(summary: dict[str, Any]) -> DossierExtraction | None:
    if not summary:
        return None
    from services.fips_lookup import string_to_fips
    explored = summary.get('explored') or []
    markets: list[str] = []
    metrics: list[str] = []
    for item in explored:
        if not isinstance(item, str):
            continue
        fips = string_to_fips(item)
        if fips:
            markets.append(fips)
        elif len(item) <= 40:
            metrics.append(item)
    takeaway: str | None = None
    top_picks = summary.get('top_picks') or []
    next_steps = summary.get('next_steps') or []
    if top_picks and isinstance(top_picks[0], str):
        takeaway = top_picks[0][:200]
    elif next_steps and isinstance(next_steps[0], str):
        takeaway = next_steps[0][:200]
    if not markets and (not metrics) and (not takeaway):
        return None
    return DossierExtraction(markets_explored=markets, metrics_explored=metrics, recent_takeaway=takeaway)

async def merge_summary_into_dossier(user_id: int, summary: dict[str, Any], session_id: str | None=None) -> UserDossier | None:
    if not user_id or user_id <= 0:
        return None
    extraction = _summary_to_extraction(summary)
    if extraction is None:
        try:
            async with _lock_for(user_id, session_id):
                async with get_session() as session:
                    row = await session.get(UserDossier, user_id)
                    now = datetime.now(timezone.utc)
                    if row is None:
                        row = UserDossier(user_id=user_id, session_count=1, first_seen_at=now, last_updated_at=now)
                        session.add(row)
                    else:
                        row.session_count = (row.session_count or 0) + 1
                        row.last_updated_at = now
                    await session.commit()
        except Exception as e:
            logger.warning('dossier.merge_summary_into_dossier session_count bump failed: %s', e)
        return None
    return await merge_extraction_into_dossier(user_id, extraction, increment_session_count=True)

def dossier_to_prompt_block(row: UserDossier | None, session_entities: set[str] | list[str] | None=None) -> str:
    if row is None:
        return '(no dossier yet)'
    lines: list[str] = []
    if row.session_count and row.session_count > 0:
        lines.append(f'- prior_sessions: {row.session_count}')
    categorical_fields = [('goals', row.goals_confidence), ('sophistication', row.sophistication_confidence), ('style_preference', row.style_preference_confidence), ('budget_band', row.budget_band_confidence), ('risk_tolerance', row.risk_tolerance_confidence)]
    for field, confidence in categorical_fields:
        if not confidence or confidence < CONFIDENCE_INJECT_THRESHOLD:
            continue
        if field == 'sophistication':
            value = getattr(row, field)
            if value == 'expert' and confidence < EXPERT_CONFIDENCE_THRESHOLD:
                continue
        value = getattr(row, field)
        if value is None or value == 'unknown':
            continue
        if isinstance(value, list):
            if not value:
                continue
            rendered = ', '.join(value)
        else:
            rendered = str(value)
        lines.append(f'- {field}: {rendered} (confidence: {confidence:.2f})')
    if row.markets_explored:
        from services.fips_lookup import fips_to_county_name
        names = [fips_to_county_name(f) for f in row.markets_explored[-10:]]
        session_set: set[str] = set()
        if session_entities:
            session_set = {str(e).strip().upper() for e in session_entities if isinstance(e, str)}
        name_overlap = [n for n in names if n and n.upper() in session_set]
        fips_overlap = [f for f in row.markets_explored[-10:] if f and str(f).upper() in session_set]
        overlap = sorted(set(name_overlap) | {str(f) for f in fips_overlap})
        lines.append(f"- markets_from_past_sessions: {', '.join(names)}")
        lines.append("  ⚠️ HARD RULE: these are PAST-SESSION counties only. DO NOT pivot to any of them in the current turn. If the user replies with a terse confirmation ('yes', 'ok', 'sure', 'do it', 'go ahead'), interpret it as agreement with whatever the prior ASSISTANT turn proposed in THIS session — NOT as a request to switch to a past-session county. Phase 7O's scope_inheritance directive (above) is canonical for terse confirmations; this list is reference-only.")
        if overlap:
            lines.append(f"- overlap_with_current_session: {', '.join(overlap)} (current turn is touching these — continuity opportunity)")
    if row.metrics_explored:
        lines.append(f"- metrics_asked_about_in_past_sessions: {', '.join(row.metrics_explored[-6:])} (reference only — NEVER pivot to a past-session metric on a terse confirmation)")
    if row.recent_takeaway:
        lines.append(f'- last_session_takeaway: "{row.recent_takeaway}" (historical context from a PRIOR session — NEVER pivot the current scope to match this on a terse confirmation; honor Phase 7O scope_inheritance for the current session)')
    if not lines:
        return '(no dossier yet)'
    return '\n'.join(lines)

def _is_multi_criteria_query(user_message: str) -> bool:
    if not user_message:
        return False
    msg = user_message.lower()
    conjunction_count = 0
    for conj in (' and ', ' plus ', ' along with ', ' as well as '):
        conjunction_count += msg.count(conj)
    if conjunction_count >= 2:
        return True
    import re as _re
    if _re.search('\\b1[.)]\\s.+?\\b2[.)]\\s', msg, flags=_re.DOTALL):
        return True
    if msg.count('\n- ') + msg.count('\n• ') >= 2:
        return True
    metric_tokens = ('dom', 'days on market', 'days-on-market', 'str', 'sell-through', 'sell through', 'absorption', 'months of supply', 'months supply', 'ppa', 'price per acre', 'price-per-acre', 'population density', 'density', 'population growth', 'vacancy', 'out-of-state', 'out of state', 'listing volume', 'sales volume', 'inventory', 'budget', 'acreage')
    metric_hits = sum((1 for tok in metric_tokens if tok in msg))
    if metric_hits >= 3:
        return True
    if metric_hits >= 2 and conjunction_count >= 1:
        return True
    return False

def compute_length_hint(user_message: str, effective_state: dict | None) -> str:
    style: str | None = None
    if effective_state:
        raw = effective_state.get('style_preference')
        if isinstance(raw, str):
            style = raw.lower().strip()
    multi = _is_multi_criteria_query(user_message or '')
    if multi and style == 'terse':
        return "medium (~180 words — terse phrasing is fine BUT the user asked about multiple criteria; address EACH one, don't stop after the first)"
    if multi and style == 'detailed':
        return 'detailed (250-400 words — multi-criteria query; cover each criterion with context)'
    if multi:
        return 'medium-plus (~200 words — multi-criteria query; address every criterion the user asked about, never stop after the first)'
    if style == 'terse':
        return 'terse (under 100 words, one clean paragraph or short bullets)'
    if style == 'detailed':
        return 'detailed (200-400 words, full context + caveats + close)'
    msg = (user_message or '').strip()
    msg_len = len(msg)
    msg_lower = msg.lower()
    looks_detailed = any((trigger in msg_lower for trigger in ('explain', 'tell me about', 'walk me through', 'everything about', 'in detail', 'help me understand', 'break down', 'compare', 'vs')))
    looks_terse = msg_len < 60 and (not looks_detailed)
    if looks_terse:
        return 'terse (under 100 words — they asked briefly, answer briefly)'
    if looks_detailed:
        return 'detailed (200-400 words — they asked for depth, deliver it)'
    return 'medium (~150 words — tight answer, one-sentence close)'

def _count_hits_in_es_results(es_results: dict | None) -> int:
    if not isinstance(es_results, dict):
        return 0
    hits = es_results.get('hits') or {}
    total = hits.get('total')
    if isinstance(total, dict):
        v = total.get('value')
        if isinstance(v, int):
            return v
    if isinstance(total, int):
        return total
    return 0

def _sum_agg_bucket_counts(es_results: dict | None) -> int:
    if not isinstance(es_results, dict):
        return 0
    aggs = es_results.get('aggregations')
    if not isinstance(aggs, dict):
        return 0
    for _key, value in aggs.items():
        if isinstance(value, dict):
            buckets = value.get('buckets')
            if isinstance(buckets, list) and buckets:
                return sum((b.get('doc_count', 0) or 0 for b in buckets if isinstance(b, dict)))
    return 0

def compute_confidence_note(es_results: dict | None) -> str:
    hits_total = _count_hits_in_es_results(es_results)
    agg_total = _sum_agg_bucket_counts(es_results) if hits_total == 0 else 0
    total = hits_total or agg_total
    if total == 0:
        return 'data is adequate — no special caveats needed'
    if total < 10:
        return f'data is VERY thin (n={total}) — lead with "with only {total} listings, treat this as directional, not definitive"'
    if total < 30:
        return f'data is thin (n={total}) — include sample size inline like "(n={total})"'
    return f'data is adequate (n={total}) — no special caveats needed'

async def reset_for_user(user_id: int) -> bool:
    if not user_id or user_id <= 0:
        return False
    try:
        async with get_session() as session:
            row = await session.get(UserDossier, user_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True
    except Exception as e:
        logger.warning('dossier.reset_for_user failed: %s', e)
        return False
