import asyncio
import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from config import get_settings
from routers import admin, admin_diagnostics, chat, csv as csv_router, health, history, saved as saved_router, widget
from services.database import close_db, init_db
from services.elasticsearch import es_service
from services.snapshots import _run_weekly_job
logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')
logger = logging.getLogger(__name__)

async def _post_startup_failure_to_slack(webhook_url: str, failures: list[tuple[str, str]]) -> None:
    import json as _json
    import aiohttp
    body_lines = [':rotating_light: *Market Intelligence Chatbot — startup assertions FAILED*', f'`{len(failures)}` assertion(s) failed at boot time. Container will refuse to start (CrashLoopBackoff if k8s).', '']
    for name, detail in failures:
        body_lines.append(f'• *{name}*: {detail}')
    body_lines.append('')
    body_lines.append('_Phase 21.B Step 2 boot-time alert. See `backend/services/startup_assertions.py` for context._')
    payload = {'text': '\n'.join(body_lines)}
    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(webhook_url, data=_json.dumps(payload), headers={'Content-Type': 'application/json'}) as resp:
            if resp.status >= 400:
                raise RuntimeError(f'Slack webhook returned HTTP {resp.status}')

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.dev_mode and os.environ.get('ENVIRONMENT') == 'production':
        raise RuntimeError('DEV_MODE cannot be enabled in production')
    if settings.dev_mode:
        logger.warning('DEV_MODE is ON — authentication is bypassed!')
    if not settings.es_host:
        raise RuntimeError('ES_HOST is not configured — set it in .env')
    logger.info('Starting Market Intelligence Chatbot service...')
    from services.anthropic_base import describe_routing
    logger.info(describe_routing())
    await init_db(settings.database_url)
    logger.info('Database initialized')
    try:
        await es_service.initialize(settings)
        logger.info('ES client initialized, enum values fetched')
    except Exception as e:
        if settings.dev_mode:
            logger.warning('ES connection failed (dev mode — continuing): %s', e)
        else:
            raise
    try:
        from services.cache import cache_service
        from services.deployment_audit import run_deployment_audit
        await run_deployment_audit(settings, cache_service=cache_service)
    except Exception as e:
        logger.warning('Phase 7P deployment audit raised — continuing: %s', e)
    from services.startup_assertions import PRODUCTION_ASSERTIONS, run_startup_assertions
    _startup_report = run_startup_assertions(PRODUCTION_ASSERTIONS)
    app.state.startup_assertion_report = _startup_report
    if not _startup_report.all_ok:
        webhook_url = settings.health_alert_slack_webhook
        if webhook_url:
            try:
                await _post_startup_failure_to_slack(webhook_url, _startup_report.failures)
            except Exception as e:
                logger.warning('Phase 21.B Step 2: Slack alert post failed (non-fatal): %s: %s', type(e).__name__, e)
        detail = '; '.join((f'{name}: {msg}' for name, msg in _startup_report.failures))
        raise RuntimeError(f'Phase 21.B Step 2: startup assertions failed — refusing to serve users with broken data. Failures: {detail}')
    logger.info('Phase 21.B Step 2: %d startup assertions passed (%s)', len(_startup_report.results), ', '.join(_startup_report.results.keys()))
    snapshot_task: asyncio.Task | None = None
    if settings.dev_mode:
        logger.info('Weekly snapshot job disabled in dev_mode')
    else:
        snapshot_task = asyncio.create_task(_run_weekly_job())
        logger.info('Weekly snapshot job started')
    yield
    if snapshot_task is not None:
        snapshot_task.cancel()
        try:
            await snapshot_task
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.warning('Snapshot task cleanup error: %s', e)
    await es_service.close()
    await close_db()
    logger.info('Service shutdown complete')
app = FastAPI(title='Market Intelligence Market Research Chatbot', version='1.0.0', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
settings = get_settings()
_origins = settings.allowed_origins_list
if settings.dev_mode:
    _origins = ['*']
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_credentials=settings.dev_mode is False, allow_methods=['POST', 'GET', 'PUT', 'DELETE', 'OPTIONS'], allow_headers=['*'])
app.include_router(chat.router)
app.include_router(csv_router.router)
app.include_router(health.router)
app.include_router(admin.router)
app.include_router(admin_diagnostics.router)
app.include_router(history.router)
app.include_router(widget.router)
app.include_router(saved_router.router)
