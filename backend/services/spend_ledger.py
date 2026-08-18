from __future__ import annotations
import logging
import os
import threading
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Deque
logger = logging.getLogger(__name__)
_WARN_PER_CALL_USD = float(os.environ.get('SPEND_WARN_PER_CALL_USD', '0.50'))
_WARN_PER_HOUR_USD = float(os.environ.get('SPEND_WARN_PER_HOUR_USD', '5.00'))
_WARN_PER_DAY_USD = float(os.environ.get('SPEND_WARN_PER_DAY_USD', '50.00'))
_HOUR_S = 3600
_DAY_S = 86400
_MAX_EVENTS = 20000

@dataclass(frozen=True)
class SpendEvent:
    at: float
    label: str
    model: str
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    session_id: str | None = None

@dataclass
class _Totals:
    cost_usd: float = 0.0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, e: SpendEvent) -> None:
        self.cost_usd += e.cost_usd
        self.calls += 1
        self.input_tokens += e.input_tokens
        self.output_tokens += e.output_tokens
        self.cache_read_tokens += e.cache_read_tokens
        self.cache_write_tokens += e.cache_write_tokens

    def as_dict(self) -> dict:
        return {'cost_usd': round(self.cost_usd, 6), 'calls': self.calls, 'input_tokens': self.input_tokens, 'output_tokens': self.output_tokens, 'cache_read_tokens': self.cache_read_tokens, 'cache_write_tokens': self.cache_write_tokens, 'cache_hit_ratio': round(self.cache_read_tokens / max(1, self.input_tokens + self.cache_read_tokens + self.cache_write_tokens), 4)}

class SpendLedger:

    def __init__(self) -> None:
        self._events: Deque[SpendEvent] = deque(maxlen=_MAX_EVENTS)
        self._lock = threading.Lock()
        self._warned: dict[str, int] = {}
        self._dropped_calls = 0
        self._dropped_cost = 0.0

    def record(self, *, label: str, model: str, cost_usd: float, input_tokens: int=0, output_tokens: int=0, cache_read_tokens: int=0, cache_write_tokens: int=0, session_id: str | None=None, now: float | None=None) -> SpendEvent:
        import time as _time
        at = now if now is not None else _time.time()
        e = SpendEvent(at=at, label=label, model=model, cost_usd=float(cost_usd or 0.0), input_tokens=input_tokens, output_tokens=output_tokens, cache_read_tokens=cache_read_tokens, cache_write_tokens=cache_write_tokens, session_id=session_id)
        with self._lock:
            if len(self._events) == self._events.maxlen:
                old = self._events[0]
                self._dropped_calls += 1
                self._dropped_cost += old.cost_usd
            self._events.append(e)
        self._maybe_warn(e, at)
        return e

    def window(self, seconds: float, *, now: float | None=None) -> _Totals:
        import time as _time
        t = now if now is not None else _time.time()
        cutoff = t - seconds
        totals = _Totals()
        with self._lock:
            events = list(self._events)
        for e in events:
            if e.at >= cutoff:
                totals.add(e)
        return totals

    def by_label(self, seconds: float, *, now: float | None=None) -> dict[str, dict]:
        import time as _time
        t = now if now is not None else _time.time()
        cutoff = t - seconds
        buckets: dict[str, _Totals] = defaultdict(_Totals)
        with self._lock:
            events = list(self._events)
        for e in events:
            if e.at >= cutoff:
                buckets[e.label].add(e)
        return {k: v.as_dict() for k, v in sorted(buckets.items(), key=lambda kv: -kv[1].cost_usd)}

    def snapshot(self, *, now: float | None=None) -> dict:
        return {'warn_only': True, 'thresholds_usd': {'per_call': _WARN_PER_CALL_USD, 'per_hour': _WARN_PER_HOUR_USD, 'per_day': _WARN_PER_DAY_USD}, 'last_hour': self.window(_HOUR_S, now=now).as_dict(), 'last_day': self.window(_DAY_S, now=now).as_dict(), 'last_hour_by_call_site': self.by_label(_HOUR_S, now=now), 'last_day_by_call_site': self.by_label(_DAY_S, now=now), 'evicted': {'calls': self._dropped_calls, 'cost_usd': round(self._dropped_cost, 6), 'note': 'trimmed by the in-memory ring buffer; totals above exclude these' if self._dropped_calls else 'nothing evicted'}, 'caveat': "Local prices, not an invoice. Anthropic's console is the source of truth; this is early warning and per-call-site attribution."}

    def _maybe_warn(self, e: SpendEvent, now: float) -> None:
        if e.cost_usd > _WARN_PER_CALL_USD:
            logger.warning('spend: single call cost $%.4f (> $%.2f) — label=%s model=%s in=%d cache_read=%d cache_write=%d out=%d', e.cost_usd, _WARN_PER_CALL_USD, e.label, e.model, e.input_tokens, e.cache_read_tokens, e.cache_write_tokens, e.output_tokens)
        for kind, seconds, limit in (('hour', _HOUR_S, _WARN_PER_HOUR_USD), ('day', _DAY_S, _WARN_PER_DAY_USD)):
            total = self.window(seconds, now=now)
            if total.cost_usd <= limit:
                continue
            bucket = int(now // seconds)
            if self._warned.get(kind) == bucket:
                continue
            self._warned[kind] = bucket
            top = list(self.by_label(seconds, now=now).items())[:3]
            logger.warning('spend: last %s is $%.2f (> $%.2f) across %d calls. WARN ONLY — nothing was blocked. Top call sites: %s', kind, total.cost_usd, limit, total.calls, ', '.join((f"{k} ${v['cost_usd']:.2f}" for k, v in top)) or 'n/a')

    def reset(self) -> None:
        with self._lock:
            self._events.clear()
            self._warned.clear()
            self._dropped_calls = 0
            self._dropped_cost = 0.0
spend_ledger = SpendLedger()
