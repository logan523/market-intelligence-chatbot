from __future__ import annotations
import json
import logging
import statistics
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import func, select, update
from sqlalchemy import text as _sql_text
from models.database import Conversation, Feedback, Message, MessageFeedback, UserPreference
from services.slack_logger import slack_logger
from services.database import get_session
logger = logging.getLogger(__name__)
_ET = ZoneInfo('America/New_York')
RATING_SCALE_MAX = 5
LOW_RATING_THRESHOLD = 2
WATCH_RATING_THRESHOLD = 3
USER_FACING_ERROR_TYPES = frozenset({'es_error', 'dsl_error', 'api_error', 'es_circuit_open', 'watchdog_abort'})
VALIDATOR_TELEMETRY_TYPES = frozenset({'truth_set_violation', 'banned_phrase'})

def _last_full_week_et(now: datetime | None=None) -> tuple[datetime, datetime]:
    if now is None:
        now = datetime.now(tz=_ET)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=_ET)
    else:
        now = now.astimezone(_ET)
    days_since_monday = now.weekday()
    this_monday_et = datetime.combine((now - timedelta(days=days_since_monday)).date(), time.min, tzinfo=_ET)
    last_monday_et = this_monday_et - timedelta(days=7)
    last_sunday_end_et = this_monday_et - timedelta(microseconds=1)
    return (last_monday_et.astimezone(timezone.utc), last_sunday_end_et.astimezone(timezone.utc))

def auto_title(first_message: str, max_len: int=50) -> str:
    title = first_message.strip()
    if len(title) > max_len:
        title = title[:max_len - 3].rsplit(' ', 1)[0] + '...'
    return title or 'New conversation'

