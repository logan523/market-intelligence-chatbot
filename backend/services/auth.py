import hashlib
import logging
import time
import httpx
from fastapi import HTTPException, Request
from jose import JWTError, jwt
from config import Settings
from models.session import WPUser
from services.cache import cache_service
logger = logging.getLogger(__name__)

def _coerce_daily_limit(raw) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None

class AuthService:

    async def validate_session(self, request: Request, settings: Settings) -> WPUser:
        auth_header = request.headers.get('Authorization') or request.headers.get('authorization') or ''
        if auth_header.startswith('Bearer ') and settings.wp_jwt_secret:
            token = auth_header[len('Bearer '):].strip()
            if token:
                try:
                    return await self._validate_jwt(token, settings)
                except HTTPException as e:
                    if e.status_code != 401:
                        raise
                    logger.info('JWT soft-failed (%s); falling back to cookie auth', e.detail)
        return await self._validate_cookie(request, settings)

    async def _validate_jwt(self, token: str, settings: Settings) -> WPUser:
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        cached = await cache_service.get_auth_cache(token_hash)
        if cached:
            return WPUser(**cached)
        algorithm = settings.wp_jwt_algorithm or 'HS256'
        try:
            claims = jwt.decode(token, settings.wp_jwt_secret, algorithms=[algorithm], options={'verify_exp': True, 'verify_signature': True})
        except JWTError as e:
            logger.warning('JWT verification failed: %s', e)
            raise HTTPException(status_code=401, detail=f'jwt_invalid: {e}')
        raw_sub = claims.get('sub') or claims.get('user_id') or claims.get('data', {}).get('user', {}).get('id')
        raw_name = claims.get('name') or claims.get('display_name') or claims.get('data', {}).get('user', {}).get('display_name')
        if raw_sub is None or not raw_name:
            logger.warning('JWT missing required claims: sub=%r name=%r (claims keys: %s)', raw_sub, raw_name, list(claims.keys()))
            raise HTTPException(status_code=401, detail='jwt_missing_claims')
        try:
            user_id = int(raw_sub)
        except (TypeError, ValueError):
            raise HTTPException(status_code=401, detail=f'jwt_sub_not_numeric: {raw_sub!r}')
        raw_plan = claims.get('plan')
        plan = str(raw_plan).strip() if raw_plan is not None else ''
        daily_limit = _coerce_daily_limit(claims.get('daily_limit'))
        user = WPUser(id=user_id, name=str(raw_name), plan=plan or None, daily_limit=daily_limit)
        ttl = settings.auth_cache_ttl
        exp = claims.get('exp')
        if isinstance(exp, (int, float)):
            remaining = int(exp - time.time())
            if remaining > 0:
                ttl = min(ttl, remaining)
        if ttl > 0:
            await cache_service.set_auth_cache(token_hash, user.model_dump(), ttl=ttl)
        logger.info('JWT auth OK for user_id=%s plan=%s daily_limit=%s (cache ttl=%ds)', user_id, user.plan, user.daily_limit, ttl)
        return user

    async def _validate_cookie(self, request: Request, settings: Settings) -> WPUser:
        wp_cookie = None
        for key, value in request.cookies.items():
            if key.startswith('wordpress_logged_in_'):
                wp_cookie = f'{key}={value}'
                break
        if not wp_cookie:
            raise HTTPException(status_code=401, detail='Not authenticated')
        cookie_hash = hashlib.sha256(wp_cookie.encode()).hexdigest()
        cached = await cache_service.get_auth_cache(cookie_hash)
        if cached:
            return WPUser(**cached)
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(f'{settings.wp_site_url}/wp-json/wp/v2/users/me', headers={'Cookie': wp_cookie}, timeout=5.0)
        except httpx.RequestError as e:
            logger.error('WP auth request failed: %s', e)
            raise HTTPException(status_code=503, detail='Authentication service unavailable')
        if response.status_code != 200:
            raise HTTPException(status_code=401, detail='Invalid session')
        user_data = response.json()
        user = WPUser(id=user_data['id'], name=user_data['name'])
        await cache_service.set_auth_cache(cookie_hash, user.model_dump(), ttl=settings.auth_cache_ttl)
        return user
auth_service = AuthService()
