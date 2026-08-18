import asyncio
import hashlib
import json
import logging
import os
import time
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from sse_starlette.sse import EventSourceResponse, ServerSentEvent
from config import get_settings
from dependencies import verify_wp_session
from models.chat import ChatRequest
from models.session import WPUser
from services.pipeline import pipeline_service
logger = logging.getLogger(__name__)
router = APIRouter()
_BG_REFUND_TASKS: set = set()
_STREAM_ERROR_MESSAGE = 'Something went wrong generating that answer. Please try again.'

async def _guard_sse_stream(inner, on_error):
    try:
        async for ev in inner:
            yield ev
    except Exception as e:
        try:
            on_error(e)
        except Exception:
            logger.warning('WS5a: on_error hook failed in stream guard', exc_info=True)
        yield ServerSentEvent(data=json.dumps({'type': 'message', 'content': _STREAM_ERROR_MESSAGE}))
        yield ServerSentEvent(data=json.dumps({'type': 'done'}))
_WATCHDOG_PROGRESS_NOTE = "Still working on this one — it's a larger query. Hang tight…"
_WATCHDOG_ABORT_MESSAGE = 'This request took longer than expected and was stopped. Please try again — if it keeps happening, try narrowing the question.'

async def watchdog_wrap(source, progress_seconds: float, abort_seconds: float, on_abort=None):
    poll = max(0.01, min(5.0, progress_seconds / 3.0))
    agen = source.__aiter__()
    next_task = asyncio.ensure_future(agen.__anext__())
    silent = 0.0
    progress_sent = False
    done_seen = False
    try:
        while True:
            done_set, _ = await asyncio.wait({next_task}, timeout=poll)
            if next_task in done_set:
                try:
                    event = next_task.result()
                except StopAsyncIteration:
                    return
                silent = 0.0
                progress_sent = False
                if isinstance(event, dict) and event.get('type') == 'done':
                    done_seen = True
                yield event
                next_task = asyncio.ensure_future(agen.__anext__())
                continue
            silent += poll
            if done_seen:
                continue
            if not progress_sent and silent >= progress_seconds:
                progress_sent = True
                logger.warning('Watchdog: no pipeline event for %.0fs — emitting progress note', silent)
                yield {'type': 'status', 'content': _WATCHDOG_PROGRESS_NOTE}
            if silent >= abort_seconds:
                logger.error('Watchdog ABORT: no pipeline event for %.0fs (threshold %.0fs) — closing stream with typed error', silent, abort_seconds)
                if on_abort is not None:
                    try:
                        on_abort(silent)
                    except Exception as e:
                        logger.warning('watchdog on_abort breadcrumb failed: %s', e)
                yield {'type': 'error', 'content': _WATCHDOG_ABORT_MESSAGE}
                yield {'type': 'done', 'content': ''}
                return
    finally:
        if not next_task.done():
            next_task.cancel()
            try:
                await next_task
            except (asyncio.CancelledError, StopAsyncIteration, Exception):
                pass
        try:
            await agen.aclose()
        except Exception:
            pass

def _verify_admin_for_raw_debug(x_admin_key: str) -> None:
    settings = get_settings()
    env = os.environ.get('ENVIRONMENT', '').lower()
    if settings.dev_mode and env != 'production':
        return
    admin_key = settings.admin_api_key or settings.session_secret
    if not admin_key or x_admin_key != admin_key:
        raise HTTPException(status_code=1002, detail='?raw=true on /chat/debug requires X-Admin-Key header matching ADMIN_API_KEY env var. Use raw=false (default) for the standard debug response.')

