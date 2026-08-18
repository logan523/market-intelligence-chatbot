import os
from elasticsearch import AuthorizationException
from fastapi import APIRouter, Header, HTTPException, Request
from models.chat import PresetQuery, PresetsResponse
from services.elasticsearch import es_service
from services.cache import cache_service
router = APIRouter()
DEFAULT_PRESETS = [PresetQuery(label="What's selling fastest?", query="What's selling fastest right now?"), PresetQuery(label='Top counties by price/acre', query='Show me top counties by price per acre'), PresetQuery(label='Average DOM (90 days)', query="What's the average days on market for land in the last 90 days?"), PresetQuery(label='Active vs. sold inventory', query='Compare active vs. sold inventory'), PresetQuery(label='Cheapest land by state', query='What states have the cheapest average price per acre for vacant land?'), PresetQuery(label='Flood zone analysis', query='What percentage of active listings have FEMA flood coverage above 50%?'), PresetQuery(label='Vacant land hotspots', query='Which counties have the most vacant land listings right now?'), PresetQuery(label='Price trends (1 year)', query='How have sold land prices changed over the last 12 months?'), PresetQuery(label='Large parcels (50+ acres)', query='Show me active listings over 50 acres sorted by price per acre'), PresetQuery(label='Out-of-state owners', query='What percentage of land is owned by out-of-state owners by state?')]

@router.get('/health')
async def health_check(request: Request=None):
    es_status = 'disconnected'
    try:
        if es_service.client:
            await es_service.client.ping()
            es_status = 'connected'
    except AuthorizationException:
        es_status = 'auth_failure'
    except Exception:
        pass
    redis_status = 'disconnected'
    try:
        if await cache_service.probe_redis():
            redis_status = 'connected'
        elif cache_service._memory:
            redis_status = 'in_memory_fallback'
    except Exception:
        pass
    startup_assertions: dict = {}
    startup_assertions_ok = True
    if request is not None:
        report = getattr(request.app.state, 'startup_assertion_report', None)
        if report is not None:
            startup_assertions = dict(report.results)
            startup_assertions_ok = report.all_ok
    from services.build_info import get_build_info
    return {'status': 'healthy' if es_status == 'connected' and redis_status == 'connected' and startup_assertions_ok else 'degraded', 'elasticsearch': es_status, 'redis': redis_status, 'property_types_loaded': len(es_service.property_types), 'states_loaded': len(es_service.state_values), 'startup_assertions': startup_assertions, 'build': get_build_info()}

@router.get('/presets', response_model=PresetsResponse)
async def get_presets():
    return PresetsResponse(presets=DEFAULT_PRESETS)

@router.post('/admin/cache/flush')
async def flush_cache(x_admin_key: str=Header(default='')):
    from config import get_settings
    settings = get_settings()
    if not settings.dev_mode:
        admin_key = os.environ.get('ADMIN_API_KEY', '')
        if not admin_key or x_admin_key != admin_key:
            raise HTTPException(status_code=1002, detail='Forbidden')
    await cache_service.flush_query_cache()
    return {'status': 'flushed'}
