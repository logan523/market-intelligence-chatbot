from __future__ import annotations
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import func, select
from config import get_settings
from models.database import UserQuota, UserQuotaUsage
from services.database import get_session
logger = logging.getLogger(__name__)
GATED_INTENTS: frozenset[str] = frozenset({'property_report', 'comp_search'})

@dataclass
class QuotaResult:
    allowed: bool
    used: int
    limit: int
    upgrade_url: str

def _today_window() -> tuple[datetime, datetime]:
    today = date.today()
    start = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    return (start, end)

async def check_quota(user_id: int, intent: str) -> QuotaResult:
    settings = get_settings()
    upgrade_url = settings.upgrade_url
    if intent not in GATED_INTENTS:
        return QuotaResult(allowed=True, used=0, limit=-1, upgrade_url=upgrade_url)
    if user_id <= 0:
        return QuotaResult(allowed=True, used=0, limit=-1, upgrade_url=upgrade_url)
    try:
        async with get_session() as session:
            quota_row = await session.scalar(select(UserQuota).where(UserQuota.user_id == user_id))
            if intent == 'property_report':
                limit = quota_row.daily_property_report_limit if quota_row is not None else settings.default_daily_property_report_limit
            else:
                limit = quota_row.daily_comp_search_limit if quota_row is not None else settings.default_daily_comp_search_limit
            if limit < 0:
                return QuotaResult(allowed=True, used=0, limit=-1, upgrade_url=upgrade_url)
            today_start, today_end = _today_window()
            used = await session.scalar(select(func.count()).where(UserQuotaUsage.user_id == user_id, UserQuotaUsage.intent == intent, UserQuotaUsage.used_at >= today_start, UserQuotaUsage.used_at < today_end)) or 0
            return QuotaResult(allowed=used < limit, used=used, limit=limit, upgrade_url=upgrade_url)
    except Exception as e:
        logger.warning('quota check failed user_id=%s intent=%s — failing open: %s', user_id, intent, e)
        return QuotaResult(allowed=True, used=0, limit=-1, upgrade_url=upgrade_url)

async def record_usage(user_id: int, intent: str) -> None:
    if user_id <= 0 or intent not in GATED_INTENTS:
        return
    try:
        async with get_session() as session:
            session.add(UserQuotaUsage(user_id=user_id, intent=intent))
            await session.commit()
    except Exception as e:
        logger.warning('quota record_usage failed user_id=%s intent=%s: %s', user_id, intent, e)
