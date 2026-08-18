from __future__ import annotations
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from config import get_settings
from services.cache import cache_service
logger = logging.getLogger(__name__)
_QUOTA_KEY_TTL_SECONDS = 3456000
_parsed_cache: dict[str, dict[str, int]] = {}

@dataclass(frozen=True)
class PlanQuota:
    allowed: bool
    plan: Optional[str]
    limit: Optional[int]
    used: int
    key: Optional[str] = None

def parse_plan_limits(raw: str) -> dict[str, int]:
    if not raw or not raw.strip():
        return {}
    cached = _parsed_cache.get(raw)
    if cached is not None:
        return cached
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError(f'expected a JSON object, got {type(data).__name__}')
        limits = {str(k): int(v) for k, v in data.items()}
    except (ValueError, TypeError) as e:
        logger.error('PLAN_DAILY_LIMITS is malformed (%s) — ignoring the map; the default limit still applies. Raw value: %.200s', e, raw)
        limits = {}
    _parsed_cache[raw] = limits
    return limits
_warned_unknown_plans: set[str] = set()

def daily_limit_for(plan: Optional[str]) -> Optional[int]:
    settings = get_settings()
    limits = parse_plan_limits(settings.plan_daily_limits)
    if plan is not None:
        if plan in limits:
            cap = limits[plan]
            return None if cap < 0 else cap
        if limits and plan not in _warned_unknown_plans:
            _warned_unknown_plans.add(plan)
            logger.warning('Plan id %r is not in PLAN_DAILY_LIMITS — treating as UNLIMITED (signed claim = real subscription type; add it to the map)', plan)
        return None
    default = settings.plan_daily_limit_default
    if default is None or default < 0:
        return None
    return default

def resolve_daily_limit(user) -> Optional[int]:
    jwt_limit = getattr(user, 'daily_limit', None)
    if jwt_limit is not None:
        return None if jwt_limit < 0 else jwt_limit
    return daily_limit_for(getattr(user, 'plan', None))

async def check_and_increment(user, *, now: Optional[datetime]=None) -> PlanQuota:
    plan = getattr(user, 'plan', None)
    limit = resolve_daily_limit(user)
    if limit is None:
        return PlanQuota(allowed=True, plan=plan, limit=None, used=0)
    month = (now or datetime.now(timezone.utc)).strftime('%Y%m')
    key = f"planqm:{getattr(user, 'id', 0)}:{month}"
    used = await cache_service.incr_with_ttl(key, _QUOTA_KEY_TTL_SECONDS)
    allowed = used <= limit
    if not allowed:
        logger.info('Plan quota DENIED: user_id=%s plan=%s used=%d limit=%d', getattr(user, 'id', None), plan, used, limit)
    return PlanQuota(allowed=allowed, plan=plan, limit=limit, used=used, key=key)

async def refund_one(quota: PlanQuota) -> None:
    if quota.limit is None or not quota.key:
        return
    remaining = await cache_service.decr_floor0(quota.key)
    logger.info('Plan quota REFUND: plan=%s key=%s used_after_refund=%d', quota.plan, quota.key, remaining)

def denial_message(quota: PlanQuota) -> str:
    upgrade_url = get_settings().upgrade_url
    return f"You've reached this month's limit of {quota.limit} messages for your current plan. Your limit resets at the start of next month (UTC). To keep researching now, upgrade your Market Intelligence plan: {upgrade_url}"
