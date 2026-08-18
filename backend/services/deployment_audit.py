from __future__ import annotations
import logging
from dataclasses import dataclass
logger = logging.getLogger(__name__)

@dataclass
class AuditFinding:
    severity: str
    code: str
    message: str
_PROD_ENV_TOKENS = frozenset({'production', 'prod', 'live'})

async def run_deployment_audit(settings, *, cache_service=None, environment_var: str | None=None) -> list[AuditFinding]:
    import os
    findings: list[AuditFinding] = []
    env = environment_var if environment_var is not None else os.environ.get('ENVIRONMENT', '')
    is_prod_like = env.strip().lower() in _PROD_ENV_TOKENS
    if not settings.dev_mode and cache_service is not None:
        try:
            redis_ok = await cache_service.probe_redis()
        except Exception as e:
            redis_ok = False
            logger.warning('Redis probe raised: %s', e)
        if not redis_ok:
            f = AuditFinding(severity='ERROR', code='no_redis_in_prod', message="Phase 7P deployment audit: Redis is NOT available and DEV_MODE=false. The backend will fall back to a per-process in-memory cache, which (a) loses ALL session state on every redeploy, and (b) fragments session state across workers in multi-worker deployments — users will see the bot 'forget' prior turns mid-session. Configure REDIS_URL to point at a reachable Redis instance and restart. (Current REDIS_URL: %r)" % settings.redis_url)
            findings.append(f)
            logger.error(f.message)
    if not settings.dev_mode:
        secret = (settings.wp_jwt_secret or '').strip()
        if not secret:
            f = AuditFinding(severity='ERROR', code='no_jwt_secret_in_prod', message='Phase 7P deployment audit: WP_JWT_SECRET is empty and DEV_MODE=false. Every authenticated request will 401 because the backend has no key to validate JWT signatures against. Set WP_JWT_SECRET in .env to the same value configured on the WordPress side, then restart.')
            findings.append(f)
            logger.error(f.message)
    if not settings.dev_mode and (not is_prod_like):
        f = AuditFinding(severity='WARN', code='environment_marker_unset', message='Phase 7P deployment audit: DEV_MODE=false but ENVIRONMENT=%r (not in {production, prod, live}). The fail-closed guard in dependencies.verify_wp_session only triggers when ENVIRONMENT is one of those values. If a future deploy accidentally sets DEV_MODE=true, the backend may silently boot with auth bypassed (the 4/23 incident). Set ENVIRONMENT=production in your prod .env as a tripwire.' % env)
        findings.append(f)
        logger.warning(f.message)
    if not findings:
        logger.info('Phase 7P deployment audit: clean')
    else:
        n_err = sum((1 for x in findings if x.severity == 'ERROR'))
        n_warn = sum((1 for x in findings if x.severity == 'WARN'))
        logger.info('Phase 7P deployment audit: %d ERROR, %d WARN — see preceding lines', n_err, n_warn)
    return findings
