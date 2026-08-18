from __future__ import annotations
"\nservices/slack_logger.py\n\nLogs chatbot conversations to a Slack channel. Each session gets a thread;\nsubsequent messages in the same session are threaded replies.\n\nRequires SLACK_BOT_TOKEN and SLACK_CHANNEL_ID in .env.\nGracefully degrades if not configured — never blocks the chat pipeline.\n\nPII note: user queries may contain names, addresses, or phone numbers. We\ntruncate the logged query to reduce exposure surface. To disable logging\nentirely, unset SLACK_BOT_TOKEN or SLACK_CHANNEL_ID. Slack's default\nretention keeps these messages indefinitely — review your workspace's\nretention policy before enabling for production traffic.\n"
import asyncio
import json
import logging
from datetime import datetime, timezone
import aiohttp
from config import get_settings
logger = logging.getLogger(__name__)
_USER_QUERY_SLACK_CAP = 200

def _truncate_for_log(text: str | None, cap: int=_USER_QUERY_SLACK_CAP) -> str:
    if not text:
        return ''
    if len(text) <= cap:
        return text
    return text[:cap] + f'… [truncated, {len(text)} chars total]'

class SlackLogger:

    def __init__(self) -> None:
        settings = get_settings()
        self._token = settings.slack_bot_token
        self._channel = settings.slack_channel_id
        self._enabled = bool(self._token and self._channel)
        self._threads: dict[str, str] = {}
        if self._enabled:
            logger.info('Slack logger enabled → channel %s', self._channel)
        else:
            logger.info('Slack logger disabled (SLACK_BOT_TOKEN or SLACK_CHANNEL_ID not set)')

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def log_conversation(self, session_id: str, user_query: str, response: str, dsl: dict | None=None, elapsed_seconds: float | None=None, intent: str | None=None, user_name: str | None=None, user_id: int | None=None) -> None:
        if not self._enabled:
            return
        try:
            await self._post_conversation(session_id, user_query, response, dsl, elapsed_seconds, intent, user_name, user_id)
        except Exception as e:
            logger.warning('Slack log failed (non-fatal): %s', e)

    async def _post_conversation(self, session_id: str, user_query: str, response: str, dsl: dict | None, elapsed_seconds: float | None, intent: str | None, user_name: str | None=None, user_id: int | None=None) -> None:
        thread_ts = self._threads.get(session_id)
        timestamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
        short_session = session_id[:8] if session_id else 'unknown'
        response_preview = response[:2000]
        if len(response) > 2000:
            response_preview += f'\n\n_...truncated ({len(response)} chars total)_'
        timing = f' | ⏱️ {elapsed_seconds:.1f}s' if elapsed_seconds else ''
        intent_str = f' | 🎯 {intent}' if intent else ''
        user_str = f' | 👤 {user_name} (ID: {user_id})' if user_name else ''
        safe_user_query = _truncate_for_log(user_query)
        if thread_ts is None:
            text = f'🗨️ *New Chat Session* `{short_session}`{user_str}\n_{timestamp}{timing}{intent_str}_\n\n*User:* {safe_user_query}\n\n*Market Intelligence:*\n{response_preview}'
        else:
            text = f'_{timestamp}{timing}{intent_str}_\n\n*User:* {safe_user_query}\n\n*Market Intelligence:*\n{response_preview}'
        payload: dict = {'channel': self._channel, 'text': text, 'unfurl_links': False, 'unfurl_media': False}
        if thread_ts:
            payload['thread_ts'] = thread_ts
        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {self._token}'}
        async with aiohttp.ClientSession() as session:
            async with session.post('https://slack.com/api/chat.postMessage', headers=headers, data=json.dumps(payload), timeout=aiohttp.ClientTimeout(total=10)) as resp:
                data = await resp.json()
                if not data.get('ok'):
                    logger.warning('Slack API error: %s', data.get('error'))
                    return
                if thread_ts is None:
                    self._threads[session_id] = data.get('ts', '')
                    logger.info('Slack thread created for session %s', short_session)

    async def log_dsl(self, session_id: str, dsl: dict) -> None:
        if not self._enabled:
            return
        thread_ts = self._threads.get(session_id)
        if not thread_ts:
            return
        try:
            dsl_str = json.dumps(dsl, indent=2)
            if len(dsl_str) > 2500:
                dsl_str = dsl_str[:2500] + '\n...'
            text = f'📋 *Generated DSL:*\n```{dsl_str}```'
            payload = {'channel': self._channel, 'text': text, 'thread_ts': thread_ts, 'unfurl_links': False}
            headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {self._token}'}
            async with aiohttp.ClientSession() as session:
                async with session.post('https://slack.com/api/chat.postMessage', headers=headers, data=json.dumps(payload), timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    data = await resp.json()
                    if not data.get('ok'):
                        logger.warning('Slack DSL log error: %s', data.get('error'))
        except Exception as e:
            logger.warning('Slack DSL log failed (non-fatal): %s', e)

    async def post_one_shot_message(self, text: str, title: str | None=None, channel: str | None=None) -> bool:
        if not self._enabled:
            return False
        target_channel = channel or self._channel
        try:
            body = text
            if title:
                body = f'*{title}*\n{text}'
            payload = {'channel': target_channel, 'text': body, 'unfurl_links': False, 'unfurl_media': False}
            headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {self._token}'}
            async with aiohttp.ClientSession() as session:
                async with session.post('https://slack.com/api/chat.postMessage', headers=headers, data=json.dumps(payload), timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    data = await resp.json()
                    if not data.get('ok'):
                        logger.warning('Slack one-shot post error: %s', data.get('error'))
                        return False
                    return True
        except Exception as e:
            logger.warning('Slack one-shot post failed (non-fatal): %s', e)
            return False

    async def log_negative_feedback(self, feedback_type: str, user_id: int | None=None, conversation_title: str | None=None, rating: int | None=None, comment: str | None=None, message_preview: str | None=None, user_query: str | None=None) -> None:
        if not self._enabled:
            return
        try:
            timestamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
            user_str = f'User ID: {user_id}' if user_id else 'Unknown user'
            title = conversation_title or 'Untitled conversation'
            if feedback_type == 'thumbs_down':
                emoji = '👎'
                headline = 'Negative Message Feedback'
                detail = ''
                if user_query:
                    detail += f'\n*User asked:* {_truncate_for_log(user_query)}'
                if message_preview:
                    detail += f'\n*Bot replied:* {_truncate_for_log(message_preview)}'
            else:
                emoji = '⭐'
                headline = f'Low Conversation Rating ({rating}/10)'
                detail = ''
                if comment:
                    detail += f'\n*Comment:* {comment[:300]}'
            text = f'{emoji} *{headline}*\n_{timestamp}_\n*{user_str}* | Conversation: _{title}_{detail}'
            payload = {'channel': self._channel, 'text': text, 'unfurl_links': False, 'unfurl_media': False}
            headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {self._token}'}
            async with aiohttp.ClientSession() as session:
                async with session.post('https://slack.com/api/chat.postMessage', headers=headers, data=json.dumps(payload), timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    data = await resp.json()
                    if not data.get('ok'):
                        logger.warning('Slack feedback alert error: %s', data.get('error'))
                    else:
                        logger.info('Slack negative feedback alert sent (%s)', feedback_type)
        except Exception as e:
            logger.warning('Slack feedback alert failed (non-fatal): %s', e)
slack_logger = SlackLogger()
