from __future__ import annotations
import logging
import re
from dataclasses import dataclass, field
from typing import Final, FrozenSet, Iterable, List
logger = logging.getLogger(__name__)
_SENTENCE_END: Final[re.Pattern] = re.compile('[.!?](?=\\s|$)|\\n')
_BUFFER_CEILING: Final[int] = 2000
_TRAILING_CTX: Final[int] = 250
FORMULAS: Final[dict] = {'str': 'sold ÷ active × 100', 'ar': 'sold ÷ (sold + active) × 100', 'mos': 'active / (sold / months)'}
_SESSION_TERM_NAME: Final[dict] = {'str': 'sell-through rate', 'ar': 'absorption rate', 'mos': 'months of supply'}
_METRIC_MENTION: Final[dict] = {'str': re.compile('\\bstr\\b|\\bsell[- ]?through rate\\b', re.IGNORECASE), 'ar': re.compile('\\bar\\b|\\babsorption rate\\b', re.IGNORECASE), 'mos': re.compile('\\bmos\\b|\\bmonths of supply\\b', re.IGNORECASE)}

def already_states_formula(metric: str, window: str) -> bool:
    w = window.lower()
    if metric == 'str':
        return 'sold / active' in w or 'sold ÷ active' in w or 'sold/active' in w or bool(re.search('sold[^.]{0,40}(?:to|over|divided by|per)[^.]{0,20}active', w))
    if metric == 'ar':
        return 'sold / (sold + active)' in w or 'sold ÷ (sold + active)' in w or 'sold/(sold+active)' in w or bool(re.search('sold[^.]{0,40}(?:divided by|over|to)[^.]{0,40}sold\\s*\\+\\s*active', w))
    if metric == 'mos':
        return 'active /' in w and ('sold' in w or 'months' in w)
    return False

def _bare_ar_is_metric(segment: str, m: re.Match) -> bool:
    if m.group(0).strip().lower() != 'ar':
        return True
    if segment[max(0, m.start() - 2):m.start()] == ', ':
        return False
    low = segment.lower()
    return any((sig in low for sig in ('%', 'absorption', 'sold', 'active')))

def _inject_into(segment: str, metric: str, m: re.Match) -> str:
    formula = FORMULAS[metric]
    end = m.end()
    paren = re.match('\\s*\\(([A-Za-z]{2,4})\\)', segment[end:])
    if paren:
        close = end + paren.end() - 1
        return segment[:close] + f', or {formula}' + segment[close:]
    return segment[:end] + f' ({formula})' + segment[end:]

@dataclass
class FormulaInliner:
    defined_terms: FrozenSet[str] = frozenset()
    _pending: set = field(init=False)
    _buf: str = field(default='', init=False)
    _trailing_ctx: str = field(default='', init=False)
    _in_fence: bool = field(default=False, init=False)
    _held: str = field(default='', init=False)
    injected: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        self._pending = {k for k, name in _SESSION_TERM_NAME.items() if name not in self.defined_terms}

    def feed(self, text: str) -> List[str]:
        if not text:
            return []
        self._buf += text
        out: List[str] = []
        while True:
            m = _SENTENCE_END.search(self._buf)
            if m is None:
                break
            cut = m.end()
            segment, self._buf = (self._buf[:cut], self._buf[cut:])
            out.append(self._process(segment))
        if len(self._buf) > _BUFFER_CEILING:
            segment, self._buf = (self._buf, '')
            out.append(self._process(segment))
        return [p for p in out if p]

    def flush(self) -> List[str]:
        out: List[str] = []
        if self._buf:
            segment, self._buf = (self._buf, '')
            out.append(self._process(segment))
        if self._held:
            out.append(self._decide_held(lookahead=''))
        return [p for p in out if p]

    def _process(self, segment: str) -> str:
        try:
            return self._process_inner(segment)
        except Exception:
            logger.warning('FormulaInliner: internal error — disarming for the rest of the turn; text ships unmodified', exc_info=True)
            self._pending.clear()
            held, self._held = (self._held, '')
            self._note_emitted(held + segment)
            return held + segment

    def _process_inner(self, segment: str) -> str:
        prefix = self._decide_held(lookahead=segment) if self._held else ''
        stripped = segment.lstrip()
        if stripped.startswith('```'):
            self._in_fence = not self._in_fence
            self._note_emitted(segment)
            return prefix + segment
        if self._in_fence or stripped.startswith('|') or stripped.startswith('#'):
            self._note_emitted(segment)
            return prefix + segment
        has_new_mention = False
        for metric in sorted(self._pending):
            m = _METRIC_MENTION[metric].search(segment)
            if m is None:
                continue
            if metric == 'ar' and (not _bare_ar_is_metric(segment, m)):
                continue
            if already_states_formula(metric, self._trailing_ctx + segment):
                self._pending.discard(metric)
                continue
            has_new_mention = True
        if has_new_mention:
            self._held = segment
            return prefix
        self._note_emitted(segment)
        return prefix + segment

    def _decide_held(self, lookahead: str) -> str:
        held, self._held = (self._held, '')
        window = self._trailing_ctx + held + lookahead
        out = held
        for metric in sorted(self._pending):
            m = _METRIC_MENTION[metric].search(out)
            if m is None:
                continue
            if metric == 'ar' and (not _bare_ar_is_metric(out, m)):
                continue
            if already_states_formula(metric, window):
                self._pending.discard(metric)
                continue
            out = _inject_into(out, metric, m)
            self._pending.discard(metric)
            self.injected += 1
        self._note_emitted(out)
        return out

    def _note_emitted(self, text: str) -> None:
        self._trailing_ctx = (self._trailing_ctx + text)[-_TRAILING_CTX:]

def inline_formulas(text: str, defined_terms: Iterable[str]=()) -> str:
    inliner = FormulaInliner(frozenset(defined_terms))
    pieces = inliner.feed(text)
    pieces.extend(inliner.flush())
    return ''.join(pieces)
