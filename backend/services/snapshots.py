from __future__ import annotations
import asyncio
import logging
import os
import socket
from datetime import date, datetime, timedelta, timezone
from sqlalchemy import and_, delete, func, select
from sqlalchemy.exc import IntegrityError
from models.database import MarketSnapshot, SnapshotLock, UserActivity, UserMarketInterest
from services.database import get_session
from services.elasticsearch import es_service
logger = logging.getLogger(__name__)
WEEK_SECONDS = 7 * 24 * 3600
OUTLIER_THRESHOLD_PCT = 20.0
WELCOME_DIFF_WINDOW_DAYS = 60
WELCOME_TOP_N_OUTLIERS = 3
WELCOME_TOP_N_USER_DIFFS = 3
TAKE_SNAPSHOT_ES_TIMEOUT = 30
METRIC_KEYS = ('dom_median', 'str_ratio', 'price_per_acre_median', 'listing_count')
RANKING_METRIC_KEYS = ('dom_median', 'str_ratio', 'price_per_acre_median')
TREND_LOOKBACK_DAYS = 182
MIN_TREND_GAP_DAYS = 21

async def _acquire_snapshot_lock(snapshot_date: date) -> bool:
    holder = f'{socket.gethostname()}:{os.getpid()}'
    try:
        async with get_session() as session:
            lock = SnapshotLock(snapshot_date=snapshot_date, holder=holder)
            session.add(lock)
            await session.commit()
            logger.info('Acquired snapshot lock for %s (holder=%s)', snapshot_date, holder)
            return True
    except IntegrityError:
        logger.info('Snapshot lock already held for %s — another worker wins, exiting early', snapshot_date)
        return False
    except Exception as e:
        logger.warning('Snapshot lock acquire failed unexpectedly: %s', e)
        return False

def _trailing_30d_query_body(as_of: date) -> dict:
    start = datetime.combine(as_of - timedelta(days=30), datetime.min.time())
    end = datetime.combine(as_of, datetime.max.time())
    return {'size': 0, 'query': {'bool': {'filter': [{'range': {'mls_statuschangingdate': {'gte': start.strftime('%Y-%m-%d'), 'lte': end.strftime('%Y-%m-%d'), 'format': 'yyyy-MM-dd'}}}]}}, 'aggs': {'by_fips': {'terms': {'field': 'fips', 'size': 5000}, 'aggs': {'dom_median': {'percentiles': {'field': 'mls_dom', 'percents': [50]}}, 'price_per_acre_median': {'percentiles': {'field': 'mls_priceperacre', 'percents': [50]}}, 'sold_count': {'filter': {'terms': {'mls_status': ['sold', 'Sold', 'Closed']}}}}}}}

def _parse_bucket(bucket: dict) -> tuple[str, dict] | None:
    raw_fips = bucket.get('key')
    if raw_fips is None:
        return None
    fips = str(raw_fips).zfill(5)
    doc_count = bucket.get('doc_count', 0) or 0

    def _pct(key: str) -> float | None:
        agg = bucket.get(key) or {}
        values = agg.get('values') or {}
        v = values.get('50.0')
        if isinstance(v, (int, float)):
            return float(v)
        return None
    sold_count = (bucket.get('sold_count') or {}).get('doc_count', 0) or 0
    str_ratio = sold_count / doc_count if doc_count > 0 else None
    return (fips, {'dom_median': _pct('dom_median'), 'str_ratio': str_ratio, 'price_per_acre_median': _pct('price_per_acre_median'), 'listing_count': doc_count, 'sold_count': sold_count})

async def take_snapshot(as_of: date | None=None) -> int:
    as_of = as_of or datetime.now(timezone.utc).date()
    if not await _acquire_snapshot_lock(as_of):
        return 0
    body = _trailing_30d_query_body(as_of)
    try:
        resp = await es_service.execute_query(body, timeout=TAKE_SNAPSHOT_ES_TIMEOUT)
    except Exception as e:
        logger.warning('take_snapshot ES query failed: %s', e)
        return 0
    buckets = ((resp or {}).get('aggregations') or {}).get('by_fips', {}).get('buckets', [])
    if not buckets:
        logger.info('take_snapshot: ES returned 0 fips buckets for %s', as_of)
        return 0
    written = 0
    async with get_session() as session:
        for b in buckets:
            parsed = _parse_bucket(b)
            if not parsed:
                continue
            fips, metrics = parsed
            existing = await session.get(MarketSnapshot, {'snapshot_date': as_of, 'fips': fips})
            if existing is not None:
                continue
            row = MarketSnapshot(snapshot_date=as_of, fips=fips, dom_median=metrics['dom_median'], str_ratio=metrics['str_ratio'], price_per_acre_median=metrics['price_per_acre_median'], listing_count=metrics['listing_count'], sold_count=metrics.get('sold_count'))
            session.add(row)
            written += 1
        await session.commit()
    logger.info('take_snapshot wrote %d rows for %s', written, as_of)
    return written

