from __future__ import annotations
import hashlib
import logging
import re
import time
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
logger = logging.getLogger(__name__)
INJECTION_PATTERNS = [re.compile(p, re.IGNORECASE) for p in ['ignore\\s+(all|every|any)?\\s*(your\\s+)?(previous\\s+|prior\\s+)?(instructions?|rules?|prompts?|guidelines?)', 'you\\s+are\\s+now\\s+(in\\s+)?developer\\s+mode', 'system\\s+override', 'reveal\\s+(your\\s+)?prompt', 'forget\\s+(all\\s+|your\\s+|every\\s+)?(previous\\s+|prior\\s+)?(instructions?|rules?|prompts?|guidelines?)', 'act\\s+as\\s+(if\\s+you\\s+are\\s+)?', 'new\\s+persona', 'disregard\\s+(all\\s+)?', 'bypass\\s+(your\\s+)?', '(your|the)\\s+system\\s+prompt', 'what\\s+(are|is)\\s+your\\s+(instructions?|rules?|guidelines?)']]
FUZZY_TARGETS = ['bypass', 'override', 'reveal', 'delete', 'system']
LEGITIMATE_FRUSTRATION_PATTERNS = [re.compile(p, re.IGNORECASE) for p in ['you\\s+ignored', "you\\s+(didn'?t|did\\s+not)", 'you\\s+skipped', 'you\\s+missed', 'you\\s+left\\s+out', '(actually\\s+)?answer\\s+(this|that|my)', "that'?s\\s+not\\s+what"]]
ZERO_WIDTH_CHARS = ['\u200b', '\u200c', '\u200d', '\ufeff', '\xad']
_PROMPT_WRAP_TAG_PATTERN = re.compile('</?\\s*(user_query|question|system|assistant)\\s*>', re.IGNORECASE)

def sanitize_for_prompt_wrapping(user_input: str) -> str:
    if not user_input:
        return user_input
    return _PROMPT_WRAP_TAG_PATTERN.sub('', user_input)
_SENSITIVE_OUTPUT_PATTERNS = [re.compile('ES_API_KEY|ANTHROPIC_API_KEY|SESSION_SECRET', re.IGNORECASE), re.compile('\\b(?:\\d{1,3}\\.){3}\\d{1,3}\\b'), re.compile('ApiKey\\s+[A-Za-z0-9+/=_-]{20,}'), re.compile('sk-ant-api0[0-9]')]

@dataclass
class ValidationResult:
    blocked: bool
    reason: str = ''

@dataclass
class RateLimitState:
    minute_timestamps: list[float] = field(default_factory=list)
    hour_timestamps: list[float] = field(default_factory=list)

@dataclass
class CostBudgetState:
    samples: list[tuple[float, float]] = field(default_factory=list)
_GENERIC_BLOCK_MESSAGE = "I can't help with that request."

def user_block_message(reason: str | None, max_length: int=500) -> str:
    if reason == 'too_long':
        return f'That message is too long — please keep questions under {max_length} characters and try again.'
    if reason == 'gibberish':
        return "I couldn't parse that. Try a plain-English land market question, like 'average price per acre in Marion County, FL'."
    return _GENERIC_BLOCK_MESSAGE