@router.post('/chat/stream')
async def chat_stream(raw_request: Request, request: ChatRequest, user: WPUser=Depends(verify_wp_session)):
    client_ip = raw_request.client.host if raw_request.client else None
    from services.cache import cache_service
    from services.plan_limits import PlanQuota, check_and_increment, denial_message, refund_one
    _TURN_DEDUP_TTL_S = 120
    _dedup_key = None
    if request.turn_id and cache_service._redis_available is not False:
        _msg_h = hashlib.sha256(request.message.encode('utf-8')).hexdigest()[:16]
        _dedup_key = f"turnchg:{getattr(user, 'id', 0)}:{request.turn_id}:{_msg_h}"
    _already_charged = bool(_dedup_key and await cache_service._get(_dedup_key))
    if _already_charged:
        quota = PlanQuota(allowed=True, plan=getattr(user, 'plan', None), limit=None, used=0, key=None)
    else:
        quota = await check_and_increment(user)
        if _dedup_key and quota.allowed and (quota.limit is not None):
            try:
                await cache_service._setex(_dedup_key, _TURN_DEDUP_TTL_S, '1')
            except Exception:
                pass
    if not quota.allowed:
        await refund_one(quota)

        async def denial_generator():
            yield ServerSentEvent(data=json.dumps({'type': 'message', 'content': denial_message(quota)}))
            yield ServerSentEvent(data=json.dumps({'type': 'done'}))
        return EventSourceResponse(denial_generator(), headers={'Cache-Control': 'no-cache, no-store', 'X-Accel-Buffering': 'no'})
    _refund_state = {'done': False}

    async def _maybe_refund(reason: str) -> None:
        if _refund_state['done']:
            return
        _refund_state['done'] = True
        try:
            await refund_one(quota)
            logger.info('R2 refund fired: reason=%s', reason)
        except Exception as e:
            logger.warning('R2 refund failed (%s): %s', reason, e)

    async def event_generator():
        settings = get_settings()

        def _abort_breadcrumb(silent_s: float) -> None:
            pipeline_service._persist_error(user, request.session_id, request.message, 'watchdog_abort', f'no pipeline event for {silent_s:.0f}s (abort threshold {settings.watchdog_abort_seconds:.0f}s)', silent_s)
        from services.banned_phrase_validator import StreamRedactor
        from services.banned_phrase_validator import replace as _replace_banned
        _redactor = StreamRedactor()
        _gate = None
        _table_guard = None
        _absent_guard = None

        def _sse(ev: dict):
            data = json.dumps(ev)
            logger.info('SSE sending: %s', data[:200])
            return ServerSentEvent(data=data)
        async for event in watchdog_wrap(pipeline_service.process_message(message=request.message, session_id=request.session_id, client_ip=client_ip, user=user, context_parcel=request.context_parcel, chip_intent=request.chip_intent, refine=request.refine, drill_down=request.drill_down), progress_seconds=settings.watchdog_progress_seconds, abort_seconds=settings.watchdog_abort_seconds, on_abort=_abort_breadcrumb):
            etype = event.get('type') if isinstance(event, dict) else None
            if etype in ('error', 'clarify'):
                await _maybe_refund(etype)
            elif etype == 'message' and isinstance(event, dict) and event.pop('refund', False):
                await _maybe_refund('pipeline_marker')
            if etype == 'grounding_rules':
                if settings.number_grounding_gate_enabled:
                    try:
                        payload = json.loads(event.get('content') or '{}')
                        from services.dynamic_redaction_rules import TurnRedactionParams, build_dynamic_rules
                        from services.number_grounding_gate import AllowedNumbers, NumberGroundingGate
                        _redactor.arm(build_dynamic_rules(TurnRedactionParams.from_dict(payload.get('dynamic_rules') or {})))
                        _allowed_payload = payload.get('allowed_numbers')
                        if isinstance(_allowed_payload, dict):
                            _gate = NumberGroundingGate(AllowedNumbers.from_dict(_allowed_payload))
                        from services.number_grounding_gate import AbsentFieldGuard, ModelTableSuppressor
                        _table_guard = ModelTableSuppressor(set(payload.get('table_lines') or []))
                        _absent_guard = AbsentFieldGuard(tuple(payload.get('absent_fields') or ()))
                    except Exception as e:
                        logger.warning('grounding_rules arm failed (static-only): %s', e)
                continue
            if etype == 'token':
                raw = event.get('content') or ''
                if _table_guard is not None and _table_guard.active:
                    raw = _table_guard.feed(raw)
                    if not raw:
                        continue
                if _absent_guard is not None and _absent_guard.active:
                    raw = _absent_guard.feed(raw)
                    if not raw:
                        continue
                if _gate is not None and raw.lstrip().startswith('|'):
                    for part in (*_gate.feed(_redactor.flush()), *_gate.flush()):
                        if part:
                            yield _sse({**event, 'content': part})
                    cleaned = _replace_banned(raw)
                    if cleaned:
                        yield _sse({**event, 'content': cleaned})
                    continue
                cleaned = _redactor.feed(raw)
                if _gate is not None:
                    for part in _gate.feed(cleaned):
                        if part:
                            yield _sse({**event, 'content': part})
                elif cleaned:
                    yield _sse({**event, 'content': cleaned})
                continue
            if etype in ('done', 'error'):
                _tg_tail = ''
                if _table_guard is not None and _table_guard.active:
                    _tg_tail = _table_guard.flush()
                if _absent_guard is not None and _absent_guard.active:
                    _tg_tail = _absent_guard.feed(_tg_tail) + _absent_guard.flush()
                    if _absent_guard.dropped:
                        logger.warning('WS-B dropped %d absent-field claim(s) live: %s', _absent_guard.dropped, _absent_guard.dropped_samples)
                    if _table_guard.dropped_lines:
                        logger.warning('P1: dropped %d model-authored table line(s) — Phase 14c.1 says the model must not write a table when the server rendered one', _table_guard.dropped_lines)
                tail = (_redactor.feed(_tg_tail) if _tg_tail else '') + _redactor.flush()
                if _gate is not None:
                    for part in (*_gate.feed(tail), *_gate.flush()):
                        if part:
                            yield _sse({'type': 'token', 'content': part})
                elif tail:
                    yield _sse({'type': 'token', 'content': tail})
                if _redactor.hits:
                    logger.info('F6: redacted %d banned phrase(s) in stream', _redactor.hits)
                if _redactor.dynamic_hits:
                    logger.info('WS-B: %d dynamic redaction(s) in stream', _redactor.dynamic_hits)
                if _gate is not None and _gate.dropped:
                    logger.info('WS-B: dropped %d ungrounded sentence(s): %s', _gate.dropped, _gate.dropped_samples)
            if etype == 'message' and isinstance(event, dict):
                event = {**event, 'content': _replace_banned(event.get('content') or '')}
            yield _sse(event)
    _gen_start = time.time()

    def _on_stream_error(e: Exception) -> None:
        logger.error('Unhandled error in chat stream: %s', e, exc_info=True)
        pipeline_service._persist_error(user, request.session_id, request.message, 'stream_error', str(e), time.time() - _gen_start)
        try:
            _task = asyncio.get_running_loop().create_task(_maybe_refund('stream_error'))
            _BG_REFUND_TASKS.add(_task)
            _task.add_done_callback(_BG_REFUND_TASKS.discard)
        except Exception:
            pass
    return EventSourceResponse(_guard_sse_stream(event_generator(), _on_stream_error), headers={'Cache-Control': 'no-cache, no-store', 'X-Accel-Buffering': 'no'})

@router.post('/chat/debug')
async def chat_debug(raw_request: Request, request: ChatRequest, user: WPUser=Depends(verify_wp_session), raw: bool=False, x_admin_key: str=Header(default='')):
    client_ip = raw_request.client.host if raw_request.client else None
    if raw:
        _verify_admin_for_raw_debug(x_admin_key)
    result = await pipeline_service.process_message_debug(message=request.message, session_id=request.session_id, client_ip=client_ip, user=user, include_raw_es=raw)
    return JSONResponse(content=result)
