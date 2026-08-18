from __future__ import annotations
import re

def normalize_lead(s: str) -> str:
    if not isinstance(s, str):
        return ''
    s = s.strip().strip('*#> ').strip()
    s = re.sub('\\s+', ' ', s)
    s = s.rstrip(':').strip()
    return s.casefold()
_RANKING_SIGNATURE = 'ranked by number of'

def _is_ranking_lead(normalized: str) -> bool:
    return _RANKING_SIGNATURE in normalized

class LeadLineDedup:

    def __init__(self, lead_line: 'str | None', *, max_buffer: int=400) -> None:
        self._target = normalize_lead(lead_line) if lead_line else ''
        self._active = bool(self._target)
        self._buf = ''
        self._max = max_buffer
        self._trim_leading = False

    def feed(self, token: str) -> str:
        if not self._active:
            return self._passthrough(token)
        if not token:
            return ''
        self._buf += token
        if '\n' not in self._buf and len(self._buf) < self._max:
            return ''
        return self._decide()

    def flush(self) -> str:
        if not self._active:
            return ''
        return self._decide()

    def _passthrough(self, token: str) -> str:
        if self._trim_leading and token:
            stripped = token.lstrip('\n')
            if stripped:
                self._trim_leading = False
            return stripped
        return token

    def _decide(self) -> str:
        self._active = False
        buf, self._buf = (self._buf, '')
        nl = buf.find('\n')
        if nl == -1:
            first, rest = (buf, '')
        else:
            end = nl
            while end < len(buf) and buf[end] == '\n':
                end += 1
            first, rest = (buf[:nl], buf[end:])
        nf = normalize_lead(first)
        first_clean = first.strip().strip('*#> ').strip()
        is_dup = self._target and (nf == self._target or (_is_ranking_lead(self._target) and _is_ranking_lead(nf) and first_clean.endswith(':')))
        if is_dup:
            self._trim_leading = True
            return rest.lstrip('\n')
        return buf