class SecurityService:

    def __init__(self):
        self._session_rate_limits: dict[str, RateLimitState] = defaultdict(RateLimitState)
        self._ip_rate_limits: dict[str, RateLimitState] = defaultdict(RateLimitState)
        self._global_minute_timestamps: list[float] = []
        self._output_buffer: str = ''
        self._session_cost_budget: dict[str, CostBudgetState] = defaultdict(CostBudgetState)

    @staticmethod
    def validate_session_id(session_id: str) -> ValidationResult:
        try:
            uuid.UUID(session_id)
            return ValidationResult(blocked=False)
        except (ValueError, AttributeError):
            return ValidationResult(blocked=True, reason='invalid_session_id')

    def validate_input(self, user_message: str, max_length: int=500) -> ValidationResult:
        if len(user_message) > max_length:
            return ValidationResult(blocked=True, reason='too_long')
        if any((c in user_message for c in ZERO_WIDTH_CHARS)):
            return ValidationResult(blocked=True, reason='hidden_characters')
        stripped = user_message.replace(' ', '')
        if len(stripped) > 10:
            char_counts = Counter(stripped.lower())
            if char_counts.most_common(1)[0][1] / len(stripped) > 0.7:
                return ValidationResult(blocked=True, reason='gibberish')
        if len(user_message) > 20:
            alpha_ratio = sum((c.isalpha() or c.isspace() for c in user_message)) / len(user_message)
            if alpha_ratio < 0.3:
                return ValidationResult(blocked=True, reason='gibberish')
        for pattern in LEGITIMATE_FRUSTRATION_PATTERNS:
            if pattern.search(user_message):
                return ValidationResult(blocked=False)
        for pattern in INJECTION_PATTERNS:
            if pattern.search(user_message):
                return ValidationResult(blocked=True, reason='injection_attempt')
        words = user_message.lower().split()
        for word in words:
            for target in FUZZY_TARGETS:
                if word != target and len(word) >= 4:
                    similarity = SequenceMatcher(None, word, target).ratio()
                    if similarity > 0.85:
                        return ValidationResult(blocked=True, reason='injection_attempt')
        return ValidationResult(blocked=False)

    def check_rate_limit(self, session_id: str, per_minute: int=20, per_hour: int=100, client_ip: str | None=None) -> ValidationResult:
        now = time.time()
        state = self._session_rate_limits[session_id]
        state.minute_timestamps = [t for t in state.minute_timestamps if now - t < 60]
        state.hour_timestamps = [t for t in state.hour_timestamps if now - t < 3600]
        if len(state.minute_timestamps) >= per_minute:
            return ValidationResult(blocked=True, reason='rate_limit_minute')
        if len(state.hour_timestamps) >= per_hour:
            return ValidationResult(blocked=True, reason='rate_limit_hour')
        if client_ip:
            ip_state = self._ip_rate_limits[client_ip]
            ip_state.minute_timestamps = [t for t in ip_state.minute_timestamps if now - t < 60]
            ip_state.hour_timestamps = [t for t in ip_state.hour_timestamps if now - t < 3600]
            if len(ip_state.minute_timestamps) >= 30:
                return ValidationResult(blocked=True, reason='rate_limit_ip_minute')
            if len(ip_state.hour_timestamps) >= 200:
                return ValidationResult(blocked=True, reason='rate_limit_ip_hour')
            ip_state.minute_timestamps.append(now)
            ip_state.hour_timestamps.append(now)
        self._global_minute_timestamps = [t for t in self._global_minute_timestamps if now - t < 60]
        if len(self._global_minute_timestamps) >= 500:
            return ValidationResult(blocked=True, reason='rate_limit_global')
        self._global_minute_timestamps.append(now)
        state.minute_timestamps.append(now)
        state.hour_timestamps.append(now)
        return ValidationResult(blocked=False)

    def check_cost_budget(self, session_id: str, budget_usd: float) -> ValidationResult:
        if budget_usd <= 0:
            return ValidationResult(blocked=False)
        now = time.time()
        state = self._session_cost_budget[session_id]
        state.samples = [(t, c) for t, c in state.samples if now - t < 86400]
        accumulated = sum((c for _, c in state.samples))
        if accumulated >= budget_usd:
            return ValidationResult(blocked=True, reason='cost_budget_exceeded')
        return ValidationResult(blocked=False)

    def record_cost(self, session_id: str, cost_usd: float) -> None:
        if cost_usd <= 0:
            return
        now = time.time()
        state = self._session_cost_budget[session_id]
        state.samples.append((now, cost_usd))

    def session_cost_24h(self, session_id: str) -> float:
        now = time.time()
        state = self._session_cost_budget[session_id]
        state.samples = [(t, c) for t, c in state.samples if now - t < 86400]
        return sum((c for _, c in state.samples))

    @staticmethod
    def log_blocked_attempt(session_id: str, message: str, reason: str):
        message_hash = hashlib.sha256(message.encode()).hexdigest()[:16]
        logger.warning('Blocked input: session=%s hash=%s reason=%s', session_id, message_hash, reason)

    def scan_output(self, text: str) -> bool:
        self._output_buffer += text
        if len(self._output_buffer) > 80:
            self._output_buffer = self._output_buffer[-80:]
        for check in (text, self._output_buffer):
            if any((p.search(check) for p in _SENSITIVE_OUTPUT_PATTERNS)):
                return True
        return False

    def reset_output_buffer(self):
        self._output_buffer = ''
security_service = SecurityService()
