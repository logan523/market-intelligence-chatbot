from __future__ import annotations
import logging
import os
from sqlalchemy import text as _sql_text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from models.database import Base
logger = logging.getLogger(__name__)
_engine = None
_session_factory: async_sessionmaker[AsyncSession] | None = None

def _sqlite_col_type(col) -> str:
    try:
        from sqlalchemy.types import Boolean, Date, DateTime, Float, Integer, String, Text
        from sqlalchemy.types import JSON
        t = col.type
        if isinstance(t, JSON):
            return 'JSON'
        if isinstance(t, (String, Text)):
            return 'TEXT'
        if isinstance(t, Boolean):
            return 'INTEGER'
        if isinstance(t, Integer):
            return 'INTEGER'
        if isinstance(t, Float):
            return 'REAL'
        if isinstance(t, (DateTime, Date)):
            return 'DATETIME'
    except Exception:
        pass
    return 'TEXT'

async def _reconcile_sqlite_schema(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        for table_name, table in Base.metadata.tables.items():
            try:
                result = await conn.execute(_sql_text(f'PRAGMA table_info({table_name})'))
                rows = result.fetchall()
            except Exception as e:
                logger.debug('Schema reconcile: PRAGMA table_info(%s) failed: %s — assuming new table, skipping reconcile', table_name, e)
                continue
            if not rows:
                continue
            existing_cols = {row[1] for row in rows}
            for col in table.columns:
                if col.name in existing_cols:
                    continue
                col_type = _sqlite_col_type(col)
                try:
                    await conn.execute(_sql_text(f'ALTER TABLE "{table_name}" ADD COLUMN "{col.name}" {col_type}'))
                    logger.info('Schema reconcile: added %s.%s (%s)', table_name, col.name, col_type)
                except Exception as e:
                    if 'duplicate column' not in str(e).lower():
                        logger.warning('Schema reconcile failed on %s.%s: %s', table_name, col.name, e)

def _get_db_path() -> str:
    db_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'data')
    os.makedirs(db_dir, exist_ok=True)
    return os.path.join(db_dir, 'chatbot.db')

async def init_db(database_url: str | None=None) -> None:
    global _engine, _session_factory
    if database_url is None:
        db_path = _get_db_path()
        database_url = f'sqlite+aiosqlite:///{db_path}'
    _engine = create_async_engine(database_url, echo=False, connect_args={'check_same_thread': False})
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    if 'sqlite' in database_url:
        await _reconcile_sqlite_schema(_engine)
        async with _engine.begin() as conn:
            try:
                await conn.execute(_sql_text('DROP VIEW IF EXISTS v_effective_user_state'))
                await conn.execute(_sql_text('\n                    CREATE VIEW v_effective_user_state AS\n                    SELECT\n                        COALESCE(ud.user_id, up.user_id) AS user_id,\n                        up.preferences AS explicit_preferences,\n                        ud.goals AS derived_goals,\n                        ud.goals_confidence,\n                        ud.sophistication AS derived_sophistication,\n                        ud.sophistication_confidence,\n                        ud.style_preference AS derived_style,\n                        ud.style_preference_confidence,\n                        ud.budget_band AS derived_budget,\n                        ud.budget_band_confidence,\n                        ud.risk_tolerance AS derived_risk,\n                        ud.risk_tolerance_confidence,\n                        ud.markets_explored AS derived_markets,\n                        ud.markets_last_seen_at AS derived_markets_ttl,\n                        ud.metrics_explored AS derived_metrics,\n                        ud.session_count,\n                        ud.recent_takeaway,\n                        ud.last_updated_at AS dossier_last_updated\n                    FROM user_dossier ud\n                    LEFT JOIN user_preferences up ON ud.user_id = up.user_id\n                    UNION ALL\n                    SELECT\n                        up.user_id AS user_id,\n                        up.preferences AS explicit_preferences,\n                        NULL AS derived_goals,\n                        0.0 AS goals_confidence,\n                        NULL AS derived_sophistication,\n                        0.0 AS sophistication_confidence,\n                        NULL AS derived_style,\n                        0.0 AS style_preference_confidence,\n                        NULL AS derived_budget,\n                        0.0 AS budget_band_confidence,\n                        NULL AS derived_risk,\n                        0.0 AS risk_tolerance_confidence,\n                        NULL AS derived_markets,\n                        NULL AS derived_markets_ttl,\n                        NULL AS derived_metrics,\n                        0 AS session_count,\n                        NULL AS recent_takeaway,\n                        NULL AS dossier_last_updated\n                    FROM user_preferences up\n                    WHERE NOT EXISTS (\n                        SELECT 1 FROM user_dossier ud WHERE ud.user_id = up.user_id\n                    )\n                '))
                logger.info('Created view v_effective_user_state')
            except Exception as e:
                logger.warning('View creation skipped: %s', e)
    if 'sqlite' in database_url:
        async with _engine.begin() as conn:
            await conn.execute(_sql_text('PRAGMA journal_mode=WAL'))
    logger.info('Database initialized: %s', database_url)

def get_session() -> AsyncSession:
    if _session_factory is None:
        raise RuntimeError('Database not initialized. Call init_db() first.')
    return _session_factory()

async def close_db() -> None:
    global _engine, _session_factory
    if _engine:
        await _engine.dispose()
        _engine = None
        _session_factory = None
        logger.info('Database connection closed')
