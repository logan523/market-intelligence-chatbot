from __future__ import annotations
import logging
import re
from dataclasses import dataclass, field
from typing import Final, Iterable, Optional
logger = logging.getLogger(__name__)
_SENTENCE_BUFFER_CEILING_CHARS: Final[int] = 2000
_CURRENCY_REL_TOL: Final[float] = 0.05
_CURRENCY_ABS_FLOOR: Final[float] = 100.0
_PERCENT_REL_TOL: Final[float] = 0.05
_PERCENT_ABS_FLOOR: Final[float] = 1.0
_CURRENCY_TOKEN = re.compile('\\$\\s{0,1}(\\d{1,3}(?:,\\d{3}){0,6}|\\d{1,7})(\\.\\d{1,2})?(?:\\s{0,1}([kKmM])\\b)?')
_PERCENT_TOKEN = re.compile('(\\d{1,3}(?:\\.\\d{1,3})?)\\s{0,1}%')
_SENTENCE_END = re.compile('[.!?](?=\\s|$)|\\n')
_CELL_NUMBER = re.compile('\\d{1,3}(?:,\\d{3})+(?:\\.\\d+)?|\\d+\\.\\d+|\\d+')
_MULTIPLIER = {'k': 1000.0, 'm': 1000000.0}

def extract_amounts(text: str) -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    if not text:
        return out
    for m in _CURRENCY_TOKEN.finditer(text):
        digits, cents, mult = m.groups()
        v = float(digits.replace(',', '') + (cents or ''))
        if mult:
            v *= _MULTIPLIER[mult.lower()]
        out.append(('dollar', v))
    for m in _PERCENT_TOKEN.finditer(text):
        out.append(('percent', float(m.group(1))))
    return out

@dataclass
class AllowedNumbers:
    dollars: set = field(default_factory=set)
    percents: set = field(default_factory=set)

    def to_dict(self) -> dict:
        return {'dollars': sorted(self.dollars), 'percents': sorted(self.percents)}

    @classmethod
    def from_dict(cls, d: dict) -> 'AllowedNumbers':
        if not isinstance(d, dict):
            return cls()
        return cls(dollars={float(v) for v in d.get('dollars') or []}, percents={float(v) for v in d.get('percents') or []})

def _grounded(kind: str, value: float, allowed: AllowedNumbers) -> bool:
    pool = allowed.dollars if kind == 'dollar' else allowed.percents
    if not pool:
        return False
    nearest = min(pool, key=lambda a: abs(a - value))
    if abs(value - nearest) < 1e-06:
        return True
    rel, floor = (_CURRENCY_REL_TOL, _CURRENCY_ABS_FLOOR) if kind == 'dollar' else (_PERCENT_REL_TOL, _PERCENT_ABS_FLOOR)
    return abs(value - nearest) <= max(rel * abs(nearest), floor)

@dataclass
class NumberGroundingGate:
    allowed: AllowedNumbers
    dropped: int = field(default=0, init=False)
    dropped_samples: list = field(default_factory=list, init=False)
    _buf: str = field(default='', init=False)
    _in_fence: bool = field(default=False, init=False)
    _just_dropped: bool = field(default=False, init=False)
    _emitted_any: bool = field(default=False, init=False)

    def feed(self, text: str) -> list[str]:
        if not text:
            return []
        self._buf += text
        out: list[str] = []
        while True:
            m = _SENTENCE_END.search(self._buf)
            if m is None or m.end() == len(self._buf):
                if len(self._buf) > _SENTENCE_BUFFER_CEILING_CHARS:
                    out.append(self._emit(self._buf))
                    self._buf = ''
                break
            end = m.end()
            segment, self._buf = (self._buf[:end], self._buf[end:])
            out.append(self._emit(segment))
        return [s for s in out if s]

    def flush(self) -> list[str]:
        segment, self._buf = (self._buf, '')
        if not segment:
            return []
        checked = self._emit(segment)
        return [checked] if checked else []

    def _emit(self, segment: str) -> str:
        checked = self._check(segment)
        if not checked:
            self._just_dropped = True
            return checked
        if self._just_dropped:
            stripped = checked.lstrip(' ')
            if self._emitted_any and stripped != checked and (not stripped.startswith('\n')):
                checked = ' ' + stripped
            else:
                checked = stripped
            self._just_dropped = False
        self._emitted_any = True
        return checked

    def _check(self, segment: str) -> str:
        stripped = segment.lstrip()
        if stripped.startswith('```'):
            self._in_fence = not self._in_fence
            return segment
        if self._in_fence:
            return segment
        if stripped.startswith('|') or stripped.startswith('#'):
            return segment
        if stripped.startswith('Filters applied'):
            return segment
        if 'example.com' in stripped:
            return segment
        for kind, value in extract_amounts(segment):
            if not _grounded(kind, value, self.allowed):
                self.dropped += 1
                if len(self.dropped_samples) < 5:
                    self.dropped_samples.append(f'{kind}:{value} in {segment.strip()[:120]!r}')
                return ''
        return segment