class HistoryService:

    async def find_or_create_conversation(self, user_id: int, session_id: str, first_message: str | None=None) -> str:
        async with get_session() as session:
            stmt = select(Conversation.id).where(Conversation.user_id == user_id, Conversation.session_id == session_id, Conversation.is_deleted == False).order_by(Conversation.started_at.desc()).limit(1)
            result = await session.execute(stmt)
            row = result.scalar_one_or_none()
            if row:
                return row
            title = auto_title(first_message) if first_message else 'New conversation'
            conv = Conversation(user_id=user_id, session_id=session_id, title=title, message_count=0)
            session.add(conv)
            await session.commit()
            logger.info('Created conversation %s for user %d session %s', conv.id, user_id, session_id[:8])
            return conv.id

    async def save_turn(self, user_id: int, session_id: str, user_message: str, assistant_message: str, intent: str | None=None, dsl: dict | None=None, latency_ms: int | None=None, cost_report: dict | None=None, error_type: str | None=None, error_detail: str | None=None, classification_metrics: list | None=None, classification_pop_filter: dict | None=None, cost_usd: float | None=None, source: str | None=None, query_metadata: dict | None=None, charts: list | None=None) -> None:
        try:
            conv_id = await self.find_or_create_conversation(user_id, session_id, user_message)
            preview = assistant_message[:2048] if isinstance(assistant_message, str) else None
            async with get_session() as session:
                user_msg = Message(conversation_id=conv_id, role='user', content=user_message, intent=intent)
                session.add(user_msg)
                assistant_msg = Message(conversation_id=conv_id, role='assistant', content=assistant_message, dsl=dsl, latency_ms=latency_ms, token_usage=cost_report, error_type=error_type, error_detail=error_detail, classification_metrics=classification_metrics, classification_pop_filter=classification_pop_filter, full_response_preview=preview, cost_usd=cost_usd, source=source, query_metadata=query_metadata, charts_json=charts if charts else None)
                session.add(assistant_msg)
                now = datetime.now(timezone.utc)
                stmt = update(Conversation).where(Conversation.id == conv_id).values(message_count=Conversation.message_count + 2, ended_at=now)
                await session.execute(stmt)
                await session.commit()
        except Exception as e:
            logger.error('Failed to save turn: %s', e)

    async def get_conversations(self, user_id: int, limit: int=20, offset: int=0, saved_only: bool=False) -> list[dict]:
        async with get_session() as session:
            conds = [Conversation.user_id == user_id, Conversation.is_deleted == False]
            if saved_only:
                conds.append(Conversation.is_saved == True)
            stmt = select(Conversation).where(*conds).order_by(Conversation.ended_at.desc()).limit(limit).offset(offset)
            result = await session.execute(stmt)
            convs = result.scalars().all()
            return [{'id': c.id, 'title': c.title, 'message_count': c.message_count, 'started_at': c.started_at.isoformat() if c.started_at else None, 'ended_at': c.ended_at.isoformat() if c.ended_at else None, 'is_saved': bool(getattr(c, 'is_saved', False))} for c in convs]

    async def get_conversation(self, conversation_id: str, user_id: int) -> dict | None:
        async with get_session() as session:
            stmt = select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id, Conversation.is_deleted == False)
            result = await session.execute(stmt)
            conv = result.scalar_one_or_none()
            if not conv:
                return None
            msg_stmt = select(Message).where(Message.conversation_id == conversation_id).order_by(Message.created_at.asc())
            msg_result = await session.execute(msg_stmt)
            messages = msg_result.scalars().all()
            return {'id': conv.id, 'session_id': conv.session_id, 'title': conv.title, 'message_count': conv.message_count, 'started_at': conv.started_at.isoformat() if conv.started_at else None, 'ended_at': conv.ended_at.isoformat() if conv.ended_at else None, 'messages': [{'id': m.id, 'role': m.role, 'content': m.content, 'intent': m.intent, 'latency_ms': m.latency_ms, 'created_at': m.created_at.isoformat() if m.created_at else None, 'query_metadata': m.query_metadata, 'charts': m.charts_json} for m in messages]}

    async def find_assistant_message_by_query_id(self, query_id: str, user_id: int) -> dict | None:
        if not query_id or user_id is None:
            return None
        async with get_session() as session:
            stmt = select(Message).join(Conversation, Message.conversation_id == Conversation.id).where(Conversation.user_id == user_id, Conversation.is_deleted == False, Message.role == 'assistant', _sql_text("json_extract(messages.query_metadata, '$.query_id') = :qid").bindparams(qid=query_id)).order_by(Message.created_at.desc()).limit(1)
            result = await session.execute(stmt)
            msg = result.scalar_one_or_none()
            if not msg:
                return None
            return {'dsl': msg.dsl, 'query_metadata': msg.query_metadata, 'content': msg.content}

    async def rehydrate_session_history(self, session_id: str, user_id: int, *, max_turns: int=20) -> list[dict]:
        try:
            async with get_session() as session:
                conv_stmt = select(Conversation.id).where(Conversation.user_id == user_id, Conversation.session_id == session_id, Conversation.is_deleted == False).order_by(Conversation.ended_at.desc()).limit(1)
                conv_id = (await session.execute(conv_stmt)).scalar_one_or_none()
                if not conv_id:
                    return []
                msg_stmt = select(Message.role, Message.content, Message.dsl, Message.charts_json).where(Message.conversation_id == conv_id).order_by(Message.created_at.desc()).limit(max_turns)
                rows = (await session.execute(msg_stmt)).all()
                if not rows:
                    return []
                turns: list[dict] = []
                for r in reversed(rows):
                    turn: dict = {'role': r.role, 'content': r.content}
                    if r.dsl is not None:
                        turn['dsl'] = r.dsl
                    if r.charts_json is not None:
                        turn['charts'] = r.charts_json
                    turns.append(turn)
                return turns
        except Exception as e:
            logger.warning('Phase 7P rehydrate_session_history failed for session=%s user=%s: %s — returning empty history', session_id, user_id, e)
            return []

    async def get_conversation_id_for_session(self, session_id: str, user_id: int) -> str | None:
        async with get_session() as session:
            stmt = select(Conversation.id).where(Conversation.user_id == user_id, Conversation.session_id == session_id, Conversation.is_deleted == False).order_by(Conversation.started_at.desc()).limit(1)
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def generate_session_summary(self, conversation_id: str, user_id: int) -> dict | None:
        from datetime import datetime, timezone
        from services.claude import claude_service
        async with get_session() as session:
            stmt = select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id, Conversation.is_deleted == False)
            result = await session.execute(stmt)
            conv = result.scalar_one_or_none()
            if not conv:
                return None
            if conv.summary and isinstance(conv.summary, dict) and (conv.summary.get('explored') is not None):
                return conv.summary
            msg_stmt = select(Message.role, Message.content).where(Message.conversation_id == conversation_id).order_by(Message.created_at.asc())
            msg_result = await session.execute(msg_stmt)
            messages = [{'role': r, 'content': c} for r, c in msg_result.all()]
        if not messages:
            return None
        summary = await claude_service.summarize_session(messages)
        if not summary:
            return None
        summary['generated_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
        try:
            async with get_session() as session:
                upd = update(Conversation).where(Conversation.id == conversation_id).values(summary=summary)
                await session.execute(upd)
                await session.commit()
        except Exception as e:
            logger.warning('Failed to persist session summary: %s', e)
        try:
            from config import get_settings
            from services.dossier import merge_summary_into_dossier
            if get_settings().dossier_enabled and user_id and (user_id > 0):
                import asyncio as _asyncio
                _asyncio.create_task(merge_summary_into_dossier(user_id, summary))
        except Exception as e:
            logger.debug('Dossier merge from summary skipped: %s', e)
        return summary

    async def soft_delete_conversation(self, conversation_id: str, user_id: int) -> bool:
        async with get_session() as session:
            stmt = update(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id, Conversation.is_deleted == False).values(is_deleted=True)
            result = await session.execute(stmt)
            await session.commit()
            return result.rowcount > 0

    async def set_conversation_saved(self, conversation_id: str, user_id: int, is_saved: bool) -> bool:
        async with get_session() as session:
            stmt = update(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id, Conversation.is_deleted == False).values(is_saved=bool(is_saved))
            result = await session.execute(stmt)
            await session.commit()
            return result.rowcount > 0

    async def save_conversation_feedback(self, conversation_id: str, user_id: int, rating: int, comment: str | None=None, user_name: str | None=None) -> None:
        conv_title = None
        async with get_session() as session:
            fb = Feedback(conversation_id=conversation_id, user_id=user_id, rating=rating, comment=comment, user_name=user_name)
            session.add(fb)
            if rating <= LOW_RATING_THRESHOLD:
                stmt = select(Conversation.title).where(Conversation.id == conversation_id)
                result = await session.execute(stmt)
                conv_title = result.scalar_one_or_none()
            await session.commit()
            logger.info('Saved conversation feedback for %s (rating=%d/%d)', conversation_id[:8], rating, RATING_SCALE_MAX)
        if rating <= LOW_RATING_THRESHOLD:
            import asyncio
            asyncio.create_task(slack_logger.log_negative_feedback(feedback_type='low_rating', user_id=user_id, conversation_title=conv_title, rating=rating, comment=comment))

    async def save_message_feedback(self, message_id: str, user_id: int, is_positive: bool, user_name: str | None=None) -> None:
        message_preview = None
        user_query = None
        async with get_session() as session:
            fb = MessageFeedback(message_id=message_id, user_id=user_id, is_positive=is_positive, user_name=user_name)
            session.add(fb)
            if not is_positive:
                conv_stmt = select(Conversation.id).where(Conversation.user_id == user_id).order_by(Conversation.ended_at.desc()).limit(1)
                conv_result = await session.execute(conv_stmt)
                conv_id = conv_result.scalar_one_or_none()
                if conv_id:
                    asst_stmt = select(Message.content, Message.created_at).where(Message.conversation_id == conv_id, Message.role == 'assistant').order_by(Message.created_at.desc()).limit(1)
                    asst_result = await session.execute(asst_stmt)
                    asst_row = asst_result.one_or_none()
                    if asst_row:
                        message_preview = asst_row[0]
                        user_stmt = select(Message.content).where(Message.conversation_id == conv_id, Message.role == 'user', Message.created_at < asst_row[1]).order_by(Message.created_at.desc()).limit(1)
                        user_result = await session.execute(user_stmt)
                        user_query = user_result.scalar_one_or_none()
            await session.commit()
            logger.info('Saved message feedback for %s (positive=%s)', message_id[:8], is_positive)
        if not is_positive:
            import asyncio
            asyncio.create_task(slack_logger.log_negative_feedback(feedback_type='thumbs_down', user_id=user_id, message_preview=message_preview, user_query=user_query))

    async def get_preferences(self, user_id: int) -> dict | None:
        async with get_session() as session:
            stmt = select(UserPreference).where(UserPreference.user_id == user_id)
            result = await session.execute(stmt)
            pref = result.scalar_one_or_none()
            return pref.preferences if pref else None

    async def get_effective_user_state(self, user_id: int) -> dict:
        if user_id is None or user_id < 0:
            return {}
        from sqlalchemy import text
        from services.dossier import CONFIDENCE_INJECT_THRESHOLD
        try:
            async with get_session() as session:
                result = await session.execute(text('SELECT * FROM v_effective_user_state WHERE user_id = :uid'), {'uid': user_id})
                row = result.mappings().first()
                if not row:
                    return {}
                effective: dict = {}
                from config import get_settings
                _dossier_on = get_settings().dossier_enabled

                def _maybe_parse_json(value):
                    if isinstance(value, str) and value.startswith(('[', '{')):
                        try:
                            return json.loads(value)
                        except (json.JSONDecodeError, TypeError):
                            return value
                    return value

                def _maybe_add(key: str, value_key: str, conf_key: str) -> None:
                    if not _dossier_on:
                        return
                    conf = row.get(conf_key) or 0.0
                    value = row.get(value_key)
                    if value is None:
                        return
                    if conf >= CONFIDENCE_INJECT_THRESHOLD:
                        effective[key] = _maybe_parse_json(value)
                _maybe_add('goals', 'derived_goals', 'goals_confidence')
                _maybe_add('sophistication', 'derived_sophistication', 'sophistication_confidence')
                _maybe_add('style_preference', 'derived_style', 'style_preference_confidence')
                _maybe_add('budget_band', 'derived_budget', 'budget_band_confidence')
                _maybe_add('risk_tolerance', 'derived_risk', 'risk_tolerance_confidence')
                derived_markets = row.get('derived_markets') if _dossier_on else None
                if derived_markets:
                    if isinstance(derived_markets, str):
                        try:
                            derived_markets = json.loads(derived_markets)
                        except (json.JSONDecodeError, TypeError):
                            derived_markets = []
                    if derived_markets:
                        effective['markets_explored'] = derived_markets
                derived_metrics = row.get('derived_metrics') if _dossier_on else None
                if derived_metrics:
                    if isinstance(derived_metrics, str):
                        try:
                            derived_metrics = json.loads(derived_metrics)
                        except (json.JSONDecodeError, TypeError):
                            derived_metrics = []
                    if derived_metrics:
                        effective['metrics_explored'] = derived_metrics
                session_count = row.get('session_count') or 0 if _dossier_on else 0
                if session_count > 0:
                    effective['session_count'] = session_count
                takeaway = row.get('recent_takeaway') if _dossier_on else None
                if takeaway:
                    effective['recent_takeaway'] = takeaway
                explicit = row.get('explicit_preferences')
                if explicit:
                    if isinstance(explicit, str):
                        try:
                            explicit = json.loads(explicit)
                        except (json.JSONDecodeError, TypeError):
                            explicit = {}
                    if isinstance(explicit, dict):
                        for key, value in explicit.items():
                            if value is not None and value != '':
                                effective[key] = value
                return effective
        except Exception as e:
            logger.warning('get_effective_user_state failed (user=%s): %s', user_id, e)
            return {}

    async def save_preferences(self, user_id: int, preferences: dict) -> None:
        async with get_session() as session:
            stmt = select(UserPreference).where(UserPreference.user_id == user_id)
            result = await session.execute(stmt)
            pref = result.scalar_one_or_none()
            if pref:
                pref.preferences = preferences
            else:
                pref = UserPreference(user_id=user_id, preferences=preferences)
                session.add(pref)
            await session.commit()

    async def delete_preferences(self, user_id: int) -> bool:
        async with get_session() as session:
            stmt = select(UserPreference).where(UserPreference.user_id == user_id)
            result = await session.execute(stmt)
            pref = result.scalar_one_or_none()
            if not pref:
                return False
            await session.delete(pref)
            await session.commit()
            return True

    async def get_stats(self, period_days: int | None=7, from_date: datetime | None=None, to_date: datetime | None=None, source: str | None=None) -> dict:
        if from_date is not None and to_date is not None:
            window_start, window_end = (from_date, to_date)
            window_days = max((window_end - window_start).days, 1)
        else:
            window_end = datetime.now(timezone.utc)
            window_start = window_end - timedelta(days=period_days or 7)
            window_days = period_days or 7

        def _apply_filters(stmt, *, role: str):
            stmt = stmt.where(Message.role == role, Message.created_at >= window_start)
            if to_date is not None or from_date is not None:
                stmt = stmt.where(Message.created_at <= window_end)
            if source is not None:
                stmt = stmt.where(Message.source == source)
            return stmt
        async with get_session() as session:
            total_q = await session.execute(_apply_filters(select(func.count(Message.id)), role='user') if source is None else select(func.count(Message.id)).where(Message.role == 'user', Message.created_at >= window_start, Message.created_at <= window_end, Message.conversation_id.in_(select(Message.conversation_id).where(Message.role == 'assistant', Message.source == source))))
            queries_total = total_q.scalar() or 0
            unique_stmt = select(func.count(func.distinct(Conversation.user_id))).join(Message, Message.conversation_id == Conversation.id).where(Message.role == 'user', Message.created_at >= window_start, Message.created_at <= window_end)
            if source is not None:
                unique_stmt = unique_stmt.where(Message.conversation_id.in_(select(Message.conversation_id).where(Message.role == 'assistant', Message.source == source)))
            unique_q = await session.execute(unique_stmt)
            unique_users = unique_q.scalar() or 0
            lat_q = await session.execute(_apply_filters(select(func.avg(Message.latency_ms)).where(Message.latency_ms.isnot(None)), role='assistant'))
            avg_latency = lat_q.scalar()
            avg_latency_ms = round(avg_latency) if avg_latency else 0
            err_q = await session.execute(_apply_filters(select(func.count(Message.id)).where(Message.error_type.isnot(None)), role='assistant'))
            error_count = err_q.scalar() or 0
            if source is None:
                intent_q = await session.execute(select(Message.intent, func.count(Message.id)).where(Message.role == 'user', Message.created_at >= window_start, Message.created_at <= window_end).group_by(Message.intent))
            else:
                intent_q = await session.execute(select(Message.intent, func.count(Message.id)).where(Message.role == 'user', Message.created_at >= window_start, Message.created_at <= window_end, Message.conversation_id.in_(select(Message.conversation_id).where(Message.role == 'assistant', Message.source == source))).group_by(Message.intent))
            intents = {row[0] or 'unknown': row[1] for row in intent_q.all()}
            cost_q = await session.execute(_apply_filters(select(Message.cost_usd, Message.token_usage).where(Message.cost_usd.isnot(None) | Message.token_usage.isnot(None)), role='assistant'))
            total_cost = 0.0
            for cost_val, tu in cost_q.all():
                if cost_val is not None:
                    total_cost += cost_val
                elif isinstance(tu, dict) and 'total_cost_usd' in tu:
                    total_cost += tu['total_cost_usd']
            intent_trend = await self._intent_trend(session)
            return {'period_days': window_days, 'queries_total': queries_total, 'queries_per_day': round(queries_total / max(window_days, 1), 1), 'unique_users': unique_users, 'avg_latency_ms': avg_latency_ms, 'error_count': error_count, 'error_rate': round(error_count / max(queries_total, 1) * 100, 1), 'intents': intents, 'estimated_cost_usd': round(total_cost, 4), 'intent_trend': intent_trend}
    _INTENT_TREND_MIN_N = 30

    async def _intent_trend(self, session) -> dict:
        from config import get_settings
        internal_ids = tuple(get_settings().internal_user_id_set) or (0,)
        now = datetime.now(timezone.utc)
        windows = {'current': (now - timedelta(days=7), now), 'prior': (now - timedelta(days=14), now - timedelta(days=7))}
        counts: dict[str, dict[str, int]] = {}
        for label, (lo, hi) in windows.items():
            q = await session.execute(select(Message.intent, func.count(Message.id)).join(Conversation, Message.conversation_id == Conversation.id).where(Message.role == 'user', Message.created_at >= lo, Message.created_at < hi, Conversation.user_id.notin_(internal_ids)).group_by(Message.intent))
            counts[label] = {row[0] or 'unknown': row[1] for row in q.all()}
        current_n = sum(counts['current'].values())
        prior_n = sum(counts['prior'].values())
        if current_n < self._INTENT_TREND_MIN_N or prior_n < self._INTENT_TREND_MIN_N:
            return {'status': 'insufficient_data', 'current_n': current_n, 'prior_n': prior_n, 'min_n': self._INTENT_TREND_MIN_N}
        shifts: dict[str, dict] = {}
        for intent in sorted(set(counts['current']) | set(counts['prior'])):
            cur_pct = round(counts['current'].get(intent, 0) / current_n * 100, 1)
            pri_pct = round(counts['prior'].get(intent, 0) / prior_n * 100, 1)
            shifts[intent] = {'current_pct': cur_pct, 'prior_pct': pri_pct, 'delta_pp': round(cur_pct - pri_pct, 1)}
        return {'status': 'ok', 'current_n': current_n, 'prior_n': prior_n, 'shifts': shifts, 'note': 'informational trend — no alarm semantics (Batch Q D17)'}

    async def get_logs(self, user_id: int | None=None, intent: str | None=None, from_date: datetime | None=None, to_date: datetime | None=None, limit: int=50, offset: int=0, include_response: bool=False) -> list[dict]:
        async with get_session() as session:
            stmt = select(Message, Conversation.user_id, Conversation.session_id).join(Conversation, Message.conversation_id == Conversation.id).where(Message.role == 'user').order_by(Message.created_at.desc())
            if user_id is not None:
                stmt = stmt.where(Conversation.user_id == user_id)
            if intent is not None:
                stmt = stmt.where(Message.intent == intent)
            if from_date is not None:
                stmt = stmt.where(Message.created_at >= from_date)
            if to_date is not None:
                stmt = stmt.where(Message.created_at <= to_date)
            stmt = stmt.limit(limit).offset(offset)
            result = await session.execute(stmt)
            rows = result.all()
            entries = [{'message_id': msg.id, 'user_id': uid, 'session_id': sid[:8], 'query': msg.content, 'intent': msg.intent, 'created_at': msg.created_at.isoformat() if msg.created_at else None} for msg, uid, sid in rows]
            if include_response and rows:
                conv_ids = {msg.conversation_id for msg, _, _ in rows}
                astmt = select(Message).where(Message.conversation_id.in_(conv_ids)).order_by(Message.created_at.asc())
                all_msgs = (await session.execute(astmt)).scalars().all()
                by_conv: dict[str, list] = {}
                for m in all_msgs:
                    by_conv.setdefault(m.conversation_id, []).append(m)
                reply_for: dict[str, Message] = {}
                for conv_msgs in by_conv.values():
                    conv_msgs.sort(key=lambda m: (m.created_at, 0 if m.role == 'user' else 1))
                    pending_user_id: str | None = None
                    for m in conv_msgs:
                        if m.role == 'user':
                            pending_user_id = m.id
                        elif m.role == 'assistant' and pending_user_id is not None:
                            reply_for[pending_user_id] = m
                            pending_user_id = None
                for entry, (msg, _, _) in zip(entries, rows):
                    reply = reply_for.get(msg.id)
                    if reply is None:
                        entry['response'] = None
                        continue
                    content = reply.content or ''
                    entry['response'] = content[:8000]
                    entry['response_message_id'] = reply.id
                    entry['error_type'] = reply.error_type
                    entry['source'] = reply.source
                    qm = reply.query_metadata or {}
                    entry['result_total'] = qm.get('total') if isinstance(qm, dict) else None
            return entries

    async def get_users_summary(self) -> list[dict]:
        async with get_session() as session:
            stmt = select(Conversation.user_id, func.count(func.distinct(Conversation.id)).label('conversations'), func.sum(Conversation.message_count).label('total_messages'), func.max(Conversation.ended_at).label('last_active')).where(Conversation.is_deleted == False).group_by(Conversation.user_id).order_by(func.max(Conversation.ended_at).desc())
            result = await session.execute(stmt)
            return [{'user_id': row.user_id, 'conversations': row.conversations, 'total_messages': row.total_messages or 0, 'last_active': row.last_active.isoformat() if row.last_active else None} for row in result.all()]

    async def get_error_summary(self, period_days: int | None=7, limit: int=20, from_date: datetime | None=None, to_date: datetime | None=None, source: str | None=None) -> dict:
        from config import get_settings
        internal_ids = tuple(get_settings().internal_user_id_set) or (0,)
        if from_date is not None and to_date is not None:
            window_start, window_end = (from_date, to_date)
            window_days = max((window_end - window_start).days, 1)
        else:
            window_end = datetime.now(timezone.utc)
            window_start = window_end - timedelta(days=period_days or 7)
            window_days = period_days or 7
        async with get_session() as session:
            type_filters = [Message.error_type.isnot(None), Message.created_at >= window_start, Message.created_at <= window_end, Conversation.user_id.notin_(internal_ids)]
            if source is not None:
                type_filters.append(Message.source == source)
            type_counts_stmt = select(Message.error_type, func.count().label('count')).join(Conversation, Message.conversation_id == Conversation.id).where(*type_filters).group_by(Message.error_type).order_by(func.count().desc())
            type_result = await session.execute(type_counts_stmt)
            by_type = {row.error_type: row.count for row in type_result.all()}
            user_facing = {t: c for t, c in by_type.items() if t not in VALIDATOR_TELEMETRY_TYPES}
            validator_telemetry = {t: c for t, c in by_type.items() if t in VALIDATOR_TELEMETRY_TYPES}
            recent_stmt = select(Message, Conversation.user_id).join(Conversation, Message.conversation_id == Conversation.id).where(*type_filters).order_by(Message.created_at.desc()).limit(limit)
            recent_rows = (await session.execute(recent_stmt)).all()
            recent = []
            for msg, uid in recent_rows:
                q_stmt = select(Message.content).where(Message.conversation_id == msg.conversation_id, Message.role == 'user', Message.created_at <= msg.created_at).order_by(Message.created_at.desc()).limit(1)
                trigger_q = (await session.execute(q_stmt)).scalar_one_or_none()
                recent.append({'error_type': msg.error_type, 'error_detail': msg.error_detail[:200] if msg.error_detail else None, 'user_query': trigger_q[:200] if trigger_q else None, 'user_facing': msg.error_type not in VALIDATOR_TELEMETRY_TYPES, 'user_id': uid, 'created_at': msg.created_at.isoformat() if msg.created_at else None})
            return {'period_days': window_days, 'total_errors': sum(by_type.values()), 'by_type': by_type, 'user_facing_total': sum(user_facing.values()), 'user_facing_by_type': user_facing, 'validator_telemetry_total': sum(validator_telemetry.values()), 'validator_telemetry_by_type': validator_telemetry, 'recent': recent}

    async def get_feedback_summary(self, period_days: int | None=7, limit: int=30, from_date: datetime | None=None, to_date: datetime | None=None, source: str | None=None) -> dict:
        if from_date is not None and to_date is not None:
            window_start, window_end = (from_date, to_date)
        else:
            window_end = datetime.now(timezone.utc)
            window_start = window_end - timedelta(days=period_days or 7)
        async with get_session() as session:
            cutoff = window_start
            rating_stmt = select(Feedback, Conversation.title, Conversation.user_id).join(Conversation, Feedback.conversation_id == Conversation.id).where(Feedback.created_at >= window_start, Feedback.created_at <= window_end).order_by(Feedback.created_at.desc()).limit(limit)
            rating_result = await session.execute(rating_stmt)
            ratings = [{'type': 'conversation_rating', 'rating': fb.rating, 'comment': fb.comment, 'conversation_id': fb.conversation_id, 'conversation_title': title, 'user_id': uid, 'user_name': fb.user_name, 'created_at': fb.created_at.isoformat() if fb.created_at else None} for fb, title, uid in rating_result.all()]
            thumbs_stmt = select(MessageFeedback).where(MessageFeedback.is_positive == False, MessageFeedback.created_at >= window_start, MessageFeedback.created_at <= window_end).order_by(MessageFeedback.created_at.desc()).limit(limit)
            thumbs_result = await session.execute(thumbs_stmt)
            thumbs_down = []
            for mfb in thumbs_result.scalars().all():
                conv_stmt = select(Conversation.id, Conversation.user_id).where(Conversation.user_id == mfb.user_id, Conversation.started_at <= mfb.created_at).order_by(Conversation.ended_at.desc()).limit(1)
                conv_result = await session.execute(conv_stmt)
                conv_row = conv_result.one_or_none()
                conv_id = conv_row[0] if conv_row else None
                uid = conv_row[1] if conv_row else mfb.user_id
                user_query = None
                assistant_response = None
                if conv_id:
                    asst_filters = [Message.conversation_id == conv_id, Message.role == 'assistant', Message.created_at <= mfb.created_at]
                    if source is not None:
                        asst_filters.append(Message.source == source)
                    asst_stmt = select(Message.content).where(*asst_filters).order_by(Message.created_at.desc()).limit(1)
                    asst_result = await session.execute(asst_stmt)
                    assistant_response = asst_result.scalar_one_or_none()
                    if source is not None and assistant_response is None:
                        continue
                    user_msg_stmt = select(Message.content).where(Message.conversation_id == conv_id, Message.role == 'user', Message.created_at <= mfb.created_at).order_by(Message.created_at.desc()).limit(1)
                    user_msg_result = await session.execute(user_msg_stmt)
                    user_query = user_msg_result.scalar_one_or_none()
                thumbs_down.append({'type': 'thumbs_down', 'user_query': user_query[:200] if user_query else None, 'assistant_response': assistant_response[:300] if assistant_response else None, 'message_id': mfb.message_id, 'conversation_id': conv_id, 'user_id': uid, 'user_name': mfb.user_name, 'created_at': mfb.created_at.isoformat() if mfb.created_at else None})
            avg_rating_stmt = select(func.avg(Feedback.rating), func.count(Feedback.id)).where(Feedback.created_at >= window_start, Feedback.created_at <= window_end)
            avg_result = await session.execute(avg_rating_stmt)
            avg_row = avg_result.one()
            avg_rating = round(avg_row[0], 1) if avg_row[0] else None
            thumbs_total_stmt = select(func.count(MessageFeedback.id).filter(MessageFeedback.is_positive == True).label('up'), func.count(MessageFeedback.id).filter(MessageFeedback.is_positive == False).label('down')).where(MessageFeedback.created_at >= window_start, MessageFeedback.created_at <= window_end)
            thumbs_total = await session.execute(thumbs_total_stmt)
            thumbs_row = thumbs_total.one()
            return {'period_days': period_days if period_days is not None else max((window_end - window_start).days, 1), 'summary': {'avg_rating': avg_rating, 'rating_scale_max': RATING_SCALE_MAX, 'total_ratings': avg_row[1], 'thumbs_up': thumbs_row.up, 'thumbs_down': thumbs_row.down, 'low_rating_threshold': LOW_RATING_THRESHOLD}, 'ratings': ratings, 'thumbs_down_details': thumbs_down}

    async def get_digest(self, from_date: datetime | None=None, to_date: datetime | None=None) -> dict:
        if from_date is None or to_date is None:
            from_date, to_date = _last_full_week_et()
        stats = await self.get_stats(period_days=None, from_date=from_date, to_date=to_date, source='stream')
        error_summary = await self.get_error_summary(period_days=None, limit=20, from_date=from_date, to_date=to_date, source='stream')
        feedback_summary = await self.get_feedback_summary(period_days=None, limit=10, from_date=from_date, to_date=to_date, source='stream')
        async with get_session() as session:
            src_q = await session.execute(select(Message.source, func.count(Message.id)).where(Message.role == 'assistant', Message.created_at >= from_date, Message.created_at <= to_date).group_by(Message.source))
            source_counts = {row[0] or 'unknown': row[1] for row in src_q.all()}
            lat_q = await session.execute(select(Message.latency_ms).where(Message.role == 'assistant', Message.source == 'stream', Message.latency_ms.isnot(None), Message.created_at >= from_date, Message.created_at <= to_date))
            latencies = [row for row in lat_q.scalars().all() if row is not None]
            metrics_q = await session.execute(select(Message.classification_metrics).where(Message.role == 'assistant', Message.source == 'stream', Message.classification_metrics.isnot(None), Message.created_at >= from_date, Message.created_at <= to_date))
            metrics_tally: Counter[str] = Counter()
            for m in metrics_q.scalars().all():
                if not isinstance(m, list):
                    continue
                for token in m:
                    if isinstance(token, str) and token:
                        metrics_tally[token] += 1
            turns_q = await session.execute(select(func.count(Message.id)).where(Message.role == 'assistant', Message.source == 'stream', Message.created_at >= from_date, Message.created_at <= to_date))
            total_turns = turns_q.scalar() or 0
            chats_q = await session.execute(select(func.count(func.distinct(Message.conversation_id))).where(Message.role == 'assistant', Message.source == 'stream', Message.created_at >= from_date, Message.created_at <= to_date))
            total_chats = chats_q.scalar() or 0
            _stream_convs = select(func.distinct(Message.conversation_id)).where(Message.role == 'assistant', Message.source == 'stream', Message.created_at >= from_date, Message.created_at <= to_date).scalar_subquery()
            _CHIP_LIKE_PATTERNS = ['County snapshot: %', 'Pull comparable sales for this parcel%', 'Show me listings added in %', 'How has the price per acre trended in %', 'Top land agents in %', 'How fast do%sell in %', 'Which of these are %', 'What are %selling for in %', 'Rank % counties by sell-through%', 'Which % counties have the best %', 'How many months of supply statewide in %']
            from sqlalchemy import or_ as _or
            chip_taps = (await session.execute(select(func.count(Message.id)).where(Message.role == 'user', Message.created_at >= from_date, Message.created_at <= to_date, Message.conversation_id.in_(_stream_convs), _or(*[Message.content.like(p) for p in _CHIP_LIKE_PATTERNS])))).scalar() or 0
            from models.database import SavedArtifact as _SA
            saved_artifacts_created = (await session.execute(select(func.count(_SA.id)).where(_SA.created_at >= from_date, _SA.created_at <= to_date))).scalar() or 0
            saved_chats = (await session.execute(select(func.count(Conversation.id)).where(Conversation.is_saved == True, Conversation.is_deleted == False))).scalar() or 0
            _conv_rows = (await session.execute(select(Conversation.user_id, func.count(func.distinct(Conversation.id))).where(Conversation.started_at >= from_date, Conversation.started_at <= to_date, Conversation.user_id > 0).group_by(Conversation.user_id))).all()
            _returning_uids = {uid for uid, n in _conv_rows if (n or 0) >= 2}
            _saved_uids = set((await session.execute(select(func.distinct(_SA.user_id)).where(_SA.is_deleted.is_(False)))).scalars().all())
            _saved_uids |= set((await session.execute(select(func.distinct(Conversation.user_id)).where(Conversation.is_saved == True, Conversation.is_deleted == False))).scalars().all())
            returning_with_saves = len(_returning_uids & _saved_uids)
            returning_without_saves = len(_returning_uids - _saved_uids)
        if latencies:
            avg_latency_ms = round(statistics.mean(latencies))
            if len(latencies) >= 20:
                p95_latency_ms = round(statistics.quantiles(latencies, n=20)[18])
            else:
                p95_latency_ms = max(latencies)
        else:
            avg_latency_ms = 0
            p95_latency_ms = 0
        total_cost_usd = round(stats.get('estimated_cost_usd', 0.0) or 0.0, 4)
        avg_cost_per_chat_usd = round(total_cost_usd / total_chats, 4) if total_chats else 0.0
        errors_payload = []
        seen_types: set[str] = set()
        for rec in error_summary.get('recent', []):
            etype = rec.get('error_type')
            if etype in seen_types:
                continue
            seen_types.add(etype)
            count = error_summary.get('by_type', {}).get(etype, 0)
            errors_payload.append({'error_type': etype, 'count': count, 'example_user_message': (rec.get('user_query') or '')[:200] or None, 'example_error_detail': (rec.get('error_detail') or '')[:200] or None, 'example_created_at': rec.get('created_at')})
        for etype, count in error_summary.get('by_type', {}).items():
            if etype not in seen_types:
                errors_payload.append({'error_type': etype, 'count': count, 'example_user_message': None, 'example_error_detail': None, 'example_created_at': None})
        thumbs_down_payload = []
        for row in feedback_summary.get('thumbs_down_details', [])[:10]:
            thumbs_down_payload.append({'created_at': row.get('created_at'), 'user_message': (row.get('user_query') or '')[:200] or None, 'assistant_message_preview': (row.get('assistant_response') or '')[:200] or None})
        top_metrics = dict(metrics_tally.most_common(10))
        from zoneinfo import ZoneInfo
        _ET_TZ = ZoneInfo('America/New_York')
        return {'week_start': from_date.astimezone(_ET_TZ).date().isoformat(), 'week_end': to_date.astimezone(_ET_TZ).date().isoformat(), 'generated_at': datetime.now(timezone.utc).isoformat(), 'summary': {'total_chats': total_chats, 'total_turns': total_turns, 'unique_users': stats.get('unique_users', 0), 'total_cost_usd': total_cost_usd, 'avg_cost_per_chat_usd': avg_cost_per_chat_usd, 'avg_latency_ms': avg_latency_ms, 'p95_latency_ms': p95_latency_ms, 'stream_turn_count': source_counts.get('stream', 0), 'debug_turn_count': source_counts.get('debug', 0), 'error_count': error_summary.get('user_facing_total', 0), 'error_rate_pct': round(error_summary.get('user_facing_total', 0) / max(total_turns, 1) * 100, 1), 'validator_telemetry_count': error_summary.get('validator_telemetry_total', 0), 'validator_telemetry_by_type': error_summary.get('validator_telemetry_by_type', {})}, 'errors': errors_payload, 'thumbs_down': thumbs_down_payload, 'intent_breakdown': stats.get('intents', {}), 'top_metrics_mentioned': top_metrics, 'followup_chips': {'chip_taps': chip_taps, 'saved_artifacts_created': saved_artifacts_created, 'saved_chats': saved_chats, 'returning_users_with_saves': returning_with_saves, 'returning_users_without_saves': returning_without_saves}, 'intent_trend': stats.get('intent_trend')}
history_service = HistoryService()