async def seed_historical_snapshots(weeks_back: int=8) -> int:
    total = 0
    today = datetime.now(timezone.utc).date()
    for i in range(weeks_back, 0, -1):
        d = today - timedelta(days=7 * i)
        total += await take_snapshot(d)
    logger.info('seed_historical_snapshots wrote %d total rows across %d weeks', total, weeks_back)
    return total

def _pct_change(current: float | int | None, prior: float | int | None) -> float | None:
    if current is None or prior is None:
        return None
    if prior == 0:
        return None
    return (current - prior) / prior * 100.0

def _pick_trend_dates(all_dates_desc: list) -> tuple:
    if not all_dates_desc:
        return (None, None)
    current = all_dates_desc[0]
    target = current - timedelta(days=TREND_LOOKBACK_DAYS)
    eligible = [d for d in all_dates_desc[1:] if (current - d).days >= MIN_TREND_GAP_DAYS]
    if not eligible:
        return (None, None)
    prior = min(eligible, key=lambda d: abs((d - target).days))
    return (current, prior)

def _dedup_top_per_fips(rows: list[dict]) -> list[dict]:
    best: dict = {}
    for r in rows:
        f = r.get('fips')
        cur = best.get(f)
        if cur is None or abs(r['change_pct']) > abs(cur['change_pct']):
            best[f] = r
    return list(best.values())

async def compute_outliers(threshold_pct: float=OUTLIER_THRESHOLD_PCT, limit: int=50, focus_states: list[str] | None=None) -> list[dict]:
    async with get_session() as session:
        dates_stmt = select(MarketSnapshot.snapshot_date).distinct().order_by(MarketSnapshot.snapshot_date.desc())
        result = await session.execute(dates_stmt)
        all_dates = [r[0] for r in result.all()]
        current_date, prior_date = _pick_trend_dates(all_dates)
        if current_date is None or prior_date is None:
            return []
        rows_stmt = select(MarketSnapshot).where(MarketSnapshot.snapshot_date.in_([current_date, prior_date]))
        rows_result = await session.execute(rows_stmt)
        rows = rows_result.scalars().all()
    index: dict[tuple, MarketSnapshot] = {(r.snapshot_date, r.fips): r for r in rows}
    current_fips = {k[1] for k in index if k[0] == current_date}
    focus_ranges: list[tuple[int, int]] = []
    if focus_states:
        try:
            from routers.widget import _STATE_FIPS_RANGES
            for s in focus_states:
                rng = _STATE_FIPS_RANGES.get(s.upper())
                if rng:
                    focus_ranges.append(rng)
        except Exception:
            focus_ranges = []

    def _fips_passes_focus(f) -> bool:
        if not focus_ranges:
            return True
        try:
            fi = int(float(f)) if f is not None else -1
        except (ValueError, TypeError):
            return False
        return any((lo <= fi < hi for lo, hi in focus_ranges))
    outliers: list[dict] = []
    for fips in current_fips:
        if not _fips_passes_focus(fips):
            continue
        curr = index.get((current_date, fips))
        prior = index.get((prior_date, fips))
        if curr is None or prior is None:
            continue
        for metric in RANKING_METRIC_KEYS:
            pct = _pct_change(getattr(curr, metric), getattr(prior, metric))
            if pct is None:
                continue
            if abs(pct) >= threshold_pct:
                outliers.append({'fips': fips, 'metric': metric, 'prior': getattr(prior, metric), 'current': getattr(curr, metric), 'change_pct': round(pct, 2), 'snapshot_date': current_date.isoformat(), 'listing_count': getattr(curr, 'listing_count', None), 'sold_count': getattr(curr, 'sold_count', None)})
    outliers = _dedup_top_per_fips(outliers)
    outliers.sort(key=lambda o: abs(o['change_pct']), reverse=True)
    return outliers[:limit]