def _walk_numeric_leaves(obj, path: str, sink: list) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _walk_numeric_leaves(v, f'{path}/{k}'.lower(), sink)
    elif isinstance(obj, list):
        for item in obj:
            _walk_numeric_leaves(item, path, sink)
    elif isinstance(obj, (int, float)) and (not isinstance(obj, bool)):
        sink.append((path, float(obj)))
_DOLLAR_PATH_HINT = re.compile('price|ppa|cost')
_PERCENT_PATH_HINT = re.compile('str|ar_pct|_pct|rate|growth|percent|share')

def compute_allowed_numbers(table_markdown: Optional[str], trimmed_payload: Optional[dict], message: Optional[str], user_filters: Optional[dict], metadata_event: Optional[dict]=None, dsl: Optional[dict]=None, extra_rows: Optional[list]=None) -> AllowedNumbers:
    allowed = AllowedNumbers()
    for src in (message or '', table_markdown or ''):
        for kind, v in extract_amounts(src):
            (allowed.dollars if kind == 'dollar' else allowed.percents).add(v)
    if table_markdown:
        for line in table_markdown.splitlines():
            if not line.lstrip().startswith('|'):
                continue
            for tok in _CELL_NUMBER.findall(line):
                try:
                    v = float(tok.replace(',', ''))
                except ValueError:
                    continue
                allowed.dollars.add(v)
                allowed.percents.add(v)
    leaves: list = []
    if isinstance(trimmed_payload, dict):
        _walk_numeric_leaves(trimmed_payload, '', leaves)
    if isinstance(user_filters, dict):
        _walk_numeric_leaves(user_filters, '', leaves)
    if isinstance(metadata_event, dict):
        _walk_numeric_leaves(metadata_event, '', leaves)
    if isinstance(extra_rows, list):
        _walk_numeric_leaves(extra_rows, '', leaves)
    for path, v in leaves:
        if _DOLLAR_PATH_HINT.search(path):
            allowed.dollars.add(v)
        if _PERCENT_PATH_HINT.search(path):
            allowed.percents.add(v)
    if isinstance(dsl, dict):
        try:
            import json as _json
            for tok in re.findall('-?\\d+(?:\\.\\d+)?', _json.dumps(dsl)):
                v = float(tok)
                allowed.dollars.add(v)
                allowed.percents.add(v)
        except Exception:
            pass
    return allowed

def mirror_grounding_pass(full_response: str, rules: list, allowed: Optional[AllowedNumbers]) -> str:
    from services.dynamic_redaction_rules import apply_rules
    text = apply_rules(full_response, rules) if rules else full_response
    if allowed is None:
        return text
    gate = NumberGroundingGate(allowed)
    out = ''.join(gate.feed(text)) + ''.join(gate.flush())
    if gate.dropped:
        logger.info('number_grounding: dropped %d ungrounded sentence(s): %s', gate.dropped, gate.dropped_samples)
    return out
