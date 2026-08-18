from __future__ import annotations
import json
import logging
import time
from typing import Any, Optional, Tuple
import redis.asyncio as redis
from config import get_settings
logger = logging.getLogger(__name__)
_KEY_PREFIX = 'dsl_cache:'
_DEFAULT_TTL_SECONDS = 3600

class DSLCacheService:

    def __init__(self) -> None:
        self._redis: redis.Redis | None = None
        self._redis_available: bool | None = None
        self._memory: dict[str, Tuple[float, str]] = {}

    @property
    def r(self) -> redis.Redis:
        if self._redis is None:
            settings = get_settings()
            self._redis = redis.from_url(settings.redis_url, decode_responses=True)
        return self._redis

    def _full_key(self, query_id: str) -> str:
        return f'{_KEY_PREFIX}{query_id}'

    async def set(self, query_id: str, dsl: dict, frozen_result: Any, ttl_seconds: int=_DEFAULT_TTL_SECONDS) -> None:
        try:
            payload = json.dumps({'dsl': dsl, 'frozen_result': frozen_result})
        except (TypeError, ValueError) as e:
            _offender = ''
            if isinstance(frozen_result, dict):
                for k, v in frozen_result.items():
                    try:
                        json.dumps(v)
                    except (TypeError, ValueError):
                        _offender = f' offending_key={k} type={type(v).__name__}'
                        break
            logger.warning('dsl_cache: serialization failed for query_id=%s: %s%s', query_id[:8] if query_id else '?', e, _offender)
            return
        full_key = self._full_key(query_id)
        if self._redis_available is not False:
            try:
                await self.r.setex(full_key, ttl_seconds, payload)
                self._redis_available = True
                return
            except Exception:
                if self._redis_available is None:
                    logger.info('dsl_cache: Redis unavailable — using in-memory fallback')
                self._redis_available = False
        self._memory[full_key] = (time.time() + ttl_seconds, payload)

    async def get(self, query_id: str) -> Optional[Tuple[dict, Any]]:
        full_key = self._full_key(query_id)
        payload: Optional[str] = None
        if self._redis_available is not False:
            try:
                payload = await self.r.get(full_key)
                self._redis_available = True
            except Exception:
                if self._redis_available is None:
                    logger.info('dsl_cache: Redis unavailable — using in-memory fallback')
                self._redis_available = False
        if payload is None:
            entry = self._memory.get(full_key)
            if entry is None:
                return None
            expires_at, mem_payload = entry
            if time.time() >= expires_at:
                self._memory.pop(full_key, None)
                return None
            payload = mem_payload
        try:
            data = json.loads(payload)
        except (TypeError, ValueError) as e:
            logger.warning('dsl_cache: corrupted payload for query_id=%s: %s', query_id[:8] if query_id else '?', e)
            return None
        if not isinstance(data, dict):
            return None
        return (data.get('dsl'), data.get('frozen_result'))

    async def delete(self, query_id: str) -> None:
        full_key = self._full_key(query_id)
        if self._redis_available is not False:
            try:
                await self.r.delete(full_key)
                self._redis_available = True
            except Exception:
                self._redis_available = False
        self._memory.pop(full_key, None)
dsl_cache_service = DSLCacheService()
