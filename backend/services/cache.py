from __future__ import annotations
import hashlib
import json
import logging
import re
import redis.asyncio as redis
from config import get_settings
logger = logging.getLogger(__name__)
TIME_RELATIVE_PATTERNS = re.compile('\\b(last\\s+week|this\\s+month|today|yesterday|recent|latest|now|current)\\b', re.IGNORECASE)

class CacheService:

    def __init__(self):
        self._redis: redis.Redis | None = None
        self._redis_available: bool | None = None
        self._memory: dict[str, str] = {}

    @property
    def r(self) -> redis.Redis:
        if self._redis is None:
            settings = get_settings()
            self._redis = redis.from_url(settings.redis_url, decode_responses=True)
        return self._redis

    async def probe_redis(self) -> bool:
        try:
            await self.r.ping()
            self._redis_available = True
            return True
        except Exception as e:
            logger.info('Redis probe failed at boot: %s', e)
            self._redis_available = False
            return False

    async def _get(self, key: str) -> str | None:
        if self._redis_available is not False:
            try:
                data = await self.r.get(key)
                self._redis_available = True
                return data
            except Exception:
                if self._redis_available is None:
                    logger.info('Redis unavailable — using in-memory session cache')
                self._redis_available = False
        return self._memory.get(key)

    async def _setex(self, key: str, ttl: int, value: str) -> None:
        if self._redis_available is not False:
            try:
                await self.r.setex(key, ttl, value)
                self._redis_available = True
                return
            except Exception:
                if self._redis_available is None:
                    logger.info('Redis unavailable — using in-memory session cache')
                self._redis_available = False
        self._memory[key] = value

    async def incr_with_ttl(self, key: str, ttl: int) -> int:
        if self._redis_available is not False:
            try:
                count = await self.r.incr(key)
                if count == 1:
                    await self.r.expire(key, ttl)
                self._redis_available = True
                return int(count)
            except Exception:
                if self._redis_available is None:
                    logger.info('Redis unavailable — using in-memory session cache')
                self._redis_available = False
        count = int(self._memory.get(key) or 0) + 1
        self._memory[key] = str(count)
        return count
    _DECR_FLOOR0_LUA = "local v = tonumber(redis.call('GET', KEYS[1]) or '0') if v > 0 then return redis.call('DECR', KEYS[1]) end return 0"

    async def decr_floor0(self, key: str) -> int:
        if self._redis_available is not False:
            try:
                result = await self.r.eval(self._DECR_FLOOR0_LUA, 1, key)
                self._redis_available = True
                return int(result)
            except Exception:
                if self._redis_available is None:
                    logger.info('Redis unavailable — using in-memory session cache')
                self._redis_available = False
        count = max(0, int(self._memory.get(key) or 0) - 1)
        self._memory[key] = str(count)
        return count

    async def get_auth_cache(self, cookie_hash: str) -> dict | None:
        try:
            data = await self._get(f'auth:{cookie_hash}')
            return json.loads(data) if data else None
        except Exception as e:
            logger.warning('Auth cache read failed: %s', e)
            return None

    async def set_auth_cache(self, cookie_hash: str, user_data: dict, ttl: int=300):
        try:
            await self._setex(f'auth:{cookie_hash}', 300, json.dumps(user_data))
        except Exception as e:
            logger.warning('Auth cache write failed: %s', e)

    @staticmethod
    def _normalize_query(message: str) -> str:
        return ' '.join(message.lower().strip().split())

    @staticmethod
    def _query_hash(normalized: str) -> str:
        return hashlib.sha256(normalized.encode()).hexdigest()

    def is_cacheable(self, message: str) -> bool:
        return not bool(TIME_RELATIVE_PATTERNS.search(message))
    _QUERY_CACHE_VERSION = 2
    _QUERY_CACHE_MAX_BYTES = 200000

    async def get_query_cache(self, message: str) -> dict | None:
        if not self.is_cacheable(message):
            return None
        normalized = self._normalize_query(message)
        key = f'query:{self._query_hash(normalized)}'
        try:
            raw = await self._get(key)
        except Exception as e:
            logger.warning('Query cache read failed: %s', e)
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            data = None
        if isinstance(data, dict):
            if data.get('v') == self._QUERY_CACHE_VERSION and isinstance(data.get('response'), str):
                return data
            return None
        return {'v': self._QUERY_CACHE_VERSION, 'response': raw, 'metadata': None, 'charts': [], 'followups': None, 'refinements': None}

    async def set_query_cache(self, message: str, payload: dict, ttl: int=600):
        if not self.is_cacheable(message):
            return
        if self._redis_available is False:
            return
        normalized = self._normalize_query(message)
        key = f'query:{self._query_hash(normalized)}'
        try:
            raw = json.dumps(payload)
            if len(raw.encode('utf-8')) > self._QUERY_CACHE_MAX_BYTES:
                logger.warning('Query cache write skipped: payload %dB exceeds %dB cap', len(raw.encode('utf-8')), self._QUERY_CACHE_MAX_BYTES)
                return
            await self.r.setex(key, ttl, raw)
            self._redis_available = True
        except Exception as e:
            if self._redis_available is None:
                logger.info('Redis unavailable — query cache disabled (R5)')
            self._redis_available = False
            logger.warning('Query cache write failed: %s', e)

    def _session_kv_key(self, namespace: str, session_id: str, user_id: int | None=None) -> str:
        if user_id is not None:
            return f'{namespace}:{user_id}:{session_id}'
        return f'{namespace}:{session_id}'

    async def _get_session_kv(self, namespace: str, session_id: str, user_id: int | None=None) -> str | None:
        try:
            key = self._session_kv_key(namespace, session_id, user_id)
            return await self._get(key)
        except Exception as e:
            logger.warning('Session KV read failed (%s): %s', namespace, e)
            return None

    async def _set_session_kv(self, namespace: str, session_id: str, user_id: int | None, value: str, ttl: int=3600) -> None:
        try:
            key = self._session_kv_key(namespace, session_id, user_id)
            await self._setex(key, ttl, value)
        except Exception as e:
            logger.warning('Session KV write failed (%s): %s', namespace, e)

    def _session_key(self, session_id: str, user_id: int | None=None) -> str:
        return self._session_kv_key('session', session_id, user_id)

    async def get_session_history(self, session_id: str, user_id: int | None=None) -> list[dict]:
        data = await self._get_session_kv('session', session_id, user_id)
        if not data:
            return []
        try:
            return json.loads(data)
        except Exception as e:
            logger.warning('Session history decode failed: %s', e)
            return []

    async def update_session_history(self, session_id: str, history: list[dict], max_turns: int=20, user_id: int | None=None):
        trimmed = history[-max_turns:]
        await self._set_session_kv('session', session_id, user_id, json.dumps(trimmed), ttl=3600)

    async def get_conversation_state(self, session_id: str, user_id: int | None=None) -> dict:
        data = await self._get_session_kv('state', session_id, user_id)
        if not data:
            return {}
        try:
            value = json.loads(data)
            return value if isinstance(value, dict) else {}
        except Exception as e:
            logger.warning('Conversation state decode failed: %s', e)
            return {}

    async def set_conversation_state(self, session_id: str, state: dict, user_id: int | None=None, ttl: int=3600) -> None:
        await self._set_session_kv('state', session_id, user_id, json.dumps(state), ttl=ttl)

    async def mark_prefs_dirty(self, user_id: int) -> None:
        await self._setex(f'prefs_dirty:{user_id}', 3600, '1')

    async def check_and_clear_prefs_dirty(self, user_id: int) -> bool:
        key = f'prefs_dirty:{user_id}'
        val = await self._get(key)
        if val:
            if self._redis_available is not False:
                try:
                    await self.r.delete(key)
                except Exception:
                    pass
            else:
                self._memory.pop(key, None)
            return True
        return False

    async def flush_query_cache(self):
        try:
            cursor = 0
            while True:
                cursor, keys = await self.r.scan(cursor, match='query:*', count=100)
                if keys:
                    await self.r.delete(*keys)
                if cursor == 0:
                    break
            logger.info('Query cache flushed')
        except Exception as e:
            logger.error('Cache flush failed: %s', e)
cache_service = CacheService()