_ABSENT_FIELD_PATTERNS: Final[tuple[tuple[str, 're.Pattern[str]'], ...]] = (('buildability', re.compile('\\bbuildab(?:le|ility)\\b', re.IGNORECASE)), ('road_frontage', re.compile('\\broad\\s{1,3}frontage\\b', re.IGNORECASE)))

def find_absent_field_claims(text: str, absent_fields: Iterable[str]) -> list[str]:
    absent = set(absent_fields or ())
    hits: list[str] = []
    for name, pat in _ABSENT_FIELD_PATTERNS:
        if name in absent and pat.search(text or ''):
            hits.append(name)
    return hits
_TABLE_LINE = re.compile('^\\s*\\|')

def table_line_hashes(*blocks: Optional[str]) -> list:
    import hashlib
    out: list = []
    for block in blocks:
        if not isinstance(block, str):
            continue
        for line in block.splitlines():
            stripped = line.strip()
            if stripped and _TABLE_LINE.match(line):
                out.append(hashlib.sha1(stripped.encode('utf-8')).hexdigest())
    return out

@dataclass
class ModelTableSuppressor:
    trusted: set
    dropped_lines: int = field(default=0, init=False)
    _buf: str = field(default='', init=False)

    @property
    def active(self) -> bool:
        return bool(self.trusted)

    def feed(self, text: str) -> str:
        if not self.active or not text:
            return text
        self._buf += text
        out = []
        while '\n' in self._buf:
            line, self._buf = self._buf.split('\n', 1)
            out.append(self._check(line + '\n'))
        return ''.join(out)

    def flush(self) -> str:
        line, self._buf = (self._buf, '')
        return self._check(line) if line else ''

    def _check(self, line: str) -> str:
        if not _TABLE_LINE.match(line):
            return line
        import hashlib
        h = hashlib.sha1(line.strip().encode('utf-8')).hexdigest()
        if h in self.trusted:
            return line
        self.dropped_lines += 1
        return ''
_ABSENT_FIELD_VOCAB: Final[dict] = {'buildability': re.compile('\\bbuildab(?:le|ility)\\b', re.IGNORECASE), 'road_frontage': re.compile('\\broad\\s{1,3}frontage\\b|\\bfrontage\\b|\\blandlocked\\b|\\broad\\s{1,3}access\\b', re.IGNORECASE)}
_ABSENCE_MARKER = re.compile("\\b(?:no|not|non|never|lack|lacks|lacking|without|unavailable|unknown|don'?t|doesn'?t|isn'?t|aren'?t|can'?t|cannot|missing|absent)\\b", re.IGNORECASE)

@dataclass
class AbsentFieldGuard:
    absent: tuple = ()
    dropped: int = field(default=0, init=False)
    dropped_samples: list = field(default_factory=list, init=False)
    _buf: str = field(default='', init=False)

    @property
    def active(self) -> bool:
        return bool(self.absent)

    def feed(self, text: str) -> str:
        if not self.active or not text:
            return text
        self._buf += text
        out = []
        while True:
            m = _SENTENCE_END.search(self._buf)
            if m is None or m.end() == len(self._buf):
                if len(self._buf) > _SENTENCE_BUFFER_CEILING_CHARS:
                    out.append(self._check(self._buf))
                    self._buf = ''
                break
            end = m.end()
            seg, self._buf = (self._buf[:end], self._buf[end:])
            out.append(self._check(seg))
        return ''.join(out)

    def flush(self) -> str:
        seg, self._buf = (self._buf, '')
        return self._check(seg) if seg else ''

    def _check(self, segment: str) -> str:
        stripped = segment.lstrip()
        if stripped.startswith('|') or stripped.startswith('#'):
            return segment
        for name in self.absent:
            pat = _ABSENT_FIELD_VOCAB.get(name)
            if pat is not None and pat.search(segment):
                if _ABSENCE_MARKER.search(segment):
                    return segment
                self.dropped += 1
                if len(self.dropped_samples) < 5:
                    self.dropped_samples.append(f'{name}: {segment.strip()[:120]!r}')
                return ''
        return segment