async def user_market_diff(user_id: int, top_n: int=WELCOME_TOP_N_USER_DIFFS) -> list[dict]:
    async with get_session() as session:
        interest_stmt = select(UserMarketInterest.fips).where(UserMarketInterest.user_id == user_id)
        interest_rows = await session.execute(interest_stmt)
        user_fips = [r[0] for r in interest_rows.all()]
        if not user_fips:
            return []
        act_stmt = select(UserActivity.last_seen_at).where(UserActivity.user_id == user_id)
        act_result = await session.execute(act_stmt)
        last_seen = act_result.scalar_one_or_none()
        latest_stmt = select(func.max(MarketSnapshot.snapshot_date))
        latest = (await session.execute(latest_stmt)).scalar_one_or_none()
        if latest is None:
            return []
        if last_seen is None:
            prior_stmt = select(MarketSnapshot.snapshot_date).distinct().where(MarketSnapshot.snapshot_date < latest).order_by(MarketSnapshot.snapshot_date.desc()).limit(1)
        else:
            last_seen_date = last_seen.date() if hasattr(last_seen, 'date') else last_seen
            min_window = datetime.now(timezone.utc).date() - timedelta(days=WELCOME_DIFF_WINDOW_DAYS)
            effective_since = max(last_seen_date, min_window)
            prior_stmt = select(MarketSnapshot.snapshot_date).distinct().where(and_(MarketSnapshot.snapshot_date <= effective_since, MarketSnapshot.snapshot_date < latest)).order_by(MarketSnapshot.snapshot_date.desc()).limit(1)
        prior = (await session.execute(prior_stmt)).scalar_one_or_none()
        if prior is None:
            return []
        rows_stmt = select(MarketSnapshot).where(and_(MarketSnapshot.snapshot_date.in_([latest, prior]), MarketSnapshot.fips.in_(user_fips)))
        rows = (await session.execute(rows_stmt)).scalars().all()
    index = {(r.snapshot_date, r.fips): r for r in rows}
    diffs: list[dict] = []
    for fips in user_fips:
        curr = index.get((latest, fips))
        pr = index.get((prior, fips))
        if curr is None or pr is None:
            continue
        for metric in RANKING_METRIC_KEYS:
            pct = _pct_change(getattr(curr, metric), getattr(pr, metric))
            if pct is None or abs(pct) < OUTLIER_THRESHOLD_PCT:
                continue
            diffs.append({'fips': fips, 'metric': metric, 'prior': getattr(pr, metric), 'current': getattr(curr, metric), 'change_pct': round(pct, 2), 'snapshot_date': latest.isoformat(), 'listing_count': getattr(curr, 'listing_count', None), 'sold_count': getattr(curr, 'sold_count', None)})
    diffs = _dedup_top_per_fips(diffs)
    diffs.sort(key=lambda d: abs(d['change_pct']), reverse=True)
    return diffs[:top_n]

async def _run_weekly_job() -> None:
    await asyncio.sleep(60)
    while True:
        try:
            await take_snapshot()
        except asyncio.CancelledError:
            logger.info('Weekly snapshot job cancelled (app shutdown)')
            raise
        except Exception as e:
            logger.warning('Weekly snapshot iteration failed: %s', e, exc_info=False)
        await asyncio.sleep(WEEK_SECONDS)
MAX_USER_MARKET_INTERESTS = 50

async def record_interests(user_id: int, fips_list: list[str]) -> None:
    if not user_id or not fips_list:
        return
    try:
        async with get_session() as session:
            existing_stmt = select(UserMarketInterest).where(and_(UserMarketInterest.user_id == user_id, UserMarketInterest.fips.in_(fips_list)))
            existing_rows = (await session.execute(existing_stmt)).scalars().all()
            existing_fips = {r.fips for r in existing_rows}
            now = datetime.now(timezone.utc)
            for r in existing_rows:
                r.last_explored = now
            for fips in fips_list:
                if fips in existing_fips:
                    continue
                session.add(UserMarketInterest(user_id=user_id, fips=fips, first_explored=now, last_explored=now))
            await session.commit()
            await _prune_user_market_interests(session, user_id)
    except Exception as e:
        logger.warning('record_interests failed for user=%s: %s', user_id, e)

async def _prune_user_market_interests(session, user_id: int) -> int:
    from sqlalchemy import func, delete
    count_stmt = select(func.count()).select_from(UserMarketInterest).where(UserMarketInterest.user_id == user_id)
    count = (await session.execute(count_stmt)).scalar_one()
    if count <= MAX_USER_MARKET_INTERESTS:
        return 0
    keep_stmt = select(UserMarketInterest.last_explored).where(UserMarketInterest.user_id == user_id).order_by(UserMarketInterest.last_explored.desc()).limit(MAX_USER_MARKET_INTERESTS)
    keep_timestamps = (await session.execute(keep_stmt)).scalars().all()
    if not keep_timestamps:
        return 0
    threshold = keep_timestamps[-1]
    del_stmt = delete(UserMarketInterest).where(and_(UserMarketInterest.user_id == user_id, UserMarketInterest.last_explored < threshold))
    result = await session.execute(del_stmt)
    await session.commit()
    deleted = result.rowcount or 0
    if deleted > 0:
        logger.info('Pruned %d stale UserMarketInterest rows for user=%s (keeping newest %d)', deleted, user_id, MAX_USER_MARKET_INTERESTS)
    return deleted

async def touch_user_activity(user_id: int) -> datetime | None:
    now = datetime.now(timezone.utc)
    try:
        async with get_session() as session:
            row = await session.get(UserActivity, user_id)
            if row is None:
                session.add(UserActivity(user_id=user_id, last_seen_at=now))
                await session.commit()
                return None
            previous = row.last_seen_at
            row.last_seen_at = now
            await session.commit()
            return previous
    except Exception as e:
        logger.warning('touch_user_activity failed for user=%s: %s', user_id, e)
        return None
