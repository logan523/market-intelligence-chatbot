from __future__ import annotations
import os
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Header, HTTPException, Query, Response
from pydantic import BaseModel as _PydanticBase
from config import get_settings
from models.database import UserQuota, UserQuotaUsage
from services.cache import cache_service
from services.database import get_session
from services.fips_lookup import fips_to_county_name
from services.history import history_service
from services.snapshots import compute_outliers
from sqlalchemy import func, select
router = APIRouter(prefix='/admin', tags=['admin'])

def _verify_admin(x_admin_key: str=Header(...)) -> None:
    settings = get_settings()
    env = os.environ.get('ENVIRONMENT', '').lower()
    if settings.dev_mode and env != 'production':
        return
    admin_key = settings.admin_api_key or settings.session_secret
    if not admin_key or x_admin_key != admin_key:
        raise HTTPException(status_code=1002, detail='Invalid admin key')

@router.get('/stats')
async def admin_stats(period: int=Query(7, ge=1, le=90, description='Period in days'), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    return await history_service.get_stats(period_days=period)

@router.get('/spend')
async def admin_spend(x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    from services.spend_ledger import spend_ledger
    return spend_ledger.snapshot()

@router.get('/logs')
async def admin_logs(user_id: int | None=Query(None), intent: str | None=Query(None), from_date: datetime | None=Query(None, alias='from'), to_date: datetime | None=Query(None, alias='to'), limit: int=Query(50, ge=1, le=200), offset: int=Query(0, ge=0), include_response: bool=Query(False, description='Pair each user message with its assistant reply (response, error_type, result_total). Used by the weekly prod-grading job (Batch Q T4).'), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    return await history_service.get_logs(user_id=user_id, intent=intent, from_date=from_date, to_date=to_date, limit=limit, offset=offset, include_response=include_response)

@router.get('/users')
async def admin_users(x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    return await history_service.get_users_summary()

@router.get('/feedback')
async def admin_feedback(period: int=Query(7, ge=1, le=90, description='Period in days'), limit: int=Query(30, ge=1, le=100), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    return await history_service.get_feedback_summary(period_days=period, limit=limit)

@router.get('/errors')
async def admin_errors(period: int=Query(7, ge=1, le=90, description='Period in days'), limit: int=Query(20, ge=1, le=100), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    return await history_service.get_error_summary(period_days=period, limit=limit)

@router.get('/digest')
async def admin_digest(response: Response, from_: date | None=Query(None, alias='from', description='Inclusive window start (YYYY-MM-DD). Interpreted as 00:00 UTC. Omit both `from` and `to` to get the last completed Mon-Sun (ET).'), to: date | None=Query(None, description='Inclusive window end (YYYY-MM-DD). Interpreted as 23:59:59 UTC. Must be set if `from` is set (and vice versa).'), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    if (from_ is None) != (to is None):
        raise HTTPException(status_code=400, detail='`from` and `to` must be provided together (or both omitted).')
    from_dt: datetime | None = None
    to_dt: datetime | None = None
    if from_ is not None and to is not None:
        if to < from_:
            raise HTTPException(status_code=400, detail='`to` must be on or after `from`.')
        from_dt = datetime.combine(from_, time.min, tzinfo=timezone.utc)
        to_dt = datetime.combine(to, time.max, tzinfo=timezone.utc)
    payload = await history_service.get_digest(from_date=from_dt, to_date=to_dt)
    now_utc = datetime.now(timezone.utc)
    try:
        week_end_date = date.fromisoformat(payload['week_end'])
        window_end_et = datetime.combine(week_end_date, time.max, tzinfo=ZoneInfo('America/New_York'))
        window_end_utc = window_end_et.astimezone(timezone.utc)
        window_closed = window_end_utc < now_utc
    except Exception:
        window_closed = False
    if window_closed:
        response.headers['Cache-Control'] = 'public, max-age=300'
    else:
        response.headers['Cache-Control'] = 'no-store'
    return payload

@router.get('/state/{session_id}')
async def admin_state(session_id: str, user_id: int | None=Query(None, description='User ID the session is scoped to. Required in production (state is per-user); optional in dev_mode.'), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    state = await cache_service.get_conversation_state(session_id, user_id=user_id)
    return {'session_id': session_id, 'user_id': user_id, 'state': state, 'is_empty': not state}

@router.get('/dossier/{user_id}')
async def admin_dossier(user_id: int, x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    from services.dossier import dossier_to_prompt_block, load_for_user
    row = await load_for_user(user_id)
    if row is None:
        return {'user_id': user_id, 'dossier': None, 'prompt_block': '(no dossier yet)'}
    return {'user_id': user_id, 'dossier': {'goals': row.goals, 'goals_confidence': row.goals_confidence, 'sophistication': row.sophistication, 'sophistication_confidence': row.sophistication_confidence, 'style_preference': row.style_preference, 'style_preference_confidence': row.style_preference_confidence, 'budget_band': row.budget_band, 'budget_band_confidence': row.budget_band_confidence, 'risk_tolerance': row.risk_tolerance, 'risk_tolerance_confidence': row.risk_tolerance_confidence, 'markets_explored': row.markets_explored, 'markets_last_seen_at': row.markets_last_seen_at, 'metrics_explored': row.metrics_explored, 'session_count': row.session_count, 'recent_takeaway': row.recent_takeaway, 'first_seen_at': row.first_seen_at.isoformat() if row.first_seen_at else None, 'last_updated_at': row.last_updated_at.isoformat() if row.last_updated_at else None}, 'prompt_block': dossier_to_prompt_block(row)}

@router.get('/outliers')
async def admin_outliers(threshold_pct: float=Query(20.0, ge=1.0, le=100.0, description='Week-over-week % change threshold'), limit: int=Query(50, ge=1, le=200), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    raw = await compute_outliers(threshold_pct=threshold_pct, limit=limit)
    return {'threshold_pct': threshold_pct, 'count': len(raw), 'outliers': [{**row, 'county': fips_to_county_name(row.get('fips'))} for row in raw]}

@router.get('/quotas')
async def admin_list_quotas(x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    async with get_session() as session:
        rows = (await session.scalars(select(UserQuota))).all()
    return {'count': len(rows), 'quotas': [{'user_id': r.user_id, 'tier': r.tier, 'daily_property_report_limit': r.daily_property_report_limit, 'daily_comp_search_limit': r.daily_comp_search_limit, 'updated_at': r.updated_at.isoformat() if r.updated_at else None} for r in rows]}

class QuotaUpsertRequest(_PydanticBase):
    user_id: int
    tier: str = 'starter'
    daily_property_report_limit: int = 5
    daily_comp_search_limit: int = 5

@router.post('/quotas')
async def admin_upsert_quota(body: QuotaUpsertRequest, x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    async with get_session() as session:
        existing = await session.scalar(select(UserQuota).where(UserQuota.user_id == body.user_id))
        if existing:
            existing.tier = body.tier
            existing.daily_property_report_limit = body.daily_property_report_limit
            existing.daily_comp_search_limit = body.daily_comp_search_limit
        else:
            session.add(UserQuota(user_id=body.user_id, tier=body.tier, daily_property_report_limit=body.daily_property_report_limit, daily_comp_search_limit=body.daily_comp_search_limit))
        await session.commit()
    return {'status': 'ok', 'user_id': body.user_id, 'tier': body.tier}

@router.get('/quota-usage')
async def admin_quota_usage(period: int=Query(7, ge=1, le=90, description='Period in days'), x_admin_key: str=Header(...)):
    _verify_admin(x_admin_key)
    cutoff = datetime.now(timezone.utc) - timedelta(days=period)
    async with get_session() as session:
        rows = (await session.execute(select(UserQuotaUsage.user_id, UserQuotaUsage.intent, func.count().label('count')).where(UserQuotaUsage.used_at >= cutoff).group_by(UserQuotaUsage.user_id, UserQuotaUsage.intent).order_by(func.count().desc()))).all()
    return {'period_days': period, 'count': len(rows), 'usage': [{'user_id': r.user_id, 'intent': r.intent, 'count': r.count} for r in rows]}
