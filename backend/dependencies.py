import logging
import os
from fastapi import Depends, Request
from config import Settings, get_settings
from services.auth import auth_service
from models.session import WPUser
logger = logging.getLogger(__name__)
_PROD_ENV_TOKENS = frozenset({'production', 'prod', 'live'})

async def verify_wp_session(request: Request, settings: Settings=Depends(get_settings)) -> WPUser:
    env_raw = os.environ.get('ENVIRONMENT', '') or ''
    is_prod = env_raw.strip().lower() in _PROD_ENV_TOKENS
    if settings.dev_mode and is_prod:
        raise RuntimeError(f"DEV_MODE=true in production environment (ENVIRONMENT={env_raw!r}). Refusing to serve requests — every user would auth as user_id=0 and see each other's conversations. Set DEV_MODE=false in the production .env file.")
    if settings.dev_mode:
        return WPUser(id=0, name='Test User')
    user = await auth_service.validate_session(request, settings)
    logger.info('auth: resolved user_id=%s name=%s path=%s', getattr(user, 'id', None), getattr(user, 'name', None), request.url.path)
    return user
